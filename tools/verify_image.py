#!/usr/bin/env python3
"""Verify built Fine3399 iStoreOS sysupgrade image layout, DTB, and core invariants.

Checks are intentionally scoped to real boot/hardware/security invariants so
benign package tweaks or ptgen alignment differences do not cause false CI failures.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

SECTOR_SIZE = 512
EXPECTED_BOOT_LBA = 16 * 1024 * 1024 // SECTOR_SIZE  # 16 MiB Rockchip boot offset
MIN_BOOT_SECTORS = 32 * 1024 * 1024 // SECTOR_SIZE
MIN_ROOT_SECTORS = 128 * 1024 * 1024 // SECTOR_SIZE
SQUASHFS_MAGIC = b"hsqs"
ISTOREOS_RESET_MAGIC = b"RESET000"

# Only true boot, Fine3399 hardware, and core iStoreOS/security essentials.
REQUIRED_PACKAGES = {
    "kernel",
    "kmod-fine3399-st7735s",
    "fine3399-lcd",
    "kmod-usb-net-rtl8152",
    "luci-app-store",
    "uhttpd",
    "dropbear",
}

# Minimum versions covering the 2026 CVEs (kernel IPv6 fw, uhttpd RCE, Dropbear timing).
SECURITY_FLOORS: list[tuple[str, tuple[int, ...]]] = [
    ("kernel", (6, 12, 122)),
    ("uhttpd", (2026, 11)),
    ("dropbear", (2026, 95)),
]


class VerificationError(RuntimeError):
    pass


def parse_manifest(text: str) -> dict[str, str]:
    packages: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or " - " not in line:
            continue
        name, version = line.split(" - ", 1)
        packages[name.strip()] = version.strip()
    return packages


def extract_version_tuple(version: str) -> tuple[int, ...]:
    nums = [int(part) for part in re.findall(r"\d+", version)]
    if not nums:
        raise VerificationError(f"Unparseable version string: {version}")
    return tuple(nums)


def verify_manifest(manifest_path: Path) -> dict[str, str]:
    packages = parse_manifest(manifest_path.read_text(encoding="utf-8"))
    missing = sorted(REQUIRED_PACKAGES - set(packages))
    if missing:
        raise VerificationError(f"Missing core packages in manifest: {', '.join(missing)}")

    for pkg, min_ver in SECURITY_FLOORS:
        actual = packages[pkg]
        parsed = extract_version_tuple(actual)[: len(min_ver)]
        if parsed < min_ver:
            raise VerificationError(f"{pkg} version {actual} is below security floor {min_ver}")

    return packages


def parse_mbr(mbr: bytes) -> list[tuple[int, int, int]]:
    if len(mbr) < 512 or mbr[510:512] != b"\x55\xaa":
        raise VerificationError("Image is missing valid MBR 0x55AA signature")
    partitions: list[tuple[int, int, int]] = []
    for index in range(4):
        entry = mbr[446 + index * 16 : 462 + index * 16]
        part_type = entry[4]
        start_lba, sector_count = struct.unpack("<II", entry[8:16])
        if part_type != 0 and sector_count > 0:
            partitions.append((part_type, start_lba, sector_count))
    return partitions


def decompress_gzip_stream(img_gz: Path) -> tuple[bytes, bytes]:
    """Decompress the primary gzip stream and return (payload, trailing_metadata).

    OpenWrt's ``append-metadata`` appends a JSON + FWx0 trailer after the gzip
    EOF marker, which causes Python's ``gzip.open().read()`` to raise
    ``BadGzipFile`` when it attempts to read a second concatenated gzip member.
    """
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    chunks: list[bytes] = []
    trailing = bytearray()
    with img_gz.open("rb") as fh:
        while True:
            buf = fh.read(1024 * 1024)
            if not buf:
                break
            if not decompressor.eof:
                chunks.append(decompressor.decompress(buf))
                if decompressor.eof:
                    trailing.extend(decompressor.unused_data)
            else:
                trailing.extend(buf)
    if not decompressor.eof:
        raise VerificationError("Truncated or invalid gzip image stream")
    chunks.append(decompressor.flush())
    return b"".join(chunks), bytes(trailing)


def verify_sysupgrade_image(img_gz: Path) -> dict[str, object]:
    raw, trailing = decompress_gzip_stream(img_gz)

    if len(raw) < (EXPECTED_BOOT_LBA + 16) * SECTOR_SIZE:
        raise VerificationError(f"Image too small: {len(raw)} bytes")

    # Verify Rockchip U-Boot is written at sector 64 (32 KiB)
    spl_window = raw[64 * SECTOR_SIZE : 65 * SECTOR_SIZE]
    if all(b == 0 for b in spl_window):
        raise VerificationError("No U-Boot payload found at sector 64")

    parts = parse_mbr(raw[:512])
    if len(parts) < 3:
        raise VerificationError(f"Expected >= 3 MBR partitions (boot, squashfs, overlay), found {len(parts)}")

    (_, p1_start, p1_count), (_, p2_start, p2_count), (_, p3_start, p3_count) = parts[:3]
    if p1_start != EXPECTED_BOOT_LBA:
        raise VerificationError(f"p1 start LBA {p1_start} != expected {EXPECTED_BOOT_LBA} (16 MiB)")
    if p1_count < MIN_BOOT_SECTORS:
        raise VerificationError(f"p1 too small: {p1_count} sectors (< 32 MiB)")
    if p2_count < MIN_ROOT_SECTORS:
        raise VerificationError(f"p2 too small: {p2_count} sectors (< 128 MiB)")

    p2_offset = p2_start * SECTOR_SIZE
    if p2_offset + len(SQUASHFS_MAGIC) > len(raw):
        raise VerificationError("Image truncated before p2 SquashFS rootfs")
    p2_magic = raw[p2_offset : p2_offset + len(SQUASHFS_MAGIC)]
    if p2_magic != SQUASHFS_MAGIC:
        raise VerificationError(f"p2 does not start with SquashFS magic (got {p2_magic!r})")

    p3_offset = p3_start * SECTOR_SIZE
    if p3_offset + len(ISTOREOS_RESET_MAGIC) > len(raw):
        raise VerificationError("Image truncated before p3 overlay RESET000 marker")
    p3_magic = raw[p3_offset : p3_offset + len(ISTOREOS_RESET_MAGIC)]
    if p3_magic != ISTOREOS_RESET_MAGIC:
        raise VerificationError(f"p3 does not start with iStoreOS RESET000 marker (got {p3_magic!r})")

    return {
        "image_bytes": len(raw),
        "has_sysupgrade_metadata": b"metadata_version" in trailing,
        "p1": {"start_lba": p1_start, "sectors": p1_count, "mib": round(p1_count * SECTOR_SIZE / (1024 * 1024), 1)},
        "p2": {"start_lba": p2_start, "sectors": p2_count, "mib": round(p2_count * SECTOR_SIZE / (1024 * 1024), 1), "magic": "hsqs"},
        "p3": {"start_lba": p3_start, "sectors": p3_count, "magic": "RESET000"},
    }


def verify_dtb(dtb_path: Path) -> None:
    dtc = shutil.which("dtc")
    if not dtc:
        return
    result = subprocess.run(
        [dtc, "-I", "dtb", "-O", "dts", str(dtb_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    dts = result.stdout
    for token in ("rockchip,fine3399", "fine3399,st7735s"):
        if token not in dts:
            raise VerificationError(f"Compiled DTB is missing expected compatible token: {token}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    parser.add_argument("--workdir", type=Path, default=None)
    args = parser.parse_args()

    imgs = sorted(args.dist.glob("*-fine3399-squashfs-sysupgrade.img.gz"))
    if len(imgs) != 1:
        raise VerificationError(f"Expected exactly 1 sysupgrade image in {args.dist}, found {len(imgs)}")
    manifest = args.dist / "packages.manifest"
    if not manifest.is_file():
        raise VerificationError(f"Missing manifest: {manifest}")

    img_info = verify_sysupgrade_image(imgs[0])
    packages = verify_manifest(manifest)

    dtb = args.dist / "rk3399-fine3399.dtb"
    if dtb.is_file():
        verify_dtb(dtb)

    reported_keys = (
        "kernel",
        "uhttpd",
        "dropbear",
        "dnsmasq-full",
        "odhcpd-ipv6only",
        "kmod-fine3399-st7735s",
        "fine3399-lcd",
        "luci-app-fine3399-lcd",
        "kmod-drm-rockchip",
    )
    summary = {
        "image": imgs[0].name,
        "layout": img_info,
        "package_count": len(packages),
        "key_packages": {k: packages[k] for k in reported_keys if k in packages},
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
