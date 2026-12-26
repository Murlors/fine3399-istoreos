include $(TOPDIR)/rules.mk

PKG_NAME:=luci-app-fine3399-lcd
PKG_VERSION:=2.0
PKG_RELEASE:=1
PKG_LICENSE:=MIT

include $(INCLUDE_DIR)/package.mk

define Package/luci-app-fine3399-lcd
  SECTION:=luci
  CATEGORY:=LuCI
  SUBMENU:=3. Applications
  TITLE:=LuCI support for Fine3399 160x80 LCD dashboard
  PKGARCH:=all
  DEPENDS:=+fine3399-lcd +luci-base +ucode +ucode-mod-fs +ucode-mod-digest +rpcd-mod-ucode
endef

define Package/luci-app-fine3399-lcd/description
  Web management interface for the Fine3399 0.96-inch ST7735S display
  with live framebuffer preview, PWM backlight dimming, Haruka/custom
  idle background editor, configurable component slots, and alert/sleep
  scheduling.
endef

define Build/Configure
endef

define Build/Compile
endef

define Package/luci-app-fine3399-lcd/install
	$(INSTALL_DIR) $(1)/usr/share/luci/menu.d
	$(INSTALL_DATA) ./files/usr/share/luci/menu.d/luci-app-fine3399-lcd.json \
		$(1)/usr/share/luci/menu.d/luci-app-fine3399-lcd.json
	$(INSTALL_DIR) $(1)/usr/share/rpcd/acl.d
	$(INSTALL_DATA) ./files/usr/share/rpcd/acl.d/luci-app-fine3399-lcd.json \
		$(1)/usr/share/rpcd/acl.d/luci-app-fine3399-lcd.json
	$(INSTALL_DIR) $(1)/usr/share/rpcd/ucode
	$(INSTALL_BIN) ./files/usr/share/rpcd/ucode/luci.fine3399_lcd \
		$(1)/usr/share/rpcd/ucode/luci.fine3399_lcd
	$(INSTALL_DIR) $(1)/www/luci-static/resources/view/fine3399-lcd
	$(INSTALL_DATA) ./files/www/luci-static/resources/view/fine3399-lcd/config.js \
		$(1)/www/luci-static/resources/view/fine3399-lcd/config.js
endef

define Package/luci-app-fine3399-lcd/postinst
#!/bin/sh
[ -n "$${IPKG_INSTROOT}" ] || {
	rm -f /tmp/luci-indexcache /tmp/luci-modulecache/* 2>/dev/null || true
	/etc/init.d/rpcd reload 2>/dev/null || true
}
exit 0
endef

$(eval $(call BuildPackage,luci-app-fine3399-lcd))
