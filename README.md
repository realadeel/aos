# AgentOS

An agent-native operating system built with Yocto. Designed to run on phones and ultra-small hardware — starting with Raspberry Pi 5, then PinePhone, then custom boards.

Agents are first-class OS workloads. The OS provides structured, auditable, capability-governed tool execution, memory, long-running tasks, voice interaction, and local+cloud inference routing. No Android. No app compatibility layers. Just agents, tools, and a voice-first interface.

## Architecture

```
ui-web → agentd → broker-dispatchd → policy-engine
                                    → audio-brokerd
                                    → fs-brokerd
                                    → net-brokerd
               → inference-routerd  → net-brokerd (→ Anthropic API)
                                    → sys-monitord
                                    → model-managerd
         → taskd
auditor (receives events from all services)
```

All IPC via D-Bus (control) + Unix domain sockets (streaming). Every service runs as a dedicated user with systemd sandboxing. Deny-by-default policy engine governs all capability requests. All 15 audit event types from the spec are emitted.

## Current Status

**Phases 0–5 complete.** 12 services running on Pi 5 with real implementations:

- **sys-monitord** — live CPU/RAM/thermal/disk/network metrics from `/proc` and `/sys`, emits audit events on threshold crossings
- **policy-engine** — evaluates capability requests against declarative JSON rules, deny-by-default, first-match-wins
- **auditor** — append-only JSON lines audit log at `/var/log/agentos/audit.log` with rotation and in-memory ring buffer
- **broker-dispatchd** — routes capability requests through policy → broker → audit, handles user consent flow
- **fs-brokerd** — scoped filesystem access with path traversal protection
- **net-brokerd** — HTTP egress proxy with per-host tracking, emits `network.egress` audit events
- **audio-brokerd** — audio device state and volume control (ALSA, graceful fallback)
- **inference-routerd** — routes inference to cloud (Anthropic Claude) via net-brokerd, queries model-managerd for local models, circuit breaker on cloud failures, config from `/etc/agentos/inference.conf`
- **model-managerd** — local model inventory with manifest persistence, capability queries for inference routing
- **agentd** — full agent runtime: multi-turn conversations, session management, tool use loop (fs, network, system status) via broker-dispatchd, audit events per Appendix B
- **taskd** — task supervisor: create/list/cancel/pause/resume, oneshot/scheduled/agent task types, retry with exponential backoff
- **ui-web** — stub (real implementation in Phase 7)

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
- **Phase 6** — Voice pipeline (capture → AEC → VAD → ASR → TTS → playback)
  *You talk to it and it talks back.*
- **Phase 7** — ui-web control plane (chat, tasks, permissions, system status)
  *You open a browser and control everything from your phone.*
- **Phase 8** — Signed updates with A/B rootfs rollback
  *It updates itself and can't be bricked.*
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
bitbake agentos-image-minimal
```

## Flash

```bash
# Find SD card device
lsblk

# Flash (replace /dev/sdX with your device)
bzcat ~/agentos/build/tmp/deploy/images/raspberrypi5/agentos-image-minimal-raspberrypi5.rootfs.wic.bz2 \
  | sudo dd of=/dev/sdX bs=4M status=progress conv=fsync
```

## Verify

```bash
ssh root@192.168.1.44

# 1. All 12 services running
systemctl list-units --type=service | grep -E 'monitord|auditor|policy|brokerd|dispatchd|agentd|inference|taskd|model-manager|ui-web'

# 2. Health checks
for svc in SysMonitord Auditor PolicyEngine AudioBrokerd FsBrokerd NetBrokerd BrokerDispatchd InferenceRouterd ModelManagerd Agentd Taskd; do
  echo -n "$svc: "
  busctl call org.agentos.$svc /org/agentos/$svc org.agentos.$svc Health
done

# 3. Set your Anthropic API key
vi /etc/agentos/inference.conf   # set cloud.api_key
busctl call org.agentos.InferenceRouterd /org/agentos/InferenceRouterd org.agentos.InferenceRouterd ReloadConfig

# 4. Chat with the agent (real LLM)
busctl call org.agentos.Agentd /org/agentos/Agentd org.agentos.Agentd Chat ss "" "Hello, what can you do?"

# 5. Continue a conversation (use the session_id from above)
busctl call org.agentos.Agentd /org/agentos/Agentd org.agentos.Agentd Chat ss "SESSION_ID" "Check the system status"

# 6. Create a background task
busctl call org.agentos.Taskd /org/agentos/Taskd org.agentos.Taskd CreateTask sss "greeting" "agent" '{"prompt":"Say hello in 3 languages"}'

# 7. Check audit log
busctl call org.agentos.Auditor /org/agentos/Auditor org.agentos.Auditor Query ssi "" "" 10
```
