# Agent-Native OS Spec (v0.1) — OpenClaw-Inspired

---

## 0) Purpose & Inspiration

This OS is an agent-native operating system inspired by the OpenClaw model: agents are treated as first-class OS workloads, and the OS provides a structured, auditable, capability-governed environment for:

- tool execution
- memory/state
- long-running tasks
- voice interaction
- and local+cloud intelligence routing

The OS is designed to run on:

- headless devices (Wi-Fi only, BLE audio)
- phone-class devices (e.g., PinePhone)
- and future custom ultra-small hardware

No Android app compatibility is required.

---

## 1) Primary Goals

### 1.1 Functional goals

- Run an agent runtime as a system service.
- Provide a capability broker for all privileged resources.
- Provide a unified Inference Fabric:
  - on-device ASR/LLM/TTS where feasible
  - seamless cloud fallback when local compute is insufficient
- Provide voice interaction:
  - microphone input
  - speaker output
  - BLE earbuds/headsets
- Provide a web-based control plane UI usable from any phone/laptop.

### 1.2 Non-functional goals

- Strong isolation between:
  - the base OS
  - agent runtimes
  - tools/plugins
- Deterministic builds and reproducibility (Yocto).
- Signed updates with rollback.
- Full auditability of agent actions and tool usage.

---

## 2) Platform Assumptions (v0.1)

### 2.1 Reference platform

- Raspberry Pi 5
- Wi-Fi only
- Bluetooth LE + Bluetooth audio
- Basic audio input/output

### 2.2 Portability targets (v0.2+)

- PinePhone / phone-class Linux devices
- Ultra-small embedded Linux module (custom board)

---

## 3) System Architecture Overview

The OS is composed of the following planes:

### 3.1 Control Plane

- agent lifecycle
- task scheduling
- permissions
- updates
- logs and audit

### 3.2 Data Plane

- tool execution
- voice pipeline
- inference execution (local/cloud)

### 3.3 Trust Plane

- policy engine
- capability broker
- identity/attestation (later)

---

## 4) Inter-Service Communication

### 4.1 IPC mechanism

All inter-service communication uses **D-Bus (system bus)** as the control/metadata channel, with **Unix domain sockets** for streaming data paths.

Rationale:

- D-Bus integrates naturally with systemd service activation, is well-understood for capability negotiation, and supports introspection for debugging.
- Unix domain sockets provide zero-copy-capable, low-latency streaming for audio and inference payloads, which D-Bus is not designed for.

### 4.2 Channel assignments

| Path | Mechanism | Format |
|---|---|---|
| Policy queries (`agentd` → `policy-engine`) | D-Bus method call | Structured request/response |
| Capability requests (`agentd` → broker dispatch) | D-Bus method call | Structured request/response |
| Audio capture stream (`audio-brokerd` → voice pipeline) | Unix socket (AF_UNIX, SOCK_STREAM) | Raw PCM frames, 16kHz 16-bit mono |
| Audio playback stream (TTS → `audio-brokerd`) | Unix socket | Raw PCM or Opus frames |
| Inference request/response (`inference-routerd` ↔ backends) | Unix socket | Length-prefixed JSON + binary payload |
| Audit event emission (all services → `auditor`) | D-Bus signal (fire-and-forget) | Structured JSON event |
| Metrics emission (all services → `sys-monitord`) | D-Bus signal or `/run/agentos/metrics/` shared memory | Prometheus exposition format |

### 4.3 Sandboxing compatibility

- D-Bus policy files restrict which services can call which interfaces.
- Unix sockets are created by `brokerd`/sub-brokers and passed as file descriptors to sandboxed services, so sandboxed processes never need filesystem access to create their own sockets.
- For containerized tools, sockets are bind-mounted into the container namespace.

### 4.4 Voice pipeline latency budget

The full voice loop (capture → VAD → ASR → LLM → TTS → playback) has a target end-to-end latency of **< 2000ms** for local-only paths and **< 4000ms** for cloud-assisted paths. The IPC overhead budget for the pipeline is **< 20ms total** across all hops.

