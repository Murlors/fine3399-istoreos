#!/usr/bin/env bash
set -euo pipefail

if [ "$(id -u)" -eq 0 ]; then
	echo "Refusing to build as root." >&2
	exit 2
fi

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
LOCK_FILE="$REPO_DIR/upstream.lock.json"
WORKDIR="$REPO_DIR/build/istoreos"
DIST_DIR="$REPO_DIR/dist"
JOBS=$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4)
USE_CCACHE=0
TOOLCHAIN_ONLY=0
SKIP_TOOLCHAIN=0
BOARD_ONLY=0
DEFCONFIG_ONLY=0
SKIP_FAST_FAIL=0
WITH_IMAGEBUILDER=0
DDR_DIAG=0
DDR_DIAG_PMIC=0
IB_OUT=""
BUILD_DATE=$(TZ=Asia/Shanghai date +%Y%m%d%H)

while [ "$#" -gt 0 ]; do
	case "$1" in
		--lock) LOCK_FILE="$2"; shift 2 ;;
		--workdir) WORKDIR="$2"; shift 2 ;;
		--dist) DIST_DIR="$2"; shift 2 ;;
		--jobs) JOBS="$2"; shift 2 ;;
		--ccache) USE_CCACHE=1; shift ;;
		--toolchain-only) TOOLCHAIN_ONLY=1; shift ;;
		--skip-toolchain) SKIP_TOOLCHAIN=1; shift ;;
		--board-only) BOARD_ONLY=1; shift ;;
		--defconfig-only) DEFCONFIG_ONLY=1; shift ;;
		--skip-fast-fail) SKIP_FAST_FAIL=1; shift ;;
		--with-imagebuilder) WITH_IMAGEBUILDER=1; shift ;;
		--ddr-diag) DDR_DIAG=1; shift ;;
		--ddr-diag-pmic) DDR_DIAG=1; DDR_DIAG_PMIC=1; shift ;;
		--imagebuilder-out) IB_OUT="$2"; shift 2 ;;
		--build-date) BUILD_DATE="$2"; shift 2 ;;
		*) echo "Unknown argument: $1" >&2; exit 2 ;;
	esac
done

[ -d "$WORKDIR" ] || { echo "Missing prepared workdir: $WORKDIR" >&2; exit 2; }
[ -f "$LOCK_FILE" ] || { echo "Missing lock file: $LOCK_FILE" >&2; exit 2; }

# Resolve CLI paths to absolute paths before cd "$WORKDIR" so relative
# --workdir/--dist/--lock flags work reliably throughout the script.
WORKDIR=$(CDPATH= cd -- "$WORKDIR" && pwd)
LOCK_FILE=$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$LOCK_FILE")
DIST_DIR=$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$DIST_DIR")
if [ -n "$IB_OUT" ]; then
	IB_OUT=$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$IB_OUT")
fi

OPENWRT_VERSION=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["anchor"]["openwrt_version"])' "$LOCK_FILE")
ISTOREOS_COMMIT=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["istoreos"]["commit"])' "$LOCK_FILE")
ANCHOR_RELEASE=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["anchor"]["release"])' "$LOCK_FILE")
SHORT_COMMIT="${ISTOREOS_COMMIT:0:7}"
FINE3399_REPO_REV=$(git -C "$REPO_DIR" rev-parse --short=7 HEAD 2>/dev/null || echo "nogit")
if [ "$FINE3399_REPO_REV" != "nogit" ] && [ -n "$(git -C "$REPO_DIR" status --porcelain 2>/dev/null || true)" ]; then
	FINE3399_REPO_REV="${FINE3399_REPO_REV}-dirty"
fi

cd "$WORKDIR"

# Stamp OpenWrt's top-level `version` file so scripts/getver.sh sets
# DISTRIB_REVISION="${BUILD_DATE}-${SHORT_COMMIT}", matching iStoreOS OTA
# version.latest.v2 / version.index.v2 comparisons in /bin/ota.
if [ "$TOOLCHAIN_ONLY" -eq 0 ]; then
	printf '%s-%s\n' "$BUILD_DATE" "$SHORT_COMMIT" > "$WORKDIR/version"
fi

