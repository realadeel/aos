SUMMARY = "AgentOS System Monitor Service"
DESCRIPTION = "Centralized collector for device health metrics"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://sys-monitord.py \
    file://sys-monitord.service \
    file://org.agentos.SysMonitord.service \
    file://org.agentos.SysMonitord.conf \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _sys-monitor"

SYSTEMD_SERVICE:${PN} = "sys-monitord.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "python3 python3-dbus python3-pygobject"

do_install() {
    # Install the daemon script
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/sys-monitord.py ${D}${bindir}/sys-monitord

    # Install systemd service
    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/sys-monitord.service ${D}${systemd_system_unitdir}/

    # Install D-Bus service activation file
    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.SysMonitord.service ${D}${datadir}/dbus-1/system-services/

    # Install D-Bus policy config
    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.SysMonitord.conf ${D}${sysconfdir}/dbus-1/system.d/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/sys-monitord.service \
    ${datadir}/dbus-1/system-services/org.agentos.SysMonitord.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.SysMonitord.conf \
"
