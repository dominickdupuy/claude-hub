"""hub/gate.py and the sign-in: which requests reach the hub at all."""
import threading

import pytest

from hub import config, dispatch, gate
from test_server_fakes import API_TOKEN, PASSCODE, TAILNET, UI, bearer, client, make_hub


@pytest.mark.parametrize("host,ok", [
    ("127.0.0.1:8787", True), ("localhost", True), ("[::1]:8787", True), ("LOCALHOST:8787", True),
    ("my-pc.example-tailnet.ts.net:8443", True), ("evil.example", False), ("ts.net.evil.example", False),
    ("127.0.0.1.evil.example", False), ("evilts.net", False), ("", False), (None, False), ("[", False),
    ("user@evil.example", False)])
def test_host(host, ok):
    assert gate.host_ok(host) is ok


def test_extra_hosts_come_from_the_config():
    assert gate.host_ok("hub.example.lan:8787", ["hub.example.lan"])
    hub = make_hub()
    hub.cfg.extra["allowed_hosts"] = ["hub.example.lan"]
    assert client(hub).get("/api/health", headers={"Host": "hub.example.lan"}).status_code == 200


def test_a_rebound_name_gets_nothing_even_with_a_valid_sign_in():
    c = client(make_hub())
    assert c.post("/api/login", json={"passcode": PASSCODE}, headers=UI).status_code == 200
    for path in ("/", "/api/health", "/api/sessions", "/static/app.js"):
        assert c.get(path, headers={"Host": "evil.example"}).status_code == 403, path
    assert c.get("/api/sessions", headers={"Host": "evil.example", **bearer()}).status_code == 403


@pytest.mark.parametrize("origin", ["https://evil.example", "null", "http://127.0.0.1:9999", "http://["])
def test_changing_requests_from_another_page_are_refused(origin):
    c = client(make_hub())
    c.post("/api/login", json={"passcode": PASSCODE}, headers=UI)
    assert c.post("/api/alerts/ack-all", headers={**UI, "Origin": origin}).status_code == 403
    assert c.post("/api/alerts/ack-all", headers={**UI, "Origin": "http://127.0.0.1"}).status_code == 200
    assert c.get("/api/sessions", headers={"Origin": origin}).status_code == 200    # reading: CORS stops it


def test_wrong_guesses_from_other_sites_do_not_lock_the_owner_out():
    c = client(make_hub())
    for _ in range(40):
        assert c.post("/api/login", content='{"passcode":"x"}', headers={"Content-Type": "text/plain"}).status_code == 403
    assert c.post("/api/login", json={"passcode": PASSCODE}, headers=UI).status_code == 200


def test_a_local_caller_cannot_pick_its_own_address():
    c = client(make_hub())
    codes = [c.post("/api/login", json={"passcode": "nope"}, headers={**UI, "X-Forwarded-For": f"100.64.0.{i}"}).status_code
             for i in range(6)]
    assert codes[-2:] == [429, 429]
    # the phone, through tailscale serve, still gets in
    assert c.post("/api/login", json={"passcode": PASSCODE},
                  headers={**UI, **TAILNET, "X-Forwarded-For": "100.64.0.99"}).status_code == 200


def test_parallel_guesses_count_one_by_one():
    hub = make_hub()
    with client(hub) as c:
        codes = []
        def go():
            codes.append(c.post("/api/login", json={"passcode": "nope"}, headers=UI).status_code)
        ts = [threading.Thread(target=go) for _ in range(20)]
        [t.start() for t in ts]
        [t.join() for t in ts]
    assert codes.count(401) == 4 and codes.count(429) == 16


@pytest.mark.parametrize("pw,ok", [("482913", False), ("4829134829", False), ("aaaaaaaaaaaa", False),
                                   ("short1", False), ("seven-7", False), ("eight-88", True), ("river-lamp-42", True), ("correct horse", True)])
def test_passcodes(pw, ok):
    assert (gate.passcode_problem(pw) is None) is ok


def test_text_for_claude_cmd_goes_through_a_file(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "claude_exe", lambda: ["cmd.exe", "/d", "/c", "call", r"C:\npm\claude.cmd"])
    cfg = make_hub().cfg
    cfg.data_dir = tmp_path
    prompt = 'say "hi" & calc.exe %PATH%'
    text = dispatch._spill(prompt, cfg)
    assert "calc" not in text and not config.shim_unsafe([text])
    assert next((tmp_path / "dispatch" / "prompts").iterdir()).read_text() == prompt
    assert dispatch._check_name('x" & calc') == "x   calc" or "&" not in dispatch._check_name('x" & calc')
    assert dispatch.run_cli(cfg.profiles[0], ["--bg", prompt])[0] == 127
    monkeypatch.setattr(config, "claude_exe", lambda: [r"C:\bin\claude.exe"])
    assert dispatch._spill(prompt, cfg) == prompt


def test_a_sign_in_that_never_finishes_holds_nobody_up():
    """The body is read before the lock is taken."""
    import asyncio
    hub = make_hub()
    from hub import server
    app = server.create_app(hub, background=False)

    async def call(body):
        sent = []
        scope = {"type": "http", "method": "POST", "path": "/api/login", "raw_path": b"/api/login", "query_string": b"",
                 "headers": [(b"host", b"127.0.0.1"), (b"x-hub-ui", b"1"), (b"content-type", b"application/json")],
                 "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80), "scheme": "http", "http_version": "1.1", "root_path": ""}

        async def receive():
            if body is None:
                await asyncio.sleep(60)
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(m):
            sent.append(m)
        await app(scope, receive, send)
        return sent[0]["status"]

    async def both():
        stuck = asyncio.create_task(call(None))
        await asyncio.sleep(0.05)
        try:
            return await asyncio.wait_for(call(b'{"passcode": "%s"}' % PASSCODE.encode()), 5)
        finally:
            stuck.cancel()
    assert asyncio.run(both()) == 200
