SUMMARY = "AgentOS Scoped Filesystem Broker"
DESCRIPTION = "Scoped filesystem access broker for AgentOS"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://fs-brokerd.py \
    file://fs-brokerd.service \
    file://org.agentos.FsBrokerd.service \
    file://org.agentos.FsBrokerd.conf \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _fs-broker"

SYSTEMD_SERVICE:${PN} = "fs-brokerd.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "python3 python3-dbus python3-pygobject"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/fs-brokerd.py ${D}${bindir}/fs-brokerd

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/fs-brokerd.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.FsBrokerd.service ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.FsBrokerd.conf ${D}${sysconfdir}/dbus-1/system.d/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/fs-brokerd.service \
    ${datadir}/dbus-1/system-services/org.agentos.FsBrokerd.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.FsBrokerd.conf \
"
