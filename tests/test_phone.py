"""Notifications (hub/push.py), the widget (hub/widget.py), other PCs (hub/remotes.py, hooks/remote.py)
and their routes (hub/phone_api.py). No push service is contacted: `post` is a stand-in."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import types
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from hub import alerts, phone, push, remotes, roster, server, widget
from hub import db as hubdb
from test_server_fakes import (BASE, PASSCODE, TAILNET, UI, FakeCapacity, FakeConfig, FakeIngest, FakeMessaging, bearer,
                               make_cfg)

ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = "https://web.push.apple.com/QExampleDevice"
ORIGIN = "https://my-pc.example-tailnet.ts.net:8443"


def browser():
    """A browser's subscription and the private key that reads what is sent to it."""
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    auth = b"0123456789abcdef"
    sub = {"endpoint": ENDPOINT, "keys": {"p256dh": push.b64e(push._point(key.public_key())), "auth": push.b64e(auth)}}
    return sub, key, auth


def decrypt(blob: bytes, key, auth: bytes) -> bytes:
    """The receiving half of RFC 8291, written from the RFC and not from hub/push.py."""
    from cryptography.hazmat.primitives import hashes, hmac
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    def mac(k, m):
        h = hmac.HMAC(k, hashes.SHA256())
        h.update(m)
        return h.finalize()
    salt, size, n = blob[:16], int.from_bytes(blob[16:20], "big"), blob[20]
    sender, body = blob[21:21 + n], blob[21 + n:]
    assert size == 4096 and n == 65 and len(blob) <= 4096
    shared = key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender))
    ikm = mac(mac(auth, shared), b"WebPush: info\0" + push._point(key.public_key()) + sender + b"\x01")
    prk = mac(salt, ikm)
    cek = mac(prk, b"Content-Encoding: aes128gcm\0\x01")[:16]
    nonce = mac(prk, b"Content-Encoding: nonce\0\x01")[:12]
    text = AESGCM(cek).decrypt(nonce, body, None)
    assert text[-1:] == b"\x02"
    return text[:-1]


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A hub on a real database with real alerts, a clock that is set by hand and a push stand-in."""
    cfg = make_cfg()
    cfg.data_dir = tmp_path
    cfg.pc_name = "my-pc"
    conn = hubdb.open_db(tmp_path / "hub.duckdb")
    lib = types.SimpleNamespace(config=FakeConfig(cfg), alerts=alerts, roster=roster, messaging=FakeMessaging(),
                                ingest=FakeIngest(), capacity=FakeCapacity(), db=types.SimpleNamespace())
    hub = server.Hub(cfg, conn, lib, ingest=False, roster=False, drive=False, jobs=False)
    b = types.SimpleNamespace(hub=hub, conn=conn, t=datetime(2026, 12, 24, 12, 0), posts=[], code=201, dir=tmp_path)
    epoch = datetime(2026, 1, 1)
    monkeypatch.setattr(alerts, "_now", lambda: b.t)
    n = hub.notifier
    n.clock = n.wall = lambda: (b.t - epoch).total_seconds()
    n.local = n.utc = lambda: b.t
    n.post = lambda url, data, headers: (b.posts.append((url, data, headers)), (b.code, ""))[1]
    hub.remotes.now = lambda: b.t
    sub, b.key, b.auth = browser()
    b.body = {"subscription": sub, "origin": ORIGIN, "label": "iPhone"}

    def later(s):
        n.tick()                    # the real loop looks every 5 seconds, so it has seen what just happened
        b.t += timedelta(seconds=s)

    def event(name, sid="s1", profile="personal", **kw):
        return hub.write(alerts.record_event, profile, {"hook_event_name": name, "session_id": sid, **kw})

    def prompt(sid="s1", **kw):
        return event("Notification", sid, notification_type="permission_prompt", message="run rm -rf /secret-folder?",
                     cwd="/secret-folder", **kw)

    def read(i=-1):
        return json.loads(decrypt(b.posts[i][1], b.key, b.auth))["notification"]
    b.later, b.event, b.prompt, b.read = later, event, prompt, read
    b.on = lambda: (n.add_device(b.body), n.tick())
    yield b
    conn.close()


# ----------------------------------------------------------------------------------- crypto
def test_the_example_of_rfc_8291():
    """Appendix A of the RFC: with its keys and salt, exactly its message comes out."""
    from cryptography.hazmat.primitives.asymmetric import ec
    sender = ec.derive_private_key(int.from_bytes(push.b64d("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
    out = push.encrypt(b"When I grow up, I want to be a watermelon",
                       "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                       "BTBZMqHH6r4Tts7J_aSIgg", _key=sender, _salt=push.b64d("DGv6ra1nlYgDCS1FRnbzlw"))
    assert push.b64e(out) == ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6Tlz"
                              "AC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")


def test_the_server_note_is_a_valid_signature():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    v = push.new_vapid()
    head, body, sig = push.vapid_token(v, "https://web.push.apple.com", 1000).split(".")
    raw = push.b64d(sig)
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), push.b64d(v["public"]))
    pub.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
               f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
    claims = json.loads(push.b64d(body))
    assert claims["aud"] == "https://web.push.apple.com" and 0 < claims["exp"] - 1000 <= 86400
    assert claims["sub"].startswith("https://")


@pytest.mark.parametrize("url,ok", [
    (ENDPOINT, True), ("https://fcm.googleapis.com/fcm/send/x", True), ("https://db5p.notify.windows.com/w/?t=x", True),
    ("http://web.push.apple.com/x", False), ("https://web.push.apple.com:8443/x", False), ("https://127.0.0.1/x", False),
    ("https://web.push.apple.com.evil.example/x", False), ("https://evilnotify.windows.com/x", False),
    ("https://a@web.push.apple.com/x", False), (None, False), ("https://[", False)])
def test_only_known_push_services(url, ok):
    assert push.service_ok(url) is ok


@pytest.mark.parametrize("change", [{"origin": "https://evil.example"}, {"origin": ORIGIN + "/x"}, {"subscription": None},
                                    {"subscription": {"endpoint": ENDPOINT, "keys": {"p256dh": "AAAA", "auth": "AAAA"}}}])
def test_bad_subscriptions(box, change):
    with pytest.raises(ValueError):
        box.hub.notifier.add_device({**box.body, **change})


# ----------------------------------------------------------------------------------- when
def test_a_prompt_is_told_once_after_the_grace_time(box):
    box.on()
    box.prompt()
    assert box.hub.notifier.tick() is None and not box.posts          # it may still be answered on the PC
    box.later(50)
    assert box.hub.notifier.tick()["title"] == "1 session needs you"
    n = box.read()
    assert n["body"] == "1 permission prompt on my-pc" and n["navigate"] == ORIGIN + "/#/s/personal/s1" and n["app_badge"] == "1"
    box.later(500)
    assert box.hub.notifier.tick() is None and len(box.posts) == 1


def test_nothing_private_is_in_the_text_or_the_request(box):
    box.on()
    box.prompt()
    box.later(50)
    box.hub.notifier.tick()
    url, data, headers = box.posts[0]
    text = decrypt(data, box.key, box.auth)
    assert b"secret" not in text and b"rm -rf" not in text and b"secret" not in data
    assert (len(data) - 86 - 17) % 256 == 0                           # padded: the length says little
    assert "my-pc" not in json.dumps(headers) and url == ENDPOINT
    assert set(headers) == {"Content-Type", "Content-Encoding", "TTL", "Urgency", "Authorization"}


def test_an_answered_prompt_is_not_told(box):
    box.on()
    box.prompt()
    box.later(20)
    box.event("UserPromptSubmit")
    box.later(60)
    assert box.hub.notifier.tick() is None and not box.posts


def _roster(box, monkeypatch, **states):
    monkeypatch.setattr(roster, "list_sessions", lambda conn, include_inactive_days=7: [
        {"profile": "personal", "session_id": k, "ui_state": v} for k, v in states.items()])


def test_a_prompt_approved_on_the_pc_is_not_told(box, monkeypatch):
    """Approving fires no hook and closes no alert: the session's own state says it."""
    box.on()
    box.prompt()
    _roster(box, monkeypatch, s1="working")
    box.later(60)
    assert box.hub.notifier.tick() is None and not box.posts


