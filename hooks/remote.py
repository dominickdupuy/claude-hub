"""Show this PC's Claude Code sessions in the Claude Hub of another PC of yours.

One file, standard library only (Python 3.9 or newer). It needs no hub on this PC. The hub PC has
to be reachable over your own Tailscale network (ops\\tailscale-serve.ps1 there).

On the hub PC:      python -m hub remote add laptop          (prints an address and a key, once)
On this PC:         python remote.py install --url https://my-pc.example-tailnet.ts.net:8443 --name laptop
                    (asks for the key; or give it on standard input with --key-stdin)
                    python remote.py status | test | uninstall

`install` adds one hook to seven events in <home>\\.claude\\settings.json, after a backup next to it, and
keeps the address and the key in <home>\\.claude-hub-remote\\remote.json. For each event the hook sends:
the event, the session's id, the last part of its folder's name, the start of its first prompt (80
characters, as a title; `--no-titles` leaves it out), the kind of a prompt or an error, and the
session's page on claude.ai if it has one. Never a transcript, a reply, a full path or a token.

As a hook it runs in the background, prints nothing and always ends with 0: if the hub can't be
reached the event is dropped.
"""
import json
import os
import re
import shutil
import sys
import time

TIMEOUT_S = 4.0
MARK = "--hub-remote-hook"
EVENTS = ["SessionStart", "SessionEnd", "Notification", "Stop", "StopFailure", "UserPromptSubmit",
          "Interrupt"]        # Claude Code 2.1.335 or newer; an older one skips it with a warning
CONFIG = os.path.join(os.path.expanduser("~"), ".claude-hub-remote", "remote.json")
SCRIPT = os.path.join(os.path.dirname(CONFIG), "remote.py")      # the copy the hooks run: a checkout may move or change branch
_LINK_ID = re.compile(r"^(?:cse_|session_)([A-Za-z0-9]{8,80})$")


# ------------------------------------------------------------------------------- the hook
def _cut(v, n):
    return " ".join(v[:n * 4].split())[:n] if isinstance(v, str) else None


# KEY=value, and long runs of letters and digits mixed: keys and tokens look like that
_SECRET = re.compile(r"\b\w*(?:key|token|secret|passw\w*|pwd)\w*\s*[=:]\s*\S+|(?=[\w\-]*\d)(?=[\w\-]*[A-Za-z])[\w\-]{20,}", re.I)


def _title(v):
    """The start of a prompt, without what looks like a secret. (Looked for before it is cut: half
    a token is still half a token.)"""
    return _cut(_SECRET.sub("[hidden]", v[:2000]), 80) if isinstance(v, str) else None


def build(hook, env, titles=True, now=None):
    """What is sent for one hook event."""
    out = {"event": hook.get("hook_event_name"), "session_id": hook.get("session_id"), "at": now or time.time()}
    cwd = hook.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        out["folder"] = re.split(r"[\\/]", cwd.rstrip("\\/"))[-1][:80]
    if titles:
        name = _title(hook.get("session_title"))
        prompt = _title(hook.get("prompt")) if hook.get("hook_event_name") == "UserPromptSubmit" else None
        if name:
            out.update(title=name, title_is_name=True)
        elif prompt and not prompt.startswith(("<", "/")):
            out["title"] = prompt
    if hook.get("hook_event_name") == "Notification":
        out["notification_type"] = _cut(hook.get("notification_type"), 64)
    if hook.get("hook_event_name") == "StopFailure":
        e = hook.get("error")
        out["error"] = _cut(e, 80) if isinstance(e, str) and re.match(r"^[a-z_ ]{1,40}$", e) else "error"
    if hook.get("hook_event_name") == "SessionEnd":
        out["reason"] = _cut(hook.get("reason"), 40)
    m = _LINK_ID.match(env.get("CLAUDE_CODE_BRIDGE_SESSION_ID") or "")
    if m:
        out["link"] = "https://claude.ai/code/session_" + m.group(1)
    return {k: v for k, v in out.items() if v is not None}


def post(cfg, body, timeout=TIMEOUT_S):
    """(HTTP status, answer). Only https, no redirects: the key goes to the hub and nowhere else."""
    import http.client
    from urllib.parse import urlsplit
    u = urlsplit(cfg["url"])
    local = u.hostname in ("127.0.0.1", "localhost")
    if u.scheme != "https" and not local:
        raise ValueError("the hub's address must start with https://")
    kind = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = kind(u.hostname, u.port, timeout=timeout)
    try:
        conn.request("POST", "/api/remote/hook", body=json.dumps(body).encode("utf-8"), headers={
            "Content-Type": "application/json", "X-Hub-Machine": cfg["name"], "Authorization": "Bearer " + cfg["key"]})
        r = conn.getresponse()
        return r.status, r.read(2000).decode("utf-8", "replace")
    finally:
        conn.close()


def run_hook():
    now = time.time()
    try:
        if os.environ.get("CLAUDE_CODE_REMOTE") == "true":
            return          # a cloud session, not this PC
        hook = json.loads(sys.stdin.buffer.read() or b"{}")
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        if isinstance(hook, dict) and hook.get("session_id") and hook.get("hook_event_name") in EVENTS:
            post(cfg, build(hook, os.environ, cfg.get("titles", True), now))
    except BaseException:   # noqa: BLE001 - a hook must never fail
        pass


