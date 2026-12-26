"""Sessions of the user's other PCs, reported to this hub over their own Tailscale network.

The other PC runs hooks/remote.py, one standard-library file, as a Claude Code hook. For each
session event it posts a few fields to POST /api/remote/hook:

    event, session_id, notification_type, folder (its last part only), title (the start of the
    first prompt, cut), error (its kind), link (the session's page on claude.ai, when it has one)

Never the transcript, a reply, a full path, or anything that could control the session. In return
the other PC gets nothing back: its key only lets it report. This hub shows such a session next to
its own, view only: it can't message, resume or close it.

Each PC has its own key, made by `python -m hub remote add <name>` and stored here as a hash.
Session states live in remote-sessions.json; alerts go through hub/alerts.py like any other, so
the digest, the app's Alerts tab and the notifications cover them.
"""
from __future__ import annotations

import collections
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from . import config as hubconfig
from . import phone

log = logging.getLogger("hub.remotes")

FILE_NAME = "remote-sessions.json"
MAX_BYTES = 16 * 1024
MAX_SESSIONS = 200              # per PC, the newest
MAX_PER_MINUTE = 120            # events per PC
QUIET_AFTER = timedelta(hours=3)
GONE_AFTER = timedelta(hours=24)
EVENTS = {"SessionStart", "UserPromptSubmit", "Notification", "Stop", "StopFailure", "SessionEnd", "Interrupt"}
WAITING = {"permission_prompt", "elicitation_dialog", "agent_needs_input"}
_SID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")
_KIND = re.compile(r"^[a-z][a-z_ ]{0,39}$")        # an error's kind, never its text
_LINK = re.compile(r"^https://claude\.ai/code/session_[A-Za-z0-9]{8,80}$")


def valid_name(name) -> bool:
    return hubconfig.valid_profile_id(name)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds") + "Z"


def _parse(s) -> datetime | None:
    try:
        return datetime.fromisoformat(str(s).rstrip("Z"))
    except ValueError:
        return None


def _line(v, n: int) -> str | None:
    if not isinstance(v, str):
        return None
    v = " ".join("".join(c if c.isprintable() else " " for c in v[:n * 4]).split())
    return v[:n] or None


def add(store: phone.Store, name: str, taken=()) -> str:
    """Register a PC (or give it a new key) and return the key. It is shown this once."""
    if not valid_name(name):
        raise ValueError("use a short name: lower-case letters, digits, - or _ (at most 24)")
    if name in taken or name == "hub":
        raise ValueError("%r is already the name of one of this PC's accounts" % name)
    key = phone.new_key()
    store.update(lambda d: d.setdefault("remotes", {}).__setitem__(name, {"key": phone.key_hash(key), "added": _iso(_now())}))
    return key


def remove(store: phone.Store, name: str) -> bool:
    found = []
    store.update(lambda d: found.append((d.get("remotes") or {}).pop(name, None)))
    return found[0] is not None