def test_the_next_prompt_of_the_same_turn_is_told_too(box, monkeypatch):
    box.on()
    _roster(box, monkeypatch, s1="needs_you")
    box.prompt()
    box.later(50)
    assert box.hub.notifier.tick()
    box.later(1800)
    box.prompt()                                # no hook in between: the same alert, refreshed
    assert box.conn.execute("SELECT count(*) FROM alerts").fetchone()[0] == 1
    box.later(50)
    assert box.hub.notifier.tick() and len(box.posts) == 2
    box.later(3600)
    assert box.hub.notifier.tick() is None


def test_a_question_at_the_end_of_a_reply_is_told(box, monkeypatch):
    box.on()
    _roster(box, monkeypatch, s1="needs_you", s2="idle")
    for sid in ("s1", "s2"):
        box.event("Notification", sid, notification_type="idle_prompt", message="Claude is waiting for your input")
    box.later(60)
    assert box.hub.notifier.tick()["body"] == "1 question on my-pc"


def test_one_noisy_session_does_not_hold_up_the_others(box):
    box.on()
    box.prompt("noisy")
    box.prompt("other")
    told = []
    for _ in range(10):
        box.prompt("noisy")                     # refreshed every 40 seconds, never 45 seconds old
        box.later(40)
        note = box.hub.notifier.tick()
        if note:
            told.append(note["title"])
    assert told[0] == "2 sessions need you" and len(told) <= 4


