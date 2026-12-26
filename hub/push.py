"""Notifications on the phone: standard web push, sent straight from this PC.

    alert (hub/alerts.py) -> Notifier (what is worth a notification, and when) -> the browser
    maker's push service (Apple, Google, Mozilla, Microsoft) -> the phone

What leaves the PC. The text is encrypted for the one device it goes to (RFC 8291), so the push
service can't read it. It sees that a push was sent, when, and to which device. Every message is
padded to a multiple of 256 bytes, so its length says little. The text itself holds counts and
kinds ("1 permission prompt on my-pc"); session titles only when "names" is turned on; never a
prompt, a reply, a path or a command.

Quiet by design. Nothing is sent
- for a prompt that is answered within GRACE_S seconds (on this PC; another PC of yours does not say
  when a prompt there was approved),
- for a session that only waits for its next prompt (unless its last reply asked something),
- more often than every GAP_S seconds, or GAP_FINISHED_S when things only finished: what happens
  in between goes into the next notification together,
- more than MAX_PER_HOUR times an hour,
- during the quiet hours: one summary follows when they end.
"""
from __future__ import annotations

import base64
import collections
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

from . import gate, phone, state_words

log = logging.getLogger("hub.push")

GRACE_S = 45
GAP_S = 120
GAP_FINISHED_S = 900
MAX_PER_HOUR = 8
MAX_AGE = timedelta(hours=24)
MAX_TRIES = 5
MAX_DEVICES = 10
TICK_S = 5.0
CURSOR = "push_cursor"
# Only these services are ever contacted, whatever address a browser hands in.
SERVICES = ("web.push.apple.com", "fcm.googleapis.com", "updates.push.services.mozilla.com",
            "push.services.mozilla.com", "notify.windows.com")
CONTACT = "https://github.com/dominickdupuy/claude-hub"      # VAPID wants a contact; nothing personal

NEEDS = {"permission_prompt": "permission prompt", "elicitation_dialog": "question",
         "agent_needs_input": "question", "notice": "notice", "idle_prompt": "question"}
FAILED = {"stop_failure": "failed turn", "session_error": "session that ended with an error",
          "job_failed": "failed job", "usage_limit": "usage limit", "token_budget": "used-up budget",
          "account_paused": "paused account", "capacity_critical": "memory warning"}
PROMPTS = {"permission_prompt", "elicitation_dialog", "agent_needs_input", "idle_prompt"}
FINISHED = {"long_turn_done": "finished turn", "job_done": "finished job"}


# --------------------------------------------------------------------------------------- crypto
def b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def b64d(s: str) -> bytes:
    if not isinstance(s, str) or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", s):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(s.rstrip("=") + "=" * (-len(s.rstrip("=")) % 4))


def _point(key) -> bytes:
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    return key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def new_vapid() -> dict:
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    return {"private": b64e(key.private_numbers().private_value.to_bytes(32, "big")),
            "public": b64e(_point(key.public_key()))}


def _private(vapid: dict):
    from cryptography.hazmat.primitives.asymmetric import ec
    return ec.derive_private_key(int.from_bytes(b64d(vapid["private"]), "big"), ec.SECP256R1())


def vapid_token(vapid: dict, audience: str, now: float, ttl: int = 20 * 3600) -> str:
    """The signed note (RFC 8292) that tells the push service which server is sending."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    def part(d):
        return b64e(json.dumps(d, separators=(",", ":")).encode())
    body = part({"typ": "JWT", "alg": "ES256"}) + "." + part({"aud": audience, "exp": int(now) + ttl, "sub": CONTACT})
    r, s = decode_dss_signature(_private(vapid).sign(body.encode(), ec.ECDSA(hashes.SHA256())))
    return body + "." + b64e(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def encrypt(text: bytes, p256dh: str, auth: str, *, _key=None, _salt: bytes | None = None) -> bytes:
    """RFC 8291: `text` for one browser, as one aes128gcm record (RFC 8188)."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    def hkdf(salt, ikm, info, n):
        return HKDF(algorithm=hashes.SHA256(), length=n, salt=salt, info=info).derive(ikm)
    theirs = b64d(p256dh)
    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), theirs)
    key = _key or ec.generate_private_key(ec.SECP256R1())
    ours = _point(key.public_key())
    ikm = hkdf(b64d(auth), key.exchange(ec.ECDH(), peer), b"WebPush: info\0" + theirs + ours, 32)
    salt = _salt or os.urandom(16)
    cek = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)
    nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12)
    header = salt + (4096).to_bytes(4, "big") + bytes([len(ours)]) + ours
    return header + AESGCM(cek).encrypt(nonce, text + b"\x02", None)


