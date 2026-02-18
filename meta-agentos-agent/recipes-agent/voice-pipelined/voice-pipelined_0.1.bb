SUMMARY = "AgentOS Voice Pipeline Orchestrator"
DESCRIPTION = "Orchestrates the voice pipeline: capture, AEC, NS, VAD, ASR, LLM, TTS, playback"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://voice-pipelined.py \
    file://audio_processor.py \
    file://voice-pipelined.service \
    file://org.agentos.VoicePipelined.service \
    file://org.agentos.VoicePipelined.conf \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent -G audio _voice-pipeline"

SYSTEMD_SERVICE:${PN} = "voice-pipelined.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = " \
    python3 \
    python3-dbus \
    python3-pygobject \
    python3-json \
    python3-ctypes \
    python3-threading \
    audio-brokerd \
    speexdsp \
    python3-webrtcvad \
"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/voice-pipelined.py ${D}${bindir}/voice-pipelined

    # Audio processor module alongside the binary
    install -d ${D}${libdir}/python3/agentos
    install -m 0644 ${WORKDIR}/audio_processor.py ${D}${libdir}/python3/agentos/

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/voice-pipelined.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.VoicePipelined.service ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.VoicePipelined.conf ${D}${sysconfdir}/dbus-1/system.d/

    # Utterance temp directory
    install -d ${D}/tmp/agentos/utterances
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/voice-pipelined.service \
    ${datadir}/dbus-1/system-services/org.agentos.VoicePipelined.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.VoicePipelined.conf \
    ${libdir}/python3/agentos/audio_processor.py \
    /tmp/agentos/utterances \
"
