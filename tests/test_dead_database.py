"""After a fatal error (a commit that ran out of disk or memory) DuckDB refuses every statement until the file
is opened again. The hub then ends, so that its supervisor starts a new one, instead of staying up and looking
healthy while it records and notifies nothing. The error is a stand-in: DuckDB can't be made to have one."""
from __future__ import annotations

import threading
import urllib.request

import duckdb
import pytest

import conftest
from hub import db, push, server
from test_server_fakes import client, make_hub

DEAD = ("FATAL Error: Failed: database has been invalidated because of a previous fatal error. The database must "
        "be restarted prior to being used again.")


class Breakable:
    """A DuckDB connection that starts to answer like a dead one once `error` is set."""
    error: Exception | None = None

    def __init__(self, conn):
        self._conn = conn

    def execute(self, *a):
        if Breakable.error is not None:
            raise Breakable.error
        return self._conn.execute(*a)

    def cursor(self):
        return Breakable(self._conn.cursor())

    def __getattr__(self, name):
        return getattr(self._conn, name)


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    monkeypatch.setattr(Breakable, "error", None)
    monkeypatch.setattr(db, "on_dead", None)


def test_only_a_dead_database_counts(monkeypatch):
    calls = []
    monkeypatch.setattr(db, "on_dead", lambda: calls.append(1))
    conn = db.Conn(Breakable(duckdb.connect(":memory:")))
    for error, dead in ((duckdb.Error(DEAD), 1), (duckdb.IOException("IO Error: No space left on device"), 0),
                        (duckdb.DataError("Conversion Error: could not convert '%s'" % DEAD), 0)):
        Breakable.error = error
        calls.clear()
        with pytest.raises(duckdb.Error):
            conn.execute("SELECT 1")
        assert len(calls) == dead, error
    monkeypatch.setattr(db, "on_dead", None)                # the command line sets none
    Breakable.error = duckdb.Error(DEAD)
    with pytest.raises(duckdb.Error):
        conn.execute("SELECT 1")


def test_health_still_answers_and_says_it():
    """ops/*.ps1 tell a hub from another program by this answer: it must stay 200 and ok."""
    hub = make_hub()
    exits = []
    hub.request_exit = lambda: exits.append(1)
    c = client(hub)
    assert c.get("/api/health").json()["db"] == "ok"
    hub.database_is_dead()
    hub.database_is_dead()
    r = c.get("/api/health")
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["service"] == "claude-hub"
    assert r.json()["db"] == "failed" and exits == [1] and hub.stopping.is_set()


def test_a_hub_with_a_dead_database_ends(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_HUB_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(push, "TICK_S", 0.1)
    real = db.open_db
    monkeypatch.setattr(db, "open_db", lambda path=None, **kw: db.Conn(Breakable(db.raw(real(path, **kw)))))
    port, code = conftest.free_port(), []
    t = threading.Thread(target=lambda: code.append(server.serve(port, db_path=str(tmp_path / "x.duckdb"), ingest=False,
                                                                 roster=False)), daemon=True)
    t.start()
    for _ in range(200):
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % port, timeout=5) as r:
                assert r.status == 200
            break
        except OSError:
            threading.Event().wait(0.1)
    else:
        pytest.fail("the hub did not come up")
    t.join(1)
    assert t.is_alive()
    Breakable.error = duckdb.Error(DEAD)
    t.join(60)
    assert code == [1]                                      # the supervisor starts it again whatever the code
