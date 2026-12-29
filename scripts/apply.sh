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
	"$WORKDIR/include/feeds.mk" \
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

if [ -d "$REPO_DIR/board/uboot/patches" ]; then
	echo "==> Installing Fine3399 U-Boot 2025.10 patches into package/boot/uboot-rockchip/patches/"
	mkdir -p "$WORKDIR/package/boot/uboot-rockchip/patches"
	for patch_file in "$REPO_DIR/board/uboot/patches/"*.patch; do
		[ -f "$patch_file" ] || continue
		cp "$patch_file" "$WORKDIR/package/boot/uboot-rockchip/patches/"
	done
fi

echo "==> Generating U-Boot 2025.10 board patch"
python3 "$REPO_DIR/tools/mkpatch.py" \
	--base "$REPO_DIR/board/uboot" \
	--out "$WORKDIR/package/boot/uboot-rockchip/patches/999-add-fine3399.patch" \
	"fine3399-rk3399_defconfig:configs/fine3399-rk3399_defconfig" \
	"rk3399-fine3399.dts:dts/upstream/src/arm64/rockchip/rk3399-fine3399.dts" \
	"rk3399-fine3399-u-boot.dtsi:arch/arm/dts/rk3399-fine3399-u-boot.dtsi"

echo "==> Registering fine3399-rk3399 in package/boot/uboot-rockchip/Makefile"
REPO_REV=$(git -C "$REPO_DIR" rev-parse --short=7 HEAD 2>/dev/null || echo "nogit")
if [ "$REPO_REV" != "nogit" ] && [ -n "$(git -C "$REPO_DIR" status --porcelain 2>/dev/null || true)" ]; then
	REPO_REV="${REPO_REV}-dirty"
fi
python3 - "$WORKDIR/package/boot/uboot-rockchip/Makefile" "$REPO_DIR/board/uboot.mk" "$REPO_REV" <<'PY'
import re
import sys
from pathlib import Path

mk_path = Path(sys.argv[1])
uboot_block = Path(sys.argv[2]).read_text(encoding="utf-8").strip("\n")
repo_rev = sys.argv[3]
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

diag_begin = "# fine3399: begin build-id and ddr-diag mapping"
diag_end = "# fine3399: end build-id and ddr-diag mapping"
diag_block = (
    f"{diag_begin}\n"
    "FINE3399_DDR_DIAG ?= 0\n"
    "FINE3399_DDR_DIAG_PMIC ?= 0\n"
    f"FINE3399_REPO_REV ?= {repo_rev}\n"
    "FINE3399_PCTL_FIX := $(if $(wildcard $(CURDIR)/patches/997-rk3399-fix-pctl-start-grf-writes.patch),1,0)\n"
    "FINE3399_BUILD_ID := f3399-$(FINE3399_REPO_REV)-diag$(FINE3399_DDR_DIAG)-pmic$(FINE3399_DDR_DIAG_PMIC)-pctl$(FINE3399_PCTL_FIX)\n"
    "ifeq ($(FINE3399_DDR_DIAG),1)\n"
    "  ifeq ($(FINE3399_DDR_DIAG_PMIC),1)\n"
    "    UBOOT_CUSTOMIZE_CONFIG += --enable FINE3399_DDR_DIAG --enable FINE3399_DDR_DIAG_PMIC --enable OF_BOARD_SETUP --set-str FINE3399_BUILD_ID $(FINE3399_BUILD_ID)\n"
    "  else ifeq ($(FINE3399_DDR_DIAG_PMIC),0)\n"
    "    UBOOT_CUSTOMIZE_CONFIG += --enable FINE3399_DDR_DIAG --disable FINE3399_DDR_DIAG_PMIC --enable OF_BOARD_SETUP --set-str FINE3399_BUILD_ID $(FINE3399_BUILD_ID)\n"
    "  else\n"
    "    $(error Invalid FINE3399_DDR_DIAG_PMIC=$(FINE3399_DDR_DIAG_PMIC); expected 0 or 1)\n"
    "  endif\n"
    "else ifeq ($(FINE3399_DDR_DIAG),0)\n"
    "  ifneq ($(FINE3399_DDR_DIAG_PMIC),0)\n"
    "    $(error Invalid combination FINE3399_DDR_DIAG=0 with FINE3399_DDR_DIAG_PMIC=$(FINE3399_DDR_DIAG_PMIC); diag0-pmic1 is forbidden)\n"
    "  endif\n"
    "  UBOOT_CUSTOMIZE_CONFIG += --disable FINE3399_DDR_DIAG --disable FINE3399_DDR_DIAG_PMIC --disable OF_BOARD_SETUP\n"
    "else\n"
    "  $(error Invalid FINE3399_DDR_DIAG=$(FINE3399_DDR_DIAG); expected 0 or 1)\n"
    "endif\n"
    "UBOOT_MAKE_FLAGS += LOCALVERSION=\"-OpenWrt-$(REVISION)-$(FINE3399_BUILD_ID)\"\n"
    f"{diag_end}\n"
)

