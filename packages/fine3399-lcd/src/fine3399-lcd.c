/*
 * Fine3399 160x80 ST7735S pixel dashboard daemon (v2.0).
 *
 * Pure C17, libc-only: reads /etc/config/lcd_display directly (SIGHUP hot
 * reload), caches sysfs sensor paths, drives hardware PWM0 backlight (with
 * legacy GPIO fallback), renders 4 color palettes, Haruka/custom idle themes,
 * customizable hardware/network slots, smooth transitions, and instant alerts.
 */
#define _GNU_SOURCE

#include <arpa/inet.h>
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <net/if.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "fine3399-lcd-sprites.h"

#define WIDTH 160
#define HEIGHT 80
#define PIXELS (WIDTH * HEIGHT)
#define FRAME_BYTES (PIXELS * 2)
#define HIST_LEN 60
#define MAX_PAGES 4
#define MAX_WATCH_SVCS 4
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))

_Static_assert(FRAME_BYTES == 25600, "ST7735S 160x80 RGB565 frame must be 25600 bytes");
_Static_assert(HIST_LEN == 60, "Sparkline ring buffer must hold 60 seconds");
_Static_assert(WIDTH == 160 && HEIGHT == 80, "Panel geometry must be 160x80");
_Static_assert(SPRITE_HARUKA_ROOM_W == WIDTH && SPRITE_HARUKA_ROOM_H == HEIGHT,
               "Full-screen idle room sprite must match panel dimensions");

#define UCI_CONFIG_PATH "/etc/config/lcd_display"
#define CUSTOM_BG_PATH "/etc/fine3399-lcd/custom_idle.rgb565"
#define RUN_DIR "/tmp/run"
#define STATUS_JSON_PATH "/tmp/run/fine3399-lcd.json"
#define STATUS_TMP_PATH "/tmp/run/fine3399-lcd.json.tmp"
#define CMD_PATH "/tmp/run/fine3399-lcd.cmd"
#define STATS_PATH "/tmp/run/fine3399-lcd.stats"
#define BOOTED_MARKER "/tmp/run/fine3399-lcd.booted"

#define PWM_BL_DIR "/sys/class/backlight/backlight"
#define GPIO_BL_PATH "/sys/class/backlight/fb_fine3399_st7735s/bl_power"

#define RGB(r, g, b) ((uint16_t)((((r) & 0xf8) << 8) | (((g) & 0xfc) << 3) | ((b) >> 3)))

static const uint16_t C_WHITE = RGB(242, 247, 250);
static const uint16_t C_MINT = RGB(56, 232, 198);
static const uint16_t C_ICE = RGB(104, 213, 255);
static const uint16_t C_AMBER = RGB(251, 191, 36);
static const uint16_t C_CORAL = RGB(251, 113, 128);
static const uint16_t C_BANNER_BG = RGB(56, 16, 24);
static const uint16_t C_HAZARD_DARK = RGB(40, 12, 18);
static const uint16_t C_SHADOW = RGB(6, 10, 22);

struct palette {
	uint16_t bg, div, div_soft, text, muted, slot, down, up, accent, bar3;
};

static const struct palette PALETTES[4] = {
	/* 0: cyber_mint */
	{ RGB(4,11,14), RGB(28,48,60), RGB(16,28,36), RGB(242,247,250), RGB(144,166,182),
	  RGB(24,38,48), RGB(56,232,198), RGB(167,139,250), RGB(104,213,255), RGB(147,197,253) },
	/* 1: haruka_ice */
	{ RGB(10,17,36), RGB(38,56,96), RGB(22,34,64), RGB(244,248,255), RGB(148,170,214),
	  RGB(24,36,68), RGB(104,213,255), RGB(244,143,177), RGB(196,165,255), RGB(168,218,255) },
	/* 2: braun_amber */
	{ RGB(14,16,18), RGB(46,48,54), RGB(28,30,34), RGB(242,238,230), RGB(146,144,138),
	  RGB(34,36,40), RGB(255,122,47), RGB(242,238,230), RGB(86,214,138), RGB(251,191,36) },
	/* 3: mono_oled */
	{ RGB(0,0,0), RGB(34,38,44), RGB(20,24,28), RGB(245,248,250), RGB(148,163,184),
	  RGB(26,30,36), RGB(56,189,248), RGB(203,213,225), RGB(56,189,248), RGB(148,163,184) },
};
_Static_assert(ARRAY_SIZE(PALETTES) == 4, "Expected 4 built-in color palettes");

enum page_id {
	PAGE_IDLE = 0,
	PAGE_TRANSFER,
	PAGE_HARDWARE,
	PAGE_NETWORK,
	PAGE_WANDOWN,
	PAGE_HOT,
	PAGE_DISKFULL,
	PAGE_SVCDOWN,
	PAGE_COUNT,
};

enum display_mode { MODE_SMART = 0, MODE_CYCLE = 1, MODE_FIXED = 2 };
enum idle_theme { IDLE_ROOM = 0, IDLE_DESK = 1, IDLE_MINIMAL = 2, IDLE_CUSTOM = 3 };
enum boot_anim { BOOT_ROOM_FADE = 0, BOOT_PENGUIN = 1, BOOT_NONE = 2 };
enum trans_style { TRANS_FADE = 0, TRANS_SLIDE = 1, TRANS_NONE = 2 };
enum rate_unit { UNIT_AUTO = 0, UNIT_MBS = 1, UNIT_MBPS = 2 };

struct page_cfg {
	enum page_id id;
	int enabled;
	int duration;
	char slot_a[64]; /* hardware temp_slots or network rows */
	char slot_b[64]; /* hardware bar_slots */
};

struct config {
	const char *fb_path;
	enum display_mode mode;
	enum page_id fixed_page;
	int palette_idx;
	enum idle_theme idle_theme;
	enum rate_unit rate_unit;
	enum boot_anim boot_anim;
	enum trans_style trans_style;
	int trans_ms;
	int brightness;
	int active_kb_s;
	int idle_delay_s;
	int hw_interval_s;
	int cpu_hot_limit;
	int nvme_hot_limit;
	int disk_full_limit;
	bool sleep_enabled;
	int sleep_start_min;
	int sleep_end_min;
	int sleep_brightness;
	bool sleep_wake_alert;
	char wan_iface[IFNAMSIZ];
	char phy_iface[IFNAMSIZ];
	char disk_mount[128];
	char watch_svcs[MAX_WATCH_SVCS][32];
	int watch_svc_count;
	struct page_cfg pages[MAX_PAGES];
	int page_count;
};

struct sensor_paths {
	char cpu_temp[300];
	char gpu_temp[300];
	char nvme_temp[300];
	char fan_cur[300];
	char fan_max[300];
	bool ready;
};

struct metrics {
	char wan_iface[IFNAMSIZ];
	char phy_iface[IFNAMSIZ];
	char wan_ip[32];
	char lan_ip[32];
	int link_up;
	int wan_up;
	int outage_sec;
	double rx_rate;
	double tx_rate;
	uint64_t hist_rx[HIST_LEN];
	uint64_t hist_tx[HIST_LEN];
	int hist_pos;
	uint64_t today_rx;
	uint64_t today_tx;
	char stats_day[16];
	int cpu_pct;
	int ram_pct;
	int cpu_temp;
	int gpu_temp;
	int nvme_temp;
	int fan_cur;
	int fan_max;
	int ssd_pct;
	int ssd_free_gb;
	int ssd_total_gb;
	char ssd_label[16];
	int overlay_pct;
	int overlay_free_gb;
	int overlay_total_gb;
	int active_conns;
	long uptime_sec;
	int cpu_hot_latched;
	int nvme_hot_latched;
	int disk_full_latched;
	int hot_is_nvme;
	int disk_alert_is_overlay;
	int svc_miss[MAX_WATCH_SVCS];
	char failed_svc[32];
	int svc_down_sec;
};

struct runtime_state {
	int override_page;
	int override_nvme_hot;
	int override_no_cable;
	double override_until;
	int manual_backlight;    /* -1 auto, 0 off, 1 on */
	int manual_bright_val;   /* 1..10 when adjusted via LuCI live slider, -1 = cfg */
	int current_bl_level;
	int sleeping;
	enum page_id current_page;
	double last_active_ts;
	double next_peek_ts;
	double stage_end_ts;
	int peek_idx;            /* index into cfg->pages during peek/cycle */
	unsigned tick;
};

/* Precomputed corner vignette LUT (96x44) + cached static idle background */
static uint8_t g_vignette_lut[44][104];
static uint16_t g_idle_bg_cache[PIXELS];
static int g_idle_bg_theme = -1;
static time_t g_custom_bg_mtime = 0;
static struct sensor_paths g_sensors;
static int g_ioctl_fd = -1;
static sigset_t g_unblocked_mask;

static volatile sig_atomic_t g_stop = 0;
static volatile sig_atomic_t g_reload = 0;
static volatile sig_atomic_t g_cmd_sig = 0;

static void on_term(int sig) { (void)sig; g_stop = 1; }
static void on_hup(int sig)  { (void)sig; g_reload = 1; }
static void on_usr1(int sig) { (void)sig; g_cmd_sig = 1; }

