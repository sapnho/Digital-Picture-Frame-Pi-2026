"""`picframe3 config --set` must reach the running frame (issue #14)."""

import urllib.error

from picframe3 import cli
from picframe3.config import Config


class _Answer:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_a_running_frame_is_asked_to_reload(monkeypatch):
    seen = []

    def urlopen(request, timeout):
        seen.append((request.full_url, request.get_method()))
        return _Answer()

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    config = Config()
    config.http.enabled = True
    config.http.port = 9000

    assert "picked it up" in cli._ask_frame_to_reload(config)
    assert seen == [("http://127.0.0.1:9000/api/reload", "POST")]


def test_no_running_frame_says_when_the_change_lands(monkeypatch):
    def urlopen(request, timeout):
        raise urllib.error.URLError("refused")

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    config = Config()
    config.http.enabled = True
    assert "next starts" in cli._ask_frame_to_reload(config)


def test_a_password_is_sent_when_the_interface_has_one(monkeypatch):
    headers = {}

    def urlopen(request, timeout):
        headers.update(request.headers)
        return _Answer()

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    config = Config()
    config.http.enabled = True
    config.http.auth_user, config.http.auth_password = "frame", "secret"
    cli._ask_frame_to_reload(config)
    assert headers["Authorization"].startswith("Basic ")
