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
        """Verify AArch64 pctl_start 4-write decoder, TPL .bss/DTB overlap gate, SPL isolation, and DTS audit."""
        sys.path.insert(0, str(REPO_ROOT / "tools"))
        import inspect_board_artifacts as iba  # type: ignore[import-not-found]

        # Real CI Run 52465887171 opcodes (including 3-insn gap on Ch1 restore + noise dmb/str)
        sample_disasm = [
            "    ff8ca378:\td5033fbf \tdmb\tsy",
            "    ff8ca37c:\t52a02000 \tmov\tw0, #0x1000000",
            "    ff8ca380:\tb900a3e0 \tstr\tw0, [sp, #160]",
            "    ff8ca388:\tb94ef700 \tldr\tw0, [x24, #3828]",
            "    ff8ca39c:\tb9432f80 \tldr\tw0, [x28, #812]",
            "    ff8ca3a4:\td5033fbf \tdmb\tsy",
            "    ff8ca3a8:\t320883e0 \tmov\tw0, #0x1000100",
            "    ff8ca3ac:\t52810402 \tmov\tw2, #0x820",
            "    ff8ca3b0:\tb900a3e0 \tstr\tw0, [sp, #160]",
            "    ff8ca41c:\td5033fbf \tdmb\tsy",
            "    ff8ca420:\t52a02000 \tmov\tw0, #0x1000000",
            "    ff8ca424:\tb900abe0 \tstr\tw0, [sp, #168]",
            "    ff8ca448:\td5033fbf \tdmb\tsy",
            "    ff8ca44c:\t320883e0 \tmov\tw0, #0x1000100",
            "    ff8ca450:\t52810402 \tmov\tw2, #0x820",
            "    ff8ca454:\t912352e3 \tadd\tx3, x23, #0x8d4",
            "    ff8ca458:\tb900abe0 \tstr\tw0, [sp, #168]",
            "    ff8ca468:\td5033fbf \tdmb\tsy",
            "    ff8ca46c:\tb90013e2 \tstr\tw2, [sp, #16]",
        ]
        decoded = iba.decode_aarch64_pctl_lines(sample_disasm)
        self.assertEqual(decoded["pctl_context_sp_store_hits"], 4)
        self.assertEqual(decoded["phy957_accesses"], 1)
        self.assertEqual(decoded["ctl203_accesses"], 1)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dtb = root / "u-boot-tpl.dtb"
            tpl_nodtb = root / "u-boot-tpl-nodtb.bin"
            tpl_bin = root / "u-boot-tpl.bin"
            dtb.write_bytes(b"\xd0\x0d\xfe\xedDTBPAYLOAD")
            # AArch64 fdtdec_setup at 0xFF8C2000: adrp x0, 0xFF8C2000; add x0, x0, #0x38; str x0, [x18, #0x10]; ret
            tpl_nodtb.write_bytes(
                b"\x00\x00\x00\x90"  # adrp x0, 0xff8c2000
                b"\x00\xe0\x00\x91"  # add  x0, x0, #0x38 -> 0xff8c2038
                b"\x40\x0a\x00\xf9"  # str  x0, [x18, #0x10]
                b"\xc0\x03\x5f\xd6"  # ret
                + b"\x00" * 16
            )
            # Overlapping layout (SEPARATE_BSS bug: no padding between nodtb and dtb)
            tpl_bin.write_bytes(tpl_nodtb.read_bytes() + dtb.read_bytes())
            syms = {
                "_image_binary_end": 0xFF8C2020,
                "__bss_start": 0xFF8C2020,
                "__bss_end": 0xFF8C2038,
                "__bss_size": 0x18,
                "fdtdec_setup": 0xFF8C2000,
            }
            bad = iba.check_tpl_bss_dtb_layout(0xFF8C2000, 32, len(dtb.read_bytes()), tpl_nodtb, tpl_bin, dtb, syms)
            self.assertTrue(bad["overlap"])
            # Properly padded layout (__bss_size zeros before dtb)
            tpl_bin.write_bytes(tpl_nodtb.read_bytes() + b"\x00" * 0x18 + dtb.read_bytes())
            good = iba.check_tpl_bss_dtb_layout(0xFF8C2000, 32, len(dtb.read_bytes()), tpl_nodtb, tpl_bin, dtb, syms)
            self.assertFalse(good["overlap"])
            self.assertEqual(good["dtb_vaddr"], 0xFF8C2038)
            self.assertEqual(good["fdtdec_vaddr"], 0xFF8C2038)

            # SPL isolation check (identical except build-ID banner)
            s0, s1 = root / "spl0.bin", root / "spl1.bin"
            s0.write_bytes(b"CODE" + b"f3399-abc1234-diag0-pmic0-pctl0" + b"DATA")
            s1.write_bytes(b"CODE" + b"f3399-abc1234-diag1-pmic0-pctl0" + b"DATA")
            self.assertTrue(iba.check_spl_identical_except_build_id(s0, "f3399-abc1234-diag0-pmic0-pctl0", s1, "f3399-abc1234-diag1-pmic0-pctl0")["ok"])
            s1.write_bytes(b"CODE" + b"f3399-abc1234-diag1-pmic0-pctl0" + b"DATX")
            self.assertFalse(iba.check_spl_identical_except_build_id(s0, "f3399-abc1234-diag0-pmic0-pctl0", s1, "f3399-abc1234-diag1-pmic0-pctl0")["ok"])

            # Real TPL memory-controller node name
            dts = root / "sample.dts"
            dts.write_text(
                "/ {\n\tmemory-controller {\n\t\tcompatible = \"rockchip,rk3399-dmc\";\n\t\tclocks = <0x8 0xa8>;\n\t};\n"
                "\ti2c@ff3c0000 {\n\t\tpmic@1b {\n\t\t\tDCDC_REG1 {\n"
                "\t\t\t\tregulator-name = \"vdd_center\";\n"
                "\t\t\t\tregulator-min-microvolt = <0xe7ef0>;\n"
                "\t\t\t\tregulator-state-mem {\n\t\t\t\t};\n"
                "\t\t\t};\n\t\t};\n\t};\n};\n",
                encoding="utf-8",
            )
            audit = iba.audit_dts_text(dts)
            self.assertTrue(audit["has_i2c0"] and audit["has_rk808"] and audit["has_vdd_center"] and audit["has_dmc"])
            self.assertEqual(audit["dmc_clocks"], "0x8 0xa8")
            self.assertIn("regulator-min-microvolt=0xe7ef0(950000uV)", audit["vdd_center_uv"])


if __name__ == "__main__":
    unittest.main()
