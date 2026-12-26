"""Which requests may reach the hub at all, before any sign-in is looked at.

The server listens on 127.0.0.1, but a web page opened in a browser on this PC can still send
requests there. Two checks stop that:

- Host. The hub is only ever addressed as 127.0.0.1 / localhost (this PC) or as the PC's own
  `*.ts.net` name (`tailscale serve`). Any other name means DNS rebinding: a site that pointed
  its own name at 127.0.0.1 to read the hub's answers. Names for another setup can be added in
  config.json: "allowed_hosts": ["hub.example.lan"].
- Origin. A browser names the page a changing request comes from. It must be the hub's own page.

Programs (the command line, the MCP server, the hooks) send no Origin and pass.
"""
from __future__ import annotations

from urllib.parse import urlsplit

LOCAL = frozenset(("127.0.0.1", "localhost", "::1"))
SAFE_METHODS = frozenset(("GET", "HEAD", "OPTIONS"))


def host_name(value: str | None) -> str:
    """The name in a Host header, lower case, without the port and brackets ("" when unusable)."""
    try:
        return (urlsplit("//" + (value or "").strip()).hostname or "").rstrip(".").lower()
    except ValueError:
        return ""


def is_tailnet(value: str | None) -> bool:
    return host_name(value).endswith(".ts.net")


def host_ok(value: str | None, extra=()) -> bool:
    name = host_name(value)
    if name in LOCAL or name.endswith(".ts.net"):
        return True
    return bool(name) and name in {str(x).strip().lower() for x in extra if isinstance(x, str)}


def origin_ok(method: str, origin: str | None, host: str | None) -> bool:
    """A request that changes something and names its Origin must come from the hub's own page."""
    if method.upper() in SAFE_METHODS or origin is None:
        return True
    try:
        return urlsplit(origin).netloc.lower() == (host or "").strip().lower() != ""
    except ValueError:
        return False


def refusal(method: str, headers, extra=()) -> str | None:
    """Why this request is turned away, or None."""
    host = headers.get("host")
    if not host_ok(host, extra):
        return "unknown host name"
    if not origin_ok(method, headers.get("origin"), host):
        return "request from another site"
    return None


MIN_PASSCODE = 8


def passcode_problem(pw: str) -> str | None:
    """Why a new passcode is too easy to guess, or None. Whoever has it can run commands on the PC."""
    if len(pw) < MIN_PASSCODE:
        return "too short: use at least %d characters" % MIN_PASSCODE
    if pw.isdigit():
        return "use letters or words too, not only digits"
    if len(set(pw)) < 5:
        return "too simple: use more different characters"
    return None
