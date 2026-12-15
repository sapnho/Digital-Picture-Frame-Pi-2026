"""Photographs by mail (issue #24).

Most of these run against a small IMAP server started inside the test, so the
real ``imaplib`` is talking to something: the parsing of FETCH literals, the
UIDVALIDITY response and the ``n:*`` quirk are exactly where a fake object
would have agreed with whatever the code assumed.
"""

from __future__ import annotations

import asyncio
import imaplib
import io
import json
import os
import re
import socket
import socketserver
import threading
from email.message import EmailMessage

import pytest
from PIL import Image

from picframe3 import mail, uischema
from picframe3.config import Config
from picframe3.events import Action

# --------------------------------------------------------------------------
# A small IMAP server: enough IMAP4rev1 for imaplib and for picframe3.mail
# --------------------------------------------------------------------------


class Mailbox:
    def __init__(self, user="frame@example.com", password="app-password"):
        self.user = user
        self.password = password
        self.uidvalidity = 42
        self.next_uid = 1
        self.messages: list[dict] = []        # {"uid", "raw", "deleted"}
        self.commands: list[str] = []
        self.folders = {"INBOX"}

    def add(self, raw: bytes) -> int:
        uid = self.next_uid
        self.next_uid += 1
        self.messages.append({"uid": uid, "raw": raw, "deleted": False})
        return uid

    def uids(self) -> list[int]:
        return [m["uid"] for m in self.messages]


class _Handler(socketserver.StreamRequestHandler):
    def send(self, line: str | bytes) -> None:
        data = line.encode() if isinstance(line, str) else line
        self.wfile.write(data + b"\r\n")

    def handle(self) -> None:
        box: Mailbox = self.server.mailbox
        self.send("* OK picframe3 test server ready")
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode().rstrip("\r\n")
            tag, _, rest = line.partition(" ")
            command, _, args = rest.partition(" ")
            command = command.upper()
            box.commands.append(f"{command} {args}".strip())
            if command == "CAPABILITY":
                self.send("* CAPABILITY IMAP4rev1 AUTH=PLAIN")
                self.send(f"{tag} OK done")
            elif command == "LOGIN":
                user, password = args.split(" ", 1)
                if user.strip('"') == box.user and password.strip('"') == box.password:
                    self.send(f"{tag} OK logged in")
                else:
                    self.send(f"{tag} NO [AUTHENTICATIONFAILED] Invalid credentials")
            elif command in ("SELECT", "EXAMINE"):
                if args.strip('"') not in box.folders:
                    self.send(f"{tag} NO no such mailbox")
                    continue
                self.send(f"* {len(box.messages)} EXISTS")
                self.send(f"* OK [UIDVALIDITY {box.uidvalidity}] UIDs valid")
                mode = "READ-ONLY" if command == "EXAMINE" else "READ-WRITE"
                self.send(f"{tag} OK [{mode}] done")
            elif command == "UID":
                self._uid(tag, args, box)
            elif command == "EXPUNGE":
                for number in reversed(range(len(box.messages))):
                    if box.messages[number]["deleted"]:
                        self.send(f"* {number + 1} EXPUNGE")
                        del box.messages[number]
                self.send(f"{tag} OK expunged")
            elif command == "LOGOUT":
                self.send("* BYE")
                self.send(f"{tag} OK bye")
                return
            else:
                self.send(f"{tag} BAD unknown command")

    def _uid(self, tag: str, args: str, box: Mailbox) -> None:
        sub, _, rest = args.partition(" ")
        sub = sub.upper()
        if sub == "SEARCH":
            match = re.match(r'UID (\d+):\*(?: FROM "(.*)")?$', rest)
            low, needle = int(match.group(1)), (match.group(2) or "").lower()
            found = [m for m in box.messages if m["uid"] >= low]
            if not found and box.messages:
                found = [box.messages[-1]]         # RFC 3501: n:* includes the last
            if needle:
                found = [m for m in found if needle in _from_header(m["raw"]).lower()]
            self.send("* SEARCH " + " ".join(str(m["uid"]) for m in found))
            self.send(f"{tag} OK search done")
        elif sub == "FETCH":
            uid_text, _, what = rest.partition(" ")
            number, message = self._find(box, int(uid_text))
            if message is not None:
                if "RFC822.SIZE" in what:
                    self.send(f"* {number} FETCH (UID {message['uid']} "
                              f"RFC822.SIZE {len(message['raw'])})")
                else:
                    raw = message["raw"]
                    self.wfile.write(f"* {number} FETCH (UID {message['uid']} BODY[] "
                                     f"{{{len(raw)}}}\r\n".encode() + raw + b")\r\n")
            self.send(f"{tag} OK fetch done")
        elif sub == "STORE":
            uid_text = rest.split(" ", 1)[0]
            number, message = self._find(box, int(uid_text))
            if message is not None:
                message["deleted"] = True
                self.send(f"* {number} FETCH (UID {message['uid']} FLAGS (\\Deleted))")
            self.send(f"{tag} OK store done")
        else:
            self.send(f"{tag} BAD")

    @staticmethod
    def _find(box: Mailbox, uid: int):
        for number, message in enumerate(box.messages, 1):
            if message["uid"] == uid:
                return number, message
        return None, None