static double monotonic_sec(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static uint16_t temp_color(int t)
{
	if (t >= 70) return C_CORAL;
	if (t >= 55) return C_AMBER;
	return C_MINT;
}

static const char *fan_label(const struct metrics *m)
{
	if (m->fan_max > 0 && m->fan_cur > 0) {
		if (m->fan_cur >= m->fan_max) return "MAX";
		if (m->fan_cur * 3 >= m->fan_max * 2) return "HIGH";
		return "MID";
	}
	if (m->cpu_temp >= 75) return "MAX";
	if (m->cpu_temp >= 65) return "HIGH";
	if (m->cpu_temp >= 55) return "MID";
	return "AUTO";
}

/* =========================================================================
 * Low-level RGB565 Pixel Drawing Primitives
 * ========================================================================= */

static inline void px(uint16_t *fb, int x, int y, uint16_t c)
{
	if ((unsigned)x < WIDTH && (unsigned)y < HEIGHT)
		fb[y * WIDTH + x] = c;
}

/* Exact shift-only equivalent of (x + 127) / 255 for 0 <= x <= 65280 (NEON-friendly). */
static inline unsigned div255_round(unsigned x)
{
	unsigned t = x + 128u;
	return (t + (t >> 8)) >> 8;
}

static inline uint16_t blend_rgb565(uint16_t bg, uint16_t fg, unsigned a255)
{
	unsigned br = (bg >> 11) & 31u, bgc = (bg >> 5) & 63u, bb = bg & 31u;
	unsigned fr = (fg >> 11) & 31u, fgc = (fg >> 5) & 63u, fb = fg & 31u;
	unsigned inv = 255u - a255;
	return (uint16_t)((div255_round(br * inv + fr * a255) << 11) |
	                  (div255_round(bgc * inv + fgc * a255) << 5) |
	                  div255_round(bb * inv + fb * a255));
}

static inline void px_blend(uint16_t *fb, int x, int y, uint16_t fg, unsigned a255)
{
	if ((unsigned)x < WIDTH && (unsigned)y < HEIGHT)
		fb[y * WIDTH + x] = blend_rgb565(fb[y * WIDTH + x], fg, a255);
}

static void rect(uint16_t *fb, int x, int y, int w, int h, uint16_t c)
{
	int r, col;
	for (r = 0; r < h; r++)
		for (col = 0; col < w; col++)
			px(fb, x + col, y + r, c);
}

static void round_card(uint16_t *fb, int x, int y, int w, int h, uint16_t fill, uint16_t border)
{
	int r, col;
	for (r = 0; r < h; r++) {
		for (col = 0; col < w; col++) {
			if ((r == 0 || r == h - 1) && (col == 0 || col == w - 1))
				continue;
			int edge = (r == 0 || r == h - 1 || col == 0 || col == w - 1 ||
				((r == 1 || r == h - 2) && (col == 1 || col == w - 2)));
			px(fb, x + col, y + r, edge ? border : fill);
		}
	}
}

static void hazard_bar(uint16_t *fb, int x, int y, int w, int h, uint16_t c1, uint16_t c2, int shift)
{
	int r, col;
	for (r = 0; r < h; r++)
		for (col = 0; col < w; col++)
			px(fb, x + col, y + r, (((col + r + shift) >> 3) & 1) ? c1 : c2);
}

static void draw_sprite(uint16_t *restrict fb, const struct rle_sprite *restrict sp,
                        int dx, int dy, unsigned scale255)
{
	size_t i = 0;
	int p = 0, total = (int)sp->width * (int)sp->height;
	while (i + 1 < sp->rle_len && p < total) {
		unsigned cnt = sp->rle[i], idx = sp->rle[i + 1];
		i += 2;
		if (idx == 0 || idx > sp->palette_len) { p += (int)cnt; continue; }
		uint16_t col = sp->palette[idx - 1];
		if (scale255 < 255) col = blend_rgb565(0, col, scale255);
		while (cnt-- && p < total) {
			px(fb, dx + (p % sp->width), dy + (p / sp->width), col);
			p++;
		}
	}
}

static void draw_pattern(uint16_t *fb, int x, int y, const char *const *rows, int nrows, uint16_t c)
{
	int r, col;
	for (r = 0; r < nrows; r++)
		for (col = 0; rows[r][col]; col++)
			if (rows[r][col] == '1') px(fb, x + col, y + r, c);
}

static void draw_penguin(uint16_t *fb, int x, int y, int frame)
{
	static const uint16_t pal[5] = {
		0, RGB(28, 44, 78), RGB(88, 116, 164), RGB(244, 248, 255), RGB(251, 191, 36)
	};
	static const char *const f0[11] = {
		"...11111...", "..1222221..", ".122333221.", ".123131321.",
		".123343321.", "12233333221", "12233333221", ".123333321.",
		"..1233321..", "..141.141..", "..........."
	};
	static const char *const f1[11] = {
		"...11111...", "..1222221..", ".122333221.", ".123131321.",
		".123343321.", "12233333221", ".123333321.", ".123333321.",
		"..1233341..", "..141......", "..........."
	};
	const char *const *rows = (frame & 1) ? f1 : f0;
	int r, col;
	for (r = 0; r < 11; r++)
		for (col = 0; col < 11; col++)
			if (rows[r][col] >= '1' && rows[r][col] <= '4')
				px(fb, x + col, y + r, pal[rows[r][col] - '0']);
}

static void init_vignette_lut(void)
{
	int y, x;
	for (y = 0; y < 44; y++) {
		double vf = (double)y / 44.0;
		for (x = 0; x < 104; x++) {
			double hf = 1.0 - (double)x / 104.0;
			double a = vf * hf * 0.90;
			if (a > 0.76) a = 0.76;
			g_vignette_lut[y][x] = (uint8_t)(a * 255.0 + 0.5);
		}
	}
}

static void apply_corner_vignette(uint16_t *fb)
{
	int y, x;
	for (y = 0; y < 44; y++)
		for (x = 0; x < 104; x++)
			if (g_vignette_lut[y][x] > 4)
				px_blend(fb, x, 36 + y, C_SHADOW, g_vignette_lut[y][x]);
}

/* Crisp 5x7 UI font (supports UTF-8 degree U+00B0) */
static const uint8_t *glyph57(unsigned char c)
{
	static const uint8_t blank[5] = {0};
	static const uint8_t tbl[][6] = {
		{'0',0x3e,0x51,0x49,0x45,0x3e}, {'1',0x00,0x42,0x7f,0x40,0x00},
		{'2',0x42,0x61,0x51,0x49,0x46}, {'3',0x21,0x41,0x45,0x4b,0x31},
		{'4',0x18,0x14,0x12,0x7f,0x10}, {'5',0x27,0x45,0x45,0x45,0x39},
		{'6',0x3c,0x4a,0x49,0x49,0x30}, {'7',0x01,0x71,0x09,0x05,0x03},
		{'8',0x36,0x49,0x49,0x49,0x36}, {'9',0x06,0x49,0x49,0x29,0x1e},
		{'A',0x7e,0x11,0x11,0x11,0x7e}, {'B',0x7f,0x49,0x49,0x49,0x36},
		{'C',0x3e,0x41,0x41,0x41,0x22}, {'D',0x7f,0x41,0x41,0x22,0x1c},
		{'E',0x7f,0x49,0x49,0x49,0x41}, {'F',0x7f,0x09,0x09,0x09,0x01},
		{'G',0x3e,0x41,0x49,0x49,0x7a}, {'H',0x7f,0x08,0x08,0x08,0x7f},
		{'I',0x00,0x41,0x7f,0x41,0x00}, {'J',0x20,0x40,0x41,0x3f,0x01},
		{'K',0x7f,0x08,0x14,0x22,0x41}, {'L',0x7f,0x40,0x40,0x40,0x40},
		{'M',0x7f,0x02,0x0c,0x02,0x7f}, {'N',0x7f,0x04,0x08,0x10,0x7f},
		{'O',0x3e,0x41,0x41,0x41,0x3e}, {'P',0x7f,0x09,0x09,0x09,0x06},
		{'Q',0x3e,0x41,0x51,0x21,0x5e}, {'R',0x7f,0x09,0x19,0x29,0x46},
		{'S',0x46,0x49,0x49,0x49,0x31}, {'T',0x01,0x01,0x7f,0x01,0x01},
		{'U',0x3f,0x40,0x40,0x40,0x3f}, {'V',0x1f,0x20,0x40,0x20,0x1f},
		{'W',0x3f,0x40,0x38,0x40,0x3f}, {'X',0x63,0x14,0x08,0x14,0x63},
		{'Y',0x07,0x08,0x70,0x08,0x07}, {'Z',0x61,0x51,0x49,0x45,0x43},
		{'b',0x7f,0x48,0x44,0x44,0x38}, {'e',0x38,0x54,0x54,0x54,0x18},
		{'i',0x00,0x44,0x7d,0x40,0x00}, {'o',0x38,0x44,0x44,0x44,0x38},
		{'p',0x7c,0x14,0x14,0x14,0x08}, {'r',0x7c,0x08,0x04,0x04,0x08},
		{'s',0x48,0x54,0x54,0x54,0x24}, {'t',0x04,0x3f,0x44,0x40,0x20},
		{'%',0x23,0x13,0x08,0x64,0x62}, {'/',0x20,0x10,0x08,0x04,0x02},
		{'.',0x00,0x60,0x60,0x00,0x00}, {'-',0x08,0x08,0x08,0x08,0x08},
		{':',0x00,0x36,0x36,0x00,0x00}, {'!',0x00,0x00,0x5f,0x00,0x00},
		{'_',0x40,0x40,0x40,0x40,0x40}, {0xb0,0x06,0x09,0x09,0x06,0x00},
	};
	size_t i;
	for (i = 0; i < sizeof(tbl) / sizeof(tbl[0]); i++)
		if (tbl[i][0] == c) return &tbl[i][1];
	if (c >= 'a' && c <= 'z') return glyph57((unsigned char)(c - 32));
	return blank;
}

static int text57_width(const char *s, int scale)
{
	int n = 0;
	while (*s) {
		s += ((unsigned char)*s == 0xc2 && (unsigned char)s[1] == 0xb0) ? 2 : 1;
		n++;
	}
	return n ? n * 6 * scale - scale : 0;
}

static void text57(uint16_t *fb, int x, int y, const char *s, int scale, uint16_t c)
{
	int cx = x;
	while (*s) {
		unsigned char ch;
		if ((unsigned char)*s == 0xc2 && (unsigned char)s[1] == 0xb0) { ch = 0xb0; s += 2; }
		else ch = (unsigned char)*s++;
		const uint8_t *g = glyph57(ch);
		int col, row;
		for (col = 0; col < 5; col++)
			for (row = 0; row < 7; row++)
				if (g[col] & (1u << row))
					rect(fb, cx + col * scale, y + row * scale, scale, scale, c);
		cx += 6 * scale;
	}
}

static void text57_right(uint16_t *fb, int rx, int y, const char *s, int scale, uint16_t c)
{
	text57(fb, rx - text57_width(s, scale) + 1, y, s, scale, c);
}

static void text57_center(uint16_t *fb, int cx, int y, const char *s, int scale, uint16_t c)
{
	text57(fb, cx - text57_width(s, scale) / 2, y, s, scale, c);
}

static int big_digits(uint16_t *fb, int x, int y, const char *s, int scale, uint16_t c)
{
	static const uint8_t widths[12] = { 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 2, 2 };
	static const uint8_t digits[12][9] = {
		{0x1e,0x33,0x33,0x33,0x33,0x33,0x33,0x33,0x1e}, /* 0 */
		{0x0c,0x1c,0x3c,0x0c,0x0c,0x0c,0x0c,0x0c,0x3f}, /* 1 */
		{0x1e,0x33,0x03,0x06,0x0c,0x18,0x30,0x33,0x3f}, /* 2 */
		{0x1e,0x33,0x03,0x0e,0x03,0x03,0x03,0x33,0x1e}, /* 3 */
		{0x06,0x0e,0x1e,0x36,0x36,0x3f,0x06,0x06,0x06}, /* 4 */
		{0x3f,0x30,0x30,0x3e,0x03,0x03,0x03,0x33,0x1e}, /* 5 */
		{0x1e,0x33,0x30,0x3e,0x33,0x33,0x33,0x33,0x1e}, /* 6 */
		{0x3f,0x33,0x03,0x06,0x0c,0x0c,0x0c,0x0c,0x0c}, /* 7 */
		{0x1e,0x33,0x33,0x1e,0x33,0x33,0x33,0x33,0x1e}, /* 8 */
		{0x1e,0x33,0x33,0x33,0x1f,0x03,0x03,0x33,0x1e}, /* 9 */
		{0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x03,0x03}, /* . */
		{0x00,0x00,0x03,0x03,0x00,0x03,0x03,0x00,0x00}, /* : */
	};
	int cx = x;
	for (; *s; s++) {
		int idx = (*s >= '0' && *s <= '9') ? (*s - '0') : (*s == '.' ? 10 : (*s == ':' ? 11 : -1));
		if (idx < 0) { cx += 4 * scale; continue; }
		int gw = widths[idx], r, col;
		for (r = 0; r < 9; r++) {
			uint8_t bits = digits[idx][r];
			for (col = 0; col < gw; col++)
				if (bits & (1u << (gw - 1 - col)))
					rect(fb, cx + col * scale, y + r * scale, scale, scale, c);
		}
		cx += (gw + 1) * scale;
	}
	return cx;
}

static void draw_dot(uint16_t *fb, int x, int y, uint16_t c)
{
	rect(fb, x + 1, y, 4, 6, c);
	rect(fb, x, y + 1, 6, 4, c);
}

static void draw_thermo(uint16_t *fb, int x, int y, uint16_t c)
{
	rect(fb, x + 1, y, 3, 1, c); rect(fb, x + 1, y + 1, 1, 5, c); rect(fb, x + 3, y + 1, 1, 5, c);
	rect(fb, x, y + 6, 5, 3, c); rect(fb, x + 1, y + 9, 3, 1, c); rect(fb, x + 2, y + 3, 1, 4, c);
}

static void draw_arrow(uint16_t *fb, int x, int y, int up, uint16_t c)
{
	if (!up) {
		rect(fb, x + 4, y, 3, 7, c); rect(fb, x, y + 7, 11, 2, c);
		rect(fb, x + 2, y + 9, 7, 2, c); rect(fb, x + 4, y + 11, 3, 2, c);
	} else {
		rect(fb, x + 4, y, 3, 2, c); rect(fb, x + 2, y + 2, 7, 2, c);
		rect(fb, x, y + 4, 11, 2, c); rect(fb, x + 4, y + 6, 3, 7, c);
	}
}

static void draw_mini_arrow(uint16_t *fb, int x, int y, int up, uint16_t c)
{
	if (!up) {
		rect(fb, x + 2, y, 1, 5, c); rect(fb, x, y + 4, 5, 1, c);
		rect(fb, x + 1, y + 5, 3, 1, c); px(fb, x + 2, y + 6, c);
	} else {
		px(fb, x + 2, y, c); rect(fb, x + 1, y + 1, 3, 1, c);
		rect(fb, x, y + 2, 5, 1, c); rect(fb, x + 2, y + 2, 1, 5, c);
	}
}

static void draw_broken_plug(uint16_t *fb, int x, int y, uint16_t bg, int spark)
{
	uint16_t sp = spark ? C_WHITE : C_AMBER;
	rect(fb, x, y + 9, 6, 2, C_CORAL); rect(fb, x + 6, y + 4, 8, 12, C_CORAL);
	rect(fb, x + 14, y + 6, 3, 2, C_CORAL); rect(fb, x + 14, y + 12, 3, 2, C_CORAL);
	rect(fb, x + 21, y + 5, 7, 10, C_CORAL); rect(fb, x + 22, y + 7, 2, 2, bg);
	rect(fb, x + 22, y + 11, 2, 2, bg); rect(fb, x + 28, y + 9, 6, 2, C_CORAL);
	px(fb, x + 19, y, sp); px(fb, x + 18, y + 1, C_AMBER); px(fb, x + 17, y + 2, C_AMBER);
	px(fb, x + 17, y + 16, C_AMBER); px(fb, x + 16, y + 17, C_AMBER); px(fb, x + 15, y + 18, sp);
}

static void draw_ssd_icon(uint16_t *fb, int x, int y, uint16_t bg, uint16_t slot, uint16_t muted)
{
	round_card(fb, x, y, 28, 22, RGB(34, 14, 22), C_CORAL);
	rect(fb, x + 4, y + 4, 12, 2, muted); rect(fb, x + 4, y + 8, 8, 2, slot);
	rect(fb, x + 4, y + 15, 20, 3, slot); rect(fb, x + 4, y + 15, 18, 3, C_CORAL);
	rect(fb, x + 19, y + 3, 5, 9, C_AMBER); rect(fb, x + 21, y + 4, 1, 4, bg); px(fb, x + 21, y + 10, bg);
}

/* =========================================================================
 * Lightweight Native UCI Config Parser (/etc/config/lcd_display)
 * ========================================================================= */

static int parse_hhmm(const char *s, int fallback)
{
	int h = 0, m = 0;
	if (!s || sscanf(s, "%d:%d", &h, &m) != 2 || h < 0 || h > 23 || m < 0 || m > 59)
		return fallback;
	return h * 60 + m;
}

static int parse_int_clamp(const char *s, int fallback, int lo, int hi)
{
	char *end = NULL;
	long v;
	if (!s || !*s) return fallback;
	v = strtol(s, &end, 10);
	if (end == s) return fallback;
	if (v < lo) return lo;
	if (v > hi) return hi;
	return (int)v;
}

static enum page_id parse_page_id(const char *s)
{
	if (!s) return PAGE_IDLE;
	if (strcmp(s, "transfer") == 0) return PAGE_TRANSFER;
	if (strcmp(s, "hardware") == 0) return PAGE_HARDWARE;
	if (strcmp(s, "network") == 0) return PAGE_NETWORK;
	return PAGE_IDLE;
}

static void init_default_config(struct config *cfg)
{
	*cfg = (struct config){
		.fb_path = getenv("FINE3399_LCD_FB"),
		.mode = MODE_SMART,
		.fixed_page = PAGE_IDLE,
		.palette_idx = 1, /* haruka_ice */
		.idle_theme = IDLE_ROOM,
		.rate_unit = UNIT_AUTO,
		.boot_anim = BOOT_ROOM_FADE,
		.trans_style = TRANS_FADE,
		.trans_ms = 500,
		.brightness = 7,
		.active_kb_s = 1024,
		.idle_delay_s = 10,
		.hw_interval_s = 100,
		.cpu_hot_limit = 80,
		.nvme_hot_limit = 70,
		.disk_full_limit = 90,
		.sleep_enabled = false,
		.sleep_start_min = 23 * 60,
		.sleep_end_min = 7 * 60 + 30,
		.sleep_brightness = 0,
		.sleep_wake_alert = true,
		.wan_iface = "auto",
		.phy_iface = "auto",
		.disk_mount = "auto",
		.page_count = 4,
		.pages = {
			{ .id = PAGE_IDLE,     .enabled = 1, .duration = 10 },
			{ .id = PAGE_TRANSFER, .enabled = 1, .duration = 10 },
			{ .id = PAGE_HARDWARE, .enabled = 1, .duration = 10, .slot_a = "cpu_temp,nvme_temp", .slot_b = "cpu,ram,ssd" },
			{ .id = PAGE_NETWORK,  .enabled = 1, .duration = 8,  .slot_a = "wan_ip,today,uptime" },
		},
	};
}

static char *unquote_token(char **p)
{
	char *s = *p, *out;
	while (*s && isspace((unsigned char)*s)) s++;
	if (!*s || *s == '#') { *p = s; return NULL; }
	if (*s == '\'' || *s == '"') {
		char q = *s++;
		out = s;
		while (*s && *s != q) s++;
		if (*s == q) *s++ = '\0';
	} else {
		out = s;
		while (*s && !isspace((unsigned char)*s)) s++;
		if (*s) *s++ = '\0';
	}
	*p = s;
	return out;
}

static struct page_cfg *find_or_add_page(struct config *cfg, enum page_id id)
{
	int i;
	for (i = 0; i < cfg->page_count; i++)
		if (cfg->pages[i].id == id) return &cfg->pages[i];
	if (cfg->page_count >= MAX_PAGES)
		return NULL;
	struct page_cfg *pg = &cfg->pages[cfg->page_count++];
	memset(pg, 0, sizeof(*pg));
	pg->id = id;
	pg->enabled = 1;
	pg->duration = 10;
	if (id == PAGE_HARDWARE) {
		snprintf(pg->slot_a, sizeof(pg->slot_a), "cpu_temp,nvme_temp");
		snprintf(pg->slot_b, sizeof(pg->slot_b), "cpu,ram,ssd");
	} else if (id == PAGE_NETWORK) {
		pg->duration = 8;
		snprintf(pg->slot_a, sizeof(pg->slot_a), "wan_ip,today,uptime");
	}
	return pg;
}

static void load_uci_config(struct config *cfg, const char *path)
{
	FILE *f;
	char line[512];
	int in_main = 0;
	struct page_cfg *cur_page = NULL;
	int seen_page_section = 0;

	init_default_config(cfg);
	f = fopen(path, "r");
	if (!f)
		return;

	while (fgets(line, sizeof(line), f)) {
		char *p = line;
		char *kw = unquote_token(&p);
		char *a1 = unquote_token(&p);
		char *a2 = unquote_token(&p);
		if (!kw || !a1) continue;

		if (strcmp(kw, "config") == 0) {
			in_main = 0;
			cur_page = NULL;
			if (strcmp(a1, "display") == 0 && (!a2 || strcmp(a2, "main") == 0)) {
				in_main = 1;
			} else if (strcmp(a1, "page") == 0 && a2) {
				if (!seen_page_section) {
					cfg->page_count = 0;
					seen_page_section = 1;
				}
				cur_page = find_or_add_page(cfg, parse_page_id(a2));
			}
			continue;
		}
		if (!a2) continue;

		if (in_main && strcmp(kw, "option") == 0) {
			if (strcmp(a1, "mode") == 0)
				cfg->mode = !strcmp(a2, "cycle") ? MODE_CYCLE : (!strcmp(a2, "fixed") ? MODE_FIXED : MODE_SMART);
			else if (strcmp(a1, "fixed_page") == 0) cfg->fixed_page = parse_page_id(a2);
			else if (strcmp(a1, "palette") == 0) {
				if (!strcmp(a2, "cyber_mint")) cfg->palette_idx = 0;
				else if (!strcmp(a2, "braun_amber")) cfg->palette_idx = 2;
				else if (!strcmp(a2, "mono_oled")) cfg->palette_idx = 3;
				else cfg->palette_idx = 1;
			} else if (strcmp(a1, "idle_theme") == 0) {
				if (!strcmp(a2, "desk")) cfg->idle_theme = IDLE_DESK;
				else if (!strcmp(a2, "minimal")) cfg->idle_theme = IDLE_MINIMAL;
				else if (!strcmp(a2, "custom")) cfg->idle_theme = IDLE_CUSTOM;
				else cfg->idle_theme = IDLE_ROOM;
			} else if (strcmp(a1, "rate_unit") == 0)
				cfg->rate_unit = !strcmp(a2, "mbs") ? UNIT_MBS : (!strcmp(a2, "mbps") ? UNIT_MBPS : UNIT_AUTO);
			else if (strcmp(a1, "boot_anim") == 0)
				cfg->boot_anim = !strcmp(a2, "penguin") ? BOOT_PENGUIN : (!strcmp(a2, "none") ? BOOT_NONE : BOOT_ROOM_FADE);
			else if (strcmp(a1, "transition_style") == 0)
				cfg->trans_style = !strcmp(a2, "slide") ? TRANS_SLIDE : (!strcmp(a2, "none") ? TRANS_NONE : TRANS_FADE);
			else if (strcmp(a1, "transition_ms") == 0) cfg->trans_ms = parse_int_clamp(a2, 500, 200, 1000);
			else if (strcmp(a1, "brightness") == 0) cfg->brightness = parse_int_clamp(a2, 7, 1, 10);
			else if (strcmp(a1, "active_kb") == 0) cfg->active_kb_s = parse_int_clamp(a2, 1024, 64, 512000);
			else if (strcmp(a1, "idle_delay") == 0) cfg->idle_delay_s = parse_int_clamp(a2, 10, 2, 120);
			else if (strcmp(a1, "hw_interval") == 0) cfg->hw_interval_s = parse_int_clamp(a2, 100, 0, 3600);
			else if (strcmp(a1, "cpu_hot_limit") == 0) cfg->cpu_hot_limit = parse_int_clamp(a2, 80, 55, 98);
			else if (strcmp(a1, "nvme_hot_limit") == 0) cfg->nvme_hot_limit = parse_int_clamp(a2, 70, 50, 90);
			else if (strcmp(a1, "disk_full_limit") == 0) cfg->disk_full_limit = parse_int_clamp(a2, 90, 0, 99);
			else if (strcmp(a1, "sleep_enabled") == 0) cfg->sleep_enabled = parse_int_clamp(a2, 0, 0, 1) != 0;
			else if (strcmp(a1, "sleep_start") == 0) cfg->sleep_start_min = parse_hhmm(a2, 23 * 60);
			else if (strcmp(a1, "sleep_end") == 0) cfg->sleep_end_min = parse_hhmm(a2, 7 * 60 + 30);
			else if (strcmp(a1, "sleep_brightness") == 0) cfg->sleep_brightness = parse_int_clamp(a2, 0, 0, 2);
			else if (strcmp(a1, "sleep_wake_alert") == 0) cfg->sleep_wake_alert = parse_int_clamp(a2, 1, 0, 1) != 0;
			else if (strcmp(a1, "wan_iface") == 0) snprintf(cfg->wan_iface, sizeof(cfg->wan_iface), "%s", a2);
			else if (strcmp(a1, "phy_iface") == 0) snprintf(cfg->phy_iface, sizeof(cfg->phy_iface), "%s", a2);
			else if (strcmp(a1, "disk_mount") == 0) snprintf(cfg->disk_mount, sizeof(cfg->disk_mount), "%s", a2);
		} else if (in_main && strcmp(kw, "list") == 0 && strcmp(a1, "watch_service") == 0) {
			if (cfg->watch_svc_count < MAX_WATCH_SVCS && a2[0]) {
				/* Sanitize service name to prevent path traversal */
				int ok = 1;
				const char *c;
				for (c = a2; *c; c++)
					if (!(isalnum((unsigned char)*c) || *c == '-' || *c == '_')) ok = 0;
				if (ok)
					snprintf(cfg->watch_svcs[cfg->watch_svc_count++], 32, "%s", a2);
			}
		} else if (cur_page && strcmp(kw, "option") == 0) {
			if (strcmp(a1, "enabled") == 0) cur_page->enabled = parse_int_clamp(a2, 1, 0, 1);
			else if (strcmp(a1, "duration") == 0) cur_page->duration = parse_int_clamp(a2, 10, 3, 120);
			else if (strcmp(a1, "temp_slots") == 0 || strcmp(a1, "rows") == 0)
				snprintf(cur_page->slot_a, sizeof(cur_page->slot_a), "%s", a2);
			else if (strcmp(a1, "bar_slots") == 0)
				snprintf(cur_page->slot_b, sizeof(cur_page->slot_b), "%s", a2);
		}
	}
	fclose(f);
	/* Ensure all 4 standard pages exist in the table even if config omitted one */
	find_or_add_page(cfg, PAGE_IDLE);
	find_or_add_page(cfg, PAGE_TRANSFER);
	find_or_add_page(cfg, PAGE_HARDWARE);
	find_or_add_page(cfg, PAGE_NETWORK);
}

static const struct page_cfg *get_page_cfg(const struct config *cfg, enum page_id id)
{
	int i;
	for (i = 0; i < cfg->page_count; i++)
		if (cfg->pages[i].id == id) return &cfg->pages[i];
	return &cfg->pages[0];
}

/* =========================================================================
 * Backlight & Hardware Sensor Samplers (Zero fork / zero fopen in 1Hz path)
 * ========================================================================= */

static ssize_t read_file_buf(const char *path, char *buf, size_t sz)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		if (sz > 0) buf[0] = '\0';
		return -1;
	}
	ssize_t total = 0;
	while ((size_t)total + 1 < sz) {
		ssize_t n = read(fd, buf + total, sz - 1 - (size_t)total);
		if (n > 0) total += n;
		else if (n == 0) break;
		else if (errno != EINTR) { close(fd); buf[0] = '\0'; return -1; }
	}
	close(fd);
	buf[total] = '\0';
	return total;
}

