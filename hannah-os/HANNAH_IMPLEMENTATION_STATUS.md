# HANNAH OS Desktop Alpha — implementation status

Generated from `PROGRESS.json` (stage DA) by `hannah-os/tools/progress.py`. Edit the JSON, not this page. Every other requirement is in `HANNAH_OS_IMPLEMENTATION_TRACKER.md`.

Updated 2026-12-02. VERIFIED means the named tests pass at the level given (unit, server, sim, browser); none of it is a hardware result. "sim" is a simulator or a QEMU virtual machine, never a physical device.

| Status | Count |
|---|---|
| NOT_STARTED | 3 |
| IN_PROGRESS | 1 |
| IMPLEMENTED | 10 |
| TESTING | 0 |
| VERIFIED | 20 |
| BLOCKED_EXTERNAL_DEPENDENCY | 2 |

## Operating system

| # | Feature | Status | Where it is | Tests | Depends on | Acceptance | Remaining | Blocked by |
|---|---|---|---|---|---|---|---|---|
| DA.1 | A Linux-based operating environment (Ubuntu 26.04, GNOME, systemd) | IMPLEMENTED | `hannah-os/images/mkosi/common/mkosi.conf`, `hannah-os/images/editions.json` | — | L1.3 | An image built from this repo boots and runs HANNAH's services on Linux. | Boot on a real x86-64 machine. x86-64 images build and boot to the image check in QEMU on GitHub Actions; nothing has run on hardware. | — |
| DA.2 | Bootable development image | IMPLEMENTED | `hannah-os/images/build.sh`, `.github/workflows/hannah-os-images.yml` | `test_editions.py` | DA.1 | The developer image boots in a clean VM. | Publish a downloadable image; boot on hardware. Built and boot-checked in QEMU in CI with --image-check; release images are not built with it. | H2 |
| DA.3 | Working GNOME desktop session | IMPLEMENTED | `hannah-os/images/mkosi/editions/desktop/mkosi.conf` | — | DA.1 | A user logs in to GNOME on Wayland with HANNAH in the tray. | The CI boot check reaches multi-user, not the graphical session; a graphical login has not been checked. | L1 |
| DA.4 | User accounts (first-boot account creation) | VERIFIED | `hannah-os/platform/hannah_os/firstboot.py` | `test_firstboot.py` (unit) | — | First boot creates the owner account with no shared password. | Run on a real first boot. Unit-tested with fakes; not run as root on Ubuntu (L1). | — |
| DA.5 | System services (broker, Intelligence Service, notifications) | VERIFIED | `hannah-os/platform/hannah_os/broker.py` | `test_broker.py`, `test_intelligence.py`, `test_notify.py` (unit) | — | Services start under systemd and answer over their sockets. | Run under systemd and polkit on Ubuntu. Peer credentials and sockets tested on macOS; systemd and polkit paths are fixture-tested (L1). | — |
| DA.6 | Basic device management | VERIFIED | — | `test_state.py`, `test_hal.py` (unit) | — | Displays, audio, network, Bluetooth and storage are listed from Linux subsystems. | Printers, keyboards, mice; run on real hardware. Read from /proc, /sys, nmcli, wpctl and bluetoothctl fixtures. | — |
| DA.7 | Application management (deb, snap, Flatpak via the broker) | VERIFIED | `hannah-os/platform/hannah_os/catalog/apps.py` | `test_apps.py` (unit) | — | Install, remove and update go through approval and the broker. | Real installs over the network on Ubuntu 26.04; the app UI for it. | — |
| DA.8 | System monitoring with honest 'unavailable' values | VERIFIED | — | `test_state.py` (unit) | — | Every metric is measured or shown as unavailable. | GPU/VRAM and per-app use. | — |

## AI intelligence

