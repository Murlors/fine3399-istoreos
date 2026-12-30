define U-Boot/fine3399-rk3399
  $(U-Boot/rk3399/Default)
  DEPENDS+=+PACKAGE_u-boot-$(1):trusted-firmware-a-rk3399-tpl
  TPL:=rk3399_ddr_800MHz_v1.30.bin
  NAME:=Fine3399
  BUILD_DEVICES:= \
    rumu3f_fine3399
endef
