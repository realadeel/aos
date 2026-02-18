#!/bin/bash
# Provision a freshly flashed Pi 5 with secrets and runtime config.
# Usage: ./scripts/provision-pi.sh [host]
#   host defaults to 192.168.1.44

set -euo pipefail

PI="${1:-192.168.1.44}"
SSH="ssh -o ConnectTimeout=5 root@${PI}"

echo "==> Provisioning ${PI}..."

# ── Anthropic API key ────────────────────────────────────
if [ -z "${ANTHROPIC_API_KEY:-}" ]; then
    echo "Error: ANTHROPIC_API_KEY not set"
    echo "  export ANTHROPIC_API_KEY=sk-ant-..."
    exit 1
fi

echo "  Setting inference.conf..."
${SSH} "cat > /etc/agentos/inference.conf" <<EOF
{
  "cloud": {
    "provider": "anthropic",
    "api_key": "${ANTHROPIC_API_KEY}",
    "model": "claude-haiku-4-5-20251001",
    "endpoint": "https://api.anthropic.com/v1/messages",
    "max_tokens": 1024,
    "api_version": "2023-06-01"
  },
  "routing": {
    "prefer_local": true
  }
}
EOF

# ── Restart affected services ────────────────────────────
echo "  Restarting inference-routerd..."
${SSH} "systemctl restart inference-routerd"

# ── Verify ───────────────────────────────────────────────
echo "  Verifying..."
${SSH} "busctl call org.agentos.InferenceRouterd /org/agentos/InferenceRouterd org.agentos.InferenceRouterd Health"

echo "==> Done. Cloud inference provisioned on ${PI}."