def _from_header(raw: bytes) -> str:
    for line in raw.split(b"\r\n"):
        if line.lower().startswith(b"from:"):
            return line[5:].decode()
    return ""


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


@pytest.fixture
def server():
    box = Mailbox()
    srv = _Server(("127.0.0.1", 0), _Handler)
    srv.mailbox = box
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def opener(server):
    port = server.server_address[1]
    return lambda cfg: imaplib.IMAP4("127.0.0.1", port, timeout=5)


@pytest.fixture
def config(tmp_path):
    cfg = Config()
    (tmp_path / "Pictures").mkdir()
    cfg.library.picture_folders = [str(tmp_path / "Pictures")]
    cfg.library.database = str(tmp_path / "state" / "library.db3")
    cfg.mail.enabled = True
    cfg.mail.host = "imap.example.com"
    cfg.mail.username = "frame@example.com"
    cfg.mail.password = "app-password"
    cfg.mail.senders = ["anna@example.com"]
    return cfg


# --------------------------------------------------------------------------
# Mails to put in it
# --------------------------------------------------------------------------

def jpeg(colour=(200, 120, 40), size=(800, 600)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, "JPEG")
    return buf.getvalue()


def message(sender="Anna <anna@example.com>", subject="Holiday", *,
            pictures=(("beach.jpg", None),), date="Tue, 08 Dec 2026 18:30:00 +0100",
            headers=None, inline=None, extra=None) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "frame@example.com"
    msg["Subject"] = subject
    msg["Date"] = date
    for name, value in (headers or {}).items():
        msg[name] = value
    msg.set_content("Pictures from the weekend.")
    for name, data in pictures:
        msg.add_attachment(data if data is not None else jpeg(), maintype="image",
                           subtype="jpeg", filename=name)
    if inline is not None:
        msg.add_attachment(inline, maintype="image", subtype="jpeg",
                           disposition="inline")
    for part in extra or []:
        msg.add_attachment(**part)
    return msg.as_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


def saved_names(config) -> list[str]:
    folder = os.path.join(config.library.picture_folders[0], "Mail")
    return sorted(os.listdir(folder)) if os.path.isdir(folder) else []


# --------------------------------------------------------------------------
# The check
# --------------------------------------------------------------------------

def test_pictures_from_a_known_sender_land_in_the_mail_folder(server, opener, config):
    server.mailbox.add(message())
    result = mail.check(config, opener=opener)
    assert result.ok, result.error
    assert saved_names(config) == ["2026-12-08 beach.jpg"]
    assert result.summary() == "1 picture saved."
    # Read with EXAMINE and BODY.PEEK: the mailbox is left exactly as it was.
    assert any(c.startswith("EXAMINE") for c in server.mailbox.commands)
    assert not any(c.startswith(("SELECT", "UID STORE", "EXPUNGE"))
                   for c in server.mailbox.commands)
    assert len(server.mailbox.messages) == 1


