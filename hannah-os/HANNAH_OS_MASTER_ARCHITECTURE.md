# HANNAH OS — architecture

HANNAH OS is the part of HANNAH that reaches hardware: robots, and the lights, plugs, sensors and meters around them. A person adds a device without writing code, says what HANNAH may change, and then asks in plain words or sets up an automation.

This page says how it is built and why. What works today, item by item, is in [HANNAH_OS_IMPLEMENTATION_TRACKER.md](./HANNAH_OS_IMPLEMENTATION_TRACKER.md). **Nothing here has been tested with a physical device, and no HANNAH OS image has been built.**

| Document | What it covers |
|---|---|
| [HANNAH_OS_IMPLEMENTATION_TRACKER.md](./HANNAH_OS_IMPLEMENTATION_TRACKER.md) | Every requirement with its real state and its tests |
| [HANNAH_OS_DEVICE_COMPATIBILITY.md](./HANNAH_OS_DEVICE_COMPATIBILITY.md) | Protocols, compatibility levels, the device profile format |
| [HANNAH_OS_SECURITY_ARCHITECTURE.md](./HANNAH_OS_SECURITY_ARCHITECTURE.md) | Keys, signatures, checks, untrusted input, privacy |
| [HANNAH_OS_TEST_REPORT.md](./HANNAH_OS_TEST_REPORT.md) | What was tested, at which level, and what was not |
| [HANNAH_OS_BLOCKERS.md](./HANNAH_OS_BLOCKERS.md) | What can't go further without the owner |
| [HANNAH_OS_DEPLOYMENT_GUIDE.md](./HANNAH_OS_DEPLOYMENT_GUIDE.md) | Trying it with simulated devices; putting a hub on a computer |
| [docs/robotics/ROBOTICS_ARCHITECTURE.md](../docs/robotics/ROBOTICS_ARCHITECTURE.md) | The robot side, which this builds on |

## 1. Three parts

```
┌──────────── HANNAH clients (web, desktop, Android, iOS) ───────────┐
│ Devices screen · chat · voice · Devices agent · Robots screen      │   never talk to a device
└───────────────────────────┬────────────────────────────────────────┘
                            │ HTTPS, the account's session or key
┌───────────────────────────▼────────────────────────────────────────┐
│ HANNAH control plane (server, Node; cloud-hosted or self-hosted)   │
│  Action Engine + permission manager        server/actions          │
│  Device registry, profiles, automations    server/devices          │
│  Device Safety Gateway · manual reader                             │
│  Robot registry and its Safety Gateway     server/robotics         │
└───────────────────────────▲────────────────────────────────────────┘
                            │ HTTPS opened BY THE HUB; every request signed
┌───────────────────────────┴────────────────────────────────────────┐
│ HANNAH Edge (Python, on a computer on the person's own network)    │
│  hub: command guard → its own write checks → rules → reports       │
│  adapters: MQTT · Modbus TCP · HTTP                                │
│  robot runtime (robotics/runtime), on a robot's computer           │
└───────────────┬───────────────────────┬────────────────────────────┘
                │ device protocols      │ ROS 2 (written, not run)
          devices on the LAN        the robot's planner and controller
```

The edge is where hardware is reached, because that is the only place it can be: device protocols such as Modbus have no sign-in and must not leave their network, and a hub has to keep working when the internet is away.

## 2. The rules everything follows

