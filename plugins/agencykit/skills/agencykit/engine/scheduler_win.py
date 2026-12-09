"""Windows Task Scheduler backend (see scheduler.py for the interface). Each agent is one task in the \\Agency\\ folder
(\\Agency-<ns>\\ outside the default namespace).

- Calendar triggers come from the agent's schedule (daily or chosen weekdays, local time).
- Inevitable agents get StartWhenAvailable: if the PC was off or asleep at the scheduled
  time, Windows starts the task as soon as it can after boot/logon/wake.
- A \\Agency\\_login task runs `agency login` at logon: startup triggers, missed-run
  bookkeeping, and it starts the hub (which also handles wake from sleep).
"""
from __future__ import annotations

import csv
import datetime as dt
import os
import subprocess
import tempfile
from pathlib import Path

import core


def escape(s: str) -> str:
    # xml.sax.saxutils.escape pulls in urllib/http (~130 ms per CLI call)
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

DAY_TAGS = {"MON": "Monday", "TUE": "Tuesday", "WED": "Wednesday", "THU": "Thursday",
            "FRI": "Friday", "SAT": "Saturday", "SUN": "Sunday"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RECONCILE = "_login"  # the system job that must exist
OLD_JOBS = ["_reconcile"]


def _user() -> str:
    return f"{os.environ.get('USERDOMAIN', '')}\\{os.environ['USERNAME']}".lstrip("\\")


def _ctl(args: str) -> str:
    """The job's command line: the shared engine, pinned to this namespace."""
    ns = "" if core.DEFAULT_NS else f"--ns {core.NS} "
    return f'"{core.ENGINE / "agency.py"}" {ns}{args}'


def task_path(name: str) -> str:
    return f"\\{core.TASK_FOLDER}\\{name}"


def _calendar_triggers(schedule: list[dict]) -> str:
    today = dt.date.today().isoformat()
    out = []
    for e in schedule:
        if e.get("at"):  # one-off time
            out.append(f"<TimeTrigger><StartBoundary>{e['at']}:00</StartBoundary><Enabled>true</Enabled></TimeTrigger>")
            continue
        if e.get("every_minutes"):  # repeats all day, aligned to midnight like the engine's slot math
            out.append(f"<TimeTrigger><StartBoundary>{today}T00:00:00</StartBoundary><Enabled>true</Enabled>"
                       f"<Repetition><Interval>PT{e['every_minutes']}M</Interval><StopAtDurationEnd>false</StopAtDurationEnd>"
                       f"</Repetition></TimeTrigger>")
            continue
        start = f"{today}T{e['time']}:00"
        days = e.get("days", "daily")
        if days == "daily":
            body = "<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>"
        else:
            tags = "".join(f"<{DAY_TAGS[d]} />" for d in days)
            body = f"<ScheduleByWeek><WeeksInterval>1</WeeksInterval><DaysOfWeek>{tags}</DaysOfWeek></ScheduleByWeek>"
        out.append(f"<CalendarTrigger><StartBoundary>{start}</StartBoundary><Enabled>true</Enabled>{body}</CalendarTrigger>")
    return "".join(out)


def _xml(description: str, triggers: str, args: str, *, enabled: bool, start_when_available: bool,
         wake: bool, limit_minutes: int) -> str:
    s = core.settings()
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{escape(description)}</Description></RegistrationInfo>
  <Triggers>{triggers}</Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(_user())}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>{str(start_when_available).lower()}</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>{str(enabled).lower()}</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>{str(wake).lower()}</WakeToRun>
    <ExecutionTimeLimit>PT{limit_minutes}M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(s['pythonw_path'])}</Command>
      <Arguments>{escape(args)}</Arguments>
      <WorkingDirectory>{escape(str(core.ENGINE))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>"""


def _register(path: str, xml: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False, encoding="utf-16") as f:
        f.write(xml)
        tmp = f.name
    try:
        p = subprocess.run(["schtasks", "/Create", "/TN", path, "/XML", tmp, "/F"],
                           capture_output=True, text=True, creationflags=NO_WINDOW)
        if p.returncode != 0:
            raise RuntimeError(f"schtasks failed for {path}: {(p.stderr or p.stdout).strip()}")
    finally:
        Path(tmp).unlink(missing_ok=True)


def install_agent(cfg: dict) -> None:
    sched = core.os_schedule(core.schedule_of(cfg))
    if not sched:  # no clock trigger (or only past one-off times): the hub and the queue handle this agent
        uninstall(cfg["name"])
        return
    xml = _xml(
        f"Agency agent '{cfg['name']}': {cfg['description']}",
        _calendar_triggers(sched),
        _ctl(f'run {cfg["name"]} --trigger schedule'),
        enabled=cfg["enabled"],
        start_when_available=cfg["inevitable"],
        wake=cfg["wake_to_run"],
        limit_minutes=cfg["timeout_minutes"] + 10,
    )
    _register(task_path(cfg["name"]), xml)


def install_reconcile() -> None:
    """Register the login job (startup triggers, missed runs, start the hub)."""
    for old in OLD_JOBS:
        uninstall(old)
    triggers = f"<LogonTrigger><Enabled>true</Enabled><UserId>{escape(_user())}</UserId><Delay>PT30S</Delay></LogonTrigger>"
    who = "Agency" if core.DEFAULT_NS else f"Agency ({core.NS})"
    xml = _xml(f"{who}: at login run startup triggers, log missed runs, start the hub", triggers,
               _ctl("login"),
               enabled=True, start_when_available=False, wake=False, limit_minutes=10)
    _register(task_path(RECONCILE), xml)


def start_hub() -> None:
    core.spawn_agency("hub")


def uninstall(name: str) -> bool:
    p = subprocess.run(["schtasks", "/Delete", "/TN", task_path(name), "/F"],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    return p.returncode == 0


def set_enabled(cfg: dict) -> None:
    if not core.os_schedule(core.schedule_of(cfg)):
        return
    flag = "/ENABLE" if cfg["enabled"] else "/DISABLE"
    p = subprocess.run(["schtasks", "/Change", "/TN", task_path(cfg["name"]), flag],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip())


def task_info() -> dict[str, dict]:
    """Registered tasks in \\Agency\\. Uses schtasks (~0.1 s), not PowerShell's ScheduledTasks
    module (~2 s). Columns: path, next run, status; the last two are localized text."""
    p = subprocess.run(["schtasks", "/Query", "/TN", f"\\{core.TASK_FOLDER}\\", "/FO", "CSV", "/NH"],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    if p.returncode != 0:
        return {}  # folder missing: nothing registered
    tasks = {}
    for row in csv.reader(p.stdout.splitlines()):
        if len(row) >= 3 and row[0].startswith("\\"):
            name = row[0].rsplit("\\", 1)[-1]
            tasks[name] = {"name": name, "next": row[1], "state": row[2], "registered": True}
    return tasks