# Print the tail of the latest OpenWrt BUILD_LOG error files before retrying.
dump_recent_errors() {
	if [ -d logs ]; then
		echo "==> Recent BUILD_LOG error summaries:" >&2
		find logs -name 'error.txt' -exec head -n 40 {} + >&2 || true
		local newest
		newest=$(find logs -type f -name '*.txt' ! -name 'error.txt' -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -n 3 | awk '{print $2}' || true)
		for f in $newest; do
			echo "--- tail -n 40 $f ---" >&2
			tail -n 40 "$f" >&2 || true
		done
	fi
}

run_download() {
	local label="$1"
	local dl_jobs="$2"
	shift 2
	echo "==> Downloading $label (-j$dl_jobs)"
	if ! make "$@" -j"$dl_jobs"; then
		echo "==> Download for $label failed; retrying single-threaded (-j1 V=s)" >&2
		make "$@" -j1 V=s
	fi
}

run_make() {
	local label="$1"
	shift
	echo "==> $label (-j$JOBS)"
	if ! make "$@" -j"$JOBS" BUILD_LOG=1; then
		echo "==> $label failed in parallel; dumping logs and retrying -j1 V=s" >&2
		dump_recent_errors
		make "$@" -j1 V=s BUILD_LOG=1
	fi
}

echo "==> Ensuring local fine3399 feed is installed"
./scripts/feeds update fine3399
./scripts/feeds install -a -p fine3399

echo "==> Expanding configs/fine3399.diffconfig"
cp "$REPO_DIR/configs/fine3399.diffconfig" .config
if [ "$USE_CCACHE" -eq 1 ]; then
	# OpenWrt's CONFIG_CCACHE depends on CONFIG_DEVEL; without it defconfig strips CCACHE.
	# Also pin OpenWrt's Go build cache dir so .gocache is actually populated & reused.
	printf '\nCONFIG_DEVEL=y\nCONFIG_CCACHE=y\nCONFIG_GOLANG_BUILD_CACHE_DIR="%s/.gocache"\n' "$WORKDIR" >> .config
fi
if [ "$WITH_IMAGEBUILDER" -eq 1 ]; then
	printf '\nCONFIG_IB=y\nCONFIG_IB_STANDALONE=y\n' >> .config
fi
make defconfig

echo "==> Checking core board and iStoreOS config invariants"
missing_syms=()
for sym in \
	"CONFIG_TARGET_rockchip_armv8_DEVICE_rumu3f_fine3399=y" \
	"CONFIG_TARGET_ROOTFS_SQUASHFS=y" \
	"CONFIG_IMAGEOPT=y" \
	"CONFIG_VERSIONOPT=y" \
	'CONFIG_VERSION_REPO="https://mirrors.cernet.edu.cn/openwrt/releases/%V"' \
	"CONFIG_PACKAGE_kmod-fine3399-st7735s=y" \
	"CONFIG_PACKAGE_fine3399-lcd=y" \
	"CONFIG_PACKAGE_luci-app-fine3399-lcd=y" \
	"CONFIG_PACKAGE_luci-app-store=y" \
	"CONFIG_PACKAGE_luci-app-quickstart=y"; do
	if ! grep -Fxq "$sym" .config; then
		missing_syms+=("$sym")
	fi
done

if [ "${#missing_syms[@]}" -gt 0 ]; then
	echo "Expected core symbol(s) missing after defconfig: ${missing_syms[*]}" >&2
	echo "--- package/feeds/store & linkease_nas_luci ---" >&2
	ls -la package/feeds/store package/feeds/linkease_nas_luci >&2 || true
	echo "--- matching lines in .config ---" >&2
	grep -E 'PACKAGE_(luci-app-store|luci-app-quickstart|luci-lib-taskd|luci-lib-xterm|taskd|tar|libuci-lua|script-utils|coreutils|fine3399)' .config >&2 || true
	echo "--- Kconfig stanzas in tmp/.config-package.in ---" >&2
	for pkg in PACKAGE_luci-app-store PACKAGE_luci-app-quickstart PACKAGE_luci-lib-taskd PACKAGE_taskd; do
		awk -v sym="$pkg" '$0 ~ "^[[:space:]]*(menu)?config " sym "$"{p=1} p{print; if (/^[[:space:]]*$/) p=0}' tmp/.config-package.in >&2 || true
	done
	exit 1
fi

if [ "$DEFCONFIG_ONLY" -eq 1 ]; then
	echo "==> Defconfig invariant check passed"
	exit 0
fi

