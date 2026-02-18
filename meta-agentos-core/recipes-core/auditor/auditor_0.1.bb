SUMMARY = "AgentOS Audit Log Service"
DESCRIPTION = "Immutable append-only audit log for all agent actions and tool usage"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://auditor.py \
    file://auditor.service \
    file://org.agentos.Auditor.service \
    file://org.agentos.Auditor.conf \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _auditor"

SYSTEMD_SERVICE:${PN} = "auditor.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "python3 python3-dbus python3-pygobject python3-json"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/auditor.py ${D}${bindir}/auditor

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/auditor.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.Auditor.service ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.Auditor.conf ${D}${sysconfdir}/dbus-1/system.d/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/auditor.service \
    ${datadir}/dbus-1/system-services/org.agentos.Auditor.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.Auditor.conf \
"