static int read_int_file(const char *path, int *out)
{
	char buf[32], *end = NULL;
	if (read_file_buf(path, buf, sizeof(buf)) <= 0) return -1;
	long v = strtol(buf, &end, 10);
	if (end == buf) return -1;
	*out = (int)v;
	return 0;
}

static int write_int_file(const char *path, int val)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	char buf[24];
	int len;
	if (fd < 0) return -1;
	len = snprintf(buf, sizeof(buf), "%d\n", val);
	ssize_t n = write(fd, buf, (size_t)len);
	close(fd);
	return n == len ? 0 : -1;
}

static int backlight_has_pwm(void)
{
	int max_b = 0;
	if (access(GPIO_BL_PATH, W_OK) == 0)
		return 0;
	return read_int_file(PWM_BL_DIR "/max_brightness", &max_b) == 0 && max_b > 0;
}

static void set_backlight_level(struct runtime_state *rt, int level_0_10)
{
	if (level_0_10 < 0) level_0_10 = 0;
	if (level_0_10 > 10) level_0_10 = 10;
	if (rt->current_bl_level == level_0_10)
		return;
	rt->current_bl_level = level_0_10;

	if (backlight_has_pwm()) {
		int max_b = 10;
		read_int_file(PWM_BL_DIR "/max_brightness", &max_b);
		int hw = (level_0_10 == 0) ? 0 : (level_0_10 * max_b + 5) / 10;
		if (level_0_10 > 0 && hw < 1) hw = 1;
		write_int_file(PWM_BL_DIR "/brightness", hw);
		write_int_file(PWM_BL_DIR "/bl_power", level_0_10 == 0 ? 4 : 0);
	} else if (access(GPIO_BL_PATH, W_OK) == 0) {
		write_int_file(GPIO_BL_PATH, level_0_10 == 0 ? 4 : 0);
	}
}

static void detect_wan_iface(const struct config *cfg, char out[IFNAMSIZ])
{
	if (cfg->wan_iface[0] && strcmp(cfg->wan_iface, "auto") != 0) {
		snprintf(out, IFNAMSIZ, "%s", cfg->wan_iface);
		return;
	}
	char buf[4096], iface[IFNAMSIZ], dest[32];
	out[0] = '\0';
	if (read_file_buf("/proc/net/route", buf, sizeof(buf)) > 0) {
		char *p = strchr(buf, '\n');
		while (p && *++p) {
			if (sscanf(p, "%15s %31s", iface, dest) == 2 &&
			    strcmp(dest, "00000000") == 0 &&
			    strcmp(iface, "br-lan") != 0 && strcmp(iface, "lo") != 0) {
				snprintf(out, IFNAMSIZ, "%s", iface);
				break;
			}
			p = strchr(p, '\n');
		}
	}
	if (!out[0])
		snprintf(out, IFNAMSIZ, "%s", access("/sys/class/net/pppoe-wan", F_OK) == 0 ? "pppoe-wan" : "eth0");
}

static void detect_phy_iface(const struct config *cfg, const char *wan_if, char out[IFNAMSIZ])
{
	if (cfg->phy_iface[0] && strcmp(cfg->phy_iface, "auto") != 0)
		snprintf(out, IFNAMSIZ, "%s", cfg->phy_iface);
	else
		snprintf(out, IFNAMSIZ, "%s", (strncmp(wan_if, "pppoe-", 6) == 0 || !wan_if[0]) ? "eth0" : wan_if);
}

static int get_ioctl_fd(void)
{
	if (g_ioctl_fd < 0) {
		g_ioctl_fd = socket(AF_INET, SOCK_DGRAM, 0);
		if (g_ioctl_fd >= 0)
			fcntl(g_ioctl_fd, F_SETFD, FD_CLOEXEC);
	}
	return g_ioctl_fd;
}

static int read_if_ipv4(const char *iface, char ip_out[32])
{
	int fd = get_ioctl_fd();
	struct ifreq ifr;
	ip_out[0] = '\0';
	if (fd < 0) return 0;
	memset(&ifr, 0, sizeof(ifr));
	snprintf(ifr.ifr_name, IFNAMSIZ, "%s", iface);
	if (ioctl(fd, SIOCGIFFLAGS, &ifr) == 0 &&
	    (ifr.ifr_flags & IFF_UP) && (ifr.ifr_flags & IFF_RUNNING) &&
	    ioctl(fd, SIOCGIFADDR, &ifr) == 0) {
		struct sockaddr_in *sin = (struct sockaddr_in *)&ifr.ifr_addr;
		inet_ntop(AF_INET, &sin->sin_addr, ip_out, 32);
		return 1;
	}
	return 0;
}

static uint64_t read_net_bytes(const char *iface, const char *dir)
{
	char path[128], buf[32];
	snprintf(path, sizeof(path), "/sys/class/net/%s/statistics/%s_bytes", iface, dir);
	if (read_file_buf(path, buf, sizeof(buf)) <= 0) return 0;
	return (uint64_t)strtoull(buf, NULL, 10);
}

static void read_cpu_ticks(uint64_t *total, uint64_t *idle)
{
	char buf[256];
	unsigned long long v[8] = {0};
	int i;
	*total = *idle = 0;
	if (read_file_buf("/proc/stat", buf, sizeof(buf)) <= 0) return;
	if (sscanf(buf, "cpu %llu %llu %llu %llu %llu %llu %llu %llu",
		&v[0],&v[1],&v[2],&v[3],&v[4],&v[5],&v[6],&v[7]) >= 4) {
		for (i = 0; i < 8; i++) *total += v[i];
		*idle = v[3] + v[4];
	}
}

static int read_ram_pct(void)
{
	char buf[1024], *p;
	unsigned long long total = 0, avail = 0;
	if (read_file_buf("/proc/meminfo", buf, sizeof(buf)) <= 0) return 0;
	for (p = buf; p && *p; p = strchr(p, '\n'), p = p ? p + 1 : NULL) {
		if (!total && strncmp(p, "MemTotal:", 9) == 0) total = strtoull(p + 9, NULL, 10);
		else if (!avail && strncmp(p, "MemAvailable:", 13) == 0) avail = strtoull(p + 13, NULL, 10);
		if (total && avail) break;
	}
	return total ? (int)((total - avail) * 100 / total) : 0;
}