def test_the_same_mail_is_not_fetched_twice(server, opener, config):
    server.mailbox.add(message())
    mail.check(config, opener=opener)
    server.mailbox.commands.clear()
    again = mail.check(config, opener=opener)
    assert again.ok and again.saved == [] and again.mails == 0
    # The server answers "UID 2:*" with the last mail anyway (RFC 3501); the
    # frame must not take that as new.
    assert not any("BODY.PEEK" in c for c in server.mailbox.commands)
    assert saved_names(config) == ["2026-12-08 beach.jpg"]


def test_mail_from_anybody_else_is_left_alone(server, opener, config):
    server.mailbox.add(message(sender="Spam <offers@shop.example>"))
    server.mailbox.add(message(sender="anna@example.com.evil.net"))
    result = mail.check(config, opener=opener)
    assert result.ok
    assert saved_names(config) == []
    assert result.other_senders == 2
    assert "2 mails from other senders left alone" in result.summary()


def test_a_domain_entry_takes_everybody_at_that_domain(server, opener, config):
    config.mail.senders = ["family.de"]
    server.mailbox.add(message(sender="opa@family.de", pictures=[("opa.jpg", None)]))
    server.mailbox.add(message(sender="x@notfamily.de", pictures=[("no.jpg", jpeg((1, 2, 3)))]))
    result = mail.check(config, opener=opener)
    assert saved_names(config) == ["2026-12-08 opa.jpg"]
    assert result.other_senders == 1


def test_a_star_takes_anybody(server, opener, config):
    config.mail.senders = ["*"]
    server.mailbox.add(message(sender="someone@else.example"))
    assert mail.check(config, opener=opener).saved


def test_an_empty_sender_list_takes_nothing_and_never_logs_in(server, opener, config):
    config.mail.senders = []
    server.mailbox.add(message())
    result = mail.check(config, opener=opener)
    assert not result.ok
    assert result.error == "Still missing: at least one sender."
    assert server.mailbox.commands == []


def test_mail_the_provider_marked_as_forged_is_left_alone(server, opener, config):
    server.mailbox.add(message(headers={
        "Authentication-Results": "mx.example.com; spf=fail; dmarc=fail (p=NONE)"}))
    result = mail.check(config, opener=opener)
    assert result.saved == []
    assert any("sender check" in note for note in result.notes)


def test_what_counts_as_a_picture(server, opener, config, tmp_path):
    forwarded = EmailMessage()
    forwarded["From"] = "cousin@else.example"
    forwarded["Subject"] = "old one"
    forwarded.set_content("see attached")
    forwarded.add_attachment(jpeg((10, 200, 10)), maintype="image", subtype="jpeg",
                             filename="forwarded.jpg")
    server.mailbox.add(message(
        pictures=[("../../.ssh/evil.jpg", jpeg((1, 1, 200))),
                  ("logo.png", jpeg((5, 5, 5), size=(64, 64)))],
        inline=jpeg((90, 90, 90)),
        extra=[{"maintype": "application", "subtype": "pdf", "filename": "menu.pdf",
                "obj": b"%PDF-1.4"},
               {"maintype": "video", "subtype": "mp4", "filename": "clip.mp4",
                "obj": b"\x00\x00\x00\x18ftypmp42"},
               {"obj": forwarded}]))
    config.library.include_videos = False
    result = mail.check(config, opener=opener)
    names = saved_names(config)
    # The path in front of a name is dropped; the inline photo gets a name of
    # its own; the forwarded mail's picture is found; the icon, the PDF and
    # (with videos off) the clip are not taken.
    assert "2026-12-08 evil.jpg" in names
    assert "2026-12-08 forwarded.jpg" in names
    assert any(re.match(r"2026-12-08 picture-\d+\.jpg$", n) for n in names)
    assert len(names) == 3, names
    assert any("video" in note for note in result.notes)
    assert not (tmp_path / ".ssh").exists()


def test_videos_are_taken_when_the_library_takes_them(server, opener, config):
    server.mailbox.add(message(pictures=[], extra=[
        {"maintype": "video", "subtype": "mp4", "filename": "clip.mp4",
         "obj": b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64}]))
    assert mail.check(config, opener=opener).saved
    assert saved_names(config) == ["2026-12-08 clip.mp4"]


