#!/usr/bin/env bash
set -euo pipefail

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
LOCK_FILE="$REPO_DIR/upstream.lock.json"
WORKDIR="$REPO_DIR/build/istoreos"
OTA_URL_BASE=""
DISABLE_OTA=0

while [ "$#" -gt 0 ]; do
	case "$1" in
		--lock) LOCK_FILE="$2"; shift 2 ;;
		--workdir) WORKDIR="$2"; shift 2 ;;
		--ota-url-base) OTA_URL_BASE="$2"; shift 2 ;;
		--disable-ota) DISABLE_OTA=1; shift ;;
		*) echo "Unknown argument: $1" >&2; exit 2 ;;
	esac
done

if [ "$DISABLE_OTA" -eq 0 ] && [ -z "$OTA_URL_BASE" ] && [ -f "$LOCK_FILE" ]; then
	OTA_URL_BASE=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("ota", {}).get("default_url_base", ""))' "$LOCK_FILE")
fi

for required in \
	"$WORKDIR/target/linux/rockchip/image/armv8.mk" \
	"$WORKDIR/target/linux/rockchip/modules.mk" \
	"$WORKDIR/target/linux/rockchip/armv8/config-6.12" \
	"$WORKDIR/package/boot/uboot-rockchip/Makefile" \
	"$WORKDIR/target/linux/rockchip/armv8/base-files/lib/board/init.sh" \
	"$WORKDIR/target/linux/rockchip/armv8/base-files/lib/upgrade/ota.sh"; do
	[ -f "$required" ] || { echo "Missing expected upstream file: $required" >&2; exit 1; }
done

echo "==> Enabling RK3399 VOP in kmod-drm-rockchip (target/linux/rockchip/modules.mk)"
python3 - "$WORKDIR/target/linux/rockchip/modules.mk" <<'PY'
import sys
from pathlib import Path

mod_path = Path(sys.argv[1])
text = mod_path.read_text(encoding="utf-8")
if "CONFIG_ROCKCHIP_VOP=y" not in text:
    if "CONFIG_ROCKCHIP_VOP=n" not in text:
        raise SystemExit("CONFIG_ROCKCHIP_VOP option not found in target/linux/rockchip/modules.mk")
    text = text.replace("CONFIG_ROCKCHIP_VOP=n", "CONFIG_ROCKCHIP_VOP=y", 1)
    mod_path.write_text(text, encoding="utf-8")
PY

echo "==> Registering Fine3399 device in target/linux/rockchip/image/armv8.mk"
python3 - "$WORKDIR/target/linux/rockchip/image/armv8.mk" "$REPO_DIR/board/device.mk" <<'PY'
import re
import sys
from pathlib import Path

mk_path = Path(sys.argv[1])
device_block = Path(sys.argv[2]).read_text(encoding="utf-8").strip("\n")
text = mk_path.read_text(encoding="utf-8")

# Replace any previously injected Fine3399 device stanza so reusing a workdir
# picks up edits to board/device.mk cleanly.
existing = re.compile(
    r"\n*define Device/rumu3f_fine3399\n.*?^endef\n(?:TARGET_DEVICES \+= rumu3f_fine3399\n?)?",
    re.MULTILINE | re.DOTALL,
)
if existing.search(text):
    text = existing.sub("\n\n" + device_block + "\n", text, count=1)
else:
    if text and not text.endswith("\n"):
        text += "\n"
    text += "\n" + device_block + "\n"

mk_path.write_text(text, encoding="utf-8")
PY

echo "==> Installing Linux 6.12 DTS into target/linux/rockchip/dts/rk3399/"
mkdir -p "$WORKDIR/target/linux/rockchip/dts/rk3399"
cp "$REPO_DIR/board/kernel/rk3399-fine3399.dts" \
	"$WORKDIR/target/linux/rockchip/dts/rk3399/rk3399-fine3399.dts"

