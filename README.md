# AgentOS

An agent-native operating system built with Yocto. Designed to run on phones and ultra-small hardware — starting with Raspberry Pi 5, then PinePhone, then custom boards.

Agents are first-class OS workloads. The OS provides structured, auditable, capability-governed tool execution, memory, long-running tasks, voice interaction, and local+cloud inference routing. No Android. No app compatibility layers. Just agents, tools, and a voice-first interface.

## Architecture

```
ui-web → agentd → broker-dispatchd → policy-engine
                                    → audio-brokerd (ALSA, BLE)
                                    → fs-brokerd
                                    → net-brokerd
               → inference-routerd  → net-brokerd (→ Anthropic API)
                                    → whisper.cpp (ASR)
                                    → piper (TTS)
                                    → llama.cpp (local LLM)
                                    → sys-monitord
                                    → model-managerd
         → voice-pipelined → audio-brokerd (capture/playback)
                           → inference-routerd (ASR, TTS)
                           → agentd (LLM)
         → taskd
         → update-managerd → RAUC (A/B rootfs)
auditor (receives events from all services)
agentos-data-mounts (bind-mounts /data → rootfs, runs before all services)
```

All IPC via D-Bus (control) + Unix domain sockets (streaming). Every service runs as a dedicated user with systemd sandboxing. Deny-by-default policy engine governs all capability requests. All audit event types from the spec are emitted. OTA updates via RAUC with A/B rootfs and automatic rollback.

## Current Status

**Phases 0–8 complete.** 14 services running on Pi 5 with real implementations:

- **sys-monitord** — live CPU/RAM/thermal/disk/network metrics from `/proc` and `/sys`, emits audit events on threshold crossings
- **policy-engine** — evaluates capability requests against declarative JSON rules, deny-by-default, first-match-wins
- **auditor** — append-only JSON lines audit log at `/var/log/agentos/audit.log` with rotation and in-memory ring buffer
- **broker-dispatchd** — routes capability requests through policy → broker → audit, handles user consent flow, audio capture/playback routing
- **fs-brokerd** — scoped filesystem access with path traversal protection
- **net-brokerd** — HTTP egress proxy with per-host tracking, emits `network.egress` audit events
- **audio-brokerd** — ALSA streaming capture/playback via Unix sockets, BLE audio via BlueZ/bluez-alsa, device management (USB/onboard/BLE), volume control, auto-reconnect
- **inference-routerd** — routes inference to cloud (Anthropic Claude) or local backends (whisper.cpp ASR, piper TTS, llama.cpp LLM), circuit breaker, modular backend dispatch via model-managerd
- **model-managerd** — local model inventory with auto-registration from model.json, manifest persistence, capability queries for inference routing
- **agentd** — full agent runtime: multi-turn conversations, session management, tool use loop (fs, network, system status) via broker-dispatchd, audit events per Appendix B
- **taskd** — task supervisor: create/list/cancel/pause/resume, oneshot/scheduled/agent task types, retry with exponential backoff
- **voice-pipelined** — full voice pipeline: capture → AEC → NS → VAD → ASR → LLM → TTS → playback, push-to-talk and continuous listening modes, session-based conversations, latency tracking
- **update-managerd** — D-Bus wrapper for RAUC: bundle installation, slot status, auto mark-good after 60s health check, rollback detection
- **agentos-data-mounts** — bind-mounts persistent /data paths to rootfs so configs, models, and logs survive OTA updates
- **ui-web** — web control plane on port 8080: system health (14-service grid), chat (local/cloud LLM), tasks, inference routing, policies, audit log, OTA update management

### Voice & Inference Stack
- **whisper.cpp** — local ASR (speech-to-text), NEON-optimized for ARM64
- **piper** — local TTS (text-to-speech), neural voices
- **llama.cpp** — local LLM (TinyLlama 1.1B), offline-capable
- **SpeexDSP** — echo cancellation and noise suppression
- **WebRTC VAD** — voice activity detection with utterance boundary detection
- **BlueZ + bluez-alsa** — Bluetooth audio without PipeWire

## Phases

- **Phase 0** — Build host, Yocto environment, base image boots on Pi 5 ✅
  *The device turns on.*
- **Phase 1** — Custom layers, 11 stub services with D-Bus health checks, all running ✅
  *Every service is alive and talking.*
