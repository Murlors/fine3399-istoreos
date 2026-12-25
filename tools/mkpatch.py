#!/usr/bin/env python3
"""Generate a unified patch that creates new files inside an upstream source tree."""

from __future__ import annotations

import argparse
from pathlib import Path


def render_new_file_patch(source: Path, target_rel: str) -> str:
    content = source.read_text(encoding="utf-8")
    lines = content.splitlines(keepends=True)
    header = [
        f"--- /dev/null\n",
        f"+++ b/{target_rel}\n",
        f"@@ -0,0 +1,{len(lines)} @@\n",
    ]
    body = [f"+{line}" if line.endswith("\n") else f"+{line}\n\\ No newline at end of file\n" for line in lines]
    return "".join(header + body)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path, help="Base directory for source files")
    parser.add_argument("--out", required=True, type=Path, help="Output patch file path")
    parser.add_argument(
        "mappings",
        nargs="+",
        help="Mappings in source_rel:target_rel form",
    )
    args = parser.parse_args()

    chunks: list[str] = []
    for mapping in args.mappings:
        if ":" not in mapping:
            raise SystemExit(f"Invalid mapping (expected src:dst): {mapping}")
        src_rel, dst_rel = mapping.split(":", 1)
        src_path = args.base / src_rel
        if not src_path.is_file():
            raise SystemExit(f"Missing source file: {src_path}")
        chunks.append(render_new_file_patch(src_path, dst_rel))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("".join(chunks), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
