"""``picframe3 setup`` — the interactive first-run wizard.

The measure of a picture frame's installer is how many things the person has to
get right by hand.  picframe's current guide asks for a compositor, an X
compatibility layer, console autologin, three files created in an editor and a
Samba configuration pasted in.  None of that is needed here: the frame owns the
screen, so there is nothing to log into and nothing to autostart inside a
session.  What is left is a handful of questions.

Everything the wizard does is idempotent and re-runnable, and every answer has
a default that works, so holding down Return is a valid way to use it.

Run a second time it does not walk through everything again: it shows what is
set, asks which part to change, and asks only about that.  Every default is
the current value, so a question answered with Return changes nothing.
"""

from __future__ import annotations

import getpass
import grp
import logging
import os
import pwd
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

from . import __version__
from .config import DEFAULT_CONFIG_PATHS, Config

_log = logging.getLogger(__name__)

SERVICE_NAME = "picframe3@{user}.service"
SERVICE_UNIT = "/etc/systemd/system/picframe3@.service"
POLKIT_RULE = "/etc/polkit-1/rules.d/50-picframe3-network.rules"
POWER_POLKIT_RULE = "/etc/polkit-1/rules.d/55-picframe3-power.rules"
WIFI_POWERSAVE_CONF = "/etc/NetworkManager/conf.d/zz-picframe3-wifi-powersave.conf"
JOURNAL_CONF = "/etc/systemd/journald.conf.d/picframe3.conf"
UDEV_RULE = "/etc/udev/rules.d/99-picframe3.rules"
USB_RULE = "/etc/udev/rules.d/70-picframe3-usb.rules"
SYNC_POLKIT_RULE = "/etc/polkit-1/rules.d/60-picframe3-syncthing.rules"
SYNC_HELPER = "/usr/local/lib/picframe3/syncthing-helper"
SYNC_ON_UNIT = "/etc/systemd/system/picframe3-syncthing-on@.service"
SYNC_OFF_UNIT = "/etc/systemd/system/picframe3-syncthing-off@.service"
UPDATE_POLKIT_RULE = "/etc/polkit-1/rules.d/65-picframe3-update.rules"
UPDATE_HELPER = "/usr/local/lib/picframe3/update-helper"
UPDATE_UNIT = "/etc/systemd/system/picframe3-update@.service"
SAMBA_CONF = "/etc/samba/smb.conf"
SAMBA_BEGIN = "# >>> picframe3 >>>"
SAMBA_END = "# <<< picframe3 <<<"

