#!/usr/bin/env python3
"""Build the changelog from the commit messages -- nothing is written by hand.

Every release commit starts with the version it makes, ``3.29.0: play pictures
from a USB stick (#4)``.  This reads those lines out of ``git log`` and writes

* ``CHANGELOG.md``, for GitHub, and
* ``src/picframe3/data/changelog.json``, which the frame serves at
  ``/api/changelog`` and shows under *What's new* in Settings.

The JSON is a file inside the package because a frame has no ``.git``: it is
installed from a wheel, so the history has to travel with the code.

Commits without a version number (``Fix CI``, ``Bug fix``) are left out, as
are release plumbing lines such as "fix CI" or "version number for …".

A commit cannot contain its own line, so the file is one commit behind unless
it is regenerated after committing.  ``tools/githooks/post-commit`` does that;
switch it on once with::

    git config core.hooksPath tools/githooks

Run it by hand with ``python tools/gen_changelog.py``.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "https://github.com/sapnho/Digital-Picture-Frame-Pi-2026"
MD_PATH = ROOT / "CHANGELOG.md"
JSON_PATH = ROOT / "src" / "picframe3" / "data" / "changelog.json"

VERSIONED = re.compile(r"^(\d+\.\d+\.\d+):\s+(.+)$")
ISSUE = re.compile(r"#(\d+)")
#: Lines that are about the release machinery, not about the frame.
PLUMBING = re.compile(r"^(fix(es)? (the )?ci\b|ci\b|version number\b)", re.IGNORECASE)


def parse(log: str) -> list[dict]:
    """``log`` is ``git log --format=%aI%x09%s``, newest first."""
    versions: dict[str, dict] = {}
    for line in log.splitlines():
        date, _, subject = line.partition("\t")
        match = VERSIONED.match(subject.strip())
        if not match:
            continue
        version, text = match.groups()
        text = text.strip().rstrip(".")
        if PLUMBING.match(text):
            continue
        text = text[0].upper() + text[1:]
        entry = versions.setdefault(
            version, {"version": version, "date": date[:10], "items": []})
        issues = [int(n) for n in ISSUE.findall(text)]
        # git log is newest first; inside one version the story reads oldest first.
        entry["items"].insert(0, {"text": text, "issues": issues})
    return list(versions.values())


def markdown(versions: list[dict]) -> str:
    out = ["# Changelog", "",
           "Generated from the commit messages by `tools/gen_changelog.py`. "
           "Do not edit by hand.", ""]
    for v in versions:
        out += [f"## {v['version']} ({v['date']})", ""]
        for item in v["items"]:
            text = ISSUE.sub(lambda m: f"[#{m.group(1)}]({REPO}/issues/{m.group(1)})",
                             item["text"])
            out.append(f"- {text}")
        out.append("")
    return "\n".join(out)


def build() -> tuple[str, str]:
    log = subprocess.run(
        ["git", "log", "--format=%aI%x09%s"], cwd=ROOT, check=True,
        capture_output=True, text=True).stdout
    versions = parse(log)
    payload = json.dumps({"repo": REPO, "versions": versions},
                         ensure_ascii=False, indent=1) + "\n"
    return markdown(versions), payload


def main() -> int:
    md, payload = build()
    changed = False
    for path, text in ((MD_PATH, md), (JSON_PATH, payload)):
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
            changed = True
    print("changelog updated" if changed else "changelog already current")
    return 0


if __name__ == "__main__":
    sys.exit(main())
