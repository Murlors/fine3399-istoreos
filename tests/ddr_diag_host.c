// SPDX-License-Identifier: GPL-2.0+
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#define FINE3399_HOST_TEST
#include "fine3399_ddr_diag.h"
#include "i2c.h"
struct udevice;
#include "rk8xx_pmic.h"

#ifndef EREMOTEIO
#define EREMOTEIO 121
#endif
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define IS_ERR_OR_NULL(p) (!(p))
#define ALIGN(x, n) (((x) + (n) - 1) & ~((n) - 1))
#define CONFIG_SYS_CACHELINE_SIZE 64
#define CONFIG_FINE3399_BUILD_ID "host-diag1-pmic1-pctl0"
#define DSB ((void)0)
typedef unsigned long ulong;

static struct i2c_regs bus;
static struct rk3399_pmucru {
	u32 pmucru_clkgate_con[2], ppll_con[4], pmucru_clksel[3];
} cru;
static struct rk3399_pmugrf_regs { u32 gpio1b_iomux, gpio1c_iomux; } grf;
static struct { u32 pmu_bus_idle_req, pmu_bus_idle_st; } pmu;
static struct dram_info {
	struct rk3399_pmucru *pmucru;
	struct rk3399_pmugrf_regs *pmugrf;
	typeof(pmu) *pmu;
	struct { struct fine3399_ddr_handoff h; bool bus_ready; } diag;
} dram;

static u8 page[FINE3399_HANDOFF_SPAN] __attribute__((aligned(64)));
#undef FINE3399_HANDOFF_PHYS
#define FINE3399_HANDOFF_PHYS ((ulong)page)
#undef FINE3399_I2C0_BASE
#define FINE3399_I2C0_BASE ((ulong)&bus)

static u64 now;
static int starts, stops, drop_stop, bad_restore, flushes;
static u32 fault;
static u64 timer_get_us(void) { return now; }
static void udelay(unsigned int us) { now += us; }
static u32 readl(const u32 *reg) { return *reg; }

static void writel(u32 val, u32 *reg)
{
	if (reg == &bus.ipd) {
		*reg &= ~val;
		return;
	}
	if (reg == &grf.gpio1b_iomux || reg == &grf.gpio1c_iomux ||
	    reg == &cru.pmucru_clkgate_con[0] || reg == &cru.pmucru_clkgate_con[1]) {
		*reg = (*reg & ~(val >> 16)) | (val & 0xffff);
		return;
	}
	*reg = val;
	if (reg == &bus.con && (val & I2C_CON_START)) {
		starts++;
		if (fault != I2C_STARTIPD)
			bus.ipd = I2C_STARTIPD;
	} else if (reg == &bus.mrxcnt) {
		bus.rxdata[0] = starts > 2 ? 0xab : 0;
		bus.ipd = fault == I2C_MBRFIPD ? 0 : I2C_MBRFIPD | fault;
	} else if (reg == &bus.con && (val & I2C_CON_STOP)) {
		stops++;
		if (drop_stop != -1 && stops != drop_stop)
			bus.ipd = I2C_STOPIPD;
	} else if (stops && val == 0x1020 && reg == &bus.con) {
		/* 在恢复 CON 的最后一次写入后制造回读不一致。 */
		if (bad_restore & 1) bus.con ^= I2C_CON_EN;
		if (bad_restore & 2) bus.clkdiv ^= 1;
		if (bad_restore & 4) bus.ien ^= I2C_STARTIEN;
	}
}

static void invalidate_dcache_range(ulong start, ulong end)
{
	assert(start == (ulong)page && end == start + 576);
}

static void flush_dcache_range(ulong start, ulong end)
{
	assert(start == (ulong)page && end == start + 64);
	flushes++;
}

#include "tpl.inc"
#include "proper.inc"

static struct fine3399_pmic_obs sample(u32 error, int missing_stop, int mismatch)
{
	dram = (struct dram_info){ .pmucru = &cru, .pmugrf = &grf, .pmu = &pmu };
	cru.pmucru_clkgate_con[1] = 1U << 10; /* PWM2 gated */
	bus = (struct i2c_regs){ .con = 0x1020, .clkdiv = 0x1234, .ien = 1 };
	starts = stops = now = 0;
	fault = error;
	drop_stop = missing_stop;
	bad_restore = mismatch;
	fine3399_tpl_sample_pmic(&dram);
	struct fine3399_pmic_obs p = dram.diag.h.tpl_pmic;