---

## 5) Core Services (systemd units)

### 5.1 Broker Architecture — Federated Brokers

The original monolithic `brokerd` is replaced with a **federated broker architecture**: a thin dispatch layer backed by domain-specific brokers.

#### 5.1.1 broker-dispatchd — Capability Dispatch (required)

Role:

- Single entry point for all capability requests from agents and tools.
- Routes requests to the appropriate domain broker after policy check.
- Does **not** own any hardware directly.

Behavior:

1. Receives capability request via D-Bus.
2. Calls `policy-engine` with the request + principal identity.
3. On allow: forwards to the relevant domain broker.
4. On deny: returns denial + reason to caller.
5. Emits audit event regardless of outcome.

#### 5.1.2 audio-brokerd — Audio & Bluetooth Broker (required)

Owns:

- Microphone capture (ALSA/PipeWire)
- Audio playback routing
- Bluetooth pairing and connection management (via BlueZ)
- Echo cancellation and noise suppression (see §9.5)

Isolation:

- Runs as a dedicated user (`_audio-broker`).
- Holds `CAP_NET_ADMIN` (for BLE) and audio group membership.
- No other broker has audio device access.

#### 5.1.3 fs-brokerd — Filesystem Broker (required)

Owns:

- Scoped filesystem access for agents and tools.
- Maintains a chroot or bind-mount jail per tool scope.

Isolation:

- Runs as a dedicated user (`_fs-broker`).
- Only process with write access to agent data directories.

#### 5.1.4 net-brokerd — Network Egress Broker (required)

Owns:

- All outbound network connections for tools and inference.
- Enforces per-tool egress allowlists.
- Manages cloud inference endpoint connections for `inference-routerd`.

Isolation:

- Runs in a network namespace; is the only service with external egress.
- All other services have `RestrictAddressFamilies=` or equivalent; they cannot open sockets directly.
- Tools requiring network access receive a proxied connection, never raw socket access.

### 5.2 policy-engine — Policy & Consent (required)

Role:

- Decide whether a request is allowed, denied, or requires user consent.

Inputs:

- requesting principal (agent/tool identity)
- requested capability
- request metadata (privacy class, scope, duration)
- device state (offline, battery, etc.)
- user policy configuration

Outputs:

- allow / deny
- allow-with-constraints (rate limit, time bound, scope bound)

#### 5.2.1 Policy language

Policies are defined in a **declarative YAML DSL** evaluated by the policy engine. The DSL is deliberately simple for v0.1, with a migration path to OPA/Rego if complexity warrants it in later versions.

Policy file structure:

```yaml
# /etc/agentos/policies/default.yaml
version: 1

defaults:
  action: deny  # deny-by-default

rules:
  - name: allow-agent-local-inference
    match:
      principal: "agent:*"
      capability: "inference.local"
    action: allow

  - name: cloud-inference-requires-wifi
    match:
      principal: "agent:*"
      capability: "inference.cloud"
    conditions:
      - device.network == "wifi"
      - device.battery > 20
    action: allow

  - name: tool-network-scoped
    match:
      principal: "tool:web-search"
      capability: "network.egress"
    action: allow
    constraints:
      hosts: ["api.search-provider.com"]
      rate_limit: "10/min"
      duration: session

  - name: mic-requires-consent
    match:
      capability: "audio.capture"
    action: prompt
    prompt_message: "Allow {principal} to access the microphone?"
    remember: session

  - name: deny-all-secret-data-cloud
    match:
      privacy_class: secret
      capability: "inference.cloud"
    action: deny
```

Evaluation order: rules are evaluated top-to-bottom; first match wins. `defaults.action` applies if no rule matches.

The web UI (§5.8) exposes a visual editor for these policies and a dry-run simulator for testing policy outcomes.

### 5.3 agentd — Agent Runtime Host (required)

Role:

