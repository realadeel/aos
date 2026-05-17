<p align="center">
  <h1 align="center">aOS</h1>
  <p align="center">An agent-native operating system for edge hardware</p>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue.svg" alt="License" /></a>
  <img src="https://img.shields.io/badge/tests-114%20passed-brightgreen.svg" alt="Tests" />
  <img src="https://img.shields.io/badge/yocto-scarthgap-green.svg" alt="Yocto" />
</p>

---

aOS is a Linux distribution built from scratch with [Yocto](https://www.yoctoproject.org/). There are no apps. An AI agent is the only interface to the hardware. You talk to it, or you type to it, and it uses governed tools to act on your behalf. Every action goes through a policy engine and gets audit-logged.

The system is modular. Services communicate over D-Bus and degrade gracefully when absent. Voice, audio, display, and local inference are all optional. A headless board with no mic and no screen still runs the agent over a network API. A device with a mic and speaker gets a full voice pipeline. The system grows into whatever hardware it runs on.

Inference runs locally by default using [llama.cpp](https://github.com/ggml-org/llama.cpp), with [piper](https://github.com/rhasspy/piper) available for text-to-speech output. Cloud APIs are available as a fallback or override. The current local LLM is Phi-4-mini-instruct 3.8B for development purposes. Models are swappable at runtime. Drop in a different GGUF and a `model.json` and `model-managerd` picks it up. The same applies to cloud backends. The routing layer does not care what is behind it.

I wanted a phone OS that isn't Android or iOS. Not a fork, not a skin, not a compatibility layer on top of someone else's decisions. aOS is a Linux distribution built from scratch where an AI agent replaces the app model entirely. It runs on a Raspberry Pi 5 today. The long-term goal is custom mobile hardware.

## Architecture

```
┌──────────────────────────────────────────────────────┐
│  Interfaces (all optional)                           │
│  voice · web UI · D-Bus API                          │
├──────────────────────────────────────────────────────┤
│  Agent                                               │
│  agentd — sessions, tools, memory, tasks             │
├──────────────────┬───────────────────────────────────┤
│  Inference       │  Capability Brokers               │
│  local-first     │  policy engine → fs · net · audio │
│  llama.cpp       │  auditor (append-only log)        │
│  whisper.cpp     │                                   │
│  piper           │                                   │
│  cloud fallback  │                                   │
├──────────────────┴───────────────────────────────────┤
│  Platform                                            │
│  sys-monitord · RAUC OTA · persistent /data          │
└──────────────────────────────────────────────────────┘
```

All IPC is D-Bus for control and Unix domain sockets for streaming audio. Each service runs as a dedicated system user with systemd sandboxing.

## Services

| Service | Description |
|---------|-------------|
| **sys-monitord** | CPU, RAM, thermal, disk, and network metrics from `/proc` and `/sys` |
| **policy-engine** | Declarative JSON rules, deny-by-default, first-match-wins evaluation |
| **auditor** | Append-only JSON lines log with rotation and in-memory ring buffer |
| **broker-dispatchd** | Routes capability requests through policy, broker, then audit |
| **fs-brokerd** | Scoped filesystem access with path traversal protection |
| **net-brokerd** | HTTP egress proxy with per-host tracking |
| **audio-brokerd** | ALSA streaming, BLE audio, device management, volume control |
| **inference-routerd** | Routes to local or cloud backends with circuit breaker and fallback |
| **model-managerd** | Local model inventory with auto-registration and capability queries |
| **agentd** | Agent runtime with multi-turn sessions, tool use, and persistent SQLite memory |
| **taskd** | Task supervisor with oneshot, scheduled, and agent task types |
| **voice-pipelined** | Optional voice input adapter with AEC, noise suppression, VAD, push-to-talk, and continuous listening |
| **update-managerd** | RAUC wrapper with auto mark-good, rollback detection, slot management |
| **agentos-data-mounts** | Bind-mounts persistent `/data` paths so state survives OTA updates |

### Inference and Voice Stack

| Component | Role |
|-----------|------|
| [llama.cpp](https://github.com/ggml-org/llama.cpp) | Local LLM inference, NEON-optimized for ARM64 |
| [piper](https://github.com/rhasspy/piper) | Local neural TTS |
| [whisper.cpp](https://github.com/ggml-org/whisper.cpp) | Optional local ASR, NEON-optimized for ARM64 |
| [SpeexDSP](https://www.speex.org/) | Echo cancellation and noise suppression |
| [WebRTC VAD](https://github.com/wiseman/py-webrtcvad) | Voice activity detection |
| [BlueZ](http://www.bluez.org/) + bluez-alsa | Bluetooth audio without PipeWire |

The default MVP image is text-first: web or D-Bus text input, governed agent actions, audit logs, local/cloud inference routing, and optional TTS output. Microphone input is not installed by default. To build an image with the mic/ASR pipeline, set `AGENTOS_VOICE_INPUT_INSTALL = "${AGENTOS_VOICE_INPUT_PACKAGES}"` in your Yocto configuration.

Models are selected at runtime by `model-managerd`. To swap the local LLM, place a GGUF file and a `model.json` in `/var/lib/agentos/models/<name>/` and restart `model-managerd`. Cloud backends are configured in `/etc/agentos/inference.conf`.

## Prerequisites

- **Build host**: Ubuntu 22.04+ (or any [Yocto-supported](https://docs.yoctoproject.org/ref-manual/system-requirements.html) distro)
- **Yocto layers**: [poky](https://git.yoctoproject.org/poky) (scarthgap), [meta-raspberrypi](https://github.com/agherzan/meta-raspberrypi), [meta-rauc](https://github.com/rauc/meta-rauc)
- **Target hardware**: Raspberry Pi 5 (4GB+ RAM recommended)
- **Storage**: microSD card (16GB+), ~50GB free disk space on build host

## Quick Start

```bash
# 1. Set up Yocto build environment
git clone -b scarthgap https://git.yoctoproject.org/poky $BUILDDIR/poky
git clone -b scarthgap https://github.com/agherzan/meta-raspberrypi $BUILDDIR/meta-raspberrypi
git clone -b scarthgap https://github.com/rauc/meta-rauc $BUILDDIR/meta-rauc
git clone https://github.com/AOS-project/aos $BUILDDIR/aos

# 2. Initialize build
source $BUILDDIR/poky/oe-init-build-env $BUILDDIR/build

# 3. Configure layers and machine (see CONTRIBUTING.md for local.conf template)

# 4. Build SD card image
bitbake agentos-image-minimal

# 5. Flash to SD card (replace /dev/sdX)
bzcat tmp/deploy/images/raspberrypi5/agentos-image-minimal-raspberrypi5.rootfs.wic.bz2 \
  | sudo dd of=/dev/sdX bs=4M status=progress conv=fsync

# 6. Boot and verify
ssh root@<PI_IP>
for svc in sys-monitord auditor policy-engine audio-brokerd fs-brokerd net-brokerd \
  broker-dispatchd update-managerd agentd inference-routerd model-managerd taskd \
  ui-web; do
  printf "%-20s %s\n" "$svc" "$(systemctl is-active $svc)"
done
```

The web UI is available at `http://<PI_IP>:8080`.

## OTA Updates

aOS uses [RAUC](https://rauc.io/) for signed A/B rootfs updates with automatic rollback.

```bash
# Generate signing keys (first time only)
./scripts/gen-rauc-keys.sh

# Build OTA bundle
bitbake agentos-bundle

# Deploy over the network
scp tmp/deploy/images/raspberrypi5/agentos-bundle-raspberrypi5-*.raucb root@<PI_IP>:/tmp/
ssh root@<PI_IP> "rauc install /tmp/agentos-bundle-raspberrypi5-*.raucb"
ssh root@<PI_IP> "reboot"
```

After reboot, the new slot boots and is automatically marked good after 60 seconds if all 14 services pass health checks. If any service fails, the next reboot rolls back to the previous slot.

## Project Structure

```
aos/
├── meta-agentos-core/      # Core services: monitoring, policy, brokers, audit
├── meta-agentos-agent/     # Agent services: agentd, inference, voice, UI, models
├── meta-agentos-bsp-rpi/   # Raspberry Pi 5 BSP: RAUC, U-Boot, partitions
├── tests/                  # Unit and service tests (107 tests)
└── scripts/                # Key generation and provisioning helpers
```

Each Yocto layer is self-contained with its own `conf/layer.conf` and recipes. Services follow a consistent pattern: Python + D-Bus + systemd, dedicated system user, deny-by-default policy.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, coding standards, and how to submit pull requests.

## License

This project is licensed under the [Apache License 2.0](LICENSE).
