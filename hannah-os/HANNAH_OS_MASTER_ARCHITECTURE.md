# HANNAH OS — architecture

HANNAH OS is the part of HANNAH that reaches hardware: robots, and the lights, plugs, sensors and meters around them. A person adds a device without writing code, says what HANNAH may change, and then asks in plain words or sets up an automation.

This page says how it is built and why. What works today, item by item, is in [HANNAH_OS_IMPLEMENTATION_TRACKER.md](./HANNAH_OS_IMPLEMENTATION_TRACKER.md). **Nothing here has been tested with a physical device.** HANNAH OS images are built and boot-checked only in CI (`.github/workflows/hannah-os-images.yml`, QEMU, x86-64, up to the multi-user target); none has been booted on a real machine and no graphical login has been checked. The Desktop Alpha, the first release, is section 8.

| Document | What it covers |
|---|---|
| [HANNAH_OS_IMPLEMENTATION_TRACKER.md](./HANNAH_OS_IMPLEMENTATION_TRACKER.md) | Every requirement with its real state and its tests |
| [HANNAH_IMPLEMENTATION_STATUS.md](./HANNAH_IMPLEMENTATION_STATUS.md) | The Desktop Alpha acceptance items (stage DA), generated from `PROGRESS.json` |
| [HANNAH_OS_ARCHITECTURE.md](./HANNAH_OS_ARCHITECTURE.md) | The Desktop Alpha layer by layer, and where each existing component goes |
| [HANNAH_IMPLEMENTATION_ROADMAP.md](./HANNAH_IMPLEMENTATION_ROADMAP.md) | Desktop Alpha phases and the packages P01–P14 |
| [HANNAH_OS_DEVICE_COMPATIBILITY.md](./HANNAH_OS_DEVICE_COMPATIBILITY.md) | Protocols, compatibility levels, the device profile format |
| [HANNAH_OS_SECURITY_ARCHITECTURE.md](./HANNAH_OS_SECURITY_ARCHITECTURE.md) | Keys, signatures, checks, untrusted input, privacy |
| [HANNAH_OS_TEST_REPORT.md](./HANNAH_OS_TEST_REPORT.md) | What was tested, at which level, and what was not |
| [HANNAH_OS_BLOCKERS.md](./HANNAH_OS_BLOCKERS.md) | What can't go further without the owner |
| [HANNAH_OS_DEPLOYMENT_GUIDE.md](./HANNAH_OS_DEPLOYMENT_GUIDE.md) | Installing the Desktop Alpha, first boot, the VM check, updates and recovery; trying the hub with simulated devices |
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

HANNAH does not write a kernel. A HANNAH OS image is an established Linux system with HANNAH installed, enabled and locked down. Three foundations were evaluated, and the decisions are recorded in [`adr/`](./adr/) (0001 foundation, 0002 image builder, 0003 Ubuntu Core 26, 0004 Yocto, 0005 Robot OS, 0009 editions). The images are defined in [`images/`](./images/); they are built only in CI, the x86-64 ones are boot-checked there in QEMU, and **none has been booted on physical hardware**.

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

## 8. Desktop Alpha: the service map

The first HANNAH OS release is the **Desktop** edition on x86-64 (ARM64 later). Robot, IoT and Industrial stay extension points and do not hold it back. The Desktop Alpha is not a new project: it is the existing `client/` app, the existing `server/`, and `hannah-os/` (decision D-1 in [HANNAH_TECHNICAL_DECISIONS.md](./HANNAH_TECHNICAL_DECISIONS.md)). There is one Model Gateway, one memory format, one agent orchestrator and one set of accounts; the OS adds services where the code has to run on the machine, and nothing that duplicates the server.

How to read the status column, as of the commit that last changed this section:

