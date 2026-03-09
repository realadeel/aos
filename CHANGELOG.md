# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.0] - 2025-03-07

Initial public release of aOS.

### Added

- **14 system services** on D-Bus with systemd sandboxing and dedicated system users
  - sys-monitord, auditor, policy-engine, broker-dispatchd
  - fs-brokerd, net-brokerd, audio-brokerd
  - inference-routerd, model-managerd, agentd, taskd
  - voice-pipelined, update-managerd, agentos-data-mounts
- **Voice pipeline** with echo cancellation (SpeexDSP), noise suppression, VAD (WebRTC), push-to-talk, and continuous listening
- **Local inference** via whisper.cpp (ASR), piper (TTS), and llama.cpp (LLM) with NEON on ARM64
- **Cloud inference** with Anthropic Claude API, circuit breaker, and automatic local-to-cloud fallback
- **Phi-4-mini-instruct 3.8B** as the default local LLM (Q4_K_M quantization)
- **Policy engine** with declarative JSON rules, deny-by-default, first-match-wins evaluation
- **Append-only audit log** capturing all capability requests, inference routes, and tool invocations
- **Agent runtime** with multi-turn sessions, tool use (fs, network, system), and persistent SQLite memory with FTS5
- **Task supervisor** supporting oneshot, scheduled, and agent-driven task types with retry and backoff
- **Bluetooth audio** via BlueZ + bluez-alsa with BLE scanning, pairing, and auto device switching
- **Web control plane** (port 8080) with 7 pages: System, Chat, Tasks, Inference, Policies, Audit, Update
- **Signed OTA updates** using RAUC with A/B rootfs, automatic rollback, and health-checked mark-good
- **A/B partition layout** with persistent /data partition surviving updates
- **107 unit and service tests** with pytest, covering policy evaluation, path traversal, circuit breaker, model store, tool extraction, inference routing, and broker dispatch
- **Yocto scarthgap** build targeting Raspberry Pi 5

### Infrastructure

- Three Yocto layers: meta-agentos-core (priority 7), meta-agentos-agent (priority 8), meta-agentos-bsp-rpi (priority 9)
- RAUC bundle recipe with verity format and self-signed CA
- U-Boot boot script with A/B slot selection and counter decrement
- Persistent bind mounts from /data to rootfs paths for config, logs, models, and state
