"""Incoming-message listeners run by the hub. Each listener calls
on_message(channel_name, text, sender) for a message from the allowed person on a channel.

- telegram: long polling (getUpdates); only messages from the channel's chat_id count.
- smtp + imap_host: polls the mailbox every 60 s for UNSEEN mail from allowed_from (default: "to").
  Email senders can be forged: give email-triggered agents only harmless tools.
- slack: Socket Mode (app_token xapp-..., bot_token xoxb-...), messages in channel_id.
- discord: gateway with a bot token, messages in channel_id (Message Content intent required).
Slack and Discord need `pip install websocket-client`.
"""
from __future__ import annotations

import email
import email.utils
import imaplib
import json
import re
import threading
import urllib.request
from email.header import decode_header, make_header

import core

UA = "Agency/2.0"
OFFSETS = core.HOME / "listeners.json"
_offset_lock = threading.Lock()


def _offsets() -> dict:
    return core.read_json(OFFSETS, {}) or {}


def _save_offset(key: str, value) -> None:
    with _offset_lock:
        d = _offsets()
        d[key] = value
        core.write_json(OFFSETS, d)


def _get_json(url: str, headers: dict | None = None, timeout: int = 40, data: bytes | None = None) -> dict:
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


class Listener(threading.Thread):
    def __init__(self, label: str, on_message, stop: threading.Event):
        super().__init__(daemon=True, name=label)
        self.label, self.on_message, self.stop = label, on_message, stop
        self.status = "starting"

    def run(self) -> None:
        backoff = 5
        while not self.stop.is_set():
            try:
                self.loop()
                backoff = 5
            except Exception as e:  # network down, token revoked...: retry with backoff
                self.status = f"error: {str(e)[:120]}"
                core.engine_log(f"listener {self.label}: {e}")
                self.stop.wait(backoff)
                backoff = min(backoff * 2, 300)

    def loop(self) -> None:
        raise NotImplementedError


class TelegramListener(Listener):
    """One per bot token. chats: {chat_id(str): channel_name}."""

    def __init__(self, token: str, chats: dict, on_message, stop, api_base: str = "https://api.telegram.org",
                 on_tap=None):
        super().__init__(f"telegram:{token[:8]}", on_message, stop)
        self.token, self.chats, self.api, self.on_tap = token, chats, api_base, on_tap

    def loop(self) -> None:
        key = f"telegram:{self.token.split(':')[0]}"
        offset = _offsets().get(key, 0)
        self.status = "listening"
        while not self.stop.is_set():
            data = _get_json(f"{self.api}/bot{self.token}/getUpdates?timeout=25&offset={offset}"
                             "&allowed_updates=%5B%22message%22%2C%22callback_query%22%5D", timeout=40)
            for u in data.get("result", []):
                offset = u["update_id"] + 1
                cq = u.get("callback_query")
                if cq:  # a tap on an inline button (checklists)
                    chat = str(((cq.get("message") or {}).get("chat") or {}).get("id"))
                    private_ok = not chat.lstrip("-").isdigit() or chat.startswith("-") \
                        or str((cq.get("from") or {}).get("id")) == chat
                    if chat in self.chats and private_ok and self.on_tap:
                        self.on_tap(self.chats[chat], cq.get("data") or "", cq.get("id"))
                    continue
                m = u.get("message") or {}
                chat = str((m.get("chat") or {}).get("id"))
                text = m.get("text") or m.get("caption")
                if chat in self.chats and text:
                    sender = (m.get("from") or {}).get("username") or (m.get("from") or {}).get("first_name")
                    self.on_message(self.chats[chat], text, sender)
            _save_offset(key, offset)


class ImapListener(Listener):
    def __init__(self, channel: str, cfg: dict, on_message, stop):
        super().__init__(f"imap:{channel}", on_message, stop)
        self.channel, self.cfg = channel, cfg

    @staticmethod
    def _body(msg) -> str:
        part = None
        if msg.is_multipart():
            for p in msg.walk():
                if p.get_content_type() == "text/plain" and "attachment" not in str(p.get("Content-Disposition")):
                    part = p
                    break
        else:
            part = msg
        if part is None:
            return ""
        text = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", errors="replace")
        keep = []
        for line in text.splitlines():  # drop the quoted original below a reply
            if line.startswith(">") or re.match(r"^On .+wrote:\s*$", line) or line.strip() == "--":
                break
            keep.append(line)
        return "\n".join(keep).strip()

    def loop(self) -> None:
        c = self.cfg
        allowed = [a.strip().lower() for a in str(c.get("allowed_from") or c.get("to", "")).split(",") if a.strip()]
        self.status = "listening"
        while not self.stop.is_set():
            with imaplib.IMAP4_SSL(c["imap_host"], int(c.get("imap_port", 993))) as box:
                box.login(c.get("imap_user", c["user"]), c.get("imap_password", c["password"]))
                box.select("INBOX")
                for addr in allowed:
                    typ, data = box.search(None, "UNSEEN", "FROM", f'"{addr}"')
                    for num in (data[0].split() if data and data[0] else []):
                        typ, raw = box.fetch(num, "(RFC822)")
                        msg = email.message_from_bytes(raw[0][1])
                        sender = email.utils.parseaddr(msg.get("From", ""))[1].lower()
                        if sender not in allowed:
                            continue
                        subject = str(make_header(decode_header(msg.get("Subject", ""))))
                        body = self._body(msg)
                        text = body or subject
                        if subject and body and not subject.lower().startswith(("re:", "[")):
                            text = f"{subject}\n{body}"
                        self.on_message(self.channel, text, sender)
            self.stop.wait(int(c.get("poll_seconds", 60)))


