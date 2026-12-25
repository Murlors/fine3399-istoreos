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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path, help="Path to dist/build-manifest.json")
    parser.add_argument("--image", required=True, type=Path, help="Path to sysupgrade.img.gz")
    parser.add_argument("--output-dir", required=True, type=Path, help="Output directory for OTA files")
    parser.add_argument("--existing-index", type=Path, default=None, help="Optional previous version.index.v2")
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
