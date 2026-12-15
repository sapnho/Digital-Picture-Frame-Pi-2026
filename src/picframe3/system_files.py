"""The files picframe3 puts outside the home directory, in one list.

Two programs write them.  ``picframe3 setup`` does, through sudo, from the
copies inside the installed package.  The Update button's helper does too, as
root, from the source it has just downloaded from GitHub -- and that is why
this module exists and why it imports nothing but the standard library.  The
helper runs it as ``python3 -I system_files.py`` straight out of the root-owned
download, so root never executes a line of the frame's own virtual
environment, which the frame's user can write to.  If it did, anything that
ever got hold of the running frame could rewrite that code and then press
Update to have root run it.

So: what goes where, how the user name and the program path are filled in,
and a copy of whatever was there before, so an update that fails can put the
previous version's files back.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile

#: (file in packaging/, where it goes, mode, what is filled in, needs which folder)
#: "user" fills @USER@ in every line that is not a comment, "exec" fills
#: @EXEC@ in the ExecStart line.  A file whose folder does not exist (no
#: polkit, no udev) is left out, the same as setup does.
#:
#: The order matters.  Units and helpers come first and the polkit rules
#: last: a rule that lets the frame's user start "picframe3-update@<user>" must
#: never exist without that unit's own file, because systemd would then let the
#: same user create a *transient* unit of that name with a command of its own.
#: A failure part-way therefore leaves units without rules, never the reverse.
FILES: tuple[tuple[str, str, int, str, str], ...] = (
    ("picframe3.service", "/etc/systemd/system/picframe3@.service", 0o644, "exec", ""),
    ("99-picframe3.rules", "/etc/udev/rules.d/99-picframe3.rules", 0o644, "",
     "/etc/udev/rules.d"),
    ("70-picframe3-usb.rules", "/etc/udev/rules.d/70-picframe3-usb.rules", 0o644, "user",
     "/etc/udev/rules.d"),
    ("zz-picframe3-wifi-powersave.conf",
     "/etc/NetworkManager/conf.d/zz-picframe3-wifi-powersave.conf", 0o644, "",
     "/etc/NetworkManager/conf.d"),
    ("picframe3-journal.conf", "/etc/systemd/journald.conf.d/picframe3.conf", 0o644, "",
     "/etc/systemd"),
    ("syncthing-helper.sh", "/usr/local/lib/picframe3/syncthing-helper", 0o755, "", ""),
    ("picframe3-syncthing-on@.service",
     "/etc/systemd/system/picframe3-syncthing-on@.service", 0o644, "", ""),
    ("picframe3-syncthing-off@.service",
     "/etc/systemd/system/picframe3-syncthing-off@.service", 0o644, "", ""),
    ("update-helper.sh", "/usr/local/lib/picframe3/update-helper", 0o755, "", ""),
    ("picframe3-update@.service", "/etc/systemd/system/picframe3-update@.service",
     0o644, "", ""),
    ("50-picframe3-network.rules", "/etc/polkit-1/rules.d/50-picframe3-network.rules",
     0o644, "user", "/etc/polkit-1"),
    ("55-picframe3-power.rules", "/etc/polkit-1/rules.d/55-picframe3-power.rules",
     0o644, "user", "/etc/polkit-1"),
    ("60-picframe3-syncthing.rules", "/etc/polkit-1/rules.d/60-picframe3-syncthing.rules",
     0o644, "user", "/etc/polkit-1"),
    ("65-picframe3-update.rules", "/etc/polkit-1/rules.d/65-picframe3-update.rules",
     0o644, "user", "/etc/polkit-1"),
)

#: The `picframe3` command on everybody's PATH, a link into the venv.
SHIM = "/usr/local/bin/picframe3"


def with_user(text: str, user: str) -> str:
    """Fill in @USER@, leaving the comments that explain it alone."""
    return "".join(
        line if line.lstrip().startswith(("//", "#")) else line.replace("@USER@", user)
        for line in text.splitlines(keepends=True)
    )


def with_exec(text: str, executable: str) -> str:
    """Fill in @EXEC@ on the ExecStart line only; the comments name it too."""
    return "".join(
        line.replace("@EXEC@", executable) if line.startswith("ExecStart=") else line
        for line in text.splitlines(keepends=True)
    )


def render(name: str, text: str, user: str, executable: str) -> str:
    for file_name, _dest, _mode, fill, _needs in FILES:
        if file_name == name:
            if fill == "user":
                return with_user(text, user)
            if fill == "exec":
                return with_exec(text, executable)
            return text
    raise KeyError(name)


def _under(root: str, path: str) -> str:
    return os.path.join(root, path.lstrip("/")) if root not in ("", "/") else path


def _write(path: str, text: str, mode: int) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".picframe3-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def install(packaging: str, user: str, venv_bin: str, root: str = "/",
            backup: str | None = None) -> list[str]:
    """Write every file from ``packaging``; returns the destinations written.

    With ``backup``, whatever is at each destination is copied there first --
    all of it, with the list of what was where, before the first file is
    written -- so that :func:`restore` can undo an install that stopped part
    of the way through.
    """
    executable = os.path.join(venv_bin, "picframe3")
    plan = []
    for name, dest, mode, _fill, needs in FILES:
        if needs and not os.path.isdir(_under(root, needs)):
            continue
        with open(os.path.join(packaging, name), encoding="utf-8") as fh:
            plan.append((dest, render(name, fh.read(), user, executable), mode))
    shim = _under(root, SHIM)
    if backup:
        os.makedirs(backup, mode=0o700, exist_ok=True)
        entries = []
        for index, (dest, _text, _mode) in enumerate(plan):
            target = _under(root, dest)
            if os.path.isfile(target) and not os.path.islink(target):
                saved = os.path.join(backup, f"{index:02d}")
                shutil.copyfile(target, saved)
                entries.append({"dest": dest, "saved": saved,
                                "mode": os.stat(target).st_mode & 0o7777})
            else:
                entries.append({"dest": dest, "absent": True})
        if os.path.islink(shim):
            entries.append({"dest": SHIM, "link": os.readlink(shim)})
        elif os.path.isfile(shim):
            saved = os.path.join(backup, "shim")
            shutil.copyfile(shim, saved)
            entries.append({"dest": SHIM, "saved": saved,
                            "mode": os.stat(shim).st_mode & 0o7777})
        else:
            entries.append({"dest": SHIM, "absent": True})
        _write(os.path.join(backup, "manifest.json"), json.dumps(entries), 0o600)
    written = []
    for dest, text, mode in plan:
        _write(_under(root, dest), text, mode)
        written.append(dest)
    os.makedirs(os.path.dirname(shim), exist_ok=True)
    tmp_link = shim + ".picframe3-new"
    if os.path.lexists(tmp_link):
        os.unlink(tmp_link)
    os.symlink(executable, tmp_link)
    os.replace(tmp_link, shim)
    return written


def restore(backup: str, root: str = "/") -> None:
    """Put back what :func:`install` saved: old files back, new ones removed.

    In the reverse order of installing, so the polkit rules go before the
    units they name.  Only the destinations in :data:`FILES` and the shim are
    ever touched, and only copies inside ``backup`` are read, whatever the
    list says.
    """
    allowed = {dest for _n, dest, *_ in FILES} | {SHIM}
    folder = os.path.realpath(backup)
    with open(os.path.join(backup, "manifest.json"), encoding="utf-8") as fh:
        entries = json.load(fh)
    for entry in reversed(entries):
        dest = entry.get("dest")
        if dest not in allowed:
            continue
        target = _under(root, dest)
        if entry.get("link"):
            tmp_link = target + ".picframe3-old"
            if os.path.lexists(tmp_link):
                os.unlink(tmp_link)
            os.symlink(entry["link"], tmp_link)
            os.replace(tmp_link, target)
        elif entry.get("absent"):
            if os.path.lexists(target):
                os.unlink(target)
        elif entry.get("saved"):
            saved = os.path.realpath(entry["saved"])
            if os.path.dirname(saved) != folder:
                continue
            with open(saved, encoding="utf-8") as fh:
                _write(target, fh.read(), int(entry.get("mode", 0o644)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    put = sub.add_parser("install")
    put.add_argument("--packaging", required=True)
    put.add_argument("--user", required=True)
    put.add_argument("--venv-bin", required=True)
    put.add_argument("--root", default="/")
    put.add_argument("--backup")
    back = sub.add_parser("restore")
    back.add_argument("--backup", required=True)
    back.add_argument("--root", default="/")
    args = parser.parse_args(argv)
    if args.command == "install":
        for dest in install(args.packaging, args.user, args.venv_bin, args.root, args.backup):
            print(f"   wrote {dest}")
    else:
        restore(args.backup, args.root)
        print("   previous system files put back")
    return 0


if __name__ == "__main__":
    sys.exit(main())
