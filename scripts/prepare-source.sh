#!/usr/bin/env bash
set -euo pipefail

if [ "$(id -u)" -eq 0 ]; then
	echo "Refusing to run as root. OpenWrt/iStoreOS builds require a non-root user." >&2
	exit 2
fi

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
LOCK_FILE="$REPO_DIR/upstream.lock.json"
WORKDIR="$REPO_DIR/build/istoreos"
SKIP_FEEDS=0

while [ "$#" -gt 0 ]; do
	case "$1" in
		--lock) LOCK_FILE="$2"; shift 2 ;;
		--workdir) WORKDIR="$2"; shift 2 ;;
		--skip-feeds) SKIP_FEEDS=1; shift ;;
		*) echo "Unknown argument: $1" >&2; exit 2 ;;
	esac
done

[ -f "$LOCK_FILE" ] || { echo "Missing lock file: $LOCK_FILE" >&2; exit 2; }

ISTOREOS_URL=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["istoreos"]["url"])' "$LOCK_FILE")
ISTOREOS_BRANCH=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["istoreos"]["branch"])' "$LOCK_FILE")
ISTOREOS_COMMIT=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["istoreos"]["commit"])' "$LOCK_FILE")

mkdir -p "$(dirname "$WORKDIR")"
if [ ! -d "$WORKDIR/.git" ]; then
	git init "$WORKDIR"
	git -C "$WORKDIR" remote add origin "$ISTOREOS_URL"
fi

if ! git -C "$WORKDIR" cat-file -e "${ISTOREOS_COMMIT}^{commit}" 2>/dev/null; then
	echo "==> Fetching iStoreOS $ISTOREOS_BRANCH @ $ISTOREOS_COMMIT"
	if ! git -C "$WORKDIR" fetch --depth 1 origin "$ISTOREOS_COMMIT"; then
		git -C "$WORKDIR" fetch origin "$ISTOREOS_BRANCH"
	fi
fi

git -C "$WORKDIR" checkout --force "$ISTOREOS_COMMIT"
git -C "$WORKDIR" clean -fdx -e dl -e staging_dir -e .ccache -e .gocache -e feeds

echo "==> Writing locked feeds.conf"
python3 - "$LOCK_FILE" "$REPO_DIR/packages" "$WORKDIR/feeds.conf" <<'PY'
import json
import sys
from pathlib import Path

lock_path, local_pkgs, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
data = json.load(open(lock_path, encoding="utf-8"))
lines = [
    "# Generated from upstream.lock.json by scripts/prepare-source.sh",
]
for feed in data["feeds"]:
    lines.append(f"src-git {feed['name']} {feed['url']}^{feed['commit']}")
lines.append(f"src-link fine3399 {Path(local_pkgs).resolve()}")
Path(out_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
PY

if [ "$SKIP_FEEDS" -eq 0 ]; then
	echo "==> Updating and installing locked feeds"
	(
		cd "$WORKDIR"
		./scripts/feeds update -a
		./scripts/feeds install -a
	)
fi

echo "==> Source tree ready at $WORKDIR ($ISTOREOS_COMMIT)"
