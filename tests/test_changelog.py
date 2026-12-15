"""The changelog is written out of the commit messages, never by hand.

What matters: lines without a version number stay out, several commits of one
version end up under one heading in the order they were made, and the copy
that ships inside the package is valid and is what the web page is served.
"""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gen_changelog", ROOT / "tools" / "gen_changelog.py")
gen = importlib.util.module_from_spec(spec)
sys.modules["gen_changelog"] = gen
spec.loader.exec_module(gen)

LOG = "\n".join([
    "2026-12-13T10:00:00+01:00\t3.29.1: a folder in the filter means that folder",
    "2026-12-12T09:00:00+01:00\t3.28.0: two screens on one Pi 5 (#20)",
    "2026-12-11T12:00:00+01:00\t3.26.1: push_right and push_down complete the push (#25)",
    "2026-12-11T11:00:00+01:00\t3.26.1: portrait pairs only from the same folder (#26)",
    "2026-12-10T08:00:00+01:00\t3.23.2: fix CI, the motion re-arm test no longer depends on the clock",
    "2026-12-10T07:00:00+01:00\t3.23.1: version number for the Windows tags fix",
    "2026-12-09T07:00:00+01:00\tFix CI: the service-unit test",
    "2026-12-01T07:00:00+01:00\tBug fix",
])


def test_only_versioned_lines_count_and_plumbing_stays_out():
    versions = gen.parse(LOG)
    assert [v["version"] for v in versions] == ["3.29.1", "3.28.0", "3.26.1"]


def test_one_version_reads_oldest_first_and_keeps_the_issue_numbers():
    entry = next(v for v in gen.parse(LOG) if v["version"] == "3.26.1")
    assert entry["date"] == "2026-12-11"
    assert [i["issues"] for i in entry["items"]] == [[26], [25]]
    assert entry["items"][0]["text"].startswith("Portrait pairs")


def test_markdown_links_the_issues():
    text = gen.markdown(gen.parse(LOG))
    assert "## 3.28.0 (2026-12-12)" in text
    assert f"[#20]({gen.REPO}/issues/20)" in text


def test_the_packaged_copy_is_served_by_the_web_page():
    from picframe3.control.http import _read_changelog

    log = _read_changelog()
    assert log["versions"], "data/changelog.json is missing or empty: run tools/gen_changelog.py"
    assert all(v["items"] for v in log["versions"])
