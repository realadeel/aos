SUMMARY = "AgentOS Network Egress Broker"
DESCRIPTION = "Network egress and connectivity broker for AgentOS"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://net-brokerd.py \
    file://net-brokerd.service \
    file://org.agentos.NetBrokerd.service \
    file://org.agentos.NetBrokerd.conf \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _net-broker"

SYSTEMD_SERVICE:${PN} = "net-brokerd.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "python3 python3-dbus python3-pygobject"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/net-brokerd.py ${D}${bindir}/net-brokerd

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/net-brokerd.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.NetBrokerd.service ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.NetBrokerd.conf ${D}${sysconfdir}/dbus-1/system.d/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/net-brokerd.service \
    ${datadir}/dbus-1/system-services/org.agentos.NetBrokerd.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.NetBrokerd.conf \
"