if [ -d "$REPO_DIR/board/kernel/patches" ]; then
	echo "==> Installing Fine3399 Linux 6.12 kernel patches into target/linux/rockchip/patches-6.12/"
	mkdir -p "$WORKDIR/target/linux/rockchip/patches-6.12"
	for patch_file in "$REPO_DIR/board/kernel/patches/"*.patch; do
		[ -f "$patch_file" ] || continue
		cp "$patch_file" "$WORKDIR/target/linux/rockchip/patches-6.12/"
	done
fi

echo "==> Merging kernel config additions into target/linux/rockchip/armv8/config-6.12"
python3 - "$WORKDIR/target/linux/rockchip/armv8/config-6.12" "$REPO_DIR/board/kernel/config-6.12.append" <<'PY'
import re
import sys
from pathlib import Path

cfg_path = Path(sys.argv[1])
add_path = Path(sys.argv[2])
text = cfg_path.read_text(encoding="utf-8")

for raw in add_path.read_text(encoding="utf-8").splitlines():
    line = raw.strip()
    if not line or line.startswith("#"):
        continue
    key = line.split("=", 1)[0]
    pattern = re.compile(rf"^(?:# )?{re.escape(key)}(?:=.*| is not set)$", re.MULTILINE)
    if pattern.search(text):
        text = pattern.sub(line, text, count=1)
    else:
        if text and not text.endswith("\n"):
            text += "\n"
        text += line + "\n"

cfg_path.write_text(text, encoding="utf-8")
PY

echo "==> Generating U-Boot 2025.10 board patch"
python3 "$REPO_DIR/tools/mkpatch.py" \
	--base "$REPO_DIR/board/uboot" \
	--out "$WORKDIR/package/boot/uboot-rockchip/patches/999-add-fine3399.patch" \
	"fine3399-rk3399_defconfig:configs/fine3399-rk3399_defconfig" \
	"rk3399-fine3399.dts:dts/upstream/src/arm64/rockchip/rk3399-fine3399.dts" \
	"rk3399-fine3399-u-boot.dtsi:arch/arm/dts/rk3399-fine3399-u-boot.dtsi"

echo "==> Registering fine3399-rk3399 in package/boot/uboot-rockchip/Makefile"
python3 - "$WORKDIR/package/boot/uboot-rockchip/Makefile" "$REPO_DIR/board/uboot.mk" <<'PY'
import re
import sys
from pathlib import Path

mk_path = Path(sys.argv[1])
uboot_block = Path(sys.argv[2]).read_text(encoding="utf-8").strip("\n")
text = mk_path.read_text(encoding="utf-8")

marker = "UBOOT_TARGETS := \\\n"
if marker not in text:
    raise SystemExit("UBOOT_TARGETS marker not found in uboot-rockchip/Makefile")

# Upstream marks several unrelated Rockchip boards (RK3528/3568/3576/3588) as
# DEFAULT:=y, which wastes ~3 minutes compiling 5 extra U-Boot images per build.
# Disable those defaults in this Fine3399-only tree so only fine3399-rk3399 builds.
text = re.sub(r"^[ \t]+DEFAULT:=y\n", "", text, flags=re.MULTILINE)

existing_uboot = re.compile(
    r"define U-Boot/fine3399-rk3399\n.*?^endef",
    re.MULTILINE | re.DOTALL,
)
if existing_uboot.search(text):
    text = existing_uboot.sub(uboot_block, text, count=1)
else:
    text = text.replace(marker, uboot_block + "\n\n" + marker, 1)

if "  fine3399-rk3399 \\" not in text:
    text = text.replace(marker, marker + "  fine3399-rk3399 \\\n", 1)

mk_path.write_text(text, encoding="utf-8")
PY

if [ "$DISABLE_OTA" -eq 0 ] && [ -n "$OTA_URL_BASE" ]; then
	echo "==> Registering Fine3399 OTA endpoint ($OTA_URL_BASE)"
	python3 - "$WORKDIR/target/linux/rockchip/armv8/base-files/lib/upgrade/ota.sh" "$OTA_URL_BASE" <<'PY'