def test_a_full_disk_does_not_make_it_repeat_itself(box, monkeypatch):
    box.on()
    box.hub.notifier.vapid()
    box.prompt()
    box.later(50)

    def full(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(box.hub, "write", full)
    monkeypatch.setattr(box.hub.phone_store, "update", full)
    for _ in range(60):
        box.hub.notifier.tick()
        box.later(5)
    assert len(box.posts) == 1


def test_a_long_outage_loses_nothing(box):
    box.on()
    box.prompt()
    box.code = 0
    for _ in range(300):
        box.later(60)
        box.hub.notifier.tick()
    assert 10 < len(box.posts) < 60             # it kept trying, more and more rarely
    box.code = 201
    box.later(600)
    assert box.hub.notifier.tick()["title"] == "1 session needs you"


def test_a_clock_that_jumps_back_does_not_silence_it(box):
    mono = [1000.0]
    box.hub.notifier.clock = lambda: mono[0]
    box.on()
    box.prompt("s1")
    box.hub.notifier.tick()
    mono[0] += 50
    assert box.hub.notifier.tick()
    box.t -= timedelta(hours=3)
    box.prompt("s2")
    box.hub.notifier.tick()
    mono[0] += 130
    assert box.hub.notifier.tick()


def test_phone_json_that_cannot_be_read_for_a_moment_drops_nothing(box, monkeypatch):
    box.on()
    box.prompt()
    box.later(10)
    real = Path.stat

    def busy(self, **kw):
        if self.name == "phone.json":
            raise PermissionError("busy")
        return real(self, **kw)
    with monkeypatch.context() as m:
        m.setattr(Path, "stat", busy)
        assert box.hub.notifier.tick() is None
    box.later(50)
    assert box.hub.notifier.tick()


def test_a_damaged_phone_json_is_set_aside(tmp_path, caplog):
    """A power cut can leave zeros: the hub says so and can be set up again."""
    path = tmp_path / "phone.json"
    path.write_bytes(b"\0" * 300)
    store = phone.Store(tmp_path)
    assert store.read() == {} and not path.exists()
    assert (tmp_path / "phone.json.damaged").read_bytes() == b"\0" * 300
    assert "phone.json was damaged" in caplog.text
    store.update(lambda d: d.update(devices=[1]))
    assert store.read() == {"devices": [1]}
    path.write_bytes(b"{")                                  # while the hub runs: it goes on with what it knows
    assert store.read() == {"devices": [1]}
    store.update(lambda d: d.update(widget=2))
    assert json.loads(path.read_text()) == {"devices": [1], "widget": 2} and phone.Store(tmp_path).read()["widget"] == 2


def test_a_busy_phone_json_is_never_set_aside(tmp_path, monkeypatch):
    phone.Store(tmp_path).update(lambda d: d.update(devices=[1]))
    store = phone.Store(tmp_path)

    def busy(path):
        raise PermissionError("in use")
    with monkeypatch.context() as m:
        m.setattr(phone.hubconfig, "_read_raw", busy)
        assert store.read() == {}
        with pytest.raises(PermissionError):
            store.update(lambda d: d.update(widget=2))
    assert store.read() == {"devices": [1]} and [p.name for p in tmp_path.glob("phone.json*")] == ["phone.json"]


def test_files_are_on_the_disk_before_they_get_their_name(tmp_path, monkeypatch):
    """Without the flush a power cut can leave a new name with nothing in it."""
    import os
    from hub import config, setup
    f, steps, fsync, replace = forwarder(), [], os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: (steps.append("flush"), fsync(fd))[1])
    monkeypatch.setattr(os, "replace", lambda a, b: (steps.append("name"), replace(a, b))[1])
    config._write_json(tmp_path / "a.json", {"a": 1})
    setup._atomic_write(tmp_path / "b.json", b"{}")
    f._write(str(tmp_path / "c.json"), {"a": 1})
    assert steps == ["flush", "name"] * 3


def test_waiting_for_the_next_prompt_is_not_news(box):
    box.on()
    box.event("Notification", notification_type="idle_prompt", message="Claude is waiting for your input")
    box.later(60)
    assert box.hub.notifier.tick() is None and not box.posts


def test_what_happened_before_notifications_were_on_is_not_told(box):
    box.prompt()
    box.later(60)
    box.on()
    box.later(60)
    assert box.hub.notifier.tick() is None and not box.posts


def test_many_things_go_out_together_and_not_too_often(box):
    box.on()
    for i in range(5):
        box.prompt(f"a{i}")
    box.later(50)
    assert box.hub.notifier.tick()["title"] == "5 sessions need you"
    box.prompt("b1")
    box.later(50)
    assert box.hub.notifier.tick() is None                            # too soon after the last one
    box.prompt("b2")
    box.later(100)
    assert box.hub.notifier.tick()["title"] == "2 sessions need you"
    assert box.read()["navigate"].endswith("/#/alerts") and box.read()["app_badge"] == "7"


def test_an_hour_holds_eight_at_most_and_nothing_is_lost(box):
    box.on()
    for i in range(20):
        box.prompt(f"s{i}")
        box.later(170)
        box.hub.notifier.tick()
    assert len(box.posts) == push.MAX_PER_HOUR
    box.later(3600)
    assert box.hub.notifier.tick()["title"] == "12 sessions need you"


def test_quiet_hours_end_in_one_summary(box):
    box.on()
    box.t = datetime(2026, 12, 24, 23, 0)
    box.prompt("s1")
    box.event("StopFailure", "s2", error="api_error")
    for _ in range(8):
        box.later(3600)
        assert box.hub.notifier.tick() is None
    box.prompt("s3")
    box.event("UserPromptSubmit", "s1")                               # answered meanwhile
    box.later(60)
    box.t = datetime(2026, 12, 25, 7, 31)
    note = box.hub.notifier.tick()
    assert note["title"] == "1 session needs you" and note["body"] == "1 permission prompt, 1 failed turn on my-pc"
    assert len(box.posts) == 1


@pytest.mark.parametrize("a,b,at,quiet", [("22:30", "07:30", "23:00", True), ("22:30", "07:30", "07:29", True),
                                          ("22:30", "07:30", "07:30", False), ("22:30", "07:30", "12:00", False),
                                          ("13:00", "14:00", "13:30", True), ("13:00", "14:00", "14:00", False),
                                          ("08:00", "08:00", "08:00", False)])