def _websocket():
    try:
        import websocket  # websocket-client
        return websocket
    except ImportError:
        raise RuntimeError("missing package: run `agency deps` (pip install websocket-client)")


class SlackListener(Listener):
    def __init__(self, channel: str, cfg: dict, on_message, stop):
        super().__init__(f"slack:{channel}", on_message, stop)
        self.channel, self.cfg = channel, cfg

    def loop(self) -> None:
        ws_mod = _websocket()
        opened = _get_json("https://slack.com/api/apps.connections.open", data=b"",
                           headers={"Authorization": f"Bearer {self.cfg['app_token']}",
                                    "Content-Type": "application/x-www-form-urlencoded"})
        if not opened.get("ok"):
            raise RuntimeError(f"slack connections.open: {opened.get('error')}")
        ws = ws_mod.create_connection(opened["url"], timeout=60)
        allowed = set(self.cfg.get("allowed_user_ids") or [])
        self.status = "listening"
        try:
            while not self.stop.is_set():
                try:
                    raw = ws.recv()
                except ws_mod.WebSocketTimeoutException:
                    continue
                if not raw:
                    return
                env = json.loads(raw)
                if env.get("envelope_id"):
                    ws.send(json.dumps({"envelope_id": env["envelope_id"]}))
                if env.get("type") == "disconnect":
                    return
                ev = (env.get("payload") or {}).get("event") or {}
                if (ev.get("type") == "message" and ev.get("channel") == self.cfg["channel_id"]
                        and not ev.get("bot_id") and not ev.get("subtype") and ev.get("text")
                        and (not allowed or ev.get("user") in allowed)):
                    self.on_message(self.channel, ev["text"], ev.get("user"))
        finally:
            ws.close()


class DiscordListener(Listener):
    INTENTS = (1 << 9) | (1 << 12) | (1 << 15)  # guild messages, direct messages, message content

    def __init__(self, channel: str, cfg: dict, on_message, stop):
        super().__init__(f"discord:{channel}", on_message, stop)
        self.channel, self.cfg = channel, cfg

    def loop(self) -> None:
        ws_mod = _websocket()
        ws = ws_mod.create_connection("wss://gateway.discord.gg/?v=10&encoding=json", timeout=60)
        seq = {"s": None}
        alive = threading.Event()
        try:
            hello = json.loads(ws.recv())
            interval = hello["d"]["heartbeat_interval"] / 1000

            def beat():
                while not alive.wait(interval) and not self.stop.is_set():
                    try:
                        ws.send(json.dumps({"op": 1, "d": seq["s"]}))
                    except Exception:
                        return
            threading.Thread(target=beat, daemon=True).start()
            ws.send(json.dumps({"op": 2, "d": {"token": self.cfg["bot_token"], "intents": self.INTENTS,
                                               "properties": {"os": "agency", "browser": "agency",
                                                              "device": "agency"}}}))
            allowed = set(str(u) for u in self.cfg.get("allowed_user_ids") or [])
            self.status = "listening"
            while not self.stop.is_set():
                try:
                    raw = ws.recv()
                except ws_mod.WebSocketTimeoutException:
                    continue
                if not raw:
                    return
                msg = json.loads(raw)
                if msg.get("s") is not None:
                    seq["s"] = msg["s"]
                if msg.get("op") in (7, 9):  # reconnect / invalid session
                    return
                if msg.get("t") == "MESSAGE_CREATE":
                    d = msg["d"]
                    author = d.get("author") or {}
                    if (d.get("channel_id") == str(self.cfg["channel_id"]) and not author.get("bot")
                            and d.get("content") and (not allowed or str(author.get("id")) in allowed)):
                        self.on_message(self.channel, d["content"], author.get("username"))
        finally:
            alive.set()
            ws.close()


def build(channels_needed: set[str], on_message, stop: threading.Event, on_tap=None) -> list[Listener]:
    chans = core.channels_config()
    out: list[Listener] = []
    tg: dict[str, dict] = {}
    for name in sorted(channels_needed):
        c = chans.get(name)
        if not c:
            continue
        k = c.get("type")
        if k == "telegram":
            tg.setdefault((c["bot_token"], c.get("api_base", "https://api.telegram.org")), {})[str(c["chat_id"])] = name
        elif k == "smtp" and c.get("imap_host"):
            out.append(ImapListener(name, c, on_message, stop))
        elif k == "slack" and c.get("app_token"):
            out.append(SlackListener(name, c, on_message, stop))
        elif k == "discord" and c.get("bot_token"):
            out.append(DiscordListener(name, c, on_message, stop))
    for (token, base), chats in tg.items():
        out.append(TelegramListener(token, chats, on_message, stop, base, on_tap))
    return out
