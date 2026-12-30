# fine3399-istoreos

基于 **`istoreos-25.12`** 原生 `target/linux/rockchip/armv8` 构建的 **Fine3399（SW799 / RK3399 4GB LPDDR4）** 固件。

相比 `armsr + ophub` 二次打包路线，本仓库直接将 Fine3399 移植进 iStoreOS 原生源码树：

- **原生三层分区，升级保留数据**：`64 MiB boot` + `256 MiB 只读 SquashFS` + `ext4 独立 overlay`。首次开机自动扩展 `overlay` 吃满剩余空间；后续 OTA 或网页 `sysupgrade` 升级默认保留系统配置、自定义脚本与 iStore 后装插件。
- **内核与硬件驱动同源**：主线 `U-Boot 2025.10`（搭配 Rockchip 官方 `rk3399_ddr_800MHz_v1.30.bin` LPDDR4 TPL 与开源 TF-A）+ `Linux 6.12`，内置 ST7735S 小屏驱动、双千兆口大核中断优化与常用代理内核模块，无 `kmod-*` 版本错配。
- **对齐官方基线 + 原生 OTA**：锁定 KoolCenter 官方同芯片 `r4s`（RK3399）正式版源码与 feeds，支持后台一键在线升级。

<p align="center">
  <img src="docs/images/lcd-demo.webp" alt="Fine3399 0.96 寸小屏 4 页平滑轮播演示（待机、实时网速、硬件状态、网络摘要）" width="640">
</p>

<table align="center">
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/lcd-idle-desk.webp" alt="书桌夜景待机" width="320"><br>
      <sub>书桌夜景待机（<code>desk</code>）</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/lcd-transfer-amber.webp" alt="Braun Amber 配色" width="320"><br>
      <sub><code>braun_amber</code> 配色</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/lcd-alert-hot.webp" alt="高温告警" width="320"><br>
      <sub>高温告警</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/lcd-alert-wandown.webp" alt="断网告警" width="320"><br>
      <sub>断网告警</sub>
    </td>
  </tr>
</table>

---

## 硬件支持与默认配置

| 项目 | 说明 |
| --- | --- |
| **处理器 / 内存** | RK3399（4×A53 + 2×A72）/ 4 GB LPDDR4（856 MHz，Rockchip 官方 v1.30 TPL） |
| **WAN 口（`eth0`）** | 板载千兆 GMAC（RTL8211），稳定 MAC，硬中断绑 CPU4 大核并开启多核 RPS 分流 |
| **LAN 口（`eth1`）** | USB 3.0 千兆网卡（RTL8152/RTL8153B），稳定 MAC，硬中断绑 CPU5 大核并开启多核 RPS 分流 |
| **0.96 寸小屏** | ST7735S 160×80 默认启用，支持硬件 PWM0 1–10 级调光、LuCI 实时预览与自定义底图 |
| **存储与显示** | 支持板载 eMMC、TF 卡、PCIe NVMe（含 SMART / 温度）及 HDMI 输出 |
| **无线（BCM43362）** | 内置固件与 NVRAM，国家码默认 `CN`，出厂默认关闭无线 AP |
| **默认后台** | **`http://192.168.100.1`**（局域网使用路由器 DNS 时也可用 **`http://fine3399.lan`**），用户名 `root` |
| **常用套件** | 内置 iStore 商店、Docker（默认数据目录 `/overlay/docker/engine`）、BBR 及常用代理内核模块；其他应用可按需通过商店或 Docker 安装 |

---

## 快速上手

### 1. 下载固件

