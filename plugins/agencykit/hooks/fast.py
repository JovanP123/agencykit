"""UserPromptSubmit hook: run simple `/agencykit <command>` prompts directly, without a model call.

Claude Code calls this on every prompt. Anything that is not a simple agencykit command
(creating agents, remove, teardown, channels, ...) exits silently and goes to Claude as usual.
For a simple command it runs the CLI and blocks the prompt; the output is shown as the reason.
Stdlib only, and it must stay fast: it runs before every prompt.
"""
import contextlib
import io
import json
import re
import shlex
import sys
from pathlib import Path

AGENCY = Path(__file__).resolve().parent.parent / "skills" / "agencykit" / "engine" / "agency.py"
PREFIX = re.compile(r"^/agencykit(?::agencykit)?(?:\s+(.*))?$", re.S)
ALIASES = {"list": "status", "ls": "status", "stop": "kill", "disable": "pause", "enable": "resume"}
# commands that need no confirmation and no judgment
DIRECT = {"status", "graph", "kill", "pause", "resume", "queue", "output", "memory", "doctor", "webhook",
          "namespaces", "ns"}
HELP = ("commands: [--ns <namespace>] status | graph | namespaces | run <name> [input] | kill/pause/resume <name>|--all | queue <name> [--clear] | "
        "logs <name> [n] | triggers <name> | output/memory <name> | remove <name> | doctor   (or describe a new agent)")


def plan(rest: str):
    """CLI arguments for a typed command, or None to let Claude handle it."""
    try:
        words = shlex.split(rest, posix=True)
    except ValueError:
        return None
    ns = []
    if words and words[0] == "--ns":  # namespace prefix: passed through in front of the command
        if len(words) < 2:
            return None
        ns, words = words[:2], words[2:]
    elif words and words[0].startswith("--ns="):
        ns, words = ["--ns", words[0][5:]], words[1:]
    args = _plan(words)
    return None if args is None else [*ns, *args]


def _plan(words: list):
    if not words:
        return ["status"]
    cmd, args = ALIASES.get(words[0].lower(), words[0].lower()), words[1:]
    if cmd in DIRECT:
        return [cmd, *args]
    if cmd in ("triggers", "trigger-table") and len(args) == 1:  # showing it; edits go to Claude
        return ["triggers", args[0]]
    if cmd == "auth" and args == ["status"]:
        return ["auth", "status"]
    if cmd == "logs" and 1 <= len(args) <= 2 and (len(args) == 1 or args[1].isdigit()):
        return ["logs", args[0], "-n", args[1] if len(args) == 2 else "10"]
    if cmd == "run" and args and not args[0].startswith("-"):
        extra = ["--input", " ".join(args[1:])] if len(args) > 1 else []
        return ["run", args[0], "--bg", *extra]
    return None


def run_cli(args: list) -> tuple:
    """Run agency.py in this process (one Python startup instead of two). Returns (code, stdout, stderr)."""
    sys.path.insert(0, str(AGENCY.parent))
    sys.argv = [str(AGENCY), *args]
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            import agency
            agency.main()
        except SystemExit as e:
            if isinstance(e.code, str):
                print(e.code, file=sys.stderr)
                code = 1
            else:
                code = e.code or 0
        except Exception as e:
            print(f"error: {e}", file=sys.stderr)
            code = 1
    return code, out.getvalue(), err.getvalue()


def _short(t) -> str:
    return (t or "")[5:16].replace("T", " ")


def logs_table(out: str) -> str:
    rows = [("TIME", "TRIGGER", "STATUS", "COST", "DELIVERED")]
    for line in out.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            return out
        if r.get("status") == "missed" and r.get("count"):
            rows.append((_short(r.get("from")), "schedule", f"missed x{r['count']} (to {_short(r.get('to'))})", "", ""))
            continue
        cost = r.get("cost_usd")
        dl = r.get("delivered")
        status = r.get("status", "")
        if r.get("error"):
            status += ": " + r["error"].splitlines()[0][:60]
        rows.append((_short(r.get("started") or r.get("scheduled_for")), str(r.get("trigger") or ""), status,
                     f"${cost:.3f}" if isinstance(cost, (int, float)) else "",
                     ", ".join(map(str, dl)) if isinstance(dl, list) else str(dl or "")))
    if len(rows) == 1:
        return "no runs yet"
    w = [max(len(r[i]) for r in rows) for i in range(5)]
    return "\n".join("  ".join(c.ljust(x) for c, x in zip(r, w)).rstrip() for r in rows)


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    event = data.get("hook_event_name") or "UserPromptSubmit"
    if data.get("command_name"):  # UserPromptExpansion: the command is already parsed
        if data["command_name"] not in ("agencykit", "agencykit:agencykit"):
            return
        rest = (data.get("command_args") or "").strip()
    else:
        m = PREFIX.match((data.get("prompt") or "").strip())
        if not m:
            return
        rest = (m.group(1) or "").strip()
    args = plan(rest)
    if args is None:
        return
    code, stdout, stderr = run_cli(args)
    out = (stdout + stderr).strip() or "done"
    if args[2 if args[0] == "--ns" else 0] == "logs" and code == 0:
        out = logs_table(stdout.strip())
    if not rest:
        out += "\n\n" + HELP
    print(json.dumps({"decision": "block", "reason": f"/agencykit {rest or 'status'}\n\n{out}",
                      "hookSpecificOutput": {"hookEventName": event, "suppressOriginalPrompt": True}}))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # never break the user's prompt; Claude handles it instead
        pass
    sys.exit(0)
