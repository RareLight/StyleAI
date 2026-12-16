"""Exercise release scripts with real, local Git refs and a stand-in for GitHub."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def versions(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import validate_release_version

    return validate_release_version


@pytest.mark.parametrize(
    "bump,channel,custom,expected",
    [
        ("patch", "stable", "", "v0.8.3"),
        ("minor", "stable", "", "v0.9.0"),
        ("major", "stable", "", "v1.0.0"),
        ("custom", "rc", "0.10.0", "v0.10.0-rc.1"),
    ],
)
def test_version_choices(versions, bump, channel, custom, expected):
    assert versions.next_tag("v0.8.2", bump, channel, custom) == expected


@pytest.mark.parametrize(
    "custom", ["", "v1.0.0", "0.09.0", "0.8.1", "0.8.2", "0.9.0-rc.1"]
)
def test_invalid_or_non_increasing_version(versions, custom):
    with pytest.raises(ValueError):
        versions.next_tag("v0.8.2", "custom", "stable", custom)


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


@pytest.fixture
def checkout(versions, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    monkeypatch.setattr(versions, "ROOT", repo)
    for path in (
        versions.PLUGIN,
        versions.BACKEND,
        versions.PROJECT,
        versions.LOCK,
        "scripts/validate_release_version.py",
    ):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, repo / path)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for variable in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("UV_OFFLINE", "1")
    git("init", "-b", "main")
    git("config", "user.name", "Release test")
    git("config", "user.email", "test@example.invalid")
    git("add", ".")
    git("commit", "-m", "Initial versions")
    git("init", "--bare", "-b", "main", str(tmp_path / "origin.git"))
    git("remote", "add", "origin", str(tmp_path / "origin.git"))
    git("push", "origin", "main")
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/test")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://example.invalid")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(repo / "summary"))
    monkeypatch.setenv("GITHUB_SHA", git("rev-parse", "HEAD"))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv(
        "PATH", f"{tmp_path}:{Path(sys.executable).parent}:{os.environ['PATH']}"
    )
    gh = tmp_path / "gh"
    gh.write_text("""#!/bin/bash
case "$1 $2" in
  "pr list") exit 0 ;;
  "pr create")
    if [[ -n "$DENY_PR" ]]; then
      echo 'GitHub Actions is not permitted to create or approve pull requests.' >&2
      exit 1
    fi
    echo https://example.invalid/pull/1 ;;
  "api --paginate") echo "$RELEASE_STATE" ;;
  "release create"|"release upload") echo "$*" >> "$GITHUB_STEP_SUMMARY"; exit "${UPLOAD_EXIT:-0}" ;;
  *) exit 99 ;;
esac
""")
    gh.chmod(0o755)
    return repo


def test_candidate_promotion_and_duplicate_guard(checkout, versions):
    tag = versions.prepare("minor", "rc")
    version, build = versions.plugin_release()
    assert tag == f"v{version}-rc.1"
    with pytest.raises(ValueError, match="Backend"):
        versions.validate(f"v{version}")
    assert versions.prepare("continue-rc", "rc") == f"v{version}-rc.2"
    assert versions.prepare("continue-rc", "stable") == f"v{version}"
    assert versions.plugin_release() == (version, build + 2)
    with pytest.raises(ValueError, match="candidate"):
        versions.prepare("continue-rc", "stable")
    git("tag", versions.next_tag(f"v{version}", "patch", "stable"))
    with pytest.raises(ValueError, match="already exists"):
        versions.prepare("patch", "stable")


def test_failed_lock_check_restores_files(checkout, versions):
    project = checkout / versions.PROJECT
    project.write_text(
        project.read_text().replace(
            "dependencies = [", 'dependencies = [\n    "missing-test-dependency",', 1
        )
    )
    before = git("diff")
    assert before
    with pytest.raises(subprocess.CalledProcessError):
        versions.prepare("patch", "stable")
    assert git("diff") == before


def test_locked_version_mismatch(checkout, versions):
    lock = checkout / versions.LOCK
    lock.write_text(
        lock.read_text().replace('name = "styleai-server"', 'name = "other"')
    )
    with pytest.raises(ValueError, match="Locked"):
        versions.validate(versions.current_tag())


def script(name, *args, **env):
    return subprocess.run(
        ["bash", str(ROOT / "scripts" / name), *args],
        env={**os.environ, **env},
        text=True,
        capture_output=True,
    )


@pytest.mark.parametrize("channel,deny", [("stable", "yes"), ("rc", "")])
def test_prepare_merge_build_and_retry(checkout, versions, monkeypatch, channel, deny):
    tag = versions.next_tag(versions.current_tag(), "minor", channel)
    summary = checkout / "summary"
    result = script(
        "prepare-release.sh", BUMP="minor", CHANNEL=channel, CUSTOM="", DENY_PR=deny
    )
    assert result.returncode == 0, result.stderr
    assert (
        f"/compare/main...codex/release-{tag}" if deny else "/pull/1"
    ) in summary.read_text()
    assert git("branch", "--show-current") == f"codex/release-{tag}"
    assert not git("tag")
    versions.validate(tag)
    git("switch", "main")
    git("merge", "--no-ff", "--no-edit", f"codex/release-{tag}")
    sha = git("rev-parse", "HEAD")
    monkeypatch.setenv("GITHUB_SHA", sha)
    for _ in range(2):
        result = script("draft-release.sh", "tag", tag)
        assert result.returncode == 0, result.stderr
        assert git("ls-remote", "origin", f"refs/tags/{tag}").split()[0] == sha
    release = checkout / "release"
    release.mkdir()
    for platform in ("macos-arm64", "windows-x64"):
        assert script("draft-release.sh", "draft", tag).returncode
        archive = release / f"StyleAI-{platform}-{tag}.zip"
        archive.write_bytes(b"test package")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.with_suffix(".zip.sha256").write_bytes(
            f"{digest}  {archive.name}\r\n".encode()
        )
    assert "release create" not in summary.read_text()
    result = script("draft-release.sh", "draft", tag, UPLOAD_EXIT="1")
    assert result.returncode == 1
    assert "--verify-tag --draft --generate-notes" in summary.read_text()
    assert ("--prerelease" in summary.read_text()) == (channel == "rc")
    retry = script("draft-release.sh", "draft", tag, RELEASE_STATE="true")
    assert retry.returncode == 0, retry.stderr
    assert f"release upload {tag}" in summary.read_text()
    previous = summary.read_bytes()
    assert script("draft-release.sh", "draft", tag, RELEASE_STATE="false").returncode
    archive.write_bytes(b"corrupt")
    assert script("draft-release.sh", "draft", tag).returncode
    assert summary.read_bytes() == previous
    git("commit", "--allow-empty", "-m", "Unrelated commit")
    other = git("rev-parse", "HEAD")
    assert script("draft-release.sh", "tag", tag, GITHUB_SHA=other).returncode
    assert git("ls-remote", "origin", f"refs/tags/{tag}").split()[0] == sha
