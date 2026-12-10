"""Message channels: telegram, smtp (email), discord and slack webhooks.

Channels are named in config/channels.json, for example:
{
  "telegram_me": {"type": "telegram", "bot_token": "123:ABC", "chat_id": "123456"},
  "mail_me":     {"type": "smtp", "host": "smtp.gmail.com", "port": 587,
                  "user": "me@gmail.com", "password": "app-password", "to": "me@gmail.com"},
  "discord":     {"type": "discord", "webhook_url": "https://discord.com/api/webhooks/..."},
  "slack":       {"type": "slack", "webhook_url": "https://hooks.slack.com/services/..."},

Two-way (the channel can also wake agents, see listeners.py):
  telegram: always (only messages from chat_id are accepted)
  smtp:     add "imap_host" (e.g. imap.gmail.com); replies from "allowed_from" (default: "to") are read
  slack:    {"type": "slack", "bot_token": "xoxb-...", "app_token": "xapp-...", "channel_id": "C...",
             "allowed_user_ids": ["U..."]}   (Socket Mode; needs `pip install websocket-client`)
  discord:  {"type": "discord", "bot_token": "...", "channel_id": "...", "allowed_user_ids": ["..."]}
            (gateway; Message Content intent on; needs `pip install websocket-client`)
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

import core
from core import CONFIG, read_json

UA = "Agency/1.0"


def load_channels() -> dict:
    return read_json(CONFIG / "channels.json", {}) or {}


def channel_label(channel: str) -> str:
    return f"{channel} ({load_channels().get(channel, {}).get('type', '?')})"


def _post_json(url: str, payload: dict, headers: dict | None = None) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": UA, **(headers or {})},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
    try:
        return json.loads(body or b"{}")
    except ValueError:
        return {}


def _telegram(ch: dict, method: str, payload: dict) -> dict:
    return _post_json(f"{ch.get('api_base', 'https://api.telegram.org')}/bot{ch['bot_token']}/{method}", payload)


# ---------------------------------------------------------------- checklists (see core.new_checklist)

def checklist_markup(agent: str, cl: dict) -> dict:
    """One full-width button per item; callback_data stays under Telegram's 64 bytes."""
    return {"inline_keyboard": [[{"text": ("☑ " if it["done"] else "☐ ") + it["text"][:200],
                                  "callback_data": f"ck:{agent}:{cl['id']}:{i}"}]
                                for i, it in enumerate(cl["items"])]}


def send_checklist(channel: str, agent: str, cl: dict) -> int | None:
    """Send a checklist. Telegram: tappable buttons, returns the message id. Elsewhere: plain text."""
    if core.DRY_RUN:
        core.dry_note(f"would send checklist to {channel}:\n{core.checklist_text(cl)}")
        return None
    channels = load_channels()
    if channel not in channels:
        raise KeyError(f"channel '{channel}' is not defined in config/channels.json")
    ch = channels[channel]
    if ch.get("type") != "telegram":
        send(channel, core.checklist_text(cl))
        return None
    parts = _chunks(cl.get("title") or "Checklist", 4000)
    for part in parts[:-1]:
        _telegram(ch, "sendMessage", {"chat_id": ch["chat_id"], "text": part, "disable_web_page_preview": True})
    r = _telegram(ch, "sendMessage", {"chat_id": ch["chat_id"], "text": parts[-1], "disable_web_page_preview": True,
                                      "reply_markup": checklist_markup(agent, cl)})
    return (r.get("result") or {}).get("message_id")


def update_checklist(channel: str, agent: str, cl: dict) -> None:
    ch = load_channels().get(channel) or {}
    if ch.get("type") == "telegram" and cl.get("message_id"):
        _telegram(ch, "editMessageReplyMarkup", {"chat_id": ch["chat_id"], "message_id": cl["message_id"],
                                                 "reply_markup": checklist_markup(agent, cl)})


def answer_tap(channel: str, callback_id: str, text: str | None = None) -> None:
    """Stop the button's loading spinner (Telegram requires an answer to every tap)."""
    ch = load_channels().get(channel) or {}
    if ch.get("type") == "telegram":
        _telegram(ch, "answerCallbackQuery", {"callback_query_id": callback_id, **({"text": text} if text else {})})


def _chunks(text: str, size: int) -> list[str]:
    return [text[i:i + size] for i in range(0, len(text), size)] or [""]


def send(channel: str, text: str, subject: str | None = None) -> None:
    if core.DRY_RUN:
        core.dry_note(f"would send to {channel}: {(subject + ': ') if subject else ''}{text}")
        return
    channels = load_channels()
    if channel not in channels:
        raise KeyError(f"channel '{channel}' is not defined in config/channels.json")
    ch = channels[channel]
    kind = ch.get("type")
    if kind == "telegram":
        url = f"{ch.get('api_base', 'https://api.telegram.org')}/bot{ch['bot_token']}/sendMessage"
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
            if ch.get("bot_token") and ch.get("channel_id"):
                _post_json(f"https://discord.com/api/v10/channels/{ch['channel_id']}/messages",
                           {"content": part}, {"Authorization": f"Bot {ch['bot_token']}"})
            else:
                _post_json(ch["webhook_url"], {"content": part})
    elif kind == "slack":
        body = f"*{subject}*\n{text}" if subject else text
        if ch.get("bot_token") and ch.get("channel_id"):
            req = urllib.request.Request(
                "https://slack.com/api/chat.postMessage",
                data=json.dumps({"channel": ch["channel_id"], "text": body}).encode(),
                headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": UA,
                         "Authorization": f"Bearer {ch['bot_token']}"})
            with urllib.request.urlopen(req, timeout=30) as r:
                res = json.loads(r.read())
            if not res.get("ok"):
                raise RuntimeError(f"slack: {res.get('error')}")
        else:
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
