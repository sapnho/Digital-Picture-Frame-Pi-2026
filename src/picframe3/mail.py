"""Photographs by mail: pictures that arrive in a mailbox end up on the frame.

Syncthing and the file share both need somebody who has set something up on
their own machine.  A grandmother with a phone has none of that, but she can
send an email.  So the frame can look into a mailbox now and then, take the
pictures and videos attached to mail from people it knows, and put them in a
folder of the library, where the watcher finds them like any other new file.

Three rules shape everything below:

* **Only known senders.**  Anyone who knows the address can send mail to it,
  and a picture frame hangs in somebody's living room.  So nothing is taken
  unless the sender is on ``mail.senders``, and an empty list takes nothing at
  all.  ``*`` is there for a mailbox that nobody else knows about, and it has
  to be written on purpose.  A sender address is easy to forge, so mail that
  the receiving server itself marked ``dmarc=fail`` is left alone as well.
* **The mailbox stays the owner's.**  The frame never deletes a mail unless
  told to (``after_fetch: delete``), never touches mail from anybody else,
  and reads with ``BODY.PEEK`` so that "unread" stays unread.  What it has
  already looked at is remembered by UID in a small state file beside the
  index, so the same mail is not fetched on every check.
* **The same picture once.**  Every saved file's SHA-256 goes into the state
  file too, so a photograph forwarded twice, or a mailbox looked at afresh
  after its UIDs were reset, does not put two copies on the wall.

Nothing here needs anything beyond the standard library: ``imaplib``,
``email`` and ``ssl``.  The check itself is a plain function, so the settings
page, the ``picframe3 mail`` command and the tests all run the same code; the
:class:`MailWatch` around it only decides when.
"""

from __future__ import annotations

import asyncio
import contextlib
import email
import email.policy
import fcntl
import hashlib
import imaplib
import io
import json
import logging
import mimetypes
import os
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from email.message import Message
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any

from .media.metadata import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS

_log = logging.getLogger(__name__)

#: A picture whose longer side is shorter than this is a logo in somebody's
#: signature or a social-media icon, not a photograph.  A phone that shrinks a
#: photo to "small" before sending still makes it 640 pixels or more.
MIN_EDGE = 400

#: Mail larger than this is not fetched.  Providers cap attachments at 20 to
#: 35 MB anyway, and the whole message is held in memory while it is taken
#: apart, which on a Pi 3 with 1 GB is not something to do with a 500 MB one.
MAX_MESSAGE_BYTES = 80 * 1024 * 1024

#: How many mails one check takes apart.  A mailbox with years of pictures
#: from the family would otherwise keep the first check busy for an hour; this
#: way it catches up in steps, one shortly after the other.
MAX_PER_CHECK = 25

#: How many digests the state file keeps.  A few thousand photographs, which is
#: years of family mail, in some 300 KB of JSON.
KEEP_DIGESTS = 5000

#: Seconds to wait for the mail server before giving up on this check.
TIMEOUT = 30.0

#: Seconds after the frame starts before the first look.  At boot the frame is
#: up long before the Wi-Fi is.
FIRST_CHECK_DELAY = 60.0

#: After a change in the settings, wait this long before looking, so that
#: filling in four boxes one after the other is one check, not four.
SETTLE_DELAY = 5.0

#: When one check left mail for the next, the next comes this soon.
CATCH_UP_DELAY = 30.0

STATE_NAME = "mail-state.json"


class MailError(Exception):
    """Something about the settings or the mailbox, said in plain words."""


