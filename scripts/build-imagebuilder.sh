#!/usr/bin/env bash
set -euo pipefail

# Fast firmware repacking using a prebuilt standalone iStoreOS ImageBuilder.
# Ideal for iterating on files/ overlays or toggling user-space packages (~2 min)
# without recompiling the kernel, U-Boot, or 380+ packages from source.

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
LOCK_FILE="$REPO_DIR/upstream.lock.json"
DIFFCONFIG="$REPO_DIR/configs/fine3399.diffconfig"
FILES_DIR="$REPO_DIR/files"
IB_TAR=""
WORK_IB="$REPO_DIR/build/imagebuilder"
DIST_DIR="$REPO_DIR/dist"
EXTRA_PACKAGES=""
BUILD_DATE=$(TZ=Asia/Shanghai date +%Y%m%d%H)

while [ "$#" -gt 0 ]; do
	case "$1" in
		--ib-tar) IB_TAR="$2"; shift 2 ;;
		--lock) LOCK_FILE="$2"; shift 2 ;;
		--diffconfig) DIFFCONFIG="$2"; shift 2 ;;
		--files) FILES_DIR="$2"; shift 2 ;;
		--workdir) WORK_IB="$2"; shift 2 ;;
		--dist) DIST_DIR="$2"; shift 2 ;;
		--extra-packages) EXTRA_PACKAGES="$2"; shift 2 ;;
		--build-date) BUILD_DATE="$2"; shift 2 ;;
		*) echo "Unknown argument: $1" >&2; exit 2 ;;
	esac
done

[ -f "$IB_TAR" ] || { echo "Missing standalone ImageBuilder tarball: $IB_TAR" >&2; exit 2; }
[ -f "$LOCK_FILE" ] || { echo "Missing lock file: $LOCK_FILE" >&2; exit 2; }
[ -f "$DIFFCONFIG" ] || { echo "Missing diffconfig: $DIFFCONFIG" >&2; exit 2; }

IB_TAR=$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$IB_TAR")
LOCK_FILE=$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$LOCK_FILE")
DIFFCONFIG=$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$DIFFCONFIG")
FILES_DIR=$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$FILES_DIR")
WORK_IB=$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$WORK_IB")
DIST_DIR=$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$DIST_DIR")

OPENWRT_VERSION=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["anchor"]["openwrt_version"])' "$LOCK_FILE")
ISTOREOS_COMMIT=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["istoreos"]["commit"])' "$LOCK_FILE")
ANCHOR_RELEASE=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["anchor"]["release"])' "$LOCK_FILE")
SHORT_COMMIT="${ISTOREOS_COMMIT:0:7}"

echo "==> Extracting standalone ImageBuilder: $IB_TAR"
rm -rf "$WORK_IB"
mkdir -p "$WORK_IB"
tar --zstd -xf "$IB_TAR" -C "$WORK_IB" --strip-components=1

# Stage overlay files and stamp DISTRIB_REVISION / BUILD_ID to the current
# BUILD_DATE so /bin/ota recognizes ImageBuilder-repacked firmware as newer.
STAGING_FILES="$WORK_IB/.fine3399-files"
rm -rf "$STAGING_FILES"
mkdir -p "$STAGING_FILES"
cp -a "$FILES_DIR/." "$STAGING_FILES/"
python3 - "$WORK_IB/packages" "$STAGING_FILES" "${BUILD_DATE}-${SHORT_COMMIT}" <<'PY'
import io
import re
import sys
import tarfile
import zlib
from pathlib import Path

pkg_dir, staging_dir, new_rev = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
candidates = sorted(pkg_dir.glob("base-files-*.apk")) + sorted(pkg_dir.glob("base-files_*.ipk"))
if not candidates:
    raise SystemExit(0)

raw = candidates[0].read_bytes()
targets = {"etc/openwrt_release", "etc/os-release"}
found: dict[str, str] = {}

# OpenWrt 25.12 .apk archives concatenate multiple gzip streams (control + data).
pos = 0
while pos < len(raw) and len(found) < len(targets):
    if raw[pos : pos + 2] != b"\x1f\x8b":
        break
    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        member = dec.decompress(raw[pos:])
    except zlib.error:
        break
    consumed = len(raw) - pos - len(dec.unused_data)
    if consumed <= 0:
        break
    pos += consumed
    try:
        with tarfile.open(fileobj=io.BytesIO(member), mode="r:") as tf:
            for ti in tf.getmembers():
                name = ti.name.lstrip("./")
                if name in targets and ti.isfile():
                    fh = tf.extractfile(ti)
                    if fh:
                        found[name] = fh.read().decode("utf-8", errors="replace")
    except tarfile.TarError:
        continue