- Runs one or more agents as managed workloads.
- Maintains agent session state.
- Coordinates tasks, memory, tool calls.

Constraints:

- agentd itself is minimally privileged.
- agentd cannot access devices directly; must go through `broker-dispatchd`.

### 5.4 taskd — Long-Running Task Supervisor (required)

Role:

- Manage background jobs such as:
  - monitoring
  - scheduled tasks
  - long tool workflows
  - "watch and alert" tasks

Features:

- restart policies
- resource budgets per task
- task audit events

### 5.5 inference-routerd — Inference Fabric Router (required)

Role:

- Single entry point for:
  - ASR
  - LLM inference
  - TTS
  - embeddings (optional in v0.1)

Backends:

- local inference backend(s)
- cloud inference backend(s)

Routing decision:

- based on policy + budgets + device state (fed by `sys-monitord`, see §5.9)

### 5.6 model-managerd — Local Model Manager (required if local inference exists)

Role:

- Install/update/remove models
- Verify signatures
- Manage storage quotas
- Publish available model inventory to `inference-routerd`

### 5.7 auditor — Audit Log Service (required)

Role:

- Immutable append-only log of:
  - tool calls
  - permission grants/denials
  - inference routing decisions
  - network egress events
  - update events

Output:

- queryable API for UI + debugging

### 5.8 ui-web — Web Control Plane (required)

Role:

- Primary user interaction surface in v0.1.
- Runs locally on-device.
- Accessible from another device via browser.

Pages:

- Chat interface
- Task timeline
- Permissions (with policy editor and dry-run simulator)
- Inference routing visibility
- System status
- Audit log viewer

### 5.9 sys-monitord — System Monitor Service (required)

Role:

- Centralized collector for device health metrics.
- Provides real-time and recent-history data to other services.

Collects:

- CPU utilization (per-core and aggregate)
- RAM usage (total, available, per-cgroup)
- Thermal zone readings (polled every 2s from `/sys/class/thermal/`)
- Battery state and charge level (when applicable)
- Disk I/O and free space
- Network link state (Wi-Fi signal, connected/disconnected)
- Bluetooth connection state

Interfaces:

- D-Bus properties interface for point-in-time queries (used by `inference-routerd` for routing decisions).
- Shared memory ring buffer at `/run/agentos/metrics/` for high-frequency consumers.
- Emits D-Bus signals on threshold crossings (e.g., thermal throttle, low battery, disk full).

Polling and freshness:

- Thermal: every 2 seconds.
- CPU/RAM: every 5 seconds.
- Battery: every 30 seconds.
- Network/BLE state: event-driven (netlink, BlueZ signals).

---

## 6) Identity & Principal Model

### 6.1 Principals

Every action is attributed to a principal:

- `system`
- `agent:<id>`
- `tool:<id>`
- `user:<id>` (v0.1 may be single-user)

### 6.2 Execution identities

For v0.1, the isolation model is pinned as follows:

| Workload | Isolation mechanism | Rationale |
|---|---|---|
| Core services (`policy-engine`, brokers, `auditor`, etc.) | systemd hardening (see §12.2) | Trusted code; container overhead unnecessary. |
| Agent runtime (`agentd` + loaded agents) | Dedicated Linux user (`_agentd`) + systemd namespace isolation | Agents are semi-trusted; need broker access but not device access. |
| Built-in tools (shipped with OS) | Dedicated Linux user per tool + systemd sandboxing | Moderate trust; known code, but principle of least privilege applies. |
| Third-party tools (installed later) | **OCI container** (via `podman` or `crun`) | Low trust; full filesystem and network isolation required. Sockets bind-mounted in. |

All privileged actions require broker mediation regardless of isolation tier.

---

## 7) Capability Model (OpenClaw-aligned)

### 7.1 Capability categories

- `audio.capture`
- `audio.playback`
- `bluetooth.pair`
- `bluetooth.connect`
- `network.egress`
- `fs.read:<scope>`
- `fs.write:<scope>`
- `inference.local`
- `inference.cloud`
- `model.install`
- `task.create`
- `task.control`

