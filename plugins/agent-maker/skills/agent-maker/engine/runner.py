"""Runs one agent: script part, then Claude for what the script cannot do, then delivery and logging."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import core
import notify

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SILENT_RESULT = "NOTHING_TO_REPORT"


def _script_cmd(script: Path, s: dict) -> list[str]:
    ext = script.suffix.lower()
    if ext == ".py":
        return [s["python_path"], str(script)]
    if ext == ".ps1":
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    if ext == ".js":
        return [shutil.which("node") or "node", str(script)]
    if ext == ".sh":
        return ["/bin/sh", str(script)]
    if ext in (".cmd", ".bat"):
        return ["cmd", "/c", str(script)]
    raise ValueError(f"unsupported script type: {script.name}")


def _system_prompt(cfg: dict) -> str:
    return f"""You are "{cfg['name']}", an unattended scheduled agent running on the user's computer. Nobody is watching this session, so never ask questions: decide and act.
Purpose: {cfg['description'] or '(see task)'}

Memory rules:
- Your memory (shown in the task) is a refined, compact description of what you know, not a log.
- At the end of the run, if you learned something durable, call the update_memory tool with the full new memory: merge the new facts in, make it more specific, drop what is stale or redundant. It must stay under {cfg['memory_max_words']} words. Never edit memory.md with file tools.
- The shared memory is read by every agent. Update it with update_shared_memory only for facts other agents need, and keep the facts already there.

