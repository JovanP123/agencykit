"""Shared paths, agent config (triggers -> agent -> outputs), schedule math, state, run log,
event queue, conversation threads, memory and locking."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import sys
import time
import traceback
from pathlib import Path

VERSION = "2.8.3"
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")

# Namespaces are separate agent systems: each has its own data folder, hub, webhook port,
# channels, shared memory and OS jobs. "default" lives in the root folder itself (the layout
# from before namespaces); any other lives in <root>/namespaces/<ns>. Chosen with `agency --ns <ns>`,
# which sets AGENCY_NS; it is put back in the environment so every child process keeps it.
NS = os.environ.get("AGENCY_NS") or "default"
if not NAME_RE.match(NS):
    sys.exit(f"invalid namespace '{NS}': use lowercase letters, digits and dashes")
os.environ["AGENCY_NS"] = NS
DEFAULT_NS = NS == "default"

# Per-user root folder. The engine is copied here by `agency setup`, so scheduled jobs keep a
# stable path even when the plugin is updated or moved. All namespaces share that one engine.
SOURCE_ENGINE = Path(__file__).resolve().parent  # where this code is running from
# The installed copy (<root>/engine) knows its root from where it sits, so OS jobs need no
# environment; the plugin's copy sits next to SKILL.md instead.
_INSTALLED_ROOT = None if (SOURCE_ENGINE.parent / "SKILL.md").exists() else SOURCE_ENGINE.parent
ROOT = Path(os.environ.get("AGENCY_ROOT")
            or (DEFAULT_NS and os.environ.get("AGENCY_HOME"))
            or _INSTALLED_ROOT
            or Path.home() / ".agency")
NAMESPACES = ROOT / "namespaces"
HOME = Path(os.environ.get("AGENCY_HOME") or (ROOT if DEFAULT_NS else NAMESPACES / NS))
ENGINE = ROOT / "engine"
AGENTS = HOME / "agents"
SHARED = HOME / "shared"
CONFIG = HOME / "config"
LOGS = HOME / "logs"
QUEUE = HOME / "queue"
HUB_STATE = HOME / "hub.json"

SHARED_MEMORY = SHARED / "memory.md"
SHARED_MEMORY_MAX_WORDS = 600
GRACE_MINUTES = 15  # a scheduled run starting later than this counts as a catch-up
# OS job names: Task Scheduler folder \Agency\ (\Agency-<ns>\) on Windows, LaunchAgent labels
# com.agency.<job> (com.agency.<ns>.<job>) on macOS. The default namespace keeps the old names.
TASK_FOLDER = "Agency" if DEFAULT_NS else f"Agency-{NS}"
LABEL_PREFIX = "com.agency." if DEFAULT_NS else f"com.agency.{NS}."
DEFAULT_WEBHOOK_PORT = 8787

# `agency run <name> --dry-run`: the run happens, but nothing leaves it. Sends, outputs, pings,
# memory writes and trigger edits are listed in the run's dry_run.txt instead (see dry_note).
DRY_RUN = os.environ.get("AGENCY_DRY_RUN") == "1"
TOKEN_WARN_DAYS = 330  # `claude setup-token` tokens last a year: warn a month ahead

TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
MAX_CHAIN = 10  # longest agent -> agent ping chain (stops loops)

TRIGGER_TYPES = ("schedule", "agent", "message", "file", "startup", "webhook")
INPUT_TYPES = ("url", "rss", "folder", "log", "sheet")
OUTPUT_TYPES = ("channel", "agent", "folder", "log", "sheet", "doc")

DEFAULTS: dict = {
    "description": "",
    "enabled": True,
    # schedule triggers only: a run missed while the computer was off/asleep happens once later
    "inevitable": False,
    # what wakes the agent; any number of:
    #   {"type": "schedule", "days": "daily" | ["MON", ...], "time": "HH:MM"}
    #   {"type": "schedule", "every_minutes": 15}
    #   {"type": "schedule", "at": "2026-12-12T09:00", "payload": ...}   once; payload becomes the input
    #   {"type": "agent", "from": "<agent>"}            woken by that agent's output (see outputs)
    #   {"type": "message", "channel": "<channel>"}     you write to it (telegram, email, slack, discord)
    #   {"type": "file", "path": "<folder>", "pattern": "*.mp4", "recursive": false}
    #   {"type": "startup"}                             once per login
    #   {"type": "webhook"}                             POST http://127.0.0.1:<port>/hook/<agent>
    "triggers": [],
    # data the engine fetches before each run (named; scripts get them via ak.inputs()):
    #   {"type": "url", "name": "page", "url": "https://..."}
    #   {"type": "rss", "name": "feed", "url": "https://...", "only_new": true}
    #   {"type": "folder", "name": "inbox", "path": "...", "pattern": "*", "only_new": true}
    #   {"type": "log", "name": "news", "agent": "<agent>", "log": "news", "only_new": true}
    #   {"type": "sheet", "name": "rows", "spreadsheet_id": "...", "range": "Sheet1!A:Z"}
    "inputs": [],
    # where results go; any number of:
    #   {"type": "channel", "channel": "<channel>"}                            the final result
    #   {"type": "agent", "agent": "<agent>", "mode": "always|agent|approval", "batch": "item|list"}
    #   {"type": "folder", "path": "...", "filename": "{date}-{slug}.md"}
    #   {"type": "log", "name": "news", "format": "jsonl|csv|sqlite"}
    #   {"type": "sheet", "spreadsheet_id": "...", "range": "Sheet1!A:Z", "columns": ["title", "url"]}
    #   {"type": "doc", "document_id": "..."}
    "outputs": [],
    # llm: only Claude; script: only the script; hybrid: script first, Claude only if the script hands off
    "mode": "llm",
    "prompt": "",
    "script": None,  # file in the agent folder: .py (any OS), .ps1/.cmd (Windows), .sh (macOS), .js
    "model": "sonnet",
    "allowed_tools": ["Read", "Write", "Edit", "Glob", "Grep"],
    "mcp_servers": {},  # extra MCP servers, same shape as Claude Code's mcpServers
    "notify_on_error": True,
    "memory_max_words": 250,
    "thread_max_messages": 20,  # conversation messages shown to a message-triggered run
    "timeout_minutes": 30,
    "max_turns": 40,
    "max_budget_usd": None,  # per run
    # per calendar day, all runs together; once reached, runs that need Claude are skipped until
    # midnight and the user is told once. null = no daily limit
    "max_daily_usd": 5.0,
    "wake_to_run": False,
    # agents that may edit this agent's schedule rows in its trigger table (its own name lets it
    # reschedule itself, e.g. spaced repetition); the user can always edit it
    "trigger_editors": [],
    # an agent editing a trigger table may not book runs closer than this to now, to each other,
    # or every_minutes below it (stops a runaway self-scheduling loop); the user is not limited
    "min_agent_gap_minutes": 10,
}


# ---------------------------------------------------------------- helpers

def now() -> dt.datetime:
    return dt.datetime.now().replace(microsecond=0)


def iso(d: dt.datetime | None) -> str | None:
    return d.isoformat() if d else None


def parse_iso(s: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(s) if s else None


def _retry(fn, tries: int = 10, wait: float = 0.05):
    """On Windows a file being replaced (os.replace) or read by another process, or scanned
    by antivirus, briefly raises PermissionError. Retry for up to about half a second."""
    for i in range(tries):
        try:
            return fn()
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(wait)


def read_json(path: Path, default=None):
    try:
        text = _retry(lambda: path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    if not text.strip("\x00 \t\r\n"):
        # empty or all NUL bytes: what a power loss or hard reset leaves of a file being written.
        # It holds no data, so treat it as missing (and set it aside) instead of failing forever.
        try:
            os.replace(path, path.with_name(path.name + ".corrupt"))
            engine_log(f"{path}: was empty or zeroed (unclean shutdown?), moved to {path.name}.corrupt")
        except OSError:
            pass
        return default
    return json.loads(text)


def write_json(path: Path, data) -> None:
    write_text_atomic(path, json.dumps(data, indent=2, ensure_ascii=False))


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # a temp name per writer: with one shared name, two processes writing the same file at once
    # (an old and a new hub during a restart) could move the other's half-written, empty file into place
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{os.urandom(3).hex()}.tmp")
    def write():
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())  # on disk before the rename, so a crash cannot leave a zeroed file

    try:
        _retry(write)
        _retry(lambda: os.replace(tmp, path))
    finally:
        tmp.unlink(missing_ok=True)


def engine_log(msg: str) -> None:
    LOGS.mkdir(parents=True, exist_ok=True)
    with open(LOGS / "engine.log", "a", encoding="utf-8") as f:
        f.write(f"{iso(now())} {msg}\n")


def log_exception(context: str) -> None:
    engine_log(f"{context}\n{traceback.format_exc()}")


def settings() -> dict:
    """Machine settings: absolute paths the scheduled tasks need (PATH is minimal there)."""
    s = read_json(CONFIG / "settings.json", {}) or {}
    changed = False
    if not s.get("claude_path") or not Path(s["claude_path"]).exists():
        found = shutil.which("claude")
        if found:
            s["claude_path"] = found
            changed = True
    if not s.get("python_path") or not Path(s["python_path"]).exists():
        s["python_path"] = sys.executable
        changed = True
    if IS_WIN and (not s.get("pythonw_path") or not Path(s["pythonw_path"]).exists()):
        w = Path(s["python_path"]).with_name("pythonw.exe")
        s["pythonw_path"] = str(w if w.exists() else s["python_path"])
        changed = True
    if IS_MAC and not s.get("path_env"):
        # launchd jobs start with a minimal PATH; keep the setup-time PATH for claude and scripts
        s["path_env"] = os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
        changed = True
    if not s.get("webhook_port"):
        s["webhook_port"] = DEFAULT_WEBHOOK_PORT if DEFAULT_NS else _free_webhook_port()
        changed = True
    if changed:
        write_json(CONFIG / "settings.json", s)
    return s


def namespace_homes() -> dict[str, Path]:
    """Every namespace that has been set up: {name: data folder}, "default" first."""
    homes = {"default": ROOT}
    if NAMESPACES.is_dir():
        for d in sorted(NAMESPACES.iterdir()):
            if d.is_dir() and NAME_RE.match(d.name) and d.name != "default":
                homes[d.name] = d
    return homes


def _free_webhook_port() -> int:
    """Each namespace's hub listens on its own port: the first one above the default that no
    other namespace uses and that is free right now."""
    import socket
    taken = {DEFAULT_WEBHOOK_PORT}
    for ns, home in namespace_homes().items():
        if home != HOME:
            port = (read_json(home / "config" / "settings.json", {}) or {}).get("webhook_port")
            if port:
                taken.add(int(port))
    port = DEFAULT_WEBHOOK_PORT + 1
    while True:
        if port not in taken:
            with socket.socket() as sock:
                try:
                    sock.bind(("127.0.0.1", port))
                    return port
                except OSError:
                    pass
        port += 1


def auth() -> dict:
    """Credentials for unattended runs: this namespace's, else the default namespace's
    (one Claude account usually serves every namespace)."""
    a = read_json(CONFIG / "auth.json", {}) or {}
    if not a and not DEFAULT_NS:
        a = read_json(ROOT / "config" / "auth.json", {}) or {}
    return a


# ---------------------------------------------------------------- agents

def agent_dir(name: str) -> Path:
    return AGENTS / name


def agent_names() -> list[str]:
    if not AGENTS.exists():
        return []
    return sorted(p.name for p in AGENTS.iterdir() if (p / "agent.json").exists())


def load_agent(name: str) -> dict:
    path = agent_dir(name) / "agent.json"
    for attempt in range(5):  # someone may be saving it right now (an editor, not our atomic write)
        try:
            raw = read_json(path)
            break
        except json.JSONDecodeError:
            if attempt == 4:
                raise SystemExit(f"agent '{name}': agent.json is not valid JSON ({path})")
            time.sleep(0.2)
    if raw is None:
        raise SystemExit(f"No agent '{name}' (missing {path})")
    cfg = {**DEFAULTS, **raw}
    cfg["name"] = name
    return cfg


def save_agent(name: str, cfg: dict) -> None:
    data = {k: v for k, v in cfg.items() if k != "name"}
    write_json(agent_dir(name) / "agent.json", data)


def channels_config() -> dict:
    return read_json(CONFIG / "channels.json", {}) or {}


def triggers_of(cfg: dict, kind: str) -> list[dict]:
    return [t for t in cfg["triggers"] if t.get("type") == kind]


def outputs_of(cfg: dict, kind: str) -> list[dict]:
    return [o for o in cfg["outputs"] if o.get("type") == kind]


def schedule_of(cfg: dict) -> list[dict]:
    """Schedule entries: {"days", "time"} for clock times, {"every_minutes": n} for intervals,
    {"at": "YYYY-MM-DDTHH:MM", "payload"} for one-off times."""
    out = []
    for t in triggers_of(cfg, "schedule"):
        if t.get("every_minutes"):
            out.append({"every_minutes": int(t["every_minutes"])})
        elif t.get("at"):
            out.append({"at": t["at"], "payload": t.get("payload")})
        else:
            out.append({"days": t.get("days", "daily"), "time": t["time"]})
    return out


def message_channels(cfg: dict) -> list[str]:
    return [t["channel"] for t in triggers_of(cfg, "message")]


def result_channels(cfg: dict) -> list[str]:
    return [o["channel"] for o in outputs_of(cfg, "channel") if o.get("send_result", True)]


def sendable_channels(cfg: dict) -> list[str]:
    return list(dict.fromkeys([o["channel"] for o in outputs_of(cfg, "channel")] + message_channels(cfg)))


def output_name(o: dict) -> str:
    if o.get("name"):
        return o["name"]
    target = o.get("agent") or o.get("channel") or o.get("name") or o.get("spreadsheet_id") or o.get("document_id") or ""
    return f"{o['type']}:{target}" if target else o["type"]


def input_name(i: dict, idx: int) -> str:
    return i.get("name") or f"{i['type']}{idx}"


def validate_agent(cfg: dict) -> list[str]:
    errs = []
    if not NAME_RE.match(cfg["name"]) or cfg["name"] in ("hub", "login", "reconcile"):
        errs.append("name must be lowercase letters, digits and dashes (max 40), not hub/login/reconcile")
    if cfg["mode"] not in ("llm", "script", "hybrid"):
        errs.append("mode must be llm, script or hybrid")
    if cfg["mode"] in ("llm", "hybrid") and not cfg["prompt"].strip():
        errs.append("llm/hybrid agents need a prompt")
    if cfg["mode"] in ("script", "hybrid"):
        if not cfg["script"]:
            errs.append("script/hybrid agents need a script file")
        elif not (agent_dir(cfg["name"]) / cfg["script"]).exists():
            errs.append(f"script file not found: {cfg['script']}")
    if not isinstance(cfg.get("trigger_editors"), list):
        errs.append("trigger_editors must be a list of agent names")
    if not cfg["triggers"]:
        errs.append("no triggers: the agent would only run manually (add at least one)")
    channels = channels_config()
    names = set(agent_names())
    for i, t in enumerate(cfg["triggers"]):
        k = t.get("type")
        if k not in TRIGGER_TYPES:
            errs.append(f"triggers[{i}].type must be one of {TRIGGER_TYPES}")
        elif k == "schedule" and t.get("every_minutes") is not None:
            n = t["every_minutes"]
            if not isinstance(n, int) or not 1 <= n <= 1440 or 1440 % n:
                errs.append(f"triggers[{i}].every_minutes must be a whole number of minutes that divides a day "
                            "(1, 2, 3, 5, 10, 15, 20, 30, 60, 120, ... 1440)")
        elif k == "schedule" and t.get("at") is not None:
            if not _parse_at(t["at"]):
                errs.append(f"triggers[{i}].at must be a local date and time, YYYY-MM-DDTHH:MM")
        elif k == "schedule":
            if not TIME_RE.match(str(t.get("time", ""))):
                errs.append(f"triggers[{i}].time must be HH:MM (24h) (or use every_minutes)")
            days = t.get("days", "daily")
            if days != "daily" and (not isinstance(days, list) or not days or any(d not in DAYS for d in days)):
                errs.append(f"triggers[{i}].days must be 'daily' or a list of {DAYS}")
        elif k == "message":
            ch = channels.get(t.get("channel"))
            if not ch:
                errs.append(f"triggers[{i}]: channel '{t.get('channel')}' is not defined")
            elif not _can_receive(ch):
                errs.append(f"triggers[{i}]: channel '{t.get('channel')}' cannot receive messages "
                            "(telegram, smtp+imap_host, slack bot+app token, or discord bot token needed)")
        elif k == "file" and not t.get("path"):
            errs.append(f"triggers[{i}]: file trigger needs a path")
        elif k == "agent" and t.get("from") and t["from"] not in names:
            errs.append(f"triggers[{i}]: agent '{t['from']}' does not exist (yet)")
    for i, inp in enumerate(cfg["inputs"]):
        k = inp.get("type")
        if k not in INPUT_TYPES:
            errs.append(f"inputs[{i}].type must be one of {INPUT_TYPES}")
        elif k in ("url", "rss") and not inp.get("url"):
            errs.append(f"inputs[{i}]: needs url")
        elif k == "folder" and not inp.get("path"):
            errs.append(f"inputs[{i}]: needs path")
        elif k == "log" and not (inp.get("agent") and inp.get("log")):
            errs.append(f"inputs[{i}]: needs agent and log")
        elif k == "sheet" and not inp.get("spreadsheet_id"):
            errs.append(f"inputs[{i}]: needs spreadsheet_id")
    for i, o in enumerate(cfg["outputs"]):
        k = o.get("type")
        if k not in OUTPUT_TYPES:
            errs.append(f"outputs[{i}].type must be one of {OUTPUT_TYPES}")
        elif k == "channel" and o.get("channel") not in channels:
            errs.append(f"outputs[{i}]: channel '{o.get('channel')}' is not defined")
        elif k == "agent":
            if not o.get("agent"):
                errs.append(f"outputs[{i}]: needs agent")
            if o.get("mode", "agent") not in ("always", "agent", "approval"):
                errs.append(f"outputs[{i}].mode must be always, agent or approval")
            if o.get("batch", "item") not in ("item", "list"):
                errs.append(f"outputs[{i}].batch must be item or list")
            if o.get("mode") == "approval" and not message_channels(cfg):
                errs.append(f"outputs[{i}]: approval needs a message trigger, so you can answer the proposal")
        elif k == "folder" and not o.get("path"):
            errs.append(f"outputs[{i}]: needs path")
        elif k == "log" and not o.get("name"):
            errs.append(f"outputs[{i}]: log needs a name")
        elif k == "log" and o.get("format", "jsonl") not in ("jsonl", "csv", "sqlite"):
            errs.append(f"outputs[{i}].format must be jsonl, csv or sqlite")
        elif k == "sheet" and not o.get("spreadsheet_id"):
            errs.append(f"outputs[{i}]: needs spreadsheet_id")
        elif k == "doc" and not o.get("document_id"):
            errs.append(f"outputs[{i}]: needs document_id")
    return errs


def _can_receive(ch: dict) -> bool:
    k = ch.get("type")
    return (k == "telegram" or (k == "smtp" and ch.get("imap_host"))
            or (k == "slack" and ch.get("bot_token") and ch.get("app_token") and ch.get("channel_id"))
            or (k == "discord" and ch.get("bot_token") and ch.get("channel_id")))


def describe_schedule(schedule: list[dict]) -> str:
    parts = []
    ats = sorted(_parse_at(e["at"]) for e in schedule if e.get("at"))
    upcoming = [t for t in ats if t > now()]
    for e in schedule:
        if e.get("at"):
            continue
        if e.get("every_minutes"):
            n = e["every_minutes"]
            parts.append(f"every {n} min" if n < 60 or n % 60 else f"every {n // 60} h")
            continue
        days = e.get("days", "daily")
        parts.append(f"{'daily' if days == 'daily' else ','.join(days)} {e['time']}")
    if len(upcoming) == 1:
        parts.append(f"once {upcoming[0]:%a %d %b %H:%M}")
    elif upcoming:
        parts.append(f"{len(upcoming)} one-off times, next {upcoming[0]:%a %d %b %H:%M}")
    elif ats:
        parts.append("one-off times all past")
    return "; ".join(parts)


def describe_triggers(cfg: dict) -> str:
    parts = []
    sched = schedule_of(cfg)
    if sched:
        parts.append(describe_schedule(sched) + (" (inevitable)" if cfg["inevitable"] else ""))
    for t in cfg["triggers"]:
        k = t.get("type")
        if k == "agent":
            parts.append(f"ping from {t.get('from') or 'any agent'}")
        elif k == "message":
            parts.append(f"msg:{t['channel']}")
        elif k == "file":
            parts.append(f"file:{Path(t['path']).name}/{t.get('pattern', '*')}")
        elif k in ("startup", "webhook"):
            parts.append(k)
    return "; ".join(parts) or "manual only"


def describe_outputs(cfg: dict) -> str:
    parts = []
    for o in cfg["outputs"]:
        if o["type"] == "agent":
            parts.append(f"-> {o['agent']} ({o.get('mode', 'agent')}, {o.get('batch', 'item')})")
        else:
            parts.append(output_name(o))
    return ", ".join(parts) or "file only"


# ---------------------------------------------------------------- schedule math

def slots_between(schedule: list[dict], start: dt.datetime, end: dt.datetime) -> list[dt.datetime]:
    """Scheduled times t with start < t <= end, sorted."""
    out = {t for t in at_slots(schedule) if start < t <= end}
    day = start.date()
    recurring = [e for e in schedule if not e.get("at")]
    while recurring and day <= end.date():
        wd = DAYS[day.weekday()]
        midnight = dt.datetime.combine(day, dt.time())
        for e in recurring:
            if e.get("every_minutes"):  # aligned to midnight: 00:00, 00:02, 00:04, ...
                step = e["every_minutes"]
                first = max(0, int((start - midnight).total_seconds() // 60 // step))
                k = first
                while True:
                    t = midnight + dt.timedelta(minutes=k * step)
                    if t > end or t.date() != day:
                        break
                    if t > start:
                        out.add(t)
                    k += 1
                continue
            days = e.get("days", "daily")
            if days == "daily" or wd in days:
                h, m = map(int, e["time"].split(":"))
                t = dt.datetime.combine(day, dt.time(h, m))
                if start < t <= end:
                    out.add(t)
        day += dt.timedelta(days=1)
    return sorted(out)


def _parse_at(v) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(v)).replace(second=0, microsecond=0, tzinfo=None)
    except ValueError:
        return None


def at_slots(schedule: list[dict]) -> list[dt.datetime]:
    """The one-off times of a schedule, sorted."""
    return sorted({t for e in schedule if e.get("at") and (t := _parse_at(e["at"]))})


def latest_slot(schedule: list[dict], at: dt.datetime) -> dt.datetime | None:
    s = slots_between(schedule, at - dt.timedelta(days=8), at)
    past = [t for t in at_slots(schedule) if t <= at]  # one-off times can be further back
    best = max(s[-1:] + past[-1:], default=None)
    return best


def next_slot(schedule: list[dict], at: dt.datetime) -> dt.datetime | None:
    s = slots_between(schedule, at, at + dt.timedelta(days=8))
    later = [t for t in at_slots(schedule) if t > at]  # one-off times can be further ahead
    return min(s[:1] + later[:1], default=None)


def at_payloads(schedule: list[dict], slots: list[dt.datetime]) -> list:
    """Payloads of the one-off rows that fall on these slots."""
    want = set(slots)
    return [e["payload"] for e in schedule
            if e.get("at") and e.get("payload") is not None and _parse_at(e["at"]) in want]


# ---------------------------------------------------------------- trigger table
# An agent's triggers, shown and edited as one numbered table. The user may change any row;
# an agent may change only the schedule rows of agents that list it in trigger_editors.

MAX_ONE_OFF = 200  # pending one-off rows per agent
OS_ONE_OFF = 40  # one-off times registered with the OS at once (Task Scheduler allows 48 triggers);
                 # the runner re-registers after each scheduled run, so later ones move up


def os_schedule(schedule: list[dict]) -> list[dict]:
    """The entries to register with the OS: every recurring one, and the next one-off times."""
    rec = [e for e in schedule if not e.get("at")]
    soon = [t for t in at_slots(schedule) if t > now()][:max(0, OS_ONE_OFF - len(rec))]
    return rec + [{"at": f"{t:%Y-%m-%dT%H:%M}"} for t in soon]


def _when(t: dict) -> str:
    k = t.get("type")
    if k == "schedule":
        if t.get("at"):
            d = _parse_at(t["at"])
            return f"once {d:%a %d %b %Y %H:%M}" + (" (past)" if d and d <= now() else "") if d else str(t["at"])
        return describe_schedule(schedule_of({"triggers": [t]}))
    if k == "agent":
        return f"ping from {t.get('from') or 'any agent'}"
    if k == "message":
        return f"message on {t.get('channel')}"
    if k == "file":
        return f"file {t.get('pattern', '*')} in {t.get('path')}"
    return k or "?"


def trigger_table(cfg: dict) -> str:
    rows = [("#", "TYPE", "WHEN", "PAYLOAD")]
    for i, t in enumerate(cfg["triggers"], 1):
        p = t.get("payload")
        rows.append((str(i), t.get("type", "?"), _when(t),
                     "" if p is None else json.dumps(p, ensure_ascii=False)[:60]))
    w = [max(len(r[c]) for r in rows) for c in range(4)]
    lines = [f"trigger table of {cfg['name']}" + (" (inevitable)" if cfg["inevitable"] else "")]
    lines += ["  ".join(c.ljust(x) for c, x in zip(r, w)).rstrip() for r in rows]
    nxt = next_slot(schedule_of(cfg), now())
    if nxt:
        lines.append(f"next scheduled run: {nxt:%a %d %b %Y %H:%M}")
    eds = cfg.get("trigger_editors") or []
    lines.append("editable by: you" + (", " + ", ".join(eds) if eds else ""))
    return "\n".join(lines)


def edit_triggers(name: str, add: list | None = None, remove: list | None = None,
                  editor: str | None = None) -> dict:
    """Change an agent's trigger table and re-register its OS job. `remove` takes row numbers
    from the table (before `add` is applied). `editor` is the agent making the change, or None
    for the user. One-off rows whose time has passed and was handled are dropped. Returns the config."""
    cfg = load_agent(name)
    add = [add] if isinstance(add, dict) else list(add or [])
    remove = sorted({int(n) for n in (remove or [])}, reverse=True)
    if editor is not None:
        if editor not in (cfg.get("trigger_editors") or []):
            raise ValueError(f"agent '{editor}' may not edit {name}'s trigger table "
                             f"(it is not in {name}'s trigger_editors)")
        bad = [t for t in add if not isinstance(t, dict) or t.get("type") != "schedule"]
        bad += [n for n in remove if 1 <= n <= len(cfg["triggers"])
                and cfg["triggers"][n - 1].get("type") != "schedule"]
        if bad:
            raise ValueError("agents may only add or remove schedule rows")
        gap = int(cfg.get("min_agent_gap_minutes") or 0)
        if gap:
            _check_gap(cfg, add, remove, gap)
    trig = list(cfg["triggers"])
    for n in remove:
        if not 1 <= n <= len(trig):
            raise ValueError(f"no row {n}; the table has {len(trig)} rows")
        del trig[n - 1]
    for t in add:
        if not isinstance(t, dict) or not t.get("type"):
            raise ValueError(f"a row needs a type: {t}")
        t = dict(t)
        if t.get("at"):
            d = _parse_at(t["at"])
            if not d:
                raise ValueError(f"bad time {t['at']!r}; use YYYY-MM-DDTHH:MM (local time)")
            t["at"] = f"{d:%Y-%m-%dT%H:%M}"
        trig.append(t)
    handled = parse_iso(load_state(name).get("last_slot_handled")) or now()
    trig = [t for t in trig if not (t.get("type") == "schedule" and t.get("at")
                                    and (_parse_at(t["at"]) or now()) <= min(handled, now()))]
    if sum(1 for t in trig if t.get("type") == "schedule" and t.get("at")) > MAX_ONE_OFF:
        raise ValueError(f"too many one-off times (max {MAX_ONE_OFF} pending)")
    new = {**cfg, "triggers": trig}
    errs = validate_agent(new)
    if errs:
        raise ValueError("; ".join(errs))
    if DRY_RUN:
        dry_note(f"trigger table of {name}: would add {add or []}, remove rows {sorted(remove)}")
        return new
    save_agent(name, new)
    from scheduler import install_agent
    install_agent(new)
    return new


def _check_gap(cfg: dict, add: list, remove: list, gap: int) -> None:
    soon = now() + dt.timedelta(minutes=gap)
    kept = [t for i, t in enumerate(cfg["triggers"], 1) if i not in remove]
    others = [d for t in kept if t.get("type") == "schedule" and t.get("at") and (d := _parse_at(t["at"]))]
    for t in add:
        if t.get("every_minutes") is not None and int(t["every_minutes"]) < gap:
            raise ValueError(f"every_minutes must be at least {gap} (min_agent_gap_minutes)")
        if t.get("at"):
            d = _parse_at(t["at"])
            if not d:
                continue  # reported by the format check
            if d < soon:
                raise ValueError(f"{t['at']} is too soon: agents may book runs at least {gap} min ahead "
                                 f"(min_agent_gap_minutes), so from {soon:%Y-%m-%dT%H:%M}")
            near = [o for o in others if abs((o - d).total_seconds()) < gap * 60]
            if near:
                raise ValueError(f"{t['at']} is within {gap} min of another booked run ({near[0]:%Y-%m-%dT%H:%M}); "
                                 "put both in one row (a list payload) or space them out")
            others.append(d)


# ---------------------------------------------------------------- dry runs, budget, auth

def dry_note(text: str) -> None:
    """Record a side effect a dry run skipped. The runner prints these after the run."""
    path = os.environ.get("AGENCY_DRY_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text.replace("\n", " ")[:600] + "\n")


def spent_today(name: str) -> float:
    """What this agent's runs cost today (local date), from its run log."""
    p = agent_dir(name) / "runs.jsonl"
    if not p.exists():
        return 0.0
    today = now().date().isoformat()
    total = 0.0
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if str(r.get("started", "")).startswith(today) and isinstance(r.get("cost_usd"), (int, float)):
            total += r["cost_usd"]
    return round(total, 4)


