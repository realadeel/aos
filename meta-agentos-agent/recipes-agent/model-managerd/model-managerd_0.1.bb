SUMMARY = "AgentOS Local Model Manager"
DESCRIPTION = "Manages local model inventory for on-device inference"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://model-managerd.py \
    file://model-managerd.service \
    file://org.agentos.ModelManagerd.service \
    file://org.agentos.ModelManagerd.conf \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _model-manager"

SYSTEMD_SERVICE:${PN} = "model-managerd.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "python3 python3-dbus python3-pygobject python3-json"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/model-managerd.py ${D}${bindir}/model-managerd

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/model-managerd.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.ModelManagerd.service ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.ModelManagerd.conf ${D}${sysconfdir}/dbus-1/system.d/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/model-managerd.service \
    ${datadir}/dbus-1/system-services/org.agentos.ModelManagerd.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.ModelManagerd.conf \
"