| # | Feature | Status | Where it is | Tests | Depends on | Acceptance | Remaining | Blocked by |
|---|---|---|---|---|---|---|---|---|
| DA.9 | Model Gateway with routing modes and fallbacks | VERIFIED | `server/router.js`, `server/gateway.js` | `router.test.js`, `gateway.test.js` (server) | — | Requests route by mode and privacy, with honest capabilities. | Local Only and Offline modes in the app; capability negotiation. | — |
| DA.10 | At least one working cloud model integration | IMPLEMENTED | — | `models-live.test.js` | — | A live request to a cloud provider returns a structured answer. | Run the live tests with a provider key. Provider adapters are tested against recorded responses; the live test needs credentials. | H5 |
| DA.11 | At least one working local model integration | IMPLEMENTED | `hannah-os/platform/hannah_os/models.py` | `test_models.py` | — | A local OpenAI-compatible server (Ollama, LM Studio) answers on supported hardware. | Run against a real local server. | H5 |
| DA.12 | Intelligence Service (request, plan, approval, verified report) | VERIFIED | — | `test_intelligence.py`, `test_integration_pipeline.py` (unit) | — | A request becomes an allowlisted plan, approved and verified. | A live model plan (H5). | — |
| DA.13 | Persistent, user-controlled memory | VERIFIED | `hannah-os/platform/hannah_os/memory.py` | `test_memory.py`, `test_memory_sync.py` (unit) | — | Memory survives restarts; view, export, forget, retention and sync control work. | Category disable/correct and 'continue my X' on the OS. | — |
| DA.14 | User permissions (polkit, risk classes, approval) | VERIFIED | — | `test_broker.py`, `test_hardening.py` (unit) | — | Unauthorized actions are rejected and recorded. | Real polkit prompts on Ubuntu (L1). | — |
| DA.15 | Structured, allowlisted system actions | VERIFIED | — | `test_catalog_actions.py`, `test_catalog_more_actions.py`, `test_catalog_registry.py` (unit) | — | Only typed actions exist; no shell. | — | — |
| DA.16 | Action verification | VERIFIED | — | `test_catalog_actions.py` (unit) | — | Each action's result is checked after it runs. | — | — |

## Companion

| # | Feature | Status | Where it is | Tests | Depends on | Acceptance | Remaining | Blocked by |
|---|---|---|---|---|---|---|---|---|
| DA.17 | Original HANNAH character design (rigged model) | BLOCKED_EXTERNAL_DEPENDENCY | — | — | — | An original, licensed, rigged GLB with face rig, blendshapes and the ten state clips. | Commission or create the model. | A1 |
| DA.18 | 3D model integration (loading, lighting, LOD, fallbacks) | IMPLEMENTED | `client/src/components/AvatarScene.tsx` | `AvatarRig.test.ts` | DA.17 | The model renders, animates and falls back when 3D is unavailable. | Ten states, no-GPU fallback, companion window. The bundled model is a third-party temporary asset (A1). | — |
| DA.19 | Facial and body animation | IMPLEMENTED | `client/src/services/avatar/AvatarRig.ts` | `AvatarRig.test.ts` | DA.17 | Expressions and clips for each state. | Clips for the states beyond idle/listening/thinking/speaking. | — |
| DA.20 | Voice integration (STT, TTS, wake word) | VERIFIED | — | `VoiceEngines.test.ts`, `WakeWord.test.ts`, `test_voice.py` (unit) | — | The user speaks to HANNAH and hears an answer. | Hinglish mode; voice quality on real speakers. | — |
| DA.21 | Listening and speaking states | IMPLEMENTED | `client/src/services/avatar/expressions.ts` | — | — | The companion shows listening, thinking and speaking. | Happy, concerned, working, explaining, warning, sleeping. | — |
| DA.22 | Desktop companion controls (minimize, move, resize, hide) | NOT_STARTED | — | — | — | The companion window can be minimized, moved, resized, hidden and customized. | Everything. | — |

## Autonomous