AUTH_ERRORS = re.compile(r"oauth token|invalid api key|authentication_error|authentication failed|"
                         r"\b401\b|please run /login|not logged in|invalid bearer|token has expired|"
                         r"credit balance is too low", re.I)


def auth_state_path() -> Path:
    return CONFIG / "auth_state.json"


def note_auth(ok: bool, error: str = "", agent: str = "") -> None:
    """Remember whether Claude's login worked in the latest run that used it."""
    p = auth_state_path()
    if ok:
        if p.exists():
            p.unlink(missing_ok=True)
    else:
        write_json(p, {"failed": iso(now()), "agent": agent, "error": error[:300]})


def auth_warning() -> str | None:
    """A line for status and doctor when unattended runs cannot (or soon cannot) reach Claude."""
    st = read_json(auth_state_path(), {}) or {}
    if st.get("failed"):
        return (f"Claude login FAILED in {st.get('agent')}'s run at {st['failed'][:16].replace('T', ' ')}. "
                "Run `claude setup-token` in a terminal, then `agency auth set-token`.")
    a = auth()
    if a.get("oauth_token"):
        if a.get("set"):
            since = parse_iso(a["set"])
        else:  # saved before the date was recorded: the file's date is when it was set
            f = CONFIG / "auth.json" if (CONFIG / "auth.json").exists() else ROOT / "config" / "auth.json"
            since = dt.datetime.fromtimestamp(f.stat().st_mtime)
        age = (now() - since).days
        if age >= TOKEN_WARN_DAYS:
            return (f"the Claude token is {age} days old and tokens last about a year. Renew it: "
                    "`claude setup-token`, then `agency auth set-token`.")
    return None