/* Discover thermal/hwmon/fan sysfs nodes once so 1 Hz polling does zero opendir(). */
static void discover_sensor_paths(void)
{
	DIR *d;
	struct dirent *e;
	memset(&g_sensors, 0, sizeof(g_sensors));

	if ((d = opendir("/sys/class/thermal"))) {
		while ((e = readdir(d))) {
			char p_type[300], name[64];
			if (strncmp(e->d_name, "thermal_zone", 12) == 0) {
				snprintf(p_type, sizeof(p_type), "/sys/class/thermal/%s/type", e->d_name);
				read_file_buf(p_type, name, sizeof(name));
				if (strstr(name, "cpu"))
					snprintf(g_sensors.cpu_temp, sizeof(g_sensors.cpu_temp), "/sys/class/thermal/%s/temp", e->d_name);
				else if (strstr(name, "gpu"))
					snprintf(g_sensors.gpu_temp, sizeof(g_sensors.gpu_temp), "/sys/class/thermal/%s/temp", e->d_name);
				else if (!g_sensors.cpu_temp[0])
					snprintf(g_sensors.cpu_temp, sizeof(g_sensors.cpu_temp), "/sys/class/thermal/%s/temp", e->d_name);
			} else if (strncmp(e->d_name, "cooling_device", 14) == 0 && !g_sensors.fan_cur[0]) {
				snprintf(p_type, sizeof(p_type), "/sys/class/thermal/%s/type", e->d_name);
				if (read_file_buf(p_type, name, sizeof(name)) > 0 && strstr(name, "fan")) {
					snprintf(g_sensors.fan_cur, sizeof(g_sensors.fan_cur), "/sys/class/thermal/%s/cur_state", e->d_name);
					snprintf(g_sensors.fan_max, sizeof(g_sensors.fan_max), "/sys/class/thermal/%s/max_state", e->d_name);
				}
			}
		}
		closedir(d);
	}
	if ((d = opendir("/sys/class/hwmon"))) {
		while ((e = readdir(d))) {
			char p_name[300], name[64];
			if (strncmp(e->d_name, "hwmon", 5) != 0) continue;
			snprintf(p_name, sizeof(p_name), "/sys/class/hwmon/%s/name", e->d_name);
			if (read_file_buf(p_name, name, sizeof(name)) > 0 &&
			    (strncmp(name, "nvme", 4) == 0 || strncmp(name, "drivetemp", 9) == 0)) {
				snprintf(g_sensors.nvme_temp, sizeof(g_sensors.nvme_temp), "/sys/class/hwmon/%s/temp1_input", e->d_name);
				break;
			}
		}
		closedir(d);
	}
	g_sensors.ready = true;
}

static int read_cached_temp_c(const char *path)
{
	int raw = 0;
	if (!path[0] || read_int_file(path, &raw) != 0 || raw <= 0 || raw >= 150000)
		return -1;
	return (raw + 500) / 1000;
}

static void read_thermal_and_fan(struct metrics *m)
{
	if (!g_sensors.ready)
		discover_sensor_paths();
	m->cpu_temp = read_cached_temp_c(g_sensors.cpu_temp);
	m->gpu_temp = read_cached_temp_c(g_sensors.gpu_temp);
	m->nvme_temp = read_cached_temp_c(g_sensors.nvme_temp);
	if (m->cpu_temp < 0) {
		discover_sensor_paths();
		m->cpu_temp = read_cached_temp_c(g_sensors.cpu_temp);
		m->gpu_temp = read_cached_temp_c(g_sensors.gpu_temp);
		m->nvme_temp = read_cached_temp_c(g_sensors.nvme_temp);
	}
	m->fan_cur = 0;
	m->fan_max = 0;
	if (g_sensors.fan_cur[0]) {
		read_int_file(g_sensors.fan_cur, &m->fan_cur);
		read_int_file(g_sensors.fan_max, &m->fan_max);
	}
}

static int stat_mount(const char *path, int *pct, int *free_gb, int *total_gb)
{
	struct statvfs st;
	if (statvfs(path, &st) != 0 || st.f_blocks == 0) return -1;
	uint64_t total = (uint64_t)st.f_blocks * (uint64_t)st.f_frsize;
	uint64_t avail = (uint64_t)st.f_bavail * (uint64_t)st.f_frsize;
	uint64_t used = total > avail ? total - avail : 0;
	*pct = total ? (int)((used * 100) / total) : 0;
	*free_gb = (int)(avail / (1024ULL * 1024ULL * 1024ULL));
	*total_gb = (int)((total + (512ULL * 1024ULL * 1024ULL)) / (1024ULL * 1024ULL * 1024ULL));
	return 0;
}

static void read_storage_metrics(const struct config *cfg, struct metrics *m)
{
	m->overlay_pct = 0; m->overlay_free_gb = 0; m->overlay_total_gb = 0;
	stat_mount("/overlay", &m->overlay_pct, &m->overlay_free_gb, &m->overlay_total_gb);

	if (cfg->disk_mount[0] && strcmp(cfg->disk_mount, "auto") != 0 &&
	    stat_mount(cfg->disk_mount, &m->ssd_pct, &m->ssd_free_gb, &m->ssd_total_gb) == 0) {
		snprintf(m->ssd_label, sizeof(m->ssd_label), "%s",
			strstr(cfg->disk_mount, "overlay") ? "OVERLAY" : "NVMe");
		return;
	}
	FILE *f = fopen("/proc/mounts", "r");
	char dev[128], mnt[256], fs[64], opts[256];
	int dump = 0, pass = 0, found = 0;
	if (f) {
		while (fscanf(f, "%127s %255s %63s %255s %d %d", dev, mnt, fs, opts, &dump, &pass) == 6) {
			if (strncmp(dev, "/dev/nvme", 9) == 0 &&
			    stat_mount(mnt, &m->ssd_pct, &m->ssd_free_gb, &m->ssd_total_gb) == 0) {
				snprintf(m->ssd_label, sizeof(m->ssd_label), "NVMe");
				found = 1;
				break;
			}
		}
		fclose(f);
	}
	if (!found) {
		m->ssd_pct = m->overlay_pct; m->ssd_free_gb = m->overlay_free_gb; m->ssd_total_gb = m->overlay_total_gb;
		snprintf(m->ssd_label, sizeof(m->ssd_label), "OVERLAY");
	}
}

static int check_init_service(const char *name)
{
	char path[96];
	pid_t pid;
	int st = 0;
	snprintf(path, sizeof(path), "/etc/init.d/%s", name);
	if (access(path, X_OK) != 0)
		return 0;
	pid = fork();
	if (pid == 0) {
		int nfd = open("/dev/null", O_RDWR);
		if (nfd >= 0) { dup2(nfd, STDOUT_FILENO); dup2(nfd, STDERR_FILENO); close(nfd); }
		execl(path, path, "running", (char *)NULL);
		_exit(127);
	}
	if (pid < 0 || waitpid(pid, &st, 0) < 0)
		return 0;
	return WIFEXITED(st) && WEXITSTATUS(st) == 0;
}

static void check_watched_services(const struct config *cfg, struct metrics *m)
{
	int i;
	m->failed_svc[0] = '\0';
	for (i = 0; i < cfg->watch_svc_count; i++) {
		if (check_init_service(cfg->watch_svcs[i])) {
			m->svc_miss[i] = 0;
		} else {
			if (m->svc_miss[i] < 10) m->svc_miss[i]++;
			/* Require 2 consecutive misses (20s) to ignore momentary service restarts */
			if (m->svc_miss[i] >= 2 && !m->failed_svc[0])
				snprintf(m->failed_svc, sizeof(m->failed_svc), "%s", cfg->watch_svcs[i]);
		}
	}
	if (!m->failed_svc[0]) m->svc_down_sec = 0;
}

/* =========================================================================
 * Formatting & Idle Background Cache
 * ========================================================================= */

static void fmt_rate_parts(double bytes_s, enum rate_unit unit_mode, char num[16], const char **unit)
{
	if (unit_mode == UNIT_MBPS) {
		double mbps = (bytes_s * 8.0) / 1000000.0;
		if (mbps >= 1000.0) {
			snprintf(num, 16, "%.1f", mbps / 1000.0);
			*unit = "Gb/s";
			return;
		}
		if (mbps >= 100.0) snprintf(num, 16, "%.0f", mbps);
		else snprintf(num, 16, "%.1f", mbps);
		*unit = "Mbps";
		return;
	}
	double mb = bytes_s / (1024.0 * 1024.0);
	if (unit_mode == UNIT_MBS || mb >= 1.0) {
		if (mb >= 100.0) snprintf(num, 16, "%.0f", mb);
		else snprintf(num, 16, "%.1f", mb);
		*unit = "MB/s";
	} else {
		double kb = bytes_s / 1024.0;
		if (kb >= 10.0) snprintf(num, 16, "%.0f", kb);
		else snprintf(num, 16, "%.1f", kb);
		*unit = "KB/s";
	}
}

static void fmt_gb(uint64_t bytes, char out[16])
{
	double gb = (double)bytes / (1024.0 * 1024.0 * 1024.0);
	if (gb >= 100.0) snprintf(out, 16, "%.0fG", gb);
	else if (gb >= 0.1) snprintf(out, 16, "%.1fG", gb);
	else snprintf(out, 16, "%.0fM", (double)bytes / (1024.0 * 1024.0));
}

static void get_time_strings(char hm[8], char md[8], char ymd[16], int *min_of_day)
{
	time_t now = time(NULL);
	struct tm tm_v;
	localtime_r(&now, &tm_v);
	snprintf(hm, 8, "%02u:%02u", (unsigned)tm_v.tm_hour % 100u, (unsigned)tm_v.tm_min % 100u);
	snprintf(md, 8, "%02u-%02u", (unsigned)(tm_v.tm_mon + 1) % 100u, (unsigned)tm_v.tm_mday % 100u);
	snprintf(ymd, 16, "%04u-%02u-%02u",
	         (unsigned)(tm_v.tm_year + 1900) % 10000u,
	         (unsigned)(tm_v.tm_mon + 1) % 100u,
	         (unsigned)tm_v.tm_mday % 100u);
	if (min_of_day) *min_of_day = tm_v.tm_hour * 60 + tm_v.tm_min;
}

static void ensure_idle_bg_cache(enum idle_theme theme)
{
	if (theme == IDLE_CUSTOM) {
		struct stat st;
		if (stat(CUSTOM_BG_PATH, &st) == 0 && st.st_size == FRAME_BYTES) {
			if (g_idle_bg_theme == IDLE_CUSTOM && g_custom_bg_mtime == st.st_mtime)
				return;
			FILE *f = fopen(CUSTOM_BG_PATH, "rb");
			if (f && fread(g_idle_bg_cache, 1, FRAME_BYTES, f) == FRAME_BYTES) {
				fclose(f);
				g_idle_bg_theme = IDLE_CUSTOM;
				g_custom_bg_mtime = st.st_mtime;
				return;
			}
			if (f) fclose(f);
		}
		theme = IDLE_ROOM; /* Graceful fallback if no custom file uploaded yet */
	}
	if (g_idle_bg_theme == (int)theme)
		return;
	if (theme == IDLE_ROOM) {
		draw_sprite(g_idle_bg_cache, &SPRITE_HARUKA_ROOM, 0, 0, 255);
		apply_corner_vignette(g_idle_bg_cache);
	}
	g_idle_bg_theme = (int)theme;
}

/* =========================================================================
 * Page Renderers (Table-Driven Palettes & Configurable Component Slots)
 * ========================================================================= */

static void draw_area_wave(uint16_t *restrict fb, int x, int y, int w, int h,
                           const uint64_t *restrict ring, int pos, uint16_t col, uint16_t grid_c)
{
	uint64_t max_v = 1024;
	int i, gx, gy, col_x, prev_y = y + h - 1;
	for (i = 0; i < HIST_LEN; i++)
		if (ring[i] > max_v) max_v = ring[i];
	for (gx = 15; gx < w; gx += 15)
		for (gy = 0; gy < h; gy += 4)
			px(fb, x + gx, y + gy, grid_c);
	for (col_x = 0; col_x < w; col_x++) {
		int idx = (pos + (col_x * HIST_LEN) / w) % HIST_LEN;
		uint64_t scaled = (ring[idx] * (uint64_t)(h - 3) + max_v / 2) / max_v;
		int py = y + h - 1 - (int)scaled;
		if (py < y) py = y;
		if (py >= y + h) py = y + h - 1;
		int fy;
		for (fy = py; fy < y + h; fy++) {
			unsigned a = (unsigned)(108 * (h - (fy - py)) / h);
			px_blend(fb, x + col_x, fy, col, a < 20 ? 20 : a);
		}
		int ys = prev_y < py ? prev_y : py, ye = prev_y > py ? prev_y : py;
		for (fy = ys; fy <= ye; fy++) px(fb, x + col_x, fy, col);
		prev_y = py;
	}
	rect(fb, x + w - 2, prev_y > y ? prev_y - 1 : y, 3, 3, col);
}

