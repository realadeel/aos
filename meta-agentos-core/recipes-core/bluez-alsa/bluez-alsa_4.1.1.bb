SUMMARY = "BlueALSA - Bluetooth Audio ALSA Backend"
DESCRIPTION = "ALSA PCM plugin for BlueZ, providing audio routing to/from Bluetooth devices without PipeWire or PulseAudio"
HOMEPAGE = "https://github.com/Arkq/bluez-alsa"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://LICENSE;md5=143bc4e73f39cc5e89d6e096ac0315ba"

SRC_URI = "git://github.com/Arkq/bluez-alsa.git;branch=master;protocol=https \
           file://bluealsa.service \
           file://asound.conf \
"
SRCREV = "f7e6ee596917deb1a3fd2715398cff19203f30af"

S = "${WORKDIR}/git"

inherit autotools pkgconfig systemd

DEPENDS = "alsa-lib bluez5 glib-2.0 glib-2.0-native sbc dbus"

EXTRA_OECONF = " \
    --enable-systemd \
    --with-alsaplugindir=${libdir}/alsa-lib \
    --disable-hcitop \
    --disable-manpages \
"

SYSTEMD_SERVICE:${PN} = "bluealsa.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = "bluez5 alsa-lib sbc dbus"

do_install:append() {
    # Install our custom systemd service
    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/bluealsa.service ${D}${systemd_system_unitdir}/

    # Install ALSA config for bluealsa device
    install -d ${D}${sysconfdir}
    install -m 0644 ${WORKDIR}/asound.conf ${D}${sysconfdir}/asound.conf
}

FILES:${PN} += " \
    ${libdir}/alsa-lib/*.so \
    ${sysconfdir}/asound.conf \
    ${systemd_system_unitdir}/bluealsa-aplay.service \
"
