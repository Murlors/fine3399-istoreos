#!/usr/bin/env python3
"""Snapshot and audit Fine3399 U-Boot (3-variant diag0/diag1/pmic1) and Linux board artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

HANDOFF_START = 0x001F0000
HANDOFF_END = 0x001F1000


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
    out: dict[str, Any] = {"sections": {}, "symbols": {}}
    if not elf.is_file() or not readelf:
        return out
    res = subprocess.run([readelf, "-SW", str(elf)], capture_output=True, text=True)
    for line in res.stdout.splitlines() if res.returncode == 0 else ():
        m = re.match(r"^\s*\[\s*\d+\]\s+(\S+)\s+\S+\s+[0-9a-fA-F]+\s+[0-9a-fA-F]+\s+([0-9a-fA-F]+)\b", line)
        if m and m.group(1) in (".text", ".rodata", ".data", "__u_boot_list", ".bss"):
            out["sections"][m.group(1)] = int(m.group(2), 16)
    sres = subprocess.run([readelf, "-sW", str(elf)], capture_output=True, text=True)
    want = ("_image_binary_end", "__bss_start", "__bss_end", "__bss_size", "fdtdec_setup")
    for line in sres.stdout.splitlines() if sres.returncode == 0 else ():
        parts = line.split()
        if len(parts) >= 8 and parts[-1] in want:
            try:
                out["symbols"][parts[-1]] = int(parts[1], 16)
            except ValueError:
                pass
    return out


def parse_map_symbols(map_path: Path) -> dict[str, int]:
    syms: dict[str, int] = {}
    if not map_path.is_file():
        return syms
    assign_re = re.compile(r"^\s+0x([0-9a-fA-F]+)\s+(_image_binary_end|__bss_start|__bss_end|__bss_size)\s*=")
    fn_re = re.compile(r"^\s+0x([0-9a-fA-F]+)\s+(fdtdec_setup)\s*$")
    for line in map_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if m := assign_re.match(line):
            syms[m.group(2)] = int(m.group(1), 16)
        elif m := fn_re.match(line):
            syms[m.group(2)] = int(m.group(1), 16)
    return syms


def decode_fdtdec_fdt_blob_vaddr(tpl_nodtb_path: Path, tpl_text_base: int, fdtdec_addr: int | None) -> int | None:
    """Decode AArch64 fdtdec_setup() to find the FDT address stored into gd->fdt_blob ([x18, #0x10])."""
    if fdtdec_addr is None or not tpl_nodtb_path.is_file():
        return None
    raw = tpl_nodtb_path.read_bytes()
    off = fdtdec_addr - tpl_text_base
    if off < 0 or off + 4 > len(raw):
        return None
    regs: dict[int, int] = {}
    for k in range(48):
        pos = off + k * 4
        if pos + 4 > len(raw):
            break
        pc = fdtdec_addr + k * 4
        w = struct.unpack_from("<I", raw, pos)[0]
        if w == 0xD65F03C0:  # ret
            break
        if (w & 0x9F000000) == 0x90000000:  # adrp x<Rd>, page
            imm = (((w >> 5) & 0x7FFFF) << 2) | ((w >> 29) & 0x3)
            if imm & (1 << 20):
                imm -= 1 << 21
            regs[w & 0x1F] = (pc & ~0xFFF) + (imm << 12)
        elif (w & 0x9F000000) == 0x10000000:  # adr x<Rd>, addr
            imm = (((w >> 5) & 0x7FFFF) << 2) | ((w >> 29) & 0x3)
            if imm & (1 << 20):
                imm -= 1 << 21
            regs[w & 0x1F] = pc + imm
        elif (w & 0xFF800000) == 0x91000000:  # add x<Rd>, x<Rn>, #imm12{, lsl #12}
            rn, rd = (w >> 5) & 0x1F, w & 0x1F
            if rn != 31 and rn in regs:
                val = ((w >> 10) & 0xFFF) << (12 if ((w >> 22) & 1) else 0)
                regs[rd] = regs[rn] + val
        elif (w & 0xFFE0FFE0) == 0xAA0003E0:  # mov x<Rd>, x<Rm> (orr xRd, xzr, xRm)
            rm, rd = (w >> 16) & 0x1F, w & 0x1F
            if rm in regs:
                regs[rd] = regs[rm]
        elif (w & 0xFFFFFFE0) == 0xF9000A40:  # str x<Rt>, [x18, #0x10] (gd->fdt_blob)
            rt = w & 0x1F
            if rt in regs:
                return regs[rt]
        elif (w & 0xFFC003E0) == 0xA9000240:  # stp x<Rt>, x<Rt2>, [x18, #imm]
            imm7 = (w >> 15) & 0x7F
            if imm7 & 0x40:
                imm7 -= 0x80
            byte_off = imm7 * 8
            rt, rt2 = w & 0x1F, (w >> 10) & 0x1F
            if byte_off == 0x10 and rt in regs:
                return regs[rt]
            if byte_off == 0x08 and rt2 in regs:
                return regs[rt2]
    return None


def check_tpl_bss_dtb_layout(
    tpl_text_base: int,
    nodtb_size: int,
    dtb_size: int,
    tpl_nodtb_path: Path,
    tpl_bin_path: Path,
    tpl_dtb_path: Path,
    syms: dict[str, int],
) -> dict[str, Any]:
    """Verify TPL .bss [__bss_start, __bss_end) never overlaps TPL DTB in SRAM."""
    img_end = syms.get("_image_binary_end")
    bss_start = syms.get("__bss_start")
    bss_end = syms.get("__bss_end")
    bss_size = syms.get("__bss_size")
    fdtdec_setup_addr = syms.get("fdtdec_setup")
    fdtdec_vaddr = decode_fdtdec_fdt_blob_vaddr(tpl_nodtb_path, tpl_text_base, fdtdec_setup_addr)
    dtb_off = None
    tpl_bin_size = tpl_bin_path.stat().st_size if tpl_bin_path.is_file() else None
    if tpl_bin_path.is_file() and tpl_dtb_path.is_file():
        off = tpl_bin_path.read_bytes().find(tpl_dtb_path.read_bytes())
        if off >= 0:
            dtb_off = off
    dtb_vaddr = (tpl_text_base + dtb_off) if dtb_off is not None else None
    dtb_vend = (dtb_vaddr + dtb_size) if (dtb_vaddr is not None and dtb_size) else None

    overlap = None
    if bss_start is not None and bss_end is not None and dtb_vaddr is not None and dtb_vend is not None:
        overlap = max(bss_start, dtb_vaddr) < min(bss_end, dtb_vend)

    expected_padded_size = (
        nodtb_size + bss_size + dtb_size
        if (nodtb_size and dtb_size and bss_size is not None)
        else None
    )
    return {
        "tpl_text_base": tpl_text_base,
        "image_binary_end": img_end,
        "bss_start": bss_start,
        "bss_end": bss_end,
        "bss_size": bss_size,
        "dtb_file_offset": dtb_off,
        "dtb_vaddr": dtb_vaddr,
        "dtb_vend": dtb_vend,
        "fdtdec_setup_addr": fdtdec_setup_addr,
        "fdtdec_vaddr": fdtdec_vaddr,
        "tpl_bin_size": tpl_bin_size,
        "expected_padded_size": expected_padded_size,
        "overlap": overlap,
    }


def parse_fit_load_segments(itb_path: Path) -> list[dict[str, Any]]:
    """Pure-Python FDT parser extracting /images/* load + data-size segments from u-boot.itb."""
    if not itb_path.is_file():
        return []
    data = itb_path.read_bytes()
    if len(data) < 40 or struct.unpack(">I", data[:4])[0] != 0xD00DFEED:
        return []
    _, _, off_struct, off_strings, _, _, _, _, sz_str, sz_struct = struct.unpack(">10I", data[:40])
    strings = data[off_strings : off_strings + sz_str]
    p, end = off_struct, off_struct + sz_struct
    path: list[str] = []
    imgs: dict[str, dict[str, Any]] = {}
    while p + 4 <= end:
        tok = struct.unpack(">I", data[p : p + 4])[0]
        p += 4
        if tok == 1:
            z = data.index(b"\x00", p)
            path.append(data[p:z].decode("utf-8", errors="replace"))
            p = (z + 4) & ~3
        elif tok == 2:
            if path:
                path.pop()
        elif tok == 3:
            plen, nameoff = struct.unpack(">II", data[p : p + 8])
            p += 8
            z = strings.index(b"\x00", nameoff)
            pname = strings[nameoff:z].decode("utf-8", errors="replace")
            pval = data[p : p + plen]
            p = (p + plen + 3) & ~3
            clean_path = [seg for seg in path if seg]
            if len(clean_path) == 2 and clean_path[0] == "images" and pname in ("load", "data-size", "type"):
                entry = imgs.setdefault(clean_path[1], {"name": clean_path[1]})
                if pname in ("load", "data-size"):
                    entry[pname] = struct.unpack(">I", pval)[0] if plen == 4 else (struct.unpack(">Q", pval)[0] if plen == 8 else None)
                else:
                    entry[pname] = pval.rstrip(b"\x00").decode("utf-8", errors="replace")
        elif tok == 9:
            break
    out = []
    for name, info in sorted(imgs.items()):
        load = info.get("load")
        size = info.get("data-size") or 0
        if load is not None:
            seg_end = load + size
            overlaps_handoff = max(load, HANDOFF_START) < min(seg_end, HANDOFF_END)
            out.append({"name": name, "load": load, "size": size, "end": seg_end, "overlaps_handoff": overlaps_handoff})
    return out


def decode_aarch64_pctl_lines(lines: list[str]) -> dict[str, Any]:
    """Verify AArch64 pctl_start() writes of 0x01000000/0x01000100 after dmb to [sp, #*] near phy[957]/ctl[203]."""
    insn_re = re.compile(r"^\s*[0-9a-fA-F]+:\s+([0-9a-fA-F]{8})\s+")
    parsed = [(i, int(m.group(1), 16)) for i, ln in enumerate(lines) if (m := insn_re.match(ln))]

    def is_lsu32_imm(w: int, imm12: int) -> bool:
        return (w & 0xFF800000) == 0xB9000000 and ((w >> 10) & 0xFFF) == imm12

    def is_pctl_const_mov(w: int) -> int | None:
        # mov w<Rd>, #0x1000000 (0x52a02000 | Rd) or mov w<Rd>, #0x1000100 (0x320883e0 | Rd)
        if (w & 0xFFFFFFE0) in (0x52A02000, 0x320883E0):
            return w & 0x1F
        return None

    phy957 = [i for i, (_, w) in enumerate(parsed) if is_lsu32_imm(w, 957)]
    ctl203 = [i for i, (_, w) in enumerate(parsed) if is_lsu32_imm(w, 203)]
    dmb_const_sp: list[int] = []
    seen_stores: set[int] = set()
    for i, (_, w) in enumerate(parsed):
        if (w & 0xFFFFF0FF) == 0xD50330BF:  # any DMB (e.g. dmb sy = 0xd5033fbf)
            const_regs: set[int] = set()
            for b in range(max(0, i - 2), i):
                rd = is_pctl_const_mov(parsed[b][1])
                if rd is not None:
                    const_regs.add(rd)
            for k in range(1, 7):
                if i + k >= len(parsed):
                    break
                wk = parsed[i + k][1]
                if (wk & 0xFFFFF0FF) == 0xD50330BF:
                    break
                rd = is_pctl_const_mov(wk)
                if rd is not None:
                    const_regs.add(rd)
                elif (wk & 0xFFC003E0) == 0xB90003E0 and (wk & 0x1F) in const_regs:
                    if (i + k) not in seen_stores:
                        seen_stores.add(i + k)
                        dmb_const_sp.append(i + k)
                    break

    anchors = set(phy957) | set(ctl203)
    pctl_sp = [p for p in dmb_const_sp if not anchors or any(abs(p - a) <= 80 for a in anchors)]
    keep: set[int] = set()
    for p in (pctl_sp or dmb_const_sp):
        ln_i = parsed[p][0]
        keep.update(range(max(0, ln_i - 4), min(len(lines), ln_i + 3)))

    return {
        "instructions_scanned": len(parsed),
        "phy957_accesses": len(phy957),
        "ctl203_accesses": len(ctl203),
        "dmb_sp_store_hits": len(dmb_const_sp),
        "pctl_context_sp_store_hits": len(pctl_sp),
        "excerpt": [lines[i] for i in sorted(keep)[:56]],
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
    # Match any node name (dmc, memory-controller, dmc@...) containing rockchip,rk3399-dmc
    for m in re.finditer(r"^(?P<ind>[ \t]+)[A-Za-z0-9_,-]+(?:@[0-9a-fA-F]+)?\s*\{(.*?)\n(?P=ind)\};", text, re.M | re.S):
        body = m.group(2)
        if '"rockchip,rk3399-dmc"' in body:
            if mc := re.search(r"clocks\s*=\s*<([^>]+)>;", body):
                dmc_clk = mc.group(1).strip()
            break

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


def check_spl_identical_except_build_id(base_spl: Path, base_id: str, other_spl: Path, other_id: str) -> dict[str, Any]:
    """Verify SPL binary is byte-for-byte identical except for the expected LOCALVERSION build-ID string."""
    if not base_spl.is_file() or not other_spl.is_file():
        return {"ok": False, "diff_bytes": None, "reason": "missing_file"}
    b1, b2 = base_spl.read_bytes(), other_spl.read_bytes()
    if len(b1) != len(b2):
        return {"ok": False, "diff_bytes": abs(len(b1) - len(b2)), "reason": "size_mismatch"}
    m1 = b1.replace(base_id.encode(), b"X" * len(base_id)) if base_id else b1
    m2 = b2.replace(other_id.encode(), b"X" * len(other_id)) if other_id else b2
    if len(m1) != len(m2):
        return {"ok": False, "diff_bytes": abs(len(m1) - len(m2)), "reason": "build_id_len_mismatch"}
    diffs = sum(1 for x, y in zip(m1, m2) if x != y)
    return {"ok": diffs == 0, "diff_bytes": diffs, "reason": "ok" if diffs == 0 else "non_banner_diff"}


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
            "CONFIG_FINE3399_DDR_DIAG_PMIC",
            "CONFIG_FINE3399_BUILD_ID",
            "CONFIG_OF_BOARD_SETUP",
            "CONFIG_TPL_SEPARATE_BSS",
            "CONFIG_SPL_SEPARATE_BSS",
            "CONFIG_BOARD_LATE_INIT",
            "CONFIG_MISC_INIT_R",
            "CONFIG_OF_SPL_REMOVE_PROPS",
            "CONFIG_TPL_TEXT_BASE",
            "CONFIG_TPL_STACK",
            "CONFIG_TPL_SYS_MALLOC_F_LEN",
            "CONFIG_SPL_TEXT_BASE",
            "CONFIG_SPL_MAX_SIZE",
            "CONFIG_SPL_SYS_MALLOC_F_LEN",
            "CONFIG_SPL_BSS_START_ADDR",
            "CONFIG_SPL_BSS_MAX_SIZE",
            "CONFIG_SPL_STACK_R_ADDR",
            "CONFIG_CUSTOM_SYS_INIT_SP_ADDR",
            "CONFIG_TEXT_BASE",
            "CONFIG_SYS_FDT_PAD",
        )
    }

    elfs = {
        "tpl": inspect_elf(ub / "tpl/u-boot-tpl", readelf),
        "spl": inspect_elf(ub / "spl/u-boot-spl", readelf),
    }
    tpl_syms = {**parse_map_symbols(out / "u-boot-tpl.map"), **elfs["tpl"].get("symbols", {})}
    tpl_text_base = parse_int(cfg.get("CONFIG_TPL_TEXT_BASE")) or 0xFF8C2000
    tpl_nodtb = files["u-boot-tpl-nodtb.bin"]["size"] or 0
    tpl_dtb = files["u-boot-tpl.dtb"]["size"] or 0
    tpl_bin = files["u-boot-tpl.bin"]["size"] or 0
    tpl_layout = check_tpl_bss_dtb_layout(
        tpl_text_base, tpl_nodtb, tpl_dtb, out / "u-boot-tpl-nodtb.bin", out / "u-boot-tpl.bin", out / "u-boot-tpl.dtb", tpl_syms
    )

    tpl_span = ((parse_int(cfg.get("CONFIG_TPL_STACK")) or 0xFF8EFFFF) + 1) - tpl_text_base
    tpl_malloc = parse_int(cfg.get("CONFIG_TPL_SYS_MALLOC_F_LEN")) or parse_int(cfg.get("CONFIG_SYS_MALLOC_F_LEN")) or 0
    tpl_bss = max(elfs["tpl"]["sections"].get(".bss", 0), tpl_layout["bss_size"] or 0)
    tpl_budget = {
        "sram_span": tpl_span,
        "brom_limit": 0x2E000,
        "brom_headroom": 0x2E000 - (tpl_bin + 4),
        "bss_size": tpl_bss,
        "malloc_f_len": tpl_malloc,
        "stack_headroom_static_est": tpl_span - (tpl_bin + tpl_malloc),
    }

    spl_max = parse_int(cfg.get("CONFIG_SPL_MAX_SIZE")) or 0x40000
    spl_malloc = parse_int(cfg.get("CONFIG_SPL_SYS_MALLOC_F_LEN")) or parse_int(cfg.get("CONFIG_SYS_MALLOC_F_LEN")) or 0
    spl_bin = files["u-boot-spl.bin"]["size"] or 0
    spl_bss = elfs["spl"]["sections"].get(".bss", 0)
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
            "has_pmic": "#define CONFIG_FINE3399_DDR_DIAG_PMIC 1" in ac_txt,
            "has_of_board_setup": "#define CONFIG_OF_BOARD_SETUP 1" in ac_txt,
        },
        "build_id": {
            "expected": bid or None,
            "in_tpl_bin": count_bytes(out / "u-boot-tpl.bin", bid.encode()) if bid else None,
            "in_rockchip_bin": count_bytes(out / "u-boot-rockchip.bin", bid.encode()) if bid else None,
        },
        "diag_strings": {
            "tpl_bin": count_bytes(out / "u-boot-tpl.bin", b"[DDR-DIAG]"),
            "spl_bin": count_bytes(out / "u-boot-spl.bin", b"[DDR-DIAG]"),
            "tpl_pmic_marker": count_bytes(out / "u-boot-tpl.bin", b"stage=tpl_pmic"),
            "itb_chosen_prop": count_bytes(out / "u-boot.itb", b"fine3399,ddr-diag"),
        },
        "files": files,
        "elfs": elfs,
        "tpl_layout": tpl_layout,
        "tpl_budget": tpl_budget,
        "spl_budget": spl_budget,
        "fit_segments": parse_fit_load_segments(out / "u-boot.itb"),
        "dts_audit": dts_audit,
        "parity": parity,
        "pctl_disasm": extract_pctl_disasm(ub / "tpl/u-boot-tpl", objdump, out / "pctl_start.disasm"),
    }
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    print(f"Snapshotted U-Boot ({args.label}) -> {out}")
    return 0