static void render_idle(uint16_t *fb, const struct config *cfg, const struct metrics *m,
                        const char *hm, const char *md, unsigned tick)
{
	const struct palette *pal = &PALETTES[cfg->palette_idx & 3];
	uint16_t tcol = temp_color(m->cpu_temp);
	int phase = (int)(tick & 1);
	char tbuf[16];
	if (m->cpu_temp >= 0) snprintf(tbuf, sizeof(tbuf), "%d°C", m->cpu_temp);
	else snprintf(tbuf, sizeof(tbuf), "--°C");

	if (cfg->idle_theme == IDLE_MINIMAL) {
		rect(fb, 0, 0, WIDTH, HEIGHT, pal->bg);
		big_digits(fb, 18, 17, hm, 3, pal->text);
		rect(fb, 16, 54, 128, 1, pal->div);
		draw_dot(fb, 16, 61, m->wan_up ? pal->down : C_CORAL);
		text57(fb, 26, 61, md, 1, pal->muted);
		draw_thermo(fb, 108, 59, tcol);
		text57_right(fb, 144, 61, tbuf, 1, tcol);
		return;
	}

	if (cfg->idle_theme == IDLE_DESK) {
		static const char *const moon[7] = {"..111.",".11...","11....","11....","11....",".11...","..111."};
		static const char *const note[5] = {"..111","..1.1","..1..","111..","111.."};
		static const int bld[3][3] = {{10,14,10},{32,16,12},{56,12,8}};
		static const int stars[8][3] = {{12,8,1},{36,6,0},{62,10,1},{76,6,0},{148,10,1},{154,24,0},{94,20,0},{152,42,0}};
		int y, i, vx;
		for (y = 0; y < HEIGHT; y++) {
			int k = (y * 255) / (HEIGHT - 1);
			rect(fb, 0, y, WIDTH, 1, RGB(8 + (k * 12) / 255, 14 + (k * 16) / 255, 34 + (k * 26) / 255));
		}
		rect(fb, 0, 72, 86, 8, RGB(18, 26, 54));
		for (i = 0; i < 3; i++) {
			rect(fb, bld[i][0], 72 - bld[i][2], bld[i][1], bld[i][2], RGB(22, 32, 64));
			px(fb, bld[i][0] + 3, 72 - bld[i][2] + 3, RGB(124, 152, 210));
			px(fb, bld[i][0] + 8, 72 - bld[i][2] + 3, RGB(124, 152, 210));
		}
		for (i = 0; i < 8; i++) {
			int sx = stars[i][0], sy = stars[i][1], big_s = stars[i][2];
			int bright = !big_s || (((i + phase) & 1) == 0);
			px(fb, sx, sy, bright ? RGB(178, 214, 255) : RGB(118, 158, 224));
			if (big_s && bright) {
				uint16_t sc = RGB(112, 156, 232);
				px(fb, sx - 1, sy, sc); px(fb, sx + 1, sy, sc); px(fb, sx, sy - 1, sc); px(fb, sx, sy + 1, sc);
			}
		}
		draw_pattern(fb, 84, 6, moon, 7, RGB(252, 224, 134));
		rect(fb, 86, 64, 70, 2, RGB(86, 102, 142));
		rect(fb, 86, 66, 70, 12, RGB(14, 24, 42));
		rect(fb, 92, 70, 4, 2, C_MINT);
		rect(fb, 99, 70, 4, 2, tcol);
		rect(fb, 106, 70, 4, 2, phase ? C_ICE : RGB(64, 146, 204));
		for (vx = 118; vx <= 150; vx += 4) rect(fb, vx, 69, 1, 6, RGB(44, 62, 92));
		draw_sprite(fb, &SPRITE_HARUKA_DESK, 96, 11, 255);
		draw_pattern(fb, 91, 28 - phase, note, 5, RGB(130, 216, 255));
		big_digits(fb, 7, 17, hm, 2, C_WHITE);
		draw_thermo(fb, 7, 43, tcol);
		text57(fb, 16, 45, tbuf, 1, tcol);
		text57(fb, 49, 45, md, 1, RGB(186, 206, 232));
		return;
	}

	/* IDLE_ROOM or IDLE_CUSTOM: fast memcpy from pre-decoded / pre-vignetted cache */
	ensure_idle_bg_cache(cfg->idle_theme);
	memcpy(fb, g_idle_bg_cache, FRAME_BYTES);
	if (g_idle_bg_theme == IDLE_ROOM && phase) {
		px_blend(fb, 146, 12, RGB(255, 236, 196), 90);
		px_blend(fb, 151, 12, RGB(255, 236, 196), 90);
		px_blend(fb, 148, 9, RGB(255, 236, 196), 90);
	}
	big_digits(fb, 7, 47, hm, 2, C_SHADOW);
	big_digits(fb, 6, 46, hm, 2, C_WHITE);
	rect(fb, 6, 69, 4, 4, tcol);
	text57(fb, 15, 69, md, 1, C_SHADOW);
	text57(fb, 50, 69, tbuf, 1, C_SHADOW);
	text57(fb, 14, 68, md, 1, RGB(196, 214, 238));
	text57(fb, 49, 68, tbuf, 1, tcol);
}

static void render_transfer(uint16_t *fb, const struct config *cfg, const struct metrics *m, const char *hm)
{
	const struct palette *pal = &PALETTES[cfg->palette_idx & 3];
	uint16_t tcol = temp_color(m->cpu_temp);
	char tbuf[16], dnum[16], unum[16];
	const char *dunit = "MB/s", *uunit = "MB/s";
	if (m->cpu_temp >= 0) snprintf(tbuf, sizeof(tbuf), "%d°C", m->cpu_temp);
	else snprintf(tbuf, sizeof(tbuf), "--°C");

	rect(fb, 0, 0, WIDTH, HEIGHT, pal->bg);
	draw_dot(fb, 6, 6, pal->down); text57(fb, 16, 6, "TRAFFIC", 1, pal->text);
	draw_thermo(fb, 76, 4, tcol); text57(fb, 84, 6, tbuf, 1, tcol);
	text57_right(fb, 154, 6, hm, 1, pal->text);
	rect(fb, 6, 17, 148, 1, pal->div);

	fmt_rate_parts(m->rx_rate, cfg->rate_unit, dnum, &dunit);
	draw_arrow(fb, 6, 27, 0, pal->down);
	int de = big_digits(fb, 20, 24, dnum, 2, pal->text);
	text57(fb, de, 35, dunit, 1, pal->down);
	draw_area_wave(fb, 95, 23, 60, 20, m->hist_rx, m->hist_pos, pal->down, pal->div_soft);

	fmt_rate_parts(m->tx_rate, cfg->rate_unit, unum, &uunit);
	draw_arrow(fb, 6, 54, 1, pal->up);
	int ue = big_digits(fb, 20, 51, unum, 2, pal->text);
	text57(fb, ue, 62, uunit, 1, pal->up);
	draw_area_wave(fb, 95, 50, 60, 20, m->hist_tx, m->hist_pos, pal->up, pal->div_soft);
}

static void split_csv(const char *src, char out[][24], int max_n, int *count)
{
	char tmp[64];
	char *p, *tok;
	*count = 0;
	snprintf(tmp, sizeof(tmp), "%s", src ? src : "");
	p = tmp;
	while ((tok = strsep(&p, ",")) && *count < max_n) {
		while (*tok == ' ') tok++;
		if (*tok) snprintf(out[(*count)++], 24, "%s", tok);
	}
}

static void render_hardware(uint16_t *fb, const struct config *cfg, const struct metrics *m, const char *hm)
{
	const struct palette *pal = &PALETTES[cfg->palette_idx & 3];
	const struct page_cfg *pc = get_page_cfg(cfg, PAGE_HARDWARE);
	char tslots[2][24], bslots[3][24], buf[16], fbuf[16];
	int tc = 0, bc = 0, i;

	split_csv(pc->slot_a[0] ? pc->slot_a : "cpu_temp,nvme_temp", tslots, 2, &tc);
	split_csv(pc->slot_b[0] ? pc->slot_b : "cpu,ram,ssd", bslots, 3, &bc);

	rect(fb, 0, 0, WIDTH, HEIGHT, pal->bg);
	draw_dot(fb, 6, 5, pal->down); text57(fb, 16, 5, "SYSTEM", 1, pal->text);
	snprintf(fbuf, sizeof(fbuf), "FAN %s", fan_label(m));
	text57(fb, 68, 5, fbuf, 1, m->cpu_temp >= 65 ? C_AMBER : pal->accent);
	text57_right(fb, 154, 5, hm, 1, pal->muted);
	rect(fb, 6, 16, 148, 1, pal->div);

	/* Left 2 temperature slots (spacious 14px 5x7x2 font + dynamic thermometers) */
	for (i = 0; i < 2; i++) {
		const char *k = (i < tc) ? tslots[i] : (i == 0 ? "cpu_temp" : "nvme_temp");
		const char *lbl = "CPU";
		int val = m->cpu_temp;
		if (!strcmp(k, "nvme_temp")) { lbl = "NVMe"; val = m->nvme_temp; }
		else if (!strcmp(k, "gpu_temp")) { lbl = "GPU"; val = m->gpu_temp; }
		uint16_t col = val >= 0 ? temp_color(val) : pal->muted;
		int y0 = (i == 0) ? 19 : 49;
		draw_thermo(fb, 6, y0, col);
		text57(fb, 14, y0 + 2, lbl, 1, pal->muted);
		if (val >= 0) snprintf(buf, sizeof(buf), "%d", val); else snprintf(buf, sizeof(buf), "--");
		text57(fb, 6, y0 + 13, buf, 2, col);
		text57(fb, 6 + text57_width(buf, 2) + 2, y0 + 14, "°C", 1, col);
	}

	rect(fb, 58, 20, 1, 56, pal->div);

	/* Right 3 horizontal solid progress bar slots */
	for (i = 0; i < 3; i++) {
		const char *k = (i < bc) ? bslots[i] : (i == 0 ? "cpu" : (i == 1 ? "ram" : "ssd"));
		const char *lbl = "CPU";
		int val = m->cpu_pct;
		uint16_t col = pal->down;
		if (!strcmp(k, "ram")) { lbl = "RAM"; val = m->ram_pct; col = pal->up; }
		else if (!strcmp(k, "ssd")) { lbl = "SSD"; val = m->ssd_pct; col = pal->bar3; }
		else if (!strcmp(k, "overlay")) { lbl = "OVL"; val = m->overlay_pct; col = pal->accent; }
		else if (!strcmp(k, "fan")) { lbl = "FAN"; val = m->fan_max > 0 ? (m->fan_cur * 100) / m->fan_max : 0; col = C_AMBER; }
		if (val < 0) val = 0;
		if (val > 100) val = 100;
		int y = 21 + i * 20;
		text57(fb, 65, y, lbl, 1, pal->text);
		snprintf(buf, sizeof(buf), "%d%%", val);
		text57_right(fb, 154, y, buf, 1, pal->text);
		rect(fb, 65, y + 10, 90, 5, pal->slot);
		int fw = (90 * val) / 100;
		if (val > 0 && fw < 2) fw = 2;
		if (fw > 0) rect(fb, 65, y + 10, fw, 5, col);
	}
}

static void render_network(uint16_t *fb, const struct config *cfg, const struct metrics *m,
                           const char *hm, const char *md)
{
	const struct palette *pal = &PALETTES[cfg->palette_idx & 3];
	const struct page_cfg *pc = get_page_cfg(cfg, PAGE_NETWORK);
	char rows[3][24], buf[40], rx_s[16], tx_s[16];
	int rc = 0, i;

	split_csv(pc->slot_a[0] ? pc->slot_a : "wan_ip,today,uptime", rows, 3, &rc);

	rect(fb, 0, 0, WIDTH, HEIGHT, pal->bg);
	draw_dot(fb, 6, 5, m->wan_up ? pal->down : C_CORAL);
	text57(fb, 16, 5, "NETWORK", 1, pal->text);
	text57(fb, 84, 5, md, 1, pal->muted);
	text57_right(fb, 154, 5, hm, 1, pal->text);
	rect(fb, 6, 16, 148, 1, pal->div);

	for (i = 0; i < 3; i++) {
		const char *k = (i < rc) ? rows[i] : (i == 0 ? "wan_ip" : (i == 1 ? "today" : "uptime"));
		int y = 23 + i * 19;
		if (i > 0) rect(fb, 6, y - 7, 148, 1, pal->div_soft);
		if (!strcmp(k, "wan_ip")) {
			text57(fb, 6, y, "IP", 1, pal->muted);
			text57_right(fb, 154, y, m->wan_ip[0] ? m->wan_ip : "OFFLINE", 1, m->wan_ip[0] ? pal->accent : C_CORAL);
		} else if (!strcmp(k, "lan_ip")) {
			text57(fb, 6, y, "LAN", 1, pal->muted);
			text57_right(fb, 154, y, m->lan_ip[0] ? m->lan_ip : "--", 1, pal->text);
		} else if (!strcmp(k, "today")) {
			fmt_gb(m->today_rx, rx_s); fmt_gb(m->today_tx, tx_s);
			text57(fb, 6, y, "TODAY", 1, pal->muted);
			draw_mini_arrow(fb, 54, y, 0, pal->down); text57(fb, 62, y, rx_s, 1, pal->text);
			int tx_w = text57_width(tx_s, 1);
			draw_mini_arrow(fb, 154 - tx_w - 7, y, 1, pal->up);
			text57_right(fb, 154, y, tx_s, 1, pal->text);
		} else if (!strcmp(k, "conns")) {
			text57(fb, 6, y, "CONN", 1, pal->muted);
			snprintf(buf, sizeof(buf), "%d ACTIVE", m->active_conns);
			text57_right(fb, 154, y, buf, 1, pal->down);
		} else if (!strcmp(k, "iface")) {
			text57(fb, 6, y, "IFACE", 1, pal->muted);
			text57_right(fb, 154, y, m->wan_iface[0] ? m->wan_iface : "--", 1, pal->down);
		} else {
			unsigned long u = m->uptime_sec > 0 ? (unsigned long)m->uptime_sec : 0ul;
			unsigned long d = u / 86400ul, h = (u % 86400ul) / 3600ul, mn = (u % 3600ul) / 60ul;
			snprintf(buf, sizeof(buf), "%luD %02luH %02luM", d, h, mn);
			text57(fb, 6, y, "UPTIME", 1, pal->muted);
			text57_right(fb, 154, y, buf, 1, pal->text);
		}
	}
}

/* Unified Hazard-Stripe Header/Footer for all 4 critical alerts */
static void draw_alert_chrome(uint16_t *fb, const struct palette *pal,
                              uint16_t dot_c, const char *title, const char *mid,
                              const char *hm, unsigned tick)
{
	int shift = (int)(tick % 16);
	rect(fb, 0, 0, WIDTH, HEIGHT, pal->bg);
	hazard_bar(fb, 0, 0, WIDTH, 4, C_CORAL, C_HAZARD_DARK, shift);
	hazard_bar(fb, 0, HEIGHT - 4, WIDTH, 4, C_CORAL, C_HAZARD_DARK, shift);
	draw_dot(fb, 6, 7, dot_c);
	text57(fb, 15, 7, title, 1, dot_c);
	if (mid && *mid) text57(fb, 74, 7, mid, 1, C_AMBER);
	text57_right(fb, 154, 7, hm, 1, pal->muted);
	rect(fb, 6, 16, 148, 1, RGB(48, 24, 30));
}

static void render_wandown(uint16_t *fb, const struct config *cfg, const struct metrics *m,
                           const char *hm, unsigned tick, int force_no_cable)
{
	const struct palette *pal = &PALETTES[cfg->palette_idx & 3];
	int link_ok = force_no_cable ? 0 : m->link_up;
	char tmr[16];
	unsigned out_s = m->outage_sec > 0 ? (unsigned)m->outage_sec : 0u;
	snprintf(tmr, sizeof(tmr), "%02u:%02u", (out_s / 60u) % 100u, out_s % 60u);

	draw_alert_chrome(fb, pal, link_ok ? C_MINT : C_CORAL, link_ok ? "LINK UP" : "NO CABLE", NULL, hm, tick);
	draw_broken_plug(fb, 8, 24, pal->bg, (int)(tick & 1));
	text57(fb, 50, 27, "WAN DOWN", 2, C_WHITE);
	rect(fb, 6, 53, 148, 17, C_BANNER_BG);
	text57(fb, 11, 58, link_ok ? "PPPOE OFFLINE" : "CHECK WAN CABLE", 1, link_ok ? C_CORAL : C_AMBER);
	text57_right(fb, 149, 58, tmr, 1, C_WHITE);
}

