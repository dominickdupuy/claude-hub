"""The iPhone widget: a small read-only summary, and the script that shows it.

iOS lets no web app draw a widget, so the widget is a script for the free app Scriptable. It asks
GET /api/widget with a key of its own, which opens nothing else: no transcripts, no messages, no
control. The script holds no key. It carries a pairing code that works once, within ten minutes;
on its first run it trades the code for the key and keeps that in the phone's Keychain.
"""
from __future__ import annotations

import secrets
import threading
import time
from pathlib import Path

from . import phone, state_words

CODE_LIFE_S = 600
MAX_ITEMS = 4
SCRIPT = Path(__file__).with_name("static") / "widget.scriptable.js"


class Pairing:
    """One pairing code at a time, in memory only."""

    def __init__(self, clock=time.monotonic):
        self._clock, self._lock = clock, threading.Lock()
        self._code: tuple[str, float] | None = None

    def new(self) -> str:
        code = secrets.token_urlsafe(24)
        with self._lock:
            self._code = (code, self._clock() + CODE_LIFE_S)
        return code

    def take(self, given) -> bool:
        with self._lock:
            if self._code is None or not isinstance(given, str):
                return False
            code, until = self._code
            if self._clock() >= until:
                self._code = None
                return False
            if not secrets.compare_digest(given.encode(), code.encode()):
                return False
            self._code = None
            return True


def script(origin: str, code: str) -> str:
    return SCRIPT.read_text(encoding="utf-8").replace("__HUB_ORIGIN__", origin).replace("__PAIRING_CODE__", code)


def new_key(store: phone.Store) -> str:
    """A new widget key; the one before stops working."""
    key = phone.new_key()
    store.update(lambda d: d.__setitem__("widget", {"key": phone.key_hash(key)}))
    return key


def forget(store: phone.Store) -> None:
    store.update(lambda d: d.pop("widget", None))


def key_ok(store: phone.Store, headers) -> bool:
    entry = store.read().get("widget")
    return isinstance(entry, dict) and phone.key_ok(phone.bearer(headers), entry.get("key"))


def summary(rows: list[dict], jobs: dict, pc_name: str, names: bool, clean=lambda s: s) -> dict:
    """What the widget shows: counts, and the few sessions that matter most."""
    c = state_words.counts(rows)["by_state"]
    show = [r for r in rows if state_words.state_of(r) in ("needs_you", "working")]
    show.sort(key=lambda r: str(r.get("last_activity") or ""), reverse=True)
    show.sort(key=lambda r: state_words.ORDER[state_words.state_of(r)])
    items = []
    for r in show[:MAX_ITEMS]:
        title = r.get("title") or r.get("name") or "Session"
        items.append({
            "state": state_words.state_of(r), "reason": state_words.reason_of(r),
            "title": " ".join(clean(str(title)).split())[:60] if names else "Session",
            "where": r.get("machine") or pc_name})
    return {"pc": pc_name, "at": int(time.time()), "needs_you": c.get("needs_you", 0), "working": c.get("working", 0),
            "idle": c.get("idle", 0), "jobs": {"running": jobs.get("running", 0), "queued": jobs.get("queued", 0)},
            "items": items}


def job_counts(conn) -> dict:
    out = {"running": 0, "queued": 0}
    for status, n in conn.execute("SELECT status, count(*) FROM jobs WHERE status IN ('queued', 'starting', 'running') "
                                  "GROUP BY status").fetchall():
        out["queued" if status == "queued" else "running"] += int(n)
    return out


