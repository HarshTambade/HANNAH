# HANNAH OS Desktop Alpha — architecture

How the existing HANNAH app becomes a Linux-based, AI-native desktop operating system without a rewrite. `HANNAH_OS_MASTER_ARCHITECTURE.md` covers the whole platform (devices, robotics, fleet); this page covers the desktop. Every box names the code that implements it. Status per requirement: `HANNAH_IMPLEMENTATION_STATUS.md`.

## 1. Layers

```
HANNAH Experience Layer     desktop app (client/, Electron .deb), 3D companion, voice, launcher (Super+Space),
                            notifications, settings, GNOME Shell extension and search provider
        │  JSON lines over a Unix socket; method allowlist (client/electron-hannah-os.ts)
        ▼
HANNAH Intelligence Layer   Intelligence Service (hannah_os/intelligence): intent, context, plan, approval, report
                            Model Gateway (server/gateway.js, server/router.js) or local models (hannah_os/models.py)
                            agents and tasks (server/workforce), memory (hannah_os/memory.py), skills, workflows
        │  typed, allowlisted actions only; never a shell
        ▼
HANNAH System Services      hannah-broker (hannah_os/broker.py): polkit, risk classes, audit chain, verification
                            apps (deb/snap/Flatpak), files, devices (hannah_os/state, hal), updates, recovery,
                            installer, first boot, notifications, diagnostics
        │  systemd units, D-Bus, polkit, /proc, /sys, nmcli, wpctl, bluetoothctl, flatpak, apt
        ▼
Linux Foundation            Ubuntu 26.04 LTS, Linux 7.0, systemd, GNOME 50 on Wayland, NetworkManager, PipeWire,
                            BlueZ, AppArmor, nftables; A/B root with systemd-sysupdate (hannah-os/images)
```

Desktop hardware is supported through Ubuntu's kernel and drivers (ADR 0010). Robots, IoT gateways and machines use the same foundation and services through the other editions (`editions.json`, ADR 0009) and the device hub (`hannah-os/runtime`).

## 2. Where each existing component goes

| Component | Today | In HANNAH OS | Why |
|---|---|---|---|
| React app (`client/src`) | Web, mobile, desktop | **Unchanged**; it is the desktop experience, shipped as the Electron `.deb` | One UI for every platform. Desktop-only screens check `HannahOS.available()` and show "unavailable" elsewhere. |
| Electron shell (`client/electron-*.ts`) | Desktop app | **Desktop integration**: tray at login, bridge to the Intelligence socket, auto-update off on the OS (the OS updates it) | Already built; Tauri 2 would be a rewrite without a gain today (decision D-2). |
| Model Gateway (`server/gateway.js`, `router.js`, `providers/`) | Cloud API | **Shared service**: the cloud gateway for every client; the OS calls it for cloud models | One gateway. The OS adds only local discovery and feasibility (`hannah_os/models.py`), not a second router. |
| Local models | WebLLM/llama.cpp in the app; OS detects Ollama/LM Studio/vLLM | **Local execution**: OpenAI-compatible endpoints on the machine, chosen by measured resources | Private and Offline modes never leave the machine. |
| Agents and tasks (`server/workforce`) | Cloud | **Shared service** with a local client; agent actions on the OS go through the broker | Durable tasks, approvals and the vault already exist and are tested. |
| Memory | Server store + client sync; OS SQLite | **Local-first** on the OS (`hannah_os/memory.py`) with optional encrypted sync to the server | Envelope format pinned by `memory_sync.py` and its test vector; credentials are refused. |
| Voice | App engines; OS whisper.cpp + Piper | **Local execution** on the OS, cloud engines optional | Wake word and recognition stay on the device. |
| 3D companion | `AvatarScene.tsx` | **Unchanged** in the app; a companion window on the desktop | The asset is replaceable (blocker A1); fallbacks when 3D is unavailable. |
| Privileged operations | — | **Native system service**: `hannah-broker` | Root work only through allowlisted actions, polkit and audit (ADR 0007). |
| Device management | Server device layer; hub | **Native**: `hannah_os/state`, `hal`; the hub for industrial protocols | Linux subsystems, no new drivers. |
| Accounts, channels, billing-free hosting, website | Cloud | **Cloud-hosted**, unchanged | Not OS concerns. |
| `apps/frontend`, `apps/desktop`, `backend/` | Legacy duplicates | **Not part of HANNAH OS**; candidates for retirement | See the audit, §4. |

## 3. Service communication

```mermaid
flowchart TB
  subgraph Session["User session (per user)"]
    App["HANNAH desktop app<br/>client/ in Electron"]
    Ext["GNOME Shell extension<br/>+ search provider"]
    Intel["hannah-intelligence (user unit)<br/>hannah_os/intelligence"]
    Mem[("memory.db<br/>per-user SQLite")]
  end
  subgraph System["System (root, sandboxed units)"]
    Broker["hannah-broker<br/>hannah_os/broker.py"]
    Polkit["polkit"]
    Audit[("audit chain<br/>/var/lib/hannah-system")]
  end
  subgraph Linux["Linux"]
    Pkg["apt / flatpak / snap"]
    Sys["systemd, NetworkManager,<br/>PipeWire, BlueZ, /proc, /sys"]
  end
  Cloud["HANNAH server<br/>gateway, workforce, sync"]
  Local["Local model server<br/>Ollama / LM Studio / vLLM"]

  App -- "Unix socket, JSON lines,<br/>method allowlist" --> Intel
  Ext -- "D-Bus / socket" --> Intel
  Intel --> Mem
  Intel -- "typed action + approval token" --> Broker
  Broker --> Polkit
  Broker --> Audit
  Broker --> Pkg
  Broker --> Sys
  Intel -- "HTTPS, cloud modes only" --> Cloud
  Intel -- "localhost HTTP" --> Local
```

Rules the arrows carry:
- The caller of every socket is identified by the kernel (SO_PEERCRED), never by what it sends.
- Model output can only produce a plan of allowlisted actions; the broker validates parameters, checks the risk class, asks polkit or the user, runs a narrow helper with a timeout, verifies the result and writes the audit record.
- Private and Offline requests never reach the cloud arrow; the router enforces it on every fallback.

## 4. Separation of the OS from the web app

- The web app never contains OS code paths that run without the OS: `client/src/services/HannahOS.ts` reports unavailable off HANNAH OS, and every OS screen shows that.
- Secrets and root never reach frontend code. Tokens live in the server vault or, on the OS, the user's keyring.
- The OS packages (`hannah-os/platform` as a deb, the app `.deb`, images) are built and released separately from the website, which deploys from `main` to Vercel.

## 5. Install, update, recovery

- **Images**: mkosi from one common core plus edition plus board (ADR 0002, 0009). Root is read-only and A/B; `/var` holds machine and user data.
- **Updates**: systemd-sysupdate writes the inactive slot; boot counting rolls back a slot that doesn't come up (`hannah_os/updates.py`, `bootcheck.py`). Signing needs keys (L2). Apps update through Flatpak and apt via the broker; the desktop app updates with the image.
- **Recovery**: diagnostics, failed-service recovery, factory reset with typed confirmation (`hannah_os/recovery.py`). The installer refuses unsafe targets and never formats without explicit confirmation (`hannah_os/installer.py`).

## 6. Future editions

Robot, IoT and Industrial editions share the common core and services. The device abstraction (`server/devices`, `hannah-os/runtime`), capability registry and robot runtime (`robot-os/`) are extension points. Safety stays out of the model's reach: motion goes through the robot runtime's limits and an independent e-stop; no model controls motors directly.