- **built**: the code is merged and its tests pass; where it is Linux-only, the tests use fakes and fixtures (`hannah-os/platform/tests/fakes.py`) and it **has not run as root on a real Ubuntu 26.04 system** (blocker L1).
- **in progress (Pnn)**: a Desktop Alpha package is building it in its own worktree and it is **not merged**; until it merges, treat it as **planned**. Packages: [HANNAH_IMPLEMENTATION_ROADMAP.md](./HANNAH_IMPLEMENTATION_ROADMAP.md).
- **not started**: nothing in the repository yet.

Nothing in this table is *validated*: no component has been checked on physical hardware or in a real GNOME session. The per-requirement truth is the DA stage of `PROGRESS.json`, rendered in [HANNAH_IMPLEMENTATION_STATUS.md](./HANNAH_IMPLEMENTATION_STATUS.md).

### 8.1 Modules and the code that implements them

| Module (spec §2) | Code | Runs as | Status |
|---|---|---|---|
| **Linux foundation** | `images/build.sh`, `images/mkosi/common`, `images/mkosi/editions/desktop` (GNOME 50 on Wayland, gdm3, PipeWire, BlueZ, NetworkManager, gnome-initial-setup, gnome-keyring, Flatpak + Flathub, snapd), `images/mkosi/boards/uefi-*` (ESP, root A, root B, `/var`) | image | **built**; built and QEMU boot-checked to multi-user in CI only; the graphical session is unchecked (DA.3). GNOME session wiring and first-run handoff: **in progress (P09)** |
| **System services** | `hannah-os/platform/hannah_os`: `broker.py`, `policy.py`, `audit.py`, `rpc.py`, `catalog/` (83 allowlisted actions), `state/`, `notify.py`, `bootcheck.py`; units in `platform/data/systemd` | root (broker), the user | **built** (fixture-tested, L1). GPU/VRAM, per-app, boot and service-health metrics: **in progress (P10)** |
| **Intelligence runtime** | Model Gateway `server/gateway.js`, `server/router.js` (modes quality, balanced, budget, fastest, private, offline, custom), `server/providers/`, the OpenAI-compatible `server/v1.js`; on the OS the per-user Intelligence Service `hannah_os/intelligence/` (intent, inspection, plan, approval, verified report) and local-model discovery `hannah_os/models.py` | server; the user (`hannah-intelligence.service`, a user unit) | **built**; no live model run (H5). Local Only/Offline in the app and capability negotiation: **in progress (P01)** |
| **Agent runtime** | `server/workforce/` (bots, teams, tasks, runner, approvals, routines, proactive, browser computers, secrets vault) | server | **built**. Pause, resume, inspect, take over, global pause and the ten named agents: **in progress (P03)** (DA.28) |
| **Memory** | Server: `server/cloud-sync.js` (stores the encrypted envelope); app: account sync (`client/src/services/AccountSync.ts`, separate from OS memory); OS: `hannah_os/memory.py`, `memory_sync.py` (per-user SQLite, the same AES-256-GCM envelope; credentials refused) | the user | **built**. Category controls, "continue my X", OS keyring vault, OS-side pause: **in progress (P07)** |
| **Voice** | `client/src/services/{VoiceEngines,SpeechService,VoiceService,WakeWord}.ts`, `server/voice.js`, `hannah_os/intelligence/voice.py` (whisper.cpp, Piper) | the app; the user | **built** (en, hi, mr). Hinglish, voice style, and tests that voice takes the same authorization path: **in progress (P13)** |
| **Desktop experience** | The React app `client/src` in Electron, shipped as a `.deb` (`client/electron-main.ts`: tray, `--hidden`, `hannah://` links; `client/electron-hannah-os.ts`: IPC bridge); `SystemPage.tsx`; dconf Super+Space → `hannah-os ask --gui`; autostart; Nautilus scripts | the user | **built** for those pieces. Settings map and first run: **in progress (P04)**; universal search: **in progress (P05 app/server, P08 OS index)**; desktop home: **in progress (P12)** |
| **GNOME Shell search provider and extension** | none yet | the user | **not started**; assigned to **P08/P09**, so **planned** |
| **3D companion** | `client/src/components/AvatarScene.tsx`, `client/src/services/avatar/` | the app | **built** for four states with reduced motion. Ten states, labelled temporary asset, no-GPU fallback, companion window: **in progress (P02)**; an original rigged model is **blocked (A1)** |
| **Application manager** | `hannah_os/catalog/apps.py`, `hannah_os/apps/` (deb, snap, Flatpak, desktop entries; sources and protection) | broker (root) for installs, the user for listing | **built** in the services; the app's UI and bridge: **in progress (P06)** |
| **Device manager** | `hannah_os/state/` (procfs, sysfs, systemd, nmcli, wpctl, bluez, disk), `hannah_os/hal/`, `catalog/devices.py`; IoT and industrial through `server/devices` and the hub `hannah-os/runtime` | the user (reads), broker (changes) | **built** for the listed subsystems. Printers, input devices and device classes: **in progress (P10)** |
| **Security and permissions** | Broker risk classes and polkit (`policy.py`, `platform/data/polkit/org.hannah.os.policy`), hash-chained audit (`audit.py`), Action Engine levels, grants and emergency stop (`server/actions/permissions.js`), workforce approvals (`server/workforce/approvals.js`), server vault (`server/vault.js`, `server/workforce/secrets.js`) | root, server | **built**. OS keyring vault and OS-side pause: **in progress (P07)**. Independent review: **not started** (H6). Details: [HANNAH_OS_SECURITY_ARCHITECTURE.md](./HANNAH_OS_SECURITY_ARCHITECTURE.md) §"Desktop Alpha" |
| **Update and recovery** | `hannah_os/updates.py`, `recovery.py`, `bootcheck.py`, `installer.py`, `firstboot.py`; `images/mkosi/sysupdate/*.transfer.in` | root, through the broker | **built**, unit-tested. Signing keys **missing (L2)**; an A/B switch on a real disk **not done (H2)**. Details: [HANNAH_OS_DEPLOYMENT_GUIDE.md](./HANNAH_OS_DEPLOYMENT_GUIDE.md) §1 |
| **Existing web, mobile and cloud** | `client/` as web/PWA (Vercel), Android and iOS (Capacitor), Electron on Windows, macOS and Linux; `server/` | cloud | **built**, unchanged. OS-only screens check `HannahOS.available()` and show "unavailable" elsewhere |

