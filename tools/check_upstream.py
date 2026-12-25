#!/usr/bin/env python3
"""Check or update upstream.lock.json against KoolCenter official r4s (RK3399) anchor."""

from __future__ import annotations

import argparse
import json
import re
import urllib.request
from pathlib import Path

FEED_LINE_RE = re.compile(r"^src-git\s+(\S+)\s+(\S+?)\^([0-9a-f]{40})\s*$")
VERSION_LINE_RE = re.compile(r"istoreos-(\d+\.\d+\.\d+)-(\d+)-r4s-squashfs\.img\.gz")
PATCH_SHA_RE = re.compile(r"^From\s+([0-9a-f]{40})\s+")


def fetch_text(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "fine3399-istoreos-checker/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8")


def parse_version_latest(text: str) -> tuple[str, str]:
    match = VERSION_LINE_RE.search(text)
    if not match:
        raise ValueError("Unable to parse version from r4s version.latest.v2")
    openwrt_version, stamp = match.group(1), match.group(2)
    return openwrt_version, f"{openwrt_version}-{stamp}"


def parse_feeds_buildinfo(text: str) -> list[dict[str, str]]:
    feeds: list[dict[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = FEED_LINE_RE.match(line)
        if not match:
            raise ValueError(f"Unrecognized feeds.buildinfo line: {line}")
        feeds.append({"name": match.group(1), "url": match.group(2), "commit": match.group(3)})
    if not feeds:
        raise ValueError("feeds.buildinfo returned no feeds")
    return feeds


def resolve_full_commit(short_sha: str) -> str:
    short_sha = short_sha.strip()
    if re.fullmatch(r"[0-9a-f]{40}", short_sha):
        return short_sha
    patch_head = fetch_text(f"https://github.com/istoreos/istoreos/commit/{short_sha}.patch")
    first_line = patch_head.splitlines()[0] if patch_head else ""
    match = PATCH_SHA_RE.match(first_line)
    if not match:
        raise ValueError(f"Unable to resolve full SHA for {short_sha}")
    return match.group(1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, default=Path("upstream.lock.json"))
    parser.add_argument("--update", action="store_true", help="Write updated lock file if upstream changed")
    parser.add_argument("--github-output", type=Path, default=None, help="Append key=value outputs for GitHub Actions")
    args = parser.parse_args()

    lock = json.loads(args.lock.read_text(encoding="utf-8"))
    anchor = lock["anchor"]
    base = anchor["source"].rstrip("/")

    version_text = fetch_text(f"{base}/{anchor['version_file']}")
    commit_text = fetch_text(f"{base}/{anchor['commit_file']}").strip()
    feeds_text = fetch_text(f"{base}/{anchor['feeds_file']}")

    openwrt_version, release = parse_version_latest(version_text)
    full_commit = resolve_full_commit(commit_text)
    feeds = parse_feeds_buildinfo(feeds_text)

    changed = (
        release != anchor["release"]
        or full_commit != lock["istoreos"]["commit"]
        or feeds != lock["feeds"]
    )

    print(f"Current lock: release={anchor['release']} commit={lock['istoreos']['commit'][:10]}")
    print(f"Upstream r4s: release={release} commit={full_commit[:10]}")
    print(f"Changed: {changed}")

    if changed and args.update:
        lock["anchor"]["release"] = release
        lock["anchor"]["openwrt_version"] = openwrt_version
        lock["istoreos"]["commit"] = full_commit
        lock["feeds"] = feeds
        args.lock.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
        print(f"Updated {args.lock}")

    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as fh:
            fh.write(f"changed={'true' if changed else 'false'}\n")
            fh.write(f"release={release}\n")
            fh.write(f"openwrt_version={openwrt_version}\n")
            fh.write(f"commit={full_commit}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