if [ "$TOOLCHAIN_ONLY" -eq 1 ]; then
	echo "==> Downloading and installing tools + toolchain (-j$JOBS)"
	# toolchain/gcc/initial and toolchain/gcc/final share the same tarball,
	# so toolchain/download must run sequentially (-j1) to avoid a dl/ race.
	run_download "host tools sources" 8 tools/download
	run_download "toolchain sources" 1 toolchain/download
	run_make "Build and install host tools" tools/install
	run_make "Build and install target toolchain" toolchain/install

	# `make toolchain/install` runs the subdir install directly without
	# going through top-level `$(toolchain/stamp-compile)`. Create the exact
	# stamp file here so restored caches pass stamp verification cleanly.
	for tc_dir in staging_dir/toolchain-*; do
		[ -d "$tc_dir" ] || continue
		mkdir -p "$tc_dir/stamp"
		touch "$tc_dir/stamp/.toolchain_compile"
	done
	exit 0
fi

# Restore-aware toolchain bypass: verifies real binaries & stamps, ensures
# build_dir/*/stamp skeletons exist, and refreshes stamp mtimes AFTER defconfig
# so OpenWrt's timestamp.pl does not trigger a full toolchain rebuild.
if [ "$SKIP_TOOLCHAIN" -eq 1 ]; then
	tc_ready=1
	[ -x staging_dir/host/bin/mkimage ] || tc_ready=0
	[ -f staging_dir/host/stamp/.mkimage_installed ] || tc_ready=0
	ls staging_dir/toolchain-*/stamp/.gcc_final_installed >/dev/null 2>&1 || tc_ready=0
	ls staging_dir/toolchain-*/bin/*-gcc >/dev/null 2>&1 || tc_ready=0

	if [ "$tc_ready" -eq 1 ]; then
		echo "==> Restored toolchain cache verified; preparing build_dir skeletons and stamps"
		if [ "$USE_CCACHE" -eq 1 ] && [ ! -x staging_dir/host/bin/ccache ] && command -v ccache >/dev/null 2>&1; then
			ln -sf "$(command -v ccache)" staging_dir/host/bin/ccache
		fi
		mkdir -p build_dir/host/stamp build_dir/hostpkg staging_dir/hostpkg/stamp
		for tdir in staging_dir/target-*; do
			[ -d "$tdir" ] || continue
			mkdir -p "build_dir/$(basename "$tdir")/stamp" "$tdir/stamp"
			touch "$tdir/.prepared"
		done
		touch staging_dir/host/.prepared
		for tc_dir in staging_dir/toolchain-*; do
			[ -d "$tc_dir" ] || continue
			mkdir -p "$tc_dir/stamp"
			touch "$tc_dir/stamp/.toolchain_compile"
			[ -f "$tc_dir/info.mk" ] && touch "$tc_dir/info.mk"
		done
		find staging_dir/host/stamp staging_dir/toolchain-*/stamp -type f -exec touch {} +

		# Keep $(BUILD_DIR)/.prepared intact while skipping tools/toolchain stamp re-checks.
		sed -i.bak \
			-e 's|^$(target/stamp-compile):.*|$(target/stamp-compile): $(BUILD_DIR)/.prepared|' \
			-e 's|^prepare: .config.*|prepare: .config|' \
			Makefile
		rm -f Makefile.bak
	else
		echo "==> Toolchain cache incomplete; falling back to full tools + toolchain compile"
	fi
fi

# Restore-aware hostpkg cache: if staging_dir/hostpkg was restored alongside its
# saved build_dir/hostpkg stamp manifest, recreate the empty stamp files in
# strict topological order (.prepared* < .configured < .built < stamp/.*_installed)
# so OpenWrt skips recompiling all 33 host packages (golang, python3, gettext, samba4).
if [ -s staging_dir/hostpkg/.hostpkg-stamps.list ] && \
	ls staging_dir/hostpkg/stamp/.*_installed >/dev/null 2>&1; then
	echo "==> Restored hostpkg cache detected; hydrating hostpkg stamps"
	python3 - staging_dir/hostpkg/.hostpkg-stamps.list <<'PY'
import os
import sys
import time
from pathlib import Path

