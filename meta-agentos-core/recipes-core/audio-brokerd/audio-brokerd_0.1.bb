SUMMARY = "AgentOS Audio and Bluetooth Broker"
DESCRIPTION = "Audio capture, playback, and Bluetooth management broker"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://audio-brokerd.py \
    file://ble_manager.py \
    file://audio-brokerd.service \
    file://org.agentos.AudioBrokerd.service \
    file://org.agentos.AudioBrokerd.conf \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _audio-broker"

SYSTEMD_SERVICE:${PN} = "audio-brokerd.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = " \
    python3 \
    python3-dbus \
    python3-pygobject \
    python3-json \
    python3-threading \
    alsa-utils \
    bluez5 \
    bluez-alsa \
"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/audio-brokerd.py ${D}${bindir}/audio-brokerd

    # BLE manager module
    install -d ${D}${libdir}/python3/agentos
    install -m 0644 ${WORKDIR}/ble_manager.py ${D}${libdir}/python3/agentos/

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/audio-brokerd.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.AudioBrokerd.service ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.AudioBrokerd.conf ${D}${sysconfdir}/dbus-1/system.d/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/audio-brokerd.service \
    ${datadir}/dbus-1/system-services/org.agentos.AudioBrokerd.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.AudioBrokerd.conf \
    ${libdir}/python3/agentos/ble_manager.py \
"