| # | Feature | Status | Where it is | Tests | Depends on | Acceptance | Remaining | Blocked by |
|---|---|---|---|---|---|---|---|---|
| DA.23 | Application control | IMPLEMENTED | `client/plugins/desktop-tools/electron/dist/control.mjs` | `control.test.mjs` | — | HANNAH opens and operates an authorized app. | Linux AT-SPI adapter. macOS Accessibility control is tested; Linux has none yet. | — |
| DA.24 | Browser automation | VERIFIED | `server/workforce/browser.js` | `workforce.liveview.test.js` (server) | — | Playwright tasks run with human handoff; no CAPTCHA or MFA bypass. | — | — |
| DA.25 | Approved file operations with preview | VERIFIED | `hannah-os/platform/hannah_os/catalog/files.py` | `test_catalog_files.py` (unit) | — | Bulk operations show a preview and need confirmation. | Duplicates and project detection. | — |
| DA.26 | Task tracking (durable tasks) | VERIFIED | `server/workforce/tasks.js` | `workforce.test.js` (server) | — | Tasks keep state across restarts. | — | — |
| DA.27 | Agent management | VERIFIED | `server/workforce/bots.js` | `workforce.test.js` (server) | — | Agents with roles, tools and revocable permissions. | The ten named agents of §13. | — |
| DA.28 | Human takeover (stop, pause, resume, inspect) and global pause | IN_PROGRESS | `server/workforce/runner.js` | — | — | A user can stop, pause, resume and take over a running task; a global pause stops the assistant. | Being built (Desktop Alpha package P03). | — |
| DA.29 | Audit history | VERIFIED | — | `test_audit_recovery.py`, `test_broker.py` (unit) | — | Every action is in a hash-chained audit log. | — | — |

## Production

| # | Feature | Status | Where it is | Tests | Depends on | Acceptance | Remaining | Blocked by |
|---|---|---|---|---|---|---|---|---|
| DA.30 | Security review | BLOCKED_EXTERNAL_DEPENDENCY | `hannah-os/HANNAH_OS_SECURITY_ARCHITECTURE.md` | — | — | An independent reviewer signs off. | Engage a reviewer. | H6 |
| DA.31 | Testing (unit, server, browser, image boot) | VERIFIED | `.github/workflows/build.yml` | `router.test.js`, `test_broker.py`, `test_editions.py` (unit, server, browser) | — | CI runs every suite on every push. | Hardware and VM test levels. | — |
| DA.32 | Installation documentation | IMPLEMENTED | `hannah-os/HANNAH_OS_DEPLOYMENT_GUIDE.md` | — | — | A user can follow it to install. | Desktop Alpha install steps once an image is released. | — |
| DA.33 | Update strategy (A/B, signed) | VERIFIED | `hannah-os/platform/hannah_os/updates.py` | `test_updates.py` (unit) | — | Updates apply to the inactive slot and roll back on failed boot. | Signing keys and a real A/B boot (L2, H2). | — |
| DA.34 | Recovery strategy | VERIFIED | `hannah-os/platform/hannah_os/recovery.py` | `test_recovery.py` (unit) | — | Diagnostics, failed-service recovery and factory reset with confirmation. | A recovery boot on real disks. | — |
| DA.35 | Performance report for the desktop | NOT_STARTED | — | — | — | Measured startup, memory and inference numbers on named hardware. | Measure on hardware. PERFORMANCE_BASELINE.json covers the device hub only. | — |
| DA.36 | Alpha release documentation | NOT_STARTED | — | — | — | Release notes listing what works, what is simulated and what is blocked. | Write it when the Alpha candidate exists. | — |

## Blockers

| Id | What is missing | What the owner provides |
|---|---|---|
| H2 | No Linux build host with ubuntu-image or snapcraft, and no board to boot | A Linux machine (or CI job) and a target board or virtual machine |
| H5 | No live language model run in the development environment | A provider key the owner is willing to use for tests |
| H6 | No independent security review | A reviewer who did not write the code |
| L1 | No Ubuntu 26.04 machine to run the system services as root under systemd, polkit and a real desktop session | A Linux computer or VM the owner provides, or the CI job once main is pushed |
| A1 | No original HANNAH 3D character: the bundled client/public/models/avatar.glb is byte-identical to a third-party fan model of a real VTuber (uruha_rushia_-_hololive_vtuber.glb), licence unknown | The owner checks that model's licence and commissions or creates an original, rigged HANNAH model (face rig, blendshapes, visemes, state clips) |