def pad(text: bytes, step: int = 256) -> bytes:
    """JSON may end in spaces: they hide its length."""
    return text + b" " * (-len(text) % step)


# --------------------------------------------------------------------------------------- devices
def service_ok(endpoint) -> bool:
    try:
        u = urlsplit(endpoint)
        return (u.scheme == "https" and u.port in (None, 443) and not u.username
                and any(u.hostname == h or (u.hostname or "").endswith("." + h) for h in SERVICES))
    except (ValueError, TypeError, AttributeError):
        return False


def clean_device(body: dict) -> dict:
    """What a browser's PushSubscription holds, checked. ValueError with a readable reason."""
    sub = body.get("subscription")
    if not isinstance(sub, dict) or not isinstance(sub.get("keys"), dict):
        raise ValueError("no subscription in the request")
    endpoint = sub.get("endpoint")
    if not isinstance(endpoint, str) or len(endpoint) > 1000 or not service_ok(endpoint):
        raise ValueError("this browser uses a push service the hub does not know")
    p256dh, auth = sub["keys"].get("p256dh"), sub["keys"].get("auth")
    try:
        from cryptography.hazmat.primitives.asymmetric import ec
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b64d(p256dh))
        if len(b64d(auth)) != 16:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("the subscription's keys are not valid") from None
    origin = str(body.get("origin") or "")
    u = urlsplit(origin)
    if u.scheme not in ("https", "http") or not gate.host_ok(u.netloc) or origin != f"{u.scheme}://{u.netloc}":
        raise ValueError("bad origin")
    label = " ".join(str(body.get("label") or "").split())[:40] or "Phone"
    return {"id": secrets.token_hex(6), "label": label, "origin": origin, "endpoint": endpoint,
            "p256dh": p256dh, "auth": auth}


def public_device(d: dict) -> dict:
    return {k: d.get(k) for k in ("id", "label", "added", "last_ok", "last_error")}


# --------------------------------------------------------------------------------------- what to say
def category(kind: str, needs_user: bool) -> str | None:
    if kind in NEEDS:
        return "needs_you" if needs_user else None
    if kind in FAILED:
        return "failed"
    if kind in FINISHED:
        return "finished"
    return "needs_you" if needs_user else None


def in_quiet(settings: dict, at: datetime) -> bool:
    if not settings["quiet"]:
        return False
    def minutes(s):
        h, m = s.split(":")
        return int(h) * 60 + int(m)
    a, b, t = minutes(settings["quiet_from"]), minutes(settings["quiet_to"]), at.hour * 60 + at.minute
    return a != b and (a <= t < b if a < b else (t >= a or t < b))


def _n(n: int, one: str, many: str | None = None) -> str:
    return "%d %s" % (n, one if n == 1 else (many or one + "s"))


def _plural(kind: str) -> str:
    return "sessions that ended with an error" if kind.startswith("session that") else kind + "s"


