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
  *The device turns on.*
- **Phase 1** — Custom layers, 11 stub services with D-Bus health checks, all running ✅
  *Every service is alive and talking.*
- **Phase 2** — sys-monitord real metrics, policy-engine YAML DSL evaluation
  *The device knows its own health and can say no.*
- **Phase 3** — Broker implementations (fs, net, audio), broker-dispatchd routing + audit
  *An agent can read a file, hit an API, and every action is logged.*
- **Phase 4** — inference-routerd with local/cloud routing, model-managerd
  *You ask a question and get an answer — local or cloud, automatically.*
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