# ---------------------------------------------------------------- state and run log

def load_state(name: str) -> dict:
    return read_json(agent_dir(name) / "state.json", {}) or {}


def save_state(name: str, state: dict) -> None:
    write_json(agent_dir(name) / "state.json", state)


def log_missed(name: str, slots: list) -> None:
    """One run-log line per missed slot, or a single summary line when many were missed."""
    if not slots:
        return
    if len(slots) <= 3:
        for t in slots:
            append_run(name, {"status": "missed", "scheduled_for": iso(t)})
    else:
        append_run(name, {"status": "missed", "count": len(slots), "from": iso(slots[0]), "to": iso(slots[-1])})


def append_run(name: str, entry: dict) -> None:
    with open(agent_dir(name) / "runs.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read_runs(name: str, n: int = 10) -> list[dict]:
    path = agent_dir(name) / "runs.jsonl"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(l) for l in lines[-n:] if l.strip()]


# ---------------------------------------------------------------- memory

def word_count(text: str) -> int:
    return len(text.split())


def memory_path(name: str) -> Path:
    return agent_dir(name) / "memory.md"


def read_memory(name: str) -> str:
    p = memory_path(name)
    return p.read_text(encoding="utf-8") if p.exists() else ""


def write_memory(name: str, text: str, max_words: int) -> None:
    n = word_count(text)
    if n > max_words:
        raise ValueError(f"memory is {n} words; the limit is {max_words}. Refine and condense it, do not append.")
    if DRY_RUN:
        dry_note(f"memory of {name} would become: {text.strip()}")
        return
    write_text_atomic(memory_path(name), text.strip() + "\n")


