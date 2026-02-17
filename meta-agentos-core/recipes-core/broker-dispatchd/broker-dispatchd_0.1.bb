SUMMARY = "AgentOS Capability Dispatch Broker"
DESCRIPTION = "Routes capability requests to domain brokers after policy check"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://broker-dispatchd.py \
    file://broker-dispatchd.service \
    file://org.agentos.BrokerDispatchd.service \
    file://org.agentos.BrokerDispatchd.conf \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _broker-dispatch"

SYSTEMD_SERVICE:${PN} = "broker-dispatchd.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "python3 python3-dbus python3-pygobject policy-engine audio-brokerd fs-brokerd net-brokerd"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/broker-dispatchd.py ${D}${bindir}/broker-dispatchd

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/broker-dispatchd.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.BrokerDispatchd.service ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.BrokerDispatchd.conf ${D}${sysconfdir}/dbus-1/system.d/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/broker-dispatchd.service \
    ${datadir}/dbus-1/system-services/org.agentos.BrokerDispatchd.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.BrokerDispatchd.conf \
"
