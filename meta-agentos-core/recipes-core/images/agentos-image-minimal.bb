SUMMARY = "AgentOS Minimal Image"
DESCRIPTION = "Agent-native operating system image with all core and agent services"
LICENSE = "MIT"

inherit core-image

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
"

# Agent services (meta-agentos-agent)
AGENTOS_AGENT_INSTALL = " \
    agentd \
    inference-routerd \
    model-managerd \
    taskd \
    ui-web \
"

# System dependencies needed by all services
AGENTOS_DEPS = " \
    python3 \
    python3-dbus \
    python3-pygobject \
    python3-logging \
    python3-json \
    dbus \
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
    ${AGENTOS_DEPS} \
    ${AGENTOS_BASE} \
"
