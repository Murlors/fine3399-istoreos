"""用 board-only 已打补丁的 U-Boot 源码，在宿主机模拟寄存器和交接内存。"""

import subprocess
import sys
import tempfile
from pathlib import Path


def section(source: str, start: str, end: str) -> str:
    first = source.index(start)
    return source[first:source.index(end, first)]


def main(uboot: Path) -> None:
    tpl = (uboot / "drivers/ram/rockchip/sdram_rk3399.c").read_text()
    proper = (uboot / "arch/arm/mach-rockchip/rk3399/fine3399_ddr_diag.c").read_text()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # 直接编译固件函数。替身仅负责外设、计时、缓存维护和 Proper 的独立采样。
        (root / "tpl.inc").write_text(
            section(tpl, "#define FINE3399_PMIC_BUDGET_US", "\n#endif")
            + "\n" + section(tpl, "static void fine3399_diag_commit_handoff", "\ntypedef int")
        )
        (root / "proper.inc").write_text(
            section(proper, "enum handoff_state", "static void proper_sample_pmic")
            + "static void proper_sample_pmic(struct fine3399_proper_ctx *ctx) { (void)ctx; }\n"
            + section(proper, "int rk_board_late_init(", "static void appendf(")
        )
        binary = root / "check"
        subprocess.run([
            "cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
            "-iquote", str(root), "-iquote", str(uboot / "arch/arm/include/asm/arch-rockchip"),
            "-iquote", str(uboot / "include/power"),
            str(Path(__file__).with_name("ddr_diag_host.c")), "-o", str(binary),
        ], check=True)
        subprocess.run([binary], check=True, timeout=10)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