### 8.2 Dependencies

An arrow means "needs". A dashed arrow is optional at run time: the component keeps working, with less, when the target is missing (spec §23).

```mermaid
flowchart TD
  App["Desktop experience<br/>client/ in Electron (built)"]
  Companion["3D companion<br/>AvatarScene (built; P02)"]
  Voice["Voice<br/>app engines + hannah_os voice (built; P13)"]
  Shell["GNOME Shell extension + search provider<br/>(not started; P08/P09)"]
  Intel["Intelligence Service<br/>hannah_os/intelligence (built)"]
  Mem["OS memory<br/>hannah_os/memory.py (built; P07)"]
  Models["Local models<br/>hannah_os/models.py + Ollama / LM Studio / llama.cpp (built)"]
  Broker["hannah-broker<br/>broker.py, policy.py, audit.py (built)"]
  Apps["App manager<br/>hannah_os/apps (built; UI P06)"]
  Devices["Device manager<br/>hannah_os/state, hal (built; P10)"]
  Upd["Update and recovery<br/>updates.py, recovery.py, installer.py (built)"]
  Server["HANNAH server<br/>gateway, router, workforce, accounts, sync (built)"]
  Linux["Linux foundation<br/>Ubuntu 26.04, systemd, polkit, GNOME 50,<br/>NetworkManager, PipeWire, BlueZ (image built in CI)"]

  App --> Intel
  App -.-> Server
  App -.-> Companion
  App -.-> Voice
  Shell -.-> Intel
  Voice --> Intel
  Intel --> Broker
  Intel --> Mem
  Intel -.-> Models
  Intel -.-> Server
  Mem -.-> Server
  Broker --> Apps
  Broker --> Devices
  Broker --> Upd
  Apps --> Linux
  Devices --> Linux
  Upd --> Linux
  Broker --> Linux
```

