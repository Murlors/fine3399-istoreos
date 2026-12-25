# fine3399-istoreos

基于 **`istoreos-25.12`** 原生 `target/linux/rockchip/armv8` 构建的 **Fine3399（SW799 / RK3399 4GB LPDDR4）** 固件仓库。

相比 `armsr + ophub` 二次打包路线，本仓库直接将 Fine3399 移植进 iStoreOS 原生 `rockchip/armv8` 源码树：

- **原生三层分区（首次开机自动吃满剩余空间）**：`p1 (64 MiB ext4 boot)` + `p2 (256 MiB 只读 SquashFS)` + `p3 (ext4 独立可写 overlay)`；首次开机在 `preinit` 阶段自动将 `p3` 扩至磁盘末尾再由 iStoreOS 格式化为 `ext4`，日后 `sysupgrade` 自动跳过 `p3 overlay`，配置、Nginx 站点/证书、自写脚本和 iStore 后装插件默认完整保留。
- **内核与模块完全同源**：主线 `U-Boot 2025.10` + `Linux 6.12` 内核，`ST7735S` 屏驱动和代理内核模块全部随内核同源编译，彻底告别 `kmod-*` 版本错配。
- **官方质检锚点锁定**：`upstream.lock.json` 对齐 KoolCenter 官方同芯片 `r4s`（RK3399）正式发布的 `version.latest.v2`、`commit.buildinfo` 与 `feeds.buildinfo`，支持每周自动检测并提 PR。
- **持久 Toolchain 缓存 + 原生 OTA**：预编译工具链持久化在 GitHub Release（不受 `actions/cache` 7 天淘汰限制），并自动生成 `version.latest.v2` / `version.index.v2` 对接 iStoreOS 后台一键在线升级。

## 目录结构

```text
upstream.lock.json          # 锁定的 iStoreOS 25.12 提交与 15 个官方 feeds
board/
  device.mk                 # 向 rockchip/image/armv8.mk 注册 rumu3f_fine3399
  uboot.mk                  # 向 uboot-rockchip/Makefile 精准注册 fine3399-rk3399
  uboot/                    # U-Boot 2025.10 defconfig、DTS 与 0.95V LPDDR4 dtsi
  kernel/                   # Linux 6.12 DTS（含 ST7735S / BCM43362 / NVMe）与内核选项增量
packages/                   # 本地 OpenWrt package feed（仅硬件相关包）
  fine3399-st7735s/         # 原生 KernelPackage：160x80 ST7735S SPI framebuffer 驱动
  fine3399-lcd/             # 原生 C 状态/动画守护进程 + 默认 RGB565 素材
  fine3399-wifi-nvram/      # BCM43362 SDIO NVRAM 与模块配置
configs/
  fine3399.diffconfig       # 精简配置种子（固定 64M/256M SquashFS 分区、硬件驱动、代理 kmod 与 iStoreOS 基础套件）
files/                      # 极简运行期覆盖（99_fine3399 口序/MAC、p3 首次开机自动扩容等）
scripts/                    # prepare-source.sh / apply.sh / build-firmware.sh
tools/                      # check_upstream.py / verify_image.py / generate_ota_metadata.py / mkpatch.py
tests/                      # 本地契约与幂等注入测试
.github/workflows/          # ci-test / check-upstream / build-fine3399
```

## 默认网口与服务基线

| 接口 / 服务 | 默认配置 |
| --- | --- |
| `eth0` | 板载 RK3399 GMAC（RTL8211）→ **WAN**（基于 eMMC CID 生成稳定 MAC） |
| `eth1` | USB 3.0 RTL8152/RTL8153B → **LAN**（稳定 MAC） |
| 串口控制台 | `ttyS2`，默认波特率 **`1500000`**（Rockchip / iStoreOS 默认） |
| LuCI / Web | `uhttpd` 监听 80/443（不预装额外反向代理或管理服务，不默认暴露到 WAN） |
| 显示输出 | 0.96 寸 ST7735S 小屏默认开启（自定义素材目录 `/etc/fine3399-lcd/` 位于 `p3 overlay`）；同时开启 RK3399 VOP 保留 HDMI 输出能力 |
| 第三方用户态应用 | 代理所需内核模块（`kmod-tun` / `kmod-nft-tproxy` / `kmod-nft-socket`）已内置；`OpenClash`、`ddns-go`、`Nginx` / `Nginx UI`、`FRPS` 等按需通过 iStore 商店、`apk` 装进 `p3 overlay` 或跑在 Docker 中，独立更新且 `sysupgrade` 自动保留 |

## 构建方式

### 1. GitHub Actions（推荐）
- 推送或 PR 自动运行 `CI Test`（shell 语法 + 单元测试）。
- 每周一 `Check Upstream iStoreOS Release` 自动检查 KoolCenter 官方 `r4s` 25.12 锚点，有新正式版时自动创建更新 `upstream.lock.json` 的 PR。
- 手动触发 **Build Fine3399 iStoreOS**（或推送 `v*` 标签）执行构建，内置三层缓存与快速排障机制：
  - **永久 Toolchain 缓存**：`tools/install` + `toolchain/install` 完成后立即上传完整 `staging_dir` 至 `toolchain-cache` Release，不受 7 天缓存淘汰影响；即便后续固件编译失败，工具链也已落盘，重跑无需再耗 30 分钟。
  - **拆分 `dl/` 与 `.ccache` 缓存（失败也保存）**：`make download` 完成后即标记可缓存，`ccache` 限容 2 GiB 并开启压缩，两者在编译失败时同样自动保存。
  - **快失败板级校验 + `board-only` 模式**：默认先编内核/DTS、TF-A/U-Boot 与 Fine3399 三个硬件包（约 6–10 分钟即可暴露板级错误），也可手动选 `build_scope: board-only` 快速迭代；编译失败自动附带 `BUILD_LOG=1` 日志包（`failure-logs-*`）。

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
- **日后同 25.12 系列升级**：直接在 iStoreOS 网页「系统 → 备份与升级」上传 `*-fine3399-squashfs-sysupgrade.img.gz`（勾选保留配置），或直接点击「在线升级（OTA）」，`p3 overlay` 中的配置、Nginx 站点/证书与商店插件均自动保留。
