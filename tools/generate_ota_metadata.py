#!/usr/bin/env python3
"""Generate and sync iStoreOS OTA metadata (version.latest.v2, version.index.v2, ota.footer.html)."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

DEFAULT_REPO = "Murlors/fine3399-istoreos"
# Match official KoolCenter r4s: keep only the latest version in version.index.v2
# so upstream /bin/ota avoids empty historical ChangeLog stubs and the broken
# `$OTA_URL_BASE/` More link, while ota.footer.html links to GitHub Releases.
DEFAULT_MAX_INDEX_ENTRIES = 1

# Trailing metadata/download sections already shown in version.latest.v2's
# header or meant for the full GitHub Release web page.
SKIPPED_SECTIONS = (
    "固件信息",
    "关键组件版本",
    "升级与下载",
    "刷机工具与依赖下载",
)

KEY_PACKAGES = (
    "kernel",
    "fine3399-lcd",
    "luci-app-fine3399-lcd",
)

BUILD_MODE_LABELS = {
    "full": "源码全量编译",
    "imagebuilder": "ImageBuilder 离线重打包",
}

ALERT_RE = re.compile(r"^>\s*\[!(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$", re.IGNORECASE)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
HR_RE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
BOLD_RE = re.compile(r"\*\*([^*]+)\*\*|__([^_]+)__")
CODE_RE = re.compile(r"`([^`]+)`")
HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
VERSION_IN_FILENAME_RE = re.compile(r"istoreos-(\d+\.\d+\.\d+-\d+)-fine3399-")


def file_hashes(path: Path) -> tuple[str, str]:
    sha256 = hashlib.sha256()
    md5 = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            sha256.update(chunk)
            md5.update(chunk)
    return sha256.hexdigest(), md5.hexdigest()


def strip_inline_markdown(line: str) -> str:
    line = LINK_RE.sub(r"\1", line)
    line = BOLD_RE.sub(lambda m: m.group(1) or m.group(2) or "", line)
    line = CODE_RE.sub(r"\1", line)
    line = HTML_TAG_RE.sub("", line)
    return line


def markdown_to_ota_plain_text(markdown: str) -> str:
    """Convert GitHub Release Markdown into clean plain text for /bin/ota <pre>."""
    cleaned = re.sub(r"<!--.*?-->", "", markdown, flags=re.DOTALL)
    out: list[str] = []
    in_code_block = False
    skip_until_level: int | None = None

    for raw in cleaned.splitlines():
        line = raw.rstrip()

        if line.strip().startswith("```"):
            if skip_until_level is None:
                in_code_block = not in_code_block
            continue

        if in_code_block:
            if skip_until_level is None:
                out.append("  " + line)
            continue

        heading = HEADING_RE.match(line.strip())
        if heading:
            level = len(heading.group(1))
            title = strip_inline_markdown(heading.group(2)).strip()
            if skip_until_level is not None and level <= skip_until_level:
                skip_until_level = None
            if any(token in title for token in SKIPPED_SECTIONS):
                skip_until_level = level
                continue
            if skip_until_level is not None:
                continue
            if out and out[-1] != "":
                out.append("")
            out.append(title if level <= 2 else f"【{title}】")
            continue

        if skip_until_level is not None:
            continue

        if HR_RE.match(line):
            continue
        if ALERT_RE.match(line.strip()):
            continue

        if line.startswith(">"):
            line = re.sub(r"^>\s?", "", line)

        plain = strip_inline_markdown(line).rstrip()
        if not plain.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(plain)

    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def render_version_latest_v2(
    filename: str,
    sha256: str,
    md5: str,
    notes: str,
) -> str:
    body = markdown_to_ota_plain_text(notes)
    header = (
        f"[{filename}]({filename})\n"
        f"SHA256: {sha256}\n"
        f"MD5: {md5}\n"
    )
    if body:
        return f"{header}\n{body}\n"
    return header


def parse_version_latest_header(text: str) -> tuple[str, str, str]:
    """Extract (filename, sha256, md5) from an existing version.latest.v2."""
    lines = [line.strip() for line in text.splitlines()]
    if len(lines) < 3:
        raise ValueError("Existing version.latest.v2 has fewer than 3 header lines")
    link_match = re.fullmatch(r"\[([^\]]+)\]\(([^)]+)\)", lines[0])
    if not link_match:
        raise ValueError(f"Invalid first line in version.latest.v2: {lines[0]!r}")
    filename = link_match.group(2).strip()
    sha_match = re.fullmatch(r"SHA256:\s*([0-9a-fA-F]{64})", lines[1])
    md5_match = re.fullmatch(r"MD5:\s*([0-9a-fA-F]{32})", lines[2])
    if not sha_match or not md5_match:
        raise ValueError("Invalid SHA256/MD5 lines in version.latest.v2")
    return filename, sha_match.group(1).lower(), md5_match.group(1).lower()


def extract_version_from_filename(filename: str) -> str | None:
    match = VERSION_IN_FILENAME_RE.search(filename)
    return match.group(1) if match else None


def update_index(
    existing_text: str,
    version: str | None = None,
    max_entries: int = DEFAULT_MAX_INDEX_ENTRIES,
) -> str:
    entries: list[str] = []
    seen: set[str] = set()
    if version:
        v = version.strip().lstrip("v")
        if v:
            entries.append(v)
            seen.add(v)
    for raw in existing_text.splitlines():
        item = raw.strip().lstrip("v")
        if item and item not in seen:
            entries.append(item)
            seen.add(item)
    return "\n".join(entries[:max_entries]) + ("\n" if entries else "")


def render_ota_footer_html(repo: str = DEFAULT_REPO) -> str:
    repo = repo.strip().strip("/")
    url = f"https://github.com/{repo}/releases"
    return f'<p><a href="{url}" target="_blank">More (查看全部版本与完整更新日志)</a></p>\n'


def parse_packages_manifest(path: Path) -> dict[str, str]:
    pkgs: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        if " - " in raw:
            name, ver = raw.split(" - ", 1)
            pkgs[name.strip()] = ver.strip()
    return pkgs


def render_release_notes(
    meta: dict[str, object],
    filename: str,
    sha256: str,
    md5: str,
    packages: dict[str, str],
    changelog: str = "",
) -> str:
    mode_raw = str(meta.get("build_mode", "full"))
    mode_label = BUILD_MODE_LABELS.get(mode_raw, mode_raw)
    commit = str(meta["istoreos_commit"])[:10]
    lines = [f"## Fine3399 iStoreOS `{meta['version']}`", ""]
    if changelog.strip():
        lines.extend(["### 更新内容", "", changelog.strip(), "", "### 固件信息", ""])
    lines.extend([
        f"- **固件文件**：`{filename}`",
        f"- **OpenWrt 基线**：`{meta['openwrt_version']}`",
        f"- **上游质检锚点**：`r4s {meta['anchor_release']}` (`{commit}`)",
        f"- **构建方式**：{mode_label}",
        f"- **SHA256**：`{sha256}`",
        f"- **MD5**：`{md5}`",
    ])
    rows = [(k, packages[k]) for k in KEY_PACKAGES if k in packages]
    if rows:
        lines.extend(["", "### 关键组件版本", "", "| 软件包 | 版本 |", "| --- | --- |"])
        for name, ver in rows:
            lines.append(f"| `{name}` | `{ver}` |")
    return "\n".join(lines) + "\n"


def read_notes_arg(notes: str, notes_file: Path | None) -> str:
    if notes_file is not None:
        return notes_file.read_text(encoding="utf-8")
    return notes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sync-ota", action="store_true", help="Sync OTA metadata from an existing version.latest.v2 and formal Release notes")
    parser.add_argument("--existing-latest", type=Path, default=None, help="Existing version.latest.v2 (required with --sync-ota)")
    parser.add_argument("--manifest", type=Path, default=None, help="Path to dist/build-manifest.json")
    parser.add_argument("--image", type=Path, default=None, help="Path to sysupgrade.img.gz")
    parser.add_argument("--output-dir", required=True, type=Path, help="Output directory for OTA files")
    parser.add_argument("--existing-index", type=Path, default=None, help="Optional previous version.index.v2")
    parser.add_argument("--packages-manifest", type=Path, default=None, help="Optional dist/packages.manifest")
    parser.add_argument("--release-notes-out", type=Path, default=None, help="Optional Markdown release notes path")
    parser.add_argument("--notes", default="", help="Optional release notes body (Markdown or plain text)")
    parser.add_argument("--notes-file", type=Path, default=None, help="Optional file containing release notes body")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub repository (owner/name) for ota.footer.html link")
    parser.add_argument("--max-index-entries", type=int, default=DEFAULT_MAX_INDEX_ENTRIES, help="Max entries in version.index.v2 (default: 1, matching official r4s)")
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    raw_notes = read_notes_arg(args.notes, args.notes_file)

    if args.sync_ota:
        if not args.existing_latest or not args.existing_latest.is_file():
            raise SystemExit("--sync-ota requires --existing-latest pointing to an existing version.latest.v2")
        filename, sha256, md5 = parse_version_latest_header(
            args.existing_latest.read_text(encoding="utf-8")
        )
        ota_version = extract_version_from_filename(filename)

        existing_index = ""
        if args.existing_index and args.existing_index.is_file():
            existing_index = args.existing_index.read_text(encoding="utf-8")

        (args.output_dir / "version.latest.v2").write_text(
            render_version_latest_v2(filename, sha256, md5, raw_notes),
            encoding="utf-8",
        )
        (args.output_dir / "version.index.v2").write_text(
            update_index(existing_index, version=ota_version, max_entries=args.max_index_entries),
            encoding="utf-8",
        )
        (args.output_dir / "ota.footer.html").write_text(
            render_ota_footer_html(args.repo),
            encoding="utf-8",
        )
        return 0

    if not args.manifest or not args.image:
        raise SystemExit("Build publish mode requires --manifest and --image")

    meta = json.loads(args.manifest.read_text(encoding="utf-8"))
    version = str(meta["version"])
    filename = args.image.name
    sha256, md5 = file_hashes(args.image)

    default_summary = (
        f"Fine3399 iStoreOS {version}\n"
        f"- OpenWrt 基线：{meta['openwrt_version']}\n"
        f"- 上游质检锚点：r4s {meta['anchor_release']} ({str(meta['istoreos_commit'])[:10]})\n"
    )
    ota_notes = (
        f"Fine3399 iStoreOS {version}\n\n{raw_notes.strip()}\n"
        if raw_notes.strip()
        else default_summary
    )

    (args.output_dir / "version.latest.v2").write_text(
        render_version_latest_v2(filename, sha256, md5, ota_notes),
        encoding="utf-8",
    )

    existing_index = ""
    if args.existing_index and args.existing_index.is_file():
        existing_index = args.existing_index.read_text(encoding="utf-8")
    (args.output_dir / "version.index.v2").write_text(
        update_index(existing_index, version=version, max_entries=args.max_index_entries),
        encoding="utf-8",
    )
    (args.output_dir / "ota.footer.html").write_text(
        render_ota_footer_html(args.repo),
        encoding="utf-8",
    )

    if args.release_notes_out:
        pkgs = (
            parse_packages_manifest(args.packages_manifest)
            if args.packages_manifest and args.packages_manifest.is_file()
            else {}
        )
        args.release_notes_out.parent.mkdir(parents=True, exist_ok=True)
        args.release_notes_out.write_text(
            render_release_notes(meta, filename, sha256, md5, pkgs, changelog=raw_notes),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
