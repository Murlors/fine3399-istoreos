
define Device/rumu3f_fine3399
  $(Device/rk3399)
  DEVICE_VENDOR := Rumu3f
  DEVICE_MODEL := Fine3399
  DEVICE_VARIANT := 4GB LPDDR4
  DEVICE_DTS_DIR := ../dts
  DEVICE_DTS = rk3399/rk3399-fine3399
  KERNEL = kernel-bin | lzma | fit lzma $$(KDIR)/image-rk3399-fine3399.dtb
  UBOOT_DEVICE_NAME := fine3399-rk3399
  SUPPORTED_DEVICES := rockchip,fine3399 rumu3f,fine3399
  DEVICE_PACKAGES := \
	kmod-usb-net-rtl8152 r8152-firmware \
	kmod-brcmfmac cypress-firmware-43362-sdio fine3399-wifi-nvram \
	kmod-fine3399-st7735s fine3399-lcd luci-app-fine3399-lcd \
	kmod-hwmon-pwmfan kmod-iio-rockchip-saradc \
	kmod-drm-rockchip
endef
TARGET_DEVICES += rumu3f_fine3399