for rel, text in found.items():
    if rel == "etc/openwrt_release":
        text = re.sub(r"DISTRIB_REVISION='[^']*'", f"DISTRIB_REVISION='{new_rev}'", text)
    elif rel == "etc/os-release":
        text = re.sub(r'BUILD_ID="[^"]*"', f'BUILD_ID="{new_rev}"', text)
    out = staging_dir / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
PY

# Convert fine3399.diffconfig package selections into ImageBuilder PACKAGES list.
# Disabled symbols (# CONFIG_PACKAGE_foo is not set) become '-foo' exclusions.
PACKAGES=$(python3 - "$DIFFCONFIG" "$EXTRA_PACKAGES" <<'PY'
import re
import sys
from pathlib import Path

diffcfg = Path(sys.argv[1]).read_text(encoding="utf-8")
extra = sys.argv[2].strip()
pkgs: list[str] = []
seen: set[str] = set()

for raw in diffcfg.splitlines():
    line = raw.strip()
    m_on = re.fullmatch(r"CONFIG_PACKAGE_([A-Za-z0-9_.+\-]+)=y", line)
    if m_on:
        name = m_on.group(1)
        if "_INCLUDE_" in name:
            continue
        if name not in seen:
            pkgs.append(name)
            seen.add(name)
        continue
    m_off = re.fullmatch(r"# CONFIG_PACKAGE_([A-Za-z0-9_.+\-]+) is not set", line)
    if m_off:
        name = m_off.group(1)
        if "_INCLUDE_" in name:
            continue
        token = f"-{name}"
        if token not in seen:
            pkgs.append(token)
            seen.add(token)

if extra:
    for tok in extra.split():
        if tok not in seen:
            pkgs.append(tok)
            seen.add(tok)

print(" ".join(pkgs))
PY
)

echo "==> Repacking Fine3399 image via ImageBuilder"
echo "PACKAGES: $PACKAGES"

cd "$WORK_IB"
make image \
	PROFILE="rumu3f_fine3399" \
	PACKAGES="$PACKAGES" \
	FILES="$STAGING_FILES"

OUT_DIR="$WORK_IB/bin/targets/rockchip/armv8"
IMG=$(find "$OUT_DIR" -maxdepth 1 -name '*rumu3f_fine3399-squashfs-sysupgrade.img.gz' | head -n 1 || true)
MANIFEST=$(find "$OUT_DIR" -maxdepth 1 -name '*.manifest' | head -n 1 || true)
DTB=$(find "$WORK_IB/build_dir" -maxdepth 4 -name 'image-rk3399-fine3399.dtb' | head -n 1 || true)

[ -s "$IMG" ] || { echo "Expected Fine3399 sysupgrade image not found in $OUT_DIR" >&2; exit 1; }
[ -s "$MANIFEST" ] || { echo "Expected package manifest not found in $OUT_DIR" >&2; exit 1; }

RELEASE_NAME="istoreos-${OPENWRT_VERSION}-${BUILD_DATE}-fine3399-squashfs-sysupgrade.img.gz"
rm -rf "$DIST_DIR"
mkdir -p "$DIST_DIR"
cp "$IMG" "$DIST_DIR/$RELEASE_NAME"
cp "$MANIFEST" "$DIST_DIR/packages.manifest"
if [ -n "$DTB" ] && [ -s "$DTB" ]; then
	cp "$DTB" "$DIST_DIR/rk3399-fine3399.dtb"
fi

IMG_SHA256=$(sha256sum "$DIST_DIR/$RELEASE_NAME" | awk '{print $1}')
IMG_MD5=$(md5sum "$DIST_DIR/$RELEASE_NAME" | awk '{print $1}')
IMG_SIZE=$(wc -c < "$DIST_DIR/$RELEASE_NAME" | tr -d ' ')

python3 - "$DIST_DIR/build-manifest.json" "$RELEASE_NAME" "$OPENWRT_VERSION" "$BUILD_DATE" "$ANCHOR_RELEASE" "$ISTOREOS_COMMIT" "$IMG_SHA256" "$IMG_MD5" "$IMG_SIZE" <<'PY'
import json
import sys
from pathlib import Path

out, filename, ow_ver, build_date, anchor_rel, commit, sha256, md5, size = sys.argv[1:]
payload = {
    "schema": 1,
    "board": "rumu3f_fine3399",
    "target": "rockchip/armv8",
    "build_mode": "imagebuilder",
    "version": f"{ow_ver}-{build_date}",
    "openwrt_version": ow_ver,
    "anchor_release": anchor_rel,
    "istoreos_commit": commit,
    "image": {
        "filename": filename,
        "sha256": sha256,
        "md5": md5,
        "size": int(size),
    },
}
Path(out).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
PY

(
	cd "$DIST_DIR"
	sha256sum "$RELEASE_NAME" > SHA256SUMS
)

echo "==> ImageBuilder repack complete: $DIST_DIR/$RELEASE_NAME"