BOLD = "\033[1m"
DIM = "\033[2m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RESET = "\033[0m"


# --------------------------------------------------------------------------
# Prompts
# --------------------------------------------------------------------------

_TERMINAL: object = None


def _terminal():
    """A stream that reaches the person, even when stdin is a pipe.

    The recommended install is ``curl … | bash``, which makes stdin the script
    itself: ``sys.stdin.isatty()`` is False although somebody is sitting right
    there watching.  Opening ``/dev/tty`` reaches the controlling terminal
    regardless, which is the difference between asking the eight questions and
    silently taking every default.
    """
    global _TERMINAL
    if _TERMINAL is None:
        try:
            # Read-only: "r+" on a character device raises "not seekable",
            # because Python's buffered random access needs to seek.  The
            # prompt goes to stdout, which in the curl|bash case is still the
            # terminal — only stdin was taken by the pipe.
            _TERMINAL = open("/dev/tty")  # noqa: SIM115 - lives for the whole run
        except OSError:
            _TERMINAL = False
    return _TERMINAL or None


def _tty() -> bool:
    if sys.stdin.isatty() and sys.stdout.isatty():
        return True
    return _terminal() is not None


def _read(prompt: str) -> str:
    """Read one line from the person, from the terminal rather than stdin."""
    if sys.stdin.isatty():
        return input(prompt)
    stream = _terminal()
    if stream is None:
        raise EOFError("no terminal to read from")
    print(prompt, end="", flush=True)
    line = stream.readline()
    if not line:
        raise EOFError("terminal closed")
    return line.rstrip("\n")


def say(text: str = "") -> None:
    print(text)


def heading(text: str) -> None:
    print(f"\n{BOLD}{text}{RESET}")


#: The number the next step heading gets, or ``None`` when only some steps
#: are being run -- "7. Date and time language" on its own reads like six
#: steps were skipped.
_STEP: list[int | None] = [None]


def step(title: str) -> None:
    if _STEP[0] is None:
        heading(title)
        return
    _STEP[0] += 1
    heading(f"{_STEP[0]}. {title}")


def note(text: str) -> None:
    print(f"{DIM}{textwrap.fill(text, 76, subsequent_indent='  ')}{RESET}")


def ask(question: str, default: str = "", *, secret: bool = False) -> str:
    if secret:
        return ask_secret(question)
    suffix = f" [{default}]" if default else ""
    while True:
        value = _read(f"{question}{suffix}: ").strip()
        if value:
            return value
        if default or default == "":
            return default


def ask_secret(question: str, *, attempts: int = 2) -> str:
    """Read a password, and say how much of one arrived.

    Hidden input is the right default -- somebody may be looking over your
    shoulder -- but it means a paste that landed and a paste that did not look
    exactly the same, which is how a wrong broker password gets saved and then
    blamed on the broker. So the character count is echoed back, and if the
    hidden read comes up empty (some terminals refuse to paste into a no-echo
    prompt at all) it falls back to a visible one rather than looping.
    """
    for _ in range(attempts):
        try:
            value = getpass.getpass(f"{question}: ").strip()
        except (EOFError, OSError):
            break
        if value:
            say(f"     {DIM}{len(value)} characters received{RESET}")
            return value
        say("     Nothing arrived. Paste again, or press Return to type it "
            "where you can see it.")
    say(f"{YELLOW}     Switching to a visible prompt — it will be shown on "
        f"screen.{RESET}")
    try:
        return _read(f"{question} (visible): ").strip()
    except EOFError:
        return ""


def confirm(question: str, default: bool = True) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    while True:
        answer = _read(f"{question} {suffix}: ").strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False


# --------------------------------------------------------------------------
# System facts
# --------------------------------------------------------------------------

def pi_model() -> str:
    for path in ("/proc/device-tree/model", "/sys/firmware/devicetree/base/model"):
        try:
            with open(path, "rb") as fh:
                return fh.read().decode(errors="replace").strip("\x00 \n")
        except OSError:
            continue
    return ""


def os_release() -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        with open("/etc/os-release", encoding="utf-8") as fh:
            for line in fh:
                if "=" in line:
                    key, _, value = line.partition("=")
                    values[key.strip()] = value.strip().strip('"')
    except OSError:
        pass
    return values


def have_sudo() -> bool:
    return shutil.which("sudo") is not None and os.geteuid() != 0 or os.geteuid() == 0


def run_root(command: list[str], *, check: bool = False, input_text: str | None = None):
    """Run a command as root, via sudo when we are not already."""
    if os.geteuid() != 0:
        command = ["sudo", *command]
    return subprocess.run(command, check=check, text=True, input=input_text,
                          capture_output=True)


def packaged(name: str) -> str:
    """Read one of the files in ``packaging/``.

    Those files are the single definition of the unit, the polkit rule and the
    udev rule.  Keeping a second copy of the same text here as a Python string
    is how the two drifted apart: only the copy in this module was ever
    installed, so the one in ``packaging/`` could grow an ``ExecReload`` for a
    signal nothing handles and nobody found out.  They ship inside the wheel
    (see ``[tool.hatch.build.targets.wheel.force-include]``) so this works on
    a Pi with no source tree.
    """
    try:
        from importlib.resources import files

        return (files("picframe3") / "data" / name).read_text(encoding="utf-8")
    except (AttributeError, FileNotFoundError, ModuleNotFoundError, OSError):
        # An editable install has no package data, so fall back to the source
        # tree this module was imported from -- that is a developer running
        # `picframe3 setup` out of a checkout, and it should still work.
        return (Path(__file__).resolve().parents[2] / "packaging" / name) \
            .read_text(encoding="utf-8")


def write_as_root(text: str, destination: str, *, mode: str | None = "0644") -> bool:
    """Put ``text`` at ``destination``, with root's permission.

    The wizard runs as the owner, and everything it writes lives under /etc or
    /boot, so the content has to travel through a file root can read.  It used
    to travel through a predictable name in a world-writable directory
    (``/tmp/picframe3@.service`` and four siblings), which is the textbook way
    to lose that race: anyone else on the machine can create that path first,
    as a symbolic link, and have root copy our content wherever the link
    points.  ``mkstemp`` picks a name nobody can guess and creates it 0600.

    ``mode=None`` copies instead of installing, for /boot/firmware: it is a FAT
    filesystem, where ``install -m`` attempts a chmod the filesystem cannot
    represent.
    """
    fd, tmp = tempfile.mkstemp(prefix="picframe3-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        if mode is None:
            command = ["cp", tmp, destination]
        else:
            command = ["install", "-D", "-m", mode, tmp, destination]
        return run_root(command).returncode == 0
    finally:
        Path(tmp).unlink(missing_ok=True)


def rule_on_disk(path: str) -> bool | None:
    """Whether a rule file is on disk, asked so that the answer can be trusted.

    Debian's polkitd makes ``/etc/polkit-1/rules.d`` root:polkitd 0750, so the
    frame's own user cannot look inside it at all.  ``os.path.exists`` then
    says False for a rule that is there, and doctor reported "polkit rule
    missing" on every frame however often setup wrote it (issue #7).  When the
    folder is closed, root is asked instead -- with ``sudo -n``, so never a
    password prompt.  None means nobody could tell.
    """
    try:
        os.stat(path)
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except PermissionError:
        pass
    command = ["sh", "-c", 'if [ -e "$1" ]; then echo present; else echo absent; fi',
               "sh", path]
    if os.geteuid() != 0:
        command = ["sudo", "-n", *command]
    try:
        answer = subprocess.run(command, capture_output=True, text=True,
                                timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return {"present": True, "absent": False}.get(answer)


def missing_groups(user: str) -> list[str]:
    try:
        member_of = {g.gr_name for g in grp.getgrall() if user in g.gr_mem}
        member_of.add(grp.getgrgid(pwd.getpwnam(user).pw_gid).gr_name)
    except KeyError:
        return []
    return [g for g in ("video", "render", "input") if g not in member_of]


# --------------------------------------------------------------------------
# Steps
# --------------------------------------------------------------------------

def check_hardware() -> bool:
    """Report what the frame will be running on, and warn about known limits."""
    step("This machine")
    model = pi_model()
    release = os_release()
    say(f"   {model or 'unknown hardware'}")
    say(f"   {release.get('PRETTY_NAME', 'unknown OS')}   ·   python {sys.version.split()[0]}")

    ok = True
    if model:
        lowered = model.lower()
        if any(x in lowered for x in ("raspberry pi 2", "raspberry pi 3", "zero")):
            say(f"{YELLOW}   ! picframe3 does not run on this model.{RESET}")
            note("It renders with OpenGL ES 3, which the Raspberry Pi 4, 400 and 5 "
                 "provide through Mesa's v3d driver. This board has VideoCore IV, "
                 "which stops at ES 2.0. Setup will finish and your settings will "
                 "be saved, but the frame will not start until it is on a Pi 4 "
                 "or newer.")
            ok = False

    from .gfx import drm

    try:
        outputs = list(drm.list_outputs())
    except Exception as exc:
        outputs = []
        say(f"{YELLOW}   ! Could not read the display: {exc}{RESET}")
    if outputs:
        for card, out in outputs:
            say(f"   {GREEN}✓{RESET} {out.name} {out.width}×{out.height}"
                f"@{out.mode.refresh_hz:.0f}Hz on {card}")
    else:
        say(f"{YELLOW}   ! No connected display found.{RESET}")
        note("Check the HDMI cable — on a Pi 4/5 use the socket nearest the USB-C "
             "power connector — and switch the screen on before the Pi. You can "
             "carry on with the setup and fix this afterwards.")
    return ok


def choose_pictures(config: Config) -> None:
    step("Where your pictures are")
    default = config.library.picture_folders[0] if config.library.picture_folders else "~/Pictures"
    folder = ask("   Picture folder", default)
    path = Path(folder).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    config.library.picture_folders = [str(folder)]

    count = 0
    for _root, _dirs, files in os.walk(path):
        count += len(files)
        if count > 5000:
            break
    say(f"   {GREEN}✓{RESET} {path} ({count or 'no'} files so far)")
    if count == 0:
        note("Empty for now — the frame shows a placeholder until you add some, "
             "and picks up new files within seconds without a restart.")


#: What each answer to the step-3 question means: (Syncthing, file share).
COPYING_CHOICES = {
    "1": (True, False), "syncthing": (True, False), "s": (True, False),
    "2": (False, True), "share": (False, True), "samba": (False, True),
    "3": (True, True), "both": (True, True), "b": (True, True),
    "4": (False, False), "neither": (False, False), "none": (False, False),
    "n": (False, False),
}


def copying_choice(answer: str) -> tuple[bool, bool]:
    """``"3"`` -> ``(True, True)``.  Anything unrecognised means Syncthing.

    A wizard must not loop on a typo at the one question that decides how
    photographs get onto the frame; an unrecognised answer takes the default,
    and the summary at the end says what was actually set up.
    """
    return COPYING_CHOICES.get(str(answer or "").strip().lower(), (True, False))


def samba_configured() -> bool:
    """Whether setup has already written its share into smb.conf."""
    try:
        return SAMBA_BEGIN in Path(SAMBA_CONF).read_text(encoding="utf-8")
    except OSError:
        return False


def _copying_default(config: Config) -> str:
    """The answer that keeps things as they are, ``"1"`` on a fresh frame."""
    sync, share = config.sync.enabled, samba_configured()
    if sync and share:
        return "3"
    if share:
        return "2"
    if sync or not os.path.exists(config.source_path or ""):
        return "1"
    return "4"


def setup_copying(config: Config, user: str) -> tuple[bool, bool]:
    """Step 3: how photographs get onto the frame.  Both ways are offered."""
    step("Getting photographs onto the frame")
    note("Two ways, and you can have both. Syncthing keeps a folder on your "
         "phone, your Mac or a NAS in step with the frame by itself \u2014 a "
         "photograph taken this afternoon is on the wall this afternoon, from "
         "anywhere. A Windows/macOS file share makes the frame appear in "
         "Finder or Explorer, so you can drag photographs onto it while you "
         "are on the same network.")
    say("")
    say("     1  Syncthing \u2014 photographs arrive by themselves")
    say("     2  A file share \u2014 drag photographs onto the frame")
    say("     3  Both")
    say("     4  Neither; I will copy the files on myself")
    say("")
    want_sync, want_share = copying_choice(ask("   Which", _copying_default(config)))
    synced = setup_syncthing(config, user) if want_sync else False
    shared = setup_samba(config, user) if want_share else False
    return synced, shared


def setup_syncthing(config: Config, user: str) -> bool:
    """Install Syncthing, point it at the picture folder, and say how to pair.

    Everything root-shaped goes through the same two units the settings page
    uses, rather than a second implementation here that only the wizard would
    ever exercise: if it works now, it works from the page later.
    """
    say("")
    note("Syncthing pairs with your phone, Mac, PC or NAS once and then keeps "
         "a folder in step in both directions. Nothing goes through anybody "
         "else\u2019s server \u2014 the devices talk to each other.")

    two_way = confirm("   Should photographs travel both ways?", default=True)
    config.sync.folder_type = "sendreceive" if two_way else "receiveonly"
    if two_way:
        note("Both ways means a photograph you Remove on the frame is also "
             "removed from the phone that sent it. Syncthing keeps its own "
             "copy of anything deleted for 30 days, and the frame\u2019s Removed "
             "tab keeps its own \u2014 so it is recoverable, twice over. Pick "
             "\u201cno\u201d above if you would rather the frame never sent "
             "anything back.")
    return switch_on_syncthing(config, user)


def switch_on_syncthing(config: Config, user: str) -> bool:
    """The part without a question: also what a restored frame goes through."""
    from . import sync as sync_module

    install_sync_support(user)

    if shutil.which("syncthing") is None:
        say("   Installing Syncthing \u2014 a minute or two\u2026")
    unit = f"picframe3-syncthing-on@{user}.service"
    result = run_root(["systemctl", "start", unit])
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        say(f"{YELLOW}   ! Could not switch Syncthing on: "
            f"{detail[-1][:160] if detail else 'systemd refused'}{RESET}")
        note("The frame itself is unaffected. You can try again from the "
             "settings page, under \u201cGetting photographs onto the frame\u201d.")
        return False

    config.sync.enabled = True
    try:
        client = sync_module.wait_for_api()
        sync_module.ensure_gui(config, client)
        sync_module.ensure_folder(config, client)
        state = sync_module.status(config)
    except sync_module.SyncError as exc:
        say(f"{YELLOW}   ! Syncthing is installed but did not answer: {exc}{RESET}")
        return True

    host = socket.gethostname()
    folder = sync_module.folder_path(config)
    say(f"   {GREEN}\u2713{RESET} Syncthing is keeping {folder} in step")
    say(f"       Its own page   http://{host}.local:{config.sync.gui_port}/")
    if state.get("device_id"):
        say(f"       This frame is  {state['device_id']}")
    note("To pair: open Syncthing on your phone or Mac, add this frame by the "
         "id above, and accept the folder when the frame offers it \u2014 or "
         "paste your phone\u2019s id into the frame\u2019s settings page, under "
         "\u201cGetting photographs onto the frame\u201d.")
    return True


def setup_samba(config: Config, user: str) -> bool:
    """Optional: share the picture folder so photos can be dropped over the network."""
    say("")
    note("A Windows/macOS file share makes the frame appear in Finder or "
         "Explorer so you can drag photographs straight onto it.")

    if shutil.which("smbd") is None:
        say("   Installing Samba…")
        result = run_root(["apt-get", "install", "-y", "-q", "samba", "samba-common-bin"])
        if result.returncode != 0:
            say(f"{YELLOW}   ! Could not install Samba: {result.stderr.strip()[:200]}{RESET}")
            return False

    share_name = ask("   Share name", "Pictures")
    folder = str(Path(config.library.picture_folders[0]).expanduser())

    note("An open share needs no password: the frame appears in Finder and you "
         "drag photographs onto it. Anyone on your network can then add, change "
         "or delete them — which is usually what you want at home, and not what "
         "you want on a shared or office network.")
    open_share = confirm("   Open share, no password?", default=True)

    # The folder must exist and belong to the user Samba acts as.
    run_root(["mkdir", "-p", folder])
    run_root(["chown", "-R", f"{user}:{user}", folder])
    run_root(["chmod", "775", folder])

    block = share_config(share_name, folder, user, open_share=open_share)

    try:
        existing = Path(SAMBA_CONF).read_text(encoding="utf-8")
    except OSError:
        existing = ""
    if SAMBA_BEGIN in existing:
        head, _, rest = existing.partition(SAMBA_BEGIN)
        _, _, tail = rest.partition(SAMBA_END)
        merged = head + block + tail.lstrip("\n")
    else:
        merged = existing.rstrip() + "\n\n" + block

    if not write_as_root(merged, SAMBA_CONF):
        say(f"{YELLOW}   ! Could not write {SAMBA_CONF}{RESET}")
        return False

    if not open_share:
        say(f"   Set a password for the share (user “{user}”). It is separate "
            f"from the login password.")
        while True:
            password = ask("   Share password", secret=True)
            again = ask("   Again", secret=True)
            if password and password == again:
                break
            say("   They did not match; try again.")
        run_root(["smbpasswd", "-a", "-s", user], input_text=f"{password}\n{password}\n")
        run_root(["smbpasswd", "-e", user])
        accounts = run_root(["pdbedit", "-L"]).stdout or ""
        if user not in accounts:
            say(f"{YELLOW}   ! The Samba account for {user} was not created; "
                f"run 'sudo smbpasswd -a {user}' by hand.{RESET}")

    # Ask Samba's own parser rather than hoping: a share nobody can write to
    # looks identical to a working one until you drag a file onto it.
    check = run_root(["testparm", "-s"])
    if check.returncode != 0:
        detail = (check.stderr or check.stdout).strip().splitlines()
        say(f"{YELLOW}   ! Samba rejected the configuration:{RESET}")
        say("     " + (detail[-1][:160] if detail else "see testparm"))
        return False

    run_root(["systemctl", "enable", "smbd"])
    run_root(["systemctl", "restart", "smbd"])
    advertise_share()

    host = socket.gethostname()
    say(f"   {GREEN}✓{RESET} Share ready:")
    say(f"       macOS    smb://{host}.local/{share_name}")
    say(f"       Windows  \\\\{host}\\{share_name}")
    if open_share:
        note("No password: connect as Guest and drag photographs straight in. "
             "If Finder still says read-only, eject the share and reconnect — "
             "it caches the old session.")
    else:
        note(f"Sign in as “{user}” with the password you just set.")
    return True


def share_config(share_name: str, folder: str, user: str, *,
                 open_share: bool) -> str:
    """The smb.conf block for the picture share.

    Two shapes, and the difference is the whole bug report:

    *open* -- `guest only` skips authentication and `force user` makes every
    write land as the frame's own user. No password, anyone on the network can
    drop photographs in.

    *private* -- guest must be switched **off**, not merely unused. Left on,
    Debian's `map to guest = bad user` turns an anonymous connection into the
    `nobody` account without ever prompting, so macOS quietly connects as Guest
    and the share opens read-only with nothing to explain why.
    """
    if open_share:
        access = [
            "   read only = no",
            "   guest ok = yes",
            "   guest only = yes",
            f"   force user = {user}",
            f"   force group = {user}",
        ]
        guest_policy = "   map to guest = bad user"
    else:
        access = [
            "   read only = no",
            "   guest ok = no",
            f"   valid users = {user}",
            f"   force user = {user}",
            f"   force group = {user}",
        ]
        guest_policy = "   map to guest = never"

    lines = [
        SAMBA_BEGIN,
        "[global]",
        guest_policy,
        "   server min protocol = SMB2",
        "",
        # Debian ships a `[homes]` section, and its `browseable` flag does not
        # mean what it looks like it means: the automatic per-user home share
        # inherits `browseable` from **[global]**, not from `[homes]`, so the
        # distro's `browseable = no` hides the `[homes]` entry itself while
        # leaving the generated one visible.  Connect from a Mac as Guest --
        # which `map to guest = bad user` turns into the `nobody` account --
        # and Finder lists a share called "nobody" beside the pictures,
        # pointing at nobody's home directory, `/nonexistent`.  It cannot be
        # opened, it was never ours to offer, and on a picture frame there are
        # no home directories worth sharing.  Re-declaring the section merges
        # into the existing one, so this switches it off without editing a
        # line another package wrote -- and `picframe3 remove`, which lifts
        # this block back out, restores the distro's behaviour exactly.
        "[homes]",
        "   available = no",
        "",
        f"[{share_name}]",
        "   comment = picframe3 pictures",
        f"   path = {folder}",
        "   browseable = yes",
        *access,
        "   create mask = 0664",
        "   force create mode = 0664",
        "   directory mask = 0775",
        "   force directory mode = 0775",
        # macOS has to put a file's Finder metadata and resource fork
        # somewhere.  Left to itself over SMB it writes them *beside* the
        # photograph as `._DSC1234.jpg` -- one per file, in every folder, and
        # they come back every time Finder so much as looks at the share.
        # These six lines send them into real extended attributes instead,
        # which is what `vfs objects = catia fruit streams_xattr` is for:
        # `fruit` is the Apple compatibility layer, `streams_xattr` gives it
        # somewhere to write, and `catia` maps the characters Samba would
        # otherwise refuse.  The order of the three matters.
        "   vfs objects = catia fruit streams_xattr",
        "   fruit:metadata = stream",
        "   fruit:resource = xattr",
        "   fruit:posix_rename = yes",
        "   fruit:delete_empty_adfiles = yes",
        # Not vetoed: a `._` file that arrives from somewhere else -- a USB
        # copy, an old backup -- should be visible rather than un-writable,
        # and the scanner skips dot-files anyway.
        "   fruit:veto_appledouble = no",
        "   veto files = /.DS_Store/.Spotlight-V100/.TemporaryItems/.Trashes/",
        "   delete veto files = yes",
        SAMBA_END,
        "",
    ]
    return "\n".join(lines)


def advertise_share() -> bool:
    """Announce the share over mDNS so it appears in Finder's sidebar.

    Samba on Debian serves SMB but does not advertise it over Bonjour, and
    macOS populates its Network list from mDNS.  Without this the share works
    perfectly and is completely invisible — you have to know to type the
    address.  The ``_device-info`` record only picks the icon Finder draws.
    """
    if shutil.which("avahi-daemon") is None:
        result = run_root(["apt-get", "install", "-y", "-q", "avahi-daemon"])
        if result.returncode != 0:
            say(f"{YELLOW}   ! Could not install avahi-daemon; the share will work "
                f"but will not appear by itself in Finder.{RESET}")
            return False

    service = textwrap.dedent("""\
        <?xml version="1.0" standalone='no'?>
        <!DOCTYPE service-group SYSTEM "avahi-service.dtd">
        <service-group>
          <name replace-wildcards="yes">%h</name>
          <service>
            <type>_smb._tcp</type>
            <port>445</port>
          </service>
          <service>
            <type>_device-info._tcp</type>
            <port>0</port>
            <txt-record>model=RackMac</txt-record>
          </service>
        </service-group>
        """)
    if not write_as_root(service, "/etc/avahi/services/picframe3.service"):
        say(f"{YELLOW}   ! Could not write the mDNS announcement.{RESET}")
        return False
    run_root(["systemctl", "enable", "avahi-daemon"])
    run_root(["systemctl", "restart", "avahi-daemon"])
    say(f"   {GREEN}✓{RESET} announced on the network — it will show up in Finder")
    return True


def setup_web(config: Config) -> None:
    step("Controlling the frame from your phone")
    config.http.enabled = confirm("   Enable the web interface?", default=True)
    if not config.http.enabled:
        return
    port = ask("   Port", str(config.http.port))
    try:
        config.http.port = int(port)
    except ValueError:
        pass
    if confirm("   Require a username and password for it?",
               default=bool(config.http.auth_user)):
        config.http.auth_user = ask("   Username", config.http.auth_user or "frame")
        if not (config.http.auth_password
                and confirm("   Keep the current password?", default=True)):
            config.http.auth_password = ask("   Password", secret=True)
    else:
        config.http.auth_user = config.http.auth_password = ""
    say(f"   {GREEN}✓{RESET} http://{socket.gethostname()}.local:{config.http.port}/")


def setup_mqtt(config: Config) -> None:
    step("Home Assistant")
    note("If you run Home Assistant, the frame can appear there automatically as a "
         "light, a pause switch, buttons and sensors — no YAML on that side.")
    config.mqtt.enabled = confirm("   Connect to an MQTT broker?",
                                  default=config.mqtt.enabled)
    if not config.mqtt.enabled:
        return
    config.mqtt.host = ask("   Broker host", config.mqtt.host or "homeassistant.local")
    config.mqtt.port = int(ask("   Port", str(config.mqtt.port)) or config.mqtt.port)
    config.mqtt.username = ask("   Username", config.mqtt.username)
    if config.mqtt.username and not (
            config.mqtt.password
            and confirm("   Keep the current password?", default=True)):
        config.mqtt.password = ask("   Password", secret=True)
    config.mqtt.device_name = ask("   Name to show in Home Assistant",
                                  config.mqtt.device_name or "Picture Frame")


def setup_look(config: Config) -> None:
    step("How it should look")
    seconds = ask("   Seconds per picture", str(int(config.slideshow.interval)))
    try:
        config.slideshow.interval = float(seconds)
    except ValueError:
        pass

    from .gfx import transitions

    say(f"   Transitions: {', '.join(transitions.names())}")
    config.slideshow.transition = ask("   Transition (or 'random')",
                                      config.slideshow.transition)
    if confirm("   Frame portrait photos in a mat instead of cropping them?",
               default=config.viewer.fit != "cover"):
        if config.viewer.fit == "cover":
            config.viewer.fit = "auto"
    else:
        config.viewer.fit = "cover"
    config.slideshow.kenburns = confirm("   Slow pan and zoom (Ken Burns)?",
                                        default=config.slideshow.kenburns)
    config.viewer.show_clock = confirm("   Show a clock?",
                                       default=config.viewer.show_clock)

    fresh = not os.path.exists(config.source_path or "")
    off, on = night_off(config.power.schedule)
    if confirm("   Turn the screen off overnight?",
               default=fresh or bool(config.power.schedule)):
        off = ask("   Off from", off)
        on = ask("   Back on at", on)
        config.power.schedule = {"all": [f"{off}-{on}"]}
    else:
        config.power.schedule = {}


def night_off(schedule: dict) -> tuple[str, str]:
    """The first ``"23:00-07:00"`` range in a schedule, as ``("23:00", "07:00")``."""
    for ranges in (schedule or {}).values():
        for text in ranges if isinstance(ranges, list) else [ranges]:
            start, sep, end = str(text).partition("-")
            if sep and start.strip() and end.strip():
                return start.strip(), end.strip()
    return "23:00", "07:00"


def date_language_choices(config: Config,
                          built: list[str] | None = None) -> list[tuple[str, str]]:
    """``[(locale, label), …]`` for the date-language question.

    The same list as the settings page, except that a language that is not
    built yet is not a dead end here: setup builds it straight afterwards.
    """
    from . import locales

    items = locales.options(config.viewer.locale, config.viewer.date_format, built)
    out = []
    for item in items:
        label = item["label"]
        if "not built yet" in label:
            label = label.split(" — not built yet", 1)[0] + " — will be installed"
        out.append((item["name"], label))
    return out


def date_language_answer(answer: str, choices: list[tuple[str, str]],
                         current: str) -> str | None:
    """A number from the list, a locale such as ``sv_SE``, or Return for no change.

    ``None`` means the answer was neither, so the question is asked again.
    """
    from . import locales

    answer = (answer or "").strip()
    if not answer:
        return current
    if answer.isdigit():
        index = int(answer) - 1
        return choices[index][0] if 0 <= index < len(choices) else None
    if answer.lower() in ("system", "default", "none", "-"):
        return ""
    if locales._NAME.match(answer.replace("-", "_")):
        return locales.canonical(answer)
    return None


def setup_dates(config: Config) -> None:
    step("Date and time language")
    note("The language month and day names are written in, in the caption and "
         "the clock. The frame's own messages and this setup stay in English.")
    choices = date_language_choices(config)
    current = (config.viewer.locale or "").strip()
    from . import locales

    default = "1"
    say("")
    for index, (name, label) in enumerate(choices, 1):
        here = (name == current) or (current and name
                                     and locales.key(name) == locales.key(current))
        if here or (not current and not name):
            default = str(index)
        say(f"    {index:>2}  {label}{'   ← now' if here and current else ''}")
    say("")
    note("Another language: type its code, for example sv_SE or pl_PL.")
    while True:
        chosen = date_language_answer(ask("   Which", default), choices, current)
        if chosen is not None:
            break
        say("   Type a number from the list, or a code like sv_SE.")
    config.viewer.locale = chosen
    say(f"   {GREEN}✓{RESET} {locales.label(chosen) if chosen else 'system default'}")


def setup_geo(config: Config) -> None:
    step("Place names")
    note("Photographs with GPS coordinates can show where they were taken. The "
         "lookup uses OpenStreetMap, whose terms ask for a contact address so "
         "they can get in touch if something misbehaves. Nothing but the "
         "coordinates is sent.")
    if not confirm("   Turn place names on?", default=config.geo.enabled):
        config.geo.enabled = False
        return
    config.geo.enabled = True
    config.geo.contact = ask("   Your email address", config.geo.contact)
    if not config.geo.contact:
        config.geo.enabled = False
        say(f"{YELLOW}   Skipped — an address is required.{RESET}")


def install_service(user: str, venv_bin: Path | None) -> bool:
    step("Starting automatically")
    if shutil.which("systemctl") is None:
        say(f"{YELLOW}   ! systemd not found; start the frame with 'picframe3 run'.{RESET}")
        return False
    if not confirm("   Start the frame automatically when the Pi powers on?", default=True):
        return False

    if not write_service_unit(user, venv_bin):
        return False
    name = SERVICE_NAME.format(user=user)
    if run_root(["systemctl", "enable", name]).returncode != 0:
        say(f"{YELLOW}   ! Could not enable {name}{RESET}")
        return False
    say(f"   {GREEN}✓{RESET} {name} enabled")
    note("No console autologin and no desktop session are involved: the frame "
         "takes the screen directly, so it starts before anyone logs in.")
    install_udev_rules()
    install_usb_rule(user)
    install_network_rule(user)
    install_power_rule(user)
    install_system_tuning()
    install_sync_support(user)
    install_update_support(user)
    return True


def write_service_unit(user: str, venv_bin: Path | None) -> bool:
    """Write /etc/systemd/system/picframe3@.service and reload systemd."""
    if not write_as_root(_service_unit(user, venv_bin), SERVICE_UNIT):
        say(f"{YELLOW}   ! Could not write {SERVICE_UNIT}{RESET}")
        return False
    run_root(["systemctl", "daemon-reload"])
    return True


def install_udev_rules() -> bool:
    """Make the keyboard, the touchscreen and the screen readable by the frame.

    Raspberry Pi OS Lite runs no seat manager for a service nobody logged into,
    so the ``uaccess`` rules that hand a desktop user their own input devices
    never fire here: ``/dev/input/event*`` stays root-owned at 0600, and being
    in the ``input`` group buys exactly nothing.  This rule is what makes the
    group membership mean something.

    It shipped in ``packaging/`` from the start and was never installed by
    anything, so the only hint anyone got was ``picframe3 doctor`` asking
    whether the user was in the ``input`` group -- which they always were.
    """
    if not os.path.isdir("/etc/udev/rules.d"):
        return False                       # no udev here; nothing to install
    if not write_as_root(packaged("99-picframe3.rules"), UDEV_RULE):
        say(f"{YELLOW}   ! Could not write {UDEV_RULE}; the keyboard and "
            f"touchscreen may stay unreadable.{RESET}")
        return False
    run_root(["udevadm", "control", "--reload"])
    # --reload only affects devices that appear from now on.  Re-triggering
    # applies the rule to the keyboard that is already plugged in, so this
    # works without a reboot.
    run_root(["udevadm", "trigger", "--subsystem-match=input",
              "--subsystem-match=drm"])
    say(f"   {GREEN}✓{RESET} keyboard, touchscreen and screen readable by the frame")
    return True


def _usb_rule(user: str) -> str:
    """The USB stick rule from ``packaging/``, with this frame's user in it."""
    return _rule_for(user, "70-picframe3-usb.rules")


def install_usb_rule(user: str) -> bool:
    """Let the Pi mount a USB stick by itself, at /media/usb (issue #4).

    Installed whatever ``library.usb_stick`` says, so that switching the
    setting on later needs nothing but the settings page.  A stick already in
    is mounted at once rather than at the next plug-in: the trigger is
    limited to exFAT and FAT32 partitions, and the rule itself takes only
    those below a USB device.  Not ``ID_BUS=usb``: a stick with a SATA-type
    controller reports ``ID_BUS=ata`` (issue #4).
    """
    if not os.path.isdir("/etc/udev/rules.d"):
        return False
    if not write_as_root(_usb_rule(user), USB_RULE):
        say(f"{YELLOW}   ! Could not write {USB_RULE}; a USB stick will have "
            f"to be mounted by hand.{RESET}")
        return False
    run_root(["udevadm", "control", "--reload"])
    run_root(["udevadm", "trigger", "--action=add", "--subsystem-match=block",
              "--property-match=ID_FS_TYPE=exfat", "--property-match=ID_FS_TYPE=vfat"])
    say(f"   {GREEN}✓{RESET} a USB stick is mounted at /media/usb when plugged in")
    return True


def install_date_languages(config: Config) -> bool:
    """Build the languages the frame can write its dates in.

    ``viewer.locale`` only works for a locale the system has generated, and a
    fresh Raspberry Pi OS Lite generates one.  This switches on the configured
    language (and any in ``PICFRAME_LOCALES``) in /etc/locale.gen and runs
    ``locale-gen`` -- without a question, nothing the owner did not ask for,
    and only when something is actually missing, so an update that changes
    nothing costs nothing.

    The system's own language is left alone: ``LANG`` and /etc/default/locale
    are not touched, so the installer, apt and SSH stay in English.  A failure
    is a note rather than an error -- the frame runs, in English.
    """
    from . import locales

    names = locales.wanted(config.viewer.locale,
                           os.environ.get(locales.ENV_EXTRA, ""))
    if not names:
        return True                        # no language asked for; nothing to build

    locale_gen = Path(locales.LOCALE_GEN)
    sbin_path = os.pathsep.join([os.environ.get("PATH", ""), "/usr/sbin", "/sbin"])
    if not locale_gen.exists() or shutil.which("locale-gen", path=sbin_path) is None:
        say(f"{YELLOW}   ! No locale-gen here (the 'locales' package), so dates "
            f"stay in the system's language.{RESET}")
        return False

    try:
        current = locale_gen.read_text(encoding="utf-8")
    except OSError as exc:
        say(f"{YELLOW}   ! Could not read {locale_gen}: {exc}{RESET}")
        return False
    try:
        supported = Path(locales.SUPPORTED).read_text(encoding="utf-8")
    except OSError:
        supported = ""

    plan = locales.plan(current, supported, names)
    for name in plan.unknown:
        say(f"{YELLOW}   ! {name} is not a language this system can build; "
            f"skipped{RESET}")

    built = locales.available()
    missing = [n for n in plan.ready if not locales.is_built(n, built)]
    if plan.changed and not write_as_root(plan.text, str(locale_gen)):
        say(f"{YELLOW}   ! Could not write {locale_gen}; dates stay in the "
            f"system's language.{RESET}")
        return False
    if missing:
        say(f"   building {len(missing)} date language"
            f"{'' if len(missing) == 1 else 's'} — a few seconds each on a Pi…")
        result = run_root(["locale-gen"])
        if result.returncode != 0:
            say(f"{YELLOW}   ! locale-gen failed: "
                f"{(result.stderr or result.stdout).strip()[:160]}{RESET}")
            return False
        built = locales.available()

    ready = [n for n in plan.ready if locales.is_built(n, built)]
    if ready:
        noun = "date language" if len(ready) == 1 else "date languages"
        say(f"   {GREEN}✓{RESET} {noun}  {', '.join(locales.short(n) for n in ready)}")
    wanted_here = (config.viewer.locale or "").strip()
    if wanted_here and not locales.is_built(wanted_here, built):
        say(f"{YELLOW}   ! {wanted_here} is still not available, so dates stay "
            f"in English.{RESET}")
        return False
    return True


def install_network_rule(user: str) -> bool:
    """Let the frame reconnect its own Wi-Fi, and nothing else.

    The watchdog can always *see* that the network is gone; mending it needs
    permission.  The unit runs with NoNewPrivileges=yes, so sudo is not an
    option even if it were a good one -- polkit is, and a rule can be narrow in
    a way that sudo cannot: this user, NetworkManager's own device control, and
    restarting the one unit.  Without the rule the frame still watches and
    still reports; only the repair goes missing, which is why a failure here is
    a note rather than an error.
    """
    if shutil.which("pkaction") is None and not os.path.isdir("/etc/polkit-1"):
        say(f"{YELLOW}   ! polkit is not installed, so the frame cannot mend its own Wi-Fi. "
            f"Install it with:  sudo apt install polkitd{RESET}")
        return False
    ok = write_as_root(_network_rule(user), POLKIT_RULE)
    if ok:
        say(f"   {GREEN}✓{RESET} may reconnect its own Wi-Fi when it drops")
    else:
        say(f"{YELLOW}   ! Could not write {POLKIT_RULE}; the frame will report "
            f"network outages but not mend them.{RESET}")
    return ok


def install_power_rule(user: str) -> bool:
    """Let the frame power the Pi off or restart it, and nothing else.

    The Shutdown button -- in the web interface and in Home Assistant -- asks
    systemd for a power-off, which wants root, and the network watchdog's last
    resort asks for a restart.  Same reasoning as the network rule, and an even
    narrower grant: this user, logind's power-off and reboot actions, no
    suspend.  A failure here is a note rather than an error, because the frame
    is perfectly usable without the button working.
    """
    if shutil.which("pkaction") is None and not os.path.isdir("/etc/polkit-1"):
        say(f"{YELLOW}   ! polkit is not installed, so the frame cannot power the Pi off. "
            f"Install it with:  sudo apt install polkitd{RESET}")
        return False
    ok = write_as_root(_rule_for(user, "55-picframe3-power.rules"),
                       POWER_POLKIT_RULE)
    if ok:
        say(f"   {GREEN}✓{RESET} may power the Pi off or restart it when asked to")
    else:
        say(f"{YELLOW}   ! Could not write {POWER_POLKIT_RULE}; the Shutdown "
            f"button will report that it could not power the Pi off.{RESET}")
    return ok


#: Where the two files go, and what says there is anything to put them in.
#: Module constants so that a test can point them at a temporary folder.
NM_CONF_DIR = "/etc/NetworkManager/conf.d"
SYSTEMD_RUN = "/run/systemd/system"
NET_CLASS = "/sys/class/net"


def _wireless_interfaces() -> list[str]:
    try:
        return sorted(name for name in os.listdir(NET_CLASS)
                      if os.path.isdir(f"{NET_CLASS}/{name}/wireless"))
    except OSError:
        return []


def _file_has(path: str, text: str) -> bool:
    try:
        return Path(path).read_text(encoding="utf-8") == text
    except OSError:
        return False


def install_system_tuning() -> None:
    """Keep the Wi-Fi radio awake, and keep the journal across a restart.

    Two small files, for the two things that made an outage impossible to
    explain afterwards: the radio dozing between beacons until the link drops
    without a word, and a journal that lives in memory and is gone with the
    power.  Written only when they are not already there, so running setup to
    change something else does not ask for a sudo password for nothing, and a
    failure is a note: the frame works without either.
    """
    if os.path.isdir(NM_CONF_DIR):
        text = packaged("zz-picframe3-wifi-powersave.conf")
        if not _file_has(WIFI_POWERSAVE_CONF, text):
            if write_as_root(text, WIFI_POWERSAVE_CONF):
                run_root(["systemctl", "reload", "NetworkManager"])
                # NetworkManager applies the setting when a connection comes
                # up, and this one is already up: ask the radio directly, so
                # it does not wait for the next restart.
                for name in _wireless_interfaces():
                    run_root(["iw", "dev", name, "set", "power_save", "off"])
                say(f"   {GREEN}✓{RESET} Wi-Fi power saving off, so the link does not drop")
            else:
                say(f"{YELLOW}   ! Could not write {WIFI_POWERSAVE_CONF}; the Wi-Fi "
                    f"may doze and drop.{RESET}")
    if os.path.isdir(SYSTEMD_RUN):
        text = packaged("picframe3-journal.conf")
        if not _file_has(JOURNAL_CONF, text):
            if write_as_root(text, JOURNAL_CONF):
                run_root(["systemctl", "restart", "systemd-journald"])
                say(f"   {GREEN}✓{RESET} the journal is kept across restarts (at most 64 MB)")
            else:
                say(f"{YELLOW}   ! Could not write {JOURNAL_CONF}; the journal will "
                    f"be lost at the next restart.{RESET}")


def restore_missing_rules(user: str) -> None:
    """Write whichever of the two permission rules is not on disk yet.

    Quiet when both are there, so running `picframe3 setup` to change the
    interval does not ask for a sudo password for nothing.  A rule nobody
    could see is written again: that costs one sudo, a missing rule costs the
    Shutdown button.
    """
    if rule_on_disk(POLKIT_RULE) is not True:
        install_network_rule(user)
    if rule_on_disk(POWER_POLKIT_RULE) is not True:
        install_power_rule(user)


def _network_rule(user: str) -> str:
    """The polkit rule from ``packaging/``, with this frame's user in it."""
    return _rule_for(user, "50-picframe3-network.rules")


def _rule_for(user: str, name: str) -> str:
    """One of the polkit rules from ``packaging/``, with the user filled in.

    The comment lines are left alone on purpose: they explain what ``@USER@``
    means, and a blanket replace would rewrite the explanation into an example
    that no longer explains anything.
    """
    from .system_files import with_user

    return with_user(packaged(name), user)


def install_sync_support(user: str) -> bool:
    """Install what Syncthing needs to be switchable from the settings page.

    Three fixed files and nothing else: a helper script that only knows "on"
    and "off", the two oneshot units that run it as root, and a polkit rule
    naming exactly those two units and Syncthing's own service for this one
    user.  Together they are what lets an open-on-the-LAN settings page offer
    "install Syncthing" without the frame ever being able to run anything else
    as root.

    Installed by every setup run, interactive or not, so an existing frame
    picks them up on its next update rather than only new installs.
    """
    ok = True
    if not write_as_root(packaged("syncthing-helper.sh"), SYNC_HELPER, mode="0755"):
        say(f"{YELLOW}   ! Could not write {SYNC_HELPER}{RESET}")
        ok = False
    for name, destination in (
        ("picframe3-syncthing-on@.service", SYNC_ON_UNIT),
        ("picframe3-syncthing-off@.service", SYNC_OFF_UNIT),
    ):
        if not write_as_root(packaged(name), destination):
            say(f"{YELLOW}   ! Could not write {destination}{RESET}")
            ok = False
    if shutil.which("systemctl"):
        run_root(["systemctl", "daemon-reload"])
    # Never the rule without the units it names (see 60-picframe3-syncthing.rules).
    if not ok:
        return False
    if os.path.isdir("/etc/polkit-1") or shutil.which("pkaction"):
        if not write_as_root(_rule_for(user, "60-picframe3-syncthing.rules"),
                             SYNC_POLKIT_RULE):
            say(f"{YELLOW}   ! Could not write {SYNC_POLKIT_RULE}; Syncthing "
                f"will have to be switched on from a terminal.{RESET}")
            ok = False
    return ok


def install_update_support(user: str) -> bool:
    """Install what the Update button on the settings page needs.

    Three fixed files, the same shape as the Syncthing switch: the helper that
    runs the installer with a safety net around it, the oneshot unit that runs
    the helper as this user outside the frame's own service, and a polkit rule
    that lets this user start exactly that unit.  Installed by every setup run
    -- and the update path runs setup -- so a frame gets the button working
    with its first update after this was added.  A failure is a note: the
    frame still says when there is an update, and how to run it over SSH.
    """
    ok = True
    if not write_as_root(packaged("update-helper.sh"), UPDATE_HELPER, mode="0755"):
        say(f"{YELLOW}   ! Could not write {UPDATE_HELPER}{RESET}")
        ok = False
    if not write_as_root(packaged("picframe3-update@.service"), UPDATE_UNIT):
        say(f"{YELLOW}   ! Could not write {UPDATE_UNIT}{RESET}")
        ok = False
    if shutil.which("systemctl"):
        run_root(["systemctl", "daemon-reload"])
    # Never the rule without the unit: a rule naming a unit that has no file
    # of its own would let the frame's user create a transient unit of that
    # name, with a command of its choosing, as root.
    if not ok:
        say(f"{YELLOW}   ! Updates will have to be run over SSH.{RESET}")
        return False
    if os.path.isdir("/etc/polkit-1") or shutil.which("pkaction"):
        if not write_as_root(_rule_for(user, "65-picframe3-update.rules"),
                             UPDATE_POLKIT_RULE):
            say(f"{YELLOW}   ! Could not write {UPDATE_POLKIT_RULE}; updates "
                f"will have to be run over SSH.{RESET}")
            ok = False
    return ok


def _service_unit(user: str, venv_bin: Path | None) -> str:
    """The unit from ``packaging/picframe3.service``, pointed at this install.

    Only the executable is substituted.  Everything else -- ``WorkingDirectory``
    (``~``, systemd's own shorthand for the home of ``User=``, so a home
    outside /home works), the ordering, the restart policy -- is whatever that
    file says, which is the point of reading it rather than repeating it.
    """
    executable = str((venv_bin / "picframe3") if venv_bin else Path(sys.argv[0]).resolve())
    if not os.path.exists(executable):
        executable = shutil.which("picframe3") or executable
    # Only the ExecStart line, not the whole file: the comments above it name
    # the placeholder, and a blanket replace would rewrite those too and leave
    # an explanation that no longer explains anything.
    from .system_files import with_exec

    return with_exec(packaged("picframe3.service"), executable)


#: Kernel parameters a picture frame wants: never blank the console, no
#: raspberry logos, no blinking cursor, and no boot messages -- all four are
#: things that otherwise appear over the picture.
CMDLINE_WANTED = ("consoleblank=0", "logo.nologo", "vt.global_cursor_default=0", "quiet")


def tidy_boot() -> None:
    """Stop the console blanking or printing over the picture.

    cmdline.txt is a single line by definition: the bootloader hands the first
    line to the kernel and ignores everything after it.  The previous version
    read the file, called ``.strip()`` -- which removes whitespace at the two
    ends and nothing in between -- and wrote the result back with the missing
    parameters appended.  A file that had somehow acquired a second line
    therefore came back still split in two, with the frame's parameters
    stranded on a line the kernel never reads, and in the worst case a Pi that
    does not boot.  This runs in the ``--yes`` path, which is to say on every
    single update, so one bad write is permanent.

    Hence the three rules below: keep a copy of what was there, refuse outright
    anything that is not exactly one line, and check that what we are about to
    write is still one line before writing it.
    """
    for candidate in ("/boot/firmware/cmdline.txt", "/boot/cmdline.txt"):
        path = Path(candidate)
        if not path.exists():
            continue
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as exc:
            say(f"{YELLOW}   ! Could not read {candidate}: {exc}{RESET}")
            return

        lines = [line for line in raw.splitlines() if line.strip()]
        if len(lines) != 1:
            say(f"{YELLOW}   ! {candidate} holds {len(lines)} lines, not one; "
                f"leaving it alone.{RESET}")
            note("Only the first line of cmdline.txt reaches the kernel, so "
                 "there is no safe way to guess which one the parameters "
                 "belong on. Put the kernel command line back on a single "
                 "line and run 'picframe3 setup' again, or append these to it "
                 "by hand: " + " ".join(CMDLINE_WANTED) + ".")
            return

        line = lines[0].strip()
        missing = [want for want in CMDLINE_WANTED if want not in line.split()]
        if not missing:
            return
        new_line = line + " " + " ".join(missing)
        if len(new_line.splitlines()) != 1:     # cannot happen; cheap to prove
            say(f"{YELLOW}   ! Refusing to write a multi-line {candidate}.{RESET}")
            return

        backup = candidate + ".picframe3.bak"
        if run_root(["cp", candidate, backup]).returncode != 0:
            say(f"{YELLOW}   ! Could not back {candidate} up to {backup}; "
                f"leaving the boot options alone.{RESET}")
            return
        # mode=None: /boot/firmware is FAT, where `install -m` would attempt a
        # chmod the filesystem cannot represent.
        if write_as_root(new_line + "\n", candidate, mode=None):
            say(f"   {GREEN}✓{RESET} boot options tidied ({', '.join(missing)})")
            note(f"The previous {Path(candidate).name} is kept as "
                 f"{Path(backup).name}, next to it.")
        else:
            say(f"{YELLOW}   ! Could not write {candidate}.{RESET}")
        return


def fix_groups(user: str) -> bool:
    absent = missing_groups(user)
    if not absent:
        return True
    say(f"   Adding {user} to: {', '.join(absent)}")
    result = run_root(["usermod", "-aG", ",".join(absent), user])
    if result.returncode != 0:
        say(f"{YELLOW}   ! Could not add the groups: {result.stderr.strip()[:160]}{RESET}")
        return False
    return False        # membership only applies after a fresh login


# --------------------------------------------------------------------------
# Changing one thing
# --------------------------------------------------------------------------

#: The parts of the setup that can be run on their own, in the order the full
#: walk asks them.  Each has names it can be picked by, besides its number.
SECTIONS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("pictures", "Picture folder", ("folder", "library")),
    ("copying", "Getting photographs onto the frame",
     ("syncthing", "sync", "share", "samba")),
    ("web", "Web interface", ("http", "phone")),
    ("mqtt", "Home Assistant", ("ha", "homeassistant", "home-assistant")),
    ("look", "How it should look", ("slideshow", "clock", "schedule")),
    ("dates", "Date and time language", ("date", "language", "locale", "time")),
    ("geo", "Place names", ("places", "place", "gps")),
)


def section_summaries(config: Config, *, share: bool | None = None) -> dict[str, str]:
    """One line per section saying what is set now."""
    from . import locales

    share = samba_configured() if share is None else share
    copying = [w for w, on in (("Syncthing", config.sync.enabled),
                               ("file share", share)) if on]
    web = (f"on, port {config.http.port}"
           + (", with a password" if config.http.auth_user else "")
           if config.http.enabled else "off")
    mqtt = (f"{config.mqtt.host or '?'} as \u201c{config.mqtt.device_name}\u201d"
            if config.mqtt.enabled else "off")
    look = [f"{config.slideshow.interval:g} s", config.slideshow.transition]
    if config.slideshow.kenburns:
        look.append("Ken Burns")
    if config.viewer.show_clock:
        look.append("clock")
    if config.power.schedule:
        off, on = night_off(config.power.schedule)
        look.append(f"screen off {off}\u2013{on}")
    locale = (config.viewer.locale or "").strip()
    geo = (f"on ({config.geo.contact})" if config.geo.enabled else "off")
    return {
        "pictures": ", ".join(config.library.picture_folders) or "~/Pictures",
        "copying": " and ".join(copying) or "copied on by hand",
        "web": web,
        "mqtt": mqtt,
        "look": " \u00b7 ".join(look),
        "dates": locales.label(locale, sample=False) if locale else "system default",
        "geo": geo,
    }


def parse_sections(answer: str | list[str]) -> list[str] | None:
    """``"6"``, ``"1, 5"``, ``"dates"`` or ``"all"`` -> section keys, in walk order.

    ``[]`` is "nothing", ``["all"]`` the full walk, ``None`` an answer that
    names nothing we know -- asked again rather than guessed, because guessing
    here means asking about the wrong thing.
    """
    words = answer if isinstance(answer, list) else [answer]
    tokens = [t for w in words for t in str(w or "").replace(",", " ").lower().split()]
    if not tokens:
        return []
    picked: set[str] = set()
    for token in tokens:
        if token in ("all", "everything", "alles"):
            return ["all"]
        if token.isdigit() and 1 <= int(token) <= len(SECTIONS):
            picked.add(SECTIONS[int(token) - 1][0])
            continue
        match = [key for key, _title, names in SECTIONS
                 if token == key or token in names]
        if not match:
            return None
        picked.update(match)
    return [key for key, _title, _names in SECTIONS if key in picked]


def choose_sections(config: Config) -> list[str]:
    summaries = section_summaries(config)
    heading("What would you like to change?")
    say("")
    for index, (key, title, _names) in enumerate(SECTIONS, 1):
        say(f"    {index}  {title:<36} {DIM}{summaries[key]}{RESET}")
    say(f"    {len(SECTIONS) + 1}  Everything, one question after another")
    say("")
    note("Type a number, or several like 2,6. Return leaves everything as it is.")
    while True:
        answer = ask("   Change")
        if answer.strip() == str(len(SECTIONS) + 1):
            return ["all"]
        picked = parse_sections(answer)
        if picked is not None:
            return picked
        say(f"   Type a number from 1 to {len(SECTIONS) + 1}.")


def restart_frame(user: str) -> None:
    """Restart the running frame so it reads the file it is not watching."""
    name = SERVICE_NAME.format(user=user)
    if shutil.which("systemctl") is None:
        return
    active = subprocess.run(["systemctl", "is-active", "--quiet", name],
                            capture_output=True, check=False).returncode == 0
    if not active:
        return
    if not confirm("   Restart the frame now so it uses the change?", default=True):
        say(f"   It picks it up at the next start:  sudo systemctl restart {name}")
        return
    result = run_root(["systemctl", "restart", name])
    if result.returncode == 0:
        say(f"   {GREEN}✓{RESET} frame restarted")
    else:
        say(f"{YELLOW}   ! Could not restart it: "
            f"{(result.stderr or result.stdout).strip()[:160]}{RESET}")


# --------------------------------------------------------------------------
# A backup on a USB stick instead of the questions
# --------------------------------------------------------------------------

def usb_disk_plugged_in(sys_block: str = "/sys/block") -> bool:
    """Whether any USB disk is there at all, mounted or not."""
    try:
        return any("/usb" in os.path.realpath(os.path.join(sys_block, name))
                   for name in os.listdir(sys_block))
    except OSError:
        return False


def offer_restore(user: str, target: str, *, mount: str | None = None) -> dict | None:
    """On a new card with the backup stick in: bring everything back (issue #43).

    What the backup says about itself when the settings and the pictures are
    in place, so that the setup can skip its questions; ``None`` when they are
    not.  With no stick plugged in this asks nothing.
    """
    from . import backup

    mount = mount or backup.MOUNT_POINT
    if not backup.stick_present(mount):
        if not usb_disk_plugged_in():
            note("Is there a picframe3 backup on a USB stick? Then stop here with "
                 "Ctrl-C, plug the stick in and run 'picframe3 setup'.")
            return None
        # A fresh Raspberry Pi OS Lite mounts nothing by itself: the rule that
        # does is ours, and this setup has not installed it yet.
        say("\n   Looking at the USB stick\u2026")
        install_usb_rule(user)
        for _ in range(20):
            if backup.stick_present(mount):
                break
            time.sleep(0.5)
    names = backup.list_backups(mount) if backup.stick_present(mount) else []
    if not names:
        return None

    folder = os.path.join(backup.backup_root(mount), backup.SETTINGS_FOLDER)
    for name in names:
        try:
            manifest, _files = backup.read_manifest(os.path.join(folder, name))
            break
        except backup.BackupError as exc:
            say(f"{YELLOW}   ! {exc}{RESET}")
    else:
        return None

    heading("A backup")
    created = time.strftime("%d %B %Y", time.localtime(float(manifest.get("created") or 0)))
    say(f"   The USB stick holds a backup of \u201c{manifest.get('host') or 'a frame'}\u201d "
        f"from {created}, with {manifest.get('pictures') or 0} files.")
    if not confirm("   Restore it? The setup then skips its questions", default=True):
        return None

    def show(p: dict) -> None:
        if p.get("what") == "pictures" and p.get("total"):
            print(f"\r   {p['done']} of {p['total']} files, "
                  f"{p['bytes'] / 1e9:.1f} of {p['bytes_total'] / 1e9:.1f} GB   ",
                  end="", flush=True)

    try:
        result = backup.restore(mount, name, target, progress=show)
        backup.finish_pending()
    except (backup.BackupError, OSError) as exc:
        say(f"\n{YELLOW}   ! {exc}{RESET}")
        note("Here is the ordinary setup instead. You can try the restore again later, "
             "on the frame's page under Settings, Backup.")
        return None
    say(f"\n   {GREEN}\u2713{RESET} {result.pictures} files and the settings are back")
    for line in result.notes:
        note(line)
    return manifest


def after_restore(config: Config, user: str, *, shared: bool) -> tuple[bool, bool]:
    """What a backup cannot carry: programs, and passwords kept by them."""
    for folder in config.library.picture_folders:
        Path(folder).expanduser().mkdir(parents=True, exist_ok=True)
    synced = False
    if config.sync.enabled:
        step("Syncthing")
        synced = switch_on_syncthing(config, user)
        note("This card has a new Syncthing id, so pair your other devices with "
             "it once more.")
    if shared:
        step("The file share")
        note("The old frame had a file share. Its password is not in the backup.")
        shared = setup_samba(config, user)
    return synced, shared


def run_sections(config: Config, target: str, user: str, sections: list[str]) -> int:
    steps = {
        "pictures": lambda: choose_pictures(config),
        "copying": lambda: setup_copying(config, user),
        "web": lambda: setup_web(config),
        "mqtt": lambda: setup_mqtt(config),
        "look": lambda: setup_look(config),
        "dates": lambda: setup_dates(config),
        "geo": lambda: setup_geo(config),
    }
    before = config.as_dict()
    for key in sections:
        steps[key]()
    if config.as_dict() == before:
        say("\n   Nothing changed.")
        return 0
    config.save(target)
    say(f"\n   {GREEN}✓{RESET} saved to {target}")
    if "dates" in sections:
        install_date_languages(config)
    restart_frame(user)
    return 0


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def run(config_path: str | None = None, *, venv_bin: str | None = None,
        assume_yes: bool = False, sections: list[str] | None = None) -> int:
    user = os.environ.get("SUDO_USER") or getpass.getuser()
    target = os.path.expanduser(config_path or DEFAULT_CONFIG_PATHS[0])

    say(f"{BOLD}picframe3 {__version__} — setup{RESET}")
    note("Every question has a sensible default in brackets; press Return to take "
         "it. You can run 'picframe3 setup' again at any time, and nothing here "
         "is destructive.")

    wanted: list[str] | None = None
    if sections:
        wanted = parse_sections(sections)
        if wanted is None:
            names = ", ".join(key for key, _t, _n in SECTIONS)
            say(f"{YELLOW}Unknown part {' '.join(sections)!r}. "
                f"Pick from: {names}, or all.{RESET}")
            return 2

    if not _tty() or assume_yes:
        say("\nTaking every default (no interactive terminal, or --yes).")
        config = Config.load(target) if os.path.exists(target) else Config()
        for folder in config.library.picture_folders:
            Path(folder).expanduser().mkdir(parents=True, exist_ok=True)
        config.save(target)
        say(f"   config          {target}")
        say(f"   pictures        {', '.join(config.library.picture_folders)}")
        fix_groups(user)
        tidy_boot()
        # The update path goes through here (install.sh runs `setup --yes`), so
        # anything installed outside the config file has to be refreshed here
        # too -- otherwise a fix to the unit or to a rule only ever reaches
        # people who run the wizard interactively.
        install_udev_rules()
        install_usb_rule(user)
        # The two polkit rules were missing here, so a frame installed with
        # the one-line installer never had them and `doctor` reported
        # "polkit rule missing" with no way to fix it (issue #7).
        install_network_rule(user)
        install_power_rule(user)
        install_system_tuning()
        install_sync_support(user)
        install_update_support(user)
        install_date_languages(config)
        if shutil.which("systemctl") and Path("/run/systemd/system").exists():
            if write_service_unit(user, Path(venv_bin) if venv_bin else None):
                run_root(["systemctl", "enable", SERVICE_NAME.format(user=user)])
                say(f"   service         {SERVICE_NAME.format(user=user)} enabled")
        say("   Run 'picframe3 setup' on a terminal to change any of this.")
        return 0

    fresh = not os.path.exists(target)
    if not fresh:
        config = Config.load(target)
        # `doctor` sends people here when a permission rule is missing, and
        # none of the sections below writes one -- so put back whatever is
        # missing first, whichever section they go on to pick.
        restore_missing_rules(user)
        install_system_tuning()
        if wanted is None:
            wanted = choose_sections(config)
        if not wanted:
            say("\n   Nothing changed.")
            return 0
        if wanted != ["all"]:
            _STEP[0] = None
            return run_sections(config, target, user, wanted)
        note(f"Starting from your existing {target}.")
    else:
        config = Config()
        if wanted and wanted != ["all"]:
            note("There is no configuration yet, so this is the whole setup.")

    _STEP[0] = 0
    hardware_ok = check_hardware()

    restored = offer_restore(user, target) if fresh else None
    if restored is not None:
        config = Config.load(target)
        synced, shared = after_restore(config, user, shared=bool(restored.get("share")))
    else:
        choose_pictures(config)
        synced, shared = setup_copying(config, user)
        setup_web(config)
        setup_mqtt(config)
        setup_look(config)
        setup_dates(config)
        setup_geo(config)

    config.save(target)
    say(f"\n   {GREEN}✓{RESET} configuration written to {target}")

    groups_ready = fix_groups(user)
    tidy_boot()
    install_date_languages(config)
    service = install_service(user, Path(venv_bin) if venv_bin else None)

    # ---------------------------------------------------------------- finish
    heading("Done")
    host = socket.gethostname()
    steps: list[str] = []
    if not groups_ready:
        steps.append("Reboot (or log out and back in) so the new group membership "
                     "takes effect:  sudo reboot")
    steps.append("Index your pictures:  picframe3 scan")
    if service:
        steps.append(f"Start it now:  sudo systemctl start picframe3@{user}")
    else:
        steps.append("Start it:  picframe3 run")
    if config.http.enabled:
        steps.append(f"Open the frame's page:  http://{host}.local:{config.http.port}/")
    if shared:
        steps.append(f"Drop photographs on it:  smb://{host}.local/ (macOS) "
                     f"or \\\\{host}\\ (Windows)")
    if synced:
        steps.append(f"Pair a phone or a Mac with it:  "
                     f"http://{host}.local:{config.sync.gui_port}/")
    steps.append("If anything looks wrong:  picframe3 doctor")

    for index, step in enumerate(steps, 1):
        say(f"   {index}. {step}")
    if not hardware_ok:
        say(f"\n{YELLOW}   Note: this Pi model is below the recommended "
            f"hardware (see above).{RESET}")
    say("")
    return 0
