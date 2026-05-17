SUMMARY = "AgentOS Minimal Image"
DESCRIPTION = "Agent-native operating system image with the text control plane"
LICENSE = "MIT"

inherit core-image

# ext4 needed by RAUC bundle, wic is the SD card image
IMAGE_FSTYPES:append = " ext4"

IMAGE_FEATURES += " \
    ssh-server-openssh \
    debug-tweaks \
"

# Core services (meta-agentos-core)
AGENTOS_CORE_INSTALL = " \
    sys-monitord \
    auditor \
    policy-engine \
    audio-brokerd \
    fs-brokerd \
    net-brokerd \
    broker-dispatchd \
    update-managerd \
    agentos-data-mounts \
"

# Agent services (meta-agentos-agent)
AGENTOS_AGENT_INSTALL = " \
    agentd \
    inference-routerd \
    model-managerd \
    taskd \
    ui-web \
"

# Local LLM backend
AGENTOS_LLM_INSTALL = " \
    llama-cpp \
    llama-model-phi4mini \
"

# Text-to-speech output is deterministic enough to keep in the default image.
AGENTOS_TTS_INSTALL ?= " \
    piper-tts \
    piper-voice-en \
"

# Voice input is intentionally opt-in for the MVP. To build an image with
# microphone capture and local ASR, set:
#   AGENTOS_VOICE_INPUT_INSTALL = "${AGENTOS_VOICE_INPUT_PACKAGES}"
AGENTOS_VOICE_INPUT_PACKAGES = " \
    voice-pipelined \
    whisper-cpp \
    whisper-model-tiny \
    python3-webrtcvad \
    speexdsp \
"
AGENTOS_VOICE_INPUT_INSTALL ?= ""

# System dependencies needed by all services
AGENTOS_DEPS = " \
    python3 \
    python3-dbus \
    python3-pygobject \
    python3-logging \
    python3-json \
    python3-ctypes \
    python3-threading \
    dbus \
    alsa-utils \
    alsa-lib \
    bluez5 \
    bluez-alsa \
"

# Base system utilities (carried over from core-image-base)
AGENTOS_BASE = " \
    openssh \
    openssh-sftp-server \
    e2fsprogs \
    parted \
    util-linux \
"

IMAGE_INSTALL += " \
    ${AGENTOS_CORE_INSTALL} \
    ${AGENTOS_AGENT_INSTALL} \
    ${AGENTOS_LLM_INSTALL} \
    ${AGENTOS_TTS_INSTALL} \
    ${AGENTOS_VOICE_INPUT_INSTALL} \
    ${AGENTOS_DEPS} \
    ${AGENTOS_BASE} \
"