Output rules:
- Your final reply is the run's result. It is saved and sent to: {', '.join(cfg['deliver']) or 'no channel (saved to file only)'}. Write it as the message the user should receive: short, no preamble.
- If there is nothing worth telling the user, reply exactly {SILENT_RESULT}.
- Use send_message only for something urgent mid-run."""


def _task_prompt(cfg: dict, info: dict, context: str | None) -> str:
    parts = [
        "## Run",
        f"- Now: {info['started']}",
        f"- Trigger: {info['trigger']}",
    ]
    if info.get("scheduled_for"):
        parts.append(f"- Scheduled for: {info['scheduled_for']}")
    if info.get("missed_runs"):
        parts.append(f"- The PC was off or asleep: {info['missed_runs']} scheduled run(s) were missed. "
                     "This single run must cover that whole gap.")
    parts += ["", "## Your memory", core.read_memory(cfg["name"]).strip() or "(empty: first run)"]
    parts += ["", "## Shared memory", core.read_shared().strip() or "(empty)"]
    if context:
        parts += ["", "## Output of your script (already done, deterministic part)", context.strip()]
    parts += ["", "## Task", cfg["prompt"].strip()]
    return "\n".join(parts)


def _run_script(cfg: dict, s: dict, env: dict, run_dir: Path) -> tuple[str, dict | None]:
    script = core.agent_dir(cfg["name"]) / cfg["script"]
    p = subprocess.run(
        _script_cmd(script, s), cwd=core.agent_dir(cfg["name"]), env=env,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=cfg["timeout_minutes"] * 60, creationflags=NO_WINDOW,
    )
    (run_dir / "script_stdout.txt").write_text(p.stdout, encoding="utf-8")
    (run_dir / "script_stderr.txt").write_text(p.stderr, encoding="utf-8")
    if p.returncode != 0:
        tail = (p.stderr or p.stdout).strip()[-1500:]
        raise RuntimeError(f"script exited with code {p.returncode}: {tail}")
    handoff = core.read_json(run_dir / "handoff.json")
    return p.stdout, handoff


def _run_claude(cfg: dict, s: dict, env: dict, run_dir: Path, prompt: str) -> dict:
    claude = s.get("claude_path")
    if not claude:
        raise RuntimeError("claude CLI not found; run `agentctl doctor`")
    mcp = {"mcpServers": {
        "agentkit": {
            "command": s["python_path"],
            "args": [str(core.ENGINE / "mcp_server.py"), "--agent", cfg["name"]],
            "env": {"AGENTSKILL_HOME": str(core.HOME)},
        },
        **cfg["mcp_servers"],
    }}
    mcp_file = run_dir / "mcp.json"
    core.write_json(mcp_file, mcp)
    tools = list(cfg["allowed_tools"]) + [f"mcp__{n}" for n in mcp["mcpServers"]]
    cmd = [
        claude, "-p",
        "--output-format", "json",
        "--model", cfg["model"],
        "--permission-mode", "dontAsk",
        "--allowedTools", ",".join(tools),
        "--mcp-config", str(mcp_file), "--strict-mcp-config",
        "--setting-sources", "project,local",  # skip the user's own hooks/plugins: runs stay clean
        "--no-session-persistence",
        "--max-turns", str(cfg["max_turns"]),
        "--append-system-prompt", _system_prompt(cfg),
    ]
    if cfg.get("max_budget_usd"):
        cmd += ["--max-budget-usd", str(cfg["max_budget_usd"])]
    (run_dir / "prompt.md").write_text(prompt, encoding="utf-8")
    p = subprocess.run(
        cmd, input=prompt, cwd=core.agent_dir(cfg["name"]), env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=cfg["timeout_minutes"] * 60, creationflags=NO_WINDOW,
    )
    (run_dir / "claude_raw.json").write_text(p.stdout, encoding="utf-8")
    if p.stderr.strip():
        (run_dir / "claude_stderr.txt").write_text(p.stderr, encoding="utf-8")
    try:
        data = json.loads(p.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"claude exited {p.returncode}: {(p.stderr or p.stdout).strip()[-1500:]}")
    if data.get("is_error") or data.get("subtype") not in (None, "success"):
        raise RuntimeError(f"claude run failed ({data.get('subtype')}): {str(data.get('result', ''))[-1500:]}")
    return data


def run(name: str, trigger: str = "manual") -> int:
    cfg = core.load_agent(name)
    s = core.settings()
    started = core.now()
    if not core.IS_WIN:
        try:
            os.setpgrp()  # own process group, so `kill` can stop the script/claude children too
        except OSError:
            pass  # already a session/group leader (launchd, start_new_session): pgid == pid
    lock = core.FileLock(core.run_lock_path(name), stale_seconds=cfg["timeout_minutes"] * 60 + 600)
    if not lock.acquire(wait=False):
        core.engine_log(f"{name}: already running, {trigger} trigger skipped")
        return 0
    try:
        state = core.load_state(name)
        info = {"trigger": trigger, "started": core.iso(started), "missed_runs": 0, "scheduled_for": None}
        slot = None

        if trigger == "schedule":
            if not cfg["enabled"]:
                core.append_run(name, {"status": "skipped", "reason": "disabled", **info})
                return 0
            slot = core.latest_slot(cfg["schedule"], started)
            handled = core.parse_iso(state.get("last_slot_handled")) or (slot - core.dt.timedelta(seconds=1) if slot else started)
            pending = core.slots_between(cfg["schedule"], handled, slot) if slot else []
            if not pending:
                return 0  # this slot was already run or logged (duplicate start)
            late = (started - slot).total_seconds() > core.GRACE_MINUTES * 60
            if cfg["inevitable"]:
                if late:
                    info["trigger"] = "catch-up"
                    info["missed_runs"] = len(pending)
            else:
                # earlier slots nobody ran; and if this start is itself late (macOS starts missed
                # jobs on wake), a non-inevitable agent does not run at all
                missed = pending if late else pending[:-1]
                for t in missed:
                    core.append_run(name, {"status": "missed", "scheduled_for": core.iso(t)})
                if late:
                    state["last_slot_handled"] = core.iso(slot)
                    core.save_state(name, state)
                    return 0
            info["scheduled_for"] = core.iso(slot)

        run_dir = core.agent_dir(name) / "runs" / started.strftime("%Y%m%d-%H%M%S")
        run_dir.mkdir(parents=True, exist_ok=True)
        env = {
            **os.environ,
            "AGENTSKILL_HOME": str(core.HOME),
            "AGENT_NAME": name,
            "AGENT_DIR": str(core.agent_dir(name)),
            "RUN_DIR": str(run_dir),
            "MISSED_RUNS": str(info["missed_runs"]),
            "TRIGGER": info["trigger"],
            "PYTHONPATH": str(core.ENGINE) + os.pathsep + os.environ.get("PYTHONPATH", ""),
            "PYTHONIOENCODING": "utf-8",
        }
        if s.get("path_env"):
            env["PATH"] = s["path_env"]
        auth = core.read_json(core.CONFIG / "auth.json", {}) or {}
        if auth.get("oauth_token"):
            env["CLAUDE_CODE_OAUTH_TOKEN"] = auth["oauth_token"]
        elif auth.get("api_key"):
            env["ANTHROPIC_API_KEY"] = auth["api_key"]

        # claim the slot now, so a crash or `kill` does not cause a second catch-up later
        if slot:
            state["last_slot_handled"] = core.iso(slot)
            core.save_state(name, state)
        core.write_json(core.agent_dir(name) / ".current.json", {**info, "pid": os.getpid(), "run_dir": run_dir.name})

        t0 = time.time()
        status, result, cost, error = "ok", "", None, None
        mem_before = core.read_memory(name)
        try:
            context = None
            if cfg["mode"] in ("script", "hybrid"):
                stdout, handoff = _run_script(cfg, s, env, run_dir)
                if cfg["mode"] == "script":
                    result = (handoff.get("message") or handoff.get("context") or "") if handoff else stdout
                elif handoff and handoff.get("done"):
                    result = handoff.get("message", "")
                else:
                    context = (handoff or {}).get("context") or stdout
            if cfg["mode"] == "llm" or context is not None:
                data = _run_claude(cfg, s, env, run_dir, _task_prompt(cfg, info, context))
                result, cost = str(data.get("result", "")), data.get("total_cost_usd")
        except Exception as e:
            status, error = "error", str(e)
            core.log_exception(f"{name}: run failed")

        # enforce the memory cap even if the agent wrote memory.md with file tools
        mem_after = core.read_memory(name)
        if core.word_count(mem_after) > cfg["memory_max_words"]:
            core.write_text_atomic(core.memory_path(name), mem_before)
            core.engine_log(f"{name}: memory exceeded {cfg['memory_max_words']} words, restored previous version")

        result = result.strip()
        (run_dir / "output.md").write_text(result or error or "", encoding="utf-8")
        delivered = []
        if status == "ok" and cfg["deliver_result"] and result and result != SILENT_RESULT:
            for ch in cfg["deliver"]:
                try:
                    notify.send(ch, result, subject=f"[{name}]")
                    delivered.append(ch)
                except Exception as e:
                    core.engine_log(f"{name}: delivery to {ch} failed: {e}")
        if status == "error" and cfg["notify_on_error"]:
            for ch in cfg["deliver"]:
                try:
                    notify.send(ch, f"Run failed: {error[:800]}", subject=f"[{name}] error")
                except Exception as e:
                    core.engine_log(f"{name}: error notice to {ch} failed: {e}")

        entry = {
            "status": status, **info,
            "ended": core.iso(core.now()),
            "seconds": round(time.time() - t0, 1),
            "cost_usd": cost,
            "delivered": delivered,
            "silent": result == SILENT_RESULT,
            "run_dir": run_dir.name,
        }
        if error:
            entry["error"] = error[:500]
        core.append_run(name, entry)

        state.update({"last_run": info["started"], "last_status": status})
        core.save_state(name, state)
        return 0 if status == "ok" else 1
    finally:
        (core.agent_dir(name) / ".current.json").unlink(missing_ok=True)
        lock.release()


def _spawn_run(name: str) -> None:
    """Start `agentctl run <name> --trigger schedule` detached from this process."""
    st = core.settings()
    py = st.get("pythonw_path") or st["python_path"]
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
          "cwd": str(core.ENGINE)}
    if core.IS_WIN:
        kw["creationflags"] = NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen([py, str(core.ENGINE / "agentctl.py"), "run", name, "--trigger", "schedule"], **kw)


def reconcile() -> None:
    """Runs at logon/login and on wake.
    - Non-inevitable agents: scheduled slots that passed while the computer was off or asleep are
      logged as missed.
    - Inevitable agents with a missed slot: a catch-up run is started. On Windows, Task Scheduler's
      StartWhenAvailable usually starts it first; the run lock and the slot bookkeeping make sure
      only one run happens. On macOS, launchd does not start jobs missed while powered off, so
      this is what makes inevitable work there."""
    t = core.now() - core.dt.timedelta(minutes=core.GRACE_MINUTES)
    for name in core.agent_names():
        try:
            cfg = core.load_agent(name)
            if not cfg["enabled"] or not cfg["schedule"]:
                continue
            state = core.load_state(name)
            handled = core.parse_iso(state.get("last_slot_handled"))
            if not handled:
                continue
            if cfg["inevitable"]:
                if core.slots_between(cfg["schedule"], handled, t) and not core.running_pid(name):
                    _spawn_run(name)
                continue
            lock = core.FileLock(core.run_lock_path(name), stale_seconds=cfg["timeout_minutes"] * 60 + 600)
            if not lock.acquire(wait=False):
                continue
            try:
                state = core.load_state(name)
                missed = core.slots_between(cfg["schedule"], handled, t)
                for m in missed:
                    core.append_run(name, {"status": "missed", "scheduled_for": core.iso(m)})
                if missed:
                    state["last_slot_handled"] = core.iso(missed[-1])
                    core.save_state(name, state)
            finally:
                lock.release()
        except Exception:
            core.log_exception(f"reconcile {name}")
