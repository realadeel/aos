SUMMARY = "AgentOS Minimal Image"
DESCRIPTION = "Agent-native operating system image with all core and agent services"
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
    voice-pipelined \
    ui-web \
"

# Voice and inference backends
AGENTOS_VOICE = " \
    whisper-cpp \
    whisper-model-tiny \
    piper-tts \
    piper-voice-en \
    llama-cpp \
    llama-model-tinyllama \
    python3-webrtcvad \
"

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
    speexdsp \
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
    ${AGENTOS_VOICE} \
    ${AGENTOS_DEPS} \
    ${AGENTOS_BASE} \
"
