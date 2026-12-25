include $(TOPDIR)/rules.mk
include $(INCLUDE_DIR)/kernel.mk

PKG_NAME:=fine3399-st7735s
PKG_VERSION:=1.0
PKG_RELEASE:=1

PKG_LICENSE:=GPL-2.0-or-later

include $(INCLUDE_DIR)/package.mk

define KernelPackage/fine3399-st7735s
  SUBMENU:=Video Support
  TITLE:=Fine3399 160x80 ST7735S SPI framebuffer driver
  DEPENDS:=@TARGET_rockchip_armv8 +kmod-fb-tft
  FILES:=$(PKG_BUILD_DIR)/fb_fine3399_st7735s.ko
  AUTOLOAD:=$(call AutoProbe,fb_fine3399_st7735s)
endef

define KernelPackage/fine3399-st7735s/description
  Out-of-tree fbtft framebuffer driver for the Fine3399 onboard 0.96-inch
  160x80 ST7735S SPI LCD with its 24-row GRAM offset.
endef

define Build/Prepare
	mkdir -p $(PKG_BUILD_DIR)
	$(CP) ./src/* $(PKG_BUILD_DIR)/
	$(CP) $(LINUX_DIR)/drivers/staging/fbtft/fbtft.h $(PKG_BUILD_DIR)/
endef

define Build/Compile
	$(KERNEL_MAKE) M="$(PKG_BUILD_DIR)" modules
endef

$(eval $(call KernelPackage,fine3399-st7735s))