### 7.2 Capability request metadata

Each request includes:

- `purpose` (string)
- `privacy_class`: `public` | `private` | `secret`
- `duration`: `once` | `session` | `timebound`
- `scope` (e.g. directory, hostname allowlist)

---

## 8) Inference Fabric Spec

### 8.1 Unified API

All inference requests use one API surface:

- `asr.transcribe(audio_stream, opts) -> text`
- `llm.infer(prompt, opts) -> response`
- `tts.speak(text, opts) -> audio_stream`
- `embed(text, opts) -> vector` (optional)

### 8.2 Routing policy (v0.1)

Routing chooses local vs cloud based on:

**Hard constraints:**

- policy allows cloud?
- network available?
- model installed locally?

**Soft constraints** (sourced from `sys-monitord`):

- latency budget
- compute headroom: CPU load < 80%, available RAM > 256MB (configurable thresholds)
- thermal state: if any zone exceeds `trip_point_0`, prefer cloud
- battery state: if < 20%, prefer cloud to conserve power
- request size: prompts > 2048 tokens prefer cloud if local model is < 7B params

### 8.3 Required transparency

Every decision must emit an audit event:

- `inference.route.selected`
  - `backend`: local/cloud
  - `reason_codes` (enumerated)
  - `latency_estimate`
  - `cost_estimate` (cloud)
  - `privacy_decision_summary`
  - `sys_monitor_snapshot` (CPU, thermal, battery at decision time)

### 8.4 Seamless fallback behavior

- **ASR:** local-first; fallback to cloud on:
  - timeouts (> 5s for a 10s utterance)
  - repeated low confidence (< 0.6 on 3 consecutive segments)
  - device under heavy load (CPU > 90% sustained)
- **LLM:** local-first for short prompts (< 512 tokens) if local model exists; otherwise cloud.
- **TTS:** local-first; cloud fallback if local latency exceeds 3× realtime factor.

---

## 9) Voice System Spec

### 9.1 Audio capture

Supported inputs:

- onboard mic
- USB mic
- BLE headset mic (if supported)

### 9.2 Audio output

Supported outputs:

- speaker
- wired headset
- BLE earbuds/headset

### 9.3 Voice pipeline

Stages:

1. Capture
2. Echo cancellation + noise suppression
3. VAD
4. ASR
5. Agent inference
6. TTS
7. Playback

### 9.4 Interaction modes (v0.1)

- push-to-talk (button or UI press)
- no wake word requirement in v0.1

### 9.5 Echo cancellation and noise suppression

For speaker+mic configurations (non-headset), echo cancellation is **required** to prevent the TTS output from being re-captured as input.

v0.1 implementation:

- Use **PipeWire's built-in AEC module** (`libpipewire-module-echo-cancel`) backed by the WebRTC AEC3 algorithm.
- Noise suppression via the WebRTC NS module or `speexdsp` as fallback.
- AEC is managed by `audio-brokerd`, which configures the PipeWire graph on startup and when audio routing changes (e.g., switching from speaker to BLE headset disables AEC since the headset handles it).

### 9.6 BLE audio requirements (v0.1)

- Codec: LC3 (LE Audio) preferred; SBC fallback for classic Bluetooth headsets.
- Target round-trip audio latency: < 200ms (codec + transport).
- Reconnection: `audio-brokerd` must automatically reconnect to the last paired device on boot and on BLE link loss, with exponential backoff (1s, 2s, 4s, max 30s).
- Pairing is initiated via the web UI or a physical button (if available on hardware).

---

## 10) Error Recovery & Degradation

### 10.1 Design principle

The system follows a **deny-by-default, degrade-gracefully** posture. If a component fails, the system continues operating at reduced capability rather than halting entirely.

### 10.2 Per-service failure behavior