def test_the_same_picture_twice_is_saved_once(server, opener, config):
    picture = jpeg((33, 66, 99))
    server.mailbox.add(message(pictures=[("a.jpg", picture)]))
    server.mailbox.add(message(pictures=[("a-again.jpg", picture)], subject="Fwd"))
    result = mail.check(config, opener=opener)
    assert len(result.saved) == 1 and result.duplicates == 1
    assert "1 already on the frame" in result.summary()


def test_a_picture_the_frame_has_from_elsewhere_is_not_saved_again(server, opener, config):
    """Syncthing brought it first: the mail finds it in the library and skips it."""
    from picframe3.library.db import Library

    picture = jpeg((7, 77, 177))
    folder = config.library.picture_folders[0]
    existing = os.path.join(folder, "from-the-phone.jpg")
    with open(existing, "wb") as fh:
        fh.write(picture)
    library = Library(config.library.database)
    library.connect().execute(
        "INSERT INTO files(path, folder, basename, ext, mtime, size, indexed_at) "
        "VALUES (?, ?, ?, ?, 0, ?, 0)",
        (existing, folder, "from-the-phone.jpg", ".jpg", len(picture)))
    library.close()
    server.mailbox.add(message(pictures=[("same.jpg", picture)]))
    result = mail.check(config, opener=opener)
    assert result.saved == [] and result.duplicates == 1
    assert saved_names(config) == []


def test_two_different_pictures_with_one_name_both_survive(server, opener, config):
    server.mailbox.add(message(pictures=[("IMG_0001.jpg", jpeg((1, 2, 3)))]))
    server.mailbox.add(message(pictures=[("IMG_0001.jpg", jpeg((200, 2, 3)))]))
    mail.check(config, opener=opener)
    assert saved_names(config) == ["2026-12-08 IMG_0001-1.jpg", "2026-12-08 IMG_0001.jpg"]


def test_delete_removes_only_the_mails_whose_pictures_are_on_the_frame(
        server, opener, config):
    config.mail.after_fetch = "delete"
    server.mailbox.add(message())                                          # taken
    server.mailbox.add(message(sender="other@else.example"))               # not ours
    server.mailbox.add(message(pictures=[], subject="just text"))          # no pictures
    result = mail.check(config, opener=opener)
    assert result.deleted == 1
    assert any(c.startswith("SELECT") for c in server.mailbox.commands)
    left = [m["raw"] for m in server.mailbox.messages]
    assert len(left) == 2
    assert all(b"From: Anna" not in raw or b"just text" in raw for raw in left)
    assert any(b"other@else.example" in raw for raw in left)


def test_a_renumbered_mailbox_is_looked_at_again_without_doubles(server, opener, config):
    server.mailbox.add(message())
    mail.check(config, opener=opener)
    server.mailbox.uidvalidity = 99            # the server renumbered the folder
    again = mail.check(config, opener=opener)
    assert again.mails == 1 and again.saved == [] and again.duplicates == 1


def test_a_sender_added_later_still_has_older_mail_found(server, opener, config):
    server.mailbox.add(message(sender="opa@family.de", pictures=[("opa.jpg", None)]))
    first = mail.check(config, opener=opener)
    assert first.saved == [] and first.other_senders == 1
    config.mail.senders = ["anna@example.com", "opa@family.de"]
    second = mail.check(config, opener=opener)
    assert [os.path.basename(p) for p in second.saved] == ["2026-12-08 opa.jpg"]


def test_a_large_backlog_is_fetched_in_steps(server, opener, config, monkeypatch):
    monkeypatch.setattr(mail, "MAX_PER_CHECK", 2)
    for n in range(3):
        server.mailbox.add(message(pictures=[(f"p{n}.jpg", jpeg((n * 50, 0, 0)))]))
    first = mail.check(config, opener=opener)
    assert len(first.saved) == 2 and first.more
    second = mail.check(config, opener=opener)
    assert len(second.saved) == 1 and not second.more
    assert len(saved_names(config)) == 3


def test_a_wrong_password_says_what_to_do(server, opener, config):
    config.mail.password = "the-normal-one"
    result = mail.check(config, opener=opener)
    assert not result.ok
    assert "app password" in result.error