class Remotes:
    def __init__(self, hub, store: phone.Store, *, now=_now):
        self.hub, self.store, self.now = hub, store, now
        self.path = store.root / FILE_NAME
        self._lock = threading.RLock()
        self._times: dict[str, collections.deque] = {}
        self._rows: dict[tuple[str, str], dict] = {}
        try:
            for r in json.loads(self.path.read_text(encoding="utf-8")):
                if isinstance(r, dict) and r.get("pc") and r.get("id"):
                    self._rows[(r["pc"], r["id"])] = r
        except (OSError, ValueError, TypeError):
            pass

    def names(self) -> list[str]:
        r = self.store.read().get("remotes")
        return sorted(r) if isinstance(r, dict) else []

    def caller(self, headers) -> str | None:
        """The PC whose key this request carries, or None."""
        name = headers.get("x-hub-machine", "")
        entry = (self.store.read().get("remotes") or {}).get(name)
        return name if isinstance(entry, dict) and phone.key_ok(phone.bearer(headers), entry.get("key")) else None

    # ---- intake
    def allow(self, pc: str) -> bool:
        """At most MAX_PER_MINUTE events a minute from one PC."""
        with self._lock:
            now, times = time.monotonic(), self._times.setdefault(pc, collections.deque())
            while times and now - times[0] >= 60:
                times.popleft()
            if len(times) >= MAX_PER_MINUTE:
                return False
            times.append(now)
            return True

    def record(self, pc: str, body: dict) -> dict | None:
        """Take one event. ValueError for one that makes no sense; None for one that a later event
        of the session has overtaken (the hooks run in the background, each in its own process);
        else the hook-shaped event for hub.alerts.record_event."""
        event, sid = body.get("event"), body.get("session_id")
        if event not in EVENTS or not isinstance(sid, str) or not _SID.match(sid):
            raise ValueError("bad event")
        now = self.now()
        ntype = _line(body.get("notification_type"), 64)
        with self._lock:
            row = self._rows.get((pc, sid)) or {"pc": pc, "id": sid, "started": _iso(now), "state": "idle"}
            at = body.get("at")
            if isinstance(at, (int, float)) and not isinstance(at, bool):
                if at < row.get("at", 0) and at > row["at"] - 600:      # (further back: the clock was changed)
                    return None
                row["at"] = at
            row["last"], row["event"] = _iso(now), event
            for key, n in (("folder", 80), ("title", 80)):
                v = _line(body.get(key), n)
                if v and (key == "folder" or not row.get("title") or body.get("title_is_name") is True):
                    row[key] = self.hub.redactor.text(v)
            if isinstance(body.get("link"), str) and _LINK.match(body["link"]):
                row["link"] = body["link"]
            if event == "UserPromptSubmit":
                row.update(state="working", reason=None)
            elif event == "StopFailure":
                row.update(state="needs_you", reason="stop_failure")
            elif event == "SessionEnd":
                row.update(state="ended", reason=None)
            elif event == "Notification":
                if ntype in WAITING:
                    row.update(state="needs_you", reason=ntype)
                elif ntype == "idle_prompt" and row["state"] == "working":
                    row.update(state="idle", reason=None)
            else:       # SessionStart, Stop, Interrupt (Esc): the process is there and nothing is running
                row.update(state="idle", reason=None)
            self._rows[(pc, sid)] = row
            mine = sorted((k for k in self._rows if k[0] == pc), key=lambda k: self._rows[k].get("last") or "")
            for k in mine[:-MAX_SESSIONS]:
                del self._rows[k]
            self._save()
        hook = {"hook_event_name": event, "session_id": sid, "cwd": row.get("folder")}
        if ntype:
            hook["notification_type"] = ntype
        if event in ("StopFailure", "SessionEnd"):
            err, reason = body.get("error"), body.get("reason")
            if err:
                hook["error"] = err if isinstance(err, str) and _KIND.match(err) else "error"
            hook["reason"] = reason if isinstance(reason, str) and _KIND.match(reason) else "other"
        return hook

    def _save(self) -> None:
        try:
            hubconfig._write_json(self.path, list(self._rows.values()))
        except OSError as e:
            log.warning("can't write %s: %s", FILE_NAME, type(e).__name__)

    def sweep(self) -> list[tuple[str, str]]:
        """Sessions not heard from for a day count as ended (a PC that was switched off sends no
        last word), and so do those of a PC that was removed. Returns them, so that their open
        alerts can be closed."""
        cut, out, names = self.now() - GONE_AFTER, [], set(self.names())
        with self._lock:
            for key, r in self._rows.items():
                if r["state"] != "ended" and (r["pc"] not in names or (_parse(r.get("last")) or cut) <= cut):
                    r.update(state="ended", reason=None)
                    out.append(key)
            if out:
                self._save()
        return out

    # ---- what the API shows
    def rows(self, days: int = 7) -> list[dict]:
        """In the shape of GET /api/sessions, with `remote: true` and no way to reach them."""
        names, now, out = set(self.names()), self.now(), []
        with self._lock:
            items = [dict(r) for r in self._rows.values()]
        for r in items:
            last = _parse(r.get("last"))
            if r["pc"] not in names or last is None:
                continue
            state = r["state"] if r["state"] in ("working", "needs_you", "idle", "ended") else "idle"
            if state == "ended" and now - last > timedelta(days=days):
                continue
            silent = state in ("working", "needs_you") and now - last > QUIET_AFTER
            out.append({
                "profile": r["pc"], "session_id": r["id"], "remote": True, "machine": r["pc"],
                "title": r.get("title"), "name": None, "cwd": r.get("folder"), "kind": "interactive",
                "live": state != "ended", "status": state, "ui_state": state, "ui_reason": r.get("reason"),
                "attention_reason": r.get("reason"), "needs_attention": state == "needs_you",
                "ui_note": "not heard from for %d h" % ((now - last).total_seconds() // 3600) if silent else None,
                "last_activity": r["last"], "last_event_at": r["last"], "started_at": r.get("started"),
                "can_send": False, "send_via": "none", "has_transcript": False, "link": r.get("link")})
        return out