| Service | On crash | Degradation behavior |
|---|---|---|
| `broker-dispatchd` | systemd auto-restart (3 attempts, 5s apart) | During downtime: all capability requests are **denied**. Agents see "broker unavailable" errors. Voice pipeline pauses. |
| `audio-brokerd` | systemd auto-restart | During downtime: no audio capture or playback. Web UI chat remains functional. |
| `net-brokerd` | systemd auto-restart | During downtime: no network egress. Inference falls back to local-only. Tools requiring network fail gracefully. |
| `fs-brokerd` | systemd auto-restart | During downtime: no filesystem access for tools. Agent memory reads from cache if available. |
| `policy-engine` | systemd auto-restart | During downtime: `broker-dispatchd` applies **deny-all** (never open-fail). |
| `agentd` | systemd auto-restart; session state persisted to disk every 30s | During downtime: no agent responses. Voice pipeline discards captured audio. Web UI shows "agent restarting" status. |
| `inference-routerd` | systemd auto-restart | During downtime: agent cannot perform inference. Queued requests are retried on recovery (up to 30s TTL). |
| `sys-monitord` | systemd auto-restart | During downtime: `inference-routerd` uses conservative defaults (assume high load → prefer cloud). |
| `auditor` | systemd auto-restart | During downtime: services buffer audit events in memory (ring buffer, 1000 events max). Flushed on recovery. Other services are **not** blocked by auditor unavailability. |
| `taskd` | systemd auto-restart | During downtime: no new tasks. Running tasks with their own processes continue; orphaned tasks are re-adopted on restart. |
| `ui-web` | systemd auto-restart | During downtime: no web UI. Voice interaction continues if other services are healthy. |

### 10.3 Cascading failure protections

- **Circuit breaker on cloud inference:** If cloud requests fail 5 times in 60 seconds, `inference-routerd` stops attempting cloud for 120 seconds and logs a `circuit_breaker.open` audit event. The breaker auto-closes after the cooldown.
- **Memory pressure:** If system available memory drops below 128MB, `sys-monitord` emits a `memory.critical` signal. `agentd` sheds non-essential tasks and `inference-routerd` refuses new local inference requests until memory recovers.
- **Thermal shutdown prevention:** If any thermal zone exceeds `critical` trip point, `sys-monitord` emits `thermal.critical`. All local inference is suspended; only cloud paths remain available.

### 10.4 Health check protocol

Every core service exposes a D-Bus method `org.agentos.<service>.Health()` returning:

- `status`: `healthy` | `degraded` | `unhealthy`
- `details`: human-readable string
- `uptime_seconds`: time since last restart

`ui-web` polls these every 10 seconds and displays aggregate system health.

---

## 11) Observability

### 11.1 Metrics

- ASR latency (local vs cloud)
- LLM latency (local vs cloud)
- CPU/RAM/thermal state (from `sys-monitord`)
- audio routing state
- BLE connection state
- task counts and durations
- policy evaluation latency
- broker request rate and error rate

### 11.2 Logs

- structured JSON logs for all core services
- audit log is separate from general logs
- log rotation: 50MB per service, 3 rotations retained

---

## 12) Security Baseline (v0.1)

### 12.1 Isolation

- agents/tools cannot access devices directly
- all device access through `broker-dispatchd` → domain brokers

### 12.2 Sandboxing

All core services use the following systemd hardening directives (at minimum):

```ini
[Service]
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
NoNewPrivileges=yes
RestrictSUIDSGID=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
SystemCallFilter=@system-service
CapabilityBoundingSet=<per-service allowlist>
```

Third-party tools run in OCI containers with:

- read-only rootfs
- no network (network provided via proxied socket from `net-brokerd`)
- no device access
- cgroup resource limits (CPU, memory)

### 12.3 Network controls

- egress allowlist per tool (enforced by `net-brokerd`)
- cloud inference endpoints treated as privileged destinations

---

## 13) Update System (v0.1) — Implemented

### 13.1 Implementation