def compose(items: list[dict], settings: dict) -> dict:
    """{title, body, path} for these alerts. Each item: {cat, kind, where, title, path}."""
    by = collections.Counter(i["cat"] for i in items)
    if by["needs_you"]:
        title = _n(by["needs_you"], "session needs you", "sessions need you")
    elif by["failed"]:
        title = "%s stopped or failed" % _n(by["failed"], "run")
    else:
        title = "%s finished" % _n(by["finished"], "run")
    order = {"needs_you": 0, "failed": 1, "finished": 2}
    items = sorted(items, key=lambda i: order[i["cat"]])
    lines = []
    if settings["names"]:
        for i in items[:3]:
            lines.append("%s: %s" % (i["title"], i["kind"]) if i["title"] else i["kind"].capitalize())
        if len(items) > 3:
            lines.append("and %d more" % (len(items) - 3))
    else:
        places = collections.OrderedDict()
        for i in items:
            places.setdefault(i["where"], collections.Counter())[i["kind"]] += 1
        for where, kinds in places.items():
            lines.append("%s on %s" % (", ".join(_n(n, k, _plural(k)) for k, n in kinds.items()), where))
    first = [i for i in items if i["cat"] == items[0]["cat"]]
    path = first[0]["path"] if len(first) == 1 else "#/alerts"
    return {"title": title, "body": "\n".join(lines)[:400], "path": path or "#/alerts"}


def message(note: dict, origin: str, badge: int) -> bytes:
    """The declarative form (iOS 18.4 and later show it without waking the service worker); the
    service worker (static/sw.js) reads the same fields everywhere else."""
    n = {"title": note["title"], "body": note["body"], "navigate": f"{origin}/{note['path']}", "silent": False,
         "app_badge": str(max(0, badge))}
    return pad(json.dumps({"web_push": 8030, "notification": n}, ensure_ascii=False).encode("utf-8"))


# --------------------------------------------------------------------------------------- sending
def _post(url: str, content: bytes, headers: dict) -> tuple[int, str]:
    import httpx
    r = httpx.post(url, content=content, headers=headers, timeout=15, follow_redirects=False)
    return r.status_code, r.text[:200]


