# Fine3399 原生 iStoreOS 硬件验收清单

首次从 `ophub` 固件切换到本仓库的原生 `rockchip/armv8` 固件前，**必须先烧录到 TF 卡启动验收**，确认所有关键硬件和 `sysupgrade` 保留机制正常后再写入板载 eMMC。

## 1. 准备与烧录 TF 卡

1. 下载 Actions 产物中的 `istoreos-*-fine3399-squashfs-sysupgrade.img.gz` 与 `SHA256SUMS`，先核对校验和。
2. 准备 Type-C / USB-TTL 串口连接到电脑，波特率设为 **`1500000 8N1`**。
   - 若板载串口芯片在 `1500000` 下出现乱码（例如部分旧款 CP2102），可在 TF 卡 `p1` 分区根目录放入 `bootEnv.txt` 覆盖内核串口参数，或在 `board/uboot/fine3399-rk3399_defconfig` 调整 `CONFIG_BAUDRATE=115200`。
3. 使用 `balenaEtcher` 或 `zcat *.img.gz | sudo dd of=/dev/sdX bs=4M status=progress conv=fsync` 写入 TF 卡。
4. 断电插卡上电（`u-boot,spl-boot-order = "same-as-spl", &sdhci, &sdmmc;` 会优先沿着启动介质加载）。

## 2. 串口与基础启动验收

- [ ] U-Boot 2025.10 正常通过 TPL/SPL（LPDDR4 `vdd_center=0.95V` 初始化不卡死）并引导 Linux `6.12.122+`。
- [ ] `uname -a` 确认内核版本 `>= 6.12.122`，`cat /tmp/sysinfo/board_name` 为 `rockchip,fine3399`。
- [ ] `lsblk` 与 `df -h` 确认：
  - `p1` 为 `64M` `/boot`；
  - `p2` 为 `256M` 只读 SquashFS（`/rom`）；
  - `p3` 已在首次开机自动扩展吃满剩余空间并格式化为 `ext4` 挂载为 `/overlay`。

## 3. 硬件与外设验收

- [ ] **网口顺序与速率**：`eth0`（板载 GMAC）为 WAN，`eth1`（USB RTL8152）为 LAN，双口协商千兆，且 `ip link` 显示的 MAC 来自 eMMC CID、重启不变；`ethtool -S eth0 | grep tx_empty_tail` 可正常显示 `tx_empty_tail_pkts` 与 `tx_empty_tail_frags`。
- [ ] **存储**：`lsblk` 能识别板载 eMMC（`mmcblk2`）和 `nvme0n1p1`（确认 NVMe 现有数据完整可读）。
- [ ] **显示输出**：`lsmod` 含 `fbtft`、`fb_fine3399_st7735s` 与 `rockchipdrm`，ST7735S 小屏正常点亮并支持 PWM0 1–10 级硬件调光，LuCI「系统 → Fine3399 小屏」实时画面预览、15 秒实机预览与保存热重载正常；接显示器时 HDMI 可正常输出。
- [ ] **Wi-Fi 与日志健康**：`dmesg | grep brcmfmac` 无 `.bin`/`.txt` 缺失报错且无 15 秒 `clm_blob` sysfs 回退卡顿，`wireless.radio0.country` 为 `CN`（默认关闭）；`logread` 中无 `dns.msftncsi.com` 重绑定刷屏与 `ttyd` `lws_ss_sys_cpd` 刷屏。
- [ ] **安全基线**：`apk list -I` 核对 `uhttpd >= 2026.11.05`、`dropbear >= 2026.95`、`dnsmasq-full >= 2.93-r6`、`odhcpd-ipv6only >= 2026.12.14`；`ttyd` 仅绑定 LAN（`samba4` 跟随官方默认配置）。

## 4. `sysupgrade` 独立 Overlay 保留验收（关键！）

1. 在 TF 卡系统中随意创建测试标记文件（例如 `/etc/fine3399-lcd/keep.txt`），并通过 iStore 商店安装一个轻量测试插件。
2. 在 LuCI 网页「系统 → 备份与升级」上传同一份 `sysupgrade.img.gz`，勾选 **保留配置** 执行升级。
3. 重启后确认：
   - [ ] `/etc/fine3399-lcd/keep.txt` 仍在；
   - [ ] 通过 iStore 商店安装的测试插件仍在且可正常运行。

## 5. 写入 eMMC 与迁移配置

- 备份当前现网 eMMC 自定义配置（`/etc/config/`、`/etc/dropbear/` 及自装服务配置等），**不要对 NVMe 执行格式化**。
- 将验证通过的 `sysupgrade.img.gz` 写入 eMMC 后启动，通过 QuickStart / LuCI 恢复 PPPoE、防火墙与个人服务配置，并将 Docker `data_root` 指向现有 `/mnt/nvme0n1p1` 目录。