1. **A model never addresses a device.** It can choose a device by name and one of the points its profile lists ("temperature", "power"). It never sees a topic, a register or a URL, and there is no tool that takes one.
2. **Reading and changing are separate.** Every device can be read once it is switched on. A point can be changed only if a person allowed it for that device.
3. **Checked twice.** The server's Device Safety Gateway refuses a change that can't be valid and says why. The hub repeats the checks it can make itself, because it must not rely on the server.
4. **Done means the device said so.** A write is "done" when the device reports the new value. Otherwise it is "not confirmed", in the record, on the screen and in what the model is told.
5. **A value carries its age.** A reading is "live" only while its hub is reporting it. Otherwise it is the last value known, with how old it is.
6. **Automations have no model in them.** A rule is a comparison and a few writes, run by the hub. A person approves it once, through the Action Engine.
7. **No real-time control.** HANNAH sends "switch on" and "set to 40". Timing-critical control stays where it belongs: in the device, a microcontroller, a PLC, or a robot's controller under `ros2_control`.
8. **Not a safety system.** Interlocks, guards, thermostats' own limits and emergency stops stay in the equipment. Nothing in HANNAH is safety-certified.

## 3. How a request travels

```
"Turn on the fan"
  → the model picks hardware_switch { device: "Fan", on: true }        (client: services/Devices.ts)
  → Action Engine: permission level, standing grants                  (server/actions)
  → Device Safety Gateway: active? hub online? point allowed? in range?  (server/devices/safety.js)
  → approval by a signed-in person, when required
  → the gateway again, at the moment of sending
  → a signed command that expires in 20 seconds                       (server/devices/service.js)
  ───────────── network; the hub opens the connection ─────────────
  → signature, hub id, expiry, sequence                               (hub: protocol.py)
  → the hub's own check: allow-list, type, range, one write a second  (hub: hub.py, adapters/base.py)
  → the adapter writes in the device's protocol                       (adapters/)
  → the hub waits for the device to report the new value
  → result → the server records it → the person is told what the device reported
```

## 4. What already existed, and what was reused

HANNAH was already an AI companion with a server, web, desktop and phone clients, and a robot layer. The device layer reuses, unchanged:

| Existing | Reused for |
|---|---|
| Action Engine and permission manager (`server/actions`) | Every device change and every automation: one permission system, one approval flow, one history |
| Key vault (`server/vault.js`) | A hub's key and a device's passwords, sealed |
| Webhooks and the workflow engine | `device.alert` and `device.rule.fired` as events; schedules calling device actions |
| Model gateway (23 providers), agents, orchestrator, voice | A Devices agent and ten tools; nothing new in the model path |
| Document reader (`server/documents/read.js`) | Reading a manual, page by page |
| The robot runtime's protocol design (`robotics/runtime`) | The hub's enrollment, signed requests and command guard |
| Package signing (`server/robotics/packages.js`) | Signing and verifying device profiles |

New: `hannah-os/runtime` (the hub), `server/devices` (registry, profiles, gateway, manual reader), `server/actions/catalog/hardware.js`, the Devices screen, and `hannah-os/images` (image descriptions, not built).

Two older pieces are left as they are: `client/src/services/HardwareAdapter.ts` drives small devices from a browser tab and has no safety story for anything that matters; the device layer does not use it.

## 5. The operating-system foundation

HANNAH does not write a kernel. A HANNAH OS image is an established Linux system with HANNAH installed, enabled and locked down. Three foundations were evaluated, and the decisions are recorded in [`adr/`](./adr/) (0001 foundation, 0002 image builder, 0003 Ubuntu Core 26, 0004 Yocto, 0005 Robot OS, 0009 editions). The images are defined in [`images/`](./images/); **none has been built or booted**.

