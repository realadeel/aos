SUMMARY = "AgentOS Inference Fabric Router"
DESCRIPTION = "Routes inference requests across local and cloud model backends"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    file://inference-routerd.py \
    file://inference-routerd.service \
    file://org.agentos.InferenceRouterd.service \
    file://org.agentos.InferenceRouterd.conf \
    file://inference.conf \
    file://chat.gbnf \
    file://tool.gbnf \
"

S = "${WORKDIR}"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "-r -s /bin/false -d /nonexistent _inference-router"

SYSTEMD_SERVICE:${PN} = "inference-routerd.service"
SYSTEMD_AUTO_ENABLE = "enable"

RDEPENDS:${PN} = " \
    python3 \
    python3-dbus \
    python3-pygobject \
    python3-json \
    net-brokerd \
    sys-monitord \
    model-managerd \
    whisper-cpp \
    piper-tts \
    llama-cpp \
"

do_install() {
    install -d ${D}${bindir}
    install -m 0755 ${WORKDIR}/inference-routerd.py ${D}${bindir}/inference-routerd

    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${WORKDIR}/inference-routerd.service ${D}${systemd_system_unitdir}/

    install -d ${D}${datadir}/dbus-1/system-services
    install -m 0644 ${WORKDIR}/org.agentos.InferenceRouterd.service ${D}${datadir}/dbus-1/system-services/

    install -d ${D}${sysconfdir}/dbus-1/system.d
    install -m 0644 ${WORKDIR}/org.agentos.InferenceRouterd.conf ${D}${sysconfdir}/dbus-1/system.d/

    # Install default inference config — readable by service user
    install -d ${D}${sysconfdir}/agentos
    install -m 0644 ${WORKDIR}/inference.conf ${D}${sysconfdir}/agentos/inference.conf

    # Install GBNF grammar files for llama.cpp output constraints
    install -d ${D}${sysconfdir}/agentos/grammars
    install -m 0644 ${WORKDIR}/chat.gbnf ${D}${sysconfdir}/agentos/grammars/
    install -m 0644 ${WORKDIR}/tool.gbnf ${D}${sysconfdir}/agentos/grammars/
}

FILES:${PN} += " \
    ${systemd_system_unitdir}/inference-routerd.service \
    ${datadir}/dbus-1/system-services/org.agentos.InferenceRouterd.service \
    ${sysconfdir}/dbus-1/system.d/org.agentos.InferenceRouterd.conf \
    ${sysconfdir}/agentos/inference.conf \
    ${sysconfdir}/agentos/grammars/ \
"

CONFFILES:${PN} = "${sysconfdir}/agentos/inference.conf"
