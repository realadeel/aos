# BSP-specific packages for Raspberry Pi
# u-boot-fw-utils: provides fw_printenv/fw_setenv for RAUC U-Boot backend
# u-boot-env: provides /etc/fw_env.config pointing to /boot/uboot.env
IMAGE_INSTALL:append = " u-boot-fw-utils u-boot-env"
