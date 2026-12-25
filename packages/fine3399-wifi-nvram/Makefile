include $(TOPDIR)/rules.mk

PKG_NAME:=fine3399-wifi-nvram
PKG_VERSION:=1.0
PKG_RELEASE:=1

PKG_LICENSE:=GPL-2.0-or-later

include $(INCLUDE_DIR)/package.mk

define Package/fine3399-wifi-nvram
  SECTION:=firmware
  CATEGORY:=Firmware
  TITLE:=Fine3399 BCM43362 SDIO Wi-Fi NVRAM and module config
  PKGARCH:=all
  DEPENDS:=+kmod-brcmfmac +cypress-firmware-43362-sdio
endef

define Package/fine3399-wifi-nvram/description
  Installs the Fine3399 BCM43362 SDIO NVRAM file, brcmfmac module option,
  and early-boot probe script.
endef

define Build/Compile
endef

define Package/fine3399-wifi-nvram/install
	$(INSTALL_DIR) $(1)/lib/firmware/brcm
	$(INSTALL_DATA) ./files/lib/firmware/brcm/brcmfmac43362-sdio.txt \
		$(1)/lib/firmware/brcm/brcmfmac43362-sdio.txt
	$(LN) brcmfmac43362-sdio.bin \
		$(1)/lib/firmware/brcm/brcmfmac43362-sdio.rockchip,fine3399.bin
	$(LN) brcmfmac43362-sdio.txt \
		$(1)/lib/firmware/brcm/brcmfmac43362-sdio.rockchip,fine3399.txt
	$(INSTALL_DIR) $(1)/etc/modules.d
	$(INSTALL_DATA) ./files/etc/modules.d/30-brcmfmac $(1)/etc/modules.d/30-brcmfmac
	$(INSTALL_DIR) $(1)/etc/init.d
	$(INSTALL_BIN) ./files/etc/init.d/fine3399-wifi $(1)/etc/init.d/fine3399-wifi
endef

$(eval $(call BuildPackage,fine3399-wifi-nvram))