def read_shared() -> str:
    return SHARED_MEMORY.read_text(encoding="utf-8") if SHARED_MEMORY.exists() else ""


def write_shared(text: str) -> None:
    n = word_count(text)
    if n > SHARED_MEMORY_MAX_WORDS:
        raise ValueError(f"shared memory is {n} words; the limit is {SHARED_MEMORY_MAX_WORDS}. Condense it.")
    if DRY_RUN:
        dry_note(f"shared memory would become: {text.strip()}")
        return
    with FileLock(SHARED / ".lock", stale_seconds=60):
        write_text_atomic(SHARED_MEMORY, text.strip() + "\n")


# ---------------------------------------------------------------- processes and locking

def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if IS_WIN:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def run_lock_path(name: str) -> Path:
    return agent_dir(name) / ".run.lock"


def running_pid(name: str) -> int | None:
    """PID of the agent's runner if a run is in progress, else None."""
    try:
        pid = int(run_lock_path(name).read_text().strip() or 0)
    except (FileNotFoundError, ValueError):
        return None
    return pid if pid_alive(pid) else None


class FileLock:
    """Exclusive lock file holding the owner's PID. A lock whose process is gone, or that is
    older than stale_seconds, is treated as abandoned."""

    def __init__(self, path: Path, stale_seconds: int = 3600, wait_seconds: float = 10):
        self.path, self.stale, self.wait = path, stale_seconds, wait_seconds
        self.fd = None

    def acquire(self, wait: bool = True) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + (self.wait if wait else 0)
        while True:
            try:
                self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self.fd, str(os.getpid()).encode())
                return True
            except FileExistsError:
                try:
                    age = time.time() - self.path.stat().st_mtime
                    try:
                        owner = int(self.path.read_text().strip() or 0)
                    except (ValueError, PermissionError):
                        owner = 0
                    # owner 0: the file is still being written, unless it has been empty for a while
                    dead = (owner > 0 and not pid_alive(owner)) or (owner == 0 and age > 5)
                    if dead or age > self.stale:
                        self.path.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.time() >= deadline:
                    return False
                time.sleep(0.2)

    def release(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
            self.path.unlink(missing_ok=True)

    def __enter__(self):
        if not self.acquire():
            raise TimeoutError(f"could not lock {self.path}")
        return self

    def __exit__(self, *exc):
        self.release()


# ---------------------------------------------------------------- spawning

def spawn_agency(*args: str) -> None:
    """Start `agency <args>` detached, without a window."""
    import subprocess
    st = settings()
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
          "cwd": str(ENGINE)}
    if IS_WIN:
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        py = st.get("pythonw_path") or st["python_path"]
    else:
        kw["start_new_session"] = True
        py = st["python_path"]
    subprocess.Popen([py, str(ENGINE / "agency.py"), *args], **kw)


