"""agency control CLI (Windows and macOS).

  agency [--ns <namespace>] <command> ...
  Each namespace is a separate agent system (own agents, hub, channels, shared memory, OS jobs).
  Without --ns the command acts on the default namespace.

  setup                               install/refresh the engine in ~/.agency, the login job and the hub
  status [--plain]                    panel: agents, running now?, triggers, queue, next/last run, outputs
  graph                               how agents, channels and outputs are wired together
  new <name> [--script py|ps1|js|sh]  scaffold an agent folder
  install <name> | --all              validate and (re)register (schedule -> OS job; the rest -> hub)
  triggers <name>                     the agent's trigger table (numbered rows)
  triggers <name> add <json> | remove <n> [n ...] | at <YYYY-MM-DDTHH:MM> [--payload X]
                                      edit it; the OS job is re-registered
  run <name> [--bg] [--input X]       run now (queued if busy); --input becomes the trigger payload
  run <name> --dry-run [--no-claude]  run without effects: sends, outputs, pings, memory and trigger
                                      edits are listed, not done; --no-claude stops at Claude's prompt
  ping <name> --payload X [--from A]  queue a run as if agent A pinged it
  kill <name> | --all                 stop a run in progress (alias: stop)
  pause <name> | --all                stop future runs and event processing (alias: disable)
  resume <name> | --all               re-enable (alias: enable)
  queue <name> [--clear]              show or drop queued events
  remove <name> [--delete-data]       unregister; optionally delete the agent's folder
  logs <name> [-n 10] | output <name> | memory <name> | memory --shared
  channels list | test <ch> | add <ch> --type T --set k=v ... | telegram-chat-id <token>
  webhook <name>                      URL and token to trigger an agent over HTTP
  tunnel on | off | status            public URL for webhooks via cloudflared (quick tunnel)
  google set-key <file.json> | status service account for Sheets/Docs
  deps                                pip-install optional packages the agents need
  auth set-token | set-api-key | status | clear   credentials for unattended runs (hidden prompt)
  namespaces                          every namespace: data folder, agents, hub, webhook port
  doctor                              health check
  teardown                            stop everything and remove all OS jobs (keeps ~/.agency data)
  hub | login | drain <name> | reconcile          (used by the OS jobs)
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


def _take_namespace() -> None:
    """`--ns <name>` (or `--ns=<name>`) before the command picks the namespace. It must be read
    before core is imported, because core derives every path from it."""
    args = sys.argv[1:]
    if args and args[0] == "--ns":
        if len(args) < 2:
            sys.exit("--ns needs a namespace name")
        os.environ["AGENCY_NS"] = args[1]
        del sys.argv[1:3]
    elif args and args[0].startswith("--ns="):
        os.environ["AGENCY_NS"] = args[0][5:]
        del sys.argv[1]


_take_namespace()

import core  # noqa: E402

SCRIPT_TEMPLATES = {
    "py": '''"""Deterministic part of the agent. Do here everything that does not need judgment."""
import agencykit as ak

ev = ak.event()        # what woke the agent (type, payload, text...)
inp = ak.inputs()      # inputs fetched by the engine (see agent.json "inputs")

data = "replace with real work: fetch, compute, check files..."

# Records for logs/folders/sheets/'always' agents:
# ak.emit([{"title": "...", "url": "..."}])

# Nothing needs Claude? Finish here (message is delivered; empty = silent):
# ak.done("All good.")

# Otherwise hand the rest to Claude (hybrid mode):
ak.handoff(f"Data collected:\\n{data}")
''',
    "ps1": '''# Deterministic part of the agent (Windows). stdout becomes the result (script mode)
# or Claude's context (hybrid mode). The trigger and inputs are in $env:RUN_DIR\\event.json / inputs.json.
Write-Output "replace with real work"
''',
    "sh": '''#!/bin/sh
# Deterministic part of the agent (macOS). stdout becomes the result (script mode)
# or Claude's context (hybrid mode). The trigger and inputs are in $RUN_DIR/event.json / inputs.json.
echo "replace with real work"
''',
    "js": '''// Deterministic part of the agent. stdout becomes the result (script mode)
// or Claude's context (hybrid mode). Trigger/inputs: process.env.RUN_DIR + "/event.json" / "inputs.json".
console.log("replace with real work");
''',
}
RESERVED = {"hub", "login", "reconcile"}
OPTIONAL_DEPS = {"websocket": "websocket-client", "googleapiclient": "google-api-python-client",
                 "google.oauth2": "google-auth"}


# ---------------------------------------------------------------- engine install

def sync_engine() -> bool:
    """Copy this engine into ~/.agency/engine when running from elsewhere (the plugin).
    OS jobs point at that stable copy. Returns True if files changed."""
    if core.ENGINE.exists() and core.SOURCE_ENGINE == core.ENGINE.resolve():
        return False  # already running from the installed copy
    core.ENGINE.mkdir(parents=True, exist_ok=True)
    changed = False
    names = set()
    for src in core.SOURCE_ENGINE.glob("*.py"):
        names.add(src.name)
        dst = core.ENGINE / src.name
        if not dst.exists() or dst.read_bytes() != src.read_bytes():
            shutil.copy2(src, dst)
            changed = True
    for old in core.ENGINE.glob("*.py"):  # files removed or renamed in this version
        if old.name not in names:
            old.unlink()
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


def _parse_value(v: str | None):
    if v is None:
        return None
    try:
        return json.loads(v)
    except json.JSONDecodeError:
        return v


def _restart_hub() -> None:
    """Start the hub if it is down. A running hub restarts itself within ~10 s when agent config,
    channels, settings or engine code change (it watches their timestamps)."""
    core.ensure_hub()


def _kill_tree(pid: int) -> None:
    if core.IS_WIN:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        return
    try:
        os.killpg(pid, signal.SIGTERM)
        for _ in range(30):
            if not core.pid_alive(pid):
                return
            time.sleep(0.1)
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def cmd_setup(a) -> None:
    from scheduler import install_reconcile, install_agent
    changed = sync_engine()
    for d in (core.AGENTS, core.SHARED, core.CONFIG, core.LOGS, core.QUEUE):
        d.mkdir(parents=True, exist_ok=True)
    if not core.SHARED_MEMORY.exists():
        core.SHARED_MEMORY.write_text("", encoding="utf-8")
    s = core.settings()
    install_reconcile()
    for n in core.agent_names():  # re-register so jobs pick up current python/claude paths
        cfg = core.load_agent(n)
        if not core.validate_agent(cfg):
            install_agent(cfg)
    _restart_hub()
    print(f"agency {core.VERSION} ready in {core.HOME}{' (engine updated)' if changed else ''}")
    print(f"claude: {s.get('claude_path') or 'NOT FOUND - install Claude Code and log in'}")
    print(f"python: {s['python_path']}")
    print("hub:    started (listens for messages, files and webhooks; starts queued agents)")
    if not core.DEFAULT_NS:
        print(f"namespace: {core.NS} (webhook port {s['webhook_port']})")
    if not core.auth():
        print("auth:   none yet. Your normal Claude login can expire, and unattended runs would then fail.\n"
              "        Fix: run `claude setup-token` in a terminal, then `agency auth set-token`.")


# ---------------------------------------------------------------- agents

def cmd_new(a) -> None:
    if not core.NAME_RE.match(a.name) or a.name in RESERVED:
        sys.exit(f"name must be lowercase letters, digits and dashes (max 40), not {sorted(RESERVED)}")
    d = core.agent_dir(a.name)
    if (d / "agent.json").exists():
        sys.exit(f"agent '{a.name}' already exists")
    d.mkdir(parents=True, exist_ok=True)
    cfg = json.loads(json.dumps(core.DEFAULTS))
    cfg["triggers"] = [{"type": "schedule", "days": "daily", "time": "08:00"}]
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
        if core.triggers_of(cfg, "webhook"):
            core.webhook_token(n, create=True)
        install_agent(cfg)
        nxt = core.next_slot(core.schedule_of(cfg), core.now())
        print(f"installed {n}: triggers: {core.describe_triggers(cfg)}; outputs: {core.describe_outputs(cfg)}"
              f"{'' if cfg['enabled'] else ' [paused]'}" + (f"; next scheduled run {core.iso(nxt)}" if nxt else ""))
    install_reconcile()
    _restart_hub()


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
        q = len(core.queue_files(n))
        print(f"{n} {'resumed' if enabled else 'paused'}"
              + (" (a run is in progress; `kill` it to stop it now)" if not enabled and core.running_pid(n) else "")
              + (f" ({q} queued event(s) {'will run now' if enabled else 'wait; `queue ' + n + ' --clear` drops them'})"
                 if q else ""))
        if enabled:
            core.kick(n)


def cmd_kill(a) -> None:
    any_running = False
    for n in _names(a):
        pid = core.running_pid(n)
        if not pid:
            if not a.all:
                print(f"{n} is not running")
            continue
        any_running = True
        _kill_tree(pid)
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
        q = len(core.queue_files(n))
        print(f"{n} stopped" + (f"; {q} queued event(s) remain (`queue {n} --clear` drops them, "
                                 f"`pause {n}` holds them)" if q else ""))
    if a.all and not any_running:
        print("no agent is running")


def _dry_run(a) -> None:
    import runner
    core.DRY_RUN = True
    os.environ["AGENCY_DRY_RUN"] = "1"  # for the script and Claude's tools
    if a.no_claude:
        os.environ["AGENCY_DRY_NO_CLAUDE"] = "1"
    code = runner.dry_run(a.name, {"type": "manual", "payload": _parse_value(a.input)})
    d = sorted((core.agent_dir(a.name) / "runs").glob("*-dry"))[-1]
    entry = core.read_json(d / "dry_run.json", {}) or {}
    print(f"DRY RUN of {a.name}: {entry.get('status')}" + (" (" + entry["error"].strip().splitlines()[-1][:200] + ")" if entry.get("error") else "")
          + (f", cost ${entry['cost_usd']:.3f}" if isinstance(entry.get("cost_usd"), (int, float)) else ""))
    notes = d / "dry_run.txt"
    print("\nwould have done:\n" + ("".join(f"  - {l}\n" for l in notes.read_text(encoding="utf-8").splitlines())
                                     if notes.exists() else "  nothing\n"))
    out = d / "output.md"
    if out.exists():
        print("--- output ---\n" + out.read_text(encoding="utf-8"))
    print(f"\nfiles: {d}")
    sys.exit(code)


def cmd_run(a) -> None:
    core.load_agent(a.name)
    if a.dry_run:
        if a.bg or a.trigger == "schedule":
            sys.exit("--dry-run runs in the foreground as a manual run")
        return _dry_run(a)
    if a.no_claude:
        sys.exit("--no-claude only works with --dry-run")
    if a.bg:
        args = ["run", a.name, "--trigger", a.trigger] + (["--input", a.input] if a.input else [])
        core.spawn_agency(*args)
        print(f"{a.name} started in the background; see `status` and `logs {a.name}`")
        return
    import runner
    event = {"type": "schedule"} if a.trigger == "schedule" else {"type": "manual", "payload": _parse_value(a.input)}
    before = len(core.read_runs(a.name, 10 ** 6))
    busy = bool(core.running_pid(a.name))
    code = runner.run(a.name, event)
    if a.trigger == "schedule":
        core.ensure_hub()  # OS jobs double as a watchdog for the hub
        sys.exit(code)
    if busy:
        print(f"{a.name} is busy; the run was queued and starts when the current one ends")
        return
    runs = core.read_runs(a.name, 10 ** 6)[before:]
    for r in runs:
        print(json.dumps(r, ensure_ascii=False))
        out = core.agent_dir(a.name) / "runs" / str(r.get("run_dir")) / "output.md"
        if r.get("run_dir") and out.exists():
            print("--- output ---\n" + out.read_text(encoding="utf-8"))
    sys.exit(code)


def cmd_triggers(a) -> None:
    cfg = core.load_agent(a.name)
    try:
        if a.action == "add":
            if not a.args:
                sys.exit("give a row as JSON, e.g. '{\"type\": \"schedule\", \"time\": \"09:00\"}'")
            row = json.loads(" ".join(a.args))
            cfg = core.edit_triggers(a.name, add=row if isinstance(row, list) else [row])
        elif a.action == "remove":
            cfg = core.edit_triggers(a.name, remove=[int(n) for n in a.args])
        elif a.action == "at":
            if not a.args:
                sys.exit("give a time: YYYY-MM-DDTHH:MM (local)")
            row = {"type": "schedule", "at": a.args[0]}
            if a.payload is not None:
                row["payload"] = _parse_value(a.payload)
            cfg = core.edit_triggers(a.name, add=[row])
    except (ValueError, json.JSONDecodeError) as e:
        sys.exit(f"not changed: {e}")
    print(core.trigger_table(cfg))


def cmd_ping(a) -> None:
    core.load_agent(a.name)
    evs = core.ping_agent(a.source or "manual", a.name, _parse_value(a.payload), batch="item" if a.each else "list")
    print(f"queued {len(evs)} event(s) for {a.name}")


def cmd_drain(a) -> None:
    import runner
    runner.drain(a.name)


def cmd_queue(a) -> None:
    files = core.queue_files(a.name)
    if a.clear:
        for f in files:
            f.unlink(missing_ok=True)
        print(f"dropped {len(files)} queued event(s) of {a.name}")
        return
    if not files:
        print(f"{a.name}: queue empty")
    for f in files:
        ev = core.read_json(f, {}) or {}
        pl = json.dumps(ev.get("payload"), ensure_ascii=False)
        print(f"{ev.get('created')}  {ev.get('type'):9} from {ev.get('source') or ev.get('channel') or '-'}"
              f"  {pl[:100] if ev.get('payload') is not None else ev.get('text', '')[:100]}")


def cmd_remove(a) -> None:
    from scheduler import uninstall
    if core.running_pid(a.name):
        cmd_kill(argparse.Namespace(name=a.name, all=False))
    print("job removed" if uninstall(a.name) else "no OS job was registered")
    shutil.rmtree(core.queue_dir(a.name), ignore_errors=True)
    if a.delete_data:
        shutil.rmtree(core.agent_dir(a.name), ignore_errors=True)
        print(f"deleted {core.agent_dir(a.name)}")
    _restart_hub()


# ---------------------------------------------------------------- panels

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


def _hub_line() -> str:
    pid = core.hub_pid()
    if not pid:
        return "hub: NOT RUNNING (message, file and webhook triggers are inactive; run `setup`)"
    h = core.read_json(core.HUB_STATE, {}) or {}
    bits = [f"hub: running since {_short(h.get('started'))}"]
    ls = h.get("listeners") or []
    if ls:
        bad = [l["name"] for l in ls if not str(l["status"]).startswith(("listening", "starting"))]
        bits.append(f"{len(ls)} listener(s)" + (f", failing: {', '.join(bad)}" if bad else ""))
    if h.get("watching"):
        bits.append(f"watching {h['watching']} folder(s)")
    if h.get("webhook"):
        bits.append(f"webhook {h['webhook']}")
    if h.get("tunnel_url"):
        bits.append(f"tunnel {h['tunnel_url']}")
    return " | ".join(bits)


def cmd_status(a) -> None:
    from scheduler import task_info, RECONCILE
    tasks = task_info()
    names = core.agent_names()
    if not core.DEFAULT_NS:
        print(f"namespace: {core.NS}")
    if not names:
        print(f"no agents yet (data folder: {core.HOME})")
        print(_hub_line())
        return
    rows = [("AGENT", "STATE", "TRIGGERS", "QUEUE", "NEXT", "LAST RUN", "OUTPUTS")]
    for n in names:
        cfg = core.load_agent(n)
        st = core.load_state(n)
        sched = core.schedule_of(cfg)
        if core.running_pid(n):
            cur = core.read_json(core.agent_dir(n) / ".current.json", {}) or {}
            state = f"RUNNING since {_short(cur.get('started'))[-5:]}"
        elif not cfg["enabled"]:
            state = "paused"
        elif sched and n not in tasks:
            state = "NOT INSTALLED"
        else:
            state = "ready"
        nxt = _short(core.iso(core.next_slot(sched, core.now()))) if cfg["enabled"] and sched and n in tasks else "-"
        last = f"{_short(st.get('last_run'))} {st.get('last_status') or ''}".strip()
        q = len(core.queue_files(n))
        rows.append((n, state, core.describe_triggers(cfg), str(q) if q else "-", nxt, last, core.describe_outputs(cfg)))
    if getattr(a, "plain", False):
        for r in rows[1:]:
            print(f"{r[0]}: {r[1]}; last {r[5]}; next {r[4]}" + (f"; {r[3]} queued" if r[3] != "-" else ""))
        print(_hub_line())
        if core.auth_warning():
            print(f"warning: {core.auth_warning()}")
        return
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for i, r in enumerate(rows):
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())
        if i == 0:
            print("  ".join("-" * w for w in widths))
    print("\n" + _hub_line())
    if RECONCILE not in tasks:
        print("warning: login job missing; run `setup`")
    if core.auth_warning():
        print(f"warning: {core.auth_warning()}")


def cmd_graph(a) -> None:
    lines = []
    for n in core.agent_names():
        cfg = core.load_agent(n)
        for t in cfg["triggers"]:
            k = t["type"]
            if k == "message":
                lines.append(f"[{t['channel']}] --message--> {n}")
            elif k == "file":
                lines.append(f"[folder {t['path']}] --file--> {n}")
            elif k in ("schedule", "startup", "webhook"):
                lines.append(f"[{k}{' ' + t['time'] if k == 'schedule' else ''}] --> {n}")
        for i, inp in enumerate(cfg["inputs"]):
            src = inp.get("url") or inp.get("path") or (f"{inp.get('agent')}/{inp.get('log')}" if inp["type"] == "log" else inp.get("spreadsheet_id"))
            lines.append(f"  {n} <--input {core.input_name(inp, i)}-- {inp['type']} {src}")
        for o in cfg["outputs"]:
            if o["type"] == "agent":
                lines.append(f"{n} --{o.get('mode', 'agent')}/{o.get('batch', 'item')}--> {o['agent']}")
            else:
                lines.append(f"{n} --> {core.output_name(o)}")
    print("\n".join(lines) or "no agents")


def cmd_logs(a) -> None:
    for r in core.read_runs(a.name, a.n):
        print(json.dumps(r, ensure_ascii=False))


def cmd_output(a) -> None:
    runs = sorted((core.agent_dir(a.name) / "runs").glob("*/output.md"))
    if not runs:
        sys.exit(f"{a.name} has no runs yet")
    print(f"[{runs[-1].parent.name}]\n{runs[-1].read_text(encoding='utf-8')}")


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


# ---------------------------------------------------------------- system jobs

def cmd_hub(a) -> None:
    import hub
    sys.exit(hub.main())


def cmd_login(a) -> None:
    import runner
    runner.login()


def cmd_reconcile(a) -> None:
    import runner
    runner.reconcile()


# ---------------------------------------------------------------- integrations

def cmd_channels(a) -> None:
    import notify
    path = core.CONFIG / "channels.json"
    chans = notify.load_channels()
    if a.action == "list":
        for k, v in chans.items():
            two_way = " (two-way)" if core._can_receive(v) else ""
            print(f"{k}: {v.get('type')}{two_way}")
        if not chans:
            print(f"no channels; add with `channels add` or edit {path}")
    elif a.action == "test":
        notify.send(a.arg, "Test message from agency.", subject="[agency] test")
        print(f"sent to {a.arg}")
    elif a.action == "add":
        if not a.type:
            sys.exit("--type telegram|smtp|discord|slack|whatsapp is required")
        entry = dict(chans.get(a.arg, {}), type=a.type)
        for kv in a.set or []:
            k, _, v = kv.partition("=")
            if k.endswith("_ids"):
                entry[k] = [x.strip() for x in v.split(",") if x.strip()]
            elif k.endswith("port") and v.isdigit():
                entry[k] = int(v)
            else:
                entry[k] = v
        chans[a.arg] = entry
        core.write_json(path, chans)
        if not core.IS_WIN:
            path.chmod(0o600)
        print(f"saved channel {a.arg} in {path}" + (" (two-way)" if core._can_receive(entry) else ""))
    elif a.action == "telegram-chat-id":
        found = notify.telegram_chat_ids(a.arg)
        print(json.dumps(found, indent=2) if found else "no chats yet: send your bot a message first, then retry")


def cmd_webhook(a) -> None:
    cfg = core.load_agent(a.name)
    if not core.triggers_of(cfg, "webhook"):
        sys.exit(f"{a.name} has no webhook trigger; add {{\"type\": \"webhook\"}} to its triggers and install")
    tok = core.webhook_token(a.name, create=True)
    port = int(core.settings().get("webhook_port", 8787))
    print(f"local:  POST http://127.0.0.1:{port}/hook/{a.name}   header X-Agent-Token: {tok}")
    url = (core.read_json(core.HUB_STATE, {}) or {}).get("tunnel_url")
    if url and url.startswith("https://"):
        print(f"public: POST {url}/hook/{a.name}?token={tok}   (quick-tunnel URL changes when the hub restarts)")
    print("body: any JSON (or text); it becomes the run's trigger payload")


def cmd_tunnel(a) -> None:
    s = core.settings()
    if a.action == "status":
        url = (core.read_json(core.HUB_STATE, {}) or {}).get("tunnel_url")
        print(f"tunnel: {'on' if s.get('tunnel') else 'off'}" + (f", {url}" if url else ""))
        return
    if a.action == "on" and not shutil.which("cloudflared"):
        sys.exit("cloudflared is not installed. Windows: `winget install Cloudflare.cloudflared`; "
                 "macOS: `brew install cloudflared`. Then run this again.")
    s["tunnel"] = a.action == "on"
    core.write_json(core.CONFIG / "settings.json", s)
    _restart_hub()
    print(f"tunnel {a.action}; the hub restarted" + ("; `tunnel status` shows the URL in a few seconds" if s["tunnel"] else ""))


def cmd_google(a) -> None:
    import google_io
    if a.action == "set-key":
        src = Path(a.file or "").expanduser()
        data = core.read_json(src) if src.exists() else None
        if not data or data.get("type") != "service_account":
            sys.exit("give the service account key JSON downloaded from Google Cloud (IAM > Service accounts > Keys)")
        shutil.copy2(src, google_io.KEY)
        if not core.IS_WIN:
            google_io.KEY.chmod(0o600)
        print(f"saved. Share each Sheet/Doc (Editor) with: {data['client_email']}")
    else:
        e = google_io.client_email()
        print(f"service account: {e}" if e else "no Google key (google set-key <file.json>)")


def _needed_deps() -> dict[str, str]:
    need = {}
    chans = core.channels_config()
    for n in core.agent_names():
        cfg = core.load_agent(n)
        for ch in core.message_channels(cfg):
            if chans.get(ch, {}).get("type") in ("slack", "discord"):
                need["websocket"] = OPTIONAL_DEPS["websocket"]
        if any(x["type"] in ("sheet", "doc") for x in cfg["outputs"] + cfg["inputs"]):
            need["googleapiclient"] = OPTIONAL_DEPS["googleapiclient"]
            need["google.oauth2"] = OPTIONAL_DEPS["google.oauth2"]
    return need


def _missing(mods: dict[str, str]) -> list[str]:
    import importlib.util
    out = []
    for mod, pkg in mods.items():
        try:
            found = importlib.util.find_spec(mod) is not None
        except ModuleNotFoundError:
            found = False
        if not found:
            out.append(pkg)
    return sorted(set(out))


def cmd_deps(a) -> None:
    mods = OPTIONAL_DEPS if a.all else _needed_deps()
    missing = _missing(mods)
    if not missing:
        print("all needed packages are installed")
        return
    py = core.settings()["python_path"]
    print(f"installing into {py}: {' '.join(missing)}")
    sys.exit(subprocess.run([py, "-m", "pip", "install", "--user", *missing]).returncode)


def cmd_auth(a) -> None:
    path = core.CONFIG / "auth.json"
    auth = core.read_json(path, {}) or {}
    inherited = not auth and bool(core.auth())
    if a.action == "status" and inherited:
        auth = core.auth()
    if a.action in ("set-token", "set-api-key"):
        value = a.value
        if not value:
            import getpass
            value = getpass.getpass("paste it (hidden): ").strip()
        if not value:
            sys.exit("nothing entered")
        auth = ({"oauth_token": value, "set": core.iso(core.now())} if a.action == "set-token"
                else {"api_key": value})
        core.write_json(path, auth)
        if not core.IS_WIN:
            path.chmod(0o600)
        print(f"saved; unattended runs will use this {'token' if a.action == 'set-token' else 'API key'}")
    elif a.action == "clear":
        path.unlink(missing_ok=True)
        core.auth_state_path().unlink(missing_ok=True)
        print("cleared; runs fall back to the normal Claude login, which can expire")
    else:
        kind = "long-lived token" if auth.get("oauth_token") else "API key" if auth.get("api_key") else None
        print(f"runs use: {kind}{' (from the default namespace)' if inherited else ''}" if kind else
              "runs use: your normal Claude login. It can expire; run `claude setup-token` in a terminal, "
              "then `auth set-token` to make runs reliable.")


def cmd_doctor(a) -> None:
    from scheduler import task_info, RECONCILE
    s = core.settings()
    ok = True

    def line(good: bool, text: str, warn: bool = False) -> None:
        nonlocal ok
        ok &= good or warn
        print(f"{'OK  ' if good else 'WARN' if warn else 'BAD '} {text}")

    for key in ["claude_path", "python_path"] + (["pythonw_path"] if core.IS_WIN else []):
        line(bool(s.get(key)) and Path(s[key]).exists(), f"{key}: {s.get(key)}")
    auth = core.auth()
    line(bool(auth), "unattended auth: " + ("configured" if auth else
         "none; normal login can expire (claude setup-token, then auth set-token)"), warn=True)
    warn = core.auth_warning()
    line(not warn, f"Claude login: {warn or 'no failures since the last successful run'}")
    line((core.ENGINE / "agency.py").exists(), f"engine installed in {core.ENGINE}")
    tasks = task_info()
    line(RECONCILE in tasks, "login job registered")
    line(bool(core.hub_pid()), _hub_line())
    missing = _missing(_needed_deps())
    line(not missing, "optional packages: " + (f"missing {' '.join(missing)} (run `deps`)" if missing else "ok"))
    for n in core.agent_names():
        cfg = core.load_agent(n)
        errs = core.validate_agent(cfg)
        sched = core.schedule_of(cfg)
        reg = (n in tasks) or not cfg["enabled"] or not sched
        line(not errs and reg, f"agent {n}: " + ("scheduled job registered" if n in tasks else
             "paused" if not cfg["enabled"] else "event-driven" if not sched else "schedule NOT registered")
             + ("; " + "; ".join(errs) if errs else ""))
        if cfg.get("max_daily_usd") is not None:
            spent = core.spent_today(n)
            line(spent < cfg["max_daily_usd"], f"  spent today ${spent:.2f} of ${cfg['max_daily_usd']:g}",
                 warn=True)
        words = core.word_count(core.read_memory(n))
        if words > cfg["memory_max_words"]:
            line(False, f"  memory {words}/{cfg['memory_max_words']} words")
    print("all good" if ok else "problems found (run `setup`, then `install --all`)")


def cmd_namespaces(a) -> None:
    rows = [("NAMESPACE", "AGENTS", "HUB", "WEBHOOK", "FOLDER")]
    for ns, home in core.namespace_homes().items():
        agents = [d for d in (home / "agents").glob("*/agent.json")]
        st = core.read_json(home / "hub.json", {}) or {}
        hub = "running" if st.get("pid") and core.pid_alive(st["pid"]) else "stopped"
        port = (core.read_json(home / "config" / "settings.json", {}) or {}).get("webhook_port")
        rows.append((ns + (" *" if ns == core.NS else ""), str(len(agents)), hub, str(port or "-"), str(home)))
    w = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(c.ljust(x) for c, x in zip(r, w)).rstrip())
    print("\nnew namespace: agency --ns <name> setup; then add --ns <name> to every command for it")


def cmd_teardown(a) -> None:
    from scheduler import uninstall, RECONCILE
    cmd_kill(argparse.Namespace(name=None, all=True))
    for n in core.agent_names():
        uninstall(n)
    for job in (RECONCILE, "_hub"):
        uninstall(job)
    pid = core.hub_pid()
    if pid:
        if core.IS_WIN:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)  # hub only, not its runs
        else:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        core.HUB_STATE.unlink(missing_ok=True)
    ns = "" if core.DEFAULT_NS else f" of namespace '{core.NS}'"
    print(f"all OS jobs{ns} removed and the hub stopped. Your data is still in {core.HOME}; "
          "delete that folder to remove everything, or run `setup` to bring it all back.")


def _utf8_stdio() -> None:
    """Agent output can hold any character; a Windows pipe defaults to cp1252 and would crash on print.
    The hub reads this process's output as UTF-8. Streams swapped for StringIO (the hook) are left alone."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main() -> None:
    _utf8_stdio()
    ap = argparse.ArgumentParser(prog="agency")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup")
    p = sub.add_parser("status", aliases=["list", "ls"]); p.add_argument("--plain", action="store_true")
    sub.add_parser("graph")
    p = sub.add_parser("new"); p.add_argument("name"); p.add_argument("--script", choices=list(SCRIPT_TEMPLATES))
    for cmd, aliases in (("install", []), ("kill", ["stop"]), ("pause", ["disable"]), ("resume", ["enable"])):
        p = sub.add_parser(cmd, aliases=aliases)
        p.add_argument("name", nargs="?")
        p.add_argument("--all", action="store_true")
    p = sub.add_parser("run"); p.add_argument("name"); p.add_argument("--bg", action="store_true")
    p.add_argument("--input"); p.add_argument("--trigger", default="manual", choices=["manual", "schedule"])
    p.add_argument("--dry-run", action="store_true"); p.add_argument("--no-claude", action="store_true")
    p = sub.add_parser("ping"); p.add_argument("name"); p.add_argument("--payload", required=True)
    p.add_argument("--from", dest="source"); p.add_argument("--each", action="store_true",
                                                             help="a JSON list starts one run per element")
    p = sub.add_parser("triggers", aliases=["trigger-table"]); p.add_argument("name")
    p.add_argument("action", nargs="?", default="show", choices=["show", "add", "remove", "at"])
    p.add_argument("args", nargs="*"); p.add_argument("--payload")
    p = sub.add_parser("queue"); p.add_argument("name"); p.add_argument("--clear", action="store_true")
    p = sub.add_parser("remove", aliases=["delete"]); p.add_argument("name"); p.add_argument("--delete-data", action="store_true")
    p = sub.add_parser("logs"); p.add_argument("name"); p.add_argument("-n", type=int, default=10)
    p = sub.add_parser("output"); p.add_argument("name")
    p = sub.add_parser("memory"); p.add_argument("name", nargs="?"); p.add_argument("--shared", action="store_true")
    sub.add_parser("hub"); sub.add_parser("login"); sub.add_parser("reconcile")
    p = sub.add_parser("drain"); p.add_argument("name")
    p = sub.add_parser("channels")
    p.add_argument("action", choices=["list", "test", "add", "telegram-chat-id"])
    p.add_argument("arg", nargs="?")
    p.add_argument("--type", choices=["telegram", "smtp", "discord", "slack", "whatsapp"])
    p.add_argument("--set", action="append", metavar="KEY=VALUE")
    p = sub.add_parser("webhook"); p.add_argument("name")
    p = sub.add_parser("tunnel"); p.add_argument("action", choices=["on", "off", "status"])
    p = sub.add_parser("google"); p.add_argument("action", choices=["set-key", "status"]); p.add_argument("file", nargs="?")
    p = sub.add_parser("deps"); p.add_argument("--all", action="store_true")
    p = sub.add_parser("auth")
    p.add_argument("action", choices=["set-token", "set-api-key", "status", "clear"])
    p.add_argument("value", nargs="?")
    sub.add_parser("doctor")
    sub.add_parser("namespaces", aliases=["ns"])
    sub.add_parser("teardown")
    a = ap.parse_args()

    canon = {"trigger-table": "triggers", "ns": "namespaces", "list": "status", "ls": "status", "stop": "kill", "disable": "pause", "enable": "resume", "delete": "remove"}
    handlers = {
        "setup": cmd_setup, "status": cmd_status, "graph": cmd_graph, "new": cmd_new, "install": cmd_install,
        "kill": cmd_kill, "pause": lambda a: cmd_set_enabled(a, False), "resume": lambda a: cmd_set_enabled(a, True),
        "run": cmd_run, "ping": cmd_ping, "queue": cmd_queue, "remove": cmd_remove, "logs": cmd_logs,
        "output": cmd_output, "memory": cmd_memory, "hub": cmd_hub, "login": cmd_login, "reconcile": cmd_reconcile,
        "drain": cmd_drain, "channels": cmd_channels, "webhook": cmd_webhook, "tunnel": cmd_tunnel,
        "google": cmd_google, "deps": cmd_deps, "auth": cmd_auth, "doctor": cmd_doctor, "teardown": cmd_teardown,
        "namespaces": cmd_namespaces, "triggers": cmd_triggers,
    }
    cmd = canon.get(a.cmd, a.cmd)
    if not core.DEFAULT_NS and not core.HOME.exists() and cmd not in ("setup", "namespaces"):
        sys.exit(f"namespace '{core.NS}' is not set up; run `agency --ns {core.NS} setup` first")
    try:
        if core.ENGINE.exists() and a.cmd not in ("setup", "hub", "drain", "login", "reconcile"):
            sync_engine()  # keep the stable copy in step with the plugin (no-op when run from it)
        handlers[cmd](a)
    except SystemExit:
        raise
    except Exception:
        core.log_exception(f"agency {' '.join(sys.argv[1:])}")
        raise


if __name__ == "__main__":
    main()
