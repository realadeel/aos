SUMMARY = "AgentOS Agent Runtime Host"
DESCRIPTION = "Runs agents as managed workloads with session state and tool coordination"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://agentd.py \
    file://agentd.service \
    file://org.agentos.Agentd.service \
    file://org.agentos.Agentd.conf \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _agentd"

SYSTEMD_SERVICE:${PN} = "agentd.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "python3 python3-dbus python3-pygobject python3-json python3-sqlite3 broker-dispatchd inference-routerd"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/agentd.py ${D}${bindir}/agentd

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/agentd.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.Agentd.service ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.Agentd.conf ${D}${sysconfdir}/dbus-1/system.d/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/agentd.service \
    ${datadir}/dbus-1/system-services/org.agentos.Agentd.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.Agentd.conf \
"
