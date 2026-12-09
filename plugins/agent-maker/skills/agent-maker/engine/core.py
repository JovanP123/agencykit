"""Shared paths, agent config, schedule math, state, run log, memory and locking."""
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

VERSION = "1.1.0"
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

# Per-user data folder. The engine is copied here by `agentctl setup`, so scheduled jobs keep a
# stable path even when the plugin is updated or moved.
HOME = Path(os.environ.get("AGENTSKILL_HOME") or Path.home() / ".agentskill")
ENGINE = HOME / "engine"
SOURCE_ENGINE = Path(__file__).resolve().parent  # where this code is running from
AGENTS = HOME / "agents"
SHARED = HOME / "shared"
CONFIG = HOME / "config"
LOGS = HOME / "logs"

SHARED_MEMORY = SHARED / "memory.md"
SHARED_MEMORY_MAX_WORDS = 600
GRACE_MINUTES = 15  # a scheduled run starting later than this counts as a catch-up
TASK_FOLDER = "AgentSkill"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]

DEFAULTS: dict = {
    "description": "",
    "enabled": True,
    "inevitable": False,
    # list of {"days": "daily" | ["MON", ...], "time": "HH:MM"}
    "schedule": [],
    # llm: only Claude; script: only the script; hybrid: script first, Claude only if the script hands off
    "mode": "llm",
    "prompt": "",
    "script": None,  # file in the agent folder: .py, .ps1, .js or .cmd/.bat
    "model": "sonnet",
    "allowed_tools": ["Read", "Write", "Edit", "Glob", "Grep"],
    "mcp_servers": {},  # extra MCP servers, same shape as Claude Code's mcpServers
    "deliver": [],  # channel names from config/channels.json
    "deliver_result": True,  # send the final result to every deliver channel
    "notify_on_error": True,
    "memory_max_words": 250,
    "timeout_minutes": 30,
    "max_turns": 40,
    "max_budget_usd": None,
    "wake_to_run": False,
}


# ---------------------------------------------------------------- helpers

def now() -> dt.datetime:
    return dt.datetime.now().replace(microsecond=0)


def iso(d: dt.datetime | None) -> str | None:
    return d.isoformat() if d else None


def parse_iso(s: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(s) if s else None


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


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
    if changed:
        write_json(CONFIG / "settings.json", s)
    return s


# ---------------------------------------------------------------- agents

def agent_dir(name: str) -> Path:
    return AGENTS / name


def agent_names() -> list[str]:
    if not AGENTS.exists():
        return []
    return sorted(p.name for p in AGENTS.iterdir() if (p / "agent.json").exists())


def load_agent(name: str) -> dict:
    path = agent_dir(name) / "agent.json"
    raw = read_json(path)
    if raw is None:
        raise SystemExit(f"No agent '{name}' (missing {path})")
    cfg = {**DEFAULTS, **raw}
    cfg["name"] = name
    return cfg


def save_agent(name: str, cfg: dict) -> None:
    data = {k: v for k, v in cfg.items() if k != "name"}
    write_json(agent_dir(name) / "agent.json", data)


def validate_agent(cfg: dict) -> list[str]:
    errs = []
    if not NAME_RE.match(cfg["name"]):
        errs.append("name must be lowercase letters, digits and dashes (max 40)")
    if cfg["mode"] not in ("llm", "script", "hybrid"):
        errs.append("mode must be llm, script or hybrid")
    if cfg["mode"] in ("llm", "hybrid") and not cfg["prompt"].strip():
        errs.append("llm/hybrid agents need a prompt")
    if cfg["mode"] in ("script", "hybrid"):
        if not cfg["script"]:
            errs.append("script/hybrid agents need a script file")
        elif not (agent_dir(cfg["name"]) / cfg["script"]).exists():
            errs.append(f"script file not found: {cfg['script']}")
    if not cfg["schedule"]:
        errs.append("schedule is empty")
    for i, e in enumerate(cfg["schedule"]):
        if not TIME_RE.match(str(e.get("time", ""))):
            errs.append(f"schedule[{i}].time must be HH:MM (24h)")
        days = e.get("days", "daily")
        if days != "daily":
            if not isinstance(days, list) or not days or any(d not in DAYS for d in days):
                errs.append(f"schedule[{i}].days must be 'daily' or a list of {DAYS}")
    channels = read_json(CONFIG / "channels.json", {}) or {}
    for ch in cfg["deliver"]:
        if ch not in channels:
            errs.append(f"deliver channel '{ch}' is not defined in config/channels.json")
    return errs


def describe_schedule(schedule: list[dict]) -> str:
    parts = []
    for e in schedule:
        days = e.get("days", "daily")
        parts.append(f"{'daily' if days == 'daily' else ','.join(days)} {e['time']}")
    return "; ".join(parts)


# ---------------------------------------------------------------- schedule math

def slots_between(schedule: list[dict], start: dt.datetime, end: dt.datetime) -> list[dt.datetime]:
    """Scheduled times t with start < t <= end, sorted."""
    out = set()
    day = start.date()
    while day <= end.date():
        wd = DAYS[day.weekday()]
        for e in schedule:
            days = e.get("days", "daily")
            if days == "daily" or wd in days:
                h, m = map(int, e["time"].split(":"))
                t = dt.datetime.combine(day, dt.time(h, m))
                if start < t <= end:
                    out.add(t)
        day += dt.timedelta(days=1)
    return sorted(out)


def latest_slot(schedule: list[dict], at: dt.datetime) -> dt.datetime | None:
    s = slots_between(schedule, at - dt.timedelta(days=8), at)
    return s[-1] if s else None


def next_slot(schedule: list[dict], at: dt.datetime) -> dt.datetime | None:
    s = slots_between(schedule, at, at + dt.timedelta(days=8))
    return s[0] if s else None


# ---------------------------------------------------------------- state and run log

def load_state(name: str) -> dict:
    return read_json(agent_dir(name) / "state.json", {}) or {}


def save_state(name: str, state: dict) -> None:
    write_json(agent_dir(name) / "state.json", state)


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
    write_text_atomic(memory_path(name), text.strip() + "\n")


def read_shared() -> str:
    return SHARED_MEMORY.read_text(encoding="utf-8") if SHARED_MEMORY.exists() else ""


def write_shared(text: str) -> None:
    n = word_count(text)
    if n > SHARED_MEMORY_MAX_WORDS:
        raise ValueError(f"shared memory is {n} words; the limit is {SHARED_MEMORY_MAX_WORDS}. Condense it.")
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
