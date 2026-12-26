"""The hub reads a request's body to its end before it answers, also where no route wants it.

A server that closes a connection with unread data in it makes the system reset that connection,
and the client can lose the answer (Windows drops what it had received already). Every request of
the command line asks for the connection to be closed and sends its body after the headers.
"""
from __future__ import annotations

import asyncio
import json
import socket
import time

from hub import server


def talk(hub, head: str, *parts, wait: float = 0.4) -> tuple[bytes, float]:
    """Send the headers, then each part after a pause. -> (the whole answer, seconds until it began)."""
    with socket.create_connection(("127.0.0.1", hub.port), timeout=20) as s:
        s.settimeout(wait)
        s.sendall((head.replace("\n", "\r\n") + "\r\n\r\n").encode())
        t0 = time.monotonic()
        got, first = b"", None
        for part in parts:
            try:
                got += s.recv(65536)
            except TimeoutError:
                pass
            else:
                first = first or time.monotonic() - t0
            s.sendall(part)
        s.settimeout(20)
        while data := s.recv(65536):        # a reset raises here
            first = first or time.monotonic() - t0
            got += data
    return got, first


def head(hub, path: str, length: int | None, *more: str, token: str | None = None) -> str:
    size = "Transfer-Encoding: chunked" if length is None else "Content-Length: %d" % length
    return "\n".join(["POST %s HTTP/1.1" % path, "Host: 127.0.0.1:%d" % hub.port, "Connection: close",
                      "Content-Type: application/json", "Authorization: Bearer " + (token or hub.token), size, *more])


def test_an_answer_waits_for_a_body_that_comes_after_the_headers(board_server):
    body = json.dumps({"text": "x" * 5000}).encode()
    for path, token, status in (("/api/no-such-route", None, b"404"), ("/api/alerts/ack-all", "wrong-token", b"401"),
                                ("/api/alerts/ack-all", None, b"200")):
        got, first = talk(board_server, head(board_server, path, len(body), token=token), body[:100], body[100:])
        assert got.split(b" ", 2)[1] == status, (path, got[:200])
        assert first > 0.7, "answered before the body was there: %s after %.2f s" % (path, first)
        assert got.count(b"HTTP/1.1") == 1


def test_a_chunked_body_too(board_server):
    got, first = talk(board_server, head(board_server, "/api/no-such-route", None), b"5\r\nhello\r\n", b"0\r\n\r\n")
    assert got.split(b" ", 2)[1] == b"404" and first > 0.7


def test_a_body_that_never_comes_holds_the_answer_for_two_seconds_only(board_server):
    got, first = talk(board_server, head(board_server, "/api/no-such-route", 5000))
    assert got.split(b" ", 2)[1] == b"404" and 1.5 < first < 10


def test_a_client_that_asks_first_is_answered_at_once(board_server):
    """Expect: 100-continue. The refusal is the word it waits for; it then sends no body."""
    got, first = talk(board_server, head(board_server, "/api/alerts/ack-all", 5000, "Expect: 100-continue",
                                         token="wrong-token"))
    assert got.split(b" ", 2)[1] == b"401" and first < 1.5


def drained(messages, **limits) -> tuple[int, float]:
    """Run _drain over these messages (a number: a pause). -> (messages it took, seconds)."""
    taken = 0

    async def receive():
        nonlocal taken
        if taken == len(messages):
            await asyncio.Event().wait()
        m = messages[taken]
        taken += 1
        if isinstance(m, float):
            await asyncio.sleep(m)
            return {"type": "http.request", "body": b"x", "more_body": True}
        return m

    t0 = time.monotonic()
    asyncio.run(server._drain(receive, **limits))
    return taken, time.monotonic() - t0


def test_the_limits_of_what_is_read():
    part = {"type": "http.request", "body": b"x" * 1024, "more_body": True}
    last = {"type": "http.request", "body": b"", "more_body": False}
    assert drained([part, part, last, part])[0] == 3                       # to the end, not further
    assert drained([part, {"type": "http.disconnect"}, part])[0] == 2      # the client is gone
    assert drained([part] * 50, limit=10 * 1024)[0] == 11                  # not a body of any size
    taken, seconds = drained([0.05] * 1000, seconds=0.3)                   # nor one that trickles in for ever
    assert taken < 20 and seconds < 5


def test_a_route_that_reads_its_body_gets_all_of_it(board_server, board_db):
    """Nothing is taken from a route that reads: the body arrives in pieces and is saved whole."""
    title = "Piece by piece " + "y" * 60
    body = json.dumps({"title": title, "profile": "team",
                       "session_id": "c0c0c0c0-0000-4000-8000-000000000c50"}).encode()
    got, _ = talk(board_server, head(board_server, "/api/tasks", len(body)), body[:20], body[20:], wait=0.2)
    assert got.split(b" ", 2)[1] == b"200" and title.encode() in got, got[:400]
