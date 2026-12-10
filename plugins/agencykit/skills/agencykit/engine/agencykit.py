"""Helper for agent scripts (the deterministic part of an agent).

    import agencykit as ak

    ev = ak.event()                  # what woke the agent: {"type": "agent"|"message"|..., "payload": ...}
    feed = ak.inputs()["feed"]       # inputs the engine already fetched (rss, url, folder, log, sheet)
    new = [i for i in feed if interesting(i)]
    ak.emit(new, to=["log:news"])    # records for outputs (logs, folders, sheets, 'always' agents)
    if not new:
        ak.done("")                  # finish, silent, Claude is not called
    ak.propose("script-maker", new, "Which of these deserve a script?")   # ask the user (approval)
    ak.trigger("script-maker", new[0])                                     # or ping directly
    ak.handoff(f"New items:\\n{new}")  # let Claude handle the rest (hybrid mode)

Checklists: ak.send_checklist(title, items) sends tap-to-tick items (Telegram buttons), ak.checklists() reads ticks.
Also: ak.send(text, channel=None), ak.memory(), ak.set_memory(text), ak.shared(), ak.set_shared(text),
ak.missed_runs(), ak.trigger_type(), ak.agent_dir(), ak.run_dir(), ak.config(), ak.read_log(log, agent=None).
Trigger table: ak.trigger_table(agent=None), ak.schedule_at(when, payload=None, agent=None),
ak.edit_triggers(add=None, remove=None, agent=None). Editing another agent (or yourself) needs your
name in its trigger_editors.

The runner puts the engine folder on PYTHONPATH, so `import agencykit` just works.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import core
import io_outputs
from mcp_server import Tools

_NAME = os.environ.get("AGENT_NAME", "")
_RUN_DIR = Path(os.environ.get("RUN_DIR", "."))


def config() -> dict:
    return core.load_agent(_NAME)


def _tools() -> Tools:
    return Tools(config(), _RUN_DIR)


def agent_dir() -> Path:
    return core.agent_dir(_NAME)


def run_dir() -> Path:
    return _RUN_DIR


def event() -> dict:
    return core.read_json(_RUN_DIR / "event.json", {}) or {}


def inputs() -> dict:
    return core.read_json(_RUN_DIR / "inputs.json", {}) or {}


def missed_runs() -> int:
    return int(os.environ.get("MISSED_RUNS", "0"))


def trigger_type() -> str:
    return os.environ.get("TRIGGER", "manual")


def memory() -> str:
    return core.read_memory(_NAME)


def set_memory(text: str) -> None:
    core.write_memory(_NAME, text, config()["memory_max_words"])


def shared() -> str:
    return core.read_shared()


def set_shared(text: str) -> None:
    core.write_shared(text)


def send(text: str, channel: str | None = None, subject: str | None = None) -> None:
    """Send now. Without a channel: to every channel output, or the current chat."""
    cfg = config()
    ev = event()
    targets = [channel] if channel else ([ev["channel"]] if ev.get("type") == "message" else core.result_channels(cfg))
    for ch in targets:
        _tools().call("send_message", {"channel": ch, "text": text, "subject": subject})


def send_checklist(title: str, items: list[str], channel: str | None = None) -> str:
    """Send a tap-to-tick checklist (Telegram buttons; text elsewhere). Returns its id."""
    args = {"title": title, "items": items, **({"channel": channel} if channel else {})}
    return _tools().call("send_checklist", args).split()[2]


def checklists(last: int = 5, agent: str | None = None) -> list[dict]:
    """Recent checklists, newest last: {id, title, created, items: [{text, done, done_at}]}."""
    cls = sorted(core.load_checklists(agent or _NAME).values(), key=lambda c: c["created"])
    return cls[-last:]


def emit(items: list, to: list[str] | None = None) -> None:
    _tools().call("emit_items", {"items": items, "to": to})


def trigger(agent: str, payload, note: str | None = None) -> None:
    _tools().call("trigger_agent", {"agent": agent, "payload": payload, "note": note})


def propose(agent: str, items: list, question: str) -> None:
    _tools().call("propose", {"agent": agent, "items": items, "question": question})


def read_log(log: str, agent: str | None = None, last: int = 50) -> list[dict]:
    recs, _ = io_outputs.read_log(agent or _NAME, log, 0, limit=last)
    return recs


def trigger_table(agent: str | None = None) -> str:
    return _tools().call("trigger_table", {"agent": agent})


def edit_triggers(add: list | None = None, remove: list | None = None, agent: str | None = None) -> str:
    """Add schedule rows and/or remove rows by number. Returns the new table."""
    return _tools().call("edit_trigger_table", {"agent": agent, "add": add, "remove": remove})


def schedule_at(when, payload=None, agent: str | None = None) -> str:
    """Run once at `when` (a datetime or "YYYY-MM-DDTHH:MM", local time), with `payload` as the input."""
    at = when.strftime("%Y-%m-%dT%H:%M") if hasattr(when, "strftime") else str(when)
    row = {"type": "schedule", "at": at}
    if payload is not None:
        row["payload"] = payload
    return edit_triggers(add=[row], agent=agent)


def _write_handoff(data: dict) -> None:
    (_RUN_DIR / "handoff.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def done(message: str = "") -> None:
    """Finish the run here. `message` is the result (delivered unless empty). Exits the script."""
    _write_handoff({"done": True, "message": message})
    sys.exit(0)


def handoff(context: str) -> None:
    """Pass `context` to Claude for the part that cannot be scripted. Exits the script."""
    _write_handoff({"done": False, "context": context})
    sys.exit(0)
