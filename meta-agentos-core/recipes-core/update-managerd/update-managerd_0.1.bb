SUMMARY = "AgentOS Update Manager Service"
DESCRIPTION = "Manages OTA updates via RAUC with A/B rootfs and rollback"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://update-managerd.py \
    file://update-managerd.service \
    file://org.agentos.UpdateManagerd.service \
    file://org.agentos.UpdateManagerd.conf \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _update-mgr"

SYSTEMD_SERVICE:${PN} = "update-managerd.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "python3 python3-dbus python3-pygobject rauc"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/update-managerd.py ${D}${bindir}/update-managerd

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/update-managerd.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.UpdateManagerd.service \
        ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.UpdateManagerd.conf \
        ${D}${sysconfdir}/dbus-1/system.d/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/update-managerd.service \
    ${datadir}/dbus-1/system-services/org.agentos.UpdateManagerd.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.UpdateManagerd.conf \
"
