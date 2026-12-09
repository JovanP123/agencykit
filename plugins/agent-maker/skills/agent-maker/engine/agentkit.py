"""Helper for agent scripts (the deterministic part of an agent).

    import agentkit as ak

    data = fetch_something()
    if nothing_interesting(data):
        ak.done("Nothing new today.")          # finish, Claude is not called
    ak.handoff(f"Raw data:\n{data}")           # let Claude handle the rest (hybrid mode)

Also: ak.send(text, channel=None), ak.memory(), ak.set_memory(text), ak.shared(), ak.set_shared(text),
ak.missed_runs(), ak.agent_dir(), ak.config().

The runner puts the engine folder on PYTHONPATH, so `import agentkit` just works.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import core
import notify

_NAME = os.environ.get("AGENT_NAME", "")
_RUN_DIR = Path(os.environ.get("RUN_DIR", "."))


def config() -> dict:
    return core.load_agent(_NAME)


def agent_dir() -> Path:
    return core.agent_dir(_NAME)


def run_dir() -> Path:
    return _RUN_DIR


def missed_runs() -> int:
    return int(os.environ.get("MISSED_RUNS", "0"))


def trigger() -> str:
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
    """Send now. Without a channel, sends to every deliver channel of the agent."""
    for ch in [channel] if channel else config()["deliver"]:
        notify.send(ch, text, subject)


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