existing_diag = re.compile(
    rf"{re.escape(diag_begin)}\n.*?{re.escape(diag_end)}\n?",
    re.DOTALL,
)
if existing_diag.search(text):
    text = existing_diag.sub(lambda _: diag_block, text, count=1)
else:
    anchor = "UBOOT_MAKE_FLAGS +="
    if anchor in text:
        text = text.replace(anchor, diag_block + "\n" + anchor, 1)
    else:
        if text and not text.endswith("\n"):
            text += "\n"
        text += "\n" + diag_block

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

# Default Docker engine data-root to /overlay/docker/engine (direct ext4 on p3,
# outside OverlayFS upperdir), guard against overwriting user-customized paths
# on backup restore, align mount.lua, and make isos_stop unmount safely/boundedly.
ISTOREOS_UCI="$WORKDIR/package/istoreos-files/files/etc/uci-defaults/09_istoreos"
if [ -f "$ISTOREOS_UCI" ]; then
	echo "==> Guarding Docker default data-root (/overlay/docker/engine) in 09_istoreos"
	python3 - "$ISTOREOS_UCI" <<'PY'
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
sentinel = "# fine3399: preserve custom docker data_root"
if sentinel not in text:
    replacement = (
        f"{sentinel}\n"
        "cur_docker_root=$(uci -q get dockerd.globals.data_root || true)\n"
        "case \"$cur_docker_root\" in\n"
        "    ''|/opt/docker|/opt/docker/)\n"
        "        uci set dockerd.globals.data_root=/overlay/docker/engine\n"
        "        ;;\n"
        "esac"
    )
    pattern = re.compile(r"^[ \t]*uci set dockerd\.globals\.data_root=\S+[ \t]*$", re.MULTILINE)
    updated, count = pattern.subn(lambda _: replacement, text, count=1)
    if count == 0:
        raise SystemExit("dockerd.globals.data_root assignment not found in 09_istoreos")
    path.write_text(updated, encoding="utf-8")
PY
fi

ISTOREOS_MK="$WORKDIR/package/istoreos-files/Makefile"
if [ -f "$ISTOREOS_MK" ]; then
	echo "==> Aligning mount.lua Docker target (/overlay/docker/engine) in istoreos-files/Makefile"
	python3 - "$ISTOREOS_MK" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
updated = text.replace('"/overlay/upper/opt/docker"', '"/overlay/docker/engine"')
if updated != text:
    path.write_text(updated, encoding="utf-8")
PY
fi

ISOS_STOP="$WORKDIR/package/istoreos-files/files/etc/init.d/isos_stop"
if [ -f "$ISOS_STOP" ]; then
	echo "==> Updating isos_stop to unmount active Docker data_root safely with retry cap"
	python3 - "$ISOS_STOP" <<'PY'
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
sentinel = "# fine3399: safe bounded data_root unmount"
if sentinel not in text:
    replacement = (
        f"\t{sentinel}\n"
        "\tlocal data_root submounts mp tries=0\n"
        "\tdata_root=$(uci -q get dockerd.globals.data_root 2>/dev/null || true)\n"
        "\tdata_root=${data_root%/}\n"
        "\tcase \"$data_root\" in\n"
        "\t\t/*) ;;\n"
        "\t\t*) data_root=\"\" ;;\n"
        "\tesac\n"
        "\tcase \"$data_root\" in\n"
        "\t\t''|/|/boot|/dev|/etc|/lib|/mnt|/overlay|/overlay/upper|/proc|/rom|/root|/run|/sys|/tmp|/usr|/var)\n"
        "\t\t\tdata_root=\"\"\n"
        "\t\t\t;;\n"
        "\tesac\n"
        "\tif [ -n \"$data_root\" ] && [ -d \"$data_root\" ]; then\n"
        "\t\twhile [ \"$tries\" -lt 5 ]; do\n"
        "\t\t\tsubmounts=$(awk -v p=\"$data_root\" '$2 == p || index($2, p \"/\") == 1 {print $2}' /proc/mounts | sort -r)\n"
        "\t\t\t[ -n \"$submounts\" ] || break\n"
        "\t\t\tprintf '%s\\n' \"$submounts\" | while IFS= read -r mp; do\n"
        "\t\t\t\t[ -n \"$mp\" ] || continue\n"
        "\t\t\t\t/usr/bin/umount -d \"$mp\" 2>/dev/null || umount \"$mp\" 2>/dev/null || true\n"
        "\t\t\tdone\n"
        "\t\t\ttries=$((tries + 1))\n"
        "\t\tdone\n"
        "\tfi"
    )
    pattern = re.compile(r"^[ \t]*while\s+/usr/bin/umount\b[^\n]*$", re.MULTILINE)
    updated, count = pattern.subn(lambda _: replacement, text, count=1)
    if count == 0:
        raise SystemExit("umount loop anchor not found in isos_stop")
    path.write_text(updated, encoding="utf-8")
