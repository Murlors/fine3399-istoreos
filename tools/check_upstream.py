#!/usr/bin/env python3
"""Check or update upstream.lock.json against KoolCenter official r4s (RK3399) anchor."""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

FEED_LINE_RE = re.compile(r"^src-git\s+(\S+)\s+(\S+?)\^([0-9a-f]{40})\s*$")
VERSION_LINE_RE = re.compile(r"istoreos-(\d+\.\d+\.\d+)-(\d+)-r4s-squashfs\.img\.gz")
PATCH_SHA_RE = re.compile(r"^From\s+([0-9a-f]{40})\s+")
GITHUB_REPO_RE = re.compile(r"^https://github\.com/([^/]+/[^/]+?)(?:\.git)?/?$")
HEADER_LINE_RE = re.compile(r"^(?:\[[^\]]+\]\([^)]+\)|(?:SHA256|MD5):\s*\S+)\s*$", re.IGNORECASE)


def fetch_text(
    url: str,
    timeout: int = 30,
    headers: dict[str, str] | None = None,
    retries: int = 3,
) -> str:
    req_headers = {"User-Agent": "fine3399-istoreos-checker/1.0"}
    if headers:
        req_headers.update(headers)
    if url.startswith("https://api.github.com/"):
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if token and "Authorization" not in req_headers:
            req_headers["Authorization"] = f"Bearer {token}"

    last_err: Exception | None = None
    for attempt in range(1, max(1, retries) + 1):
        req = urllib.request.Request(url, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code not in (429, 500, 502, 503, 504) or attempt >= retries:
                raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            if attempt >= retries:
                raise
        time.sleep(attempt)
    assert last_err is not None
    raise last_err


def parse_version_latest(text: str) -> tuple[str, str]:
    match = VERSION_LINE_RE.search(text)
    if not match:
        raise ValueError("Unable to parse version from r4s version.latest.v2")
    openwrt_version, stamp = match.group(1), match.group(2)
    return openwrt_version, f"{openwrt_version}-{stamp}"


def extract_version_notes(text: str) -> str:
    """Strip leading download link/checksum lines and neutralize @mentions."""
    lines = text.splitlines()
    idx = 0
    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped or HEADER_LINE_RE.match(stripped):
            idx += 1
            continue
        break
    notes = "\n".join(lines[idx:]).strip()
    return re.sub(
        r"(?<![A-Za-z0-9_./])@([A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)",
        r"`@\1`",
        notes,
    )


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
    api_url = f"https://api.github.com/repos/istoreos/istoreos/commits/{short_sha}"
    try:
        sha = fetch_text(api_url, headers={"Accept": "application/vnd.github.sha"}).strip()
        if re.fullmatch(r"[0-9a-f]{40}", sha):
            return sha
    except Exception:
        pass
    patch_head = fetch_text(f"https://github.com/istoreos/istoreos/commit/{short_sha}.patch")
    first_line = patch_head.splitlines()[0] if patch_head else ""
    match = PATCH_SHA_RE.match(first_line)
    if not match:
        raise ValueError(f"Unable to resolve full SHA for {short_sha}")
    return match.group(1)


def github_compare_url(repo_url: str, old_sha: str, new_sha: str) -> str | None:
    match = GITHUB_REPO_RE.match(repo_url.strip())
    if not match or not old_sha or not new_sha or old_sha == new_sha:
        return None
    return f"https://github.com/{match.group(1)}/compare/{old_sha[:10]}...{new_sha[:10]}"


def render_pr_body(
    old_lock: dict[str, object],
    new_lock: dict[str, object],
    version_text: str,
) -> str:
    old_anchor = old_lock["anchor"]
    new_anchor = new_lock["anchor"]
    old_os = old_lock["istoreos"]
    new_os = new_lock["istoreos"]

    old_commit = str(old_os["commit"])
    new_commit = str(new_os["commit"])
    commit_line = f"`{old_commit[:10]}` → `{new_commit[:10]}`"
    compare = github_compare_url(str(new_os["url"]), old_commit, new_commit)
    if compare:
        commit_line += f"（[查看提交对比]({compare})）"
    elif old_commit == new_commit:
        commit_line = f"`{new_commit[:10]}`（主仓无变更）"

    lines = [
        "检测到 KoolCenter 官方 RK3399（`r4s`）在 `istoreos-25.12` 发布了新的质检锚点：",
        "",
        f"- **发布版本**：`{old_anchor['release']}` → `{new_anchor['release']}`",
        f"- **OpenWrt 基线**：`{old_anchor['openwrt_version']}` → `{new_anchor['openwrt_version']}`",
        f"- **主仓提交**：{commit_line}",
    ]

    old_feeds = {f["name"]: f for f in old_lock["feeds"]}
    new_feeds = {f["name"]: f for f in new_lock["feeds"]}
    feed_rows: list[str] = []
    for name, nf in new_feeds.items():
        of = old_feeds.get(name)
        if of is None:
            feed_rows.append(f"| `{name}` | 新增 `{nf['commit'][:10]}` |")
        elif of["commit"] != nf["commit"] or of["url"] != nf["url"]:
            diff_str = f"`{of['commit'][:10]}` → `{nf['commit'][:10]}`"
            fcmp = github_compare_url(nf["url"], of["commit"], nf["commit"]) if of["url"] == nf["url"] else None
            if fcmp:
                diff_str += f"（[对比]({fcmp})）"
            feed_rows.append(f"| `{name}` | {diff_str} |")
    for name, of in old_feeds.items():
        if name not in new_feeds:
            feed_rows.append(f"| `{name}` | 移除（原 `{of['commit'][:10]}`） |")

    lines.extend(["", "### Feeds 变更", ""])
    if feed_rows:
        lines.extend(["| Feed | 变更 |", "| --- | --- |", *feed_rows])
    else:
        lines.append("15 个 feeds 均无提交变更。")

    upstream_notes = extract_version_notes(version_text)
    if upstream_notes:
        lines.extend(["", "### 上游发布说明（`r4s version.latest.v2`）", "", upstream_notes])

    lines.extend([
        "",
        "### 合并后操作",
        "",
        "确认变更无异常并合并本 PR 后，前往 Actions 手动触发 **Build Fine3399 iStoreOS**（选择 `build_scope=full`，默认 `publish_release=true` 校验通过后自动发版并更新 OTA）。",
    ])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, default=Path("upstream.lock.json"))
    parser.add_argument("--update", action="store_true", help="Write updated lock file if upstream changed")
    parser.add_argument("--github-output", type=Path, default=None, help="Append key=value outputs for GitHub Actions")
    parser.add_argument("--pr-body-out", type=Path, default=None, help="Write Markdown PR body summary to path")
    args = parser.parse_args()

    old_lock = json.loads(args.lock.read_text(encoding="utf-8"))
    lock = copy.deepcopy(old_lock)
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

    lock["anchor"]["release"] = release
    lock["anchor"]["openwrt_version"] = openwrt_version
    lock["istoreos"]["commit"] = full_commit
    lock["feeds"] = feeds

    if changed and args.update:
        args.lock.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
        print(f"Updated {args.lock}")

    if args.pr_body_out:
        args.pr_body_out.parent.mkdir(parents=True, exist_ok=True)
        args.pr_body_out.write_text(render_pr_body(old_lock, lock, version_text), encoding="utf-8")

    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as fh:
            fh.write(f"changed={'true' if changed else 'false'}\n")
            fh.write(f"release={release}\n")
            fh.write(f"openwrt_version={openwrt_version}\n")
            fh.write(f"commit={full_commit}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