The same graph as text, for readers without a mermaid renderer:

```
──► needs        ┄┄► optional at run time

Desktop app ──► Intelligence Service ──► hannah-broker ──► apps, devices, updates ──► Linux (systemd, polkit, NM, PipeWire, BlueZ)
Desktop app ┄┄► HANNAH server (accounts, workforce, chat)
Desktop app ┄┄► 3D companion, voice          (hidden or "unavailable" when they can't run)
Voice ──► Intelligence Service, or the app's chat   (as text, through the same plan and approval)
Intelligence Service ──► OS memory ┄┄► server sync
Intelligence Service ┄┄► local model server
Intelligence Service ┄┄► HANNAH server gateway   (private, cloud, hybrid modes only)
GNOME Shell extension, search provider ┄┄► Intelligence Service   (not started; P08/P09)
```

What the dashed lines mean in practice:

- Without the server or the network, the Intelligence Service still plans with a local model and runs actions; a cloud mode reports that it can't reach its endpoint. The app still opens and its OS screens still work.
- Without a local model, local mode reports that no model is reachable (`intelligence.hello`); nothing is sent to the cloud instead.
- Without 3D or audio, the companion and voice are hidden or marked unavailable; text keeps working.
- The broker depends on nothing above it. It is the only component that changes the system, and it decides every request again by itself.

### 8.3 Service communication

Each edge carries its transport and its status.

```mermaid
flowchart LR
  subgraph Renderer["App page (renderer, no Node)"]
    UI["React app"]
  end
  subgraph Main["Electron main process (the user)"]
    Pre["preload<br/>contextBridge: available, call"]
    IPC["ipcMain hannah-os:call<br/>own page only, method allowlist"]
    Links["hannah:// handler"]
  end
  subgraph User["User session services (the user)"]
    Intel["hannah-intelligence<br/>$XDG_RUNTIME_DIR/hannah/intelligence.sock (0600)"]
    Timers["systemd user timers<br/>hannah-schedule-*"]
    Notif["org.freedesktop.Notifications"]
  end
  subgraph Sys["System (root)"]
    Broker["hannah-broker<br/>/run/hannah/broker.sock"]
    Polkit["polkit + GNOME polkit agent"]
    Audit[("audit chain")]
    Helpers["argv helpers, shell=False<br/>systemctl, nmcli, wpctl, flatpak, apt, bootctl, systemd-sysupdate"]
  end
  GNOME["GNOME: Super+Space (dconf),<br/>Nautilus scripts"]
  SP["GNOME Shell search provider<br/>D-Bus SearchProvider2 (planned, P08/P09)"]
  Server["HANNAH server<br/>/api/*, /v1/chat/completions, /api/sync/memory"]
  Local["Local model server<br/>127.0.0.1 HTTP"]

  UI -- "contextBridge (built)" --> Pre
  Pre -- "Electron IPC invoke (built)" --> IPC
  IPC -- "Unix socket, JSON lines (built)" --> Intel
  UI -- "HTTPS, session or key (built)" --> Server
  GNOME -- "hannah-os ask --gui → xdg-open hannah://ask (built)" --> Links
  Links -- "fills the ask box, never sends (built)" --> UI
  SP -. "D-Bus (planned)" .-> Intel
  Timers -- "intelligence.run_scheduled (built)" --> Intel
  Intel -- "Unix socket, JSON lines, SO_PEERCRED (built)" --> Broker
  Intel -- "gdbus Notify (built)" --> Notif
  Intel -- "loopback HTTP, local mode (built)" --> Local
  Intel -- "HTTPS, private/cloud/hybrid only, redacted (built)" --> Server
  Broker -- "pkcheck (built; real prompt unverified, L1)" --> Polkit
  Broker -- "append (built)" --> Audit
  Broker -- "exec with timeout, then verify (built)" --> Helpers
```

