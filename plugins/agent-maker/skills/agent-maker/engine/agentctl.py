"""agent-maker control CLI (Windows and macOS).

  setup                               install/refresh the engine in ~/.agentskill and the login/wake job
  status | list                       panel: every agent, running now?, schedule, next/last run
  new <name> [--script py|ps1|js|sh]  scaffold an agent folder
  install <name> | --all              validate and (re)register with the OS scheduler
  run <name> [--bg]                   run now (manual trigger); --bg returns immediately
  kill <name> | --all                 stop a run in progress (alias: stop)
  pause <name> | --all                stop future runs (alias: disable)
  resume <name> | --all               re-enable future runs (alias: enable)
  remove <name> [--delete-data]       unregister; optionally delete the agent's folder
  logs <name> [-n 10]                 run history
  memory <name> | --shared            print an agent's memory or the shared memory
  channels list | test <ch> | add <ch> --type T --set k=v ... | telegram-chat-id <token>
  auth set-token [token] | set-api-key [key] | status | clear
                                      credentials for unattended runs (prompted, hidden, if omitted)
  doctor                              health check
  reconcile                           (used by the login/wake job)
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import core  # noqa: E402

SCRIPT_TEMPLATES = {
    "py": '''"""Deterministic part of the agent. Do here everything that does not need judgment."""
import agentkit as ak

data = "replace with real work: fetch, compute, check files..."

# Nothing needs Claude? Finish here (message is delivered; empty = silent):
# ak.done("All good.")

# Otherwise hand the rest to Claude (hybrid mode):
ak.handoff(f"Data collected:\\n{data}")
''',
    "ps1": '''# Deterministic part of the agent (Windows). stdout becomes the result (script mode)
# or Claude's context (hybrid mode).
Write-Output "replace with real work"
''',
    "sh": '''#!/bin/sh
# Deterministic part of the agent (macOS). stdout becomes the result (script mode)
# or Claude's context (hybrid mode).
echo "replace with real work"
''',
    "js": '''// Deterministic part of the agent. stdout becomes the result (script mode)
// or Claude's context (hybrid mode).
console.log("replace with real work");
''',
}


# ---------------------------------------------------------------- engine install

def sync_engine() -> bool:
    """Copy this engine into ~/.agentskill/engine when running from elsewhere (the plugin).
    Scheduled jobs point at that stable copy. Returns True if files changed."""
    if core.ENGINE.exists() and core.SOURCE_ENGINE == core.ENGINE.resolve():
        return False  # already running from the installed copy
    core.ENGINE.mkdir(parents=True, exist_ok=True)
    changed = False
    for src in core.SOURCE_ENGINE.glob("*.py"):
        dst = core.ENGINE / src.name
        if not dst.exists() or dst.read_bytes() != src.read_bytes():
            shutil.copy2(src, dst)
            changed = True
    example = core.SOURCE_ENGINE.parent / "channels.example.json"
    if example.exists():
        core.CONFIG.mkdir(parents=True, exist_ok=True)
        shutil.copy2(example, core.CONFIG / "channels.example.json")
    return changed


def _names(a) -> list[str]:
    if getattr(a, "all", False):
        return core.agent_names()
    if not a.name:
        sys.exit("give an agent name or --all")
    core.load_agent(a.name)  # exits if unknown
    return [a.name]


def cmd_setup(a) -> None:
    from scheduler import install_reconcile, install_agent
    changed = sync_engine()
    for d in (core.AGENTS, core.SHARED, core.CONFIG, core.LOGS):
        d.mkdir(parents=True, exist_ok=True)
    if not core.SHARED_MEMORY.exists():
        core.SHARED_MEMORY.write_text("", encoding="utf-8")
    s = core.settings()
    install_reconcile()
    for n in core.agent_names():  # re-register so jobs pick up current python/claude paths
        cfg = core.load_agent(n)
        if not core.validate_agent(cfg):
            install_agent(cfg)
    print(f"agent-maker {core.VERSION} ready in {core.HOME}{' (engine updated)' if changed else ''}")
    print(f"claude: {s.get('claude_path') or 'NOT FOUND - install Claude Code and log in'}")
    print(f"python: {s['python_path']}")
    if not core.read_json(core.CONFIG / "auth.json"):
        print("auth:   none yet. Your normal Claude login can expire, and scheduled runs would then fail.\n"
              "        Fix: run `claude setup-token` in a terminal, then `agentctl auth set-token`.")


# ---------------------------------------------------------------- agents

def cmd_new(a) -> None:
    if not core.NAME_RE.match(a.name):
        sys.exit("name must be lowercase letters, digits and dashes (max 40)")
    d = core.agent_dir(a.name)
    if (d / "agent.json").exists():
        sys.exit(f"agent '{a.name}' already exists")
    d.mkdir(parents=True, exist_ok=True)
    cfg = dict(core.DEFAULTS)
    cfg["schedule"] = [{"days": "daily", "time": "08:00"}]
    if a.script:
        cfg["mode"] = "hybrid"
        cfg["script"] = f"script.{a.script}"
        p = d / cfg["script"]
        p.write_text(SCRIPT_TEMPLATES[a.script], encoding="utf-8")
        if a.script == "sh":
            p.chmod(0o755)
    core.save_agent(a.name, {**cfg, "name": a.name})
    (d / "memory.md").write_text("", encoding="utf-8")
    print(f"created {d}")


def cmd_install(a) -> None:
    from scheduler import install_agent, install_reconcile
    sync_engine()
    for n in _names(a):
        cfg = core.load_agent(n)
        errs = core.validate_agent(cfg)
        if errs:
            sys.exit(f"{n}: invalid config:\n  - " + "\n  - ".join(errs))
        state = core.load_state(n)
        if not state.get("last_slot_handled"):
            state["last_slot_handled"] = core.iso(core.now())  # slots before install are not "missed"
            core.save_state(n, state)
        install_agent(cfg)
        nxt = core.next_slot(cfg["schedule"], core.now())
        print(f"installed {n}: {core.describe_schedule(cfg['schedule'])}"
              f"{' [inevitable]' if cfg['inevitable'] else ''}"
              f"{'' if cfg['enabled'] else ' [paused]'}; next run {core.iso(nxt) if cfg['enabled'] else '-'}")
    install_reconcile()


def cmd_set_enabled(a, enabled: bool) -> None:
    from scheduler import set_enabled, install_agent, task_info
    tasks = task_info()
    for n in _names(a):
        cfg = core.load_agent(n)
        cfg["enabled"] = enabled
        core.save_agent(n, cfg)
        if enabled:
            # skip slots that passed while paused: they are not "missed"
            state = core.load_state(n)
            state["last_slot_handled"] = core.iso(core.now())
            core.save_state(n, state)
        if n in tasks or core.IS_MAC:
            (install_agent if core.IS_MAC else set_enabled)(cfg)
        print(f"{n} {'resumed' if enabled else 'paused'}"
              + ("" if enabled or not core.running_pid(n) else " (a run is in progress; `kill` it to stop it now)"))


def cmd_kill(a) -> None:
    names = _names(a)
    any_running = False
    for n in names:
        pid = core.running_pid(n)
        if not pid:
            if not a.all:
                print(f"{n} is not running")
            continue
        any_running = True
        if core.IS_WIN:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            try:
                os.killpg(pid, signal.SIGTERM)
                for _ in range(30):
                    if not core.pid_alive(pid):
                        break
                    time.sleep(0.1)
                else:
                    os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        cur_path = core.agent_dir(n) / ".current.json"
        cur = core.read_json(cur_path, {}) or {}
        if cur.get("run_dir"):
            out = core.agent_dir(n) / "runs" / cur["run_dir"] / "output.md"
            if not out.exists():
                out.write_text("Stopped by user.", encoding="utf-8")
        core.append_run(n, {"status": "stopped", "trigger": cur.get("trigger"), "started": cur.get("started"),
                            "scheduled_for": cur.get("scheduled_for"), "ended": core.iso(core.now()),
                            "run_dir": cur.get("run_dir")})
        state = core.load_state(n)
        state.update({"last_run": cur.get("started"), "last_status": "stopped"})
        core.save_state(n, state)
        cur_path.unlink(missing_ok=True)
        core.run_lock_path(n).unlink(missing_ok=True)
        print(f"{n} stopped")
    if a.all and not any_running:
        print("no agent is running")


def cmd_run(a) -> None:
    core.load_agent(a.name)
    if core.running_pid(a.name):
        sys.exit(f"{a.name} is already running")
    if a.bg:
        s = core.settings()
        kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if core.IS_WIN:
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            py = s.get("pythonw_path") or s["python_path"]
        else:
            kw["start_new_session"] = True
            py = s["python_path"]
        subprocess.Popen([py, str(Path(__file__).resolve()), "run", a.name, "--trigger", a.trigger], **kw)
        print(f"{a.name} started in the background; see `status` and `logs {a.name}`")
        return
    import runner
    code = runner.run(a.name, a.trigger)
    last = (core.read_runs(a.name, 1) or [{}])[-1]
    print(json.dumps(last, ensure_ascii=False))
    if last.get("run_dir"):
        out = core.agent_dir(a.name) / "runs" / last["run_dir"] / "output.md"
        if out.exists():
            print("--- output ---\n" + out.read_text(encoding="utf-8"))
    sys.exit(code)


def cmd_remove(a) -> None:
    from scheduler import uninstall
    if core.running_pid(a.name):
        cmd_kill(argparse.Namespace(name=a.name, all=False))
    print("job removed" if uninstall(a.name) else "no job was registered")
    if a.delete_data:
        shutil.rmtree(core.agent_dir(a.name), ignore_errors=True)
        print(f"deleted {core.agent_dir(a.name)}")


def _short(iso_s: str | None) -> str:
    if not iso_s:
        return "-"
    d = core.parse_iso(iso_s)
    today = core.now().date()
    if d.date() == today:
        return d.strftime("today %H:%M")
    if (d.date() - today).days == 1:
        return d.strftime("tomorrow %H:%M")
    return d.strftime("%a %d %b %H:%M")


def cmd_status(a) -> None:
    from scheduler import task_info, RECONCILE
    tasks = task_info()
    names = core.agent_names()
    if not names:
        print(f"no agents yet (data folder: {core.HOME})")
        return
    rows = [("AGENT", "STATE", "SCHEDULE", "NEXT", "LAST RUN", "DELIVERS TO")]
    for n in names:
        cfg = core.load_agent(n)
        st = core.load_state(n)
        pid = core.running_pid(n)
        if pid:
            cur = core.read_json(core.agent_dir(n) / ".current.json", {}) or {}
            state = f"RUNNING since {_short(cur.get('started'))[-5:]}"
        elif not cfg["enabled"]:
            state = "paused"
        elif n not in tasks:
            state = "NOT INSTALLED"
        else:
            state = "scheduled"
        sched = core.describe_schedule(cfg["schedule"]) + (" (inevitable)" if cfg["inevitable"] else "")
        nxt = _short(core.iso(core.next_slot(cfg["schedule"], core.now()))) if cfg["enabled"] and n in tasks else "-"
        last = f"{_short(st.get('last_run'))} {st.get('last_status') or ''}".strip()
        rows.append((n, state, sched, nxt, last, ",".join(cfg["deliver"]) or "file only"))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for i, r in enumerate(rows):
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())
        if i == 0:
            print("  ".join("-" * w for w in widths))
    if RECONCILE not in tasks:
        print("\nwarning: login/wake job missing; run `setup`")


def cmd_logs(a) -> None:
    for r in core.read_runs(a.name, a.n):
        print(json.dumps(r, ensure_ascii=False))


def cmd_memory(a) -> None:
    if a.shared:
        text = core.read_shared()
        print(f"[shared memory: {core.word_count(text)}/{core.SHARED_MEMORY_MAX_WORDS} words]\n{text}")
    else:
        if not a.name:
            sys.exit("give an agent name or --shared")
        cfg = core.load_agent(a.name)
        text = core.read_memory(a.name)
        print(f"[{a.name} memory: {core.word_count(text)}/{cfg['memory_max_words']} words]\n{text}")


def cmd_reconcile(a) -> None:
    import runner
    runner.reconcile()


def cmd_channels(a) -> None:
    import notify
    path = core.CONFIG / "channels.json"
    chans = notify.load_channels()
    if a.action == "list":
        for k, v in chans.items():
            print(f"{k}: {v.get('type')}")
        if not chans:
            print(f"no channels; add with `channels add` or edit {path}")
    elif a.action == "test":
        notify.send(a.arg, "Test message from agent-maker.", subject="[agent-maker] test")
        print(f"sent to {a.arg}")
    elif a.action == "add":
        if not a.type:
            sys.exit("--type telegram|smtp|discord|slack|whatsapp is required")
        entry = {"type": a.type}
        for kv in a.set or []:
            k, _, v = kv.partition("=")
            entry[k] = int(v) if v.isdigit() and k == "port" else v
        chans[a.arg] = entry
        core.write_json(path, chans)
        if not core.IS_WIN:
            path.chmod(0o600)
        print(f"saved channel {a.arg} in {path}")
    elif a.action == "telegram-chat-id":
        found = notify.telegram_chat_ids(a.arg)
        print(json.dumps(found, indent=2) if found else "no chats yet: send your bot a message first, then retry")


def cmd_auth(a) -> None:
    path = core.CONFIG / "auth.json"
    auth = core.read_json(path, {}) or {}
    if a.action in ("set-token", "set-api-key"):
        value = a.value
        if not value:
            import getpass
            value = getpass.getpass("paste it (hidden): ").strip()
        if not value:
            sys.exit("nothing entered")
        auth = {"oauth_token": value} if a.action == "set-token" else {"api_key": value}
        core.write_json(path, auth)
        if not core.IS_WIN:
            path.chmod(0o600)
        print(f"saved; scheduled runs will use this {'token' if a.action == 'set-token' else 'API key'}")
    elif a.action == "clear":
        path.unlink(missing_ok=True)
        print("cleared; runs fall back to the normal Claude login, which can expire")
    else:
        kind = "long-lived token" if auth.get("oauth_token") else "API key" if auth.get("api_key") else None
        print(f"runs use: {kind}" if kind else
              "runs use: your normal Claude login. It can expire; run `claude setup-token` in a terminal, "
              "then `auth set-token` to make runs reliable.")


def cmd_doctor(a) -> None:
    from scheduler import task_info, RECONCILE
    s = core.settings()
    ok = True
    keys = ["claude_path", "python_path"] + (["pythonw_path"] if core.IS_WIN else [])
    for key in keys:
        exists = bool(s.get(key)) and Path(s[key]).exists()
        ok &= exists
        print(f"{'OK ' if exists else 'BAD'} {key}: {s.get(key)}")
    auth = core.read_json(core.CONFIG / "auth.json", {}) or {}
    print(f"{'OK ' if auth else 'WARN'} unattended auth: "
          + ("configured" if auth else "none; normal login can expire (claude setup-token, then auth set-token)"))
    synced = (core.ENGINE / "agentctl.py").exists()
    print(f"{'OK ' if synced else 'BAD'} engine installed in {core.ENGINE}")
    ok &= synced
    tasks = task_info()
    print(f"{'OK ' if RECONCILE in tasks else 'BAD'} login/wake job registered")
    ok &= RECONCILE in tasks
    for n in core.agent_names():
        cfg = core.load_agent(n)
        errs = core.validate_agent(cfg)
        reg = n in tasks or not cfg["enabled"]
        good = not errs and reg
        ok &= good
        print(f"{'OK ' if good else 'BAD'} agent {n}: {'registered' if n in tasks else 'paused' if not cfg['enabled'] else 'not registered'}"
              + ("; " + "; ".join(errs) if errs else ""))
        words = core.word_count(core.read_memory(n))
        if words > cfg["memory_max_words"]:
            print(f"BAD   memory {words}/{cfg['memory_max_words']} words")
    print("all good" if ok else "problems found (run `setup`, then `install --all`)")


def main() -> None:
    ap = argparse.ArgumentParser(prog="agentctl")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup")
    sub.add_parser("status", aliases=["list", "ls"])
    p = sub.add_parser("new"); p.add_argument("name"); p.add_argument("--script", choices=list(SCRIPT_TEMPLATES))
    for cmd, aliases in (("install", []), ("kill", ["stop"]), ("pause", ["disable"]), ("resume", ["enable"])):
        p = sub.add_parser(cmd, aliases=aliases)
        p.add_argument("name", nargs="?")
        p.add_argument("--all", action="store_true")
    p = sub.add_parser("run"); p.add_argument("name"); p.add_argument("--bg", action="store_true")
    p.add_argument("--trigger", default="manual", choices=["manual", "schedule"])
    p = sub.add_parser("remove", aliases=["delete"]); p.add_argument("name"); p.add_argument("--delete-data", action="store_true")
    p = sub.add_parser("logs"); p.add_argument("name"); p.add_argument("-n", type=int, default=10)
    p = sub.add_parser("memory"); p.add_argument("name", nargs="?"); p.add_argument("--shared", action="store_true")
    sub.add_parser("reconcile")
    p = sub.add_parser("channels")
    p.add_argument("action", choices=["list", "test", "add", "telegram-chat-id"])
    p.add_argument("arg", nargs="?")
    p.add_argument("--type", choices=["telegram", "smtp", "discord", "slack", "whatsapp"])
    p.add_argument("--set", action="append", metavar="KEY=VALUE")
    p = sub.add_parser("auth")
    p.add_argument("action", choices=["set-token", "set-api-key", "status", "clear"])
    p.add_argument("value", nargs="?")
    sub.add_parser("doctor")
    a = ap.parse_args()

    canon = {"list": "status", "ls": "status", "stop": "kill", "disable": "pause", "enable": "resume", "delete": "remove"}
    handlers = {
        "setup": cmd_setup, "status": cmd_status, "new": cmd_new, "install": cmd_install,
        "kill": cmd_kill, "pause": lambda a: cmd_set_enabled(a, False), "resume": lambda a: cmd_set_enabled(a, True),
        "run": cmd_run, "remove": cmd_remove, "logs": cmd_logs, "memory": cmd_memory,
        "reconcile": cmd_reconcile, "channels": cmd_channels, "auth": cmd_auth, "doctor": cmd_doctor,
    }
    try:
        if core.ENGINE.exists() and a.cmd != "setup":
            sync_engine()  # keep the stable copy in step with the plugin (no-op when run from it)
        handlers[canon.get(a.cmd, a.cmd)](a)
    except SystemExit:
        raise
    except Exception:
        core.log_exception(f"agentctl {' '.join(sys.argv[1:])}")
        raise


if __name__ == "__main__":
    main()