/* Hot Alert Option A: Top/Bottom 4px Hazard Stripes + Giant Temp + 29-Segment 3-Zone Bar */
static void render_hot(uint16_t *fb, const struct config *cfg, const struct metrics *m,
                       const char *hm, unsigned tick, int is_nvme)
{
	const struct palette *pal = &PALETTES[cfg->palette_idx & 3];
	int main_t = is_nvme ? (m->nvme_temp >= 0 ? m->nvme_temp : 74) : (m->cpu_temp >= 0 ? m->cpu_temp : 85);
	int limit_t = is_nvme ? cfg->nvme_hot_limit : cfg->cpu_hot_limit;
	int other_t = is_nvme ? m->cpu_temp : m->nvme_temp;
	int max_scale = is_nvme ? 90 : 100;
	int limit_seg = (limit_t * 29) / max_scale;
	int warn_seg = ((limit_t - 20) * 29) / max_scale;
	int filled = (main_t * 29) / max_scale;
	char num[12], buf[16];
	int i;
	if (limit_seg < 4) limit_seg = 4;
	if (limit_seg > 28) limit_seg = 28;
	if (filled > 29) filled = 29;

	draw_alert_chrome(fb, pal, C_CORAL, is_nvme ? "NVMe HOT" : "CPU HOT", "FAN MAX", hm, tick);
	snprintf(num, sizeof(num), "%d", main_t);
	int te = big_digits(fb, 8, 21, num, 3, C_WHITE);
	text57(fb, te + 2, 22, "°C", 2, C_CORAL);

	text57(fb, 94, 22, "LIMIT", 1, pal->muted);
	snprintf(buf, sizeof(buf), "%d°C", limit_t);
	text57_right(fb, 154, 22, buf, 1, C_AMBER);
	rect(fb, 94, 33, 60, 1, RGB(42, 24, 30));
	text57(fb, 94, 39, is_nvme ? "CPU" : "NVMe", 1, pal->muted);
	if (other_t >= 0) snprintf(buf, sizeof(buf), "%d°C", other_t); else snprintf(buf, sizeof(buf), "--°C");
	text57_right(fb, 154, 39, buf, 1, other_t >= 0 ? temp_color(other_t) : pal->muted);

	for (i = 0; i < 29; i++) {
		uint16_t col = pal->slot;
		if (i < filled) col = (i >= limit_seg) ? C_CORAL : (i >= warn_seg ? C_AMBER : C_MINT);
		rect(fb, 8 + i * 5, 59, 4, 9, col);
	}
	rect(fb, 8 + limit_seg * 5 - 1, 58, 1, 11, C_WHITE);
}

static void render_diskfull(uint16_t *fb, const struct config *cfg, const struct metrics *m,
                            const char *hm, unsigned tick)
{
	const struct palette *pal = &PALETTES[cfg->palette_idx & 3];
	int ovl = m->disk_alert_is_overlay;
	int pct = ovl ? m->overlay_pct : m->ssd_pct;
	int free_g = ovl ? m->overlay_free_gb : m->ssd_free_gb;
	int total_g = ovl ? m->overlay_total_gb : m->ssd_total_gb;
	const char *lbl = ovl ? "OVERLAY" : (m->ssd_label[0] ? m->ssd_label : "NVMe");
	char num[16], buf[32];

	draw_alert_chrome(fb, pal, C_CORAL, "DISK FULL", NULL, hm, tick);
	draw_ssd_icon(fb, 10, 24, pal->bg, pal->slot, pal->muted);
	snprintf(num, sizeof(num), "%d", pct);
	int pe = big_digits(fb, 48, 24, num, 2, C_WHITE);
	text57(fb, pe + 1, 26, "%", 2, C_CORAL);
	text57(fb, 106, 26, lbl, 1, C_AMBER);
	snprintf(buf, sizeof(buf), "%dG FREE", free_g);
	text57(fb, 106, 37, buf, 1, pal->muted);

	rect(fb, 6, 53, 148, 17, C_BANNER_BG);
	snprintf(buf, sizeof(buf), "%s DATA", lbl);
	text57(fb, 11, 58, buf, 1, C_CORAL);
	snprintf(buf, sizeof(buf), "%d/%dG", total_g >= free_g ? total_g - free_g : 0, total_g);
	text57_right(fb, 149, 58, buf, 1, C_WHITE);
}

static void render_svcdown(uint16_t *fb, const struct config *cfg, const struct metrics *m,
                           const char *hm, unsigned tick)
{
	const struct palette *pal = &PALETTES[cfg->palette_idx & 3];
	const char *svc = m->failed_svc[0] ? m->failed_svc : "OPENCLASH";
	char name[14], tmr[16];
	int scale, i;
	unsigned ds = m->svc_down_sec > 0 ? (unsigned)m->svc_down_sec : 0u;
	snprintf(name, sizeof(name), "%.11s", svc);
	for (i = 0; name[i]; i++) name[i] = (char)toupper((unsigned char)name[i]);
	snprintf(tmr, sizeof(tmr), "%02u:%02u", (ds / 60u) % 100u, ds % 60u);

	draw_alert_chrome(fb, pal, C_CORAL, "SVC DOWN", NULL, hm, tick);
	round_card(fb, 10, 23, 26, 24, RGB(36, 12, 18), C_CORAL);
	rect(fb, 22, 27, 2, 9, C_AMBER);
	rect(fb, 22, 39, 2, 2, C_AMBER);
	scale = (text57_width(name, 2) <= 112) ? 2 : 1;
	text57(fb, 44, scale == 2 ? 28 : 31, name, scale, C_WHITE);
	rect(fb, 6, 53, 148, 17, C_BANNER_BG);
	text57(fb, 11, 58, "SERVICE STOPPED", 1, C_CORAL);
	text57_right(fb, 149, 58, tmr, 1, C_WHITE);
}

static void render_reboot_splash(uint16_t *fb, int is_upgrade)
{
	if (is_upgrade) {
		rect(fb, 0, 0, WIDTH, HEIGHT, RGB(14, 12, 18));
		hazard_bar(fb, 0, 0, WIDTH, 3, C_AMBER, RGB(40, 28, 12), 0);
		text57_center(fb, 80, 18, "UPDATING", 2, C_AMBER);
		rect(fb, 24, 40, 112, 1, RGB(64, 48, 26));
		text57_center(fb, 80, 48, "DO NOT POWER OFF", 1, C_WHITE);
		text57_center(fb, 80, 62, "FINE3399 OTA", 1, RGB(144, 166, 182));
	} else {
		rect(fb, 0, 0, WIDTH, HEIGHT, RGB(7, 12, 24));
		draw_penguin(fb, 75, 16, 0);
		text57_center(fb, 80, 36, "REBOOTING...", 1, C_WHITE);
		text57_center(fb, 80, 50, "FINE3399", 1, RGB(144, 166, 182));
		rect(fb, 40, 64, 80, 2, RGB(28, 44, 72));
		rect(fb, 60, 64, 40, 2, C_ICE);
	}
}

/* =========================================================================
 * Animations, Transitions & Dirty-Row Framebuffer Flush
 * ========================================================================= */

static unsigned ease_out_cubic_255(unsigned step, unsigned total)
{
	if (step == 0 || total == 0) return 0;
	if (step >= total) return 255;
	uint64_t inv = (uint64_t)(total - step);
	uint64_t denom = (uint64_t)total * total * total;
	uint64_t num = 255ULL * inv * inv * inv;
	return (unsigned)(255ULL - (num + denom / 2) / denom);
}

/* Write only the contiguous changed row span so fbtft_deferred_io dirties minimal 4 KB pages. */
static void fb_flush_dirty(uint16_t *restrict hw_fb, uint16_t *restrict cur_buf,
                           const uint16_t *restrict next_buf)
{
	int r, first = -1, last = -1;
	for (r = 0; r < HEIGHT; r++) {
		size_t off = (size_t)r * WIDTH;
		if (memcmp(cur_buf + off, next_buf + off, WIDTH * sizeof(uint16_t)) != 0) {
			if (first < 0) first = r;
			last = r;
		}
	}
	if (first < 0) return;
	size_t start_px = (size_t)first * WIDTH;
	size_t bytes = (size_t)(last - first + 1) * WIDTH * sizeof(uint16_t);
	memcpy(hw_fb + start_px, next_buf + start_px, bytes);
	memcpy(cur_buf + start_px, next_buf + start_px, bytes);
}

static void sleep_ms_raw(int ms)
{
	struct timespec ts = { .tv_sec = ms / 1000, .tv_nsec = (long)(ms % 1000) * 1000000L };
	nanosleep(&ts, NULL);
}

static void wait_interruptible_ms(int ms, const sigset_t *unblocked_mask)
{
	if (g_stop || g_reload || g_cmd_sig)
		return;
	struct timespec ts = { .tv_sec = ms / 1000, .tv_nsec = (long)(ms % 1000) * 1000000L };
	pselect(0, NULL, NULL, NULL, &ts, unblocked_mask);
}

static void play_boot_animation(uint16_t *restrict hw_fb, uint16_t *restrict scratch, enum boot_anim mode)
{
	unsigned step, total;
	if (mode == BOOT_NONE) return;
	if (mode == BOOT_ROOM_FADE) {
		total = 36;
		for (step = 0; step <= total && !g_stop; step++) {
			unsigned e = ease_out_cubic_255(step, total);
			rect(scratch, 0, 0, WIDTH, HEIGHT, 0);
			draw_sprite(scratch, &SPRITE_HARUKA_ROOM, 0, 0, e);
			if (step < total) {
				apply_corner_vignette(scratch);
				text57(scratch, 9, 57, "STARTING...", 1, C_SHADOW);
				text57(scratch, 8, 56, "STARTING...", 1, RGB(216, 232, 248));
				rect(scratch, 8, 68, 54, 2, RGB(24, 38, 48));
				rect(scratch, 8, 68, (int)((54u * e) / 255u), 2, C_MINT);
			}
			memcpy(hw_fb, scratch, FRAME_BYTES);
			sleep_ms_raw(35);
		}
	} else {
		total = 52;
		for (step = 0; step <= total && !g_stop; step++) {
			unsigned e = ease_out_cubic_255(step, total);
			int y, fill_w = (int)((120u * e) / 255u);
			for (y = 0; y < HEIGHT; y++) {
				int k = (y * 255) / (HEIGHT - 1);
				rect(scratch, 0, y, WIDTH, 1, RGB(7 + (k * 8) / 255, 12 + (k * 12) / 255, 26 + (k * 20) / 255));
			}
			text57_center(scratch, 80, 14, "FINE3399", 2, C_WHITE);
			text57_center(scratch, 80, 32, "iStoreOS 25.12", 1, RGB(144, 166, 182));
			rect(scratch, 20, 58, 120, 4, RGB(24, 38, 66));
			rect(scratch, 20, 58, fill_w, 4, C_ICE);
			draw_penguin(scratch, 20 + fill_w - 6, 46, (int)((step / 3u) & 1u));
			text57_center(scratch, 80, 67, "STARTING...", 1, RGB(120, 148, 186));
			memcpy(hw_fb, scratch, FRAME_BYTES);
			sleep_ms_raw(35);
		}
	}
}

static void play_transition(uint16_t *restrict hw_fb, uint16_t *restrict scratch,
                            const uint16_t *restrict from, const uint16_t *restrict to,
                            enum trans_style style, int ms)
{
	unsigned steps, s;
	if (style == TRANS_NONE || ms <= 0) { memcpy(hw_fb, to, FRAME_BYTES); return; }
	steps = (unsigned)(ms / 33);
	if (steps < 4) steps = 4;
	if (steps > 32) steps = 32;
	for (s = 1; s <= steps && !g_stop && !g_cmd_sig; s++) {
		unsigned e = ease_out_cubic_255(s, steps);
		if (style == TRANS_FADE) {
			for (int i = 0; i < PIXELS; i++)
				scratch[i] = blend_rgb565(from[i], to[i], e);
		} else {
			int shift = (int)((WIDTH * e + 127u) / 255u);
			for (int y = 0; y < HEIGHT; y++) {
				const uint16_t *rf = from + y * WIDTH;
				const uint16_t *rt = to + y * WIDTH;
				uint16_t *dst = scratch + y * WIDTH;
				if (shift < WIDTH) memcpy(dst, rf + shift, (size_t)(WIDTH - shift) * sizeof(uint16_t));
				if (shift > 0) memcpy(dst + (WIDTH - shift), rt, (size_t)shift * sizeof(uint16_t));
			}
		}
		memcpy(hw_fb, scratch, FRAME_BYTES);
		wait_interruptible_ms(33, &g_unblocked_mask);
	}
	if (g_cmd_sig && !g_stop)
		memcpy(hw_fb, to, FRAME_BYTES);
}

/* =========================================================================
 * Runtime State, Commands & Status JSON
 * ========================================================================= */

static int in_sleep_window(int cur, int start, int end)
{
	if (start == end) return 0;
	return (start < end) ? (cur >= start && cur < end) : (cur >= start || cur < end);
}

static const char *page_name(enum page_id p)
{
	static const char *const names[] = {
		"idle", "transfer", "hardware", "network", "wandown", "hot", "diskfull", "svcdown"
	};
	_Static_assert(ARRAY_SIZE(names) == PAGE_COUNT, "page_name table must match enum page_id");
	return (unsigned)p < PAGE_COUNT ? names[p] : "idle";
}

static void process_cmd_file(struct runtime_state *rt, double now)
{
	char buf[128], cmd[32] = "", arg[32] = "";
	int val = 15;
	if (read_file_buf(CMD_PATH, buf, sizeof(buf)) <= 0) return;
	if (sscanf(buf, "%31s %31s %d", cmd, arg, &val) >= 1) {
		if (!strcmp(cmd, "preview")) {
			if (val < 3) val = 3;
			if (val > 120) val = 120;
			rt->override_nvme_hot = 0;
			rt->override_no_cable = 0;
			if (!strcmp(arg, "auto")) { rt->override_page = -1; rt->override_until = 0; }
			else if (!strcmp(arg, "idle")) { rt->override_page = PAGE_IDLE; rt->override_until = now + val; }
			else if (!strcmp(arg, "transfer")) { rt->override_page = PAGE_TRANSFER; rt->override_until = now + val; }
			else if (!strcmp(arg, "hardware")) { rt->override_page = PAGE_HARDWARE; rt->override_until = now + val; }
			else if (!strcmp(arg, "network")) { rt->override_page = PAGE_NETWORK; rt->override_until = now + val; }
			else if (!strcmp(arg, "wandown")) { rt->override_page = PAGE_WANDOWN; rt->override_until = now + val; }
			else if (!strcmp(arg, "nocable")) { rt->override_page = PAGE_WANDOWN; rt->override_no_cable = 1; rt->override_until = now + val; }
			else if (!strcmp(arg, "hot")) { rt->override_page = PAGE_HOT; rt->override_until = now + val; }
			else if (!strcmp(arg, "nvmehot")) { rt->override_page = PAGE_HOT; rt->override_nvme_hot = 1; rt->override_until = now + val; }
			else if (!strcmp(arg, "diskfull")) { rt->override_page = PAGE_DISKFULL; rt->override_until = now + val; }
			else if (!strcmp(arg, "svcdown")) { rt->override_page = PAGE_SVCDOWN; rt->override_until = now + val; }
		} else if (!strcmp(cmd, "backlight")) {
			if (!strcmp(arg, "off") || !strcmp(arg, "0")) rt->manual_backlight = 0;
			else if (!strcmp(arg, "on") || !strcmp(arg, "1")) rt->manual_backlight = 1;
			else if (!strcmp(arg, "level")) {
				if (rt->manual_backlight == 0) rt->manual_backlight = -1;
				rt->manual_bright_val = val < 1 ? 1 : (val > 10 ? 10 : val);
			} else {
				rt->manual_backlight = -1;
				rt->manual_bright_val = -1;
			}
		} else if (!strcmp(cmd, "reload_bg")) {
			g_idle_bg_theme = -1;
			g_custom_bg_mtime = 0;
		}
	}
	unlink(CMD_PATH);
}