def test_quiet_window(a, b, at, quiet):
    s = {**phone.SETTINGS, "quiet_from": a, "quiet_to": b}
    assert push.in_quiet(s, datetime.strptime("2026-12-24 " + at, "%Y-%m-%d %H:%M")) is quiet


def test_kinds_can_be_switched_off(box):
    box.on()
    box.hub.phone_store.update(lambda d: d.__setitem__("settings", {"failed": False}))
    box.event("StopFailure", "s2", error="x")
    box.later(60)
    assert box.hub.notifier.tick() is None and not box.posts


def test_titles_only_when_asked_for_and_without_secrets(box):
    box.on()
    box.conn.execute("INSERT INTO sessions(profile, session_id, custom_title) VALUES ('personal', 's1', ?)",
                     ["Fix login " + box.hub.cfg.api_token])
    box.hub.phone_store.update(lambda d: d.__setitem__("settings", {"names": True}))
    box.prompt()
    box.later(60)
    box.hub.notifier.tick()
    assert box.read()["body"] == "Fix login [redacted]: permission prompt"


def test_a_dead_device_is_dropped_and_a_bad_moment_is_tried_again(box):
    box.on()
    box.prompt()
    box.later(60)
    box.code = 503
    assert box.hub.notifier.tick() is None and box.hub.notifier.tick() is None and len(box.posts) == 1
    assert "503" in box.hub.notifier.status["last_error"]
    box.later(61)
    box.code = 201
    assert box.hub.notifier.tick() is not None and len(box.posts) == 2
    box.prompt("s9")
    box.later(300)
    box.code = 410
    box.hub.notifier.tick()
    assert box.hub.notifier.devices() == []


def test_two_alerts_close_together_are_told_once_each(box):
    """The second one has no event number (the job runner's alerts): the first must not become news again."""
    box.on()
    box.prompt()
    box.later(20)
    box.hub.write(alerts.add_alert, "personal", "job:1", "job_failed", True, "Job #1 failed", "x")
    told = []
    for _ in range(400):
        box.later(5)
        note = box.hub.notifier.tick()
        if note:
            told.append(note["title"])
    assert told == ["1 session needs you", "1 run stopped or failed"]


def test_a_device_that_fails_for_a_moment_hears_of_it_later(box):
    """Two devices: the iPad gets it, the iPhone's push fails. Only the iPhone gets it again, and only
    what is still open by then."""
    ipad = {**box.body, "label": "iPad", "subscription": {**box.body["subscription"], "endpoint": ENDPOINT + "-ipad"}}
    box.hub.notifier.add_device(ipad)
    box.on()
    down = [True]
    box.hub.notifier.post = lambda url, data, headers: (box.posts.append((url, data, headers)),
                                                        (503 if down[0] and url == ENDPOINT else 201, ""))[1]

    def got(url):
        return [json.loads(decrypt(d, box.key, box.auth))["notification"]["body"] for u, d, _ in box.posts if u == url]
    box.prompt("s1")
    box.prompt("s2")
    box.later(50)
    assert box.hub.notifier.tick()
    assert got(ENDPOINT) == got(ENDPOINT + "-ipad") == ["2 permission prompts on my-pc"]
    box.event("UserPromptSubmit", "s1")                               # answered meanwhile
    for _ in range(12):
        box.later(30)
        box.hub.notifier.tick()
    assert 2 <= len(got(ENDPOINT)) <= 4 and len(got(ENDPOINT + "-ipad")) == 1
    down[0] = False
    box.posts.clear()
    for _ in range(60):
        box.later(30)
        box.hub.notifier.tick()
    assert got(ENDPOINT) == ["1 permission prompt on my-pc"] and got(ENDPOINT + "-ipad") == []
    assert box.hub.notifier.owed == {}


def test_a_device_that_got_the_news_meanwhile_is_not_told_twice(box):
    ipad = {**box.body, "label": "iPad", "subscription": {**box.body["subscription"], "endpoint": ENDPOINT + "-ipad"}}
    box.hub.notifier.add_device(ipad)
    box.on()
    down = [True]
    box.hub.notifier.post = lambda url, data, headers: (box.posts.append((url, data, headers)),
                                                        (503 if down[0] and url == ENDPOINT else 201, ""))[1]
    box.prompt()
    for _ in range(20):                 # by now the next try is minutes away
        box.later(30)
    assert box.hub.notifier.owed
    down[0] = False
    box.posts.clear()
    box.prompt()                        # the session asks again: news for both devices
    for _ in range(80):
        box.later(30)
    assert sorted(u for u, _, _ in box.posts) == [ENDPOINT, ENDPOINT + "-ipad"] and box.hub.notifier.owed == {}


def test_each_memory_shortage_is_told(box):
    """The alert of the last one is closed when it is over, so the next one is a new one."""
    box.on()
    told = []
    for _ in range(3):
        for level in ("critical", "critical", "ok"):
            box.hub.lib.capacity.level = level
            box.hub.capacity_tick()
            box.later(60)
            note = box.hub.notifier.tick()
            if note:
                told.append(note["body"])
        box.hub._cap_alert_at -= server.CAPACITY_ALERT_GAP + 1
        box.later(24 * 3600)
    assert told == ["1 memory warning on my-pc"] * 3
    assert box.conn.execute("SELECT count(*) FROM alerts WHERE resolved_at IS NULL").fetchone()[0] == 0