| From → to | Transport | Status |
|---|---|---|
| App page → Electron main | `contextBridge` preload, then `ipcMain.handle("hannah-os:call")`; only HANNAH's own top frame | built (`client/electron-hannah-os.ts`) |
| Electron main → Intelligence Service | Unix socket, one JSON object per line, `api.INTELLIGENCE_METHODS` only | built (`client/electron-hannah-os-client.ts`) |
| App → server | HTTPS REST `/api/*`, OpenAI-compatible `/v1/*`; account session or `hk_` key | built |
| GNOME → app | dconf keybinding runs `hannah-os ask --gui`, which runs `xdg-open hannah://ask`; Nautilus scripts open `hannah://ask?q=…` | built; not run in a real session (L1) |
| GNOME Shell search provider → Intelligence Service | D-Bus `org.gnome.Shell.SearchProvider2` | **not started** (P08/P09, planned) |
| GNOME Shell extension → Intelligence Service | D-Bus or the socket | **not started** (P09, planned) |
| Intelligence Service → broker | Unix socket `/run/hannah/broker.sock`, JSON lines, `api.BROKER_METHODS`, SO_PEERCRED | built |
| Broker → polkit | `pkcheck --allow-user-interaction` for the caller's process | built; the real password dialog is unverified (L1) |
| Intelligence Service → desktop notifications | `gdbus` to `org.freedesktop.Notifications`, else `notify-send`; text redacted | built |
| systemd user timer → Intelligence Service | `intelligence.run_scheduled` for an approved recurring request | built |
| Intelligence Service → local model | HTTP on loopback or a Unix socket (`intelligence/config.py` refuses anything else in local mode) | built |
| Intelligence Service → server | HTTPS `/v1/chat/completions` (private mode with routing `private`; cloud and hybrid redacted), `/api/sync/memory` (encrypted envelope) | built; no live run (H5) |

The rules the edges carry:

1. **Identity comes from the kernel.** Both sockets identify the caller with SO_PEERCRED. The Intelligence Service refuses any uid but its owner; the broker decides every call from the caller's uid, groups and polkit (`hannah_os/rpc.py`, `api.py`).
2. **Fixed method lists.** The app may call only `api.INTELLIGENCE_METHODS`, and the IPC handler validates parameters (`client/src/services/hannahOSProtocol.ts`). The broker answers only `api.BROKER_METHODS`.
3. **Models produce plans, not commands.** A plan is a list of catalog action ids with parameters. The broker validates each against its schema and risk class, asks polkit when the class needs it, runs argument vectors with no shell, reads the system back, and writes the audit record.
4. **Privacy is enforced in code, not by the model.** In local mode the Intelligence Service refuses any non-loopback endpoint; the server router never sends `private` or `offline` routing to a hosted provider, fallbacks included (`server/router.js`).
5. **Links fill, never send.** `hannah://ask?q=…` from Super+Space or Nautilus fills the ask box; a person sends it.

### 8.4 What the Desktop Alpha does not claim

- No component has run on physical hardware. The GNOME session, the polkit password dialog, AT-SPI, PipeWire, NetworkManager and real package installs are tested with fakes only (L1).
- The CI boot check proves services and the firewall at multi-user, not a desktop (decision D-7).
- No model output has been produced live in the development environment (H5).
- No update has been signed (L2), and no A/B switch has happened on a real disk (H2).
- The 3D model is a third-party asset and is temporary (A1).
- Nobody independent has reviewed the security design (H6).
