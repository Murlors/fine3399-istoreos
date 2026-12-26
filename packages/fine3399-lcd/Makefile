include $(TOPDIR)/rules.mk

PKG_NAME:=fine3399-lcd
PKG_VERSION:=2.0
PKG_RELEASE:=1

PKG_LICENSE:=MIT

include $(INCLUDE_DIR)/package.mk

define Package/fine3399-lcd
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=Fine3399 160x80 ST7735S pixel status daemon
  DEPENDS:=@TARGET_rockchip_armv8 +kmod-fine3399-st7735s
endef

define Package/fine3399-lcd/description
  Native C framebuffer dashboard daemon for the Fine3399 0.96-inch
  ST7735S SPI display with PWM backlight control, Haruka pixel themes,
  configurable widgets, smooth transitions, and hardware/network alerts.
endef

define Package/fine3399-lcd/conffiles
/etc/config/lcd_display
/etc/fine3399-lcd/
endef

define Build/Prepare
	mkdir -p $(PKG_BUILD_DIR)
	$(CP) ./src/fine3399-lcd.c ./src/fine3399-lcd-sprites.h $(PKG_BUILD_DIR)/
endef

define Build/Compile
	$(TARGET_CC) $(TARGET_CFLAGS) -std=gnu17 -O2 -Wall -Wextra \
		-ffunction-sections -fdata-sections \
		$(TARGET_LDFLAGS) -Wl,--gc-sections \
		-o $(PKG_BUILD_DIR)/fine3399-lcd $(PKG_BUILD_DIR)/fine3399-lcd.c
endef

define Package/fine3399-lcd/install
	$(INSTALL_DIR) $(1)/usr/bin
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/fine3399-lcd $(1)/usr/bin/fine3399-lcd
	$(INSTALL_DIR) $(1)/etc/config
	$(INSTALL_CONF) ./files/etc/config/lcd_display $(1)/etc/config/lcd_display
	$(INSTALL_DIR) $(1)/etc/init.d
	$(INSTALL_BIN) ./files/etc/init.d/lcd_display $(1)/etc/init.d/lcd_display
	$(INSTALL_DIR) $(1)/etc/fine3399-lcd
endef

$(eval $(call BuildPackage,fine3399-lcd))