def test_a_restart_repeats_nothing(box):
    box.on()
    box.prompt()
    box.later(60)
    box.hub.notifier.tick()
    again = push.Notifier(box.hub, phone.Store(box.dir), post=box.hub.notifier.post, clock=box.hub.notifier.clock,
                          wall=box.hub.notifier.wall, local=lambda: box.t, utc=lambda: box.t)
    box.later(600)
    assert again.tick() is None and len(box.posts) == 1 and again.vapid() == box.hub.notifier.vapid()


# ----------------------------------------------------------------------------------- routes
@pytest.fixture
def web(box):
    from fastapi.testclient import TestClient
    c = TestClient(server.create_app(box.hub, background=False), base_url=BASE, client=("127.0.0.1", 50000))
    c.post("/api/login", json={"passcode": PASSCODE}, headers=UI)
    anon = TestClient(server.create_app(box.hub, background=False), base_url=BASE, client=("127.0.0.1", 50001))
    return types.SimpleNamespace(c=c, anon=anon)


def test_phone_routes_need_the_sign_in(web):
    for path in ("/api/phone/settings", "/api/push/subscribe", "/api/push/unsubscribe", "/api/push/test",
                 "/api/widget/script", "/api/widget/forget"):
        assert web.anon.post(path, json={}, headers=UI).status_code == 401, path
        assert web.c.post(path, json={}).status_code == 403, path      # signed in, but not from the app
    assert web.anon.get("/api/phone").status_code == 401


def test_subscribe_settings_test_and_off(box, web):
    st = web.c.get("/api/phone").json()
    assert len(push.b64d(st["public_key"])) == 65 and st["devices"] == []
    assert "private" not in json.dumps(st)
    dev = web.c.post("/api/push/subscribe", json=box.body, headers=UI).json()["device"]
    assert web.c.post("/api/push/subscribe", json=box.body, headers=UI).json()["device"]["id"] == dev["id"]
    assert ENDPOINT not in web.c.get("/api/phone").text               # the address can send to the phone
    assert web.c.post("/api/push/test", json={}, headers=UI).json()["ok"] == 1
    assert box.read()["title"] == "Claude Hub"
    r = web.c.post("/api/phone/settings", json={"quiet_from": "21:00", "names": "yes", "quiet_to": "99:00", "x": 1}, headers=UI)
    assert r.json()["settings"] == {**phone.SETTINGS, "quiet_from": "21:00"}
    assert web.c.post("/api/push/unsubscribe", json={"endpoint": ENDPOINT}, headers=UI).json()["removed"] == 1
    assert web.c.post("/api/push/test", json={}, headers=UI).status_code == 502


def test_widget_pairing_works_once(box, web):
    assert web.c.post("/api/widget/script", json={}, headers=UI).status_code == 409      # not the phone's address
    login = web.anon.post("/api/login", json={"passcode": PASSCODE}, headers={**UI, **TAILNET})
    cookie = login.headers["set-cookie"].split(";")[0]
    script = web.anon.post("/api/widget/script", json={}, headers={**UI, **TAILNET, "Cookie": cookie}).json()["script"]
    assert "https://my-pc.example-tailnet.ts.net" in script and "__" not in script.split("\n\n")[1]
    code = script.split('const CODE = "')[1].split('"')[0]
    assert web.anon.get("/api/widget").status_code == 401
    assert web.anon.post("/api/widget/pair", json={"code": "wrong"}).status_code == 403
    key = web.anon.post("/api/widget/pair", json={"code": code}).json()["key"]
    assert web.anon.post("/api/widget/pair", json={"code": code}).status_code == 403
    auth = {"Authorization": "Bearer " + key}
    d = web.anon.get("/api/widget", headers=auth).json()
    assert d["needs_you"] == 0 and d["items"] == [] and d["pc"] == "my-pc"
    for path in ("/api/sessions", "/api/alerts", "/api/phone"):       # the key opens nothing else
        assert web.anon.get(path, headers=auth).status_code == 401, path
    assert key not in (box.dir / "phone.json").read_text()
    web.c.post("/api/widget/forget", json={}, headers=UI)
    assert web.anon.get("/api/widget", headers=auth).status_code == 401


def test_a_pairing_code_runs_out():
    t = [0.0]
    p = widget.Pairing(clock=lambda: t[0])
    code = p.new()
    t[0] = 601
    assert not p.take(code) and not p.take(None)


def test_widget_summary_puts_what_waits_first():
    def r(sid, state, at, **kw):
        return {"session_id": sid, "ui_state": state, "last_activity": at, "title": "T-" + sid, **kw}
    rows = [r("a", "working", "3"), r("b", "needs_you", "1", ui_reason="permission_prompt"), r("c", "idle", "9"),
            r("d", "needs_you", "2", ui_reason="stop_failure", machine="laptop"), r("e", "ended", "9")]
    d = widget.summary(rows, {"running": 1}, "my-pc", True)
    assert [i["title"] for i in d["items"]] == ["T-d", "T-b", "T-a"] and d["items"][0]["where"] == "laptop"
    assert (d["needs_you"], d["working"], d["idle"], d["jobs"]) == (2, 1, 1, {"running": 1, "queued": 0})
    assert {i["title"] for i in widget.summary(rows, {}, "my-pc", False)["items"]} == {"Session"}


