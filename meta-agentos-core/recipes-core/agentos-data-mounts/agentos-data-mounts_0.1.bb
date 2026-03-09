SUMMARY = "AgentOS Persistent Data Mounts"
DESCRIPTION = "Bind-mounts persistent data from /data partition to rootfs paths"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://agentos-data-mounts.sh \
    file://agentos-data-mounts.service \
"

S = "${WORKDIR}"

inherit systemd

SYSTEMD_SERVICE:${PN} = "agentos-data-mounts.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "util-linux-mount"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/agentos-data-mounts.sh ${D}${bindir}/agentos-data-mounts

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/agentos-data-mounts.service ${D}${systemd_system_unitdir}/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/agentos-data-mounts.service \
"
