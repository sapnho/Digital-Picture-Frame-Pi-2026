"""The log on the settings page: where the lines come from, and what is not in them.

The second half matters more.  The page has no password by default and people
paste what it shows into public bug reports.
"""
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from picframe3 import logbook
from picframe3.config import Config

ROOT = Path(__file__).resolve().parents[1]

JOURNAL = """\
2026-12-17T10:21:50+0100 systemd[1]: Started picframe3@pi.service - picframe3 digital picture frame.
2026-12-17T10:21:51+0100 picframe3[812]: picframe3.cli: picframe3 3.38.0 starting
2026-12-17T10:21:52+0100 picframe3[812]: picframe3.mail: saved beach.jpg from karin.b@example.com
-- Boot 1f2e3d --
2026-12-17T10:21:53+0100 picframe3[812]:   File "/home/pi/x.py", line 3
"""


@pytest.fixture
def journal(monkeypatch):
    """A frame under systemd whose journal says what the test wants."""
    monkeypatch.setenv("INVOCATION_ID", "abc")
    calls = []
    answer = SimpleNamespace(returncode=0, stdout=JOURNAL.encode(), stderr=b"")

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if isinstance(answer.stdout, Exception):
            raise answer.stdout
        return answer

    monkeypatch.setattr(logbook.subprocess, "run", run)
    return SimpleNamespace(calls=calls, answer=answer)


@pytest.fixture
def memory(monkeypatch):
    fresh = logbook.MemoryLog(size=5)
    monkeypatch.setattr(logbook, "memory", fresh)
    return fresh


def say(handler, text, level=logging.INFO):
    handler.handle(logging.LogRecord("picframe3.app", level, "", 0, text, (), None))


# -- where the lines come from ------------------------------------------------

def test_the_journal_of_this_frames_own_unit_is_read(journal):
    got = logbook.read(Config(), 50)
    assert got["source"] == "journal"
    cmd, kwargs = journal.calls[0]
    assert cmd[0] == "journalctl"
    assert cmd[cmd.index("--unit") + 1] == logbook.unit_name()
    assert cmd[cmd.index("--lines") + 1] == "50"
    assert kwargs["timeout"] == logbook.JOURNAL_TIMEOUT
    lines = got["log"].splitlines()
    assert lines[0].startswith("2026-12-17 10:21:50 systemd: Started picframe3@pi.service")
    assert lines[1] == "2026-12-17 10:21:51 picframe3.cli: picframe3 3.38.0 starting"
    assert lines[3] == "-- Boot 1f2e3d --"
    assert lines[4] == '2026-12-17 10:21:53   File "/home/pi/x.py", line 3', \
        "the indent of a traceback stays"


@pytest.mark.parametrize("trouble", [
    "refused", "empty", FileNotFoundError("journalctl"),
    subprocess.TimeoutExpired("journalctl", 10)])
def test_without_a_readable_journal_the_frames_own_memory_answers(journal, memory, trouble):
    if trouble == "refused":
        journal.answer.returncode = 1
    journal.answer.stdout = trouble if isinstance(trouble, Exception) else b""
    say(memory, "from memory", logging.WARNING)
    got = logbook.read(Config())
    assert got["source"] == "memory"
    assert "WARNING picframe3.app: from memory" in got["log"]


def test_started_by_hand_the_journal_is_not_asked(journal, memory, monkeypatch):
    monkeypatch.delenv("INVOCATION_ID")
    monkeypatch.delenv("JOURNAL_STREAM", raising=False)
    assert logbook.read(Config()) == {"log": "", "source": "memory"}
    assert journal.calls == []


def test_memory_keeps_the_newest_lines_only(memory):
    for n in range(9):
        say(memory, f"line {n}")
    assert [line[-1] for line in memory.tail(100)] == ["4", "5", "6", "7", "8"]
    assert [line[-1] for line in memory.tail(2)] == ["7", "8"]


