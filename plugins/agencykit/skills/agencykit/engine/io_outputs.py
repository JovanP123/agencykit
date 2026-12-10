"""Outputs: what happens with a run's result and the items it emitted.

A run produces
  - result: its final text (Claude's reply or the script's message); NOTHING_TO_REPORT = silent
  - items:  structured records emitted with ak.emit(...) / the emit_items tool, optionally aimed at
            specific outputs by name (see core.output_name)

Per output type:
  channel  the result is sent (for a run woken by a message, the reply goes back to that conversation)
  agent    mode "always": the items (or the result) are passed on after every run;
           mode "agent"/"approval": nothing here, the agent pings explicitly (trigger_agent / propose)
  folder   one file per item (or one file with the result)
  log      items are appended (jsonl, csv or sqlite in agents/<name>/data/) for other agents to read
  sheet    items appended as rows; doc: the result appended as text
"""
from __future__ import annotations

import csv
import json
import re
import sqlite3
from pathlib import Path

import core
import notify

SILENT = "NOTHING_TO_REPORT"


# ---------------------------------------------------------------- logs (shared with io_inputs)

def log_file(agent: str, log: str) -> Path | None:
    d = core.agent_dir(agent) / "data"
    for ext in ("jsonl", "csv", "db"):
        p = d / f"{log}.{ext}"
        if p.exists():
            return p
    return None


