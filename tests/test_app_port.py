"""The app has to answer on the same port every launch.

It used to bind to port 0 -- a different random port each time. That makes eBay
OAuth impossible: eBay matches the redirect URL character for character against
the one registered in the developer console, and http://localhost:53421/... is
simply a different URL tomorrow. Anything else that remembers a bookmark has
the same problem.
"""
import socket

import app as mm


# These assert which port is CHOSEN, not whether this machine happens to have it
# free -- a running instance of the app would otherwise fail the suite.

def test_the_default_port_is_stable(monkeypatch):
    monkeypatch.delenv("MARGIN_MATE_PORT", raising=False)
    monkeypatch.setattr(mm, "load_config", lambda: {})
    monkeypatch.setattr(mm, "_port_is_free", lambda p: True)
    assert mm._find_free_port() == mm.DEFAULT_PORT


def test_an_env_var_overrides_it(monkeypatch):
    monkeypatch.setenv("MARGIN_MATE_PORT", "9123")
    monkeypatch.setattr(mm, "_port_is_free", lambda p: True)
    assert mm._find_free_port() == 9123


def test_config_can_set_it(monkeypatch):
    monkeypatch.delenv("MARGIN_MATE_PORT", raising=False)
    monkeypatch.setattr(mm, "load_config", lambda: {"port": 9124})
    monkeypatch.setattr(mm, "_port_is_free", lambda p: True)
    assert mm._find_free_port() == 9124


def test_a_busy_port_falls_back_rather_than_failing_to_start(monkeypatch):
    """Losing the stable URL is bad; refusing to start at all is worse."""
    monkeypatch.delenv("MARGIN_MATE_PORT", raising=False)
    monkeypatch.setattr(mm, "load_config", lambda: {})
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", mm.DEFAULT_PORT))
        s.listen(1)
        got = mm._find_free_port()
    assert got != mm.DEFAULT_PORT
    assert 1024 < got < 65536


def test_rubbish_in_the_setting_does_not_crash_startup(monkeypatch):
    monkeypatch.setenv("MARGIN_MATE_PORT", "not-a-port")
    monkeypatch.setattr(mm, "_port_is_free", lambda p: True)
    assert mm._find_free_port() == mm.DEFAULT_PORT