- **RAUC** (Robust Auto-Update Controller) with A/B rootfs and signed bundles
- **U-Boot** bootloader backend with RAUC-aware boot script
- **Partition layout**: boot (vfat 100MB), rootfsA (ext4 2GB), rootfsB (ext4 2GB), data (ext4 4GB)
- **Persistent /data partition**: configs, models, logs, and RAUC state survive rootfs updates
- **Bundle signing**: self-signed CA + signing keypair, RAUC verifies bundle signatures before install

### 13.2 Boot script (A/B slot selection)

The U-Boot boot script (`boot.cmd.in`) implements RAUC slot selection:

1. Reads `BOOT_ORDER`, `BOOT_A_LEFT`, `BOOT_B_LEFT` from U-Boot environment
2. Selects first slot with remaining boot attempts, decrements counter
3. Appends `root=/dev/mmcblk0p2` or `p3` and `rauc.slot=A` or `B` to kernel bootargs
4. On no valid slot: resets counters and reboots (recovery)

### 13.3 update-managerd service

D-Bus service (`org.agentos.UpdateManagerd`) wrapping RAUC's API:

- **Install**: triggers async bundle installation, tracks progress via signals
- **MarkGood**: marks current slot as good (prevents rollback)
- **Auto mark-good**: 60 seconds after boot, checks Health() on all 13 other services; if all healthy, marks slot good automatically
- **Rollback detection**: compares booted slot vs expected slot file (`/data/rauc/expected-slot`); emits `update.rollback` audit event if mismatch detected

### 13.4 OTA workflow

```
edit on Mac → push → pull on Yoga → bitbake agentos-bundle →
scp .raucb to Pi → rauc install → reboot → boots new slot
```

### 13.5 Persistent data (bind mounts)

`agentos-data-mounts` oneshot service runs before D-Bus, bind-mounting:

- `/data/agentos/log` → `/var/log/agentos`
- `/data/agentos/data` → `/var/lib/agentos/data`
- `/data/agentos/models` → `/var/lib/agentos/models`
- `/data/agentos/config` → `/etc/agentos`
- `/data/rauc` — RAUC status and expected slot tracking

### 13.6 Audit events

- `update.verified` — bundle signature verified during install
- `update.applied` — install completed, new slot written
- `update.rollback` — booted slot differs from expected (boot counter exhausted)

---

## 14) Yocto Implementation Plan (v0.1)

### 14.1 Layers

- `meta-raspberrypi` (BSP — upstream community layer)
- `meta-agentos-core` (base OS, brokers, policy engine, sys-monitord, auditor, update-managerd, data-mounts)
- `meta-agentos-agent` (agent runtime, tools, inference-routerd, voice pipeline, UI)
- `meta-agentos-bsp-rpi` (Pi-specific RAUC plumbing: A/B partition layout, boot script, fstab, bundle recipe)
- `meta-rauc` (RAUC update framework — upstream)
- `meta-lts-mixins` (U-Boot for Pi 5 — upstream)

### 14.2 Images

- `agentos-image-minimal`
- `agentos-image-dev` (debugging, profiling tools)

### 14.3 QEMU parity

- same OS stack must run in QEMU (`qemux86-64` or `qemuarm64`)
- voice pipeline uses a virtual audio device in QEMU; APIs remain identical
- `audio-brokerd` detects QEMU environment and stubs BLE interfaces

---

## 15) Porting Strategy (v0.2+)

### 15.1 Phone path (PinePhone)

- new BSP layer
- display/input stack optional
- reuse broker/policy/agent/inference unchanged

### 15.2 Ultra-small path (custom module)

- new BSP layer
- power management and suspend/wake become first-class
- reuse inference fabric and voice pipeline unchanged

---

## 16) Definition of Done for v0.1

A v0.1 system is complete when all of the following acceptance criteria pass:

