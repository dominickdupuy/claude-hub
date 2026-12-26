"""phone.json in the data folder: what the phone and the other PCs registered with this hub.

    vapid       the hub's own key pair for web push (made when notifications are first turned on)
    devices     browsers that asked for notifications (hub/push.py)
    settings    how notifications behave
    widget      the hash of the Home Screen widget's read-only key (hub/widget.py)
    remotes     other PCs that report their sessions here, each with the hash of its key (hub/remotes.py)

The file is separate from config.json, so that what the web app may change can never touch the
hub's own tokens, profiles or permission mode. Writes are atomic and locked across processes (the
command line writes it too).
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import hmac
import logging
import os
import secrets
import threading
from pathlib import Path

from . import config as hubconfig

log = logging.getLogger("hub.phone")

FILE_NAME = "phone.json"

SETTINGS = {
    "needs_you": True,      # a permission prompt, a question, "needs your input"
    "failed": True,         # a failed turn, job or session; an account paused by a usage limit
    "finished": True,       # a job, or a turn of 5 minutes or more, ended
    "quiet": True,          # nothing between quiet_from and quiet_to; one summary afterwards
    "quiet_from": "22:30",
    "quiet_to": "07:30",
    "names": False,         # session titles in the notification text (it shows on the lock screen)
    "widget_names": True,   # session titles in the Home Screen widget (never on the lock screen)
}


class Store:
    def __init__(self, data_dir):
        self.root = Path(data_dir)
        self.path = self.root / FILE_NAME
        self._lock = threading.RLock()
        self._stamp = None
        self._data: dict = {}

    def read(self) -> dict:
        """A copy of the file ({} while there is none). What can't be read for a moment, or was damaged
        while the hub ran, changes nothing: what was read before stays."""
        with self._lock:
            try:
                st = self.path.stat()
                stamp = (st.st_mtime_ns, st.st_size)
            except FileNotFoundError:
                self._stamp, self._data = None, {}
                return {}
            except OSError:             # Windows: being replaced right now
                return copy.deepcopy(self._data)
            if stamp != self._stamp:
                try:
                    self._data = hubconfig._read_raw(self.path)
                    self._stamp = stamp
                except hubconfig.ConfigError:
                    if not self._data:
                        with contextlib.suppress(OSError), hubconfig._file_lock(self.root):
                            self._data = self._current()
                except OSError:         # someone has it open right now
                    pass
            return copy.deepcopy(self._data)

    def _current(self) -> dict:
        """The file, read under the lock, for a write. A damaged one (a power cut can leave zeros) is set
        aside, or the hub could neither notify nor be set up again. Only when its content makes no sense:
        an OSError is a busy file, and goes to the caller."""
        try:
            return hubconfig._read_raw(self.path)
        except hubconfig.ConfigError:
            aside = self.path.with_name(FILE_NAME + ".damaged")
            os.replace(self.path, aside)
            self._stamp = None
            log.error("%s was damaged and is now %s. %s", FILE_NAME, aside.name, "The hub goes on with what it had read "
                      "before." if self._data else "Turn notifications on again, make a new widget script and add your "
                      "other PCs again.")
            return copy.deepcopy(self._data)

    def update(self, fn) -> dict:
        """fn(data) changes the dict in place; returns what was written."""
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            with hubconfig._file_lock(self.root):
                data = self._current()
                fn(data)
                hubconfig._write_json(self.path, data)
            self._stamp = None
            return copy.deepcopy(data)

    def settings(self) -> dict:
        return clean_settings(self.read().get("settings"))


def clean_settings(raw, base: dict | None = None) -> dict:
    """The settings with every unusable value left at its default (or at `base`)."""
    out = dict(base or SETTINGS)
    for key, value in (raw if isinstance(raw, dict) else {}).items():
        if key not in SETTINGS:
            continue
        if isinstance(SETTINGS[key], bool):
            if isinstance(value, bool):
                out[key] = value
        elif isinstance(value, str) and hubconfig._HHMM.match(value.strip()):
            out[key] = value.strip()
    return out


def new_key() -> str:
    return secrets.token_urlsafe(32)


def key_hash(key: str) -> str:
    """The keys are 256 random bits, so a plain hash is enough (no slow one, unlike the passcode)."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def key_ok(given, stored) -> bool:
    return (isinstance(given, str) and isinstance(stored, str) and bool(given) and bool(stored)
            and hmac.compare_digest(key_hash(given), stored))


def bearer(headers) -> str:
    a = headers.get("authorization", "")
    return a[7:].strip() if a[:7].lower() == "bearer " else ""