# ------------------------------------------------------------------------------- set up
def _settings_path(claude_dir):
    return os.path.join(claude_dir or os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude"),
                        "settings.json")


def _python():
    """pythonw next to python.exe: no console window."""
    w = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return w if os.path.isfile(w) else sys.executable


def hook_entry():
    argv = [a.replace("\\", "/") for a in (_python(), os.path.abspath(SCRIPT), MARK)]
    if all(re.match(r"^[A-Za-z0-9_./:\-]+$", a) for a in argv):
        entry = {"type": "command", "command": " ".join(argv)}
    else:
        entry = {"type": "command", "command": argv[0], "args": argv[1:]}
    entry.update({"async": True, "timeout": 6})
    return entry


def _ours(h):
    return isinstance(h, dict) and MARK in " ".join([str(h.get("command", ""))] + [str(a) for a in h.get("args") or []]).split()


def merge(settings, entry):
    """settings with exactly one hook of ours per event (entry None: none); the rest as it was."""
    s = json.loads(json.dumps(settings))
    hooks = s.get("hooks") if isinstance(s.get("hooks"), dict) else {}
    for ev in EVENTS:
        groups = []
        for g in hooks.get(ev) or []:
            if isinstance(g, dict) and isinstance(g.get("hooks"), list):
                kept = [h for h in g["hooks"] if not _ours(h)]
                if not kept and g["hooks"]:
                    continue
                g = dict(g, hooks=kept)
            groups.append(g)
        if entry:
            groups.append({"hooks": [dict(entry)]})
        if groups:
            hooks[ev] = groups
        else:
            hooks.pop(ev, None)
    if hooks:
        s["hooks"] = hooks
    else:
        s.pop("hooks", None)
    return s


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp-hub"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())        # before the rename: else a power cut can leave an empty file under the name
    os.replace(tmp, path)


def change_settings(path, entry):
    old = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
        old = json.loads(text) if text.strip() else {}
        if not isinstance(old, dict):
            raise ValueError("%s does not hold a JSON object; nothing was changed" % path)
    new = merge(old, entry)
    if new == old:
        print("Nothing to change in", path)
        return
    if os.path.exists(path):
        backup = path + ".bak-hub-remote-" + time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(path, backup)
        print("Backup:", backup)
    _write(path, new)
    print("Changed:", path)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if MARK in argv:
        run_hook()
        return 0
    import argparse
    ap = argparse.ArgumentParser(description="Show this PC's Claude Code sessions in the Claude Hub of another PC of yours.")
    ap.add_argument("action", choices=["install", "uninstall", "status", "test"])
    ap.add_argument("--url", help="the hub's address, https://<pc>.<tailnet>.ts.net[:port]")
    ap.add_argument("--name", help="the name given to `python -m hub remote add`")
    ap.add_argument("--key-stdin", action="store_true", help="read the key from standard input")
    ap.add_argument("--no-titles", action="store_true", help="do not send the start of the first prompt as a title")
    ap.add_argument("--claude-dir", help="the Claude config folder (default: <home>\\.claude)")
    a = ap.parse_args(argv)
    settings = _settings_path(a.claude_dir)

    def load():
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)

    def check(cfg):
        try:
            code, text = post(cfg, {"event": "test"}, timeout=15)
        except Exception as e:      # noqa: BLE001
            print("Can't reach the hub at %s: %s" % (cfg["url"], e))
            return False
        print("The hub took the test." if code == 200 else "The hub answered %s: %s" % (code, text))
        return code == 200

    if a.action == "install":
        if not a.url or not a.name:
            ap.error("install needs --url and --name")
        if a.key_stdin:
            key = re.sub(r"[^A-Za-z0-9_\-]", "", sys.stdin.readline())      # (PowerShell may add a byte-order mark)
        else:
            import getpass
            key = getpass.getpass("Key from `python -m hub remote add %s`: " % a.name).strip()
        cfg = {"url": a.url.rstrip("/"), "name": a.name, "key": key, "titles": not a.no_titles}
        if not check(cfg):
            print("Nothing was changed.")
            return 1
        _write(CONFIG, cfg)
        if os.path.abspath(__file__) != os.path.abspath(SCRIPT):
            shutil.copyfile(os.path.abspath(__file__), SCRIPT)
        change_settings(settings, hook_entry())
        print("Done. Sessions opened from now on show up in the hub.")
        return 0
    if a.action == "uninstall":
        change_settings(settings, None)
        if os.path.exists(CONFIG):
            os.remove(CONFIG)
            try:
                os.remove(SCRIPT)
                os.rmdir(os.path.dirname(CONFIG))
            except OSError:
                pass
        print("Removed. On the hub PC, `python -m hub remote remove <name>` makes the key useless too.")
        return 0
    if not os.path.exists(CONFIG):
        print("Not set up on this PC.")
        return 1
    cfg = load()
    if a.action == "status":
        try:
            with open(settings, encoding="utf-8-sig") as f:
                hooks = json.load(f).get("hooks") or {}
        except (OSError, ValueError):
            hooks = {}
        n = sum(1 for ev in EVENTS if any(_ours(h) for g in hooks.get(ev) or [] if isinstance(g, dict) for h in g.get("hooks") or []))
        print("Reports to %s as %s; hook on %d of %d events in %s" % (cfg["url"], cfg["name"], n, len(EVENTS), settings))
    return 0 if check(cfg) else 1


if __name__ == "__main__":
    sys.exit(main())