# ---------------------------------------------------------------- event queue
# Each pending trigger is one JSON file in queue/<agent>/, so nothing is lost on reboot.

def queue_dir(name: str) -> Path:
    return QUEUE / name


def enqueue(name: str, event: dict, kick_now: bool = True) -> dict:
    import uuid
    event = {"id": uuid.uuid4().hex[:12], "created": iso(now()), "chain": [], **event}
    d = queue_dir(name)
    d.mkdir(parents=True, exist_ok=True)
    write_json(d / f"{time.time_ns()}-{event['id']}.json", event)
    if kick_now:
        kick(name)
    return event


def queue_files(name: str) -> list[Path]:
    d = queue_dir(name)
    return sorted(d.glob("*.json")) if d.exists() else []


def kick(name: str) -> None:
    """Make sure queued events of this agent get processed: start a drain unless one is running."""
    try:
        cfg = load_agent(name)
    except SystemExit:
        return
    if cfg["enabled"] and queue_files(name) and not running_pid(name):
        spawn_agency("drain", name)


def ping_agent(source: str, target: str, payload, batch: str = "item", chain: list | None = None,
               note: str | None = None) -> list[dict]:
    """Queue `target` with `payload` from agent `source`. batch=item: one event per list element."""
    chain = list(chain or []) + [source]
    if len(chain) > MAX_CHAIN:
        raise RuntimeError(f"ping chain too long ({' -> '.join(chain)} -> {target}); stopped to avoid a loop")
    if target not in agent_names():
        raise RuntimeError(f"agent '{target}' does not exist")
    payloads = payload if (batch == "item" and isinstance(payload, list)) else [payload]
    if DRY_RUN:
        for p in payloads:
            dry_note(f"would wake {target} with {json.dumps(p, ensure_ascii=False, default=str)}")
        return [{"id": "dry-run"} for _ in payloads]
    # no kick here: this may run inside another agent's process tree; the hub (or the run that
    # finishes) starts the target, so killing the source never takes the target down with it
    return [enqueue(target, {"type": "agent", "source": source, "payload": p, "note": note, "chain": chain},
                    kick_now=False) for p in payloads]