class Notifier:
    """Decides and sends. `clock` never jumps (time.monotonic), `wall` is the time of day."""

    def __init__(self, hub, store: phone.Store, *, post=_post, clock=time.monotonic, wall=time.time,
                 local=datetime.now, utc=None):
        self.hub, self.store, self.post, self.clock, self.local = hub, store, post, clock, local
        self.wall = wall
        self.mark: dict | None = None       # what was told so far (see _load_mark)
        self.seen: dict[int, float] = {}    # alert id -> when this pass first saw it
        self.utc = utc or (lambda: datetime.now(timezone.utc).replace(tzinfo=None))
        self.sent: collections.deque = collections.deque()     # when, in the last hour
        self.retry_at, self.tries = float("-inf"), 0
        self.owed: dict[str, dict] = {}     # device id -> what only the other devices got (see _catch_up)
        self.status = {"last_error": None, "last_sent": None}
        self._tokens: dict[str, tuple[float, str]] = {}

    # ---- keys and devices
    def vapid(self) -> dict:
        v = self.store.read().get("vapid")
        if not isinstance(v, dict) or not v.get("private"):
            fresh = new_vapid()
            v = self.store.update(lambda d: d.setdefault("vapid", fresh))["vapid"]
        self.hub.redactor.add(v["private"])
        return v

    def devices(self) -> list[dict]:
        ds = self.store.read().get("devices")
        return [d for d in ds if isinstance(d, dict) and service_ok(d.get("endpoint"))] if isinstance(ds, list) else []

    def add_device(self, body: dict) -> dict:
        dev = clean_device(body)
        dev["added"] = _iso()

        def put(d):
            old = [x for x in d.get("devices") or [] if isinstance(x, dict)]
            for x in old:
                if x.get("endpoint") == dev["endpoint"]:       # the same browser again: keep its id
                    dev["id"], dev["added"] = x.get("id") or dev["id"], x.get("added") or dev["added"]
            d["devices"] = ([x for x in old if x.get("endpoint") != dev["endpoint"]] + [dev])[-MAX_DEVICES:]
        self.store.update(put)
        return dev

    def remove_device(self, *, id: str | None = None, endpoint: str | None = None) -> int:
        gone = []

        def cut(d):
            keep = []
            for x in d.get("devices") or []:
                (gone if (id and x.get("id") == id) or (endpoint and x.get("endpoint") == endpoint) else keep).append(x)
            d["devices"] = keep
        self.store.update(cut)
        return len(gone)

    def _mark(self, dev: dict, error: str | None) -> None:
        if error is None and not dev.get("last_error") and str(dev.get("last_ok"))[:10] == _iso()[:10]:
            return          # nothing new worth a write

        def put(d):
            for x in d.get("devices") or []:
                if x.get("id") == dev["id"]:
                    x["last_error"] = error
                    if error is None:
                        x["last_ok"] = _iso()
        try:
            self.store.update(put)
        except OSError as e:        # only a note for the Phone page
            log.warning("can't write %s: %s", phone.FILE_NAME, type(e).__name__)

    def _authorization(self, endpoint: str) -> str:
        u = urlsplit(endpoint)
        aud, now, v = f"{u.scheme}://{u.netloc}", self.wall(), self.vapid()
        at, token = self._tokens.get(aud, (0.0, ""))
        if not token or now - at > 12 * 3600 or now < at:       # Apple: at most a new one an hour
            token = vapid_token(v, aud, now)
            self._tokens[aud] = (now, token)
        return f"vapid t={token}, k={v['public']}"

    def push(self, note: dict, badge: int, *, urgent: bool = True, only: str | None = None) -> dict:
        """Send one notification to every device (or one). {"ok", "gone", "failed", "temporary", "error",
        "later": the ids of the devices that failed for a reason that passes}"""
        res = {"ok": 0, "gone": 0, "failed": 0, "temporary": False, "error": None, "later": []}
        for dev in self.devices():
            if only and dev.get("id") != only:
                continue
            try:
                data = encrypt(message(note, dev["origin"], badge), dev["p256dh"], dev["auth"])
                code, text = self.post(dev["endpoint"], data, {
                    "Content-Type": "application/octet-stream", "Content-Encoding": "aes128gcm",
                    "TTL": "43200" if urgent else "14400", "Urgency": "high" if urgent else "normal",
                    "Authorization": self._authorization(dev["endpoint"])})
            except Exception as e:      # noqa: BLE001 - no network, a broken key: say so, go on
                code, text = 0, type(e).__name__
            if 200 <= code < 300:
                res["ok"] += 1
                self._mark(dev, None)
            elif code in (404, 410):    # the browser took its permission back or was removed
                res["gone"] += 1
                self.remove_device(id=dev["id"])
            else:
                res["failed"] += 1
                if code in (0, 429) or code >= 500:
                    res["temporary"] = True
                    res["later"].append(dev["id"])
                res["error"] = "the push service answered %s" % code if code else "can't reach the push service (%s)" % text
                self._mark(dev, res["error"])
                log.warning("push to %s failed: %s", urlsplit(dev["endpoint"]).hostname, res["error"])
        return res

    # ---- one pass
    # What was told is remembered as {"id", "event"}: every alert up to there is dealt with, plus
    # "told": single ones after it. An alert that is still open is refreshed by the next prompt of
    # its session (same id, newer event_id), and that is news again.
    def _load_mark(self, conn) -> dict | None:
        if self.mark is None:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", [CURSOR]).fetchone()
            try:
                m = json.loads(row[0]) if row else None
                self.mark = {"id": int(m["id"]), "event": int(m["event"]), "told": [list(map(int, k)) for k in m["told"]]} if m else None
            except (ValueError, TypeError, KeyError):
                self.mark = None
        return self.mark

    def _save_mark(self, mark: dict) -> None:
        self.mark = mark                # first here: a full disk must not make the hub repeat itself
        self.retry_at, self.tries = float("-inf"), 0
        try:
            from . import db as hubdb
            self.hub.write(hubdb.meta_set, CURSOR, json.dumps(mark))
        except Exception as e:          # noqa: BLE001
            log.warning("can't save which alerts were sent: %s", type(e).__name__)

    def _tell(self, rows, left) -> None:
        """`rows` are dealt with; `left` still wait."""
        for r in rows:
            self.seen.pop(r[0], None)
        if not left:
            done = [[r[0], r[1]] for r in rows] + self.mark["told"]
            self._save_mark({"id": max([self.mark["id"]] + [d[0] for d in done]),
                             "event": max([self.mark["event"]] + [d[1] for d in done]), "told": []})
        else:
            told = self.mark["told"] + [[r[0], r[1]] for r in rows]
            self._save_mark({**self.mark, "told": told[-2000:]})

    def _rows(self, conn, where: str, params: list) -> list:
        from .search import title_sql
        return conn.execute(
            "SELECT a.id, coalesce(a.event_id, 0), a.ts, a.profile, a.session_id, a.kind, a.needs_user, a.title, "
            "a.acked_at, a.resolved_at, %s FROM alerts a LEFT JOIN sessions s ON s.profile = a.profile "
            "AND s.session_id = a.session_id WHERE %s ORDER BY a.id LIMIT 2000" % (title_sql("s"), where),
            params).fetchall()

    def _catch_up(self, conn) -> None:
        """One device got a notification and another one failed for a moment: only that one, again, with
        what is still open by then. (Kept in memory: a restart of the hub in these minutes forgets it.)"""
        now = self.clock()
        if not any(now >= o["at"] for o in self.owed.values()):
            return
        settings = self.store.settings()
        if in_quiet(settings, self.local()):
            return
        for dev, o in list(self.owed.items()):
            if now < o["at"]:
                continue
            rows = self._rows(conn, "a.id IN (SELECT unnest(?::BIGINT[]))", [o["alerts"]])
            items = self._items([r for r in rows if self.utc() - r[2] < MAX_AGE], settings)
            if items and self.push(compose(items, settings), self.badge(), only=dev,
                                   urgent=any(i["cat"] != "finished" for i in items))["later"]:
                o["tries"] += 1
                o["at"] = now + _wait(o["tries"])
            else:
                del self.owed[dev]

    def _items(self, rows, settings) -> list[dict]:
        """The alerts worth a notification, as compose() wants them."""
        states = None
        remotes = self.store.read().get("remotes") or {}
        out = []
        for aid, event_id, ts, profile, sid, kind, needs, title, acked, resolved, stitle in rows:
            cat = category(kind, bool(needs))
            if cat is None or not settings[cat] or acked is not None or (needs and resolved is not None):
                continue
            remote = profile in remotes
            if kind in PROMPTS and not remote:
                # Approving a prompt on the PC closes no alert, so the session itself is asked. A plain
                # "waiting for your input" counts only when the last reply really asked something.
                if states is None:
                    states = self._states()
                state = states.get((profile, sid))
                if state != "needs_you" and (state is not None or kind == "idle_prompt"):
                    continue
            elif kind == "idle_prompt":
                continue
            words = {**NEEDS, **FAILED, **FINISHED}.get(kind, "notice")
            job = str(sid or "").startswith("job:") or kind in ("job_failed", "usage_limit", "token_budget", "account_paused")
            path = "#/jobs" if job else "#/alerts" if remote or not sid else "#/s/%s/%s" % (quote(profile), quote(sid))
            name = "" if job or not settings["names"] else self._name(profile, sid, stitle)
            out.append({"cat": cat, "kind": words, "where": profile if remote else self.hub.cfg.pc_name,
                        "title": name, "path": path})
        return out

    def _name(self, profile, sid, title) -> str:
        if not title:
            title = next((r.get("title") for r in self.hub.remotes.rows() if r["profile"] == profile
                          and r["session_id"] == sid), "") if getattr(self.hub, "remotes", None) else ""
        return " ".join(self.hub.redactor.text(str(title or "")).split())[:60]

    def _states(self) -> dict:
        try:
            rows = self.hub.lib.roster.list_sessions(self.hub.cursor(), include_inactive_days=2)
        except Exception:       # noqa: BLE001
            return {}
        return {(r.get("profile"), r.get("session_id")): state_words.state_of(r) for r in rows}

    def badge(self) -> int:
        row = self.hub.cursor().execute(
            "SELECT count(*) FROM alerts WHERE needs_user AND acked_at IS NULL AND resolved_at IS NULL "
            "AND kind <> 'idle_prompt' AND ts > ?", [self.utc() - timedelta(days=7)]).fetchone()
        return min(99, int(row[0]) if row else 0)

    def tick(self) -> dict | None:
        """One look at the alerts. Returns what was sent, or None."""
        conn = self.hub.cursor()
        self._catch_up(conn)
        mark = self._load_mark(conn)
        top, last_event = conn.execute("SELECT coalesce(max(id), 0), coalesce(max(event_id), 0) FROM alerts").fetchone()
        if mark is None or mark["id"] > top or not self.devices():
            # nobody to tell, or the first time: what happened so far is not news later
            if mark is None or (mark["id"], mark["event"]) != (top, last_event) or mark["told"]:
                self.seen.clear()
                self._save_mark({"id": int(top), "event": int(last_event), "told": []})
            return None
        if top == mark["id"] and last_event == mark["event"]:
            return None
        rows = self._rows(conn, "a.id > ? OR a.event_id > ?", [mark["id"], mark["event"]])
        told = {tuple(k) for k in mark["told"]}
        rows = [r for r in rows if (r[0], r[1]) not in told]
        now = self.clock()
        for r in rows:
            self.seen.setdefault(r[0], now)
        settings = self.store.settings()
        if now < self.retry_at or in_quiet(settings, self.local()):
            return None
        ready = [r for r in rows if now - self.seen[r[0]] >= GRACE_S]       # the others may still be answered
        left = [r for r in rows if now - self.seen[r[0]] < GRACE_S]
        if not ready:
            return None
        items = self._items([r for r in ready if self.utc() - r[2] < MAX_AGE], settings)
        if not items:
            self._tell(ready, left)
            return None
        while self.sent and now - self.sent[0] >= 3600:
            self.sent.popleft()
        urgent = any(i["cat"] != "finished" for i in items)
        gap = GAP_S if urgent else GAP_FINISHED_S
        if self.sent and (now - self.sent[-1] < gap or len(self.sent) >= MAX_PER_HOUR):
            return None                 # they wait here and go out together
        note = compose(items, settings)
        res = self.push(note, self.badge(), urgent=urgent)
        if res["ok"]:
            self.sent.append(now)
        self.status["last_error"] = res["error"]
        if res["failed"] and not res["ok"] and (res["temporary"] or self.tries + 1 < MAX_TRIES):
            self.tries += 1             # no network, a busy service: they stay news until MAX_AGE
            self.retry_at = now + _wait(self.tries)
            return None
        for dev in [d for d in self.owed if d not in res["later"]]:     # it got these now: not twice
            rest = [a for a in self.owed[dev]["alerts"] if a not in {r[0] for r in ready}]
            if rest:
                self.owed[dev]["alerts"] = rest
            else:
                del self.owed[dev]
        for dev in res["later"]:        # another device got it, so it is told; this one hears of it later
            o = self.owed.setdefault(dev, {"alerts": [], "tries": 1, "at": now + _wait(1)})
            o["alerts"] = (o["alerts"] + [r[0] for r in ready])[-2000:]
        self._tell(ready, left)
        if res["ok"]:
            self.status["last_sent"] = _iso()
            return note
        return None


def _wait(tries: int) -> float:
    return min(600, 30 * 2 ** min(tries, 6))


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
