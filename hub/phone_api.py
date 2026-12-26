"""The routes behind the app's Phone page, the widget and the other PCs' reports, and the thread
that sends notifications. See hub/push.py, hub/widget.py and hub/remotes.py for what they do.

`PUBLIC` lists the routes that bring their own key instead of the web app's cookie or the hub's
token; each checks it itself. Everything else here is behind the usual sign-in.
"""
from __future__ import annotations

import json
import logging
import time

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from . import gate, phone, push, remotes, widget

log = logging.getLogger("hub.phone")

PUBLIC = frozenset(("/api/remote/hook", "/api/widget", "/api/widget/pair"))
SWEEP_S = 300.0


def attach(hub) -> None:
    """Give the hub its phone parts (called once, by Hub.__init__)."""
    hub.phone_store = phone.Store(getattr(hub.cfg, "data_dir", "."))
    hub.remotes = remotes.Remotes(hub, hub.phone_store)
    hub.notifier = push.Notifier(hub, hub.phone_store)
    hub.pairing = widget.Pairing()


def loop(hub) -> None:
    """The hub's "phone" thread."""
    swept = 0.0
    while not hub.stopping.wait(push.TICK_S):
        try:
            if time.monotonic() - swept >= SWEEP_S:
                swept = time.monotonic()
                for pc, sid in hub.remotes.sweep():
                    hub.write(hub.lib.alerts.record_event, pc,
                              {"hook_event_name": "SessionEnd", "session_id": sid, "reason": "other"})
            hub.notifier.tick()
        except Exception as e:      # noqa: BLE001 - the thread goes on
            hub.notifier.status["last_error"] = type(e).__name__
            log.warning("phone thread: %s: %s", type(e).__name__, hub.redactor.text(str(e))[:200])


def register(app, hub) -> None:
    async def body_of(request: Request, limit: int = 16 * 1024) -> dict | None:
        raw = b""
        async for part in request.stream():
            raw += part
            if len(raw) > limit:
                return None
        try:
            data = json.loads(raw or b"{}")
        except (ValueError, RecursionError):
            return None
        return data if isinstance(data, dict) else None

    # ---------------- other PCs (their own key; through tailscale serve)
    def _take(pc: str, body: dict) -> None:
        hook = hub.remotes.record(pc, body)
        if hook is None:        # overtaken by a later event of that session
            return
        alert = hub.write(hub.lib.alerts.record_event, pc, hook)
        hub.bus.publish("sessions", {"changed": [{"profile": pc, "session_id": hook["session_id"]}]})
        if alert:
            hub.bus.publish("alert", alert)

    @app.post("/api/remote/hook")
    async def remote_hook(request: Request):
        pc = await run_in_threadpool(hub.remotes.caller, request.headers)
        if pc is None:
            return JSONResponse({"error": "unknown PC or key"}, 401)
        body = await body_of(request, remotes.MAX_BYTES)
        if body is None:
            return JSONResponse({"error": "bad request"}, 400)
        if not hub.remotes.allow(pc):
            return JSONResponse({"error": "too many events"}, 429)
        if body.get("event") == "test":
            return JSONResponse({"ok": True, "pc": hub.cfg.pc_name})
        try:
            await run_in_threadpool(_take, pc, body)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return JSONResponse({"ok": True})

    # ---------------- the widget (its own read-only key)
    def _summary() -> dict:
        rows = list(hub.lib.roster.list_sessions(hub.cursor(), include_inactive_days=1)) + hub.remotes.rows(1)
        return widget.summary(rows, widget.job_counts(hub.cursor()), hub.cfg.pc_name,
                              hub.phone_store.settings()["widget_names"], hub.redactor.text)

    @app.get("/api/widget")
    def widget_data(request: Request):
        if not widget.key_ok(hub.phone_store, request.headers):
            return JSONResponse({"error": "this widget is not connected (any more)"}, 401)
        return hub.out(_summary())

    @app.post("/api/widget/pair")
    async def widget_pair(request: Request):
        body = await body_of(request)
        if body is None or not hub.pairing.take(body.get("code")):
            return JSONResponse({"error": "this code was used already or is too old"}, 403)
        return JSONResponse({"key": await run_in_threadpool(widget.new_key, hub.phone_store)})

    @app.post("/api/widget/script")
    def widget_script(request: Request):
        host = request.headers.get("host", "")
        if not gate.is_tailnet(host):
            return hub.err(409, "open this page on the phone, at the hub's own ts.net address")
        return JSONResponse({"script": widget.script("https://" + host, hub.pairing.new()),
                             "minutes": widget.CODE_LIFE_S // 60})

    @app.post("/api/widget/forget")
    def widget_forget():
        widget.forget(hub.phone_store)
        return hub.out({"ok": True})

    # ---------------- notifications and their settings (signed in)
    @app.get("/api/phone")
    def phone_state():
        data = hub.phone_store.read()
        return hub.out({"public_key": hub.notifier.vapid()["public"],
                        "devices": [push.public_device(d) for d in hub.notifier.devices()],
                        "settings": hub.phone_store.settings(), "widget_connected": bool(data.get("widget")),
                        "pcs": hub.remotes.names(), "pc_name": hub.cfg.pc_name, "status": hub.notifier.status})

    @app.post("/api/phone/settings")
    async def phone_settings(request: Request):
        body = await body_of(request)
        if body is None:
            return hub.err(400, "bad request")

        def put(d):
            d["settings"] = phone.clean_settings(body, phone.clean_settings(d.get("settings")))
        await run_in_threadpool(hub.phone_store.update, put)
        return hub.out({"ok": True, "settings": hub.phone_store.settings()})

    @app.post("/api/push/subscribe")
    async def push_subscribe(request: Request):
        body = await body_of(request)
        if body is None:
            return hub.err(400, "bad request")
        try:
            dev = await run_in_threadpool(hub.notifier.add_device, body)
        except ValueError as e:
            return hub.err(400, str(e))
        return hub.out({"ok": True, "device": push.public_device(dev)})

    @app.post("/api/push/unsubscribe")
    async def push_unsubscribe(request: Request):
        body = await body_of(request) or {}
        n = await run_in_threadpool(lambda: hub.notifier.remove_device(id=body.get("id"), endpoint=body.get("endpoint")))
        return hub.out({"ok": True, "removed": n})

    @app.post("/api/push/test")
    async def push_test(request: Request):
        body = await body_of(request) or {}
        note = {"title": "Claude Hub", "body": "Notifications from %s work." % hub.cfg.pc_name, "path": "#/phone"}
        res = await run_in_threadpool(lambda: hub.notifier.push(note, hub.notifier.badge(), only=body.get("id")))
        return hub.out(res, 200 if res["ok"] else 502)
