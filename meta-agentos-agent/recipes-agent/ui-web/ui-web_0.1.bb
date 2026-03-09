SUMMARY = "AgentOS Web Control Plane"
DESCRIPTION = "Provides a web-based control plane for managing AgentOS services"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://ui-web.py \
    file://ui-web.service \
    file://org.agentos.UiWeb.service \
    file://org.agentos.UiWeb.conf \
    file://static/index.html \
    file://static/app.js \
    file://static/style.css \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _ui-web"

SYSTEMD_SERVICE:${PN} = "ui-web.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "python3 python3-dbus python3-pygobject"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/ui-web.py ${D}${bindir}/ui-web

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/ui-web.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.UiWeb.service ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.UiWeb.conf ${D}${sysconfdir}/dbus-1/system.d/

    install -d ${D}${datadir}/agentos/ui-web
    install -m 0644 ${WORKDIR}/static/index.html ${D}${datadir}/agentos/ui-web/
    install -m 0644 ${WORKDIR}/static/app.js ${D}${datadir}/agentos/ui-web/
    install -m 0644 ${WORKDIR}/static/style.css ${D}${datadir}/agentos/ui-web/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/ui-web.service \
    ${datadir}/dbus-1/system-services/org.agentos.UiWeb.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.UiWeb.conf \
    ${datadir}/agentos/ui-web \
"
