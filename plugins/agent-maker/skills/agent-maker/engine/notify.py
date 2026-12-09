"""Message channels: telegram, smtp (email), discord and slack webhooks.

Channels are named in config/channels.json, for example:
{
  "telegram_me": {"type": "telegram", "bot_token": "123:ABC", "chat_id": "123456"},
  "mail_me":     {"type": "smtp", "host": "smtp.gmail.com", "port": 587,
                  "user": "me@gmail.com", "password": "app-password", "to": "me@gmail.com"},
  "discord":     {"type": "discord", "webhook_url": "https://discord.com/api/webhooks/..."},
  "slack":       {"type": "slack", "webhook_url": "https://hooks.slack.com/services/..."},
  "whatsapp":    {"type": "whatsapp", "access_token": "EAAG...", "phone_number_id": "1234567890",
                  "to": "38970123456"}
}

WhatsApp uses the Meta WhatsApp Cloud API. Free-form text is delivered only within 24h of the
recipient's last message to the business number; outside that window Meta requires an approved
template, set "template": "<name>" (and optionally "template_lang", default "en_US") to send that
template instead, with the text as its single body parameter.
"""
from __future__ import annotations

import json
import smtplib
import urllib.request
from email.message import EmailMessage

from core import CONFIG, read_json

UA = "AgentSkill/1.0"


def load_channels() -> dict:
    return read_json(CONFIG / "channels.json", {}) or {}


def _post_json(url: str, payload: dict, headers: dict | None = None) -> None:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": UA, **(headers or {})},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        r.read()


def _chunks(text: str, size: int) -> list[str]:
    return [text[i:i + size] for i in range(0, len(text), size)] or [""]


def send(channel: str, text: str, subject: str | None = None) -> None:
    channels = load_channels()
    if channel not in channels:
        raise KeyError(f"channel '{channel}' is not defined in config/channels.json")
    ch = channels[channel]
    kind = ch.get("type")
    if kind == "telegram":
        url = f"https://api.telegram.org/bot{ch['bot_token']}/sendMessage"
        body = f"{subject}\n\n{text}" if subject else text
        for part in _chunks(body, 4000):
            _post_json(url, {"chat_id": ch["chat_id"], "text": part, "disable_web_page_preview": True})
    elif kind == "smtp":
        msg = EmailMessage()
        msg["Subject"] = subject or "Agent report"
        msg["From"] = ch.get("from", ch["user"])
        msg["To"] = ch["to"]
        msg.set_content(text)
        port = int(ch.get("port", 587))
        if port == 465:
            with smtplib.SMTP_SSL(ch["host"], port, timeout=30) as s:
                s.login(ch["user"], ch["password"])
                s.send_message(msg)
        else:
            with smtplib.SMTP(ch["host"], port, timeout=30) as s:
                s.starttls()
                s.login(ch["user"], ch["password"])
                s.send_message(msg)
    elif kind == "discord":
        body = f"**{subject}**\n{text}" if subject else text
        for part in _chunks(body, 1900):
            _post_json(ch["webhook_url"], {"content": part})
    elif kind == "slack":
        body = f"*{subject}*\n{text}" if subject else text
        _post_json(ch["webhook_url"], {"text": body})
    elif kind == "whatsapp":
        url = f"https://graph.facebook.com/{ch.get('api_version', 'v21.0')}/{ch['phone_number_id']}/messages"
        auth = {"Authorization": f"Bearer {ch['access_token']}"}
        body = f"*{subject}*\n{text}" if subject else text
        for part in _chunks(body, 4000):
            if ch.get("template"):
                payload = {"messaging_product": "whatsapp", "to": ch["to"], "type": "template",
                           "template": {"name": ch["template"],
                                        "language": {"code": ch.get("template_lang", "en_US")},
                                        "components": [{"type": "body",
                                                        "parameters": [{"type": "text", "text": part}]}]}}
            else:
                payload = {"messaging_product": "whatsapp", "to": ch["to"], "type": "text",
                           "text": {"body": part, "preview_url": False}}
            _post_json(url, payload, auth)
    else:
        raise ValueError(f"channel '{channel}' has unknown type '{kind}'")


def telegram_chat_ids(bot_token: str) -> list[dict]:
    """Chats that recently messaged the bot. Send the bot any message first."""
    url = f"https://api.telegram.org/bot{bot_token}/getUpdates"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read())
    seen = {}
    for u in data.get("result", []):
        m = u.get("message") or u.get("channel_post") or {}
        c = m.get("chat")
        if c:
            seen[c["id"]] = {"chat_id": c["id"], "name": c.get("title") or c.get("username") or c.get("first_name")}
    return list(seen.values())