| | Ubuntu Server LTS | Ubuntu Core | Yocto / OpenEmbedded |
|---|---|---|---|
| What it is | A general Linux distribution with standard packages | A minimal, immutable system made of confined snaps | A toolkit for building a tailored Linux image for one hardware target |
| Hardware and drivers | Widest support on PCs and common ARM boards | The boards Canonical or a vendor provides images for | Whatever the board's vendor supplies a layer for; widest for embedded silicon |
| ROS 2 | ROS 2 Lyrical Luth is Tier 1 on 26.04 (amd64, arm64) | Through snaps; more work to package | Through a community layer; the most work |
| Updates | Package updates; no rollback by itself (HANNAH's mkosi images add A/B root slots with systemd-sysupdate and boot counting) | Transactional, with automatic rollback when a new revision fails | Whatever update system is added to the image |
| Security posture | A normal system to harden | Read-only base, confined applications; secure boot and disk encryption on supported hardware | As built |
| Effort to maintain | Low | Medium: everything is a snap | High: HANNAH would own a distribution |
| Good for | Desktops, development, robots, a household hub | An unattended gateway that must update itself safely | A product on one board family with a vendor BSP, later |

The choice per edition (`hannah-os/images/editions.json`; `hannah-os/images/profiles.json` keeps the five original profile ids and maps each to an edition):

| Edition | Base | Why |
|---|---|---|
| Desktop | Ubuntu 26.04 LTS ("resolute", Linux 7.0), GNOME 50 | Works on the most hardware; easiest to debug |
| Developer | Ubuntu 26.04 LTS | As Desktop, with build tools, ROS 2 Lyrical and the simulators |
| Robot (HANNAH Robot OS) | Ubuntu 26.04 LTS, ROS 2 Lyrical ros-base + Nav2 | ROS 2 Lyrical's Tier 1 platform; moved from Debian 13 (ADR 0005). Ubuntu's real-time kernel is optional and its availability outside Ubuntu Pro is unverified |
| IoT | Ubuntu 26.04 LTS image; Ubuntu Core 26 as a second form | Unattended; the Core form brings transactional snap updates and rollback for operators who want them |
| Industrial | Ubuntu 26.04 LTS image; Ubuntu Core 26 as a second form | As IoT. A Yocto image is the case for one specific board with a vendor BSP, when there is one (`images/yocto/meta-hannah` is a starting layer, not built) |

Every edition is built by one tool, `images/build.sh --edition <id> --board <uefi-x86-64|uefi-arm64|rpi>`, with mkosi: unified kernel images, systemd-boot with boot counting, and A/B root slots updated by systemd-sysupdate. All five carry the same core, byte for byte (a test checks this). The Ubuntu Core 26 form also needs a HANNAH brand account to sign its model, which does not exist. Development happens on an ordinary computer: a custom embedded distribution now would make everything slower and prove nothing yet.

Version choices were made on 2026-11-29 from general knowledge of these projects, not from a build (pinned in `images/mkosi/VERSIONS`). They must be re-checked against the projects' own pages when the first image is built.

## 6. Decisions

**The hub has a control process, one child process per built-in device adapter, and a short-lived discovery worker.** Each adapter owns its device connection; a crash or timeout is reported for that device while the other adapter processes continue. Each discovery request also runs in a child process with a wall-clock limit, so a stuck network browse cannot hold the hub's main tick loop. Both worker types run as the hub's same user with the same permissions; neither is a sandbox. Automation, telemetry and updates still share the control process, and the workers are not separate systemd units. Per-device processes use more memory than the earlier thread model; no resource target has been measured on a production hub.

**The hub opens the connection.** Works behind NAT, leaves no port open, and works with a serverless control plane. Cost: a command waits for the hub's next exchange (two seconds by default). That is fine for a lamp and wrong for anything that needs a fast reaction, which is why reactions are rules on the hub.

**Profiles are data.** A device is described, not programmed. That is what lets a profile be validated, signed, reviewed and proposed from a manual. A device that needs code (a proprietary serial protocol) needs an adapter, and an adapter is HANNAH's code today.

**The standard library only, on the edge.** The hub runs on Python 3.9 or newer with nothing to install. The MQTT and Modbus TCP clients are HANNAH's own implementations of the published standards, kept to the parts a hub needs. The cost is that they are only as proven as their tests: the MQTT client against HANNAH's own test broker and against aedes, an independent broker; the Modbus TCP client against HANNAH's own test server only.

**HMAC between hub and server.** The hub needs no cryptography library. The server holds each hub's key, sealed in the vault. Profiles, which are published by third parties, use Ed25519 signatures instead.

**No unrestricted network scan.** A person can ask the hub to listen to one MQTT broker, browse one local mDNS service type, list serial ports, or read USB device metadata from sysfs. The hub sends no device writes during these looks. Scanning an arbitrary address range is not supported. A device joins an account because someone decided it should.

## 7. HANNAH OS as an installable Linux operating system

From 2026-11-29 HANNAH OS also means the whole operating system: an installable, Linux-based system with HANNAH built into it, in five editions (Desktop, Robot, IoT, Industrial Edge, Developer) that share one platform. The hub above is one component of it. HANNAH does not write a kernel or a desktop compositor: it builds on Ubuntu 26.04 LTS (Linux 7.0, systemd, GNOME 50 on Wayland), and the decisions are recorded in [`adr/`](./adr/).

### The six layers, and which existing part goes where

| Layer | What it is | Existing HANNAH parts it uses | New for the OS |
|---|---|---|---|
| 1. Linux foundation | Kernel, bootloader, Secure Boot, filesystems, networking, systemd, power | Robot OS's mkosi image definition (A/B root, systemd-boot, sysupdate, hardened sysctl and firewall) | One image build for all editions on Ubuntu 26.04 ([`images/`](./images/)) |
| 2. System services | Device discovery, hardware, network, apps, sessions, notifications, monitoring, updates, recovery, logs, permissions, resources | Robot OS's service runtime and update/recovery logic; the hub's discovery | `platform/hannah_os`: the privileged-operation broker, system state, updates, recovery, boot check, installer, first-boot |
| 3. Hardware abstraction | USB, serial/UART, I2C, SPI, GPIO, CAN, Ethernet, Wi-Fi, Bluetooth, cameras, audio | Robot OS's hardware registry and motor drivers; the hub's protocol adapters | `platform/hannah_os/hal`: one description per device with its capabilities, permissions, dependencies and limits |
| 4. Intelligence runtime | Model gateway, agents, memory, voice, tools, workflows, scheduling, local and remote inference | The server's model gateway (23 providers, OpenAI-compatible API), agents, memory, workflow engine, voice in the app | The per-user Intelligence Service, OS memory and model recommendation from measured resources |
| 5. Application runtime | Native apps, packages, containers, sandboxed apps, HANNAH apps and skills, robotics apps | The marketplace's signed package format | deb, snap and Flatpak management through the broker; signed HANNAH skills in a bubblewrap sandbox |
| 6. User experience | Desktop shell, AI everywhere in it, settings, notifications, device manager, agent workspace, robotics dashboard | The HANNAH web/desktop app (chat, voice, agents, Devices, Robots, Robot OS screens) | GNOME integration (Super+Space, autostart, file-manager actions), and the app's "This computer" screen |

The web app, server, mobile apps and SDK stay what they are and become interfaces to this platform: the server is the cloud (or self-hosted) control plane, the desktop app is the OS's AI interface, the phone is a companion, and the SDK is how developers extend it.

Where each existing component runs and how it reaches the broker and the Intelligence Service: [docs/architecture/HANNAH_OS_INTEGRATION.md](../docs/architecture/HANNAH_OS_INTEGRATION.md).

### How a request to the operating system travels

```
"Find which application is using the most RAM"           (desktop app, Super+Space, or `hannah-os ask`)
  → Intelligence Service, running as you                  ($XDG_RUNTIME_DIR/hannah/intelligence.sock)
      1 understand · 2 capabilities needed · 3 inspect the system with read-only actions
      4 a structured plan, each step an allowlisted action · 5 permission · 6 risk · 7 approval if needed
  → the privileged-operation broker (root)                (/run/hannah/broker.sock; the kernel says who you are)
      8 the action's schema, the rule for its risk, polkit's password prompt when the risk needs it,
        argv with no shell, as you or as root
      9 verified by reading the system back · audit record in a hash chain
  → 10 a report in plain words
```

No model and no agent gets a shell or root. A model can only propose allowlisted actions; the broker checks every one again, and robot or machine motion is never run by it at all: that goes through the robot's own safety chain.