# ---------------------------------------------------------------- conversation threads and proposals

def thread_path(name: str, channel: str) -> Path:
    return agent_dir(name) / "threads" / f"{channel}.jsonl"


_DRY_THREAD: list[dict] = []  # dry runs: messages kept in memory only, so the prompt still sees them


def append_thread(name: str, channel: str, role: str, text: str, **extra) -> None:
    rec = {"ts": iso(now()), "role": role, "text": text, **extra}
    if DRY_RUN:
        _DRY_THREAD.append({**rec, "_agent": name, "_channel": channel})
        return
    p = thread_path(name, channel)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    lines = p.read_text(encoding="utf-8").splitlines()
    if len(lines) > 400:  # keep the file small; old turns live on only through refined memory
        write_text_atomic(p, "\n".join(lines[-200:]) + "\n")


def read_thread(name: str, channel: str, n: int) -> list[dict]:
    p = thread_path(name, channel)
    saved = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()[-n:] if l.strip()] if p.exists() else []
    dry = [{k: v for k, v in m.items() if not k.startswith("_")} for m in _DRY_THREAD
           if m["_agent"] == name and m["_channel"] == channel]
    return (saved + dry)[-n:]


def proposals_path(name: str) -> Path:
    return agent_dir(name) / "proposals.json"


