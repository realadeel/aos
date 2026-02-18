# AgentOS

An agent-native operating system built with Yocto. Designed to run on phones and ultra-small hardware — starting with Raspberry Pi 5, then PinePhone, then custom boards.

Agents are first-class OS workloads. The OS provides structured, auditable, capability-governed tool execution, memory, long-running tasks, voice interaction, and local+cloud inference routing. No Android. No app compatibility layers. Just agents, tools, and a voice-first interface.

## Architecture

```
ui-web → agentd → broker-dispatchd → policy-engine
                                    → audio-brokerd
                                    → fs-brokerd
                                    → net-brokerd
               → inference-routerd  → net-brokerd
                                    → sys-monitord
         → taskd
auditor (receives signals from all)
```

All IPC via D-Bus (control) + Unix domain sockets (streaming). Every service runs as a dedicated user with systemd sandboxing. Deny-by-default policy engine governs all capability requests.

## Current Status

**Phases 0–4 complete.** The full service graph is running on Pi 5 with real implementations:

- **sys-monitord** — live CPU/RAM/thermal/disk/network metrics from `/proc` and `/sys`
- **policy-engine** — evaluates capability requests against declarative rules, deny-by-default
- **auditor** — append-only JSON audit log at `/var/log/agentos/audit.log`
- **broker-dispatchd** — routes capability requests through policy → broker → audit
- **fs-brokerd** — scoped filesystem access with path traversal protection
- **net-brokerd** — HTTP egress proxy with per-host tracking (allowlist ready)
- **audio-brokerd** — audio device state and volume control (ALSA, graceful fallback)
- **inference-routerd** — routes inference requests local/cloud based on real device metrics, circuit breaker on cloud failures. Backends are simulated in v0.1 (no LLM API wired yet).
- **agentd, taskd, ui-web** — running as stubs, real implementations in Phase 5+

## Phases

- **Phase 0** — Build host, Yocto environment, base image boots on Pi 5 ✅
  *The device turns on.*
- **Phase 1** — Custom layers, 11 stub services with D-Bus health checks, all running ✅
  *Every service is alive and talking.*
- **Phase 2** — sys-monitord real metrics, policy-engine YAML DSL evaluation ✅
  *The device knows its own health and can say no.*
- **Phase 3** — Broker implementations (fs, net, audio), broker-dispatchd routing + audit ✅
  *An agent can read a file, hit an API, and every action is logged.*
- **Phase 4** — inference-routerd with local/cloud routing ✅
  *Routing works end-to-end — backends are next.*
- **Phase 5** — agentd agent runtime, taskd lifecycle, tool execution pipeline
  *An agent can think, use tools, and run tasks in the background.*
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

# 1. All 11 services running
systemctl list-units --type=service | grep -E 'monitord|auditor|policy|brokerd|dispatchd|agentd|inference|taskd|ui-web'

# 2. Real system metrics
busctl call org.agentos.SysMonitord /org/agentos/SysMonitord org.agentos.SysMonitord GetAll

# 3. Policy: deny an unknown tool
busctl call org.agentos.PolicyEngine /org/agentos/PolicyEngine org.agentos.PolicyEngine Evaluate sss "tool:unknown" "network.egress" "{}"

# 4. Policy: allow agent local inference
busctl call org.agentos.PolicyEngine /org/agentos/PolicyEngine org.agentos.PolicyEngine Evaluate sss "agent:default" "inference.local" "{}"

# 5. Audit: log an event and query it back
busctl call org.agentos.Auditor /org/agentos/Auditor org.agentos.Auditor LogEvent s '{"event":"test","principal":"user:admin"}'
busctl call org.agentos.Auditor /org/agentos/Auditor org.agentos.Auditor Query ssi "" "" 10

# 6. Full pipeline: capability request through dispatch → policy → broker → audit
busctl call org.agentos.BrokerDispatchd /org/agentos/BrokerDispatchd org.agentos.BrokerDispatchd RequestCapability ssss "agent:default" "inference.local" "{}" "{}"

# 7. Inference routing: preview what route would be chosen
busctl call org.agentos.InferenceRouterd /org/agentos/InferenceRouterd org.agentos.InferenceRouterd GetRoutePreview

# 8. Inference routing: submit a request
busctl call org.agentos.InferenceRouterd /org/agentos/InferenceRouterd org.agentos.InferenceRouterd Infer sss "llm" "Hello world" "{}"
```