	assert(now <= 10000 && starts == stops);
	assert(p.restore == (mismatch ? FINE3399_RESTORE_FAIL : FINE3399_RESTORE_OK));
	printf("starts=%d us=%llu status=%s step=%u err=%d stop_err=%d valid=%#x restore=%s\n",
	       starts, (unsigned long long)now, fine3399_pmic_status_str(p.status),
	       p.fail_step, p.i2c_err, p.stop_err, p.valid_mask, fine3399_restore_str(p.restore));
	return p;
}

static void check_pmic(void)
{
	struct fine3399_pmic_obs p = sample(0, 0, 0);
	assert(p.status == FINE3399_PMIC_OK && starts == 15 && p.valid_mask == 0x3fff);
	p = sample(0, 15, 0);
	assert(p.status == FINE3399_PMIC_ERR_I2C_TIMEOUT && p.fail_step == 15);
	assert(!p.i2c_err && p.stop_err == -ETIMEDOUT && p.valid_mask == 0x1fff && !p.b4_on_vsel);
	p = sample(0, -1, 0);
	assert(starts == 1 && p.stop_err == -ETIMEDOUT && !p.valid_mask);
	p = sample(I2C_NAKRCVIPD, 0, 0);
	assert(starts == 1 && p.status == FINE3399_PMIC_ERR_I2C_NACK && !p.stop_err);
	p = sample(I2C_NAKRCVIPD, -1, 0);
	assert(starts == 1 && p.i2c_err == -EREMOTEIO && p.stop_err == -ETIMEDOUT);
	p = sample(I2C_STARTIPD, 0, 0);
	assert(starts == 1 && p.i2c_err == -ETIMEDOUT && !p.stop_err);
	p = sample(I2C_MBRFIPD, -1, 0);
	assert(starts == 1 && p.i2c_err == -ETIMEDOUT && p.stop_err == -ETIMEDOUT);
	for (int bit = 1; bit <= 4; bit *= 2) {
		p = sample(0, 0, bit);
		assert(p.status == FINE3399_PMIC_ERR_RESTORE && p.restore_i2c_diff == bit);
	}
	u8 v = 42;
	assert(fine3399_i2c0_read_u8(&bus, &p, ID_MSB, &v, now + 1000) == -ETIMEDOUT);
	assert(v == 42 && starts == 15 && stops == 15);
	assert(!strcmp(fine3399_restore_str(0), "N/A"));
}

static void check_handoff(void)
{
	u8 before[sizeof(page)];
	struct fine3399_ddr_handoff good, bad;
	size_t off = offsetof(struct fine3399_ddr_handoff, build_id);

	memset(page, 0xa5, sizeof(page));
	memcpy(before, page, sizeof(page));
	for (int i = 0; i < 3; i++) {
		dram.diag.bus_ready = i != 0;
		pmu.pmu_bus_idle_req = i == 1 ? 1U << 18 : 0;
		pmu.pmu_bus_idle_st = i == 2 ? 1U << 19 : 0;
		fine3399_diag_commit_handoff(&dram, 0);
		assert(!memcmp(before, page, sizeof(page)));
	}
	pmu.pmu_bus_idle_st = 0;
	fine3399_diag_commit_handoff(&dram, 0);
	memcpy(&good, page, sizeof(good));
	assert(!memcmp(page + sizeof(good), before + sizeof(good), sizeof(page) - sizeof(good)));

	for (int i = HO_MISSING; i <= HO_BUILD_MISMATCH; i++) {
		bad = good;
		switch (i) {
		case HO_MISSING: bad.magic = 0; break;
		case HO_VER_ERR: bad.version--; break;
		case HO_LEN_ERR: bad.total_len = 0xffff; break;
		case HO_CRC_ERR: bad.crc32++; break;
		case HO_BUILD_MISMATCH:
			memset(bad.build_id, 'X', sizeof(bad.build_id));
			bad.crc32 = fine3399_crc32((u8 *)&bad + off, sizeof(bad) - off);
			break;
		}
		memcpy(page, &bad, sizeof(bad));
		memcpy(before, page, sizeof(page));
		assert(!rk_board_late_init() && (int)diag_ctx.state == i);
		assert(!diag_ctx.scrubbed && !flushes && !memcmp(page, before, sizeof(page)));
	}
	memcpy(page, &good, sizeof(good));
	memcpy(before, page, sizeof(page));
	memset(before, 0, sizeof(good.magic));
	assert(!rk_board_late_init() && diag_ctx.state == HO_OK);
	assert(diag_ctx.scrubbed && flushes == 1 && !memcmp(page, before, sizeof(page)));
	assert(!rk_board_late_init() && diag_ctx.state == HO_MISSING && flushes == 1);
}

int main(void)
{
	check_pmic();
	check_handoff();
	puts("DDR host regression: PASS (simulated MMIO, time and cache operations)");
	return 0;
}
