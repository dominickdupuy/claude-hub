"""CLI: client commands say "hub not running"; ingest refuses while the server owns the DB."""
from __future__ import annotations

import socket
import struct
import sys
import threading

import pytest

from test_server_fakes import make_cfg

from hub import cli


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_client_commands_report_hub_not_running(monkeypatch, capsys):
    cfg = make_cfg()
    cfg.port = _free_port()
    monkeypatch.setattr(cli, "_cfg", lambda: cfg)
    for argv in (["status"], ["sessions"], ["alerts", "--since", "1h"], ["digest", "--since", "1h"],
                 ["search", "foo"], ["send", "team", "abc", "hi"], ["stop"]):
        assert cli.main(argv) == cli.EXIT_DOWN, argv
        assert capsys.readouterr().out.strip() == "hub not running"


@pytest.mark.parametrize("answer", [b"", b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 90\r\n\r\n{"])
def test_a_connection_that_breaks_is_not_a_hub_that_is_down(monkeypatch, capsys, answer):
    """The hub took the connection, so it may have done what was asked: exit 1 and say so, not
    "hub not running" (which reads as "nothing happened, start it and try again")."""
    srv = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            c.recv(65536)
            c.sendall(answer)
            if not answer:                      # closed with a reset, as Windows does it
                c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                             struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0))
            c.close()
    threading.Thread(target=serve, daemon=True).start()
    cfg = make_cfg()
    cfg.port = srv.getsockname()[1]
    monkeypatch.setattr(cli, "_cfg", lambda: cfg)
    try:
        assert cli.main(["restart", "team", "b0b0b0b0-0000-4000-8000-000000000b50"]) == 1
        out, err = capsys.readouterr()
        assert "broke before it answered" in err and "not running" not in out + err
        assert cli.is_running(cfg) is True      # so no second hub is started next to it
    finally:
        srv.close()


def test_ingest_refuses_while_server_runs(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_cfg", make_cfg)
    monkeypatch.setattr(cli, "is_running", lambda cfg, port=None: True)
    assert cli.main(["ingest", "--once", "--max-seconds", "5"]) == 1
    assert "refusing" in capsys.readouterr().out


def test_serve_refuses_second_instance(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_cfg", make_cfg)
    monkeypatch.setattr(cli, "is_running", lambda cfg, port=None: True)
    assert cli.main(["serve", "--port", "8788"]) == 1
    assert "already running" in capsys.readouterr().out


def test_passcode_mismatch_changes_nothing(monkeypatch, capsys):
    answers = iter(["secret-1", "secret-2"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    import hub.config as config
    called = []
    monkeypatch.setattr(config, "set_passcode", lambda pw: called.append(pw))
    assert cli.main(["passcode"]) == 1
    assert called == [] and "do not match" in capsys.readouterr().out


def test_a_new_passcode_also_cuts_off_a_lost_phone(monkeypatch, tmp_path, capsys):
    """The app's cookie dies with the passcode; the widget's key and the notifications must go too."""
    from hub import config, phone
    monkeypatch.setenv("CLAUDE_HUB_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": "correct horse battery")
    store = phone.Store(tmp_path)
    mine = {"vapid": {"private": "x"}, "devices": [{"id": "1"}], "widget": {"key": "h"}, "settings": {"names": True},
            "remotes": {"laptop": {"key": "h"}}}
    store.update(lambda d: d.update(mine))
    assert cli.main(["passcode"]) == 0                      # the first passcode: there was none to lose
    assert store.read() == mine and "widget" not in capsys.readouterr().out
    assert cli.main(["passcode"]) == 0
    assert store.read() == {k: mine[k] for k in ("vapid", "settings", "remotes")}
    assert "widget needs a new script" in capsys.readouterr().out and config.load(tmp_path).passcode_hash
    (tmp_path / "phone.json").unlink()
    assert cli.main(["passcode"]) == 0 and not (tmp_path / "phone.json").exists()