def open_proposals(name: str) -> dict:
    return read_json(proposals_path(name), {}) or {}


def save_proposals(name: str, data: dict) -> None:
    if DRY_RUN:
        dry_note(f"proposals of {name}: would save {len(data)} open")
        return
    write_json(proposals_path(name), data)


# ---------------------------------------------------------------- checklists (tap-to-tick messages)
# On Telegram each item is an inline button under the message; a tap toggles it (the hub handles the
# tap, no run starts). Other channels get the same list as text. Agents read the state back.

CHECKLIST_KEEP = 60
CHECKLIST_MAX_ITEMS = 30


def checklists_path(name: str) -> Path:
    return agent_dir(name) / "checklists.json"


def load_checklists(name: str) -> dict:
    return read_json(checklists_path(name), {}) or {}


def new_checklist(channel: str, title: str, items: list) -> dict:
    items = [str(i).strip() for i in (items or []) if str(i).strip()]
    if not items:
        raise ValueError("a checklist needs at least one item")
    if len(items) > CHECKLIST_MAX_ITEMS:
        raise ValueError(f"at most {CHECKLIST_MAX_ITEMS} items per checklist")
    return {"id": os.urandom(3).hex(), "channel": channel, "title": (title or "").strip(),
            "created": iso(now()), "message_id": None,
            "items": [{"text": t, "done": False, "done_at": None} for t in items]}


