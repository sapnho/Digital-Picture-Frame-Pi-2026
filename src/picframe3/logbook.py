"""The frame's own log, for the "Show log" link on the settings page.

``journalctl -u picframe3@pi`` is the real thing: it also holds what happened
before the last restart, and what systemd had to say about it.  Reading it
takes membership of ``adm`` or ``systemd-journal``, which the first user of a
Raspberry Pi has and another one may not.  So the frame also keeps its own last
lines in memory, and shows those when the journal cannot be read.

People paste this into public bug reports, and the settings page has no
password unless the owner sets one.  Everything therefore goes through
:func:`clean` on the way out: passwords, mail addresses and coordinates never
leave the frame this way.  File and folder names do; they are usually what the
report is about, and the page says so.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
from collections import deque
from urllib.parse import quote

#: What the page asks for, and the most anybody gets.
DEFAULT_LINES = 200
MAX_LINES = 1000
#: A traceback or a library's complaint can be one endless line.
MAX_LINE_LENGTH = 2000
JOURNAL_TIMEOUT = 10.0

HIDDEN = "\u2022\u2022\u2022\u2022"

FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


class MemoryLog(logging.Handler):
    """The last lines this process logged."""

    def __init__(self, size: int = MAX_LINES) -> None:
        super().__init__()
        self._lines: deque[str] = deque(maxlen=size)
        self.setFormatter(logging.Formatter(FORMAT, datefmt="%Y-%m-%d %H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._lines.extend(self.format(record).splitlines())
        except Exception:                    # noqa: BLE001 - logging must never raise
            self.handleError(record)

    def tail(self, lines: int) -> list[str]:
        with self.lock:                      # other threads log while we copy
            return list(self._lines)[-lines:]


#: One for the process.  ``setup_logging`` hangs it on the root logger, and can
#: do so twice without the first lines being lost.
memory = MemoryLog()


# --------------------------------------------------------------------------
# The journal
# --------------------------------------------------------------------------

def unit_name() -> str:
    import pwd

    return f"picframe3@{pwd.getpwuid(os.getuid()).pw_name}.service"


def under_systemd() -> bool:
    return bool(os.environ.get("INVOCATION_ID") or os.environ.get("JOURNAL_STREAM"))


#: ``2026-12-17T10:21:51+01:00 picframe3[812]: message``
_STAMP = re.compile(
    r"^(\d{4}-\d\d-\d\d)T(\d\d:\d\d:\d\d)\S* ([^\s\[:]+)(?:\[\d+\])?: ?")


def _tidy(line: str) -> str:
    """The time in a form people read, and no program name on our own lines."""
    match = _STAMP.match(line)
    if not match:
        return line
    day, time, who = match.groups()
    said_by = "systemd: " if who.startswith("systemd") else ""
    return f"{day} {time} {said_by}{line[match.end():]}"


def read_journal(lines: int) -> list[str]:
    """The unit's last lines, or nothing at all when they cannot be had."""
    try:
        done = subprocess.run(
            ["journalctl", "--unit", unit_name(), "--lines", str(lines),
             "--output", "short-iso", "--no-hostname", "--no-pager", "--quiet"],
            capture_output=True, timeout=JOURNAL_TIMEOUT, check=False)
    except (OSError, KeyError, subprocess.SubprocessError):
        return []
    if done.returncode != 0:
        return []
    text = done.stdout.decode("utf-8", errors="replace")
    return [_tidy(line) for line in text.splitlines()]


# --------------------------------------------------------------------------
# What must not be in it
# --------------------------------------------------------------------------

_COLOUR = re.compile(r"\x1b\[[0-9;]*m")
_URL_LOGIN = re.compile(r"(?<=://)[^/\s@]+@")
_ASSIGNED = re.compile(
    r"\b(password|passwd|token|api[_-]?key|secret)=[^\s&\"']+", re.IGNORECASE)
#: The end has to be letters: ``1920x1080@60.00Hz`` is a screen.
_MAIL = re.compile(
    r"([\w.+%-])[\w.+%-]*@(?:[\w-]+\.)+(?:xn--[\w-]+|[^\W\d_]{2,})(?!\w)")
#: ``picframe3@pi.service`` and ``icon@2x.png`` look like addresses, and are not.
_NOT_MAIL = (".service", ".timer", ".slice", ".scope", ".jpg", ".jpeg", ".png",
             ".heic", ".webp", ".gif", ".mp4", ".mov")
#: ``52.5200,13.4050`` is where somebody lives.  Three decimals is a street.
_PLACE = re.compile(r"-?\d{1,3}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}")
_PLACE_IN_URL = re.compile(r"\b(lat|lon)=-?\d+(?:\.\d+)?")


def clean(text: str, secrets: list[str] | tuple[str, ...] = ()) -> str:
    """Take out what nobody should read here or paste into a bug report."""
    text = _COLOUR.sub("", text)
    # Longest first, so that one password inside another leaves no remainder.
    forms = {form for s in secrets if s for form in (s, quote(s, safe=""))}
    for value in sorted(forms, key=len, reverse=True):
        pattern = re.escape(value)
        if len(value) < 4:
            # "1" as a password must not turn every time of day into dots.
            pattern = rf"(?<!\w){pattern}(?!\w)"
        text = re.sub(pattern, HIDDEN, text)
    text = _URL_LOGIN.sub(f"{HIDDEN}@", text)
    text = _ASSIGNED.sub(lambda m: f"{m.group(1)}={HIDDEN}", text)
    # The first letter is enough to tell two senders apart.  No domain: it is
    # often a family name, and "@something" calls somebody on GitHub.
    text = _MAIL.sub(
        lambda m: m.group(0) if m.group(0).lower().endswith(_NOT_MAIL)
        else f"{m.group(1)}\u2026@\u2026", text)
    text = _PLACE.sub("(coordinates hidden)", text)
    return _PLACE_IN_URL.sub(lambda m: f"{m.group(1)}={HIDDEN}", text)


def secrets_of(config) -> list[str]:
    from .uischema import SECRETS

    found = []
    for dotted in SECRETS:
        section, _, name = dotted.partition(".")
        value = getattr(getattr(config, section, None), name, "")
        if value:
            found.append(str(value))
    return found


def read(config, lines: int = DEFAULT_LINES) -> dict:
    """``{"log": ..., "source": "journal" | "memory"}``, newest line last."""
    lines = max(1, min(int(lines), MAX_LINES))
    found = read_journal(lines) if under_systemd() else []
    source = "journal" if found else "memory"
    if not found:
        found = memory.tail(lines)
    hide = secrets_of(config)
    return {"log": "\n".join(clean(line, hide)[:MAX_LINE_LENGTH] for line in found),
            "source": source}
