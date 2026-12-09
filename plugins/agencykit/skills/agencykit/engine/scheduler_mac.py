"""macOS launchd backend. Each agent is a LaunchAgent: ~/Library/LaunchAgents/com.agency.<name>.plist
(com.agency.<ns>.<name> outside the default namespace).

- StartCalendarInterval entries come from the schedule (local time).
- launchd starts a calendar job missed while the Mac was asleep once on wake; the runner then
  decides: inevitable agents run as a catch-up, the others log it as missed and do not run.
- Jobs missed while the Mac was powered off are not started by launchd. com.agency.login runs
  `agency login` at login (startup triggers, catch-up runs for inevitable agents).
- com.agency.hub keeps the hub running (KeepAlive): message listeners, folder watcher, webhook.
- A paused (disabled) agent has its plist removed and unloaded; agent.json keeps the config.
- wake_to_run is not supported on macOS (waking the Mac needs `sudo pmset`).
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import time
from pathlib import Path

import core

RECONCILE = "_login"  # the system job that must exist
HUB = "_hub"
OLD_JOBS = ["_reconcile"]
LAUNCH_AGENTS = Path.home() / "Library" / "LaunchAgents"
WEEKDAY = {"SUN": 0, "MON": 1, "TUE": 2, "WED": 3, "THU": 4, "FRI": 5, "SAT": 6}


def _label(name: str) -> str:
    return f"{core.LABEL_PREFIX}{name.lstrip('_')}"


def _plist_path(name: str) -> Path:
    return LAUNCH_AGENTS / f"{_label(name)}.plist"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def _intervals(schedule: list[dict]) -> list[dict]:
    out = []
    for e in schedule:
        if e.get("every_minutes"):
            continue  # handled with StartInterval
        if e.get("at"):  # one-off time: launchd has no year, so it is removed once it has passed
            d = core.dt.datetime.fromisoformat(e["at"])
            out.append({"Month": d.month, "Day": d.day, "Hour": d.hour, "Minute": d.minute})
            continue
        h, m = map(int, e["time"].split(":"))
        days = e.get("days", "daily")
        if days == "daily":
            out.append({"Hour": h, "Minute": m})
        else:
            out += [{"Weekday": WEEKDAY[d], "Hour": h, "Minute": m} for d in days]
    return out


def _load(name: str, plist: dict) -> None:
    LAUNCH_AGENTS.mkdir(parents=True, exist_ok=True)
    core.LOGS.mkdir(parents=True, exist_ok=True)
    path = _plist_path(name)
    _launchctl("bootout", f"{_domain()}/{_label(name)}")
    with open(path, "wb") as f:
        plistlib.dump(plist, f)
    for _ in range(5):  # bootout is asynchronous; bootstrap can fail briefly right after it
        p = _launchctl("bootstrap", _domain(), str(path))
        if p.returncode == 0:
            break
        time.sleep(0.5)
    if p.returncode != 0:
        raise RuntimeError(f"launchctl bootstrap failed for {name}: {(p.stderr or p.stdout).strip()}")


def _base(name: str, args: list[str]) -> dict:
    s = core.settings()
    log = str(core.LOGS / f"launchd-{name}.log")
    return {
        "Label": _label(name),
        "ProgramArguments": [s["python_path"], str(core.ENGINE / "agency.py"), *args],
        "WorkingDirectory": str(core.ENGINE),
        "EnvironmentVariables": {"PATH": s.get("path_env", "/usr/bin:/bin"), "AGENCY_HOME": str(core.HOME),
                                 "AGENCY_NS": core.NS},
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def install_agent(cfg: dict) -> None:
    sched = core.os_schedule(core.schedule_of(cfg))
    if not cfg["enabled"] or not sched:
        uninstall(cfg["name"])
        return
    plist = _base(cfg["name"], ["run", cfg["name"], "--trigger", "schedule"])
    cal = _intervals(sched)
    if cal:
        plist["StartCalendarInterval"] = cal
    every = [e["every_minutes"] for e in sched if e.get("every_minutes")]
    if every:
        plist["StartInterval"] = min(every) * 60
    _load(cfg["name"], plist)


def install_reconcile() -> None:
    """Register the login job and the always-on hub."""
    for old in OLD_JOBS:
        uninstall(old)
    plist = _base(RECONCILE, ["login"])
    plist["RunAtLoad"] = True
    _load(RECONCILE, plist)
    hub = _base(HUB, ["hub"])
    hub.update({"RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 10})
    _load(HUB, hub)


def start_hub() -> None:
    _launchctl("kickstart", f"{_domain()}/{_label(HUB)}")


def uninstall(name: str) -> bool:
    existed = _plist_path(name).exists()
    _launchctl("bootout", f"{_domain()}/{_label(name)}")
    _plist_path(name).unlink(missing_ok=True)
    return existed


def set_enabled(cfg: dict) -> None:
    install_agent(cfg)


def task_info() -> dict[str, dict]:
    out = {}
    for name in core.agent_names() + [RECONCILE, HUB]:
        if not _plist_path(name).exists():
            continue
        loaded = _launchctl("print", f"{_domain()}/{_label(name)}").returncode == 0
        nxt = None
        if not name.startswith("_"):
            n = core.next_slot(core.schedule_of(core.load_agent(name)), core.now())
            nxt = core.iso(n)
        out[name] = {"registered": True, "state": "Ready" if loaded else "NotLoaded", "next": nxt}
    return out