import re
import sys
from pathlib import Path

ota_path = Path(sys.argv[1])
ota_url = sys.argv[2].rstrip("/")
text = ota_path.read_text(encoding="utf-8")

arm = (
    "\trockchip,fine3399|\\\n"
    "\trumu3f,fine3399)\n"
    f"\t\texport -n OTA_URL_BASE=\"{ota_url}\"\n"
    "\t\t;;\n"
)

existing = re.compile(
    r"\trockchip,fine3399\|\\\n\trumu3f,fine3399\)\n\t\texport -n OTA_URL_BASE=\"[^\"]*\"\n\t\t;;\n"
)
if existing.search(text):
    text = existing.sub(arm, text, count=1)
else:
    anchor = "\t*)\n"
    if anchor not in text:
        raise SystemExit("Wildcard case anchor not found in ota.sh")
    text = text.replace(anchor, arm + anchor, 1)

ota_path.write_text(text, encoding="utf-8")
PY
else
	echo "==> Skipping OTA URL registration (disabled or empty)"
fi

echo "==> Registering Fine3399 big-core IRQ affinity and RPS in target/linux/rockchip/armv8/base-files/lib/board/init.sh"
python3 - "$WORKDIR/target/linux/rockchip/armv8/base-files/lib/board/init.sh" <<'PY'
import re
import sys
from pathlib import Path

init_path = Path(sys.argv[1])
text = init_path.read_text(encoding="utf-8")

# Pin eth0 (GMAC WAN) to Cortex-A72 CPU4 (0x10) and eth1's xhci-hcd controller
# (USB3 RTL8152 LAN) to Cortex-A72 CPU5 (0x20), matching upstream NanoPi R4S/R2S
# while resolving the exact xhci-hcd bus that owns eth1 dynamically.
arm = (
    "\trockchip,fine3399|\\\n"
    "\trumu3f,fine3399)\n"
    "\t\tset_iface_cpumask 10 \"eth0\"\n"
    "\t\tlocal xhci_irq=\"\" xhci_dir bus\n"
    "\t\txhci_dir=\"$(readlink -f /sys/class/net/eth1/device 2>/dev/null | sed -n 's|\\(.*/xhci-hcd\\.[^/]*\\)/.*|\\1|p')\"\n"
    "\t\tif [ -n \"$xhci_dir\" ]; then\n"
    "\t\t\tfor bus in \"$xhci_dir\"/usb[0-9]*; do\n"
    "\t\t\t\t[ -d \"$bus\" ] || continue\n"
    "\t\t\t\tif grep -Eq \" xhci-hcd:$(basename \"$bus\")\\$\" /proc/interrupts; then\n"
    "\t\t\t\t\txhci_irq=\"xhci-hcd:$(basename \"$bus\")\"\n"
    "\t\t\t\t\tbreak\n"
    "\t\t\t\tfi\n"
    "\t\t\tdone\n"
    "\t\tfi\n"
    "\t\tset_iface_cpumask 20 \"eth1\" \"${xhci_irq:-xhci-hcd:usb[0-9]+}\"\n"
    "\t\t;;\n"
)

fn_re = re.compile(
    r"(board_set_iface_smp_affinity\(\)\s*\{\n.*?)(\tesac\n\})",
    re.DOTALL,
)
m = fn_re.search(text)
if not m:
    raise SystemExit("board_set_iface_smp_affinity() not found in lib/board/init.sh")

fn_body = m.group(1)
existing = re.compile(r"\trockchip,fine3399\|\\\n\trumu3f,fine3399\)\n.*?\t\t;;\n", re.DOTALL)
if existing.search(fn_body):
    fn_body = existing.sub(lambda _: arm, fn_body, count=1)
else:
    fn_body = fn_body + arm