def _checklists_lock(name: str) -> "FileLock":
    return FileLock(agent_dir(name) / ".checklists.lock", stale_seconds=60)


def save_checklist(name: str, cl: dict) -> None:
    if DRY_RUN:
        dry_note(f"checklist of {name}: would save {cl['id']} ({len(cl['items'])} items)")
        return
    with _checklists_lock(name):
        d = load_checklists(name)
        d[cl["id"]] = cl
        keep = sorted(d.values(), key=lambda c: c["created"])[-CHECKLIST_KEEP:]
        write_json(checklists_path(name), {c["id"]: c for c in keep})


def toggle_checklist(name: str, cid: str, i: int, channel: str | None = None) -> dict | None:
    """Tick or untick item i. None if the checklist or item is unknown (or on another channel)."""
    with _checklists_lock(name):
        d = load_checklists(name)
        cl = d.get(cid)
        if not cl or not 0 <= i < len(cl["items"]) or (channel and cl.get("channel") != channel):
            return None
        it = cl["items"][i]
        it["done"] = not it["done"]
        it["done_at"] = iso(now()) if it["done"] else None
        write_json(checklists_path(name), d)
        return cl


def checklist_text(cl: dict) -> str:
    lines = [cl["title"]] if cl.get("title") else []
    lines += [("☑ " if it["done"] else "☐ ") + it["text"] for it in cl["items"]]
    return "\n".join(lines)


# ---------------------------------------------------------------- secrets: webhook tokens

def webhook_token(name: str, create: bool = False) -> str | None:
    import secrets as _s
    path = CONFIG / "webhooks.json"
    toks = read_json(path, {}) or {}
    if name not in toks and create:
        toks[name] = _s.token_urlsafe(24)
        write_json(path, toks)
        if not IS_WIN:
            path.chmod(0o600)
    return toks.get(name)


def hub_pid() -> int | None:
    st = read_json(HUB_STATE, {}) or {}
    pid = st.get("pid")
    return pid if pid and pid_alive(pid) else None


def ensure_hub() -> None:
    if not hub_pid():
        from scheduler import start_hub
        start_hub()
