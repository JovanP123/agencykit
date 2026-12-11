"""Engine tests. Run from the repo root with either:

    python -m unittest discover tests
    python -m pytest tests

Everything happens in a temporary root and a test namespace, and OS job registration is
replaced by a stub, so the real ~/.agency and the real scheduled tasks are never touched.
"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ENGINE_SRC = REPO / "plugins" / "agencykit" / "skills" / "agencykit" / "engine"
HOOKS = REPO / "plugins" / "agencykit" / "hooks"

TMP = Path(tempfile.mkdtemp(prefix="agencykit-test-"))
os.environ["AGENCY_ROOT"] = str(TMP)
os.environ["AGENCY_NS"] = "unittest"
os.environ.pop("AGENCY_HOME", None)
os.environ.pop("AGENCY_DRY_RUN", None)
sys.path.insert(0, str(ENGINE_SRC))

import core  # noqa: E402
import scheduler  # noqa: E402

INSTALLED = []
scheduler.install_agent = lambda cfg: INSTALLED.append(cfg["name"])  # no real OS jobs


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


def make_agent(name, **cfg):
    d = core.agent_dir(name)
    d.mkdir(parents=True, exist_ok=True)
    base = {"mode": "script", "script": "script.py", "triggers": [{"type": "schedule", "time": "08:00"}]}
    base.update(cfg)
    core.write_json(d / "agent.json", base)
    if not (d / "script.py").exists():
        (d / "script.py").write_text("import agencykit as ak\nak.done('ok')\n", encoding="utf-8")
    core.save_state(name, {})
    return core.load_agent(name)


def later(minutes):
    return (core.now() + dt.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M")


class SlotMath(unittest.TestCase):
    T = dt.datetime(2026, 12, 9, 21, 0)  # a Wednesday

    def test_daily(self):
        s = [{"days": "daily", "time": "08:00"}]
        self.assertEqual(core.next_slot(s, self.T), dt.datetime(2026, 12, 10, 8, 0))
        self.assertEqual(core.latest_slot(s, self.T), dt.datetime(2026, 12, 9, 8, 0))

    def test_weekdays(self):
        s = [{"days": ["MON"], "time": "08:00"}]
        self.assertEqual(core.next_slot(s, self.T), dt.datetime(2026, 12, 14, 8, 0))

    def test_every_minutes_aligned_to_midnight(self):
        s = [{"every_minutes": 15}]
        self.assertEqual(core.next_slot(s, dt.datetime(2026, 12, 9, 10, 7)), dt.datetime(2026, 12, 9, 10, 15))

    def test_window_excludes_start_includes_end(self):
        s = [{"days": "daily", "time": "08:00"}]
        got = core.slots_between(s, dt.datetime(2026, 12, 9, 8, 0), dt.datetime(2026, 12, 10, 8, 0))
        self.assertEqual(got, [dt.datetime(2026, 12, 10, 8, 0)])

    def test_one_off_far_ahead_and_behind(self):
        s = [{"at": "2027-03-01T09:30"}, {"at": "2026-10-01T07:00"}]
        self.assertEqual(core.next_slot(s, self.T), dt.datetime(2027, 3, 1, 9, 30))
        self.assertEqual(core.latest_slot(s, self.T), dt.datetime(2026, 10, 1, 7, 0))

    def test_one_off_mixed_with_daily(self):
        s = [{"days": "daily", "time": "08:00"}, {"at": "2026-12-10T07:30"}]
        self.assertEqual(core.next_slot(s, self.T), dt.datetime(2026, 12, 10, 7, 30))
        self.assertEqual(len(core.slots_between(s, self.T, dt.datetime(2026, 12, 10, 9, 0))), 2)

    def test_payloads(self):
        s = [{"at": "2026-12-10T07:30", "payload": {"card": 1}}, {"at": "2026-12-11T07:30", "payload": 2}]
        self.assertEqual(core.at_payloads(s, [dt.datetime(2026, 12, 10, 7, 30)]), [{"card": 1}])

    def test_os_schedule_registers_only_upcoming_and_caps(self):
        past = [{"at": "2020-01-01T00:00"}]
        future = [{"at": later(60 * 24 * (i + 1))} for i in range(core.OS_ONE_OFF + 10)]
        got = core.os_schedule([{"days": "daily", "time": "08:00"}] + past + future)
        self.assertEqual(len(got), core.OS_ONE_OFF)
        self.assertNotIn({"at": "2020-01-01T00:00"}, got)

    def test_describe(self):
        self.assertEqual(core.describe_schedule([{"days": ["MON", "FRI"], "time": "09:00"}]), "MON,FRI 09:00")
        self.assertEqual(core.describe_schedule([{"every_minutes": 120}]), "every 2 h")


class TriggerTable(unittest.TestCase):
    def setUp(self):
        INSTALLED.clear()
        self.cfg = make_agent("quiz", trigger_editors=["quiz", "boss"], min_agent_gap_minutes=10,
                              triggers=[{"type": "schedule", "time": "08:00"}, {"type": "webhook"}])
        make_agent("stranger")

    def test_user_add_remove_and_install(self):
        cfg = core.edit_triggers("quiz", add=[{"type": "schedule", "at": later(5), "payload": {"c": 1}}])
        self.assertEqual(len(cfg["triggers"]), 3)
        self.assertEqual(INSTALLED, ["quiz"])
        cfg = core.edit_triggers("quiz", remove=[3])
        self.assertEqual(len(cfg["triggers"]), 2)
        self.assertEqual(core.load_agent("quiz")["triggers"], cfg["triggers"])

    def test_bad_time_changes_nothing(self):
        with self.assertRaises(ValueError):
            core.edit_triggers("quiz", add=[{"type": "schedule", "at": "tomorrow"}])
        self.assertEqual(len(core.load_agent("quiz")["triggers"]), 2)
        self.assertEqual(INSTALLED, [])

    def test_agent_needs_permission(self):
        with self.assertRaisesRegex(ValueError, "trigger_editors"):
            core.edit_triggers("quiz", add=[{"type": "schedule", "at": later(60)}], editor="stranger")

    def test_agent_may_edit_only_schedule_rows(self):
        with self.assertRaisesRegex(ValueError, "only add or remove schedule rows"):
            core.edit_triggers("quiz", add=[{"type": "webhook"}], editor="quiz")
        with self.assertRaisesRegex(ValueError, "only add or remove schedule rows"):
            core.edit_triggers("quiz", remove=[2], editor="quiz")  # row 2 is the webhook

    def test_agent_self_schedule_and_other_editor(self):
        core.edit_triggers("quiz", add=[{"type": "schedule", "at": later(60)}], editor="quiz")
        core.edit_triggers("quiz", add=[{"type": "schedule", "at": later(120)}], editor="boss")
        self.assertEqual(len(core.load_agent("quiz")["triggers"]), 4)

    def test_gap_rules_for_agents(self):
        with self.assertRaisesRegex(ValueError, "too soon"):
            core.edit_triggers("quiz", add=[{"type": "schedule", "at": later(3)}], editor="quiz")
        with self.assertRaisesRegex(ValueError, "at least 10"):
            core.edit_triggers("quiz", add=[{"type": "schedule", "every_minutes": 5}], editor="quiz")
        core.edit_triggers("quiz", add=[{"type": "schedule", "at": later(60)}], editor="quiz")
        with self.assertRaisesRegex(ValueError, "within 10 min"):
            core.edit_triggers("quiz", add=[{"type": "schedule", "at": later(65)}], editor="quiz")

    def test_user_is_not_limited_by_gap(self):
        core.edit_triggers("quiz", add=[{"type": "schedule", "at": later(1)}, {"type": "schedule", "at": later(2)}])

    def test_past_handled_one_offs_are_pruned(self):
        cfg = core.load_agent("quiz")
        cfg["triggers"].append({"type": "schedule", "at": "2026-01-01T09:00"})
        core.save_agent("quiz", cfg)
        core.save_state("quiz", {"last_slot_handled": "2026-01-01T09:00:00"})
        cfg = core.edit_triggers("quiz", add=[{"type": "schedule", "at": later(30)}])
        self.assertFalse(any(t.get("at") == "2026-01-01T09:00" for t in cfg["triggers"]))

    def test_table_text(self):
        text = core.trigger_table(core.load_agent("quiz"))
        self.assertIn("trigger table of quiz", text)
        self.assertIn("editable by: you, quiz, boss", text)


class Budget(unittest.TestCase):
    def test_spent_today_and_cap(self):
        import runner
        cfg = make_agent("spender", max_daily_usd=1.0, max_budget_usd=0.5)
        today = core.now().isoformat(timespec="seconds")
        with open(core.agent_dir("spender") / "runs.jsonl", "w", encoding="utf-8") as f:
            f.write(json.dumps({"started": today, "cost_usd": 0.7}) + "\n")
            f.write(json.dumps({"started": "2020-01-01T08:00:00", "cost_usd": 9}) + "\n")
        self.assertAlmostEqual(core.spent_today("spender"), 0.7)
        self.assertAlmostEqual(runner._claude_budget(cfg), 0.3)  # what is left today, below the per-run 0.5
        with open(core.agent_dir("spender") / "runs.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"started": today, "cost_usd": 0.3}) + "\n")
        with self.assertRaises(runner.BudgetReached):
            runner._claude_budget(cfg)

    def test_no_daily_cap(self):
        import runner
        self.assertEqual(runner._claude_budget(make_agent("free", max_daily_usd=None, max_budget_usd=2)), 2)


class Auth(unittest.TestCase):
    def tearDown(self):
        core.auth_state_path().unlink(missing_ok=True)
        (core.CONFIG / "auth.json").unlink(missing_ok=True)

    def test_error_patterns(self):
        self.assertTrue(core.AUTH_ERRORS.search("OAuth token has expired. Please obtain a new token"))
        self.assertTrue(core.AUTH_ERRORS.search("Invalid API key · Please run /login"))
        self.assertFalse(core.AUTH_ERRORS.search("script exited with code 1: KeyError 'title'"))

    def test_failure_is_remembered_until_success(self):
        core.note_auth(False, "401", "news")
        self.assertIn("FAILED", core.auth_warning())
        core.note_auth(True)
        self.assertIsNone(core.auth_warning())

    def test_old_token_warns(self):
        old = (core.now() - dt.timedelta(days=core.TOKEN_WARN_DAYS + 1)).isoformat(timespec="seconds")
        core.write_json(core.CONFIG / "auth.json", {"oauth_token": "x", "set": old})
        self.assertIn("days old", core.auth_warning())
        core.write_json(core.CONFIG / "auth.json", {"oauth_token": "x", "set": core.iso(core.now())})
        self.assertIsNone(core.auth_warning())


class LoadAgent(unittest.TestCase):
    def test_retries_while_file_is_being_written(self):
        make_agent("flaky")
        p = core.agent_dir("flaky") / "agent.json"
        good = p.read_text(encoding="utf-8")
        p.write_text("{", encoding="utf-8")
        threading.Timer(0.3, lambda: p.write_text(good, encoding="utf-8")).start()
        self.assertEqual(core.load_agent("flaky")["name"], "flaky")

    def test_gives_up_with_a_clear_message(self):
        make_agent("broken")
        (core.agent_dir("broken") / "agent.json").write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "not valid JSON"):
            core.load_agent("broken")


class FileLocks(unittest.TestCase):
    """Windows briefly refuses access to a file another process is replacing or reading."""

    def _flaky(self, method, fails):
        real = getattr(Path, method)
        calls = {"n": 0}

        def fake(self_, *a, **k):
            calls["n"] += 1
            if calls["n"] <= fails:
                raise PermissionError(13, "Permission denied")
            return real(self_, *a, **k)
        return unittest.mock.patch.object(Path, method, fake)

    def test_read_json_retries(self):
        p = core.HOME / "locked.json"
        core.write_json(p, {"a": 1})
        with self._flaky("read_text", 3):
            self.assertEqual(core.read_json(p), {"a": 1})

    def test_write_json_retries(self):
        p = core.HOME / "locked2.json"
        with self._flaky("write_text", 3):
            core.write_json(p, {"b": 2})
        self.assertEqual(core.read_json(p), {"b": 2})

    def test_gives_up_eventually(self):
        p = core.HOME / "locked3.json"
        core.write_json(p, {})
        with self._flaky("read_text", 100), self.assertRaises(PermissionError):
            core.read_json(p)


class DryRun(unittest.TestCase):
    """A real run of a script agent, in dry mode: every effect must be listed and none done."""

    @classmethod
    def setUpClass(cls):
        shutil.copytree(ENGINE_SRC, core.ENGINE, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))

    def test_effects_are_listed_not_done(self):
        import runner
        make_agent("target")
        make_agent("dry", trigger_editors=["dry"], min_agent_gap_minutes=0,
                   outputs=[{"type": "log", "name": "picks"}, {"type": "agent", "agent": "target", "mode": "agent"}])
        core.write_memory("dry", "original memory", 250)
        (core.agent_dir("dry") / "script.py").write_text(
            "import agencykit as ak\n"
            "ak.emit([{'title': 'a'}])\n"
            "ak.trigger('target', {'x': 1})\n"
            "ak.set_memory('changed memory')\n"
            "ak.schedule_at('2030-01-01T09:00', {'card': 1})\n"
            "ak.done('result text')\n", encoding="utf-8")
        triggers_before = core.load_agent("dry")["triggers"]
        old = core.DRY_RUN
        core.DRY_RUN = True
        os.environ["AGENCY_DRY_RUN"] = "1"
        try:
            code = runner.dry_run("dry", {"type": "manual", "payload": None})
        finally:
            core.DRY_RUN = old
            os.environ.pop("AGENCY_DRY_RUN", None)
            os.environ.pop("AGENCY_DRY_LOG", None)
        self.assertEqual(code, 0)
        run_dir = sorted((core.agent_dir("dry") / "runs").glob("*-dry"))[-1]
        notes = (run_dir / "dry_run.txt").read_text(encoding="utf-8")
        for expected in ("would wake target", "memory of dry would become", "trigger table of dry",
                         "output picks: would get 1 item"):
            self.assertIn(expected, notes)
        self.assertEqual(core.read_memory("dry").strip(), "original memory")
        self.assertEqual(core.load_agent("dry")["triggers"], triggers_before)
        self.assertEqual(core.queue_files("target"), [])
        self.assertFalse((core.agent_dir("dry") / "data" / "picks.jsonl").exists())
        self.assertFalse((core.agent_dir("dry") / "runs.jsonl").exists())

    def test_chat_thread_and_proposals_untouched(self):
        make_agent("chatty")
        core.save_proposals("chatty", {"p1": {"id": "p1"}})
        old = core.DRY_RUN
        core.DRY_RUN = True
        try:
            core.append_thread("chatty", "chan", "user", "hello in a dry run")
            self.assertEqual(core.read_thread("chatty", "chan", 20)[-1]["text"], "hello in a dry run")
            core.save_proposals("chatty", {})
        finally:
            core.DRY_RUN = old
            core._DRY_THREAD.clear()
        self.assertFalse(core.thread_path("chatty", "chan").exists())
        self.assertEqual(core.open_proposals("chatty"), {"p1": {"id": "p1"}})


class Checklists(unittest.TestCase):
    def _sent(self, agent="lister", items=("Read lecture 7", "Trace LRU")):
        make_agent(agent)
        cl = core.new_checklist("chan", "Today", list(items))
        cl["message_id"] = 42
        core.save_checklist(agent, cl)
        return cl

    def test_toggle_and_text(self):
        cl = self._sent()
        self.assertEqual(core.toggle_checklist("lister", cl["id"], 1, "chan")["items"][1]["done"], True)
        self.assertIn("☑ Trace LRU", core.checklist_text(core.load_checklists("lister")[cl["id"]]))
        self.assertFalse(core.toggle_checklist("lister", cl["id"], 1)["items"][1]["done"])
        self.assertIsNone(core.toggle_checklist("lister", cl["id"], 1, "other-channel"))
        self.assertIsNone(core.toggle_checklist("lister", cl["id"], 9))
        with self.assertRaises(ValueError):
            core.new_checklist("chan", "", [" ", ""])

    def test_button_data_fits_telegram(self):
        import notify
        name = "a" * 40
        cl = core.new_checklist("chan", "t", ["x" * 300] * 30)
        rows = notify.checklist_markup(name, cl)["inline_keyboard"]
        self.assertEqual(len(rows), 30)
        self.assertTrue(all(len(r[0]["callback_data"].encode()) <= 64 for r in rows))
        self.assertTrue(rows[29][0]["text"].startswith("☐ "))

    def test_hub_tap_toggles_and_redraws(self):
        import hub
        cl = self._sent("tapper")
        calls = []
        with unittest.mock.patch.object(hub.notify, "update_checklist", lambda *a: calls.append(("draw", a[2]))), \
                unittest.mock.patch.object(hub.notify, "answer_tap", lambda ch, cid, text=None: calls.append(("ans", text))):
            hub.on_tap("chan", f"ck:tapper:{cl['id']}:0", "cb1")
            hub.on_tap("chan", "ck:tapper:ffffff:0", "cb2")
            hub.on_tap("chan", "garbage", "cb3")
        self.assertTrue(core.load_checklists("tapper")[cl["id"]]["items"][0]["done"])
        self.assertEqual(calls[0][0], "draw")
        self.assertEqual(calls[1], ("ans", "Done ✓"))
        self.assertEqual([c[1] for c in calls[2:]], ["This checklist is no longer active."] * 2)

    def test_dry_run_sends_and_saves_nothing(self):
        import io_outputs
        cfg = make_agent("drylist")
        old = core.DRY_RUN
        core.DRY_RUN = True
        try:
            cl = io_outputs.send_checklist(cfg, "chan", "Plan", ["a", "b"])
        finally:
            core.DRY_RUN = old
        self.assertIsNone(cl["message_id"])
        self.assertEqual(core.load_checklists("drylist"), {})


class TriggerPayload(unittest.TestCase):
    def test_json_string_payload_is_parsed(self):
        from mcp_server import Tools
        make_agent("receiver")
        cfg = make_agent("sender", outputs=[{"type": "agent", "agent": "receiver", "mode": "agent"}])
        raw = '{"ops": [{"op": "cards", "q": "Што е семафор?\tline\nbreak"}]}'
        Tools(cfg, None).call("trigger_agent", {"agent": "receiver", "payload": raw})
        ev = core.read_json(core.queue_files("receiver")[-1])
        self.assertEqual(ev["payload"]["ops"][0]["q"], "Што е семафор?\tline\nbreak")
        Tools(cfg, None).call("trigger_agent", {"agent": "receiver", "payload": "plain text {"})
        self.assertEqual(core.read_json(core.queue_files("receiver")[-1])["payload"], "plain text {")


class ZeroedFiles(unittest.TestCase):
    def test_zeroed_json_reads_as_missing(self):
        p = TMP / "zeroed.json"
        p.write_bytes(b"\x00" * 64)
        self.assertEqual(core.read_json(p, {"d": 1}), {"d": 1})
        self.assertFalse(p.exists())
        self.assertTrue((TMP / "zeroed.json.corrupt").exists())

    def test_malformed_json_still_raises(self):
        p = TMP / "broken.json"
        p.write_text('{"a": ', encoding="utf-8")
        with self.assertRaises(ValueError):
            core.read_json(p)

    def test_write_leaves_no_temp_files(self):
        p = TMP / "w" / "x.json"
        core.write_json(p, {"a": 1})
        self.assertEqual(core.read_json(p), {"a": 1})
        self.assertEqual([f.name for f in p.parent.iterdir()], ["x.json"])


class OfflineInputs(unittest.TestCase):
    def _prepare(self, fetch, inputs):
        import io_inputs
        cfg = make_agent("feeder", inputs=inputs)
        with unittest.mock.patch.object(io_inputs, "_fetch_once", fetch), \
                unittest.mock.patch.object(io_inputs, "OFFLINE_WAIT_SECONDS", 0):
            return io_inputs.prepare(cfg, {"type": "manual"})

    def test_offline_fails_the_run(self):
        import socket
        import urllib.error
        import io_inputs

        def down(url):
            raise urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))
        with self.assertRaises(io_inputs.Offline):
            self._prepare(down, [{"type": "url", "name": "a", "url": "https://a.example"},
                                 {"type": "rss", "name": "b", "url": "https://b.example/feed"}])

    def test_one_host_down_is_only_an_input_error(self):
        import socket
        import urllib.error

        def fetch(url):
            if "a.example" in url:
                raise urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))
            return "hello", "text/plain"
        data, _ = self._prepare(fetch, [{"type": "url", "name": "a", "url": "https://a.example"},
                                        {"type": "url", "name": "b", "url": "https://b.example"}])
        self.assertIn("error", data["a"])
        self.assertEqual(data["b"], "hello")

    def test_http_error_is_not_offline(self):
        import urllib.error

        def fetch(url):
            raise urllib.error.HTTPError(url, 503, "down", {}, None)
        data, _ = self._prepare(fetch, [{"type": "url", "name": "a", "url": "https://a.example"}])
        self.assertIn("503", data["a"]["error"])


class Namespaces(unittest.TestCase):
    def _paths(self, ns):
        env = {**os.environ, "AGENCY_ROOT": str(TMP), "AGENCY_NS": ns}
        out = subprocess.run([sys.executable, "-c", "import core; print(core.HOME); print(core.TASK_FOLDER); "
                              "print(core.LABEL_PREFIX)"], cwd=ENGINE_SRC, env=env,
                             capture_output=True, text=True, check=True).stdout.splitlines()
        return Path(out[0]), out[1], out[2]

    def test_default_keeps_old_names(self):
        self.assertEqual(self._paths("default"), (TMP, "Agency", "com.agency."))

    def test_other_namespace_is_separate(self):
        self.assertEqual(self._paths("work"), (TMP / "namespaces" / "work", "Agency-work", "com.agency.work."))

    def test_bad_name_is_refused(self):
        env = {**os.environ, "AGENCY_NS": "Bad Name"}
        p = subprocess.run([sys.executable, "-c", "import core"], cwd=ENGINE_SRC, env=env,
                           capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)


class Hook(unittest.TestCase):
    def test_plan(self):
        sys.path.insert(0, str(HOOKS))
        import fast
        self.assertEqual(fast.plan("--ns work status"), ["--ns", "work", "status"])
        self.assertEqual(fast.plan("--ns=work logs dev 5"), ["--ns", "work", "logs", "dev", "-n", "5"])
        self.assertEqual(fast.plan("triggers quiz"), ["triggers", "quiz"])
        self.assertIsNone(fast.plan("triggers quiz add {}"))  # edits go to Claude
        self.assertIsNone(fast.plan("make an agent that ..."))


if __name__ == "__main__":
    unittest.main()