updated = text[: m.start()] + fn_body + m.group(2) + text[m.end() :]
init_path.write_text(updated, encoding="utf-8")
PY

if [ -f "$WORKDIR/feeds.conf" ] && ! grep -q '^src-link fine3399 ' "$WORKDIR/feeds.conf"; then
	echo "src-link fine3399 $REPO_DIR/packages" >> "$WORKDIR/feeds.conf"
fi

# Disable libwebsockets Secure Streams (which enables Captive Portal Detection
# probing connectivitycheck.android.com/generate_204 on every route change and
# spamming ttyd syslog with "CPD already ongoing" / "No internet").
# LWS_WITH_LHP must also be OFF because libwebsockets 4.4.1's
# CMakeLists-implied-options.txt forces LWS_WITH_SECURE_STREAMS=1 when LHP is ON.
LWS_MK="$WORKDIR/feeds/packages/libs/libwebsockets/Makefile"
if [ -f "$LWS_MK" ]; then
	echo "==> Disabling libwebsockets Secure Streams / CPD in feeds/packages/libs/libwebsockets/Makefile"
	python3 - "$LWS_MK" <<'PY'
import sys
from pathlib import Path

mk_path = Path(sys.argv[1])
text = mk_path.read_text(encoding="utf-8")
flags = (
    "CMAKE_OPTIONS += -DLWS_WITH_LHP=OFF",
    "CMAKE_OPTIONS += -DLWS_WITH_SECURE_STREAMS=OFF",
)
missing = [f for f in flags if f not in text]
if missing:
    block = "\n".join(missing)
    anchor = "CMAKE_OPTIONS += -DLWS_WITH_ULOOP=ON"
    if anchor in text:
        text = text.replace(anchor, anchor + "\n" + block, 1)
    else:
        if text and not text.endswith("\n"):
            text += "\n"
        text += block + "\n"
    mk_path.write_text(text, encoding="utf-8")
PY
fi

# Upstream istoreos-files writes a legacy fw3 iptables `option extra '-i docker0'`
# in 99_docker_nat_fw4, which fw4 ignores while warning on every reload.
DOCKER_NAT_UCI="$WORKDIR/package/istoreos-files/files/etc/uci-defaults/99_docker_nat_fw4"
if [ -f "$DOCKER_NAT_UCI" ]; then
	echo "==> Removing unsupported fw3 extra option from package/istoreos-files/.../99_docker_nat_fw4"
	python3 - "$DOCKER_NAT_UCI" <<'PY'
import re
import sys
from pathlib import Path

uci_path = Path(sys.argv[1])
text = uci_path.read_text(encoding="utf-8")
updated = re.sub(r"^[ \t]*set firewall\.docker_nat\.extra='-i docker0'\n", "", text, flags=re.MULTILINE)
if updated != text:
    uci_path.write_text(updated, encoding="utf-8")
PY
fi

echo "==> Syncing runtime overlay files into $WORKDIR/files"
mkdir -p "$WORKDIR/files"
cp -a "$REPO_DIR/files/." "$WORKDIR/files/"
chmod 755 "$WORKDIR/files/etc/board.d/"* "$WORKDIR/files/etc/uci-defaults/"* 2>/dev/null || true

# OpenWrt's include/scan.mk does not track target/linux/<board>/modules.mk via
# $(SUBTARGET_MODULES), so running `feeds install` before apply.sh leaves a stale
# tmp/info/.packageinfo-kernel_linux with CONFIG_ROCKCHIP_VOP=n. Drop cached
# kernel/target metadata so defconfig always rescans the patched definitions.
rm -f \
	"$WORKDIR/tmp/info/.packageinfo-kernel_linux" \
	"$WORKDIR/tmp/.packageinfo" \
	"$WORKDIR/tmp/.targetinfo" \
	"$WORKDIR/tmp/info/.targetinfo-"* 2>/dev/null || true

echo "==> Fine3399 native support applied cleanly to $WORKDIR"
