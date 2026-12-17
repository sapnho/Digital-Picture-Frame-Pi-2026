"""Releases on GitHub publish themselves, so what they say is checked here."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("release", ROOT / "tools" / "release.py")
release = importlib.util.module_from_spec(spec)
sys.modules["release"] = release
spec.loader.exec_module(release)

LOG = {"repo": "https://github.com/x/y", "versions": [
    {"version": "3.10.1", "items": [{"text": "a fix (#7)"}]},
    {"version": "3.10.0", "items": [{"text": "one thing"}, {"text": "another"}]},
    {"version": "3.9.0", "items": [{"text": "older"}]},
]}


def test_versions_are_compared_as_numbers():
    assert release.newest(["v3.9.0", "v3.10.0", "nightly", "v3.2.5"]) == "3.10.0"
    assert release.newest([]) == ""


def test_a_release_lists_every_version_since_the_last_one():
    text = release.notes(LOG, "3.10.1", "3.9.0")
    assert text.index("### 3.10.1") < text.index("a fix (#7)") < text.index("### 3.10.0")
    assert "older" not in text
    assert "https://github.com/x/y/blob/main/CHANGELOG.md" in text


def test_a_single_version_needs_no_heading():
    assert "###" not in release.notes(LOG, "3.10.1", "3.10.0")


def test_the_first_release_lists_only_itself():
    text = release.notes(LOG, "3.10.1", "")
    assert "a fix" in text and "one thing" not in text


@pytest.fixture
def gh(monkeypatch, tmp_path):
    """GitHub with the given releases, and what was asked of it."""
    path = tmp_path / "changelog.json"
    path.write_text(json.dumps(LOG))
    monkeypatch.setattr(release, "JSON_PATH", path)
    monkeypatch.setattr(release, "current_version", lambda: "3.10.1")
    monkeypatch.setenv("GITHUB_SHA", "abc123")
    fake = SimpleNamespace(tags=[], created=[], down=False)

    def run(cmd, **kwargs):
        assert kwargs["check"] is True
        if cmd[2] == "list":
            if fake.down:
                raise subprocess.CalledProcessError(1, cmd)
            return SimpleNamespace(stdout=json.dumps([{"tagName": t} for t in fake.tags]))
        fake.created.append((cmd, kwargs["input"]))

    monkeypatch.setattr(release.subprocess, "run", run)
    return fake


def test_a_new_version_is_published_from_the_commit_that_was_checked(gh):
    gh.tags = ["v3.10.0"]
    assert release.main([]) == 0
    (cmd, text), = gh.created
    assert cmd[:4] == ["gh", "release", "create", "v3.10.1"]
    assert cmd[cmd.index("--target") + 1] == "abc123"
    assert "a fix" in text


@pytest.mark.parametrize("tags", [["v3.10.1"], ["v3.11.0"]])
def test_nothing_is_published_twice_or_out_of_order(gh, tags):
    gh.tags = tags
    assert release.main([]) == 0
    assert gh.created == []


def test_no_answer_from_github_is_not_taken_for_no_releases(gh):
    gh.down = True
    with pytest.raises(subprocess.CalledProcessError):
        release.main([])
    assert gh.created == []


def test_a_dry_run_publishes_nothing(gh, capsys):
    assert release.main(["--dry-run"]) == 0
    assert gh.created == [] and "a fix" in capsys.readouterr().out


def test_only_the_release_job_may_write_and_it_waits_for_every_check():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    jobs = ci["jobs"]
    assert ci["permissions"] == {"contents": "read"}
    assert set(jobs["release"]["needs"]) == set(jobs) - {"release"}
    assert "push" in jobs["release"]["if"]
    assert [name for name, job in jobs.items() if "permissions" in job] == ["release"]
