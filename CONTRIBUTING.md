# Contributing to aOS

Thank you for your interest in contributing to aOS. This guide covers everything you need to get started.

## Getting Started

### Prerequisites

- **Build host**: Ubuntu 22.04+ with at least 50GB free disk space
- **Hardware**: Raspberry Pi 5 (4GB+ RAM) with a 16GB+ microSD card
- **Yocto experience**: Familiarity with BitBake and Yocto layer concepts is helpful but not required

### Build Environment Setup

1. Install Yocto build dependencies:

```bash
sudo apt install gawk wget git diffstat unzip texinfo gcc build-essential \
  chrpath socat cpio python3 python3-pip python3-pexpect xz-utils debianutils \
  iputils-ping python3-git python3-jinja2 python3-subunit zstd liblz4-tool \
  file locales libacl1
```

2. Clone required layers:

```bash
mkdir -p $BUILDDIR && cd $BUILDDIR
git clone -b scarthgap https://git.yoctoproject.org/poky
git clone -b scarthgap https://github.com/agherzan/meta-raspberrypi
git clone -b scarthgap https://github.com/rauc/meta-rauc
git clone https://github.com/AOS-project/aos
```

3. Initialize the build environment:

```bash
source poky/oe-init-build-env build
```

4. Add to `conf/bblayers.conf`:

```
BBLAYERS += " \
  ${TOPDIR}/../aos/meta-agentos-core \
  ${TOPDIR}/../aos/meta-agentos-agent \
  ${TOPDIR}/../aos/meta-agentos-bsp-rpi \
  ${TOPDIR}/../meta-raspberrypi \
  ${TOPDIR}/../meta-rauc \
"
```

5. Add to `conf/local.conf`:

```
MACHINE = "raspberrypi5"
INIT_MANAGER = "systemd"
ENABLE_UART = "1"
INHERIT += "rm_work"
IMAGE_FSTYPES:append = " ext4"
```

6. Build:

```bash
bitbake agentos-image-minimal
```

## Project Structure

```
aos/
├── meta-agentos-core/      # Core OS layer (priority 7)
│   └── recipes-core/       #   sys-monitord, auditor, policy-engine, brokers,
│                            #   update-managerd, agentos-data-mounts, image recipe
├── meta-agentos-agent/     # Agent layer (priority 8)
│   └── recipes-agent/      #   agentd, inference-routerd, model-managerd, taskd,
│                            #   voice-pipelined, ui-web, whisper-cpp, piper, llama-cpp
├── meta-agentos-bsp-rpi/   # Pi 5 BSP layer (priority 9)
│   └── recipes-*/           #   RAUC config, U-Boot boot script, partitions, bundle
└── scripts/                # Key generation, provisioning
```

## Service Pattern

Every aOS service follows the same structure:

- **Python 3** implementation using `dbus-python` and GLib mainloop
- **systemd** unit with sandboxing (`ProtectSystem=strict`, `NoNewPrivileges`)
- **Dedicated system user** (e.g., `_agentd`, `_sys-monitor`)
- **D-Bus activation** with `.service` and `.conf` policy files
- **Health check**: `Health()` method returning `(status, details, uptime_seconds)`
- **Yocto recipe** inheriting `systemd useradd`

When adding a new service, follow this pattern. See any existing service recipe for a template.

## Coding Standards

- **Python**: Follow PEP 8. Use `logging` (not `print`). Use `json` (not `yaml` — PyYAML is not in the image).
- **D-Bus interfaces**: Bus name `org.agentos.<ServiceName>`, object path `/org/agentos/<ServiceName>`.
- **Recipes**: Use `inherit systemd useradd`. List all files in `SRC_URI`. Declare `RDEPENDS` explicitly.
- **Commits**: Concise messages describing _what_ and _why_. One logical change per commit.

## Submitting Changes

1. Fork the repository and create a feature branch
2. Make your changes following the coding standards above
3. Test on real hardware (Pi 5) if possible
4. Submit a pull request with a clear description of the change

## Reporting Issues

When filing a bug, please include:

- aOS version / commit hash
- Hardware (Pi 5 model, RAM, peripherals)
- Steps to reproduce
- Relevant `journalctl` output
- Output of the service's `Health()` method if applicable

## Questions?

Open a [discussion](../../discussions) or file an [issue](../../issues).
