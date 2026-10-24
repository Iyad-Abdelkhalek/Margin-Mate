"""Closing the app pushes the ledger up, however it is closed.

The push was registered only with atexit. Quit on macOS (Cmd+Q, the menu, the
Dock) ends the process from inside AppKit with C exit(), which never runs
Python's atexit handlers, so the usual way of closing a Mac app skipped the
push without a trace in the log.
"""
import pathlib
import subprocess
import sys
import threading
import time

import pytest

import app as mm

APP_SRC = (pathlib.Path(__file__).resolve().parent.parent / "app.py").read_text(encoding="utf-8")


@pytest.fixture
def pushes(monkeypatch):
    calls = []

    def fake_auto_sync(db_path, cfg=None, allow_pull=True):
        calls.append(allow_pull)
        return {"ok": True, "action": "push", "reason": "pushed"}

    monkeypatch.setattr(mm.db_sync, "auto_sync", fake_auto_sync)
    monkeypatch.setattr(mm, "load_config", lambda: {})
    monkeypatch.setattr(mm, "_close_push_done", threading.Event())
    return calls


def test_why_atexit_alone_was_not_enough(tmp_path):
    """The premise, checked: a C exit() skips Python's atexit handlers."""
    marker = tmp_path / "ran"
    subprocess.run([sys.executable, "-c",
                    "import atexit, ctypes\n"
                    f"atexit.register(lambda: open({str(marker)!r}, 'w').write('x'))\n"
                    "ctypes.CDLL(None).exit(0)\n"], check=True)
    assert not marker.exists()


def test_the_desktop_window_pushes_from_its_closing_event():
    assert "window.events.closing += _push_before_close" in APP_SRC


def test_closing_pushes_without_pulling(pushes):
    """Pulling on the way out would overwrite this machine's work."""
    assert mm._push_before_close() is None        # False would cancel the close
    assert pushes == [False]


def test_it_pushes_once_even_though_atexit_also_runs(pushes):
    mm._push_before_close()
    mm._push_on_exit()                            # atexit, after a window close
    assert pushes == [False]


def test_a_hung_connection_cannot_hold_the_window_open(monkeypatch, pushes):
    monkeypatch.setattr(mm, "CLOSE_PUSH_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(mm.db_sync, "auto_sync",
                        lambda *a, **k: time.sleep(5) or {"ok": True})
    start = time.monotonic()
    mm._push_before_close()
    assert time.monotonic() - start < 2


def test_every_outcome_is_logged(pushes, capsys):
    """A close with no line in the log is the only sign the push never ran."""
    mm._push_on_exit()
    assert "Sync on close: pushed" in capsys.readouterr().out


def test_launching_after_a_close_that_never_pushed_sends_that_work():
    """The startup pull refuses to overwrite unsent work (db_sync.pull); the
    launch then has to push it, or the other machine never sees it."""
    start = APP_SRC.split("def _start():")[1].split("database.init_db()")[0]
    assert 'boot.get("unsent")' in start
    assert "allow_pull=False" in start
