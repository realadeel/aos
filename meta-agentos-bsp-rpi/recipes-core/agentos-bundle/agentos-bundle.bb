SUMMARY = "AgentOS Update Bundle"
DESCRIPTION = "RAUC update bundle containing rootfs image for OTA updates"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

inherit bundle

RAUC_BUNDLE_COMPATIBLE = "agentos-${MACHINE}"
RAUC_BUNDLE_VERSION = "0.8.0"
RAUC_BUNDLE_DESCRIPTION = "AgentOS Phase 8"
RAUC_BUNDLE_FORMAT = "verity"

RAUC_BUNDLE_SLOTS = "rootfs"
RAUC_SLOT_rootfs = "agentos-image-minimal"
RAUC_SLOT_rootfs[fstype] = "ext4"

# Ensure the image is built before the bundle
do_configure[depends] += "agentos-image-minimal:do_image_complete"

# Key and cert paths are set in local.conf:
#   RAUC_KEY_FILE = "${HOME}/.agentos/rauc-keys/signing.key.pem"
#   RAUC_CERT_FILE = "${HOME}/.agentos/rauc-keys/signing.cert.pem"
