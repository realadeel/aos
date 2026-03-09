#!/bin/sh
# Bind-mount persistent data from /data to rootfs paths.
# Runs once at boot before any AgentOS services start.
# Device-agnostic: only assumes /data is mounted by fstab/WKS.
set -e

DATA="/data/agentos"
RAUC_DATA="/data/rauc"

# Directory mappings: source -> target
MOUNTS="
${DATA}/log:/var/log/agentos
${DATA}/data:/var/lib/agentos/data
${DATA}/models:/var/lib/agentos/models
${DATA}/config:/etc/agentos
"

# Ensure /data is mounted
if ! mountpoint -q /data 2>/dev/null; then
    echo "agentos-data-mounts: /data not mounted, skipping bind mounts"
    exit 0
fi

# Create RAUC data directory (owned by update-managerd user)
mkdir -p "${RAUC_DATA}"
chown _update-mgr:_update-mgr "${RAUC_DATA}" 2>/dev/null || true

# Process each mount
for mapping in ${MOUNTS}; do
    src="${mapping%%:*}"
    dst="${mapping##*:}"

    # Skip if already mounted
    if mountpoint -q "${dst}" 2>/dev/null; then
        continue
    fi

    # Create source dir on data partition if missing
    mkdir -p "${src}"

    # First boot: copy defaults from rootfs if data dir is empty
    if [ -d "${dst}" ] && [ -z "$(ls -A "${src}" 2>/dev/null)" ]; then
        if [ -n "$(ls -A "${dst}" 2>/dev/null)" ]; then
            echo "agentos-data-mounts: first boot — copying ${dst} to ${src}"
            cp -a "${dst}/." "${src}/"
        fi
    fi

    # Ensure target exists
    mkdir -p "${dst}"

    # Bind mount
    mount --bind "${src}" "${dst}"
    echo "agentos-data-mounts: ${src} -> ${dst}"
done

# Ensure agentd can write its memory database
chown _agentd:_agentd /var/lib/agentos/data 2>/dev/null || true

echo "agentos-data-mounts: done"