stamp_list = Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()
groups: dict[str, list[Path]] = {"prepared": [], "configured": [], "built": []}
for raw in stamp_list:
    rel = raw.strip()
    if not rel or not rel.startswith("build_dir/hostpkg/"):
        continue
    p = Path(rel)
    name = p.name
    if name.startswith(".prepared"):
        groups["prepared"].append(p)
    elif name == ".configured":
        groups["configured"].append(p)
    elif name == ".built":
        groups["built"].append(p)

base = time.time()
for offset, key in ((0, "prepared"), (1, "configured"), (2, "built")):
    ts = base + offset
    for p in groups[key]:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
        os.utime(p, (ts, ts))

installed_ts = base + 3
stamp_dir = Path("staging_dir/hostpkg/stamp")
if stamp_dir.is_dir():
    for p in stamp_dir.iterdir():
        if p.is_file():
            os.utime(p, (installed_ts, installed_ts))
print(
    f"Hydrated hostpkg stamps: prepared={len(groups['prepared'])}, "
    f"configured={len(groups['configured'])}, built={len(groups['built'])}"
)
PY
fi

# Download sources up front:
# - Full mode downloads everything and marks .dl-complete so CI can persist dl/
#   even if a later compilation step fails.
# - Board-only mode only prefetches kernel + TF-A + U-Boot to keep iteration fast.
if [ "$BOARD_ONLY" -eq 1 ]; then
	run_download "board sources (kernel, TF-A, U-Boot)" 4 \
		target/linux/download \
		package/boot/arm-trusted-firmware-rockchip/download \
		package/boot/uboot-rockchip/download
else
	run_download "all selected package sources" 8 download
	find dl -size -1024c -exec ls -l {} \;
	touch "$WORKDIR/.dl-complete"
fi

# Fast-fail Fine3399 board stage: compile kernel+DTS, TF-A+U-Boot, and our
# three local hardware packages FIRST so board regressions fail in minutes
# instead of after building Docker/Samba/LuCI.
if [ "$BOARD_ONLY" -eq 1 ] || [ "$SKIP_FAST_FAIL" -eq 0 ]; then
	run_make "Board stage 1/3: Linux 6.12 kernel, DTS, and rockchip kmods" \
		target/linux/compile
	run_make "Board stage 1b/3: Fine3399 Linux DTB (image-rk3399-fine3399.dtb)" \
		target/linux/dtb

	# Verify RK3399 VOP1 actually made it into the kernel config and rockchipdrm.ko
	# (guards against stale tmp/info/.packageinfo-kernel_linux dropping CONFIG_ROCKCHIP_VOP=y).
	LINUX_CFG=$(find "$WORKDIR/build_dir" -maxdepth 4 -path '*/linux-rockchip_armv8/linux-*/.config' | head -n 1 || true)
	DRM_KO=$(find "$WORKDIR/build_dir" -maxdepth 9 -path '*/linux-rockchip_armv8/linux-*/drivers/gpu/drm/rockchip/rockchipdrm.ko' | head -n 1 || true)
	[ -f "$LINUX_CFG" ] || { echo "Compiled Linux .config not found under $WORKDIR/build_dir" >&2; exit 1; }
	[ -f "$DRM_KO" ] || { echo "Compiled rockchipdrm.ko not found under $WORKDIR/build_dir" >&2; exit 1; }
	for ksym in \
		'CONFIG_ROCKCHIP_VOP=y' \
		'CONFIG_IKCONFIG=y' \
		'CONFIG_IKCONFIG_PROC=y' \
		'CONFIG_MEMTEST=y'; do
		if ! grep -Fxq "$ksym" "$LINUX_CFG"; then
			echo "$ksym missing from compiled kernel config: $LINUX_CFG" >&2
			exit 1
		fi
	done
	if ! LC_ALL=C grep -aFq 'vop_platform_driver' "$DRM_KO"; then
		echo "RK3399 vop_platform_driver missing from compiled rockchipdrm.ko: $DRM_KO" >&2
		exit 1
	fi
	STMMAC_OBJ=$(find "$WORKDIR/build_dir" -maxdepth 9 -path '*/linux-rockchip_armv8/linux-*/drivers/net/ethernet/stmicro/stmmac/stmmac_ethtool.o' | head -n 1 || true)
	[ -f "$STMMAC_OBJ" ] || { echo "Compiled stmmac_ethtool.o not found under $WORKDIR/build_dir" >&2; exit 1; }
	for stat_name in tx_empty_tail_pkts tx_empty_tail_frags; do
		if ! LC_ALL=C grep -aFq "$stat_name" "$STMMAC_OBJ"; then
			echo "Expected stmmac ethtool stat '$stat_name' missing from $STMMAC_OBJ" >&2
			exit 1
		fi
	done

	if [ "$BOARD_ONLY" -eq 1 ]; then
		# Isolate diag0-pmic0, diag1-pmic0, diag1-pmic1 U-Boot builds from stale stamps & ccache.
		make package/boot/uboot-rockchip/clean -j"$JOBS"
		(
			export CCACHE_DISABLE=1
			run_make "Board stage 2a: RK3399 TF-A and U-Boot 2025.10 (diag0-pmic0)" \
				package/boot/arm-trusted-firmware-rockchip/compile \
				package/boot/uboot-rockchip/compile \
				FINE3399_DDR_DIAG=0 FINE3399_DDR_DIAG_PMIC=0 FINE3399_REPO_REV="$FINE3399_REPO_REV"
		)
	else
		run_make "Board stage 2/3: RK3399 TF-A and U-Boot 2025.10 (diag=$DDR_DIAG pmic=$DDR_DIAG_PMIC)" \
			package/boot/arm-trusted-firmware-rockchip/compile \
			package/boot/uboot-rockchip/compile \
			FINE3399_DDR_DIAG="$DDR_DIAG" FINE3399_DDR_DIAG_PMIC="$DDR_DIAG_PMIC" FINE3399_REPO_REV="$FINE3399_REPO_REV"
	fi
	run_make "Board stage 3/3: Fine3399 LCD driver, daemon, and Wi-Fi NVRAM" \
		package/feeds/fine3399/fine3399-st7735s/compile \
		package/feeds/fine3399/fine3399-lcd/compile \
		package/feeds/fine3399/fine3399-wifi-nvram/compile