@dataclass
class CheckResult:
    """What one look into the mailbox found and did."""

    ok: bool = True
    error: str = ""
    #: New mails from allowed senders that were taken apart.
    mails: int = 0
    #: Paths of the pictures and videos saved this time.
    saved: list[str] = field(default_factory=list)
    #: Pictures that were already on the frame from an earlier mail.
    duplicates: int = 0
    #: New mails from senders who are not on the list, left where they were.
    other_senders: int = 0
    #: Mails deleted from the mailbox (only with ``after_fetch: delete``).
    deleted: int = 0
    #: Anything worth telling the owner that is not an error.
    notes: list[str] = field(default_factory=list)
    #: True when there was more mail than one check takes.
    more: bool = False
    folder: str = ""

    def summary(self) -> str:
        """One sentence for the settings page and the terminal."""
        if not self.ok:
            return self.error
        n = len(self.saved)
        if n:
            what = f"{n} picture{'' if n == 1 else 's'} saved"
        elif self.mails:
            what = "no new pictures"
        else:
            what = "no new mail with pictures"
        bits = [what]
        if self.duplicates:
            bits.append(f"{self.duplicates} already on the frame")
        if self.other_senders:
            bits.append(f"{self.other_senders} mail{'' if self.other_senders == 1 else 's'} "
                        f"from other senders left alone")
        if self.deleted:
            bits.append(f"{self.deleted} mail{'' if self.deleted == 1 else 's'} deleted")
        text = ", ".join(bits)
        return text[:1].upper() + text[1:] + "."


# --------------------------------------------------------------------------
# Who may send
# --------------------------------------------------------------------------

#: What an entry on the sender list may contain.  The list is also sent to the
#: server as a search, and imaplib quotes nothing, so a quote or a backslash
#: in an entry would end up in the IMAP command itself.
_SENDER_OK = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~@-]+$")


def sender_entries(senders: list[str] | None) -> tuple[list[str], list[str]]:
    """(usable entries, refused entries), lower-cased and tidied.

    ``anna@example.com`` is one address; ``@example.com`` and ``example.com``
    are everybody at that domain; ``*`` is anybody.
    """
    good: list[str] = []
    bad: list[str] = []
    for raw in senders or []:
        entry = str(raw).strip().lower()
        if not entry:
            continue
        if entry == "*":
            good.append(entry)
            continue
        if not _SENDER_OK.match(entry) or entry.count("@") > 1:
            bad.append(str(raw).strip())
            continue
        if "@" not in entry:
            entry = "@" + entry
        if entry == "@" or entry.endswith("@"):
            bad.append(str(raw).strip())
            continue
        good.append(entry)
    return good, bad


def sender_allowed(address: str, entries: list[str]) -> bool:
    """Whether a sender address matches one of the (tidied) entries."""
    address = (address or "").strip().lower()
    if not address or "@" not in address:
        return False
    domain = "@" + address.rsplit("@", 1)[1]
    for entry in entries:
        if entry == "*":
            return True
        if entry.startswith("@"):
            if domain == entry:
                return True
        elif address == entry:
            return True
    return False


def sender_of(message: Message) -> str:
    """The address in the From header, or '' when there is not exactly one."""
    pairs = [addr for _name, addr in getaddresses(message.get_all("From", []) or [])
             if addr]
    return pairs[0].lower() if len(pairs) == 1 else ""


def forged(message: Message) -> bool:
    """Whether the receiving server itself said the sender is not who it claims.

    Gmail, Outlook, GMX, web.de, iCloud and most others write an
    ``Authentication-Results`` header on arrival.  A sender can add headers
    of their own, but only ever *more* of them: the receiving server's own
    verdict is still there.  So a ``dmarc=fail`` anywhere means the From
    address was not the sender's to use.
    """
    for value in message.get_all("Authentication-Results", []) or []:
        if re.search(r"\bdmarc\s*=\s*fail\b", str(value), re.IGNORECASE):
            return True
    return False


# --------------------------------------------------------------------------
# Where the pictures go
# --------------------------------------------------------------------------

