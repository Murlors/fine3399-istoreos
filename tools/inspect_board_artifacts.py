#!/usr/bin/env python3
"""Snapshot and audit Fine3399 U-Boot (default vs DDR diag) and Linux board artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_kconfig(path: Path) -> dict[str, str]:
    cfg: dict[str, str] = {}
    if not path.is_file():
        return cfg
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        m_unset = re.match(r"^# (CONFIG_[A-Za-z0-9_]+) is not set$", line)
        if m_unset:
            cfg[m_unset.group(1)] = "n"
        elif line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            cfg[k] = v.strip('"')
    return cfg


def parse_int(val: str | None) -> int | None:
    if not val or val in ("n", "y"):
        return None
    try:
        return int(val, 0)
    except ValueError:
        return None


def find_tool(toolchain_bin: Path | None, name: str) -> str | None:
    if toolchain_bin and toolchain_bin.is_dir():
        for cand in sorted(toolchain_bin.glob(f"*{name}")):
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
    return shutil.which(name)


def decompile_dtb(dtb: Path, dts: Path, dtc: str | None) -> bool:
    if not dtb.is_file() or not dtc:
        return False
    res = subprocess.run([dtc, "-I", "dtb", "-O", "dts", "-o", str(dts), str(dtb)], capture_output=True)
    return res.returncode == 0 and dts.is_file()


def inspect_elf(elf: Path, readelf: str | None) -> dict[str, Any]:
    out: dict[str, Any] = {"sections": {}, "bss_span": None}
    if not elf.is_file() or not readelf:
        return out
    res = subprocess.run([readelf, "-SW", str(elf)], capture_output=True, text=True)
    for line in res.stdout.splitlines() if res.returncode == 0 else ():
        m = re.match(r"^\s*\[\s*\d+\]\s+(\S+)\s+\S+\s+[0-9a-fA-F]+\s+[0-9a-fA-F]+\s+([0-9a-fA-F]+)\b", line)
        if m and m.group(1) in (".text", ".rodata", ".data", "__u_boot_list", ".bss"):
            out["sections"][m.group(1)] = int(m.group(2), 16)
    syms: dict[str, int] = {}
    sres = subprocess.run([readelf, "-sW", str(elf)], capture_output=True, text=True)
    for line in sres.stdout.splitlines() if sres.returncode == 0 else ():
        parts = line.split()
        if len(parts) >= 8 and parts[-1] in ("__bss_start", "__bss_end"):
            try:
                syms[parts[-1]] = int(parts[1], 16)
            except ValueError:
                pass
    if "__bss_start" in syms and "__bss_end" in syms:
        out["bss_span"] = syms["__bss_end"] - syms["__bss_start"]
    return out


def decode_aarch64_pctl_lines(lines: list[str]) -> dict[str, Any]:
    """Decode raw 32-bit AArch64 words for dmb -> str w*, [sp, #*] near phy[957]/ctl[203]."""
    insn_re = re.compile(r"^\s*[0-9a-fA-F]+:\s+([0-9a-fA-F]{8})\s+")
    parsed = [(i, int(m.group(1), 16)) for i, ln in enumerate(lines) if (m := insn_re.match(ln))]

    def is_lsu32_imm(w: int, imm12: int) -> bool:
        return (w & 0xFF800000) == 0xB9000000 and ((w >> 10) & 0xFFF) == imm12

    phy957 = [i for i, (_, w) in enumerate(parsed) if is_lsu32_imm(w, 957)]
    ctl203 = [i for i, (_, w) in enumerate(parsed) if is_lsu32_imm(w, 203)]
    dmb_sp: list[int] = []
    for i, (_, w) in enumerate(parsed):
        if (w & 0xFFFFF0FF) == 0xD50330BF:  # any DMB (e.g. dmb sy = 0xd5033fbf)
            for k in range(1, 4):
                if i + k < len(parsed) and (parsed[i + k][1] & 0xFFC003E0) == 0xB90003E0:
                    dmb_sp.append(i + k)
                    break

    anchors = set(phy957) | set(ctl203)
    pctl_sp = [p for p in dmb_sp if not anchors or any(abs(p - a) <= 80 for a in anchors)]
    keep: set[int] = set()
    for p in (pctl_sp or dmb_sp):
        ln_i = parsed[p][0]
        keep.update(range(max(0, ln_i - 3), min(len(lines), ln_i + 4)))

    return {
        "instructions_scanned": len(parsed),
        "phy957_accesses": len(phy957),
        "ctl203_accesses": len(ctl203),
        "dmb_sp_store_hits": len(dmb_sp),
        "pctl_context_sp_store_hits": len(pctl_sp),
        "excerpt": [lines[i] for i in sorted(keep)[:48]],
    }


def extract_pctl_disasm(elf: Path, objdump: str | None, out_path: Path) -> dict[str, Any]:
    summary: dict[str, Any] = {"disasm_generated": False, "matched_symbols": []}
    if not elf.is_file() or not objdump:
        return summary
    res = subprocess.run([objdump, "-d", str(elf)], capture_output=True, text=True)
    if res.returncode != 0:
        return summary

    targets = ("pctl_start", "sdram_init", "rk3399_dmc_init", "rk3399_dmc_probe")
    lines = res.stdout.splitlines()
    blocks: dict[str, list[str]] = {}
    cur: str | None = None
    buf: list[str] = []
    hdr_re = re.compile(r"^[0-9a-fA-F]+\s+<([^>]+)>:$")
    for ln in lines:
        if m := hdr_re.match(ln):
            if cur and cur.split(".", 1)[0] in targets:
                blocks[cur] = buf
            cur, buf = m.group(1), [ln]
        elif cur is not None:
            buf.append(ln)
    if cur and cur.split(".", 1)[0] in targets:
        blocks[cur] = buf

    ordered = [n for b in targets for n in sorted(blocks) if n.split(".", 1)[0] == b]
    summary["matched_symbols"] = ordered
    scoped = [ln for n in ordered for ln in ([f"=== <{n}> ==="] + blocks[n] + [""])]
    decoded = decode_aarch64_pctl_lines(scoped) if scoped else decode_aarch64_pctl_lines(lines)
    if scoped and decoded["pctl_context_sp_store_hits"] == 0 and decoded["phy957_accesses"] == 0:
        decoded = decode_aarch64_pctl_lines(lines)
    dump_lines = scoped or decoded["excerpt"]
    if dump_lines:
        out_path.write_text("\n".join(dump_lines) + "\n", encoding="utf-8")
        summary["disasm_generated"] = True
    summary.update(decoded)
    return summary


def audit_dts_text(dts: Path) -> dict[str, Any]:
    if not dts.is_file():
        return {"exists": False}
    text = dts.read_text(encoding="utf-8", errors="replace")
    dmc_clk = None
    if m := re.search(r"^(?P<ind>[ \t]+)dmc(?:@[0-9a-fA-F]+)?\s*\{(.*?)\n(?P=ind)\};", text, re.M | re.S):
        if mc := re.search(r"clocks\s*=\s*<([^>]+)>;", m.group(2)):
            dmc_clk = mc.group(1).strip()

    vc_uv: list[str] = []
    if m := re.search(r"^(?P<ind>[ \t]+)DCDC_REG1\s*\{(.*?)\n(?P=ind)\};", text, re.M | re.S):
        for prop in ("regulator-min-microvolt", "regulator-max-microvolt", "regulator-init-microvolt"):
            if mp := re.search(rf"{prop}\s*=\s*<([^>]+)>;", m.group(2)):
                raw = mp.group(1).strip()
                pv = parse_int(raw)
                vc_uv.append(f"{prop}={raw}" + (f"({pv}uV)" if pv is not None else ""))

    return {
        "exists": True,
        "has_i2c0": bool(re.search(r"i2c@ff3c0000\s*\{", text)),
        "has_rk808": bool(re.search(r"pmic@1b\s*\{", text)),
        "has_vdd_center": bool(re.search(r'regulator-name\s*=\s*"vdd_center"', text)),
        "vdd_center_uv": vc_uv,
        "has_vdd_log": bool(re.search(r'regulator-name\s*=\s*"vdd_log"', text)),
        "has_dmc": bool(re.search(r"rockchip,rk3399-dmc", text)),
        "dmc_clocks": dmc_clk,
    }


def check_subblob(container: Path, needle: Path) -> dict[str, Any]:
    if not container.is_file() or not needle.is_file():
        return {"container": container.name, "needle": needle.name, "status": "MISSING", "offset": None, "size": None, "sha256": None}
    nb = needle.read_bytes()
    off = container.read_bytes().find(nb)
    return {
        "container": container.name,
        "needle": needle.name,
        "status": "MATCH" if off >= 0 else "MISMATCH",
        "offset": off if off >= 0 else None,
        "size": len(nb),
        "sha256": sha256_bytes(nb),
    }


def count_bytes(path: Path, token: bytes) -> int:
    return path.read_bytes().count(token) if (token and path.is_file()) else 0


def cmd_snapshot_uboot(args: argparse.Namespace) -> int:
    ub, out = args.uboot_build_dir.resolve(), args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    tc = args.toolchain_bin.resolve() if args.toolchain_bin else None
    readelf, objdump = find_tool(tc, "readelf"), find_tool(tc, "objdump")
    dtc = str(ub / "scripts/dtc/dtc") if (ub / "scripts/dtc/dtc").is_file() else shutil.which("dtc")

    copy_map = {
        ".config": "uboot.config",
        "include/generated/autoconf.h": "autoconf.h",
        "tpl/u-boot-tpl.dtb": "u-boot-tpl.dtb",
        "spl/u-boot-spl.dtb": "u-boot-spl.dtb",
        "u-boot.dtb": "u-boot.dtb",
        "tpl/u-boot-tpl.map": "u-boot-tpl.map",
        "spl/u-boot-spl.map": "u-boot-spl.map",
        "u-boot.map": "u-boot.map",
        "tpl/u-boot-tpl-nodtb.bin": "u-boot-tpl-nodtb.bin",
        "tpl/u-boot-tpl.bin": "u-boot-tpl.bin",
        "spl/u-boot-spl-nodtb.bin": "u-boot-spl-nodtb.bin",
        "spl/u-boot-spl.bin": "u-boot-spl.bin",
        "idbloader.img": "idbloader.img",
        "u-boot.itb": "u-boot.itb",
        "u-boot-rockchip.bin": "u-boot-rockchip.bin",
    }
    files: dict[str, dict[str, Any]] = {}
    for src_rel, dst_name in copy_map.items():
        src, dst = ub / src_rel, out / dst_name
        if src.is_file():
            shutil.copy2(src, dst)
            files[dst_name] = {"size": dst.stat().st_size, "sha256": sha256_bytes(dst.read_bytes())}
        else:
            files[dst_name] = {"size": None, "sha256": None}

    dts_audit = {}
    for st, dtb_n, dts_n in (
        ("tpl", "u-boot-tpl.dtb", "u-boot-tpl.dts"),
        ("spl", "u-boot-spl.dtb", "u-boot-spl.dts"),
        ("proper", "u-boot.dtb", "u-boot.dts"),
    ):
        decompile_dtb(out / dtb_n, out / dts_n, dtc)
        dts_audit[st] = audit_dts_text(out / dts_n)

    cfg = parse_kconfig(out / "uboot.config")
    key_cfg = {
        k: cfg.get(k, "unset")
        for k in (
            "CONFIG_FINE3399_DDR_DIAG",
            "CONFIG_FINE3399_BUILD_ID",
            "CONFIG_RAM_ROCKCHIP_LPDDR4",
            "CONFIG_RAM_ROCKCHIP_DEBUG",
            "CONFIG_OF_SPL_REMOVE_PROPS",
            "CONFIG_TPL_TEXT_BASE",
            "CONFIG_TPL_STACK",
            "CONFIG_TPL_SYS_MALLOC_F_LEN",
            "CONFIG_SPL_MAX_SIZE",
            "CONFIG_SPL_SYS_MALLOC_F_LEN",
        )
    }

    elfs = {
        "tpl": inspect_elf(ub / "tpl/u-boot-tpl", readelf),
        "spl": inspect_elf(ub / "spl/u-boot-spl", readelf),
    }

    tpl_span = ((parse_int(cfg.get("CONFIG_TPL_STACK")) or 0xFF8EFFFF) + 1) - (
        parse_int(cfg.get("CONFIG_TPL_TEXT_BASE")) or 0xFF8C2000
    )
    tpl_malloc = parse_int(cfg.get("CONFIG_TPL_SYS_MALLOC_F_LEN")) or parse_int(cfg.get("CONFIG_SYS_MALLOC_F_LEN")) or 0
    tpl_nodtb = files["u-boot-tpl-nodtb.bin"]["size"] or 0
    tpl_dtb = files["u-boot-tpl.dtb"]["size"] or 0
    tpl_bin = files["u-boot-tpl.bin"]["size"] or 0
    tpl_bss = max(elfs["tpl"]["sections"].get(".bss", 0), elfs["tpl"]["bss_span"] or 0)
    tpl_budget = {
        "sram_span": tpl_span,
        "brom_limit": 0x2E000,
        "brom_headroom": 0x2E000 - (tpl_bin + 4),
        "bss_size": tpl_bss,
        "malloc_f_len": tpl_malloc,
        "stack_headroom_conservative": tpl_span - (tpl_nodtb + tpl_dtb + tpl_bss + tpl_malloc),
    }

    spl_max = parse_int(cfg.get("CONFIG_SPL_MAX_SIZE")) or 0x40000
    spl_malloc = parse_int(cfg.get("CONFIG_SPL_SYS_MALLOC_F_LEN")) or parse_int(cfg.get("CONFIG_SYS_MALLOC_F_LEN")) or 0
    spl_bin = files["u-boot-spl.bin"]["size"] or 0
    spl_bss = max(elfs["spl"]["sections"].get(".bss", 0), elfs["spl"]["bss_span"] or 0)
    spl_budget = {
        "max_size": spl_max,
        "image_headroom": spl_max - spl_bin,
        "bss_size": spl_bss,
        "malloc_f_len": spl_malloc,
    }

    parity = [
        check_subblob(out / "u-boot-rockchip.bin", out / "u-boot-tpl.dtb"),
        check_subblob(out / "u-boot-rockchip.bin", out / "u-boot-spl.dtb"),
        check_subblob(out / "u-boot-rockchip.bin", out / "u-boot.dtb"),
        check_subblob(out / "u-boot.itb", out / "u-boot.dtb"),
        check_subblob(out / "u-boot-rockchip.bin", out / "idbloader.img"),
        check_subblob(out / "u-boot-rockchip.bin", out / "u-boot.itb"),
    ]

    ac_txt = (out / "autoconf.h").read_text(encoding="utf-8", errors="replace") if (out / "autoconf.h").is_file() else ""
    bid = args.expected_build_id or ""
    metrics = {
        "label": args.label,
        "key_config": key_cfg,
        "autoconf": {
            "exists": (out / "autoconf.h").is_file(),
            "has_diag": "#define CONFIG_FINE3399_DDR_DIAG 1" in ac_txt,
        },
        "build_id": {
            "expected": bid or None,
            "in_tpl_bin": count_bytes(out / "u-boot-tpl.bin", bid.encode()) if bid else None,
            "in_rockchip_bin": count_bytes(out / "u-boot-rockchip.bin", bid.encode()) if bid else None,
        },
        "diag_strings": {
            "tpl_bin": count_bytes(out / "u-boot-tpl.bin", b"[DDR-DIAG]"),
            "spl_bin": count_bytes(out / "u-boot-spl.bin", b"[DDR-DIAG]"),
        },
        "files": files,
        "elfs": elfs,
        "tpl_budget": tpl_budget,
        "spl_budget": spl_budget,
        "dts_audit": dts_audit,
        "parity": parity,
        "pctl_disasm": extract_pctl_disasm(ub / "tpl/u-boot-tpl", objdump, out / "pctl_start.disasm"),
    }
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    print(f"Snapshotted U-Boot ({args.label}) -> {out}")
    return 0


def fmt_b(v: int | None) -> str:
    return "N/A" if v is None else f"{v:,} B ({v / 1024:.2f} KiB)"


def fmt_d(a: int | None, b: int | None) -> str:
    if a is None or b is None:
        return "N/A"
    return f"{b - a:+,} B"


def cmd_report(args: argparse.Namespace) -> int:
    dm = json.loads((args.default_dir / "metrics.json").read_text(encoding="utf-8"))
    om = json.loads((args.diag_dir / "metrics.json").read_text(encoding="utf-8"))

    kout, ldir = args.kernel_out.resolve(), args.linux_build_dir.resolve()
    kout.mkdir(parents=True, exist_ok=True)
    lcfg: dict[str, str] = {}
    if (ldir / ".config").is_file():
        shutil.copy2(ldir / ".config", kout / "linux.config")
        lcfg = parse_kconfig(kout / "linux.config")

    ldtb_audit: dict[str, Any] = {"exists": False}
    if args.linux_dtb and args.linux_dtb.is_file():
        shutil.copy2(args.linux_dtb, kout / "rk3399-fine3399.dtb")
        decompile_dtb(kout / "rk3399-fine3399.dtb", kout / "rk3399-fine3399.dts", shutil.which("dtc"))
        ldtb_audit = audit_dts_text(kout / "rk3399-fine3399.dts")

    kimgs = {n: (ldir / p).stat().st_size if (ldir / p).is_file() else None for n, p in (("Image", "arch/arm64/boot/Image"), ("Image.gz", "arch/arm64/boot/Image.gz"), ("vmlinux", "vmlinux"))}

    failures: list[str] = []
    if dm["key_config"]["CONFIG_FINE3399_DDR_DIAG"] == "y" or dm["autoconf"]["has_diag"] or dm["diag_strings"]["tpl_bin"] != 0:
        failures.append("Default (FINE3399_DDR_DIAG=0) unexpectedly contains DDR_DIAG")
    if om["key_config"]["CONFIG_FINE3399_DDR_DIAG"] != "y" or (om["autoconf"]["exists"] and not om["autoconf"]["has_diag"]) or om["diag_strings"]["tpl_bin"] == 0:
        failures.append("Diag (FINE3399_DDR_DIAG=1) missing DDR_DIAG in .config/autoconf.h/u-boot-tpl.bin")
    if dm["files"]["u-boot-tpl.bin"]["sha256"] == om["files"]["u-boot-tpl.bin"]["sha256"]:
        failures.append("Default and Diag u-boot-tpl.bin SHA-256 identical (isolation failure)")

    for lbl, m in (("default", dm), ("diag", om)):
        bid = m["build_id"]
        if bid["expected"] and (not bid["in_tpl_bin"] or not bid["in_rockchip_bin"]):
            failures.append(f"Build ID '{bid['expected']}' missing in packed binary ({lbl})")
        for chk in m["parity"]:
            if chk["status"] != "MATCH":
                failures.append(f"Packed parity failed ({lbl}): {chk['needle']} in {chk['container']} -> {chk['status']}")
        if m["tpl_budget"]["brom_headroom"] <= 0 or m["tpl_budget"]["stack_headroom_conservative"] < 8192:
            failures.append(f"TPL headroom insufficient ({lbl}): {m['tpl_budget']}")
        if m["spl_budget"]["image_headroom"] <= 0:
            failures.append(f"SPL exceeds SPL_MAX_SIZE ({lbl}): {m['spl_budget']}")

    req_ksyms = ("CONFIG_IKCONFIG", "CONFIG_IKCONFIG_PROC", "CONFIG_MEMTEST", "CONFIG_ROCKCHIP_VOP", "CONFIG_STAGING", "CONFIG_NVME_HWMON")
    for s in req_ksyms:
        if lcfg.get(s) != "y":
            failures.append(f"Linux .config missing {s}=y")

    out: list[str] = [
        "========================================================================",
        f"Fine3399 Stage-1 Board Audit Report  |  Status: {'PASS' if not failures else 'FAIL'}",
        "========================================================================",
    ]
    if failures:
        out.extend([f"  FAIL: {f}" for f in failures])

    out.extend(["", "## 1. U-Boot Default (diag=0) vs Diag (diag=1) Sizes & SRAM/SPL Budget", f"{'Metric':<38} {'Default (0)':>22} {'Diag (1)':>22} {'Delta':>12}", "-" * 96])
    row = lambda k, a, b: out.append(f"{k:<38} {fmt_b(a):>22} {fmt_b(b):>22} {fmt_d(a, b):>12}")
    for f in ("u-boot-tpl-nodtb.bin", "u-boot-tpl.dtb", "u-boot-tpl.bin", "u-boot-spl-nodtb.bin", "u-boot-spl.dtb", "u-boot-spl.bin", "u-boot.dtb", "idbloader.img", "u-boot.itb", "u-boot-rockchip.bin"):
        row(f, dm["files"][f]["size"], om["files"][f]["size"])
    for sec in (".text", ".rodata", ".data", ".bss"):
        row(f"TPL ELF {sec}", dm["elfs"]["tpl"]["sections"].get(sec), om["elfs"]["tpl"]["sections"].get(sec))
    for k, t in (("brom_headroom", "TPL BootROM headroom (0x2e000)"), ("malloc_f_len", "TPL early malloc_f"), ("stack_headroom_conservative", "TPL stack headroom (conservative)")):
        row(t, dm["tpl_budget"][k], om["tpl_budget"][k])
    for k, t in (("image_headroom", "SPL image headroom (SPL_MAX_SIZE)"), ("bss_size", "SPL ELF .bss"), ("malloc_f_len", "SPL early malloc_f")):
        row(t, dm["spl_budget"][k], om["spl_budget"][k])

    out.extend([
        "",
        "## 2. Isolation, Build Identity & Key Config",
        f"  default: diag_hits={dm['diag_strings']} autoconf={dm['autoconf']} build_id={dm['build_id']} tpl_sha={(dm['files']['u-boot-tpl.bin']['sha256'] or 'N/A')[:16]}",
        f"  diag:    diag_hits={om['diag_strings']} autoconf={om['autoconf']} build_id={om['build_id']} tpl_sha={(om['files']['u-boot-tpl.bin']['sha256'] or 'N/A')[:16]}",
        f"  OF_SPL_REMOVE_PROPS={dm['key_config']['CONFIG_OF_SPL_REMOVE_PROPS']}",
        "",
        "## 3. Stage DTB Audit (Default + Linux)",
        f"{'Stage':<8} {'i2c0':<6} {'rk808':<6} {'vdd_ctr':<8} {'vdd_log':<8} {'dmc':<6} Details",
        "-" * 96,
    ])
    for st, info in (("TPL", dm["dts_audit"]["tpl"]), ("SPL", dm["dts_audit"]["spl"]), ("Proper", dm["dts_audit"]["proper"]), ("Linux", ldtb_audit)):
        if not info.get("exists"):
            out.append(f"{st:<8} MISSING")
        else:
            out.append(f"{st:<8} {str(info['has_i2c0']):<6} {str(info['has_rk808']):<6} {str(info['has_vdd_center']):<8} {str(info['has_vdd_log']):<8} {str(info['has_dmc']):<6} dmc_clocks=<{info['dmc_clocks']}> vdd_center={info['vdd_center_uv']}")

    out.extend(["", "## 4. Packed Binary vs Standalone DTB Parity"])
    for lbl, m in (("default", dm), ("diag", om)):
        for c in m["parity"]:
            off = f"0x{c['offset']:x}" if c["offset"] is not None else "N/A"
            out.append(f"  [{lbl:<7}] {c['status']:<8} {c['needle']:<16} in {c['container']:<20} off={off:<10} sha={(c['sha256'] or 'N/A')[:12]}")

    pd = dm["pctl_disasm"]
    out.extend([
        "",
        "## 5. pctl_start() Disassembly Audit (uboot-default/pctl_start.disasm)",
        f"  symbols={pd.get('matched_symbols')} scanned={pd.get('instructions_scanned', 0)} phy957={pd.get('phy957_accesses', 0)} ctl203={pd.get('ctl203_accesses', 0)} dmb_sp_stores={pd.get('dmb_sp_store_hits', 0)} pctl_ctx_sp_stores={pd.get('pctl_context_sp_store_hits', 0)}",
    ])
    for ex in pd.get("excerpt", [])[:24]:
        out.append(f"    {ex}")

    out.extend(["", "## 6. Linux 6.12 Effective Config & Kernel Sizes"])
    out.append("  " + " ".join(f"{s}={lcfg.get(s, 'unset')}" for s in req_ksyms))
    out.append("  " + " | ".join(f"{n}={fmt_b(sz)}" for n, sz in kimgs.items()))

    report = "\n".join(out) + "\n"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")
    print(report)
    return 1 if failures else 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    s1 = sub.add_parser("snapshot-uboot")
    s1.add_argument("--uboot-build-dir", required=True, type=Path)
    s1.add_argument("--out-dir", required=True, type=Path)
    s1.add_argument("--toolchain-bin", type=Path, default=None)
    s1.add_argument("--expected-build-id", default=None)
    s1.add_argument("--label", required=True)
    s2 = sub.add_parser("report")
    s2.add_argument("--default-dir", required=True, type=Path)
    s2.add_argument("--diag-dir", required=True, type=Path)
    s2.add_argument("--kernel-out", required=True, type=Path)
    s2.add_argument("--linux-build-dir", required=True, type=Path)
    s2.add_argument("--linux-dtb", type=Path, default=None)
    s2.add_argument("--out", required=True, type=Path)
    a = p.parse_args()
    return cmd_snapshot_uboot(a) if a.cmd == "snapshot-uboot" else cmd_report(a)


if __name__ == "__main__":
    raise SystemExit(main())