static void write_status_json(const struct config *cfg, const struct metrics *m,
                              const struct runtime_state *rt, double now)
{
	FILE *f = fopen(STATUS_TMP_PATH, "w");
	int ov_left = (rt->override_page >= 0 && rt->override_until > now) ? (int)(rt->override_until - now + 0.5) : 0;
	const char *alert = "";
	if (!f) return;
	if (m->cpu_hot_latched) alert = "cpu_hot";
	else if (m->nvme_hot_latched) alert = "nvme_hot";
	else if (!m->link_up || !m->wan_up) alert = "wandown";
	else if (m->disk_full_latched) alert = "diskfull";
	else if (m->failed_svc[0]) alert = "svcdown";

	fprintf(f,
		"{\"pid\":%ld,\"page\":\"%s\",\"override\":\"%s\",\"override_left\":%d,"
		"\"sleeping\":%s,\"backlight_level\":%d,\"pwm_dimming\":%s,"
		"\"cpu_temp\":%d,\"gpu_temp\":%d,\"nvme_temp\":%d,"
		"\"fan_cur\":%d,\"fan_max\":%d,\"fan_label\":\"%s\","
		"\"cpu_pct\":%d,\"ram_pct\":%d,\"ssd_pct\":%d,\"ssd_free_gb\":%d,\"ssd_total_gb\":%d,"
		"\"overlay_pct\":%d,\"rx_mbps\":%.2f,\"tx_mbps\":%.2f,"
		"\"today_rx_gb\":%.2f,\"today_tx_gb\":%.2f,\"wan_iface\":\"%s\",\"wan_ip\":\"%s\","
		"\"link_up\":%s,\"wan_up\":%s,\"outage_sec\":%d,\"uptime_sec\":%ld,"
		"\"failed_svc\":\"%s\",\"alert\":\"%s\",\"custom_bg\":%s}\n",
		(long)getpid(),
		page_name(rt->current_page),
		rt->override_page >= 0 ? page_name((enum page_id)rt->override_page) : "", ov_left,
		rt->sleeping ? "true" : "false",
		rt->current_bl_level < 0 ? cfg->brightness : rt->current_bl_level,
		backlight_has_pwm() ? "true" : "false",
		m->cpu_temp, m->gpu_temp, m->nvme_temp,
		m->fan_cur, m->fan_max, fan_label(m),
		m->cpu_pct, m->ram_pct, m->ssd_pct, m->ssd_free_gb, m->ssd_total_gb,
		m->overlay_pct, m->rx_rate / 1048576.0, m->tx_rate / 1048576.0,
		(double)m->today_rx / 1073741824.0, (double)m->today_tx / 1073741824.0,
		m->wan_iface, m->wan_ip, m->link_up ? "true" : "false", m->wan_up ? "true" : "false",
		m->outage_sec, m->uptime_sec, m->failed_svc, alert,
		access(CUSTOM_BG_PATH, R_OK) == 0 ? "true" : "false");
	fclose(f);
	rename(STATUS_TMP_PATH, STATUS_JSON_PATH);
}

static void render_page(uint16_t *buf, enum page_id p, const struct config *cfg,
                        const struct metrics *m, const struct runtime_state *rt,
                        const char *hm, const char *md)
{
	switch (p) {
	case PAGE_IDLE:     render_idle(buf, cfg, m, hm, md, rt->tick); break;
	case PAGE_TRANSFER: render_transfer(buf, cfg, m, hm); break;
	case PAGE_HARDWARE: render_hardware(buf, cfg, m, hm); break;
	case PAGE_NETWORK:  render_network(buf, cfg, m, hm, md); break;
	case PAGE_WANDOWN:  render_wandown(buf, cfg, m, hm, rt->tick, rt->override_no_cable); break;
	case PAGE_HOT:      render_hot(buf, cfg, m, hm, rt->tick, rt->override_page == PAGE_HOT ? rt->override_nvme_hot : m->hot_is_nvme); break;
	case PAGE_DISKFULL: render_diskfull(buf, cfg, m, hm, rt->tick); break;
	case PAGE_SVCDOWN:  render_svcdown(buf, cfg, m, hm, rt->tick); break;
	case PAGE_COUNT:    break;
	}
}

static int find_next_enabled_page(const struct config *cfg, int start_idx, int skip_idle_transfer)
{
	int k;
	for (k = 0; k < cfg->page_count; k++) {
		int idx = (start_idx + k) % cfg->page_count;
		const struct page_cfg *pg = &cfg->pages[idx];
		if (!pg->enabled) continue;
		if (skip_idle_transfer && (pg->id == PAGE_IDLE || pg->id == PAGE_TRANSFER)) continue;
		return idx;
	}
	return -1;
}

static void load_daily_stats(struct metrics *m, const char *today)
{
	FILE *f = fopen(STATS_PATH, "r");
	char day[16] = "";
	unsigned long long rx = 0, tx = 0;
	snprintf(m->stats_day, sizeof(m->stats_day), "%s", today);
	if (f) {
		if (fscanf(f, "%15s %llu %llu", day, &rx, &tx) == 3 && !strcmp(day, today)) {
			m->today_rx = rx; m->today_tx = tx;
		}
		fclose(f);
	}
}

static void save_daily_stats(const struct metrics *m)
{
	FILE *f = fopen(STATS_PATH ".tmp", "w");
	if (!f) return;
	fprintf(f, "%s %llu %llu\n", m->stats_day, (unsigned long long)m->today_rx, (unsigned long long)m->today_tx);
	fclose(f);
	rename(STATS_PATH ".tmp", STATS_PATH);
}

#ifdef FINE3399_LCD_HOST_TEST
/* Host self-test helper: excluded from target router binary */
static int dump_all_frames(const char *out_dir)
{
	struct config cfg;
	struct metrics m;
	struct runtime_state rt;
	uint16_t buf[PIXELS];
	static const double srx[20] = {18,24,34,42,38,28,22,48,66,76,80,68,52,40,60,72,82,88,92,86};
	static const double stx[20] = {4,5,8,15,9,6,7,5,4,8,12,14,10,7,6,5,11,18,12,13};
	int i;

	init_vignette_lut();
	init_default_config(&cfg);
	memset(&m, 0, sizeof(m));
	memset(&rt, 0, sizeof(rt));
	snprintf(m.wan_iface, sizeof(m.wan_iface), "pppoe-wan");
	snprintf(m.wan_ip, sizeof(m.wan_ip), "218.1.179.193");
	snprintf(m.lan_ip, sizeof(m.lan_ip), "192.168.100.1");
	m.link_up = 1; m.wan_up = 1; m.outage_sec = 18;
	m.rx_rate = 86.4 * 1048576.0; m.tx_rate = 12.8 * 1048576.0;
	for (i = 0; i < HIST_LEN; i++) {
		m.hist_rx[i] = (uint64_t)(srx[(i * 20) / HIST_LEN] * 1048576.0);
		m.hist_tx[i] = (uint64_t)(stx[(i * 20) / HIST_LEN] * 1048576.0);
	}
	m.today_rx = (uint64_t)(42.6 * 1073741824.0); m.today_tx = (uint64_t)(6.8 * 1073741824.0);
	m.cpu_pct = 12; m.ram_pct = 31; m.ssd_pct = 3; m.ssd_free_gb = 432; m.ssd_total_gb = 468;
	snprintf(m.ssd_label, sizeof(m.ssd_label), "NVMe");
	m.cpu_temp = 41; m.gpu_temp = 40; m.nvme_temp = 51; m.fan_cur = 0; m.fan_max = 5;
	m.uptime_sec = 12 * 86400 + 4 * 3600 + 18 * 60; m.active_conns = 1248;
	snprintf(m.failed_svc, sizeof(m.failed_svc), "openclash"); m.svc_down_sec = 72;

	const struct { const char *name; int kind; } jobs[] = {
		{"01_idle_room.rgb565", 0}, {"02_idle_desk.rgb565", 1}, {"03_idle_min.rgb565", 2},
		{"04_transfer_mint.rgb565", 3}, {"05_transfer_ice.rgb565", 4}, {"06_transfer_amber.rgb565", 5},
		{"07_hardware.rgb565", 6}, {"08_network.rgb565", 7},
		{"09_wandown_pppoe.rgb565", 8}, {"10_wandown_cable.rgb565", 9},
		{"11_hot_cpu.rgb565", 10}, {"12_hot_nvme.rgb565", 11},
		{"13_diskfull.rgb565", 12}, {"14_svcdown.rgb565", 13}, {"15_reboot.rgb565", 14},
	};
	for (i = 0; i < (int)ARRAY_SIZE(jobs); i++) {
		char path[512];
		snprintf(path, sizeof(path), "%s/%s", out_dir, jobs[i].name);
		cfg.palette_idx = 1; cfg.idle_theme = IDLE_ROOM;
		switch (jobs[i].kind) {
		case 0: render_idle(buf, &cfg, &m, "21:48", "12-26", 0); break;
		case 1: cfg.idle_theme = IDLE_DESK; render_idle(buf, &cfg, &m, "21:48", "12-26", 0); break;
		case 2: cfg.idle_theme = IDLE_MINIMAL; render_idle(buf, &cfg, &m, "21:48", "12-26", 0); break;
		case 3: cfg.palette_idx = 0; render_transfer(buf, &cfg, &m, "21:48"); break;
		case 4: cfg.palette_idx = 1; render_transfer(buf, &cfg, &m, "21:48"); break;
		case 5: cfg.palette_idx = 2; render_transfer(buf, &cfg, &m, "21:48"); break;
		case 6: m.cpu_temp = 75; m.nvme_temp = 68; render_hardware(buf, &cfg, &m, "21:48"); m.cpu_temp = 41; m.nvme_temp = 51; break;
		case 7: render_network(buf, &cfg, &m, "21:48", "12-26"); break;
		case 8: render_wandown(buf, &cfg, &m, "21:48", 0, 0); break;
		case 9: render_wandown(buf, &cfg, &m, "21:48", 0, 1); break;
		case 10: m.cpu_temp = 85; m.nvme_temp = 72; render_hot(buf, &cfg, &m, "21:48", 0, 0); m.cpu_temp = 41; m.nvme_temp = 51; break;
		case 11: m.cpu_temp = 46; m.nvme_temp = 74; render_hot(buf, &cfg, &m, "21:48", 0, 1); m.cpu_temp = 41; m.nvme_temp = 51; break;
		case 12: m.ssd_pct = 94; m.ssd_free_gb = 28; render_diskfull(buf, &cfg, &m, "21:48", 0); m.ssd_pct = 3; m.ssd_free_gb = 432; break;
		case 13: render_svcdown(buf, &cfg, &m, "21:48", 0); break;
		default: render_reboot_splash(buf, 0); break;
		}
		FILE *f = fopen(path, "wb");
		if (!f) return 1;
		fwrite(buf, 1, FRAME_BYTES, f);
		fclose(f);
	}
	return 0;
}
#endif