| # | Criterion | Test |
|---|---|---|
| 1 | Boots on Raspberry Pi 5 | System reaches `multi-user.target` within 60 seconds of power-on. |
| 2 | Connects to Wi-Fi | Connects to a configured WPA2 network and obtains an IP address within 30 seconds of boot. |
| 3 | BLE audio pairing | Pairs with a BLE headset via web UI; audio playback is audible with < 200ms perceptible latency. |
| 4 | BLE audio reconnection | After power-cycling the headset, the system reconnects within 30 seconds without user intervention. |
| 5 | Voice capture and transcription | A spoken sentence is captured, passed through AEC/NS, and transcribed via the ASR pipeline with WER < 20% on a standard test set (quiet room). |
| 6 | Local-first inference with cloud fallback | With a local model loaded, a short prompt (< 512 tokens) is routed locally. With local model removed, the same prompt is routed to cloud. Both produce valid responses. |
| 7 | Inference routing audit | Both routing decisions in test #6 produce `inference.route.selected` audit events with correct backend and reason codes. |
| 8 | Web UI functional | From a laptop browser on the same network: chat sends a message and receives an agent response; task timeline shows at least one task; permissions page renders current policies. |
| 9 | Tool call audit | A tool invocation (e.g., filesystem read) produces an audit log entry with principal, capability, policy decision, and timestamp. |
| 10 | Policy deny-by-default | A request for an unconfigured capability is denied. A request matching a `deny` rule is denied. Both produce audit entries. |
| 11 | Signed update + rollback | An update image with a valid signature is applied, system reboots into new rootfs. An update with an invalid signature is rejected. After a simulated boot failure, the system rolls back to the previous rootfs. |
| 12 | Degradation on service failure | Killing `policy-engine` causes all capability requests to be denied (not allowed). Killing `agentd` leaves the web UI showing "agent restarting". Both services auto-recover within 15 seconds. |
| 13 | Echo cancellation | With speaker output active, the system does not re-transcribe its own TTS output as user input. |

---

## Appendix A: Service Dependency Graph

```
ui-web
  ├── agentd
  │     ├── broker-dispatchd
  │     │     ├── policy-engine
  │     │     ├── audio-brokerd
  │     │     ├── fs-brokerd
  │     │     └── net-brokerd
  │     ├── inference-routerd
  │     │     ├── net-brokerd (for cloud)
  │     │     ├── sys-monitord (for routing decisions)
  │     │     └── model-managerd (for local model inventory)
  │     └── taskd
  └── update-managerd → RAUC (A/B rootfs)
agentos-data-mounts (oneshot, Before=dbus.service; bind-mounts /data)
auditor (receives signals from all services; no hard dependency)
sys-monitord (independent; no dependencies on other agentos services)
```

---

## Appendix B: Audit Event Catalog (v0.1)

| Event | Emitted by | Payload |
|---|---|---|
| `capability.requested` | `broker-dispatchd` | principal, capability, metadata |
| `capability.allowed` | `broker-dispatchd` | principal, capability, constraints |
| `capability.denied` | `broker-dispatchd` | principal, capability, reason |
| `capability.prompted` | `broker-dispatchd` | principal, capability, prompt text |
| `inference.route.selected` | `inference-routerd` | backend, reason codes, latency est, cost est, sys snapshot |
| `inference.circuit_breaker.open` | `inference-routerd` | backend, failure count, cooldown duration |
| `inference.circuit_breaker.close` | `inference-routerd` | backend |
| `tool.invoked` | `agentd` | tool ID, arguments (redacted if private), principal |
| `tool.completed` | `agentd` | tool ID, duration, success/failure |
| `network.egress` | `net-brokerd` | destination, principal, bytes |
| `model.installed` | `model-managerd` | model ID, size, signature status |
| `model.removed` | `model-managerd` | model ID |
| `update.downloaded` | `update-managerd` | source path, size |
| `update.verified` | `update-managerd` | progress percentage |
| `update.applied` | `update-managerd` | previous slot, new slot |
| `update.rollback` | `update-managerd` | from slot, to slot, reason |
| `system.thermal.critical` | `sys-monitord` | zone, temperature |
| `system.memory.critical` | `sys-monitord` | available MB |
| `service.health.changed` | any service | service, old status, new status |