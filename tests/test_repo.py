from __future__ import annotations

import json
import shutil
import subprocess
import sys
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
            uboot_mk = (workdir / "package/boot/uboot-rockchip/Makefile").read_text(encoding="utf-8")
            self.assertEqual(uboot_mk.count("define U-Boot/fine3399-rk3399"), 1)
            self.assertEqual(uboot_mk.count("# fine3399: begin build-id and ddr-diag mapping"), 1)
            self.assertIn("FINE3399_DDR_DIAG_PMIC ?= 0", uboot_mk)
            self.assertIn("--disable FINE3399_DDR_DIAG --disable FINE3399_DDR_DIAG_PMIC --disable OF_BOARD_SETUP", uboot_mk)
            self.assertIn("--enable FINE3399_DDR_DIAG --enable FINE3399_DDR_DIAG_PMIC --enable OF_BOARD_SETUP", uboot_mk)
            self.assertIn("diag0-pmic1 is forbidden", uboot_mk)
            self.assertIn("-diag$(FINE3399_DDR_DIAG)-pmic$(FINE3399_DDR_DIAG_PMIC)-pctl$(FINE3399_PCTL_FIX)", uboot_mk)
            self.assertTrue((workdir / "package/boot/uboot-rockchip/patches/996-rk3399-tpl-export-bss-size.patch").is_file())
            self.assertTrue((workdir / "package/boot/uboot-rockchip/patches/998-rk3399-ddr-staged-diag.patch").is_file())
            self.assertFalse((workdir / "package/boot/uboot-rockchip/patches/997-rk3399-fix-pctl-start-grf-writes.patch").exists())
            kcfg = (workdir / "target/linux/rockchip/armv8/config-6.12").read_text(encoding="utf-8")
            for ksym in ("CONFIG_IKCONFIG=y", "CONFIG_IKCONFIG_PROC=y", "CONFIG_MEMTEST=y"):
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

    def test_board_artifact_inspector_logic(self) -> None:
        """Verify AArch64 pctl_start decoder (real eMMC opcodes), subblob parity, and DTS audit."""
        sys.path.insert(0, str(REPO_ROOT / "tools"))
        import inspect_board_artifacts as iba  # type: ignore[import-not-found]

        sample_disasm = [
            "    8b78:\t52a02000 \tmov\tw0, #0x1000000",
            "    8b7c:\td5033fbf \tdmb\tsy",
            "    8b80:\tb900a3e0 \tstr\tw0, [sp, #160]",
            "    8b84:\tb94ef661 \tldr\tw1, [x19, #3828]",
            "    8ba4:\tb9432ea2 \tldr\tw2, [x21, #812]",
            "    8ba8:\t320883e0 \tmov\tw0, #0x1000100",
            "    8bac:\td5033fbf \tdmb\tsy",
            "    8bb0:\tb900a3e0 \tstr\tw0, [sp, #160]",
            "    8c1c:\t52a02000 \tmov\tw0, #0x1000000",
            "    8c20:\td5033fbf \tdmb\tsy",
            "    8c24:\tb900abe0 \tstr\tw0, [sp, #168]",
            "    8c50:\t320883e0 \tmov\tw0, #0x1000100",
            "    8c54:\td5033fbf \tdmb\tsy",
            "    8c58:\tb900abe0 \tstr\tw0, [sp, #168]",
        ]
        decoded = iba.decode_aarch64_pctl_lines(sample_disasm)
        self.assertEqual(decoded["pctl_context_sp_store_hits"], 4)
        self.assertEqual(decoded["phy957_accesses"], 1)
        self.assertEqual(decoded["ctl203_accesses"], 1)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dtb = root / "u-boot-tpl.dtb"
            img = root / "u-boot-rockchip.bin"
            dtb.write_bytes(b"\xd0\x0d\xfe\xedDTB")
            img.write_bytes(b"HDR" + dtb.read_bytes() + b"TAIL")
            self.assertEqual(iba.check_subblob(img, dtb)["status"], "MATCH")
            img.write_bytes(b"CORRUPTED")
            self.assertEqual(iba.check_subblob(img, dtb)["status"], "MISMATCH")

            dts = root / "sample.dts"
            dts.write_text(
                "/ {\n\tdmc {\n\t\tcompatible = \"rockchip,rk3399-dmc\";\n\t\tclocks = <0x02 0xa8>;\n\t};\n"
                "\ti2c@ff3c0000 {\n\t\tpmic@1b {\n\t\t\tDCDC_REG1 {\n"
                "\t\t\t\tregulator-name = \"vdd_center\";\n"
                "\t\t\t\tregulator-min-microvolt = <0xe7ef0>;\n"
                "\t\t\t\tregulator-state-mem {\n\t\t\t\t};\n"
                "\t\t\t};\n\t\t};\n\t};\n};\n",
                encoding="utf-8",
            )
            audit = iba.audit_dts_text(dts)
            self.assertTrue(audit["has_i2c0"] and audit["has_rk808"] and audit["has_vdd_center"] and audit["has_dmc"])
            self.assertEqual(audit["dmc_clocks"], "0x02 0xa8")
            self.assertIn("regulator-min-microvolt=0xe7ef0(950000uV)", audit["vdd_center_uv"])


if __name__ == "__main__":
    unittest.main()
