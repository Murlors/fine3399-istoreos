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

# Stage overlay files and stamp OpenWrt/iStoreOS release metadata to the current
# BUILD_DATE so /bin/ota recognizes ImageBuilder-repacked firmware as newer.
# OpenWrt 25.12 packages use apk v3 ADB format, so extract base-files via the
# ImageBuilder's bundled host apk binary instead of assuming gzip streams.
NEW_REV="${BUILD_DATE}-${SHORT_COMMIT}"
STAGING_FILES="$WORK_IB/.fine3399-files"
BASE_EXTRACT="$WORK_IB/.fine3399-base-files"
rm -rf "$STAGING_FILES" "$BASE_EXTRACT"
mkdir -p "$STAGING_FILES" "$BASE_EXTRACT"
cp -a "$FILES_DIR/." "$STAGING_FILES/"

BASE_FILES_PKG=$(find "$WORK_IB/packages" -type f \( -name 'base-files-*.apk' -o -name 'base-files_*.ipk' \) | LC_ALL=C sort | head -n 1 || true)
[ -n "$BASE_FILES_PKG" ] || { echo "Missing base-files package in $WORK_IB/packages" >&2; exit 1; }

APK_BIN="$WORK_IB/staging_dir/host/bin/apk"
case "$BASE_FILES_PKG" in
	*.apk)
		[ -x "$APK_BIN" ] || { echo "Missing bundled host apk binary: $APK_BIN" >&2; exit 1; }
		"$APK_BIN" extract --allow-untrusted --no-chown --destination "$BASE_EXTRACT" "$BASE_FILES_PKG"
		;;
	*.ipk)
		tar -xzf "$BASE_FILES_PKG" -C "$BASE_EXTRACT" ./data.tar.gz && tar -xzf "$BASE_EXTRACT/data.tar.gz" -C "$BASE_EXTRACT"
		;;
esac

python3 - "$BASE_EXTRACT" "$STAGING_FILES" "$NEW_REV" <<'PY'
import re
import sys
from pathlib import Path

base_dir, staging_dir, new_rev = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
release_path = base_dir / "etc/openwrt_release"
if not release_path.is_file():
    raise SystemExit(f"Extracted base-files missing etc/openwrt_release under {base_dir}")

release_text = release_path.read_text(encoding="utf-8", errors="replace")
m_rev = re.search(r"DISTRIB_REVISION='([^']*)'", release_text)
if not m_rev:
    raise SystemExit("Unable to locate DISTRIB_REVISION in extracted etc/openwrt_release")
old_rev = m_rev.group(1)

release_text = re.sub(r"DISTRIB_REVISION='[^']*'", f"DISTRIB_REVISION='{new_rev}'", release_text, count=1)
if old_rev:
    release_text = re.sub(
        r"(DISTRIB_DESCRIPTION='[^']*)" + re.escape(old_rev) + r"([^']*')",
        rf"\g<1>{new_rev}\g<2>",
        release_text,
        count=1,
    )
if f"DISTRIB_REVISION='{new_rev}'" not in release_text:
    raise SystemExit(f"Failed to stamp DISTRIB_REVISION='{new_rev}' in etc/openwrt_release")

out_release = staging_dir / "etc/openwrt_release"
out_release.parent.mkdir(parents=True, exist_ok=True)
out_release.write_text(release_text, encoding="utf-8")

# Preserve /etc/os-release -> ../usr/lib/os-release symlink by updating the target file.
os_rel_rel = "usr/lib/os-release" if (base_dir / "usr/lib/os-release").is_file() else "etc/os-release"
os_rel_src = base_dir / os_rel_rel
if os_rel_src.is_file():
    os_text = os_rel_src.read_text(encoding="utf-8", errors="replace")
    os_text = re.sub(r'BUILD_ID="[^"]*"', f'BUILD_ID="{new_rev}"', os_text, count=1)
    if old_rev:
        os_text = re.sub(
            r'(OPENWRT_RELEASE="[^"]*)' + re.escape(old_rev) + r'([^"]*")',
            rf'\g<1>{new_rev}\g<2>',
            os_text,
            count=1,
        )
    out_os = staging_dir / os_rel_rel
    out_os.parent.mkdir(parents=True, exist_ok=True)
    out_os.write_text(os_text, encoding="utf-8")

out_ver = staging_dir / "etc/openwrt_version"
out_ver.parent.mkdir(parents=True, exist_ok=True)
out_ver.write_text(f"{new_rev}\n", encoding="utf-8")
PY
rm -rf "$BASE_EXTRACT"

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

# Configure local standalone packages/ first, followed by CERNET user-space
# feeds (base/packages/luci/routing, omitting dead upstream kmods), so 2-min
# ImageBuilder repacks can add new user-space packages without a full build
# while preferring local self-built/patched packages on equal versions.
if [ -x "$APK_BIN" ]; then
	ARCH_PACKAGES=$(sed -n 's/^CONFIG_TARGET_ARCH_PACKAGES="\([^"]*\)"$/\1/p' "$WORK_IB/.config" 2>/dev/null | head -n 1 || true)
	ARCH_PACKAGES="${ARCH_PACKAGES:-aarch64_generic}"
	REPO_TMPL=$(sed -n 's/^CONFIG_VERSION_REPO="\([^"]*\)"$/\1/p' "$DIFFCONFIG" 2>/dev/null | head -n 1 || true)
	REPO_BASE="${REPO_TMPL:-https://mirrors.cernet.edu.cn/openwrt/releases/%V}"
	REPO_BASE="${REPO_BASE//%V/$OPENWRT_VERSION}"
	REPO_BASE="${REPO_BASE%/}"
	cat > "$WORK_IB/repositories" <<EOF
$WORK_IB/packages/packages.adb
${REPO_BASE}/packages/${ARCH_PACKAGES}/base/packages.adb
${REPO_BASE}/packages/${ARCH_PACKAGES}/packages/packages.adb
${REPO_BASE}/packages/${ARCH_PACKAGES}/luci/packages.adb
${REPO_BASE}/packages/${ARCH_PACKAGES}/routing/packages.adb
EOF
fi

cd "$WORK_IB"
make image \
	PROFILE="rumu3f_fine3399" \
	PACKAGES="$PACKAGES" \
	FILES="$STAGING_FILES"

ROOTFS_RELEASE=$(find "$WORK_IB/build_dir" -maxdepth 4 -path '*/root-*/etc/openwrt_release' | head -n 1 || true)
if [ -z "$ROOTFS_RELEASE" ] || ! grep -Fq "DISTRIB_REVISION='${NEW_REV}'" "$ROOTFS_RELEASE"; then
	echo "ImageBuilder rootfs DISTRIB_REVISION was not stamped to ${NEW_REV}" >&2
	exit 1
fi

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