def test_a_folder_that_does_not_exist_is_named(server, opener, config):
    config.mail.mailbox = "Frame"
    result = mail.check(config, opener=opener)
    assert result.error == "The mailbox has no folder called “Frame”."


def test_the_state_file_sits_beside_the_index(server, opener, config, tmp_path):
    server.mailbox.add(message())
    mail.check(config, opener=opener)
    state = json.loads((tmp_path / "state" / "mail-state.json").read_text())
    assert state["uidvalidity"] == 42 and state["last_uid"] == 1
    assert len(state["digests"]) == 1


def test_a_partial_file_is_never_left_behind(server, opener, config, monkeypatch):
    server.mailbox.add(message())

    def broken(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(mail.os, "fsync", broken)
    result = mail.check(config, opener=opener)
    assert not result.ok
    folder = os.path.join(config.library.picture_folders[0], "Mail")
    assert os.listdir(folder) == []


# --------------------------------------------------------------------------
# The pieces
# --------------------------------------------------------------------------

def test_sender_entries():
    good, bad = mail.sender_entries([" Anna@Example.com ", "family.de", "@x.org", "*",
                                     'a"b@c.de', "", "@"])
    assert good == ["anna@example.com", "@family.de", "@x.org", "*"]
    assert bad == ['a"b@c.de', "@"]


@pytest.mark.parametrize("address, allowed", [
    ("anna@example.com", True),
    ("ANNA@example.com", True),
    ("bob@example.com", False),
    ("opa@family.de", True),
    ("opa@sub.family.de", False),
    ("anna@example.com.evil.net", False),
    ("", False),
])
def test_sender_allowed(address, allowed):
    assert mail.sender_allowed(address, ["anna@example.com", "@family.de"]) is allowed


@pytest.mark.parametrize("save_to", ["../outside", ".hidden", "a/../../b"])
def test_the_folder_for_mailed_pictures_stays_inside_the_picture_folder(config, save_to):
    config.mail.save_to = save_to
    with pytest.raises(mail.MailError):
        mail.target_folder(config)


def test_an_empty_folder_name_means_the_picture_folder_itself(config):
    config.mail.save_to = ""
    assert mail.target_folder(config) == os.path.realpath(config.library.picture_folders[0])


def test_a_planted_link_cannot_lead_out(config, tmp_path):
    os.symlink(tmp_path, os.path.join(config.library.picture_folders[0], "Mail"))
    with pytest.raises(mail.MailError):
        mail.target_folder(config)


@pytest.mark.parametrize("exc, words", [
    (socket.gaierror(-2, "Name or service not known"), "could not be found"),
    (TimeoutError("timed out"), "did not answer in time"),
    (ConnectionRefusedError(111, "refused"), "refused the connection"),
])
def test_network_trouble_is_said_plainly(config, exc, words):
    assert words in mail.explain(exc, config.mail)


def test_nothing_is_attempted_until_everything_is_filled_in(config):
    config.mail.host = ""
    config.mail.password = ""
    result = mail.check(config, opener=lambda cfg: pytest.fail("must not connect"))
    assert result.error == "Still missing: the mail server and the password."


def test_the_connection_is_always_encrypted(config, monkeypatch):
    seen = {}

    class FakeSSL:
        def __init__(self, host, port, ssl_context=None, timeout=None):
            seen["ssl"] = (host, port, ssl_context is not None)

    class FakePlain:
        def __init__(self, host, port, timeout=None):
            seen["plain"] = (host, port)

        def starttls(self, ssl_context=None):
            seen["starttls"] = ssl_context is not None

    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", FakeSSL)
    monkeypatch.setattr(mail.imaplib, "IMAP4", FakePlain)
    mail.connect(config.mail)
    assert seen == {"ssl": ("imap.example.com", 993, True)}
    config.mail.security = "starttls"
    config.mail.port = 143
    mail.connect(config.mail)
    assert seen["plain"] == ("imap.example.com", 143) and seen["starttls"] is True


# --------------------------------------------------------------------------
# The watcher, the settings and the surfaces
# --------------------------------------------------------------------------

def test_the_watcher_reports_what_it_found_and_calls_back(server, opener, config):
    server.mailbox.add(message())
    arrived = []
    watch = mail.MailWatch(lambda: config, on_saved=arrived.append, opener=opener)
    asyncio.run(watch.check_async())
    snap = watch.snapshot()
    assert snap["ok"] is True and snap["summary"] == "1 picture saved."
    assert snap["recent"] == ["2026-12-08 beach.jpg"]
    assert snap["saved_since_start"] == 1
    assert snap["folder"].endswith(os.sep + "Mail")
    assert len(arrived) == 1


def test_a_backlog_brings_the_next_look_forward(server, opener, config, monkeypatch):
    monkeypatch.setattr(mail, "MAX_PER_CHECK", 1)
    server.mailbox.add(message(pictures=[("a.jpg", jpeg((1, 0, 0)))]))
    server.mailbox.add(message(pictures=[("b.jpg", jpeg((2, 0, 0)))]))
    watch = mail.MailWatch(lambda: config, opener=opener)
    asyncio.run(watch.check_async())
    assert watch.snapshot()["next_check_in"] <= mail.CATCH_UP_DELAY


def test_the_password_is_a_secret(config):
    config.mail.password = "hunter2"
    assert "mail.password" in uischema.SECRETS
    assert uischema.redact(config.as_dict())["mail"]["password"] == uischema.REDACTED
    assert "hunter2" not in json.dumps(uischema.schema(config))


def test_the_card_says_what_the_frame_does(config):
    said = {job["name"]: job["state"] for job in uischema.jobs(config)}
    assert said["mail"] == "On · from anna@example.com · every 15 min · into Mail"
    config.mail.senders = []
    config.mail.password = ""
    said = {job["name"]: job["state"] for job in uischema.jobs(config)}
    assert said["mail"] == "On · still missing the password and at least one sender"
    config.mail.enabled = False
    said = {job["name"]: job["state"] for job in uischema.jobs(config)}
    assert said["mail"].startswith("Off")


def test_mail_settings_take_effect_without_a_restart():
    assert not uischema.needs_restart("mail.host")
    assert not uischema.needs_restart("mail.senders")


def test_an_assistant_may_not_touch_the_mailbox():
    from picframe3.control.mcp import LOCKED_SECTIONS

    assert "mail" in LOCKED_SECTIONS


def test_the_broker_may_not_touch_the_mailbox(caplog):
    from picframe3.control.mqtt import MqttBridge
    from picframe3.events import Command

    class Bus:
        commands = []

        def submit(self, command):
            self.commands.append(command)
            return True

    class App:
        config = Config()
        bus = Bus()

    bridge = MqttBridge(App(), App.config.mqtt)
    with caplog.at_level("WARNING"):
        bridge._submit(Command(Action.SET_CONFIG,
                               {"key": "mail.host", "value": "imap.evil.example"}))
    assert App.bus.commands == []
    assert "refusing a mail setting" in caplog.text


def test_the_web_api_looks_now_and_reports(server, opener, config):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from picframe3.app import PicFrame
    from picframe3.control.http import HttpServer

    frame = PicFrame(config)
    frame.mail = mail.MailWatch(lambda: frame.config, on_saved=frame._mail_arrived,
                                opener=opener)
    server.mailbox.add(message())
    client = TestClient(HttpServer(frame, config.http).api)
    before = client.get("/api/mail").json()
    assert before["last_check"] is None and before["missing"] == []
    after = client.post("/api/mail/check", json={}).json()
    assert after["summary"] == "1 picture saved."
    assert "app-password" not in json.dumps(after)


def test_without_the_watcher_the_frame_rescans_for_mailed_pictures(config):
    from picframe3.app import PicFrame

    frame = PicFrame(config)
    sent = []
    frame.bus.submit = lambda command: sent.append(command) or True
    config.library.watch = True
    frame._mail_arrived(["/x/a.jpg"])
    assert sent == []
    config.library.watch = False
    frame._mail_arrived(["/x/a.jpg"])
    assert [c.action for c in sent] == [Action.RESCAN]