def target_folder(config: Any) -> str:
    """The folder the pictures are saved in, made from the settings.

    Always inside the first picture folder, so a value of ``../../.ssh`` (from
    a typo or from somebody on the network) cannot make the frame write
    anywhere else.
    """
    folders = [f for f in (config.library.picture_folders or []) if str(f).strip()]
    if not folders:
        raise MailError("There is no picture folder to save the pictures in.")
    base = os.path.realpath(os.path.expanduser(str(folders[0])))
    wanted = str(config.mail.save_to or "").replace("\\", "/").strip().strip("/")
    parts = [p for p in wanted.split("/") if p]
    if any(p in (".", "..") or p.startswith(".") for p in parts):
        raise MailError(f"“{config.mail.save_to}” cannot be used as the folder for "
                        f"mailed pictures. Use a plain name such as Mail.")
    path = os.path.join(base, *parts)
    resolved = os.path.realpath(path)
    if resolved != base and not resolved.startswith(base.rstrip("/") + os.sep):
        raise MailError(f"The folder for mailed pictures leads outside {base}.")
    return path


def state_path(config: Any) -> str:
    """The state file, beside the index wherever the index is kept."""
    database = os.path.expanduser(str(config.library.database))
    return os.path.join(os.path.dirname(database) or ".", STATE_NAME)


def _clean_name(name: str) -> str:
    """A file name from a mail, made safe to write.

    Mail programs send names with folders in front, with control characters,
    with a leading dot that would hide the file from the scanner, and
    occasionally several hundred characters long.
    """
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable() and ch not in '<>:"|?*')
    name = name.strip().lstrip(". ").strip()
    stem, ext = os.path.splitext(name)
    if len(stem) > 100:
        stem = stem[:100].rstrip()
    return (stem + ext.lower()) if stem else ""


def _free_path(folder: str, basename: str) -> str:
    destination = os.path.join(folder, basename)
    stem, ext = os.path.splitext(basename)
    n = 1
    while os.path.exists(destination):
        destination = os.path.join(folder, f"{stem}-{n}{ext}")
        n += 1
    return destination


# --------------------------------------------------------------------------
# Taking a mail apart
# --------------------------------------------------------------------------

@dataclass
class Attachment:
    name: str
    data: bytes
    is_video: bool


def pictures_in(message: Message, *, include_videos: bool = True,
                notes: list[str] | None = None) -> list[Attachment]:
    """The pictures and videos in a mail, attached or inline.

    ``walk()`` also goes into a forwarded mail attached as a whole, which is
    how a picture forwarded from somebody else usually arrives.
    """
    found: list[Attachment] = []
    for number, part in enumerate(message.walk(), 1):
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        name = _clean_name(part.get_filename() or "")
        ext = os.path.splitext(name)[1].lower()
        if ext not in IMAGE_EXTENSIONS and ext not in VIDEO_EXTENSIONS:
            if not ctype.startswith(("image/", "video/")):
                continue
            guessed = mimetypes.guess_extension(ctype) or ""
            if guessed == ".jpe":
                guessed = ".jpg"
            if guessed not in IMAGE_EXTENSIONS and guessed not in VIDEO_EXTENSIONS:
                continue
            name = (os.path.splitext(name)[0] or f"picture-{number}") + guessed
            ext = guessed
        is_video = ext in VIDEO_EXTENSIONS
        if is_video and not include_videos:
            if notes is not None:
                notes.append(f"{name} is a video, and videos are switched off "
                             f"in the library settings.")
            continue
        try:
            data = part.get_payload(decode=True)
        except Exception:                       # pragma: no cover - malformed part
            data = None
        if not data:
            continue
        if not is_video and _too_small(data):
            continue
        found.append(Attachment(name or f"picture-{number}{ext}", data, is_video))
    return found


def _too_small(data: bytes) -> bool:
    """Whether this is an icon rather than a photograph.

    Only the header is read.  A file Pillow cannot open at all (a HEIC with no
    plug-in, say) is kept: the scanner decides about it, and says why.
    """
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            return max(image.size) < MIN_EDGE
    except Exception:
        return False


