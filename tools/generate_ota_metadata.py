#!/usr/bin/env python3
"""Generate iStoreOS-compatible OTA metadata (version.latest.v2 / version.index.v2)."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def file_hashes(path: Path) -> tuple[str, str]:
    sha256 = hashlib.sha256()
    md5 = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            sha256.update(chunk)
            md5.update(chunk)
    return sha256.hexdigest(), md5.hexdigest()


def render_version_latest_v2(
    filename: str,
    sha256: str,
    md5: str,
    notes: str,
) -> str:
    return (
        f"[{filename}]({filename})\n"
        f"SHA256: {sha256}\n"
        f"MD5: {md5}\n\n"
        f"{notes.strip()}\n"
    )


def update_index(existing_text: str, version: str, max_entries: int = 10) -> str:
    entries = [line.strip() for line in existing_text.splitlines() if line.strip() and line.strip() != version]
    entries.insert(0, version)
    return "\n".join(entries[:max_entries]) + "\n"


KEY_PACKAGES = (
    "kernel",
    "fine3399-lcd",
    "luci-app-fine3399-lcd",
)


def parse_packages_manifest(path: Path) -> dict[str, str]:
    pkgs: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        if " - " in raw:
            name, ver = raw.split(" - ", 1)
            pkgs[name.strip()] = ver.strip()
    return pkgs


BUILD_MODE_LABELS = {
    "full": "源码全量编译",
    "imagebuilder": "ImageBuilder 离线重打包",
}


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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path, help="Path to dist/build-manifest.json")
    parser.add_argument("--image", required=True, type=Path, help="Path to sysupgrade.img.gz")
    parser.add_argument("--output-dir", required=True, type=Path, help="Output directory for OTA files")
    parser.add_argument("--existing-index", type=Path, default=None, help="Optional previous version.index.v2")
    parser.add_argument("--packages-manifest", type=Path, default=None, help="Optional dist/packages.manifest")
    parser.add_argument("--release-notes-out", type=Path, default=None, help="Optional Markdown release notes path")
    parser.add_argument("--notes", default="", help="Optional release notes body")
    args = parser.parse_args()

    meta = json.loads(args.manifest.read_text(encoding="utf-8"))
    version = meta["version"]
    filename = args.image.name
    sha256, md5 = file_hashes(args.image)

    notes = args.notes.strip() or (
        f"## Fine3399 iStoreOS {version}\n"
        f"- OpenWrt 基线：`{meta['openwrt_version']}`\n"
        f"- 上游质检锚点：`r4s {meta['anchor_release']}` (`{meta['istoreos_commit'][:10]}`)\n"
    )

    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "version.latest.v2").write_text(
        render_version_latest_v2(filename, sha256, md5, notes),
        encoding="utf-8",
    )

    existing_index = ""
    if args.existing_index and args.existing_index.is_file():
        existing_index = args.existing_index.read_text(encoding="utf-8")
    (args.output_dir / "version.index.v2").write_text(
        update_index(existing_index, version),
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
            render_release_notes(meta, filename, sha256, md5, pkgs, changelog=args.notes),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