fi

if [ "$BOARD_ONLY" -eq 1 ]; then
	BOARD_OUT="$DIST_DIR/board-check"
	rm -rf "$BOARD_OUT"
	mkdir -p "$BOARD_OUT"

	DTB=$(find "$WORKDIR/build_dir" -maxdepth 9 \( -path '*/arch/arm64/boot/dts/rockchip/rk3399-fine3399.dtb' -o -name 'image-rk3399-fine3399.dtb' \) | head -n 1 || true)
	UBOOT_BIN=$(find "$WORKDIR/staging_dir" -maxdepth 4 -name 'fine3399-rk3399-u-boot-rockchip.bin' | head -n 1 || true)
	UBOOT_BUILD_DIR=$(find "$WORKDIR/build_dir" -maxdepth 4 -type d -path '*/u-boot-fine3399-rk3399/u-boot-*' | head -n 1 || true)
	LINUX_BUILD_DIR=$(dirname "$LINUX_CFG")
	TOOLCHAIN_BIN=$(find "$WORKDIR/staging_dir" -maxdepth 2 -type d -path '*/toolchain-*/bin' | head -n 1 || true)
	LCD_KO=$(find "$WORKDIR/build_dir" -maxdepth 5 -name 'fb_fine3399_st7735s.ko' | head -n 1 || true)
	LCD_BIN=$(find "$WORKDIR/build_dir" -maxdepth 5 -path '*/fine3399-lcd-*/fine3399-lcd' -type f | head -n 1 || true)

	[ -s "$UBOOT_BIN" ] || { echo "Board-only check missing U-Boot binary: fine3399-rk3399-u-boot-rockchip.bin" >&2; exit 1; }
	[ -d "$UBOOT_BUILD_DIR" ] || { echo "Board-only check missing U-Boot build dir under $WORKDIR/build_dir" >&2; exit 1; }
	[ -s "$LCD_KO" ] || { echo "Board-only check missing ST7735S kmod: fb_fine3399_st7735s.ko" >&2; exit 1; }
	[ -s "$LCD_BIN" ] || { echo "Board-only check missing fine3399-lcd binary" >&2; exit 1; }

	cp "$UBOOT_BIN" "$BOARD_OUT/"
	cp "$LCD_KO" "$BOARD_OUT/"
	cp "$LCD_BIN" "$BOARD_OUT/"
	[ -n "$DTB" ] && [ -s "$DTB" ] && cp "$DTB" "$BOARD_OUT/rk3399-fine3399.dtb"

	PCTL_FIX=0
	if [ -f "$WORKDIR/package/boot/uboot-rockchip/patches/997-rk3399-fix-pctl-start-grf-writes.patch" ]; then
		PCTL_FIX=1
	fi
	ID_D0P0="f3399-${FINE3399_REPO_REV}-diag0-pmic0-pctl${PCTL_FIX}"
	ID_D1P0="f3399-${FINE3399_REPO_REV}-diag1-pmic0-pctl${PCTL_FIX}"
	ID_D1P1="f3399-${FINE3399_REPO_REV}-diag1-pmic1-pctl${PCTL_FIX}"

	echo "==> Snapshotting U-Boot ($ID_D0P0)"
	cp "$UBOOT_BIN" "$BOARD_OUT/fine3399-rk3399-u-boot-rockchip-${ID_D0P0}.bin"
	python3 "$REPO_DIR/tools/inspect_board_artifacts.py" snapshot-uboot \
		--uboot-build-dir "$UBOOT_BUILD_DIR" \
		--out-dir "$BOARD_OUT/uboot-diag0-pmic0" \
		${TOOLCHAIN_BIN:+--toolchain-bin "$TOOLCHAIN_BIN"} \
		--expected-build-id "$ID_D0P0" \
		--label diag0-pmic0

	echo "==> Testing patched DDR diagnostics with simulated I2C and handoff RAM"
	python3 "$REPO_DIR/tests/check_ddr_diag.py" "$UBOOT_BUILD_DIR" | tee "$BOARD_OUT/ddr-host-test.txt"

	echo "==> Building isolated U-Boot ($ID_D1P0, CCACHE_DISABLE=1)"
	make package/boot/uboot-rockchip/clean -j"$JOBS"
	(
		export CCACHE_DISABLE=1
		run_make "Board stage 2b: U-Boot 2025.10 (diag1-pmic0)" \
			package/boot/uboot-rockchip/compile \
			FINE3399_DDR_DIAG=1 FINE3399_DDR_DIAG_PMIC=0 FINE3399_REPO_REV="$FINE3399_REPO_REV"
	)
	UBOOT_BUILD_DIR=$(find "$WORKDIR/build_dir" -maxdepth 4 -type d -path '*/u-boot-fine3399-rk3399/u-boot-*' | head -n 1 || true)
	[ -d "$UBOOT_BUILD_DIR" ] || { echo "diag1-pmic0 build missing U-Boot build dir" >&2; exit 1; }
	cp "$UBOOT_BIN" "$BOARD_OUT/fine3399-rk3399-u-boot-rockchip-${ID_D1P0}.bin"
	python3 "$REPO_DIR/tools/inspect_board_artifacts.py" snapshot-uboot \
		--uboot-build-dir "$UBOOT_BUILD_DIR" \
		--out-dir "$BOARD_OUT/uboot-diag1-pmic0" \
		${TOOLCHAIN_BIN:+--toolchain-bin "$TOOLCHAIN_BIN"} \
		--expected-build-id "$ID_D1P0" \
		--label diag1-pmic0

	echo "==> Building isolated U-Boot ($ID_D1P1, CCACHE_DISABLE=1)"
	make package/boot/uboot-rockchip/clean -j"$JOBS"
	(
		export CCACHE_DISABLE=1
		run_make "Board stage 2c: U-Boot 2025.10 (diag1-pmic1)" \
			package/boot/uboot-rockchip/compile \
			FINE3399_DDR_DIAG=1 FINE3399_DDR_DIAG_PMIC=1 FINE3399_REPO_REV="$FINE3399_REPO_REV"
	)
	UBOOT_BUILD_DIR=$(find "$WORKDIR/build_dir" -maxdepth 4 -type d -path '*/u-boot-fine3399-rk3399/u-boot-*' | head -n 1 || true)
	[ -d "$UBOOT_BUILD_DIR" ] || { echo "diag1-pmic1 build missing U-Boot build dir" >&2; exit 1; }
	cp "$UBOOT_BIN" "$BOARD_OUT/fine3399-rk3399-u-boot-rockchip-${ID_D1P1}.bin"
	python3 "$REPO_DIR/tools/inspect_board_artifacts.py" snapshot-uboot \
		--uboot-build-dir "$UBOOT_BUILD_DIR" \
		--out-dir "$BOARD_OUT/uboot-diag1-pmic1" \
		${TOOLCHAIN_BIN:+--toolchain-bin "$TOOLCHAIN_BIN"} \
		--expected-build-id "$ID_D1P1" \
		--label diag1-pmic1

	# Restore default (diag0-pmic0) U-Boot binary in staging_dir and clear build dir so a
	# reused local workdir never ships diagnostic U-Boot by accident.
	make package/boot/uboot-rockchip/clean -j"$JOBS"
	mkdir -p "$(dirname "$UBOOT_BIN")"
	cp "$BOARD_OUT/fine3399-rk3399-u-boot-rockchip.bin" "$UBOOT_BIN"

	(
		cd "$BOARD_OUT"
		sha256sum \
			"fine3399-rk3399-u-boot-rockchip-${ID_D0P0}.bin" \
			"fine3399-rk3399-u-boot-rockchip-${ID_D1P0}.bin" \
			"fine3399-rk3399-u-boot-rockchip-${ID_D1P1}.bin" > MANIFEST.sha256
	)

	echo "==> Generating 3-variant board audit & comparison report"
	python3 "$REPO_DIR/tools/inspect_board_artifacts.py" report \
		--diag0-dir "$BOARD_OUT/uboot-diag0-pmic0" \
		--diag1-pmic0-dir "$BOARD_OUT/uboot-diag1-pmic0" \
		--diag1-pmic1-dir "$BOARD_OUT/uboot-diag1-pmic1" \
		--kernel-out "$BOARD_OUT/kernel" \
		--linux-build-dir "$LINUX_BUILD_DIR" \
		${DTB:+--linux-dtb "$DTB"} \
		--out "$BOARD_OUT/board-diag-report.txt"

	ls -lh "$BOARD_OUT"
	echo "==> Board-only verification complete: $BOARD_OUT"
	exit 0
