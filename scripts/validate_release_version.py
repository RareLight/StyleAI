#!/usr/bin/env python3
"""Validate a release tag, or prepare the four version files for a release PR."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = "plugin/StyleAI.lrdevplugin/Info.lua"
BACKEND = "server/src/version_info.py"
PROJECT = "server/pyproject.toml"
LOCK = "server/uv.lock"
NUMBER = r"(0|[1-9][0-9]*)"
VERSION = re.compile(rf"{NUMBER}\.{NUMBER}\.{NUMBER}")
TAG = re.compile(rf"v{VERSION.pattern}(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?")


def plugin_release() -> tuple[str, int]:
    source = (ROOT / PLUGIN).read_text()
    fields = dict(
        re.findall(
            r"^Info\.(MAJOR|MINOR|REVISION|BUILD) = (\d+)$", source, re.MULTILINE
        )
    )
    version = ".".join(fields[part] for part in ("MAJOR", "MINOR", "REVISION"))
    return version, int(fields["BUILD"])


def current_tag() -> str:
    source = (ROOT / BACKEND).read_text()
    tags = re.findall(r'^BACKEND_RELEASE_TAG = "([^"]+)"$', source, re.MULTILINE)
    if len(tags) != 1 or not TAG.fullmatch(tags[0]):
        raise ValueError("Expected one valid BACKEND_RELEASE_TAG")
    return tags[0]


def validate(tag: str) -> None:
    if not TAG.fullmatch(tag):
        raise ValueError(
            "Expected vMAJOR.MINOR.PATCH with an optional prerelease suffix"
        )
    version = tag[1:].split("-")[0]
    plugin_version, build = plugin_release()
    if plugin_version != version:
        raise ValueError(f"Plug-in version does not match {version}")
    backend = (ROOT / BACKEND).read_text().splitlines()
    if current_tag() != tag or f'BACKEND_VERSION = "{version}"' not in backend:
        raise ValueError(f"Backend version or release tag does not match {tag}")
    if f"BACKEND_BUILD = {build}" not in backend:
        raise ValueError(f"Backend build does not match plug-in build {build}")
    project = tomllib.loads((ROOT / PROJECT).read_text())["project"]
    if project["version"] != version:
        raise ValueError(f"Project version does not match {version}")
    packages = tomllib.loads((ROOT / LOCK).read_text())["package"]
    locked = [p["version"] for p in packages if p["name"] == project["name"]]
    if locked != [version]:
        raise ValueError(f"Locked project version does not match {version}")


def next_tag(current: str, bump: str, channel: str, custom: str = "") -> str:
    base, _, suffix = current[1:].partition("-")
    numbers = list(map(int, base.split(".")))
    candidate = 1
    if custom and bump != "custom":
        raise ValueError("Only enter a custom version when choosing custom")
    if bump == "continue-rc":
        match = re.fullmatch(r"rc\.([1-9][0-9]*)", suffix)
        if not match:
            raise ValueError("continue-rc requires an existing release candidate")
        candidate = int(match[1]) + 1
    elif bump == "custom":
        if not VERSION.fullmatch(custom):
            raise ValueError("Enter a custom version like 0.9.0, without v or suffix")
        if list(map(int, custom.split("."))) <= numbers:
            raise ValueError("Custom version must be newer than the current version")
        base = custom
    else:
        index = ("major", "minor", "patch").index(bump)
        numbers[index] += 1
        numbers[index + 1 :] = [0] * (2 - index)
        base = ".".join(map(str, numbers))
    return f"v{base}" + (f"-rc.{candidate}" if channel == "rc" else "")


def prepare(bump: str, channel: str, custom: str = "") -> str:
    current = current_tag()
    validate(current)
    tag = next_tag(current, bump, channel, custom)
    tags = subprocess.check_output(["git", "tag", "--list", tag], cwd=ROOT, text=True)
    if tags.strip():
        raise ValueError(f"{tag} already exists. Retry its original build instead.")
    old, previous_build = plugin_release()
    version = tag[1:].split("-")[0]
    # UTC date floor, with distinct, increasing builds for same-day candidates.
    build = max(int(datetime.now(timezone.utc).strftime("%Y%m%d")), previous_build + 1)
    original = {
        path: (ROOT / path).read_bytes() for path in (PLUGIN, BACKEND, PROJECT, LOCK)
    }
    files = {path: data.decode() for path, data in original.items()}

    def replace(path, before, after):
        if files[path].count(before) != 1:
            raise ValueError(f"Expected one {before!r} in {path}")
        files[path] = files[path].replace(before, after)

    for key, part in zip(
        ("MAJOR", "MINOR", "REVISION", "BUILD"),
        [*version.split("."), build],
        strict=True,
    ):
        files[PLUGIN], count = re.subn(
            rf"^Info\.{key} = [0-9]+$",
            f"Info.{key} = {part}",
            files[PLUGIN],
            flags=re.M,
        )
        if count != 1:
            raise ValueError(f"Expected one Info.{key}")
    replace(BACKEND, f'"{old}"', f'"{version}"')
    replace(BACKEND, f'"{current}"', f'"{tag}"')
    replace(BACKEND, f"BACKEND_BUILD = {previous_build}", f"BACKEND_BUILD = {build}")
    # Only edit the local project entry. Never re-resolve third-party packages.
    for path in (PROJECT, LOCK):
        prefix = 'name = "styleai-server"\nversion = '
        replace(path, f'{prefix}"{old}"', f'{prefix}"{version}"')
    try:
        for path, content in files.items():
            (ROOT / path).write_bytes(content.encode())
        validate(tag)
        subprocess.run(
            [
                "uv",
                "lock",
                "--project",
                "server",
                "--check",
                "--offline",
                "--python",
                sys.executable,
            ],
            cwd=ROOT,
            check=True,
        )
    except BaseException:
        for path, data in original.items():
            (ROOT / path).write_bytes(data)
        raise
    return tag


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "tag", nargs="?", help="Expected tag (defaults to the checked-in tag)"
    )
    action.add_argument(
        "--prepare", choices=("patch", "minor", "major", "custom", "continue-rc")
    )
    parser.add_argument("--channel", choices=("stable", "rc"), default="stable")
    parser.add_argument("--custom", default="")
    args = parser.parse_args()
    if args.prepare:
        print(prepare(args.prepare, args.channel, args.custom))
    else:
        validate(args.tag or current_tag())
