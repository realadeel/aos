SUMMARY = "AgentOS Policy Engine"
DESCRIPTION = "Declarative policy evaluation engine with deny-by-default"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://policy-engine.py \
    file://policy-engine.service \
    file://org.agentos.PolicyEngine.service \
    file://org.agentos.PolicyEngine.conf \
    file://default.json \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _policy-engine"

SYSTEMD_SERVICE:${PN} = "policy-engine.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "python3 python3-dbus python3-pygobject python3-json"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/policy-engine.py ${D}${bindir}/policy-engine

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/policy-engine.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.PolicyEngine.service ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.PolicyEngine.conf ${D}${sysconfdir}/dbus-1/system.d/

    # Install default policy
    install -d ${D}${sysconfdir}/agentos/policies
    install -m 0644 ${WORKDIR}/default.json ${D}${sysconfdir}/agentos/policies/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/policy-engine.service \
    ${datadir}/dbus-1/system-services/org.agentos.PolicyEngine.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.PolicyEngine.conf \
    ${sysconfdir}/agentos/policies/default.json \
"