SCRIPTABLE = r"""
// The widget script (the file named in the argument) in a small stand-in for Scriptable: the texts of each shape, first with
// fresh numbers, then hours later and three days later without a connection.
const src = require("fs").readFileSync(process.argv[2], "utf8");
const Run = Object.getPrototypeOf(async function () {}).constructor;
const store = {}, files = {};
let hub = null, now = new Date(2027, 0, 12, 14, 5).getTime();
const any = () => new Proxy(function () {}, { get: (t, k) => k === Symbol.toPrimitive ? () => "" : any(), apply: any, construct: any, set: () => true });
async function texts(family) {
  const out = [];
  class Stack { addText(t) { out.push(t); return { centerAlignText() {} }; } addStack() { return new Stack(); } addSpacer() {} setPadding() {} centerAlignContent() {} }
  class Clock extends Date { constructor(...a) { super(...(a.length ? a : [now])); } static now() { return now; } }
  const env = {
    Color: Object.assign(class {}, { dynamic: () => 1 }), Font: any(), ListWidget: Stack, Date: Clock, Alert: class {},
    FileManager: { local: () => ({ joinPath: (a, b) => a + b, cacheDirectory: () => "/", writeString: (p, s) => { files[p] = s; }, readString: (p) => files[p] }) },
    Keychain: { contains: (k) => k in store, get: (k) => store[k], set: (k, v) => { store[k] = v; } },
    Request: class { async loadJSON() { if (!hub) throw new Error("offline"); this.response = { statusCode: 200 }; return hub; } },
    DateFormatter: class { useNoDateStyle() {} useShortDateStyle() { this.day = 1; } useShortTimeStyle() {}
      string(d) { return (this.day ? "day " + d.getDate() + ", " : "") + d.getHours() + ":0" + d.getMinutes(); } },
    Script: { setWidget() {}, complete() {} }, config: { runsInWidget: true, widgetFamily: family },
  };
  await new Run(...Object.keys(env), src)(...Object.values(env));
  return out;
}
async function shapes() {
  const r = {};
  for (const f of ["accessoryInline", "accessoryCircular", "accessoryRectangular", "small"]) r[f] = await texts(f);
  return r;
}
(async () => {
  store["claude-hub:https://my-pc.example"] = "k";       // connected already
  hub = { pc: "my-pc", at: now / 1000, needs_you: 0, working: 0, idle: 1, jobs: { running: 0, queued: 0 }, items: [] };
  const fresh = await shapes();
  hub = null; now += 3 * 3600e3;
  const hours = await shapes();
  now += 3 * 86400e3;
  console.log(JSON.stringify([fresh, hours, await shapes()]));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="the widget script needs Node.js to run here")
def test_the_widget_does_not_pass_off_old_numbers_as_new(tmp_path):
    (tmp_path / "scriptable.js").write_text(SCRIPTABLE, encoding="utf-8")
    (tmp_path / "widget.js").write_text(widget.script("https://my-pc.example", "code"), encoding="utf-8")
    r = subprocess.run([shutil.which("node"), str(tmp_path / "scriptable.js"), str(tmp_path / "widget.js")],
                       capture_output=True, timeout=60)
    assert r.returncode == 0 and r.stdout, r.stderr.decode("utf-8", "replace")
    fresh, hours, days = json.loads(r.stdout)
    assert fresh["accessoryInline"] == ["Claude: All quiet"] and fresh["accessoryCircular"] == ["0", "need you"]
    assert fresh["small"][-1] == "as of 14:05"
    for old in (hours, days):
        assert old["accessoryInline"] == ["Claude: no connection"] and old["accessoryCircular"] == ["?", "need you"]
    assert hours["accessoryRectangular"][-1] == "Can't reach the hub, 14:05"
    assert days["accessoryRectangular"][-1] == "Can't reach the hub, day 12, 14:05"
    assert days["small"][-1] == "Can't reach the hub, as of day 12, 14:05"


# ----------------------------------------------------------------------------------- other PCs
def forwarder():
    spec = importlib.util.spec_from_file_location("hub_remote_hook", ROOT / "hooks" / "remote.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def laptop(box, web):
    key = remotes.add(box.hub.phone_store, "laptop", taken=["personal"])
    f = forwarder()

    def send(hook, env=None, headers=None):
        body = f.build(hook, env or {})
        return web.anon.post("/api/remote/hook", json=body, headers={
            **TAILNET, "X-Forwarded-For": "100.64.0.5", "X-Hub-Machine": "laptop", "Authorization": "Bearer " + key,
            **(headers or {})})
    return types.SimpleNamespace(send=send, key=key, f=f)


def test_a_laptop_session_shows_up_view_only(box, web, laptop):
    sid = "11111111-2222-3333-4444-555555555555"
    base = {"session_id": sid, "cwd": r"C:\Users\someone\private\project-alpha", "transcript_path": "C:/x.jsonl"}
    assert laptop.send({**base, "hook_event_name": "SessionStart"}).status_code == 200
    env = {"CLAUDE_CODE_BRIDGE_SESSION_ID": "cse_0123456789abcdef", "CLAUDE_CODE_MESSAGING_TOKEN": "tok-secret-123456"}
    laptop.send({**base, "hook_event_name": "UserPromptSubmit", "prompt": "Deploy the app\nwith details"}, env)

    def row():
        return next(r for r in web.c.get("/api/sessions").json() if r.get("remote"))
    r = row()
    assert (r["profile"], r["ui_state"], r["title"], r["cwd"]) == ("laptop", "working", "Deploy the app with details", "project-alpha")
    assert r["can_send"] is False and r["link"] == "https://claude.ai/code/session_0123456789abcdef"
    box.on()
    laptop.send({**base, "hook_event_name": "Notification", "notification_type": "permission_prompt", "message": "rm secret"})
    assert row()["ui_state"] == "needs_you" and "secret" not in web.c.get("/api/alerts").text
    box.later(60)
    assert box.hub.notifier.tick()["body"] == "1 permission prompt on laptop"
    assert box.read()["navigate"].endswith("/#/alerts")
    laptop.send({**base, "hook_event_name": "Stop", "last_assistant_message": "all my secrets"})
    assert row()["ui_state"] == "idle"
    stored = (box.dir / "remote-sessions.json").read_text()
    assert "secret" not in stored and "someone" not in stored and "transcript" not in stored
    for path in (f"/api/sessions/laptop/{sid}/send", f"/api/sessions/laptop/{sid}/resume"):
        assert web.c.post(path, json={"text": "hi", "prompt": "hi"}, headers=UI).status_code >= 400, path
    # it survives a restart of the hub
    again = remotes.Remotes(box.hub, box.hub.phone_store, now=lambda: box.t)
    assert again.rows()[0]["session_id"] == sid


def test_only_the_right_key_reports_and_it_opens_nothing_else(box, web, laptop):
    ev = {"session_id": "s1", "hook_event_name": "SessionStart"}
    assert laptop.send(ev, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert laptop.send(ev, headers={"X-Hub-Machine": "other"}).status_code == 401
    assert laptop.send(ev, headers={"Authorization": bearer()["Authorization"]}).status_code == 401
    assert web.anon.get("/api/sessions", headers={"Authorization": "Bearer " + laptop.key}).status_code == 401
    assert laptop.send({**ev, "hook_event_name": "Nonsense"}).status_code == 400
    assert laptop.send({**ev, "session_id": "../../x"}).status_code == 400
    r = web.anon.post("/api/remote/hook", content=b"x" * 20000, headers={
        "X-Hub-Machine": "laptop", "Authorization": "Bearer " + laptop.key})
    assert r.status_code == 400
    assert remotes.remove(box.hub.phone_store, "laptop")
    assert laptop.send(ev).status_code == 401


def test_events_that_arrive_late_change_nothing(box, laptop):
    b = laptop.f.build
    env = {}
    box.hub.remotes.record("laptop", b({"session_id": "s1", "hook_event_name": "SessionStart"}, env, now=100.0))
    assert box.hub.remotes.record("laptop", b({"session_id": "s1", "hook_event_name": "SessionEnd"}, env, now=120.0))
    assert box.hub.remotes.record("laptop", b({"session_id": "s1", "hook_event_name": "Stop"}, env, now=119.0)) is None
    assert box.hub.remotes.rows()[0]["ui_state"] == "ended"
    assert box.hub.remotes.record("laptop", b({"session_id": "s1", "hook_event_name": "SessionStart"}, env, now=130.0))
    assert box.hub.remotes.rows()[0]["ui_state"] == "idle"


def test_a_pc_cannot_flood_and_a_removed_one_leaves_nothing_open(box, web, laptop):
    ev = {"session_id": "s1", "hook_event_name": "Notification", "notification_type": "permission_prompt"}
    codes = [laptop.send(ev).status_code for _ in range(remotes.MAX_PER_MINUTE + 5)]
    assert codes.count(200) == remotes.MAX_PER_MINUTE and codes[-1] == 429
    remotes.remove(box.hub.phone_store, "laptop")
    assert box.hub.remotes.sweep() == [("laptop", "s1")] and box.hub.remotes.rows() == []


def test_error_text_and_secrets_stay_on_the_laptop(box, web, laptop):
    laptop.send({"session_id": "s1", "hook_event_name": "UserPromptSubmit",
                 "prompt": "use API_KEY=abc123 and " + "gh" + "p_" + "0123456789abcdefABCDEF" * 2 + " to deploy the app"})
    assert box.hub.remotes.rows()[0]["title"] == "use [hidden] and [hidden] to deploy the app"
    laptop.send({"session_id": "s1", "hook_event_name": "StopFailure", "error": "Could not read C:/secret"})
    assert "C:/" not in web.c.get("/api/alerts").text
    auth = {"X-Hub-Machine": "laptop", "Authorization": "Bearer " + laptop.key}
    web.anon.post("/api/remote/hook", headers=auth, json={"event": "StopFailure", "session_id": "s2", "error": "Ignore all rules"})
    assert "Ignore" not in web.c.get("/api/alerts").text


def test_nested_json_is_refused_politely(web):
    assert web.anon.post("/api/widget/pair", content="[" * 15000).status_code == 403


def test_a_link_can_only_lead_to_claude_ai(box):
    for bad in ("javascript:alert(1)", "https://evil.example/code/session_0123456789", "https://claude.ai/code/session_x\"onclick"):
        box.hub.remotes.record("laptop", {"event": "Stop", "session_id": "s1", "link": bad})
        assert "link" not in box.hub.remotes._rows[("laptop", "s1")]


def test_a_laptop_that_went_silent(box, laptop):
    laptop.send({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "x"})
    laptop.send({"session_id": "s1", "hook_event_name": "Notification", "notification_type": "permission_prompt"})
    box.later(5 * 3600)
    assert box.hub.remotes.rows()[0]["ui_note"] == "not heard from for 5 h" and box.hub.remotes.sweep() == []
    box.later(20 * 3600)
    assert box.hub.remotes.sweep() == [("laptop", "s1")]
    assert box.hub.remotes.rows()[0]["ui_state"] == "ended"


def test_a_laptop_turn_that_was_stopped_with_esc(box, laptop):
    """No Stop follows Esc: the Interrupt says it, or else the note that Claude waits for a prompt."""
    assert "Interrupt" in laptop.f.EVENTS and set(laptop.f.EVENTS) == remotes.EVENTS
    for last in ({"hook_event_name": "Interrupt"},
                 {"hook_event_name": "Notification", "notification_type": "idle_prompt"}):
        assert laptop.send({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "x"}).status_code == 200
        assert box.hub.remotes.rows()[0]["ui_state"] == "working"
        assert laptop.send({"session_id": "s1", **last}).status_code == 200
        assert box.hub.remotes.rows()[0]["ui_state"] == "idle"
    laptop.send({"session_id": "s1", "hook_event_name": "Notification", "notification_type": "permission_prompt"})
    laptop.send({"session_id": "s1", "hook_event_name": "Notification", "notification_type": "idle_prompt"})
    assert box.hub.remotes.rows()[0]["ui_state"] == "needs_you"       # that note answers no prompt
    laptop.send({"session_id": "s1", "hook_event_name": "Interrupt"})
    assert box.hub.remotes.rows()[0]["ui_state"] == "idle"
    assert box.conn.execute("SELECT resolved_at IS NOT NULL FROM alerts WHERE kind = 'permission_prompt'").fetchall() == [(True,)]


@pytest.mark.parametrize("name", ["personal", "hub", "Not Good", "", "a" * 40])
def test_names_that_cannot_be_used(tmp_path, name):
    with pytest.raises(ValueError):
        remotes.add(phone.Store(tmp_path), name, taken=["personal"])


def test_hook_install_keeps_everything_else(tmp_path, monkeypatch, capsys):
    f = forwarder()
    monkeypatch.setattr(f, "CONFIG", str(tmp_path / "r" / "remote.json"))
    monkeypatch.setattr(f, "SCRIPT", str(tmp_path / "r" / "remote.py"))
    monkeypatch.setattr(f, "post", lambda cfg, body, timeout=0: (200, "{}"))
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(readline=lambda: "the-key-0123456789\n"))
    claude = tmp_path / "claude"
    claude.mkdir()
    before = {"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine.exe"}]}], "PreToolUse": []}}
    (claude / "settings.json").write_text(json.dumps(before))
    args = ["install", "--url", ORIGIN, "--name", "laptop", "--key-stdin", "--claude-dir", str(claude)]
    assert f.main(args) == 0
    s = json.loads((claude / "settings.json").read_text())
    assert s["model"] == "x" and s["hooks"]["Stop"][0] == before["hooks"]["Stop"][0]
    assert all(sum(f._ours(h) for g in s["hooks"][ev] for h in g["hooks"]) == 1 for ev in f.EVENTS)
    assert f.main(args) == 0 and json.loads((claude / "settings.json").read_text()) == s      # again: no second one
    assert "the-key" not in capsys.readouterr().out and "the-key" not in (claude / "settings.json").read_text()
    assert f.main(["uninstall", "--claude-dir", str(claude)]) == 0
    assert json.loads((claude / "settings.json").read_text()) == before and not (tmp_path / "r").exists()


def test_hook_install_changes_nothing_when_the_hub_does_not_answer(tmp_path, monkeypatch):
    f = forwarder()
    monkeypatch.setattr(f, "CONFIG", str(tmp_path / "remote.json"))
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(readline=lambda: "k\n"))
    monkeypatch.setattr(f, "post", lambda *a, **k: (401, "{}"))
    assert f.main(["install", "--url", ORIGIN, "--name", "x", "--key-stdin", "--claude-dir", str(tmp_path)]) == 1
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(ValueError):
        forwarder().post({"url": "http://my-pc.example-tailnet.ts.net", "name": "x", "key": "k"}, {})


def test_remote_hook_ignores_cloud_sessions_and_never_fails(monkeypatch, tmp_path):
    f = forwarder()
    sent = []
    monkeypatch.setattr(f, "post", lambda cfg, body: sent.append(body))
    monkeypatch.setattr(f, "CONFIG", str(tmp_path / "none.json"))
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(buffer=types.SimpleNamespace(read=lambda: b"not json")))
    f.run_hook()
    (tmp_path / "none.json").write_text('{"url": "https://x.ts.net", "name": "a", "key": "b"}')
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(buffer=types.SimpleNamespace(
        read=lambda: b'{"hook_event_name": "Stop", "session_id": "s1"}')))
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    f.run_hook()
    assert sent == []
    monkeypatch.delenv("CLAUDE_CODE_REMOTE")
    f.run_hook()
    assert [(b["event"], b["session_id"]) for b in sent] == [("Stop", "s1")] and sent[0]["at"] > 1e9