- **Phase 2** — sys-monitord real metrics, policy-engine JSON DSL evaluation ✅
  *The device knows its own health and can say no.*
- **Phase 3** — Broker implementations (fs, net, audio), broker-dispatchd routing + audit ✅
  *An agent can read a file, hit an API, and every action is logged.*
- **Phase 4** — inference-routerd with local/cloud routing based on real device metrics ✅
  *The router picks the right backend based on CPU, thermal, RAM, and network state.*
- **Phase 5** — Real cloud LLM (Anthropic Claude), agentd agent runtime, taskd, model-managerd ✅
  *You talk to it and it thinks, uses tools, and runs background tasks.*
- **Phase 6** — Voice pipeline (capture → AEC → VAD → ASR → TTS → playback) ✅
  *You talk to it and it talks back.*
- **Phase 7** — ui-web control plane (chat, tasks, permissions, system status) ✅
  *You open a browser and control everything from your phone.*
- **Phase 8** — Signed OTA updates with A/B rootfs rollback via RAUC ✅
  *It updates itself over the network and can't be bricked.*
- **Phase 9** — OCI container isolation for third-party tools
  *Anyone can write a tool and it can't escape its sandbox.*
- **Phase 10** — Hardening, integration tests, v0.1 acceptance criteria
  *It's reliable enough to ship.*
- **Phase 11** — PinePhone BSP layer, display/input optional, voice-first UX
  *It runs on a phone.*
- **Phase 12** — Custom hardware board bring-up, power management, suspend/wake
  *It runs on our hardware.*

## Build

```bash
# On build host (Lenovo Yoga)
cd ~/agentos/aos && git pull
cd ~/agentos && source poky/oe-init-build-env build

# Full SD card image (for first flash)
bitbake agentos-image-minimal

# OTA update bundle (for over-the-network updates)
bitbake agentos-bundle
```

## Flash (first time only)

```bash
# Find SD card device
lsblk

# Flash (replace /dev/sdX with your device)
bzcat ~/agentos/build/tmp/deploy/images/raspberrypi5/agentos-image-minimal-raspberrypi5.rootfs.wic.bz2 \
  | sudo dd of=/dev/sdX bs=4M status=progress conv=fsync
```

## OTA Update (no SD card swap)

```bash
# Copy bundle to Pi
scp ~/agentos/build/tmp/deploy/images/raspberrypi5/agentos-bundle-raspberrypi5-*.raucb root@192.168.1.44:/tmp/

# Install (writes to inactive slot)
ssh root@192.168.1.44 "rauc install /tmp/agentos-bundle-raspberrypi5-*.raucb"

# Reboot into new slot
ssh root@192.168.1.44 "reboot"

# Verify new slot is active
ssh root@192.168.1.44 "rauc status"
```

## Verify

```bash
ssh root@192.168.1.44

# 1. All 14 services running
for svc in sys-monitord auditor policy-engine audio-brokerd fs-brokerd net-brokerd \
  broker-dispatchd update-managerd agentd inference-routerd model-managerd taskd \
  voice-pipelined ui-web; do
  printf "%-20s %s\n" "$svc" "$(systemctl is-active $svc)"
done

# 2. RAUC slot status
rauc status

# 3. Web UI (from any browser on same network)
# http://192.168.1.44:8080

# 4. Set your Anthropic API key
vi /etc/agentos/inference.conf   # set cloud.api_key
busctl call org.agentos.InferenceRouterd /org/agentos/InferenceRouterd org.agentos.InferenceRouterd ReloadConfig

# 5. Chat with the agent (real LLM)
busctl call org.agentos.Agentd /org/agentos/Agentd org.agentos.Agentd Chat ss "" "Hello, what can you do?"

# 6. Voice pipeline: push-to-talk
busctl call org.agentos.VoicePipelined /org/agentos/VoicePipelined org.agentos.VoicePipelined PushToTalk
# (speak into mic)
busctl call org.agentos.VoicePipelined /org/agentos/VoicePipelined org.agentos.VoicePipelined Release

# 7. Check installed models
busctl call org.agentos.ModelManagerd /org/agentos/ModelManagerd org.agentos.ModelManagerd ListModels

# 8. Check audit log
busctl call org.agentos.Auditor /org/agentos/Auditor org.agentos.Auditor Query ssi "" "" 10
```
