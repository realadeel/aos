SUMMARY = "AgentOS Long-Running Task Supervisor"
DESCRIPTION = "Supervises long-running tasks with lifecycle management and status tracking"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://taskd.py \
    file://taskd.service \
    file://org.agentos.Taskd.service \
    file://org.agentos.Taskd.conf \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _taskd"

SYSTEMD_SERVICE:${PN} = "taskd.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "python3 python3-dbus python3-pygobject python3-json agentd"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/taskd.py ${D}${bindir}/taskd

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/taskd.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.Taskd.service ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.Taskd.conf ${D}${sysconfdir}/dbus-1/system.d/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/taskd.service \
    ${datadir}/dbus-1/system-services/org.agentos.Taskd.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.Taskd.conf \
"
