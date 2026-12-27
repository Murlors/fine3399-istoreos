# fine3399-istoreos

基于 **`istoreos-25.12`** 原生 `target/linux/rockchip/armv8` 构建的 **Fine3399（SW799 / RK3399 4GB LPDDR4）** 固件仓库。

相比 `armsr + ophub` 二次打包路线，本仓库直接将 Fine3399 移植进 iStoreOS 原生 `rockchip/armv8` 源码树：

- **原生三层分区（首次开机自动吃满剩余空间）**：`p1 (64 MiB ext4 boot)` + `p2 (256 MiB 只读 SquashFS)` + `p3 (ext4 独立可写 overlay)`；首次开机在 `preinit` 阶段自动将 `p3` 扩至磁盘末尾再由 iStoreOS 格式化为 `ext4`，日后 `sysupgrade` 自动跳过 `p3 overlay`，系统配置、自定义脚本与 iStore 后装插件默认完整保留。
- **内核与模块完全同源**：主线 `U-Boot 2025.10` + `Linux 6.12` 内核，集成 Rockchip GMAC 空尾片段 TX 修复与统计计数器，`ST7735S` 屏驱动和代理内核模块全部随内核同源编译，彻底告别 `kmod-*` 版本错配。
- **官方质检锚点锁定**：`upstream.lock.json` 对齐 KoolCenter 官方同芯片 `r4s`（RK3399）正式发布的 `version.latest.v2`、`commit.buildinfo` 与 `feeds.buildinfo`，支持每周自动检测并提 PR。
- **持久 Toolchain 缓存 + 原生 OTA**：预编译工具链持久化在 GitHub Release（不受 `actions/cache` 7 天淘汰限制），并自动生成 `version.latest.v2` / `version.index.v2` 对接 iStoreOS 后台一键在线升级。

## 目录结构

```text
upstream.lock.json          # 锁定的 iStoreOS 25.12 提交与 15 个官方 feeds
board/
  device.mk                 # 向 rockchip/image/armv8.mk 注册 rumu3f_fine3399
  uboot.mk                  # 向 uboot-rockchip/Makefile 精准注册 fine3399-rk3399
  uboot/                    # U-Boot 2025.10 defconfig、DTS 与 0.95V LPDDR4 dtsi
  kernel/                   # Linux 6.12 DTS（ST7735S / BCM43362 / NVMe）、内核配置增量与 patches/（GMAC 修复与计数）
packages/                   # 本地 OpenWrt package feed（仅硬件相关包）
  fine3399-st7735s/         # 原生 KernelPackage：160x80 ST7735S SPI framebuffer 驱动
  fine3399-lcd/             # 原生 C17 像素仪表盘守护进程（内嵌压缩像素画与硬件 PWM0 调光）
  luci-app-fine3399-lcd/    # 原生 OpenWrt 25.12 LuCI 管理页（实时显存预览、自定义底图、槽位与定时）
  fine3399-wifi-nvram/      # BCM43362 SDIO NVRAM 与模块配置
configs/
  fine3399.diffconfig       # 精简配置种子（固定 64M/256M SquashFS 分区、硬件驱动、代理 kmod 与 iStoreOS 基础套件）
files/                      # 极简运行期覆盖（99_fine3399 口序/MAC、p3 扩容、禁用固件 sysfs 回退、首次刷机防覆写基线）
scripts/                    # prepare-source.sh / apply.sh / build-firmware.sh / build-imagebuilder.sh
tools/                      # check_upstream.py / verify_image.py / generate_ota_metadata.py / mkpatch.py
tests/                      # 本地契约与幂等注入测试
.github/workflows/          # ci-test / check-upstream / build-fine3399
```

## 默认网口与服务基线

| 接口 / 服务 | 默认配置 |
| --- | --- |
| `eth0` | 板载 RK3399 GMAC（RTL8211）→ **WAN**（基于 eMMC CID 生成稳定 MAC；集成空尾片段 TX 超时修复与 `ethtool -S eth0` 统计；`/lib/board/init.sh` 硬中断绑 CPU4 大核、`rps=2f`） |
| `eth1` | USB 3.0 RTL8152/RTL8153B → **LAN**（稳定 MAC；动态定位所属 `xhci-hcd` 硬中断绑 CPU5 大核、`rps=1f`） |
| 串口控制台 | `ttyS2`，默认波特率 **`1500000`**（Rockchip / iStoreOS 默认） |
| LuCI / Web | `uhttpd` 监听 80/443（不预装额外反向代理或管理服务，不默认暴露到 WAN） |
| Wi-Fi / 日志与 DNS | BCM43362 默认关闭、国家码 `CN`（启动早期禁用固件 sysfs 回退，消除 15 秒卡顿）；仅首次全新刷机应用基线（4 MiB 内存日志、`filter_aaaa=0`、保留 DNS 重绑定防护并放行 `dns.msftncsi.com`，不覆盖已有配置） |
| 显示输出 | 0.96 寸 ST7735S 小屏默认开启，支持硬件 PWM0 10 级调光、LuCI 实时画面预览与自定义底图（`/etc/fine3399-lcd/` 位于 `p3 overlay`）；同时开启 RK3399 VOP 保留 HDMI 输出能力 |
| 第三方用户态应用 | 代理所需内核模块（`kmod-tun` / `kmod-nft-tproxy` / `kmod-nft-socket`）已内置；`OpenClash`、`ddns-go`、反向代理、内网穿透等按需通过 iStore 商店、`apk` 装进 `p3 overlay` 或跑在 Docker 中，独立更新且 `sysupgrade` 自动保留 |