fi

run_make "Full firmware build (diag=$DDR_DIAG pmic=$DDR_DIAG_PMIC)" world \
	FINE3399_DDR_DIAG="$DDR_DIAG" FINE3399_DDR_DIAG_PMIC="$DDR_DIAG_PMIC" FINE3399_REPO_REV="$FINE3399_REPO_REV"

# Record hostpkg stamp paths inside staging_dir/hostpkg so CI can cache
# staging_dir/hostpkg cleanly without archiving GBs of build_dir/hostpkg sources.
if [ -d build_dir/hostpkg ] && [ -d staging_dir/hostpkg/stamp ]; then
	find build_dir/hostpkg -maxdepth 2 -type f \
		\( -name '.prepared*' -o -name '.configured' -o -name '.built' \) \
		| sort > staging_dir/hostpkg/.hostpkg-stamps.list || true
fi

OUT_DIR="$WORKDIR/bin/targets/rockchip/armv8"
IMG=$(find "$OUT_DIR" -maxdepth 1 -name '*rumu3f_fine3399-squashfs-sysupgrade.img.gz' | head -n 1 || true)
MANIFEST=$(find "$OUT_DIR" -maxdepth 1 -name '*.manifest' | head -n 1 || true)
DTB=$(find "$WORKDIR/build_dir/target-aarch64_generic_musl/linux-rockchip_armv8" -maxdepth 2 -name 'image-rk3399-fine3399.dtb' | head -n 1 || true)

[ -s "$IMG" ] || { echo "Expected Fine3399 sysupgrade image not found in $OUT_DIR" >&2; exit 1; }
[ -s "$MANIFEST" ] || { echo "Expected package manifest not found in $OUT_DIR" >&2; exit 1; }

if [ "$WITH_IMAGEBUILDER" -eq 1 ] && [ -n "$IB_OUT" ]; then
	IB_TAR=$(find "$OUT_DIR" -maxdepth 1 -name '*-imagebuilder-*.tar.zst' | head -n 1 || true)
	if [ -s "$IB_TAR" ]; then
		mkdir -p "$(dirname "$IB_OUT")"
		cp "$IB_TAR" "$IB_OUT"
		echo "==> Exported standalone ImageBuilder: $IB_OUT"
	else
		echo "Warning: CONFIG_IB=y was set, but no *-imagebuilder-*.tar.zst was found in $OUT_DIR" >&2
	fi
fi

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

echo "==> Build complete: $DIST_DIR/$RELEASE_NAME"
