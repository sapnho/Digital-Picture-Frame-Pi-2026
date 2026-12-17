#!/usr/bin/env python3
"""Publish the version that is on main as a GitHub release, if it is new.

Run by the ``release`` job in ``.github/workflows/ci.yml`` after every push to
main, once all the checks are green.  Nothing is written by hand: the text
comes from the changelog, which comes from the commit messages.

There is one release per push, not one per version.  When several versions
arrive together, or one of them did not pass the checks, the next release that
does go out lists them all.  The first release ever made lists only itself; the
history before it is in CHANGELOG.md.

Frames take no notice of any of this: they read the version on main.

``python tools/release.py --dry-run`` prints what would be published.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JSON_PATH = ROOT / "src" / "picframe3" / "data" / "changelog.json"
TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def number(version: str) -> tuple[int, ...]:
    """So that 3.9.0 comes before 3.10.0."""
    return tuple(int(part) for part in version.split("."))


def newest(tags: list[str]) -> str:
    """The highest version among the release tags, or nothing at all."""
    found = [tag[1:] for tag in tags if TAG.match(tag)]
    return max(found, key=number, default="")


def notes(changelog: dict, version: str, last: str) -> str:
    """What changed since the release ``last``, newest version first."""
    covered = [v for v in changelog["versions"]
               if (number(last) < number(v["version"]) <= number(version) if last
                   else v["version"] == version)]
    covered.sort(key=lambda v: number(v["version"]), reverse=True)
    out = []
    for v in covered:
        if len(covered) > 1:
            out += [f"### {v['version']}", ""]
        # "#28" is left as it is: GitHub makes the link itself.
        out += [f"- {item['text']}" for item in v["items"]] + [""]
    out.append(f"[All versions]({changelog['repo']}/blob/main/CHANGELOG.md)")
    return "\n".join(out) + "\n"


def current_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    return re.search(r'^version\s*=\s*"(\d+\.\d+\.\d+)"', text, re.MULTILINE).group(1)


def released_tags() -> list[str]:
    # check=True: "GitHub did not answer" must not read as "no releases yet".
    shown = subprocess.run(
        ["gh", "release", "list", "--limit", "100", "--json", "tagName"],
        cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return [release["tagName"] for release in json.loads(shown)]


def main(argv: list[str]) -> int:
    dry = "--dry-run" in argv
    version = current_version()
    last = "" if dry else newest(released_tags())
    # An older version can get here when two pushes overtake each other.
    if last and number(version) <= number(last):
        print(f"{version} needs no release; the newest one is {last}")
        return 0
    text = notes(json.loads(JSON_PATH.read_text(encoding="utf-8")), version, last)
    print(f"release {version} (the last one was {last or 'none'})\n\n{text}")
    if not dry:
        subprocess.run(
            ["gh", "release", "create", f"v{version}", "--title", version,
             "--target", os.environ["GITHUB_SHA"], "--latest", "--notes-file", "-"],
            cwd=ROOT, check=True, input=text, text=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