def _mail_date(message: Message) -> datetime:
    try:
        stamp = parsedate_to_datetime(str(message.get("Date", "")))
        return stamp.astimezone() if stamp.tzinfo else stamp
    except (TypeError, ValueError, IndexError):
        return datetime.now()


def _write(folder: str, name: str, data: bytes) -> str:
    """Write one file so that nobody ever sees half of it.

    Into a hidden name first (the scanner skips hidden files, and the
    ``.part`` ending is not a picture to it in any case), then renamed, which
    the watcher sees as one finished file arriving.
    """
    os.makedirs(folder, exist_ok=True)
    final = _free_path(folder, name)
    partial = os.path.join(folder, f".{os.path.basename(final)}.part")
    try:
        with open(partial, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(partial, 0o644)
        os.replace(partial, final)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(partial)
        raise
    return final


# --------------------------------------------------------------------------
# The state file
# --------------------------------------------------------------------------

def _account_key(cfg: Any, entries: list[str]) -> str:
    """What the remembered UIDs belong to.

    A different server, user or folder is a different mailbox, whose UIDs mean
    nothing here.  A changed sender list counts too: mail from somebody added
    to the list today should still be found, even if it arrived last week.
    The digests make looking again cheap in pictures, if not in bandwidth.
    """
    return json.dumps([str(cfg.host).strip().lower(), str(cfg.username).strip(),
                       str(cfg.mailbox).strip(), sorted(entries)])


def _load_state(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(path: str, state: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    os.replace(temp, path)


@contextlib.contextmanager
def _locked(path: str):
    """One check at a time, whether from the frame or from a terminal."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".lock", "a") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# --------------------------------------------------------------------------
# Talking to the server
# --------------------------------------------------------------------------

def connect(cfg: Any, timeout: float = TIMEOUT) -> imaplib.IMAP4:
    """An open, encrypted connection.  There is no unencrypted option: the
    password would cross the network in the clear."""
    context = ssl.create_default_context()
    if cfg.security == "starttls":
        imap = imaplib.IMAP4(cfg.host, int(cfg.port), timeout=timeout)
        imap.starttls(ssl_context=context)
        return imap
    return imaplib.IMAP4_SSL(cfg.host, int(cfg.port), ssl_context=context,
                             timeout=timeout)


def _login(imap: imaplib.IMAP4, user: str, password: str) -> None:
    try:
        imap.login(user, password)
    except UnicodeEncodeError:
        # LOGIN is ASCII only.  AUTHENTICATE PLAIN carries UTF-8, and almost
        # every server offers it.
        blob = f"\0{user}\0{password}".encode()
        imap.authenticate("PLAIN", lambda _challenge: blob)


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _ok(typ: Any, data: Any, what: str) -> list:
    if typ != "OK":
        detail = b" ".join(d for d in (data or []) if isinstance(d, bytes))
        raise imaplib.IMAP4.error(f"{what}: {detail.decode('utf-8', 'replace')}")
    return list(data or [])


def _uids(data: list) -> list[int]:
    out: list[int] = []
    for chunk in data:
        if isinstance(chunk, bytes):
            out.extend(int(x) for x in chunk.split() if x.isdigit())
    return out


def _fetch_size(imap: imaplib.IMAP4, uid: int) -> int:
    data = _ok(*imap.uid("FETCH", str(uid), "(RFC822.SIZE)"), what="FETCH")
    for chunk in data:
        line = chunk[0] if isinstance(chunk, tuple) else chunk
        if isinstance(line, bytes):
            match = re.search(rb"RFC822\.SIZE (\d+)", line)
            if match:
                return int(match.group(1))
    return 0


def _fetch_body(imap: imaplib.IMAP4, uid: int) -> bytes | None:
    data = _ok(*imap.uid("FETCH", str(uid), "(BODY.PEEK[])"), what="FETCH")
    for chunk in data:
        if isinstance(chunk, tuple) and len(chunk) >= 2 and isinstance(chunk[1], bytes):
            return chunk[1]
    return None


def explain(exc: BaseException, cfg: Any) -> str:
    """Why the check failed, in a sentence somebody can act on."""
    host = str(cfg.host or "").strip()
    text = str(exc)
    low = text.lower()
    if isinstance(exc, MailError):
        return text
    if isinstance(exc, socket.gaierror):
        return f"The mail server {host} could not be found. Check its name."
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return f"The mail server {host} did not answer in time."
    if isinstance(exc, ConnectionRefusedError):
        return (f"The mail server {host} refused the connection on port {cfg.port}. "
                f"Usually it is 993 for SSL and 143 for STARTTLS.")
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"The certificate of {host} could not be verified, so the frame did not log in."
    if isinstance(exc, ssl.SSLError):
        return (f"No secure connection to {host} on port {cfg.port}. Port 993 goes "
                f"with SSL, port 143 with STARTTLS.")
    if isinstance(exc, OSError):
        return f"The mail server {host} could not be reached: {exc.strerror or text}"
    if isinstance(exc, imaplib.IMAP4.error):
        if low.startswith("select"):
            return f"The mailbox has no folder called “{cfg.mailbox}”."
        if any(w in low for w in ("auth", "login", "credential", "password", "invalid")):
            return ("The mail server did not accept the user name or password. Gmail, "
                    "Outlook and iCloud need an app password here, not the normal one.")
        return f"The mail server said: {text}"
    return f"The mailbox could not be read: {text}"


# --------------------------------------------------------------------------
# One check
# --------------------------------------------------------------------------

def missing(config: Any) -> list[str]:
    """What still has to be filled in before the frame can look."""
    cfg = config.mail
    out = []
    if not str(cfg.host or "").strip():
        out.append("the mail server")
    if not str(cfg.username or "").strip():
        out.append("the user name")
    if not cfg.password:
        out.append("the password")
    if not sender_entries(cfg.senders)[0]:
        out.append("at least one sender")
    return out


def check(config: Any, *, opener: Callable[[Any], imaplib.IMAP4] = connect,
          state_file: str | None = None) -> CheckResult:
    """Look into the mailbox once and save what is new.  Never raises."""
    cfg = config.mail
    result = CheckResult()
    try:
        result.folder = target_folder(config)
    except MailError as exc:
        return CheckResult(ok=False, error=str(exc))
    gaps = missing(config)
    if gaps:
        what = ", ".join(gaps[:-1]) + (" and " if len(gaps) > 1 else "") + gaps[-1]
        return CheckResult(ok=False, error=f"Still missing: {what}.", folder=result.folder)
    entries, refused = sender_entries(cfg.senders)
    for entry in refused:
        result.notes.append(f"“{entry}” is not an address the frame can look for, "
                            f"so it is left out.")

    path = state_file or state_path(config)
    try:
        with _locked(path):
            _check_locked(config, entries, path, opener, result)
    except Exception as exc:
        result.ok = False
        result.error = explain(exc, cfg)
        _log.warning("%s", result.error)
        _log.debug("mail check failed", exc_info=True)
    return result


def _check_locked(config: Any, entries: list[str], path: str,
                  opener: Callable[[Any], imaplib.IMAP4], result: CheckResult) -> None:
    cfg = config.mail
    state = _load_state(path)
    account = _account_key(cfg, entries)
    if state.get("account") != account:
        state["account"] = account
        state["uidvalidity"] = None
        state["last_uid"] = 0
    digests: list[str] = list(state.get("digests") or [])
    known = set(digests)
    delete = cfg.after_fetch == "delete"

    imap = opener(cfg)
    try:
        _login(imap, str(cfg.username).strip(), str(cfg.password))
        mailbox = str(cfg.mailbox or "INBOX").strip() or "INBOX"
        _ok(*imap.select(_quote(mailbox), readonly=not delete), what="SELECT")
        validity = None
        with contextlib.suppress(Exception):
            _name, values = imap.response("UIDVALIDITY")
            if values and values[0]:
                validity = int(values[0])
        if validity != state.get("uidvalidity"):
            # The server has renumbered the folder; every UID we remember is
            # now somebody else's.  Look at all of it again.
            state["uidvalidity"] = validity
            state["last_uid"] = 0
        last = int(state.get("last_uid") or 0)

        span = f"{last + 1}:*"
        everything = [u for u in _uids(_ok(*imap.uid("SEARCH", "UID", span),
                                           what="SEARCH")) if u > last]
        if "*" in entries:
            wanted = set(everything)
        else:
            wanted = set()
            for entry in entries:
                found = _ok(*imap.uid("SEARCH", "UID", span, "FROM", _quote(entry)),
                            what="SEARCH")
                wanted.update(u for u in _uids(found) if u > last)
        candidates = sorted(wanted)
        batch = candidates[:MAX_PER_CHECK]
        result.more = len(candidates) > len(batch)
        # Everything up to the last mail looked at counts as seen, the other
        # senders' mail included, so it is not counted again on every check.
        upto = batch[-1] if result.more else max(everything, default=last)
        result.other_senders = len([u for u in everything if u <= upto and u not in wanted])

        to_delete: list[int] = []
        try:
            for uid in batch:
                if _take(imap, uid, config, entries, known, digests, result):
                    if delete:
                        to_delete.append(uid)
                state["last_uid"] = max(int(state.get("last_uid") or 0), uid)
            state["last_uid"] = max(int(state.get("last_uid") or 0), upto)
            for uid in to_delete:
                _ok(*imap.uid("STORE", str(uid), "+FLAGS", "(\\Deleted)"), what="STORE")
            if to_delete:
                _ok(*imap.expunge(), what="EXPUNGE")
                result.deleted = len(to_delete)
        finally:
            state["digests"] = digests[-KEEP_DIGESTS:]
            _save_state(path, state)
    finally:
        with contextlib.suppress(Exception):
            imap.logout()

    if result.saved:
        _log.info("%s", result.summary())


def _take(imap: imaplib.IMAP4, uid: int, config: Any, entries: list[str],
          known: set[str], digests: list[str], result: CheckResult) -> bool:
    """Save the pictures of one mail.  True when it may be deleted afterwards:
    it came from an allowed sender and every picture in it is on the frame."""
    size = _fetch_size(imap, uid)
    if size > MAX_MESSAGE_BYTES:
        result.notes.append(f"A mail of {size // (1024 * 1024)} MB was too large to "
                            f"fetch and is left in the mailbox.")
        return False
    raw = _fetch_body(imap, uid)
    if not raw:
        return False
    message = email.message_from_bytes(raw, policy=email.policy.default)
    sender = sender_of(message)
    if not sender_allowed(sender, entries):
        # The server's FROM search matches anywhere in the header, so
        # "anna@example.com.evil.net" turns up when looking for Anna.
        result.other_senders += 1
        return False
    if forged(message):
        result.notes.append(f"A mail claiming to be from {sender} failed the "
                            f"server's sender check and was left alone.")
        return False
    result.mails += 1
    pictures = pictures_in(message, include_videos=config.library.include_videos,
                           notes=result.notes)
    if not pictures:
        return False
    day = _mail_date(message).strftime("%Y-%m-%d")
    for picture in pictures:
        digest = hashlib.sha256(picture.data).hexdigest()
        if digest in known:
            result.duplicates += 1
            continue
        saved = _write(result.folder, f"{day} {picture.name}", picture.data)
        known.add(digest)
        digests.append(digest)
        result.saved.append(saved)
        _log.info("saved %s from %s", os.path.basename(saved), sender)
    return True


# --------------------------------------------------------------------------
# Looking now and then
# --------------------------------------------------------------------------

class MailWatch:
    """Runs :func:`check` every ``mail.check_minutes`` while it is switched on.

    Always started with the frame, like the network watcher: it does nothing
    while ``mail.enabled`` is off, and ticking the box takes effect within
    seconds rather than at the next restart.
    """

    def __init__(self, get_config: Callable[[], Any],
                 on_saved: Callable[[list[str]], None] | None = None,
                 opener: Callable[[Any], imaplib.IMAP4] = connect) -> None:
        self._get_config = get_config
        self._on_saved = on_saved
        self._opener = opener
        self._wake = asyncio.Event() if _has_loop() else None
        self._due = time.monotonic() + FIRST_CHECK_DELAY
        self._lock = threading.Lock()
        self.checking = False
        self.last: CheckResult | None = None
        self.last_at: float | None = None          # wall clock
        self.saved_total = 0
        self.recent: list[str] = []

    @property
    def enabled(self) -> bool:
        return bool(self._get_config().mail.enabled)

    def interval(self) -> float:
        try:
            minutes = float(self._get_config().mail.check_minutes)
        except (TypeError, ValueError):
            minutes = 15.0
        return max(1.0, minutes) * 60.0

    def soon(self, delay: float = SETTLE_DELAY) -> None:
        """Look again shortly: the settings changed, or somebody asked."""
        self._due = min(self._due, time.monotonic() + max(0.0, delay))
        if self._wake is not None:
            self._wake.set()

    def check_now(self) -> CheckResult:
        """One check, here and now, on the caller's thread."""
        with self._lock:
            self.checking = True
            try:
                result = check(self._get_config(), opener=self._opener)
            finally:
                self.checking = False
        self.last = result
        self.last_at = time.time()
        if result.saved:
            self.saved_total += len(result.saved)
            self.recent = ([os.path.basename(p) for p in reversed(result.saved)]
                           + self.recent)[:8]
        return result

    async def check_async(self) -> CheckResult:
        """One check on a thread, with ``on_saved`` called back on the loop."""
        result = await asyncio.get_running_loop().run_in_executor(None, self.check_now)
        if result.saved and self._on_saved is not None:
            try:
                self._on_saved(result.saved)
            except Exception:                  # pragma: no cover - never fatal
                _log.debug("on_saved failed", exc_info=True)
        if result.ok and result.more:
            self._due = min(self._due, time.monotonic() + CATCH_UP_DELAY)
        return result

    async def run(self) -> None:
        if self._wake is None:
            self._wake = asyncio.Event()
        while True:
            wait = self._due - time.monotonic()
            if wait > 0:
                self._wake.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=min(wait, 60.0))
                continue
            self._due = time.monotonic() + self.interval()
            if not self.enabled:
                continue
            try:
                await self.check_async()
            except asyncio.CancelledError:
                raise
            except Exception:                      # pragma: no cover - never fatal
                _log.debug("mail check failed", exc_info=True)

    def snapshot(self) -> dict[str, Any]:
        """What the settings page shows about the mailbox."""
        config = self._get_config()
        try:
            folder = target_folder(config)
        except MailError:
            folder = ""
        last = self.last
        return {
            "enabled": bool(config.mail.enabled),
            "missing": missing(config),
            "folder": folder,
            "checking": self.checking,
            "last_check": (datetime.fromtimestamp(self.last_at).astimezone()
                           .isoformat(timespec="seconds") if self.last_at else None),
            "last_check_ago": (round(time.time() - self.last_at) if self.last_at else None),
            "ok": last.ok if last else None,
            "summary": last.summary() if last else "",
            "notes": list(last.notes) if last else [],
            "next_check_in": (max(0, round(self._due - time.monotonic()))
                              if config.mail.enabled else None),
            "saved_since_start": self.saved_total,
            "recent": list(self.recent),
        }


def _has_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False