def test_every_command_logs_into_the_memory_once(memory):
    from picframe3.cli import setup_logging

    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    try:
        setup_logging("INFO")
        setup_logging("INFO")          # what two screens falling back to one does
        assert root.handlers.count(memory) == 1
        logging.getLogger("picframe3.test").info("hello")
        assert len(memory.tail(10)) == 1
    finally:
        root.handlers[:] = before
        root.setLevel(level)


# -- what must not be in it ---------------------------------------------------

def test_passwords_mail_addresses_and_places_are_taken_out():
    text = logbook.clean(
        "login geheim!23 and geheim%2123 at imap://anna:pw@host/ token=abc123 "
        "saved a.jpg from karin.b@example.co.uk, "
        "reverse geocoding failed for 52.5200,13.4050: /reverse?lat=52.520008&lon=13.404954",
        ["geheim!23"])
    for leak in ("geheim", "anna", "pw@", "abc123", "karin", "example", "52.5", "13.4"):
        assert leak not in text, leak
    assert "a.jpg from k\u2026@\u2026" in text


@pytest.mark.parametrize("harmless", [
    "picframe3@pi.service: Main process exited, code=exited, status=1/FAILURE",
    "cannot read /home/pi/Pictures/icon@2x.png",
    "web interface on http://0.0.0.0:9000/",
    "picframe3 3.38.0 ready on kms: V3D 4.2 1920x1080@60.00Hz",
    "the web interface answers with no password: anyone who can reach it",
    "2026-12-17 10:21:51 picframe3.app: fade over 10.5 s, 3 of 12",
])
def test_ordinary_lines_stay_as_they_are(harmless):
    assert logbook.clean(harmless) == harmless


def test_a_very_short_password_does_not_eat_the_log():
    assert logbook.clean("10:11:12 logged in with 1", ["1"]) == \
        f"10:11:12 logged in with {logbook.HIDDEN}"


def test_every_secret_setting_is_hidden(journal):
    from picframe3.uischema import SECRETS

    config, words = Config(), []
    for n, dotted in enumerate(sorted(SECRETS)):
        section, _, name = dotted.partition(".")
        words.append(f"hush-hush-{n}")
        setattr(getattr(config, section), name, words[-1])
    journal.answer.stdout = ("2026-12-17T10:00:00+0100 picframe3[1]: " + " ".join(words)).encode()
    log = logbook.read(config)["log"]
    assert "hush" not in log and log.count(logbook.HIDDEN) == len(words)


# -- the web interface --------------------------------------------------------

def _client(config):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from picframe3.control.http import HttpServer

    return TestClient(HttpServer(SimpleNamespace(config=config), config.http).api,
                      raise_server_exceptions=False)


def test_the_page_gets_the_cleaned_log(journal):
    client = _client(Config())
    body = client.get("/api/log").json()
    assert body["source"] == "journal"
    assert "saved beach.jpg from k\u2026@\u2026" in body["log"]
    cmd = journal.calls[0][0]
    assert cmd[cmd.index("--lines") + 1] == str(logbook.DEFAULT_LINES)
    assert client.get("/api/log?lines=0").status_code == 422
    assert client.get("/api/log?lines=100000").status_code == 422


def test_the_log_sits_behind_the_same_login_as_the_settings(journal):
    config = Config()
    config.http.auth_user, config.http.auth_password = "me", "sesame"
    client = _client(config)
    assert client.get("/api/log").status_code == 401
    assert journal.calls == []
    assert client.get("/api/log", auth=("me", "sesame")).status_code == 200


def test_the_link_is_on_the_logging_page():
    html = (ROOT / "src/picframe3/web/index.html").read_text()
    js = (ROOT / "src/picframe3/web/app.js").read_text()
    for part in ("log-panel", "log-show", "log-text", "log-copy", "log-refresh"):
        assert f'id="{part}"' in html
    assert 'x.name === "logging"' in js
    assert 'pre.textContent = body.log' in js, "a file name must never be read as HTML"