## 构建方式

### 1. GitHub Actions（推荐）
- 推送或 PR 自动运行 `CI Test`（shell 语法 + 单元测试）。
- 每周一 `Check Upstream iStoreOS Release` 自动检查 KoolCenter 官方 `r4s` 25.12 锚点，有新正式版时自动创建更新 `upstream.lock.json` 的 PR。
- 推荐手动触发 **Build Fine3399 iStoreOS** 并勾选 `publish_release=true` 发版（在 `main` 上直接复用与维护构建缓存，构建与校验全通过后自动发布；也兼容推送 `v*` 标签，但 tag 触发不会写入或覆盖 `main` 缓存），内置多层缓存与极速迭代模式：
  - **永久 Release 缓存（Pre-release）**：`toolchain-cache`（工具链 `staging_dir`）与 `imagebuilder-cache`（独立离线 ImageBuilder，自动仅保留最新 1 份）持久化在 GitHub Release，不受 7 天淘汰影响。
  - **分层 Actions 缓存（自动瘦身）**：`feeds/`、`dl/`、`staging_dir/hostpkg`、`.ccache` 与 `.gocache` 全部独立缓存并仅在 `main` 上按前缀保留最新 1 份（稳定控制在 ~3.3 GiB，不撞 10 GiB 配额），`dl/` 无新增源码时跳过重复上传；并且 `apply.sh` 仅编译 Fine3399 单个 U-Boot 目标。
  - **统一版本与精简发版**：采用北京时间 10 位时间戳（`v25.12.7-YYYYMMDDHH`，Tag、固件包名、系统内 `DISTRIB_REVISION` 与 OTA 索引严格一致）；正式版 Release 仅附固件 `.img.gz` 与 `SHA256SUMS` 并生成中文版本摘要；`ota` Pre-release 通道仅留必需 3 件套（最新固件、`version.latest.v2`、`version.index.v2`）。
  - **四种构建粒度（`build_scope`）**：
    - `full`（默认）：源码全量构建（带快失败板级前置阶段），支持发版并同步刷新 `imagebuilder-cache`；
    - `imagebuilder`（~2 分钟）：复用缓存的独立 ImageBuilder 并自动刷写新版本号，改 `files/` 脚本/默认配置、增删用户态包或单独发版时可直接勾选 `publish_release=true` 极速完成并推 OTA；
    - `board-only`（~7 分钟）：仅编译内核/DTS、TF-A/U-Boot 与 Fine3399 硬件包（跳过非必要清盘）；
    - `defconfig-only`（~1 分钟）：仅校验 `defconfig` 核心选包依赖树。
  - **自动排障日志**：全程启用 `BUILD_LOG=1`，失败自动上传 `failure-logs-*`（含 `logs/` 与 `.config`）。

### 2. 本地 Linux（Ubuntu 24.04 x86_64，非 root 用户）
至少预留 60 GiB 磁盘与 8 GiB（推荐 16 GiB）内存：

```sh
make test
make prepare
make board-only   # 可选：仅快速验证内核/DTS、U-Boot 与硬件包
make build
make verify
```

> macOS 宿主机不能直接原生编译 OpenWrt；如需本地编，请在 OrbStack / Docker / Linux 虚拟机（Ubuntu 24.04 + 大小写敏感卷）中运行。

## 首次刷入与升级说明

- **从旧 `ophub` Btrfs 固件首次切到原生 iStoreOS**：分区表与引导完全不同，**必须先烧录 TF 卡并完成 [硬件验收清单](docs/hardware-smoke-test.md)**，确认无误后再写入 eMMC 并迁移配置（NVMe `ext4` 数据盘无需格式化）。
- **日后同 25.12 系列升级**：直接在 iStoreOS 网页「系统 → 备份与升级」上传 `*-fine3399-squashfs-sysupgrade.img.gz`（勾选保留配置），或直接点击「在线升级（OTA）」，`p3 overlay` 中的系统配置、自定义脚本与商店插件均自动保留。