前往 **[Releases 页面](https://github.com/Murlors/fine3399-istoreos/releases)**，下载带有 **`Latest`** 标记的正式版（`v25.12.7-YYYYMMDDHH`）：

- `istoreos-*-fine3399-squashfs-sysupgrade.img.gz`
- `SHA256SUMS`

> 带 `Pre-release` 标记的 `ota` 与 `*-cache` 为 OTA 通道和 CI 缓存，日常刷机请勿下载。

```sh
sha256sum -c SHA256SUMS
```

### 2. 烧录 TF 卡与首次启动

> 从旧版 `ophub` 等非原生固件首次切换时，分区表与引导完全不同，**不能直接在网页上传升级**，请先用 TF 卡启动确认正常后再写入板载 eMMC。

1. **写入 TF 卡**：用 [balenaEtcher](https://etcher.balena.io/) 选择 `.img.gz` 烧录，或在 Linux 下执行：
   ```sh
   zcat istoreos-*-fine3399-squashfs-sysupgrade.img.gz | sudo dd of=/dev/sdX bs=4M status=progress conv=fsync
   ```
2. **接线并上电**：
   - 板载网口（`eth0`）接光猫 / 上级网络（WAN）；
   - USB 3.0 扩展网口（`eth1`）接电脑（LAN）；
   - 插入 TF 卡上电，等待约 1 分钟完成首次开机自动扩容。
3. **进入后台**：打开 **`http://192.168.100.1`**（或 **`http://fine3399.lan`**），以 `root` 登录后按 iStoreOS 向导设置密码和上网方式。

### 3. 写入板载 eMMC（可选）

TF 卡启动确认网口、小屏等基本功能正常后，可将**原始 `.img.gz` 镜像**上传到路由器并写入板载 eMMC（请先通过 `lsblk` 确认 `mmcblk2` 为板载 eMMC 而非当前启动的 TF 卡，切勿直接整卡克隆）：

```sh
lsblk
umount /dev/mmcblk2p* 2>/dev/null || true
zcat istoreos-*-fine3399-squashfs-sysupgrade.img.gz | dd of=/dev/mmcblk2 bs=4M conv=fsync
sync
```

完成后断电、拔出 TF 卡重新上电，即可从板载 eMMC 启动。

### 4. 0.96 寸小屏设置

进入后台 **「系统 → Fine3399 小屏」** 管理：

- **显示模式**：智能切换、自动轮播、固定页面，支持掉线 / 高温 / 磁盘空间不足告警与开关机过渡帧；
- **页面与槽位**：待机、实时网速、硬件状态、网络摘要 4 页，可自定义硬件槽位与网络信息行；
- **外观与底图**：内置 4 套配色（默认 `haruka_ice`），支持网页上传裁剪自定义待机底图（保存在 `/etc/fine3399-lcd/`，升级保留）；
- **亮度与预览**：支持页面顶部实时画面预览、硬件 PWM0 1–10 级调光与夜间定时息屏。

### 5. 日常升级

已在原生 `25.12` 系列运行后，日常升级默认保留配置、后装插件与现有 eMMC 引导区：

- **在线升级**：后台 **「系统 → 在线升级（OTA）」** 一键检测并升级；
- **手动升级**：后台 **「系统 → 备份与升级」** 上传新版 `*-fine3399-squashfs-sysupgrade.img.gz` 并勾选 **保留配置**。

### 6. MaskROM 整盘直刷（救砖 / 全新写入 eMMC）

需要从零重写 eMMC（包括更新 U-Boot 引导区或救砖）时，可直接在 Windows 下通过 RKDevTool 整盘写入：

1. **准备文件与驱动**：
   - 下载并安装 USB 驱动 [DriverAssitant v5.14](https://dl.radxa.com/tools/windows/DriverAssitant_v5.14.zip) 与烧录工具 [RKDevTool v3.37](https://dl.radxa.com/tools/windows/RKDevTool_Release_v3.37.zip)；
   - 准备 `rk3399_loader_v1.30.130.bin`（可在 Release 附件直接下载，或使用 Radxa 提供的 [rk3399_loader_v1.27.126.bin](https://dl.radxa.com/rockpi4/images/loader/rk3399_loader_v1.27.126.bin)）；
   - 将下载的 `*-fine3399-squashfs-sysupgrade.img.gz` **解压得到 `.img`**。
2. **进入 MaskROM 模式**：设备断电并拔出 TF 卡，按住/短接 MaskROM 按键或触点，使用 USB 线连接电脑并上电，直到 RKDevTool 底部提示 **`发现一个 MASKROM 设备`**。
3. **配置并写入**：
   - 第 1 行勾选 **`LoaderToDDR`**，选择 Loader 文件；
   - 第 2 行地址填 **`0x00000000`**，选择解压后的 `.img`；
   - 确认仅勾选以上两行后点击 **执行**，等待写入完成并自动重启即可。

---

## 常见问题

- **`http://fine3399.lan` 打不开**：该域名依赖路由器 `dnsmasq` 局域网解析；若电脑手动设置了外部 DNS 或开启浏览器 DoH，直接访问 `http://192.168.100.1`。
- **串口调试乱码**：调试串口为 `ttyS2`，默认波特率 **`1500000 8N1`**。若旧款 USB-TTL 芯片（如部分 CP2102）不支持该速率，可在启动盘 `p1`（`/boot`）根目录放入 `bootEnv.txt` 覆盖串口参数，或自行编译时修改 `board/uboot/fine3399-rk3399_defconfig` 中的 `CONFIG_BAUDRATE=115200`。

---

## 自行构建

### GitHub Actions（推荐）

Fork 仓库并在 **Settings → Actions → General** 开启读写及 PR 权限即可使用：

- **`Check Upstream iStoreOS Release`**：每周自动检测 KoolCenter 官方 `r4s` 新版本，有更新时自动创建或刷新同步 PR；
- **`Build Fine3399 iStoreOS`**：手动触发构建（前置自动执行 `make test`），支持 `full`（源码全量编译）与 `imagebuilder`（复用缓存 ~2 分钟快速重打包）；默认 `publish_release=true`，校验通过后自动发正式 Release 并更新 OTA 通道（仅验证编译可取消勾选）。

### 本地 Linux 构建

需要 Ubuntu 24.04 x86_64（非 root 用户），建议预留至少 60 GiB 磁盘与 8 GiB（推荐 16 GiB）内存：

```sh
make test
make prepare
make build
make verify
```

> macOS 无法直接原生编译 OpenWrt，请在 OrbStack / Docker / Linux 虚拟机（Ubuntu 24.04 + 大小写敏感卷）中运行。

### 目录结构

```text
upstream.lock.json   # 锁定的 iStoreOS 25.12 提交与 15 个 feeds
board/               # 设备注册、U-Boot 2025.10 与 Linux 6.12 DTS/补丁
packages/            # Fine3399 硬件包（ST7735S 驱动、小屏守护进程、LuCI 管理页、Wi-Fi NVRAM）
configs/             # 固件选包与分区配置种子
files/               # 运行期覆盖（网口顺序/MAC、overlay 自动扩容、首次刷机基线）
scripts/             # 源码准备、板级注入与构建脚本
tools/               # 上游检测、镜像校验与 OTA 元数据脚本
tests/               # 本地单元测试
docs/images/         # README 小屏效果预览图（WebP）
.github/workflows/   # 上游检测与固件构建工作流
```
