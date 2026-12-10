"""The hub: one always-on process per user (started at login), for every trigger that is not a clock:

- message listeners (telegram, email/IMAP, slack, discord) -> "message" events, plus chat commands
  (/status, /run, /stop, /pause, /resume, /help) from the allowed person
- folder watcher -> "file" events (a file is reported once its size stopped changing)
- webhook server on 127.0.0.1 (optional cloudflared quick tunnel) -> "webhook" events
- queue keeper: starts agents that have queued events, logs missed runs after sleep/wake

Scheduled triggers do not depend on the hub: they are OS jobs. The hub restarts itself when agent or
channel config or the engine code changes, so new listeners and code are picked up.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import core
import listeners
import notify
import runner

LOCK = core.HOME / "hub.lock"
STOP = threading.Event()
STATUS: dict = {"listeners": [], "webhook": None, "tunnel_url": None, "watching": 0}
COMMANDS = ("status", "run", "stop", "kill", "pause", "resume", "help", "start")


# ---------------------------------------------------------------- helpers

def _agents() -> list[dict]:
    out = []
    for n in core.agent_names():
        try:
            out.append(core.load_agent(n))
        except SystemExit:
            pass
    return out


def _ctl(*args: str) -> str:
    s = core.settings()
    p = subprocess.run([s["python_path"], str(core.ENGINE / "agency.py"), *args], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return (p.stdout + p.stderr).strip() or "done"


def _fingerprint() -> str:
    parts = []
    files = sorted(core.AGENTS.glob("*/agent.json")) + sorted(core.ENGINE.glob("*.py"))
    for p in files + [core.CONFIG / "channels.json", core.CONFIG / "settings.json", core.CONFIG / "webhooks.json"]:
        try:
            parts.append(f"{p}:{p.stat().st_mtime_ns}")
        except FileNotFoundError:
            pass
    return "|".join(parts)


def _write_status() -> None:
    core.write_json(core.HUB_STATE, {"pid": __import__("os").getpid(), "started": STATUS.get("started"),
                                     "updated": core.iso(core.now()), "version": core.VERSION,
                                     "listeners": [{"name": l.label, "status": l.status} for l in STATUS["listeners"]],
                                     "webhook": STATUS["webhook"], "tunnel_url": STATUS["tunnel_url"],
                                     "watching": STATUS["watching"]})


# ---------------------------------------------------------------- messages

def _command(channel: str, text: str) -> str | None:
    m = re.match(r"^/(\w+)(?:@\w+)?\s*(.*)$", text.strip())
    if not m or m.group(1).lower() not in COMMANDS:
        return None
    cmd, arg = m.group(1).lower(), m.group(2).strip()
    bound = [a["name"] for a in _agents() if channel in core.message_channels(a) or channel in core.sendable_channels(a)]
    if cmd in ("help", "start"):
        return ("Commands: /status, /run [agent], /stop [agent], /pause [agent], /resume [agent].\n"
                f"Agents on this chat: {', '.join(bound) or 'none'}. Anything else you write goes to "
                f"{'the agent' if len(bound) == 1 else 'the agents'} listening here.")
    if cmd == "status":
        return _ctl("status", "--plain")
    target = arg or (bound[0] if len(bound) == 1 else "")
    if not target:
        return f"Which agent? One of: {', '.join(bound) or core.agent_names()}"
    if target not in core.agent_names():
        return f"No agent '{target}'."
    verb = {"stop": "kill"}.get(cmd, cmd)
    return _ctl(verb, target) if verb != "run" else _ctl("run", target, "--bg")


def on_message(channel: str, text: str, sender) -> None:
    try:
        reply = _command(channel, text)
        if reply is not None:
            import notify
            notify.send(channel, reply)
            return
        targets = [a for a in _agents() if channel in core.message_channels(a)]
        for a in targets:
            if not a["enabled"]:
                import notify
                notify.send(channel, f"{a['name']} is paused; send /resume {a['name']} to wake it.")
                continue
            core.enqueue(a["name"], {"type": "message", "channel": channel, "text": text, "source": str(sender)})
    except Exception:
        core.log_exception(f"hub on_message {channel}")


TAP_RE = re.compile(r"^ck:([a-z0-9][a-z0-9-]*):([0-9a-f]+):(\d+)$")


def on_tap(channel: str, data: str, callback_id: str) -> None:
    """A checklist button was tapped: toggle the item and redraw the buttons. No run starts."""
    try:
        m = TAP_RE.match(data)
        cl = None
        if m and m.group(1) in core.agent_names():
            cl = core.toggle_checklist(m.group(1), m.group(2), int(m.group(3)), channel)
        if not cl:
            notify.answer_tap(channel, callback_id, "This checklist is no longer active.")
            return
        notify.update_checklist(channel, m.group(1), cl)
        it = cl["items"][int(m.group(3))]
        notify.answer_tap(channel, callback_id, "Done ✓" if it["done"] else "Unticked")
    except Exception:
        core.log_exception(f"hub on_tap {channel}")


# ---------------------------------------------------------------- webhook server

class Hook(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _reply(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._reply(200, {"ok": True}) if self.path.rstrip("/") in ("", "/health") else self._reply(404, {})

    def do_POST(self):
        from urllib.parse import urlparse, parse_qs
        u = urlparse(self.path)
        m = re.match(r"^/hook/([a-z0-9-]+)/?$", u.path)
        if not m:
            return self._reply(404, {"error": "use /hook/<agent>"})
        name = m.group(1)
        token = self.headers.get("X-Agent-Token") or (parse_qs(u.query).get("token") or [""])[0]
        expected = core.webhook_token(name)
        if not expected or token != expected:
            return self._reply(403, {"error": "bad token"})
        try:
            cfg = core.load_agent(name)
        except SystemExit:
            return self._reply(404, {"error": "no such agent"})
        if not core.triggers_of(cfg, "webhook"):
            return self._reply(403, {"error": "agent has no webhook trigger"})
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1_000_000:
            return self._reply(413, {"error": "body too large"})
        raw = self.rfile.read(n).decode("utf-8", errors="replace") if n else ""
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = raw
        ev = core.enqueue(name, {"type": "webhook", "source": self.client_address[0], "payload": payload})
        self._reply(202, {"queued": ev["id"]})


def _start_webhook() -> None:
    port = int(core.settings().get("webhook_port", 8787))
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), Hook)
    except OSError as e:
        STATUS["webhook"] = f"error: port {port}: {e}"
        core.engine_log(f"hub webhook: {e}")
        return
    STATUS["webhook"] = f"http://127.0.0.1:{port}"
    threading.Thread(target=srv.serve_forever, daemon=True, name="webhook").start()


def _start_tunnel() -> subprocess.Popen | None:
    s = core.settings()
    if not s.get("tunnel"):
        return None
    exe = shutil.which("cloudflared") or s.get("cloudflared_path")
    if not exe:
        STATUS["tunnel_url"] = "error: cloudflared not installed"
        return None
    port = int(s.get("webhook_port", 8787))
    p = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def read():
        for line in p.stdout:
            m = re.search(r"https://[-a-z0-9]+\.trycloudflare\.com", line)
            if m:
                STATUS["tunnel_url"] = m.group(0)
    threading.Thread(target=read, daemon=True, name="tunnel").start()
    return p


# ---------------------------------------------------------------- folder watcher

def _watch_files() -> None:
    """Poll watched folders every 5 s. A file is reported when it is new or modified and its size
    did not change between two polls (so half-copied videos are not picked up)."""
    pending: dict[str, tuple] = {}
    while not STOP.is_set():
        try:
            snaps = listeners._offsets().get("files", {})
            changed = False
            count = 0
            for a in _agents():
                if not a["enabled"]:
                    continue
                for t in core.triggers_of(a, "file"):
                    key = f"{a['name']}|{t['path']}|{t.get('pattern', '*')}"
                    base = Path(t["path"]).expanduser()
                    if not base.exists():
                        continue
                    count += 1
                    import fnmatch
                    it = base.rglob("*") if t.get("recursive") else base.iterdir()
                    now_files = {}
                    for p in it:
                        if p.is_file() and fnmatch.fnmatch(p.name, t.get("pattern", "*")):
                            st = p.stat()
                            now_files[str(p)] = [st.st_mtime, st.st_size]
                    if key not in snaps:  # first look: baseline, no events
                        snaps[key] = now_files
                        changed = True
                        continue
                    old = snaps[key]
                    for path, (mt, size) in now_files.items():
                        if old.get(path, [None])[0] == mt:
                            continue
                        pk = f"{key}|{path}"
                        if pending.get(pk) == (mt, size):  # stable for one poll: report it
                            kind = "modified" if path in old else "created"
                            core.enqueue(a["name"], {"type": "file", "source": path,
                                                     "payload": {"path": path, "event": kind, "size": size}})
                            old[path] = [mt, size]
                            pending.pop(pk, None)
                            changed = True
                        else:
                            pending[pk] = (mt, size)
                    for path in [p for p in old if p not in now_files]:
                        old.pop(path)
                        changed = True
            STATUS["watching"] = count
            if changed:
                listeners._save_offset("files", snaps)
        except Exception:
            core.log_exception("hub file watcher")
        STOP.wait(5)


# ---------------------------------------------------------------- login alert

def _auth_alert() -> None:
    """Once a day, tell the user on one of their channels when Claude's login failed or the
    token is about to expire, so unattended runs do not fail unnoticed."""
    warn = core.auth_warning()
    if not warn:
        return
    p = core.CONFIG / "auth_alert.json"
    today = core.now().date().isoformat()
    if (core.read_json(p, {}) or {}).get("sent") == today:
        return
    chans = list(dict.fromkeys(c for a in _agents() if a["enabled"] for c in core.result_channels(a)))
    for ch in chans[:1]:
        try:
            notify.send(ch, warn, subject="agencykit: Claude login")
            core.write_json(p, {"sent": today})
        except Exception as e:
            core.engine_log(f"hub: login alert to {ch} failed: {e}")


# ---------------------------------------------------------------- main loop

def main() -> int:
    lock = core.FileLock(LOCK, stale_seconds=10 ** 9)
    if not lock.acquire(wait=False):
        return 0  # another hub is running
    STATUS["started"] = core.iso(core.now())
    tunnel = None
    try:
        channels = {c for a in _agents() if a["enabled"] for c in core.message_channels(a)}
        # send-only Telegram channels too: their checklist buttons must answer taps
        chans = core.channels_config()
        channels |= {c for a in _agents() if a["enabled"] for c in core.sendable_channels(a)
                     if (chans.get(c) or {}).get("type") == "telegram"}
        STATUS["listeners"] = listeners.build(channels, on_message, STOP, on_tap)
        for l in STATUS["listeners"]:
            l.start()
        if any(core.triggers_of(a, "webhook") for a in _agents()):
            _start_webhook()
            tunnel = _start_tunnel()
        threading.Thread(target=_watch_files, daemon=True, name="files").start()
        _write_status()
        runner.reconcile()

        fp = _fingerprint()
        last_tick = time.time()
        last_kick: dict[str, float] = {}
        n = 0
        while True:
            time.sleep(2)
            n += 1
            now = time.time()
            if now - last_tick > 60:  # the computer slept: log/catch up missed schedule slots
                runner.reconcile()
            last_tick = now
            for a in _agents():
                if a["enabled"] and core.queue_files(a["name"]) and not core.running_pid(a["name"]) \
                        and now - last_kick.get(a["name"], 0) > 10:
                    last_kick[a["name"]] = now
                    core.spawn_agency("drain", a["name"])
            if n % 1800 == 1:  # about once an hour
                try:
                    _auth_alert()
                except Exception:
                    core.log_exception("hub login alert")
            if n % 5 == 0:
                _write_status()
                if _fingerprint() != fp:
                    core.engine_log("hub: configuration changed, restarting")
                    return _restart(lock, tunnel)
    except Exception:
        core.log_exception("hub crashed")
        return 1
    finally:
        STOP.set()
        if tunnel:
            tunnel.terminate()
        lock.release()


def _restart(lock, tunnel) -> int:
    STOP.set()
    if tunnel:
        tunnel.terminate()
    lock.release()
    core.HUB_STATE.unlink(missing_ok=True)
    if core.IS_WIN:
        core.spawn_agency("hub")
    # macOS: launchd's KeepAlive starts the hub again
    return 0


if __name__ == "__main__":
    sys.exit(main())