int main(int argc, char **argv)
{
	struct config cfg;
	struct metrics m;
	struct runtime_state rt;
	uint16_t *hw_fb = NULL, *cur_buf = NULL, *next_buf = NULL, *scratch = NULL;
	uint64_t old_rx = 0, old_tx = 0, old_cpu_tot = 0, old_cpu_idle = 0;
	double prev_ts, last_stats = 0, last_json = 0;
	int fb_fd = -1;

#ifdef FINE3399_LCD_HOST_TEST
	if (argc == 3 && strcmp(argv[1], "--dump-all") == 0)
		return dump_all_frames(argv[2]);
#endif

	init_vignette_lut();
	load_uci_config(&cfg, UCI_CONFIG_PATH);

	if (argc == 3 && strcmp(argv[1], "--splash") == 0) {
		if (!cfg.fb_path) return 1;
		fb_fd = open(cfg.fb_path, O_RDWR | O_CLOEXEC);
		if (fb_fd < 0) return 1;
		hw_fb = mmap(NULL, FRAME_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fb_fd, 0);
		if (hw_fb == MAP_FAILED) { close(fb_fd); return 1; }
		uint16_t buf[PIXELS];
		memset(&rt, 0, sizeof(rt));
		rt.current_bl_level = -1;
		set_backlight_level(&rt, cfg.brightness);
		render_reboot_splash(buf, strcmp(argv[2], "upgrade") == 0);
		memcpy(hw_fb, buf, FRAME_BYTES);
		munmap(hw_fb, FRAME_BYTES);
		close(fb_fd);
		return 0;
	}

	if (!cfg.fb_path) { fprintf(stderr, "FINE3399_LCD_FB is not set\n"); return 1; }

	{
		struct sigaction sa = { .sa_flags = 0 };
		sigemptyset(&sa.sa_mask);
		sa.sa_handler = on_term; sigaction(SIGTERM, &sa, NULL); sigaction(SIGINT, &sa, NULL);
		sa.sa_handler = on_hup;  sigaction(SIGHUP, &sa, NULL);
		sa.sa_handler = on_usr1; sigaction(SIGUSR1, &sa, NULL);
	}

	mkdir(RUN_DIR, 0755);
	fb_fd = open(cfg.fb_path, O_RDWR | O_CLOEXEC);
	if (fb_fd < 0) { perror("open fb"); return 1; }
	hw_fb = mmap(NULL, FRAME_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fb_fd, 0);
	if (hw_fb == MAP_FAILED) { perror("mmap fb"); close(fb_fd); return 1; }

	cur_buf = calloc(PIXELS, sizeof(uint16_t));
	next_buf = calloc(PIXELS, sizeof(uint16_t));
	scratch = calloc(PIXELS, sizeof(uint16_t));
	if (!cur_buf || !next_buf || !scratch) return 1;

	memset(&m, 0, sizeof(m));
	memset(&rt, 0, sizeof(rt));
	rt.override_page = -1;
	rt.manual_backlight = -1;
	rt.manual_bright_val = -1;
	rt.current_bl_level = -1;
	rt.current_page = PAGE_IDLE;
	rt.peek_idx = -1;

	set_backlight_level(&rt, cfg.brightness);

	if (access(BOOTED_MARKER, F_OK) != 0) {
		play_boot_animation(hw_fb, scratch, cfg.boot_anim);
		int mfd = open(BOOTED_MARKER, O_CREAT | O_WRONLY | O_CLOEXEC, 0644);
		if (mfd >= 0) close(mfd);
	}

	char hm[8], md[8], ymd[16];
	int cur_min = 0;
	get_time_strings(hm, md, ymd, &cur_min);
	load_daily_stats(&m, ymd);

	detect_wan_iface(&cfg, m.wan_iface);
	detect_phy_iface(&cfg, m.wan_iface, m.phy_iface);
	old_rx = read_net_bytes(m.wan_iface, "rx");
	old_tx = read_net_bytes(m.wan_iface, "tx");
	read_cpu_ticks(&old_cpu_tot, &old_cpu_idle);
	prev_ts = monotonic_sec();
	rt.next_peek_ts = prev_ts + (cfg.hw_interval_s > 0 ? cfg.hw_interval_s : 86400);

	read_thermal_and_fan(&m);
	render_page(cur_buf, PAGE_IDLE, &cfg, &m, &rt, hm, md);
	memcpy(hw_fb, cur_buf, FRAME_BYTES);

	/* Block handled signals outside pselect() so wakeups are 1 Hz and race-free (<1 ms latency). */
	sigset_t block_mask;
	sigemptyset(&block_mask);
	sigaddset(&block_mask, SIGTERM);
	sigaddset(&block_mask, SIGINT);
	sigaddset(&block_mask, SIGHUP);
	sigaddset(&block_mask, SIGUSR1);
	sigprocmask(SIG_BLOCK, &block_mask, &g_unblocked_mask);

	int next_sleep_ms = 1000;
	while (!g_stop) {
		wait_interruptible_ms(next_sleep_ms, &g_unblocked_mask);
		if (g_stop) break;
		next_sleep_ms = 1000;

		if (g_reload) {
			char new_wan[IFNAMSIZ];
			g_reload = 0;
			load_uci_config(&cfg, UCI_CONFIG_PATH);
			rt.manual_bright_val = -1;
			rt.peek_idx = -1;
			rt.next_peek_ts = monotonic_sec() + (cfg.hw_interval_s > 0 ? cfg.hw_interval_s : 86400);
			g_idle_bg_theme = -1;
			detect_wan_iface(&cfg, new_wan);
			if (strcmp(new_wan, m.wan_iface) != 0) {
				snprintf(m.wan_iface, sizeof(m.wan_iface), "%s", new_wan);
				old_rx = read_net_bytes(m.wan_iface, "rx");
				old_tx = read_net_bytes(m.wan_iface, "tx");
			}
			detect_phy_iface(&cfg, m.wan_iface, m.phy_iface);
			read_storage_metrics(&cfg, &m);
			memset(m.svc_miss, 0, sizeof(m.svc_miss));
			m.failed_svc[0] = '\0';
			m.svc_down_sec = 0;
		}
		if (g_cmd_sig) {
			g_cmd_sig = 0;
			process_cmd_file(&rt, monotonic_sec());
		}

		double now = monotonic_sec();
		double elapsed = now - prev_ts;
		if (elapsed < 0.05) elapsed = 0.05;
		process_cmd_file(&rt, now);

		get_time_strings(hm, md, ymd, &cur_min);
		if (strcmp(m.stats_day, ymd) != 0) {
			snprintf(m.stats_day, sizeof(m.stats_day), "%s", ymd);
			m.today_rx = 0; m.today_tx = 0;
			save_daily_stats(&m);
		}

		/* Deep-sleep fast path when screen is blanked and alert wake is disabled. */
		bool dark_no_wake = (rt.manual_backlight == 0) ||
		                    (rt.manual_backlight < 0 && rt.override_page < 0 &&
		                     cfg.sleep_enabled && cfg.sleep_brightness == 0 && !cfg.sleep_wake_alert &&
		                     in_sleep_window(cur_min, cfg.sleep_start_min, cfg.sleep_end_min));
		if (dark_no_wake) {
			rt.sleeping = 1;
			if (rt.current_bl_level != 0) {
				memset(hw_fb, 0, FRAME_BYTES);
				memset(cur_buf, 0, FRAME_BYTES);
				set_backlight_level(&rt, 0);
				write_status_json(&cfg, &m, &rt, now);
				last_json = now;
			} else if (now - last_json >= 5.0) {
				write_status_json(&cfg, &m, &rt, now);
				last_json = now;
			}
			prev_ts = now;
			next_sleep_ms = 5000;
			rt.tick++;
			continue;
		}

		if ((rt.tick % 5) == 0 || !m.wan_up || !m.link_up) {
			char cur_wan[IFNAMSIZ];
			detect_wan_iface(&cfg, cur_wan);
			if (strcmp(cur_wan, m.wan_iface) != 0) {
				snprintf(m.wan_iface, sizeof(m.wan_iface), "%s", cur_wan);
				detect_phy_iface(&cfg, m.wan_iface, m.phy_iface);
				old_rx = read_net_bytes(m.wan_iface, "rx");
				old_tx = read_net_bytes(m.wan_iface, "tx");
			}
		}
		uint64_t rx = read_net_bytes(m.wan_iface, "rx");
		uint64_t tx = read_net_bytes(m.wan_iface, "tx");
		/* Unsigned wrap/reset guard on PPPoE reconnect */
		uint64_t drx = (rx >= old_rx) ? (rx - old_rx) : 0;
		uint64_t dtx = (tx >= old_tx) ? (tx - old_tx) : 0;
		m.rx_rate = (elapsed > 0 && rx >= old_rx) ? (double)(rx - old_rx) / elapsed : 0.0;
		m.tx_rate = (elapsed > 0 && tx >= old_tx) ? (double)(tx - old_tx) / elapsed : 0.0;
		m.today_rx += drx; m.today_tx += dtx;
		m.hist_rx[m.hist_pos] = (uint64_t)(m.rx_rate + 0.5);
		m.hist_tx[m.hist_pos] = (uint64_t)(m.tx_rate + 0.5);
		m.hist_pos = (m.hist_pos + 1) % HIST_LEN;
		old_rx = rx; old_tx = tx;

		uint64_t cpu_tot = 0, cpu_idle = 0;
		read_cpu_ticks(&cpu_tot, &cpu_idle);
		uint64_t dtot = (cpu_tot >= old_cpu_tot) ? (cpu_tot - old_cpu_tot) : 0;
		uint64_t didle = (cpu_idle >= old_cpu_idle) ? (cpu_idle - old_cpu_idle) : 0;
		if (didle > dtot) didle = dtot;
		m.cpu_pct = dtot ? (int)((dtot - didle) * 100 / dtot) : 0;
		old_cpu_tot = cpu_tot; old_cpu_idle = cpu_idle;
		prev_ts = now;

		{
			char path[128];
			int val = 0;
			snprintf(path, sizeof(path), "/sys/class/net/%s/carrier", m.phy_iface);
			m.link_up = (read_int_file(path, &val) == 0 && val > 0);
		}
		m.wan_up = read_if_ipv4(m.wan_iface, m.wan_ip) && strcmp(m.wan_iface, "br-lan") != 0;
		if (!m.link_up || !m.wan_up) m.outage_sec += (int)(elapsed + 0.5);
		else m.outage_sec = 0;

		m.ram_pct = read_ram_pct();
		read_thermal_and_fan(&m);

		if ((rt.tick % 5) == 0) {
			char upbuf[64];
			read_storage_metrics(&cfg, &m);
			read_if_ipv4("br-lan", m.lan_ip);
			read_int_file("/proc/sys/net/netfilter/nf_conntrack_count", &m.active_conns);
			if (read_file_buf("/proc/uptime", upbuf, sizeof(upbuf)) > 0)
				m.uptime_sec = (long)strtod(upbuf, NULL);
		} else if (m.uptime_sec > 0) {
			m.uptime_sec += (long)(elapsed + 0.5);
		}
		if (cfg.watch_svc_count > 0) {
			if ((rt.tick % 10) == 0) check_watched_services(&cfg, &m);
		} else {
			m.failed_svc[0] = '\0';
			m.svc_down_sec = 0;
		}
		if (m.failed_svc[0]) m.svc_down_sec += (int)(elapsed + 0.5);

		if (now - last_stats >= 30.0) { save_daily_stats(&m); last_stats = now; }

		/* Hysteresis latches */
		if (m.cpu_temp >= cfg.cpu_hot_limit) m.cpu_hot_latched = 1;
		else if (m.cpu_temp >= 0 && m.cpu_temp <= cfg.cpu_hot_limit - 5) m.cpu_hot_latched = 0;

		if (m.nvme_temp >= cfg.nvme_hot_limit) m.nvme_hot_latched = 1;
		else if (m.nvme_temp >= 0 && m.nvme_temp <= cfg.nvme_hot_limit - 5) m.nvme_hot_latched = 0;

		if (cfg.disk_full_limit > 0) {
			int ssd_hi = (m.ssd_total_gb > 0 && m.ssd_pct >= cfg.disk_full_limit);
			int ovl_hi = (m.overlay_total_gb > 0 && m.overlay_pct >= cfg.disk_full_limit);
			if (ssd_hi || ovl_hi) { m.disk_full_latched = 1; m.disk_alert_is_overlay = (!ssd_hi && ovl_hi); }
			else if (m.ssd_pct <= cfg.disk_full_limit - 3 && m.overlay_pct <= cfg.disk_full_limit - 3) m.disk_full_latched = 0;
		} else {
			m.disk_full_latched = 0;
		}

		if (rt.override_page >= 0 && now >= rt.override_until) {
			rt.override_page = -1; rt.override_nvme_hot = 0; rt.override_no_cable = 0;
		}

		int has_alert = (m.cpu_hot_latched || m.nvme_hot_latched || !m.link_up || !m.wan_up ||
		                 m.disk_full_latched || m.failed_svc[0] != '\0');
		int want_sleep = 0;
		if (rt.manual_backlight == 0) want_sleep = 1;
		else if (rt.manual_backlight == 1 || rt.override_page >= 0) want_sleep = 0;
		else if (cfg.sleep_enabled && in_sleep_window(cur_min, cfg.sleep_start_min, cfg.sleep_end_min))
			want_sleep = (cfg.sleep_wake_alert && has_alert) ? 0 : 1;

		int active_bright = rt.manual_bright_val > 0 ? rt.manual_bright_val : cfg.brightness;
		if (want_sleep) {
			rt.sleeping = 1;
			if (cfg.sleep_brightness == 0 || rt.manual_backlight == 0) {
				if (rt.current_bl_level != 0) {
					memset(hw_fb, 0, FRAME_BYTES);
					memset(cur_buf, 0, FRAME_BYTES);
					set_backlight_level(&rt, 0);
				}
				if (now - last_json >= 2.0) { write_status_json(&cfg, &m, &rt, now); last_json = now; }
				rt.tick++;
				continue;
			}
			set_backlight_level(&rt, cfg.sleep_brightness);
		} else {
			rt.sleeping = 0;
			set_backlight_level(&rt, active_bright);
		}

		/* Target page selection */
		enum page_id target = PAGE_IDLE;
		if (rt.override_page >= 0) {
			target = (enum page_id)rt.override_page;
		} else if (want_sleep) {
			target = PAGE_IDLE;
		} else if (m.cpu_hot_latched || m.nvme_hot_latched) {
			m.hot_is_nvme = (!m.cpu_hot_latched && m.nvme_hot_latched);
			target = PAGE_HOT;
		} else if (!m.link_up || !m.wan_up) {
			target = PAGE_WANDOWN;
		} else if (m.disk_full_latched) {
			target = PAGE_DISKFULL;
		} else if (m.failed_svc[0]) {
			target = PAGE_SVCDOWN;
		} else if (cfg.mode == MODE_FIXED) {
			target = cfg.fixed_page;
		} else if (cfg.mode == MODE_CYCLE) {
			if (rt.peek_idx < 0 || now >= rt.stage_end_ts) {
				int next_i = find_next_enabled_page(&cfg, rt.peek_idx < 0 ? 0 : rt.peek_idx + 1, 0);
				rt.peek_idx = next_i >= 0 ? next_i : 0;
				rt.stage_end_ts = now + cfg.pages[rt.peek_idx].duration;
			}
			target = cfg.pages[rt.peek_idx].id;
		} else {
			/* MODE_SMART: Traffic -> Scheduled Peeks (ordered enabled non-idle/transfer pages) -> Idle */
			const struct page_cfg *tx_pg = get_page_cfg(&cfg, PAGE_TRANSFER);
			if (tx_pg->enabled && (m.rx_rate + m.tx_rate) >= (double)cfg.active_kb_s * 1024.0)
				rt.last_active_ts = now;
			if (tx_pg->enabled && rt.last_active_ts > 0 && (now - rt.last_active_ts) < (double)cfg.idle_delay_s) {
				target = PAGE_TRANSFER;
				rt.peek_idx = -1;
			} else if (cfg.hw_interval_s > 0) {
				if (rt.peek_idx < 0 && now >= rt.next_peek_ts) {
					int first = find_next_enabled_page(&cfg, 0, 1);
					if (first >= 0) { rt.peek_idx = first; rt.stage_end_ts = now + cfg.pages[first].duration; }
					else rt.next_peek_ts = now + cfg.hw_interval_s;
				} else if (rt.peek_idx >= 0 && now >= rt.stage_end_ts) {
					/* Advance sequentially through remaining peek pages, then return to Idle */
					int next_i = -1, k;
					for (k = rt.peek_idx + 1; k < cfg.page_count; k++) {
						if (cfg.pages[k].enabled && cfg.pages[k].id != PAGE_IDLE && cfg.pages[k].id != PAGE_TRANSFER) {
							next_i = k; break;
						}
					}
					if (next_i >= 0) { rt.peek_idx = next_i; rt.stage_end_ts = now + cfg.pages[next_i].duration; }
					else { rt.peek_idx = -1; rt.next_peek_ts = now + cfg.hw_interval_s; }
				}
				target = rt.peek_idx >= 0 ? cfg.pages[rt.peek_idx].id : PAGE_IDLE;
			}
		}

		render_page(next_buf, target, &cfg, &m, &rt, hm, md);
		int is_alert = (target >= PAGE_WANDOWN);
		if (target != rt.current_page) {
			play_transition(hw_fb, scratch, cur_buf, next_buf, is_alert ? TRANS_NONE : cfg.trans_style, cfg.trans_ms);
			rt.current_page = target;
			memcpy(cur_buf, next_buf, FRAME_BYTES);
		} else {
			fb_flush_dirty(hw_fb, cur_buf, next_buf);
		}

		if (now - last_json >= 1.5 || rt.override_page >= 0) {
			write_status_json(&cfg, &m, &rt, now);
			last_json = now;
		}
		rt.tick++;
	}

	save_daily_stats(&m);
	if (g_ioctl_fd >= 0) close(g_ioctl_fd);
	free(cur_buf); free(next_buf); free(scratch);
	munmap(hw_fb, FRAME_BYTES);
	close(fb_fd);
	return 0;
}
