"""Inputs: data the engine gathers before a run, deterministically (no Claude needed).

The run gets {"trigger": <event>, "<input name>": <data>, ...} as inputs.json; scripts read it with
ak.inputs(), Claude sees it in its prompt. "only_new" inputs keep a cursor in state.json that is
committed only when the run succeeds, so a failed run sees the same new data again.
"""
from __future__ import annotations

import fnmatch
import html
import re
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import core
import io_outputs

UA = "Mozilla/5.0 (compatible; Agency/2.0)"
MAX_BYTES = 400_000


def _fetch(url: str) -> tuple[str, str]:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read(MAX_BYTES)
        ctype = r.headers.get("Content-Type", "")
        charset = r.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, errors="replace"), ctype


def _html_to_text(s: str) -> str:
    s = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h\d|tr)>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    s = re.sub(r"[ \t]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1]


def _rss_items(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text.encode("utf-8", errors="replace"))
    items = []
    for el in root.iter():
        if _strip_ns(el.tag) not in ("item", "entry"):
            continue
        d = {}
        for c in el:
            t = _strip_ns(c.tag)
            if t == "link":
                d.setdefault("link", c.get("href") or (c.text or "").strip())
            elif t in ("title", "guid", "id", "pubDate", "published", "updated", "description", "summary",
                       "content", "encoded"):  # Atom <content>, RSS <content:encoded>
                d.setdefault(t, (c.text or "").strip())
        summary = _html_to_text(d.get("description") or d.get("summary") or "")[:500]
        item = {"id": d.get("guid") or d.get("id") or d.get("link") or d.get("title"),
                "title": d.get("title", ""), "link": d.get("link", ""),
                "published": d.get("pubDate") or d.get("published") or d.get("updated", ""),
                "summary": summary}
        content = _html_to_text(d.get("content") or d.get("encoded") or "")[:4000]
        if content and content != summary:
            item["content"] = content  # the article text the feed carries, when it carries more than a summary
        items.append(item)
    return items


def _folder_files(path: str, pattern: str, recursive: bool) -> dict[str, dict]:
    base = Path(path).expanduser()
    if not base.exists():
        raise RuntimeError(f"folder not found: {base}")
    it = base.rglob("*") if recursive else base.iterdir()
    out = {}
    for p in it:
        if p.is_file() and fnmatch.fnmatch(p.name, pattern):
            st = p.stat()
            out[str(p)] = {"path": str(p), "size": st.st_size, "modified": st.st_mtime}
    return out


def prepare(cfg: dict, event: dict) -> tuple[dict, dict]:
    """Returns (inputs, cursor_updates). Errors are reported inside inputs, not raised."""
    state = core.load_state(cfg["name"]).get("inputs", {})
    data: dict = {"trigger": event}
    updates: dict = {}
    for idx, inp in enumerate(cfg["inputs"]):
        name = core.input_name(inp, idx)
        k = inp["type"]
        only_new = inp.get("only_new", k in ("rss", "folder", "log"))
        prev = state.get(name, {})
        try:
            if k == "url":
                text, ctype = _fetch(inp["url"])
                if "json" in ctype:
                    data[name] = text
                else:
                    data[name] = _html_to_text(text) if "html" in ctype or "<html" in text[:500].lower() else text
            elif k == "rss":
                items = _rss_items(_fetch(inp["url"])[0])
                if only_new:
                    seen = set(prev.get("seen", []))
                    new = [i for i in items if i["id"] not in seen]
                    updates[name] = {"seen": ([i["id"] for i in items] + prev.get("seen", []))[:1000]}
                    items = new
                data[name] = items[: int(inp.get("max_items", 50))]
            elif k == "folder":
                files = _folder_files(inp["path"], inp.get("pattern", "*"), inp.get("recursive", False))
                if only_new:
                    snap = prev.get("snapshot", {})
                    new = [f for p, f in files.items() if snap.get(p) != f["modified"]]
                    updates[name] = {"snapshot": {p: f["modified"] for p, f in files.items()}}
                    data[name] = new
                else:
                    data[name] = list(files.values())
            elif k == "log":
                after = prev.get("cursor", 0) if only_new else 0
                recs, cur = io_outputs.read_log(inp["agent"], inp["log"], after,
                                                limit=int(inp.get("max_items", 200)))
                if only_new:
                    updates[name] = {"cursor": cur}
                data[name] = recs
            elif k == "sheet":
                import google_io
                data[name] = google_io.read_range(inp["spreadsheet_id"], inp.get("range", "A:Z"))
        except Exception as e:
            data[name] = {"error": str(e)[:300]}
    return data, updates


def commit(name: str, updates: dict) -> None:
    if not updates:
        return
    st = core.load_state(name)
    st.setdefault("inputs", {}).update(updates)
    core.save_state(name, st)