PY
fi

# Allow dockerd 75s for graceful container shutdown (procd term_timeout and
# scoped SERVICE_STOP_TIME in stop_service, leaving global SERVICE_STOP_TIME untouched).
DOCKERD_INIT="$WORKDIR/feeds/packages/utils/dockerd/files/dockerd.init"
if [ -f "$DOCKERD_INIT" ]; then
	echo "==> Setting 75s graceful stop timeout in feeds/packages/utils/dockerd/files/dockerd.init"
	python3 - "$DOCKERD_INIT" <<'PY'
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
orig = text

if "procd_set_param term_timeout" not in text:
    start_re = re.compile(r"(start_service\(\)\s*\{.*?)(^[ \t]*procd_close_instance\b)", re.MULTILINE | re.DOTALL)
    text, n = start_re.subn(r"\1\tprocd_set_param term_timeout 75\n\2", text, count=1)
    if n == 0:
        raise SystemExit("start_service()/procd_close_instance anchor not found in dockerd.init")

if "SERVICE_STOP_TIME=75 service_stop" not in text:
    stop_re = re.compile(r"(^[ \t]*)(service_stop\s+\"/usr/bin/dockerd\")", re.MULTILINE)
    text, n = stop_re.subn(r"\1SERVICE_STOP_TIME=75 \2", text, count=1)
    if n == 0:
        raise SystemExit('service_stop "/usr/bin/dockerd" anchor not found in dockerd.init')

if text != orig:
    path.write_text(text, encoding="utf-8")
PY
fi

# Stop dockerd gracefully before stage2 kills remaining processes after 4s during sysupgrade/OTA.
UPGRADE_STAGE2="$WORKDIR/package/base-files/files/lib/upgrade/stage2"
if [ -f "$UPGRADE_STAGE2" ]; then
	echo "==> Adding graceful dockerd shutdown before stage2 kill_remaining"
	python3 - "$UPGRADE_STAGE2" <<'PY'
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
sentinel = "# fine3399: stop dockerd gracefully before stage2 kills remaining processes"
if sentinel not in text:
    block = (
        f"{sentinel}\n"
        "if [ -x /etc/init.d/dockerd ] && pidof dockerd >/dev/null 2>&1; then\n"
        "\tv \"Stopping dockerd gracefully before upgrade...\"\n"
        "\t/etc/init.d/dockerd stop 2>/dev/null || true\n"
        "fi\n\n"
    )
    anchor_re = re.compile(r"^for service in /etc/init\.d/\*;", re.MULTILINE)
    updated, count = anchor_re.subn(lambda m: block + m.group(0), text, count=1)
    if count == 0:
        raise SystemExit("service teardown loop anchor not found in lib/upgrade/stage2")
    path.write_text(updated, encoding="utf-8")
PY
fi

# Custom kernel options (iStoreOS + Docker + Fine3399) produce a unique kernel
# vermagic that never exists on upstream OpenWrt/CERNET kmods mirrors, causing
# `apk update` to hit a guaranteed 404. Needed kmods are built into the image;
# drop the dead kmods URL while keeping core/base/luci/packages/routing feeds.
echo "==> Removing guaranteed-404 upstream kmods feed from include/feeds.mk"
python3 - "$WORKDIR/include/feeds.mk" <<'PY'
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
if "kmods/$(LINUX_VERSION)" in text:
    updated = re.sub(
        r"^[ \t]*\$\(if [^,\n]+,[ \t]*(?:\\\n[ \t]*)?echo '[^']*kmods/\$\(LINUX_VERSION\)[^']*';\)[ \t]*\\\n",
        "",
        text,
        flags=re.MULTILINE,
    )
    updated = re.sub(
        r"^[ \t]*echo '[^']*kmods/\$\(LINUX_VERSION\)[^']*';[ \t]*\\\n",
        "",
        updated,
        flags=re.MULTILINE,
    )
    if "kmods/$(LINUX_VERSION)" in updated:
        raise SystemExit("Failed to remove kmods feed entry from include/feeds.mk")
    path.write_text(updated, encoding="utf-8")
PY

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