def append_log(agent: str, log: str, fmt: str, records: list[dict]) -> None:
    d = core.agent_dir(agent) / "data"
    d.mkdir(parents=True, exist_ok=True)
    stamp = core.iso(core.now())
    rows = [{"ts": stamp, **(r if isinstance(r, dict) else {"value": r})} for r in records]
    if fmt == "jsonl":
        with open(d / f"{log}.jsonl", "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    elif fmt == "csv":
        p = d / f"{log}.csv"
        fields = []
        if p.exists():
            with open(p, newline="", encoding="utf-8") as f:
                fields = next(csv.reader(f), [])
        for r in rows:
            fields += [k for k in r if k not in fields]
        old = []
        if p.exists():
            with open(p, newline="", encoding="utf-8") as f:
                old = list(csv.DictReader(f))
        with open(p, "w", newline="", encoding="utf-8") as f:  # rewrite: new columns may appear
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            for r in old + rows:
                w.writerow({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
                            for k, v in r.items()})
    else:
        with sqlite3.connect(d / f"{log}.db") as db:
            db.execute("CREATE TABLE IF NOT EXISTS records (id INTEGER PRIMARY KEY, ts TEXT, data TEXT)")
            db.executemany("INSERT INTO records (ts, data) VALUES (?, ?)",
                           [(r["ts"], json.dumps(r, ensure_ascii=False)) for r in rows])


def read_log(agent: str, log: str, after: int = 0, limit: int | None = None) -> tuple[list[dict], int]:
    """Records after cursor `after`; returns (records, new_cursor)."""
    p = log_file(agent, log)
    if not p:
        return [], after
    if p.suffix == ".jsonl":
        lines = [l for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
        recs, cur = [json.loads(l) for l in lines[after:]], len(lines)
    elif p.suffix == ".csv":
        with open(p, newline="", encoding="utf-8") as f:
            allrows = list(csv.DictReader(f))
        recs, cur = allrows[after:], len(allrows)
    else:
        with sqlite3.connect(p) as db:
            rows = db.execute("SELECT id, data FROM records WHERE id > ? ORDER BY id", (after,)).fetchall()
        recs = [json.loads(d) for _, d in rows]
        cur = rows[-1][0] if rows else after
    if limit is not None:
        recs = recs[-limit:]
    return recs, cur


# ---------------------------------------------------------------- helpers

def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return s[:60] or "item"


def _item_text(item) -> str:
    if isinstance(item, dict):
        for k in ("content", "text", "body"):
            if isinstance(item.get(k), str):
                return item[k]
        return json.dumps(item, ensure_ascii=False, indent=2)
    return str(item)


def emitted(run_dir: Path) -> list[dict]:
    p = run_dir / "items.jsonl"
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def record_emit(run_dir: Path, items: list, to: list[str] | None) -> None:
    with open(run_dir / "items.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"to": to, "items": items}, ensure_ascii=False) + "\n")


def say(cfg: dict, channel: str, text: str, subject: str | None = None) -> None:
    """Send to a channel and, if it is one of the agent's conversations, record it in the thread."""
    notify.send(channel, text, subject)
    if core.DRY_RUN:
        return
    if channel in core.message_channels(cfg):
        core.append_thread(cfg["name"], channel, "agent", text)


def send_checklist(cfg: dict, channel: str, title: str, items: list) -> dict:
    """Send a tap-to-tick checklist (see core.new_checklist) and keep its state."""
    cl = core.new_checklist(channel, title, items)
    cl["message_id"] = notify.send_checklist(channel, cfg["name"], cl)
    core.save_checklist(cfg["name"], cl)
    if not core.DRY_RUN and channel in core.message_channels(cfg):
        core.append_thread(cfg["name"], channel, "agent", core.checklist_text(cl))
    return cl


# ---------------------------------------------------------------- dispatch

def dispatch(cfg: dict, event: dict, result: str, run_dir: Path) -> list[str]:
    """Send the run's result/items to every output. Returns labels of what was delivered."""
    name = cfg["name"]
    done: list[str] = []
    batches = emitted(run_dir)
    silent = not result or result == SILENT

    def items_for(o: dict) -> list:
        oname = core.output_name(o)
        got = [it for b in batches if not b.get("to") or oname in b["to"] for it in b["items"]]
        if not got and not silent and not batches:
            got = [{"text": result}]
        return got

    def attempt(label: str, fn) -> None:
        if core.DRY_RUN:  # list what would be delivered, deliver nothing
            o = next((o for o in cfg["outputs"] if core.output_name(o) == label), None)
            what = (f"{len(items_for(o))} item(s)" if o and o["type"] in ("log", "folder", "sheet", "agent")
                    else f"the result ({len(result)} chars)")
            core.dry_note(f"output {label}: would get {what}")
            done.append(label)
            return
        try:
            fn()
            done.append(label)
        except Exception as e:
            core.engine_log(f"{name}: output {label} failed: {e}")

    # conversation reply
    if event.get("type") == "message" and not silent:
        attempt(f"reply:{event['channel']}", lambda: say(cfg, event["channel"], result))

    for o in cfg["outputs"]:
        k, label = o["type"], core.output_name(o)
        if k == "channel":
            if silent or not o.get("send_result", True) or event.get("type") == "message":
                continue
            attempt(label, lambda o=o: say(cfg, o["channel"], result, subject=f"[{name}]"))
        elif k == "agent" and o.get("mode", "agent") == "always":
            items = items_for(o)
            if items:
                payload = items if o.get("batch", "item") == "item" else [items]
                attempt(label, lambda o=o, p=payload: core.ping_agent(
                    name, o["agent"], p, batch="item", chain=event.get("chain")))
        elif k == "folder":
            items = items_for(o)
            if items:
                def write(o=o, items=items):
                    d = Path(o["path"]).expanduser()
                    d.mkdir(parents=True, exist_ok=True)
                    tmpl = o.get("filename", "{date}-{time}-{slug}.md")
                    for n, it in enumerate(items, 1):
                        title = it.get("title") if isinstance(it, dict) else None
                        fn = tmpl.format(date=core.now().strftime("%Y-%m-%d"), time=core.now().strftime("%H%M%S"),
                                         slug=_slug(title or _item_text(it)[:60]), n=n, agent=name)
                        (d / fn).write_text(_item_text(it), encoding="utf-8")
                attempt(label, write)
        elif k == "log":
            items = items_for(o)
            if items:
                attempt(label, lambda o=o, items=items: append_log(name, o["name"], o.get("format", "jsonl"), items))
        elif k == "sheet":
            items = items_for(o)
            if items:
                def rows(o=o, items=items):
                    import google_io
                    cols = o.get("columns")
                    out = []
                    for it in items:
                        if isinstance(it, dict):
                            out.append([str(it.get(c, "")) for c in cols] if cols else [str(v) for v in it.values()])
                        elif isinstance(it, list):
                            out.append([str(v) for v in it])
                        else:
                            out.append([str(it)])
                    google_io.append_rows(o["spreadsheet_id"], o.get("range", "A:Z"), out)
                attempt(label, rows)
        elif k == "doc" and not silent:
            def doc(o=o):
                import google_io
                google_io.append_doc_text(o["document_id"], f"[{core.now():%Y-%m-%d %H:%M}] {result}")
            attempt(label, doc)
    return done