def fmt_b(v: int | None) -> str:
    return "N/A" if v is None else f"{v:,} B ({v / 1024:.2f} KiB)"


def fmt_hex(v: int | None) -> str:
    return "N/A" if v is None else f"0x{v:08x}"


def cmd_report(args: argparse.Namespace) -> int:
    variants = [
        ("diag0-pmic0", args.diag0_dir, False, False),
        ("diag1-pmic0", args.diag1_pmic0_dir, True, False),
        ("diag1-pmic1", args.diag1_pmic1_dir, True, True),
    ]
    ms: dict[str, dict[str, Any]] = {
        lbl: json.loads((d / "metrics.json").read_text(encoding="utf-8"))
        for lbl, d, _, _ in variants
    }
    dirs: dict[str, Path] = {lbl: d for lbl, d, _, _ in variants}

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

    kimgs = {
        n: (ldir / p).stat().st_size if (ldir / p).is_file() else None
        for n, p in (("Image", "arch/arm64/boot/Image"), ("Image.gz", "arch/arm64/boot/Image.gz"), ("vmlinux", "vmlinux"))
    }

    failures: list[str] = []
    for lbl, _, exp_diag, exp_pmic in variants:
        m = ms[lbl]
        kc, ac, ds = m["key_config"], m["autoconf"], m["diag_strings"]
        if (kc["CONFIG_FINE3399_DDR_DIAG"] == "y") != exp_diag or ac["has_diag"] != exp_diag:
            failures.append(f"{lbl}: CONFIG_FINE3399_DDR_DIAG mismatch (expected {exp_diag})")
        if (kc["CONFIG_FINE3399_DDR_DIAG_PMIC"] == "y") != exp_pmic or ac["has_pmic"] != exp_pmic:
            failures.append(f"{lbl}: CONFIG_FINE3399_DDR_DIAG_PMIC mismatch (expected {exp_pmic})")
        if (kc["CONFIG_OF_BOARD_SETUP"] == "y") != exp_diag or ac["has_of_board_setup"] != exp_diag:
            failures.append(f"{lbl}: CONFIG_OF_BOARD_SETUP mismatch (expected {exp_diag})")
        if (ds["tpl_bin"] > 0) != exp_diag:
            failures.append(f"{lbl}: u-boot-tpl.bin [DDR-DIAG] count={ds['tpl_bin']} (expected diag={exp_diag})")
        if ds["spl_bin"] != 0:
            failures.append(f"{lbl}: u-boot-spl.bin unexpectedly contains [DDR-DIAG] ({ds['spl_bin']})")
        if (ds["tpl_pmic_marker"] > 0) != exp_pmic:
            failures.append(f"{lbl}: u-boot-tpl.bin stage=tpl_pmic count={ds['tpl_pmic_marker']} (expected pmic={exp_pmic})")
        if (ds["itb_chosen_prop"] > 0) != exp_diag:
            failures.append(f"{lbl}: u-boot.itb fine3399,ddr-diag count={ds['itb_chosen_prop']} (expected diag={exp_diag})")

        # Hard TPL .bss vs DTB non-overlap checks
        lay = m["tpl_layout"]
        if kc["CONFIG_TPL_SEPARATE_BSS"] != "n" or kc["CONFIG_SPL_SEPARATE_BSS"] != "y":
            failures.append(f"{lbl}: expected TPL_SEPARATE_BSS=n and SPL_SEPARATE_BSS=y, got TPL={kc['CONFIG_TPL_SEPARATE_BSS']} SPL={kc['CONFIG_SPL_SEPARATE_BSS']}")
        if lay["bss_size"] is None or lay["overlap"] is not False:
            failures.append(f"{lbl}: TPL .bss/DTB overlap or missing __bss_size: {lay}")
        if lay["dtb_vaddr"] is None or lay["bss_end"] is None or lay["dtb_vaddr"] < lay["bss_end"]:
            failures.append(f"{lbl}: TPL DTB vaddr {fmt_hex(lay['dtb_vaddr'])} < __bss_end {fmt_hex(lay['bss_end'])}")
        if lay.get("fdtdec_vaddr") is None or lay["fdtdec_vaddr"] != lay["dtb_vaddr"] or lay["fdtdec_vaddr"] != lay["bss_end"]:
            failures.append(
                f"{lbl}: fdtdec_setup() FDT vaddr {fmt_hex(lay.get('fdtdec_vaddr'))} != dtb_vaddr {fmt_hex(lay['dtb_vaddr'])} / __bss_end {fmt_hex(lay['bss_end'])}"
            )
        if lay["expected_padded_size"] != lay["tpl_bin_size"]:
            failures.append(f"{lbl}: u-boot-tpl.bin size {lay['tpl_bin_size']} != nodtb+bss+dtb {lay['expected_padded_size']}")

        bid = m["build_id"]
        if bid["expected"] and (not bid["in_tpl_bin"] or not bid["in_rockchip_bin"]):
            failures.append(f"{lbl}: build_id '{bid['expected']}' missing in packed binary")
        for chk in m["parity"]:
            if chk["status"] != "MATCH":
                failures.append(f"{lbl}: packed parity failed ({chk['needle']} in {chk['container']} -> {chk['status']})")
        for seg in m["fit_segments"]:
            if seg["overlaps_handoff"]:
                failures.append(f"{lbl}: FIT segment {seg['name']} overlaps [0x001f0000, 0x001f1000)")
        if m["tpl_budget"]["brom_headroom"] <= 0 or m["tpl_budget"]["stack_headroom_static_est"] < 8192:
            failures.append(f"{lbl}: TPL headroom insufficient: {m['tpl_budget']}")
        if m["spl_budget"]["image_headroom"] <= 0:
            failures.append(f"{lbl}: SPL exceeds SPL_MAX_SIZE: {m['spl_budget']}")

    # Cross-variant isolation & SPL byte-identity checks
    tpl_shas = {ms[lbl]["files"]["u-boot-tpl.bin"]["sha256"] for lbl, _, _, _ in variants}
    if len(tpl_shas) != 3:
        failures.append("Expected 3 distinct u-boot-tpl.bin SHA-256 hashes across diag0/diag1-pmic0/diag1-pmic1")

    spl_iso: dict[str, dict[str, Any]] = {}
    base_id = ms["diag0-pmic0"]["build_id"]["expected"] or ""
    for other in ("diag1-pmic0", "diag1-pmic1"):
        res = check_spl_identical_except_build_id(
            dirs["diag0-pmic0"] / "u-boot-spl-nodtb.bin",
            base_id,
            dirs[other] / "u-boot-spl-nodtb.bin",
            ms[other]["build_id"]["expected"] or "",
        )
        spl_iso[other] = res
        if not res["ok"]:
            failures.append(f"SPL isolation failed ({other} vs diag0-pmic0): {res}")

    # Kernel & Linux DTB checks
    req_ksyms = ("CONFIG_IKCONFIG", "CONFIG_IKCONFIG_PROC", "CONFIG_MEMTEST", "CONFIG_ROCKCHIP_VOP", "CONFIG_STAGING", "CONFIG_NVME_HWMON")
    for s in req_ksyms:
        if lcfg.get(s) != "y":
            failures.append(f"Linux .config missing {s}=y")
    if not ldtb_audit.get("exists"):
        failures.append("Linux rk3399-fine3399.dtb missing (UNVERIFIED)")

    d0, d1, p1 = ms["diag0-pmic0"], ms["diag1-pmic0"], ms["diag1-pmic1"]
    out: list[str] = [
        "========================================================================================================",
        f"Fine3399 Stage-2 Board Audit Report (3-Variant)  |  Status: {'PASS' if not failures else 'FAIL'}",
        "========================================================================================================",
    ]
    if failures:
        out.extend([f"  FAIL: {f}" for f in failures])

    out.extend([
        "",
        "## 1. U-Boot 3-Variant Sizes & SRAM/SPL Budget (static estimates; runtime stack peak unmeasured)",
        f"{'Metric':<40} {'diag0-pmic0':>20} {'diag1-pmic0':>20} {'diag1-pmic1':>20}",
        "-" * 104,
    ])
    row3 = lambda k, a, b, c: out.append(f"{k:<40} {fmt_b(a):>20} {fmt_b(b):>20} {fmt_b(c):>20}")
    for f in ("u-boot-tpl-nodtb.bin", "u-boot-tpl.dtb", "u-boot-tpl.bin", "u-boot-spl.bin", "u-boot.dtb", "idbloader.img", "u-boot.itb", "u-boot-rockchip.bin"):
        row3(f, d0["files"][f]["size"], d1["files"][f]["size"], p1["files"][f]["size"])
    for sec in (".text", ".rodata", ".data", ".bss"):
        row3(f"TPL ELF {sec}", d0["elfs"]["tpl"]["sections"].get(sec), d1["elfs"]["tpl"]["sections"].get(sec), p1["elfs"]["tpl"]["sections"].get(sec))
    row3("TPL BootROM headroom (0x2e000)", d0["tpl_budget"]["brom_headroom"], d1["tpl_budget"]["brom_headroom"], p1["tpl_budget"]["brom_headroom"])
    row3("TPL early malloc_f", d0["tpl_budget"]["malloc_f_len"], d1["tpl_budget"]["malloc_f_len"], p1["tpl_budget"]["malloc_f_len"])
    row3("TPL stack headroom (static est)", d0["tpl_budget"]["stack_headroom_static_est"], d1["tpl_budget"]["stack_headroom_static_est"], p1["tpl_budget"]["stack_headroom_static_est"])
    row3("SPL image headroom (SPL_MAX_SIZE)", d0["spl_budget"]["image_headroom"], d1["spl_budget"]["image_headroom"], p1["spl_budget"]["image_headroom"])

    out.extend(["", "## 2. TPL .bss vs TPL DTB Non-Overlap & SPL Byte-Isolation"])
    for lbl, _, _, _ in variants:
        l = ms[lbl]["tpl_layout"]
        kc = ms[lbl]["key_config"]
        out.append(
            f"  [{lbl:<11}] TPL_SEP_BSS={kc['CONFIG_TPL_SEPARATE_BSS']} SPL_SEP_BSS={kc['CONFIG_SPL_SEPARATE_BSS']} "
            f"bss=[{fmt_hex(l['bss_start'])}, {fmt_hex(l['bss_end'])}) (__bss_size={l['bss_size']}) "
            f"dtb=[{fmt_hex(l['dtb_vaddr'])}, {fmt_hex(l['dtb_vend'])}) fdtdec={fmt_hex(l.get('fdtdec_vaddr'))} overlap={l['overlap']}"
        )
    for other, res in spl_iso.items():
        out.append(f"  [SPL iso    ] {other} vs diag0-pmic0 (excluding build-ID banner): ok={res['ok']} diff_bytes={res['diff_bytes']} ({res['reason']})")

    out.extend(["", "## 3. Isolation, Build Identity & Packed Image Manifest"])
    for lbl, _, _, _ in variants:
        m = ms[lbl]
        bid = m["build_id"]["expected"] or lbl
        img_sz = m["files"]["u-boot-rockchip.bin"]["size"]
        img_sha = m["files"]["u-boot-rockchip.bin"]["sha256"] or "N/A"
        out.append(
            f"  [{lbl:<11}] id={bid} tpl_hits={m['diag_strings']} "
            f"tpl_sha={(m['files']['u-boot-tpl.bin']['sha256'] or 'N/A')[:16]}"
        )
        out.append(
            f"                file=fine3399-rk3399-u-boot-rockchip-{bid}.bin size={fmt_b(img_sz)} sha256={img_sha}"
        )

    out.extend(["", "## 4. FIT Load Segments vs Handoff Slot [0x001f0000, 0x001f1000)"])
    for seg in d1["fit_segments"]:
        out.append(f"  {seg['name']:<10} [{fmt_hex(seg['load'])}, {fmt_hex(seg['end'])}) size={seg['size']:>9,} B overlaps_handoff={seg['overlaps_handoff']}")

    out.extend([
        "",
        "## 5. Stage DTB Audit (diag0-pmic0 + Linux)",
        f"{'Stage':<8} {'i2c0':<6} {'rk808':<6} {'vdd_ctr':<8} {'vdd_log':<8} {'dmc':<6} Details",
        "-" * 104,
    ])
    for st, info in (("TPL", d0["dts_audit"]["tpl"]), ("SPL", d0["dts_audit"]["spl"]), ("Proper", d0["dts_audit"]["proper"]), ("Linux", ldtb_audit)):
        if not info.get("exists"):
            out.append(f"{st:<8} UNVERIFIED (MISSING)")
        else:
            out.append(f"{st:<8} {str(info['has_i2c0']):<6} {str(info['has_rk808']):<6} {str(info['has_vdd_center']):<8} {str(info['has_vdd_log']):<8} {str(info['has_dmc']):<6} dmc_clocks=<{info['dmc_clocks']}> vdd_center={info['vdd_center_uv']}")

    out.extend(["", "## 6. Packed Binary vs Standalone DTB Parity (All 3 Variants)"])
    for lbl, _, _, _ in variants:
        for c in ms[lbl]["parity"]:
            off = f"0x{c['offset']:x}" if c["offset"] is not None else "N/A"
            out.append(f"  [{lbl:<11}] {c['status']:<8} {c['needle']:<16} in {c['container']:<20} off={off:<10} sha={(c['sha256'] or 'N/A')[:12]}")

    pd = d0["pctl_disasm"]
    out.extend([
        "",
        "## 7. pctl_start() Disassembly Audit (uboot-diag0-pmic0/pctl_start.disasm)",
        f"  symbols={pd.get('matched_symbols')} scanned={pd.get('instructions_scanned', 0)} phy957={pd.get('phy957_accesses', 0)} ctl203={pd.get('ctl203_accesses', 0)} dmb_const_sp_stores={pd.get('dmb_sp_store_hits', 0)} pctl_ctx_sp_stores={pd.get('pctl_context_sp_store_hits', 0)}",
    ])
    for ex in pd.get("excerpt", [])[:32]:
        out.append(f"    {ex}")

    out.extend(["", "## 8. Linux 6.12 Effective Config & Kernel Sizes"])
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
    s2.add_argument("--diag0-dir", required=True, type=Path)
    s2.add_argument("--diag1-pmic0-dir", required=True, type=Path)
    s2.add_argument("--diag1-pmic1-dir", required=True, type=Path)
    s2.add_argument("--kernel-out", required=True, type=Path)
    s2.add_argument("--linux-build-dir", required=True, type=Path)
    s2.add_argument("--linux-dtb", type=Path, default=None)
    s2.add_argument("--out", required=True, type=Path)
    a = p.parse_args()
    return cmd_snapshot_uboot(a) if a.cmd == "snapshot-uboot" else cmd_report(a)


if __name__ == "__main__":
    raise SystemExit(main())
