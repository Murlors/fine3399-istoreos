from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class RepoContractTests(unittest.TestCase):
    def test_upstream_lock_schema_and_pins(self) -> None:
        lock = json.loads((REPO_ROOT / "upstream.lock.json").read_text(encoding="utf-8"))
        self.assertEqual(lock["schema"], 1)
        self.assertEqual(lock["istoreos"]["branch"], "istoreos-25.12")
        self.assertRegex(lock["istoreos"]["commit"], r"^[0-9a-f]{40}$")
        self.assertGreaterEqual(len(lock["feeds"]), 10)
        for feed in lock["feeds"]:
            self.assertRegex(feed["commit"], r"^[0-9a-f]{40}$")
            self.assertTrue(feed["url"].startswith("https://"))

    def test_apply_script_is_idempotent_on_mock_istoreos_tree(self) -> None:
        """Run apply.sh twice on minimal upstream stubs and syntax-check patched scripts."""
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp) / "istoreos"
            stubs = {
                "include/feeds.mk": (
                    "define FeedSourcesAppendOPKG\n( \\\n"
                    "  echo 'src/gz %d_core %U/targets/%S/packages'; \\\n"
                    "  $(strip $(if $(CONFIG_PER_FEED_REPO), \\\n"
                    "\techo 'src/gz %d_base %U/packages/%A/base'; \\\n"
                    "\t$(if y, \\\n"
                    "\t\techo 'src/gz %d_kmods %U/targets/%S/kmods/$(LINUX_VERSION)-$(LINUX_RELEASE)-$(LINUX_VERMAGIC)';) \\\n"
                    "\t$(foreach feed,$(FEEDS_AVAILABLE), \\\n"
                    "\t\t$(if $(CONFIG_FEED_$(feed)), echo '%U/packages/%A/$(feed)';)))) \\\n"
                    ") >> $(1)\nendef\n\n"
                    "define FeedSourcesAppendAPK\n( \\\n"
                    "  echo '%U/targets/%S/packages/packages.adb'; \\\n"
                    "  $(strip $(if $(CONFIG_PER_FEED_REPO), \\\n"
                    "\techo '%U/packages/%A/base/packages.adb'; \\\n"
                    "\t$(if y, \\\n"
                    "\t\techo '%U/targets/%S/kmods/$(LINUX_VERSION)-$(LINUX_RELEASE)-$(LINUX_VERMAGIC)/packages.adb';) \\\n"
                    "\t$(foreach feed,$(FEEDS_AVAILABLE), \\\n"
                    "\t\t$(if $(CONFIG_FEED_$(feed)), echo '%U/packages/%A/$(feed)/packages.adb';)))) \\\n"
                    ") >> $(1)\nendef\n"
                ),
                "target/linux/rockchip/image/armv8.mk": (
                    "define Device/rk3399\n  SOC := rk3399\nendef\n"
                ),
                "target/linux/rockchip/modules.mk": (
                    "define KernelPackage/drm-rockchip\n  KCONFIG:= CONFIG_ROCKCHIP_VOP=n\nendef\n"
                ),
                "target/linux/rockchip/armv8/config-6.12": "CONFIG_SPI_ROCKCHIP=y\n",
                "package/boot/rkbin/Makefile": (
                    "define Trusted-Firmware-A/rk3588-tpl\n  TPL:=rk35/rk3588.bin\nendef\n\n"
                    "TFA_TARGETS:= \\\n\trk3588-tpl\n"
                ),
                "package/boot/uboot-rockchip/Makefile": (
                    "define U-Boot/easepi-rk3528\n  DEFAULT:=y\nendef\n\n"
                    "UBOOT_TARGETS := \\\n  nanopi-r4s-rk3399\n\n"
                    "UBOOT_CUSTOMIZE_CONFIG := --disable TOOLS_MKEFICAPSULE\n\n"
                    "UBOOT_MAKE_FLAGS += BL31=bl31.elf\n"
                ),
                "target/linux/rockchip/armv8/base-files/lib/board/init.sh": (
                    "#!/bin/sh\nboard_set_iface_smp_affinity() {\n"
                    "\tcase $(board_name) in\n\tfriendlyarm,nanopi-r4s)\n\t\t;;\n\tesac\n}\n"
                ),
                "target/linux/rockchip/armv8/base-files/lib/upgrade/ota.sh": (
                    "export_ota_url() {\n\tcase \"$board\" in\n\t*)\n\t\treturn 1\n\t\t;;\n\tesac\n}\n"
                ),
                "feeds.conf": "src-git packages https://example.com/p.git\n",
                "feeds/packages/libs/libwebsockets/Makefile": "CMAKE_OPTIONS += -DLWS_WITH_ULOOP=ON\n",
                "package/istoreos-files/Makefile": "\t$${HOST_SED} 's#\"/opt\"#\"/overlay/upper/opt/docker\"#' mount.lua\n",
                "package/istoreos-files/files/etc/uci-defaults/09_istoreos": (
                    "#!/bin/sh\nuci set dockerd.globals.data_root=/overlay/upper/opt/docker\nuci commit dockerd\n"
                ),
                "package/istoreos-files/files/etc/init.d/isos_stop": (
                    "#!/bin/sh /etc/rc.common\nshutdown() {\n"
                    "\twhile /usr/bin/umount -R -d /overlay/upper/opt/docker; do true; done\n}\n"
                ),
                "package/istoreos-files/files/etc/uci-defaults/99_docker_nat_fw4": (
                    "#!/bin/sh\nuci -q batch <<-EOF\n\tset firewall.docker_nat.extra='-i docker0'\nEOF\n"
                ),
                "feeds/packages/utils/dockerd/files/dockerd.init": (
                    "#!/bin/sh /etc/rc.common\n"
                    "start_service() {\n\tprocd_open_instance\n\tprocd_close_instance\n}\n"
                    "stop_service() {\n\tservice_stop \"/usr/bin/dockerd\"\n}\n"
                ),
                "package/base-files/files/lib/upgrade/stage2": (
                    "#!/bin/sh\nfor service in /etc/init.d/*; do\n\t:\ndone\nkill_remaining TERM\n"
                ),
                "tmp/info/.packageinfo-kernel_linux": "stale\n",
            }
            for rel, content in stubs.items():
                p = workdir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
            (workdir / "package/boot/uboot-rockchip/patches").mkdir(parents=True, exist_ok=True)

            cmd = [
                str(REPO_ROOT / "scripts/apply.sh"),
                "--lock",
                str(REPO_ROOT / "upstream.lock.json"),
                "--workdir",
                str(workdir),
                "--ota-url-base",
                "https://example.invalid/ota",
            ]
            subprocess.run(cmd, check=True)
            subprocess.run(cmd, check=True)

            self.assertFalse((workdir / "tmp/info/.packageinfo-kernel_linux").exists())
            self.assertNotIn("kmods/$(LINUX_VERSION)", (workdir / "include/feeds.mk").read_text(encoding="utf-8"))
            self.assertIn("CONFIG_ROCKCHIP_VOP=y", (workdir / "target/linux/rockchip/modules.mk").read_text(encoding="utf-8"))
            self.assertEqual(
                (workdir / "target/linux/rockchip/image/armv8.mk").read_text(encoding="utf-8").count("define Device/rumu3f_fine3399"),
                1,
            )
            rkbin_mk = (workdir / "package/boot/rkbin/Makefile").read_text(encoding="utf-8")
            self.assertEqual(rkbin_mk.count("define Trusted-Firmware-A/rk3399-tpl"), 1)
            self.assertIn("TPL:=rk33/rk3399_ddr_800MHz_v1.30.bin", rkbin_mk)
            uboot_mk = (workdir / "package/boot/uboot-rockchip/Makefile").read_text(encoding="utf-8")
            self.assertEqual(uboot_mk.count("define U-Boot/fine3399-rk3399"), 1)
            self.assertIn("trusted-firmware-a-rk3399-tpl", uboot_mk)
            self.assertTrue((workdir / "package/boot/uboot-rockchip/patches/995-rk3399-spl-unlock-dmac-sgrf-for-ext-tpl.patch").is_file())
            self.assertTrue((workdir / "package/boot/uboot-rockchip/patches/999-add-fine3399.patch").is_file())
            kcfg = (workdir / "target/linux/rockchip/armv8/config-6.12").read_text(encoding="utf-8")
            for ksym in ("CONFIG_STAGING=y", "CONFIG_NVME_HWMON=y"):
                self.assertIn(ksym, kcfg)

            for shell_rel in (
                "target/linux/rockchip/armv8/base-files/lib/board/init.sh",
                "target/linux/rockchip/armv8/base-files/lib/upgrade/ota.sh",
                "package/istoreos-files/files/etc/uci-defaults/09_istoreos",
                "package/istoreos-files/files/etc/init.d/isos_stop",
                "package/istoreos-files/files/etc/uci-defaults/99_docker_nat_fw4",
                "feeds/packages/utils/dockerd/files/dockerd.init",
                "package/base-files/files/lib/upgrade/stage2",
            ):
                subprocess.run(["sh", "-n", str(workdir / shell_rel)], check=True)

    def test_lcd_daemon_compile_and_luci_syntax(self) -> None:
        lcd_src = REPO_ROOT / "packages/fine3399-lcd/src/fine3399-lcd.c"
        luci_dir = REPO_ROOT / "packages/luci-app-fine3399-lcd"

        cc = shutil.which("cc") or shutil.which("gcc")
        self.assertIsNotNone(cc, "host C compiler required to verify fine3399-lcd.c")
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(
                [cc, "-std=gnu17", "-O2", "-Wall", "-Wextra", "-Werror", str(lcd_src), "-o", str(Path(tmp) / "fine3399-lcd")],
                check=True,
            )

        for json_rel in (
            "files/usr/share/luci/menu.d/luci-app-fine3399-lcd.json",
            "files/usr/share/rpcd/acl.d/luci-app-fine3399-lcd.json",
        ):
            json.loads((luci_dir / json_rel).read_text(encoding="utf-8"))

        node = shutil.which("node")
        if node:
            subprocess.run([node, "--check", str(luci_dir / "files/www/luci-static/resources/view/fine3399-lcd/config.js")], check=True)


if __name__ == "__main__":
    unittest.main()
