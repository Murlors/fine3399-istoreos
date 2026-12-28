from __future__ import annotations

import gzip
import json
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools import check_upstream, generate_ota_metadata, mkpatch, verify_image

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

    def test_core_board_safety_invariants(self) -> None:
        """Guard hardware/boot invariants without locking down optional packages."""
        kernel_dts = (REPO_ROOT / "board/kernel/rk3399-fine3399.dts").read_text(encoding="utf-8")
        uboot_dts = (REPO_ROOT / "board/uboot/rk3399-fine3399.dts").read_text(encoding="utf-8")
        uboot_dtsi = (REPO_ROOT / "board/uboot/rk3399-fine3399-u-boot.dtsi").read_text(encoding="utf-8")
        uboot_defconfig = (REPO_ROOT / "board/uboot/fine3399-rk3399_defconfig").read_text(encoding="utf-8")
        kcfg = (REPO_ROOT / "board/kernel/config-6.12.append").read_text(encoding="utf-8")
        device_mk = (REPO_ROOT / "board/device.mk").read_text(encoding="utf-8")
        diffcfg = (REPO_ROOT / "configs/fine3399.diffconfig").read_text(encoding="utf-8")
        wifi_mk = (REPO_ROOT / "packages/fine3399-wifi-nvram/Makefile").read_text(encoding="utf-8")
        st7735_c = (REPO_ROOT / "packages/fine3399-st7735s/src/fb_fine3399_st7735s.c").read_text(encoding="utf-8")
        lcd_init = (REPO_ROOT / "packages/fine3399-lcd/files/etc/init.d/lcd_display").read_text(encoding="utf-8")
        lcd_c = (REPO_ROOT / "packages/fine3399-lcd/src/fine3399-lcd.c").read_text(encoding="utf-8")

        # Kernel DTS must include upstream rk3399, keep router firewall mode, declare LCD,
        # wire PWM0 backlight cleanly without led-gpios pinmux conflict, and align RK3399 PCIe
        # max-link-speed with Linux 6.12's 2.5 GT/s erratum clamp.
        self.assertIn("#include <rockchip/rk3399.dtsi>", kernel_dts)
        self.assertIn('default-firewall = "router";', kernel_dts)
        self.assertIn('compatible = "fine3399,st7735s";', kernel_dts)
        self.assertIn("pwms = <&pwm0 0 50000 PWM_POLARITY_INVERTED>;", kernel_dts)
        self.assertNotIn("led-gpios =", kernel_dts)
        self.assertIn("max-link-speed = <1>;", kernel_dts)

        # Avoid duplicate 'gpio-keys' driver conflict with upstream kmod-gpio-button-hotplug.
        self.assertNotIn("kmod-input-gpio-keys", device_mk)
        self.assertIn("luci-app-fine3399-lcd", device_mk)
        self.assertIn("CONFIG_PACKAGE_luci-app-fine3399-lcd=y", diffcfg)

        # VERSIONOPT / VERSION_REPO require IMAGEOPT=y to survive defconfig.
        self.assertIn("CONFIG_IMAGEOPT=y", diffcfg)
        self.assertIn("CONFIG_VERSIONOPT=y", diffcfg)
        self.assertIn('CONFIG_VERSION_REPO="https://mirrors.cernet.edu.cn/openwrt/releases/%V"', diffcfg)

        # Board-specific Wi-Fi firmware .bin symlink avoids sysfs fallback stall on boot,
        # hardware NVRAM defaults to CN, and first-boot baseline whitelists Windows NCSI.
        self.assertIn("brcmfmac43362-sdio.rockchip,fine3399.bin", wifi_mk)
        wifi_nvram = (
            REPO_ROOT / "packages/fine3399-wifi-nvram/files/lib/firmware/brcm/brcmfmac43362-sdio.txt"
        ).read_text(encoding="utf-8")
        baseline = (REPO_ROOT / "files/etc/uci-defaults/90-fine3399-baseline").read_text(encoding="utf-8")
        self.assertIn("ccode=CN", wifi_nvram)
        self.assertIn("rebind_domain='dns.msftncsi.com'", baseline)
        self.assertIn("log_buffer_size='4096'", baseline)
        self.assertIn("filter_aaaa='0'", baseline)
        self.assertIn("''|OpenWrt|iStoreOS", baseline)
        self.assertIn('"$wifi_wait" -lt 30', baseline)
        fw_preinit = (
            REPO_ROOT / "files/lib/preinit/85_fine3399_firmware_fallback"
        ).read_text(encoding="utf-8")
        self.assertIn("force_sysfs_fallback", fw_preinit)

        # LCD driver registers spi_device_id; init detaches fbcon; rate calc guards counter reset.
        self.assertIn('FBTFT_REGISTER_SPI_DRIVER(DRVNAME, "fine3399", "st7735s", &display);', st7735_c)
        self.assertIn("cursor_blink", lcd_init)
        self.assertIn("frame buffer device", lcd_init)
        self.assertIn("rx >= old_rx", lcd_c)
        self.assertIn("tx >= old_tx", lcd_c)

        # U-Boot must keep 0.95 V LPDDR4 rail override and avoid removed 2025.10 symbols.
        self.assertIn('#include "rk3399.dtsi"', uboot_dts)
        self.assertIn("regulator-min-microvolt = <950000>;", uboot_dtsi)
        self.assertNotIn("CONFIG_SPL_PAD_TO", uboot_defconfig)
        self.assertNotIn("CONFIG_SYS_RELOC_GD_ENV_ADDR", uboot_defconfig)
        self.assertNotIn("CONFIG_DM_VIDEO", uboot_defconfig)

        # SARADC stays modular (kmod-iio-rockchip-saradc) to avoid .ko packaging conflicts.
        self.assertNotIn("CONFIG_ROCKCHIP_SARADC=y", kcfg)

        # Consolidated GMAC TX timeout fix + ethtool empty-tail fragment counters.
        stmmac_patch = (
            REPO_ROOT / "board/kernel/patches/951-net-stmmac-skip-empty-trailing-tx-frags.patch"
        ).read_text(encoding="utf-8")
        self.assertIn("!skb_frag_size(&skb_shinfo(skb)->frags[nfrags - 1])", stmmac_patch)
        self.assertIn("tx_empty_tail_pkts", stmmac_patch)
        self.assertIn("tx_empty_tail_frags", stmmac_patch)
        self.assertIn("u64_stats_inc(&txq_stats->q.tx_empty_tail_pkts)", stmmac_patch)
        self.assertIn("u64_stats_add(&txq_stats->q.tx_empty_tail_frags", stmmac_patch)

    def test_apply_script_is_idempotent_on_mock_istoreos_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp) / "istoreos"
            (workdir / "target/linux/rockchip/image").mkdir(parents=True)
            (workdir / "target/linux/rockchip/armv8/base-files/lib/board").mkdir(parents=True)
            (workdir / "target/linux/rockchip/armv8/base-files/lib/upgrade").mkdir(parents=True)
            (workdir / "package/boot/uboot-rockchip/patches").mkdir(parents=True)
            (workdir / "tmp/info").mkdir(parents=True)

            # Seed stale device/U-Boot definitions and stale packageinfo cache to verify
            # apply.sh replaces old blocks on reused workdirs and invalidates kernel scan cache.
            (workdir / "target/linux/rockchip/image/armv8.mk").write_text(
                "define Device/rk3399\n  SOC := rk3399\nendef\n\n"
                "define Device/rumu3f_fine3399\n  DEVICE_PACKAGES := stale-pkg\nendef\n"
                "TARGET_DEVICES += rumu3f_fine3399\n",
                encoding="utf-8",
            )
            (workdir / "target/linux/rockchip/modules.mk").write_text(
                "define KernelPackage/drm-rockchip\n  KCONFIG:= \\\n\tCONFIG_ROCKCHIP_VOP=n \\\n\tCONFIG_ROCKCHIP_VOP2=y\nendef\n",
                encoding="utf-8",
            )
            (workdir / "target/linux/rockchip/armv8/config-6.12").write_text(
                "# CONFIG_ROCKCHIP_SARADC is not set\nCONFIG_SPI_ROCKCHIP=y\n",
                encoding="utf-8",
            )
            (workdir / "package/boot/uboot-rockchip/Makefile").write_text(
                "define U-Boot/rk3399/Default\n  BUILD_SUBTARGET:=armv8\nendef\n\n"
                "define U-Boot/easepi-rk3528\n  DEFAULT:=y\nendef\n\n"
                "define U-Boot/fine3399-rk3399\n  NAME:=Stale Fine3399\nendef\n\n"
                "UBOOT_TARGETS := \\\n  nanopi-r4s-rk3399\n",
                encoding="utf-8",
            )
            (workdir / "tmp/info/.packageinfo-kernel_linux").write_text(
                "Kernel-Config: CONFIG_ROCKCHIP_VOP=n\n",
                encoding="utf-8",
            )
            (workdir / "tmp/.packageinfo").write_text("stale\n", encoding="utf-8")
            (workdir / "target/linux/rockchip/armv8/base-files/lib/board/init.sh").write_text(
                "#!/bin/sh\n"
                "board_set_iface_smp_affinity() {\n"
                "\tcase $(board_name) in\n"
                "\tfriendlyarm,nanopi-r4s)\n"
                "\t\tset_iface_cpumask 10 \"eth0\"\n"
                "\t\tset_iface_cpumask 20 \"eth1\"\n"
                "\t\t;;\n"
                "\tesac\n"
                "}\n",
                encoding="utf-8",
            )
            (workdir / "target/linux/rockchip/armv8/base-files/lib/upgrade/ota.sh").write_text(
                "export_ota_url() {\n\tcase \"$board\" in\n\t*)\n\t\treturn 1\n\t\t;;\n\tesac\n}\n",
                encoding="utf-8",
            )
            (workdir / "feeds.conf").write_text("src-git packages https://example.com/p.git\n", encoding="utf-8")
            (workdir / "feeds/packages/libs/libwebsockets").mkdir(parents=True)
            (workdir / "feeds/packages/libs/libwebsockets/Makefile").write_text(
                "CMAKE_OPTIONS += -DLWS_WITH_ULOOP=ON\n",
                encoding="utf-8",
            )
            (workdir / "package/istoreos-files/files/etc/uci-defaults").mkdir(parents=True)
            (workdir / "package/istoreos-files/files/etc/uci-defaults/99_docker_nat_fw4").write_text(
                "#!/bin/sh\nuci -q batch <<-EOF\n"
                "\tset firewall.docker_nat=nat\n"
                "\tset firewall.docker_nat.extra='-i docker0'\n"
                "\tset firewall.docker_nat.src_ip='172.16.0.0/12'\n"
                "\tcommit firewall\nEOF\nexit 0\n",
                encoding="utf-8",
            )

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
            # Run a second time to assert strict idempotency.
            subprocess.run(cmd, check=True)

            armv8_mk = (workdir / "target/linux/rockchip/image/armv8.mk").read_text(encoding="utf-8")
            self.assertEqual(armv8_mk.count("define Device/rumu3f_fine3399"), 1)
            self.assertNotIn("stale-pkg", armv8_mk)
            self.assertIn("kmod-drm-rockchip", armv8_mk)

            modules_mk = (workdir / "target/linux/rockchip/modules.mk").read_text(encoding="utf-8")
            self.assertIn("CONFIG_ROCKCHIP_VOP=y", modules_mk)
            self.assertNotIn("CONFIG_ROCKCHIP_VOP=n", modules_mk)
            self.assertFalse((workdir / "tmp/info/.packageinfo-kernel_linux").exists())
            self.assertFalse((workdir / "tmp/.packageinfo").exists())

            cfg = (workdir / "target/linux/rockchip/armv8/config-6.12").read_text(encoding="utf-8")
            self.assertEqual(cfg.count("CONFIG_STAGING=y"), 1)

            uboot_mk = (workdir / "package/boot/uboot-rockchip/Makefile").read_text(encoding="utf-8")
            self.assertEqual(uboot_mk.count("define U-Boot/fine3399-rk3399"), 1)
            self.assertNotIn("Stale Fine3399", uboot_mk)
            self.assertEqual(uboot_mk.count("  fine3399-rk3399 \\"), 1)
            self.assertNotIn("DEFAULT:=y", uboot_mk)

            ota = (workdir / "target/linux/rockchip/armv8/base-files/lib/upgrade/ota.sh").read_text(encoding="utf-8")
            self.assertEqual(ota.count('export -n OTA_URL_BASE="https://example.invalid/ota"'), 1)

            board_init_path = workdir / "target/linux/rockchip/armv8/base-files/lib/board/init.sh"
            board_init = board_init_path.read_text(encoding="utf-8")
            self.assertEqual(board_init.count("rockchip,fine3399|\\"), 1)
            self.assertIn('set_iface_cpumask 10 "eth0"', board_init)
            self.assertIn('set_iface_cpumask 20 "eth1"', board_init)
            subprocess.run(["sh", "-n", str(board_init_path)], check=True)

            patch_text = (workdir / "package/boot/uboot-rockchip/patches/999-add-fine3399.patch").read_text(encoding="utf-8")
            self.assertIn("+++ b/configs/fine3399-rk3399_defconfig", patch_text)
            self.assertIn("+++ b/dts/upstream/src/arm64/rockchip/rk3399-fine3399.dts", patch_text)
            self.assertIn("+++ b/arch/arm/dts/rk3399-fine3399-u-boot.dtsi", patch_text)

            self.assertTrue((workdir / "target/linux/rockchip/dts/rk3399/rk3399-fine3399.dts").is_file())
            self.assertTrue(
                (workdir / "target/linux/rockchip/patches-6.12/951-net-stmmac-skip-empty-trailing-tx-frags.patch").is_file()
            )
            self.assertTrue((workdir / "files/etc/board.d/99_fine3399").is_file())
            self.assertTrue((workdir / "files/lib/preinit/79_expand_fine3399_overlay").is_file())
            self.assertTrue((workdir / "files/lib/preinit/85_fine3399_firmware_fallback").is_file())
            lws_mk = (workdir / "feeds/packages/libs/libwebsockets/Makefile").read_text(encoding="utf-8")
            self.assertEqual(lws_mk.count("-DLWS_WITH_LHP=OFF"), 1)
            self.assertEqual(lws_mk.count("-DLWS_WITH_SECURE_STREAMS=OFF"), 1)
            docker_nat = (
                workdir / "package/istoreos-files/files/etc/uci-defaults/99_docker_nat_fw4"
            ).read_text(encoding="utf-8")
            self.assertNotIn("extra='-i docker0'", docker_nat)
            self.assertIn("src_ip='172.16.0.0/12'", docker_nat)

    def test_upstream_parsers(self) -> None:
        sample_ver = (
            "[istoreos-25.12.7-2026122401-r4s-squashfs.img.gz](istoreos-25.12.7-2026122401-r4s-squashfs.img.gz)\n"
            "SHA256: abc\n"
            "MD5: def\n\n"
            "- 修复若干内核问题\n"
        )
        self.assertEqual(
            check_upstream.parse_version_latest(sample_ver),
            ("25.12.7", "25.12.7-2026122401"),
        )
        self.assertEqual(check_upstream.extract_version_notes(sample_ver), "- 修复若干内核问题")
        sample_feeds = "src-git packages https://github.com/jjm2473/packages.git^" + "a" * 40 + "\n"
        parsed = check_upstream.parse_feeds_buildinfo(sample_feeds)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["name"], "packages")

        old_lock = {
            "anchor": {"release": "25.12.7-2026122401", "openwrt_version": "25.12.7"},
            "istoreos": {"url": "https://github.com/istoreos/istoreos.git", "commit": "1" * 40},
            "feeds": [
                {"name": "packages", "url": "https://github.com/jjm2473/packages.git", "commit": "a" * 40},
                {"name": "oldfeed", "url": "https://github.com/example/old.git", "commit": "c" * 40},
            ],
        }
        new_lock = {
            "anchor": {"release": "25.12.8-2026123101", "openwrt_version": "25.12.8"},
            "istoreos": {"url": "https://github.com/istoreos/istoreos.git", "commit": "2" * 40},
            "feeds": [
                {"name": "packages", "url": "https://github.com/jjm2473/packages.git", "commit": "b" * 40},
                {"name": "newfeed", "url": "https://github.com/example/new.git", "commit": "d" * 40},
            ],
        }
        body = check_upstream.render_pr_body(old_lock, new_lock, sample_ver)
        self.assertIn("https://github.com/istoreos/istoreos/compare/1111111111...2222222222", body)
        self.assertIn("https://github.com/jjm2473/packages/compare/aaaaaaaaaa...bbbbbbbbbb", body)
        self.assertIn("新增 `dddddddddd`", body)
        self.assertIn("移除（原 `cccccccccc`）", body)
        self.assertIn("- 修复若干内核问题", body)

        orig_fetch = check_upstream.fetch_text
        seen_calls: list[tuple[str, dict[str, str] | None]] = []
        try:
            def fake_fetch(url: str, timeout: int = 30, headers: dict[str, str] | None = None, retries: int = 3) -> str:
                seen_calls.append((url, headers))
                return "e" * 40 + "\n"
            check_upstream.fetch_text = fake_fetch
            self.assertEqual(check_upstream.resolve_full_commit("db43fe325d"), "e" * 40)
        finally:
            check_upstream.fetch_text = orig_fetch
        self.assertEqual(seen_calls[0][0], "https://api.github.com/repos/istoreos/istoreos/commits/db43fe325d")
        self.assertEqual(seen_calls[0][1], {"Accept": "application/vnd.github.sha"})

    def test_verify_image_and_ota_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp) / "dist"
            dist.mkdir()

            # Use non-exact ptgen-aligned partition sizes (e.g. 64 MiB + 1 MiB, 256 MiB)
            # to verify range checks don't false-fail on alignment rounding.
            p1_lba = verify_image.EXPECTED_BOOT_LBA
            p1_cnt = (65 * 1024 * 1024) // verify_image.SECTOR_SIZE
            p2_lba = p1_lba + p1_cnt
            p2_cnt = (256 * 1024 * 1024) // verify_image.SECTOR_SIZE
            p3_lba = p2_lba + p2_cnt
            p3_cnt = 4096

            total_bytes = (p3_lba + 2) * verify_image.SECTOR_SIZE
            buf = bytearray(total_bytes)
            buf[64 * 512 : 64 * 512 + 4] = b"RKNS"
            buf[510:512] = b"\x55\xaa"
            struct.pack_into("<BBBBBBBBII", buf, 446, 0, 0, 0, 0, 0x83, 0, 0, 0, p1_lba, p1_cnt)
            struct.pack_into("<BBBBBBBBII", buf, 462, 0, 0, 0, 0, 0x83, 0, 0, 0, p2_lba, p2_cnt)
            struct.pack_into("<BBBBBBBBII", buf, 478, 0, 0, 0, 0, 0x83, 0, 0, 0, p3_lba, p3_cnt)
            buf[p2_lba * 512 : p2_lba * 512 + 4] = verify_image.SQUASHFS_MAGIC
            buf[p3_lba * 512 : p3_lba * 512 + 8] = verify_image.ISTOREOS_RESET_MAGIC

            img_gz = dist / "istoreos-25.12.7-2026122518-fine3399-squashfs-sysupgrade.img.gz"
            with gzip.open(img_gz, "wb", compresslevel=1) as fh:
                fh.write(buf)
            # Mimic OpenWrt's append-metadata trailer appended after the gzip EOF.
            with img_gz.open("ab") as fh:
                fh.write(b'{  "metadata_version": "1.1", "supported_devices": ["rockchip,fine3399"] }\nFWx0')

            manifest = dist / "packages.manifest"
            manifest.write_text(
                "\n".join(
                    [
                        "kernel - 6.12.122~abc-r1",
                        "uhttpd - 2026.11.05~93b05e0b-r4",
                        "dropbear - 2026.95-r2",
                        "kmod-fine3399-st7735s - 1.0-r1",
                        "fine3399-lcd - 1.0-r1",
                        "kmod-usb-net-rtl8152 - 6.12.122-r1",
                        "luci-app-store - 0.2.1-r1",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            info = verify_image.verify_sysupgrade_image(img_gz)
            self.assertEqual(info["p2"]["magic"], "hsqs")
            self.assertEqual(info["p3"]["magic"], "RESET000")
            pkgs = verify_image.verify_manifest(manifest)
            self.assertEqual(pkgs["dropbear"], "2026.95-r2")

            build_manifest = dist / "build-manifest.json"
            build_manifest.write_text(
                json.dumps(
                    {
                        "version": "25.12.7-2026122518",
                        "openwrt_version": "25.12.7",
                        "anchor_release": "25.12.7-2026122401",
                        "istoreos_commit": "db43fe325d6b4d3e61877392ca0c6b6e9f42223e",
                    }
                ),
                encoding="utf-8",
            )
            ota_dir = Path(tmp) / "ota"
            notes_md = ota_dir / "release-notes.md"
            subprocess.run(
                [
                    "python3",
                    str(REPO_ROOT / "tools/generate_ota_metadata.py"),
                    "--manifest",
                    str(build_manifest),
                    "--image",
                    str(img_gz),
                    "--packages-manifest",
                    str(manifest),
                    "--output-dir",
                    str(ota_dir),
                    "--release-notes-out",
                    str(notes_md),
                ],
                check=True,
            )
            latest = (ota_dir / "version.latest.v2").read_text(encoding="utf-8")
            index = (ota_dir / "version.index.v2").read_text(encoding="utf-8")
            notes = notes_md.read_text(encoding="utf-8")
            self.assertIn(img_gz.name, latest)
            self.assertIn("SHA256: ", latest)
            self.assertEqual(index.strip(), "25.12.7-2026122518")
            self.assertIn("## Fine3399 iStoreOS `25.12.7-2026122518`", notes)
            self.assertIn("| `fine3399-lcd` | `1.0-r1` |", notes)

    def test_build_imagebuilder_stamps_release_metadata(self) -> None:
        if not shutil.which("zstd"):
            self.skipTest("zstd required for mock ImageBuilder tarball test")
        lock = json.loads((REPO_ROOT / "upstream.lock.json").read_text(encoding="utf-8"))
        short_commit = lock["istoreos"]["commit"][:7]
        old_rev = f"2026122719-{short_commit}"
        new_date = "2026122721"
        new_rev = f"{new_date}-{short_commit}"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ib_src = tmp_path / "ib-src"
            (ib_src / "packages").mkdir(parents=True)
            (ib_src / "staging_dir/host/bin").mkdir(parents=True)
            # Simulate an apk v3 binary file (non-gzip magic) to ensure host apk extract is used.
            (ib_src / "packages/base-files-1~db43fe3.apk").write_bytes(b"ADBc\x00mock-apk-v3")

            fake_apk = ib_src / "staging_dir/host/bin/apk"
            fake_apk.write_text(
                "#!/bin/sh\n"
                "set -eu\n"
                'dest=""\n'
                'while [ "$#" -gt 0 ]; do\n'
                '  case "$1" in\n'
                '    --destination) dest="$2"; shift 2 ;;\n'
                '    *) shift ;;\n'
                "  esac\n"
                "done\n"
                'mkdir -p "$dest/etc" "$dest/usr/lib"\n'
                "cat > \"$dest/etc/openwrt_release\" <<'EOF'\n"
                "DISTRIB_ID='iStoreOS'\n"
                "DISTRIB_RELEASE='25.12.7'\n"
                f"DISTRIB_REVISION='{old_rev}'\n"
                f"DISTRIB_DESCRIPTION='iStoreOS 25.12.7 {old_rev}'\n"
                "EOF\n"
                "cat > \"$dest/usr/lib/os-release\" <<'EOF'\n"
                'NAME="iStoreOS"\n'
                f'BUILD_ID="{old_rev}"\n'
                f'OPENWRT_RELEASE="iStoreOS 25.12.7 {old_rev}"\n'
                "EOF\n"
                f"printf '%s\\n' '{old_rev}' > \"$dest/etc/openwrt_version\"\n",
                encoding="utf-8",
            )
            fake_apk.chmod(0o755)

            (ib_src / "Makefile").write_text(
                "image:\n"
                "\tmkdir -p build_dir/target-aarch64_generic_musl/root-rockchip/etc \\\n"
                "\t         build_dir/target-aarch64_generic_musl/root-rockchip/usr/lib \\\n"
                "\t         bin/targets/rockchip/armv8\n"
                "\tln -sfn ../usr/lib/os-release build_dir/target-aarch64_generic_musl/root-rockchip/etc/os-release\n"
                '\tcp -a "$(FILES)/." build_dir/target-aarch64_generic_musl/root-rockchip/\n'
                "\tpython3 -c \"import pathlib,re; p=pathlib.Path('build_dir/target-aarch64_generic_musl/root-rockchip/etc/openwrt_release'); p.write_text(re.sub(r\\\"(DISTRIB_DESCRIPTION='.+)'$$\\\", r\\\"\\\\1 unofficial'\\\", p.read_text(), flags=re.M))\"\n"
                "\tprintf 'img' > bin/targets/rockchip/armv8/istoreos-rumu3f_fine3399-squashfs-sysupgrade.img.gz\n"
                "\tprintf 'kernel - 6.12.122-r1\\n' > bin/targets/rockchip/armv8/istoreos.manifest\n",
                encoding="utf-8",
            )

            ib_tar = tmp_path / "mock-ib.tar.zst"
            subprocess.run(["tar", "--zstd", "-cf", str(ib_tar), "-C", str(tmp_path), "ib-src"], check=True)

            work_ib = tmp_path / "work-ib"
            dist_dir = tmp_path / "dist"
            subprocess.run(
                [
                    str(REPO_ROOT / "scripts/build-imagebuilder.sh"),
                    "--ib-tar",
                    str(ib_tar),
                    "--lock",
                    str(REPO_ROOT / "upstream.lock.json"),
                    "--workdir",
                    str(work_ib),
                    "--dist",
                    str(dist_dir),
                    "--build-date",
                    new_date,
                ],
                check=True,
            )

            rootfs = work_ib / "build_dir/target-aarch64_generic_musl/root-rockchip"
            rel_text = (rootfs / "etc/openwrt_release").read_text(encoding="utf-8")
            os_text = (rootfs / "usr/lib/os-release").read_text(encoding="utf-8")
            ver_text = (rootfs / "etc/openwrt_version").read_text(encoding="utf-8").strip()

            self.assertIn(f"DISTRIB_REVISION='{new_rev}'", rel_text)
            self.assertIn(f"DISTRIB_DESCRIPTION='iStoreOS 25.12.7 {new_rev} unofficial'", rel_text)
            self.assertIn(f'BUILD_ID="{new_rev}"', os_text)
            self.assertIn(f'OPENWRT_RELEASE="iStoreOS 25.12.7 {new_rev}"', os_text)
            self.assertEqual(ver_text, new_rev)
            self.assertTrue((rootfs / "etc/os-release").is_symlink())

    def test_mkpatch_formats_unified_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "sample.txt"
            src.write_text("line1\nline2\n", encoding="utf-8")
            patch = mkpatch.render_new_file_patch(src, "dir/sample.txt")
            self.assertIn("--- /dev/null\n+++ b/dir/sample.txt\n@@ -0,0 +1,2 @@\n+line1\n+line2\n", patch)

    def test_lcd_daemon_host_compile_and_luci_package_contracts(self) -> None:
        lcd_src = REPO_ROOT / "packages/fine3399-lcd/src/fine3399-lcd.c"
        lcd_init = REPO_ROOT / "packages/fine3399-lcd/files/etc/init.d/lcd_display"
        lcd_uci = REPO_ROOT / "packages/fine3399-lcd/files/etc/config/lcd_display"
        luci_dir = REPO_ROOT / "packages/luci-app-fine3399-lcd"

        uci_text = lcd_uci.read_text(encoding="utf-8")
        for section in ("config display 'main'", "config page 'idle'", "config page 'transfer'",
                        "config page 'hardware'", "config page 'network'"):
            self.assertIn(section, uci_text)
        self.assertIn("option palette 'haruka_ice'", uci_text)

        subprocess.run(["sh", "-n", str(lcd_init)], check=True)

        cc = shutil.which("cc") or shutil.which("gcc")
        self.assertIsNotNone(cc, "host C compiler required to verify fine3399-lcd.c")
        with tempfile.TemporaryDirectory() as tmp:
            prod_bin = Path(tmp) / "fine3399-lcd"
            test_bin = Path(tmp) / "fine3399-lcd-test"
            frames_dir = Path(tmp) / "frames"
            frames_dir.mkdir()
            # Verify both lean production build (no host test hooks) and frame-dump test build.
            subprocess.run(
                [cc, "-std=gnu17", "-O2", "-Wall", "-Wextra", "-Werror", str(lcd_src), "-o", str(prod_bin)],
                check=True,
            )
            subprocess.run(
                [
                    cc, "-std=gnu17", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-DFINE3399_LCD_HOST_TEST", str(lcd_src), "-o", str(test_bin),
                ],
                check=True,
            )
            subprocess.run([str(test_bin), "--dump-all", str(frames_dir)], check=True)
            frames = sorted(frames_dir.glob("*.rgb565"))
            self.assertEqual(len(frames), 15)
            for frame in frames:
                self.assertEqual(frame.stat().st_size, 160 * 80 * 2, frame.name)

        menu = json.loads((luci_dir / "files/usr/share/luci/menu.d/luci-app-fine3399-lcd.json").read_text(encoding="utf-8"))
        acl = json.loads((luci_dir / "files/usr/share/rpcd/acl.d/luci-app-fine3399-lcd.json").read_text(encoding="utf-8"))
        self.assertIn("admin/system/fine3399-lcd", menu)
        self.assertIn("luci-app-fine3399-lcd", acl)
        self.assertIn("luci.fine3399_lcd", acl["luci-app-fine3399-lcd"]["read"]["ubus"])
        self.assertTrue((luci_dir / "files/usr/share/rpcd/ucode/luci.fine3399_lcd").is_file())

        js_path = luci_dir / "files/www/luci-static/resources/view/fine3399-lcd/config.js"
        self.assertTrue(js_path.is_file())
        node = shutil.which("node")
        if node:
            subprocess.run([node, "--check", str(js_path)], check=True)


if __name__ == "__main__":
    unittest.main()
