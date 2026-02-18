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

## Phases

- **Phase 0** — Build host, Yocto environment, base image boots on Pi 5 ✅
- **Phase 1** — Custom layers, 11 stub services with D-Bus health checks, all running ✅
- **Phase 2** — sys-monitord real metrics, policy-engine YAML DSL evaluation
- **Phase 3** — Broker implementations (fs, net, audio), broker-dispatchd routing + audit
- **Phase 4** — inference-routerd with local/cloud routing, model-managerd
- **Phase 5** — agentd agent runtime, taskd lifecycle, tool execution pipeline
- **Phase 6** — Voice pipeline (capture → AEC → VAD → ASR → TTS → playback)
- **Phase 7** — ui-web control plane (chat, tasks, permissions, system status)
- **Phase 8** — Signed updates with A/B rootfs rollback
- **Phase 9** — OCI container isolation for third-party tools
- **Phase 10** — Hardening, integration tests, v0.1 acceptance criteria
- **Phase 11** — PinePhone BSP layer, display/input optional, voice-first UX
- **Phase 12** — Custom hardware board bring-up, power management, suspend/wake

## Build

```bash
# On build host (Lenovo Yoga)
cd ~/agentos
source poky/oe-init-build-env build
bitbake agentos-image-minimal
```

## Verify

```bash
ssh root@192.168.1.44
systemctl list-units --type=service | grep -E 'monitord|auditor|policy|brokerd|dispatchd|agentd|inference|taskd|ui-web'
busctl call org.agentos.SysMonitord /org/agentos/SysMonitord org.agentos.SysMonitord Health
```
