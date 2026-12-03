# HANNAH OS Desktop Alpha — implementation status

Generated from `PROGRESS.json` (stage DA) by `hannah-os/tools/progress.py`. Edit the JSON, not this page. Every other requirement is in `HANNAH_OS_IMPLEMENTATION_TRACKER.md`.

Updated 2026-12-02. VERIFIED means the named tests pass at the level given (unit, server, sim, browser); none of it is a hardware result. "sim" is a simulator or a QEMU virtual machine, never a physical device.

| Status | Count |
|---|---|
| NOT_STARTED | 2 |
| IN_PROGRESS | 0 |
| IMPLEMENTED | 9 |
| TESTING | 0 |
| VERIFIED | 27 |
| BLOCKED_EXTERNAL_DEPENDENCY | 2 |

## Operating system

| # | Feature | Status | Where it is | Tests | Depends on | Acceptance | Remaining | Blocked by |
|---|---|---|---|---|---|---|---|---|
| DA.1 | A Linux-based operating environment (Ubuntu 26.04, GNOME, systemd) | IMPLEMENTED | `hannah-os/images/mkosi/common/mkosi.conf`, `hannah-os/images/editions.json` | — | L1.3 | An image built from this repo boots and runs HANNAH's services on Linux. | Boot on a real x86-64 machine. x86-64 images build and boot to the image check in QEMU on GitHub Actions; nothing has run on hardware. | — |
| DA.2 | Bootable development image | IMPLEMENTED | `hannah-os/images/build.sh`, `.github/workflows/hannah-os-images.yml` | `test_editions.py` | DA.1 | The developer image boots in a clean VM. | Publish a downloadable image; boot on hardware. Built and boot-checked in QEMU in CI with --image-check; release images are not built with it. | H2 |
| DA.3 | Working GNOME desktop session | IMPLEMENTED | `hannah-os/images/mkosi/editions/desktop/mkosi.conf`, `hannah-os/adr/0012-desktop-alpha-shell-layer.md` | — | DA.1 | A user logs in to GNOME on Wayland with HANNAH in the tray. | The CI boot check reaches multi-user, not the graphical session. The HANNAH Shell extension (status, pause, sharing indicator) and the first-run handoff are built and checked only statically; none has run in GJS or a GNOME 50 session. | L1 |
| DA.4 | User accounts (first-boot account creation) | VERIFIED | `hannah-os/platform/hannah_os/firstboot.py` | `test_firstboot.py` (unit) | — | First boot creates the owner account with no shared password. | Run on a real first boot. Unit-tested with fakes; not run as root on Ubuntu (L1). | — |
| DA.5 | System services (broker, Intelligence Service, notifications) | VERIFIED | `hannah-os/platform/hannah_os/broker.py` | `test_broker.py`, `test_intelligence.py`, `test_notify.py` (unit) | — | Services start under systemd and answer over their sockets. | Run under systemd and polkit on Ubuntu. Peer credentials and sockets tested on macOS; systemd and polkit paths are fixture-tested (L1). | — |
| DA.6 | Basic device management | VERIFIED | — | `test_state.py`, `test_hal.py` (unit) | — | Displays, audio, network, Bluetooth and storage are listed from Linux subsystems. | Run on real hardware. Displays, audio, network, Bluetooth, storage, printers (lpstat) and input devices (/proc/bus/input) from recorded output and fixture trees. | — |
| DA.7 | Application management (deb, snap, Flatpak via the broker) | VERIFIED | `hannah-os/platform/hannah_os/catalog/apps.py`, `client/src/components/SystemPage.tsx` | `test_apps.py` (unit) | — | Install, remove and update go through approval and the broker. | Real installs over the network on Ubuntu 26.04. The System screen shows package info, verified source and Flatpak permissions, and plans every install, removal, update and launch for approval. | — |
| DA.8 | System monitoring with honest 'unavailable' values | VERIFIED | — | `test_state.py` (unit) | — | Every metric is measured or shown as unavailable. | Run on real hardware. GPU and VRAM (nvidia-smi, DRM), per-app use from cgroups, boot time (systemd-analyze) and failed services, from recorded output. The summary's tool commands run inside the action rather than through the broker executor, so they aren't in the audit record yet. | — |

## AI intelligence

| # | Feature | Status | Where it is | Tests | Depends on | Acceptance | Remaining | Blocked by |
|---|---|---|---|---|---|---|---|---|
| DA.9 | Model Gateway with routing modes and fallbacks | VERIFIED | `server/router.js`, `server/gateway.js` | `router.test.js`, `gateway.test.js`, `capabilities.test.js` (server) | — | Requests route by mode and privacy, with honest capabilities. | Live runs against each provider (H5). Eight modes: Best quality, Balanced, Budget, Fastest, Local only, Private, Offline, Custom. Capabilities are reported with their source; unknown values are null, not guessed. | — |
| DA.10 | At least one working cloud model integration | IMPLEMENTED | — | `models-live.test.js` | — | A live request to a cloud provider returns a structured answer. | Run the live tests with a provider key. Provider adapters are tested against recorded responses; the live test needs credentials. | H5 |
| DA.11 | At least one working local model integration | IMPLEMENTED | `hannah-os/platform/hannah_os/models.py` | `test_models.py` | — | A local OpenAI-compatible server (Ollama, LM Studio) answers on supported hardware. | Run against a real local server. | H5 |
| DA.12 | Intelligence Service (request, plan, approval, verified report) | VERIFIED | — | `test_intelligence.py`, `test_integration_pipeline.py` (unit) | — | A request becomes an allowlisted plan, approved and verified. | A live model plan (H5). | — |
| DA.13 | Persistent, user-controlled memory | VERIFIED | `hannah-os/platform/hannah_os/memory.py` | `test_memory.py`, `test_memory_sync.py`, `test_continuity.py`, `test_service_wiring.py` (unit) | — | Memory survives restarts; view, export, forget, retention and sync control work. | — Categories, corrections, per-kind switches and retention; 'continue my X' is answered from stored memory by the Intelligence Service; tokens are kept in the OS keyring (secret-tool), not in memory. | — |
| DA.14 | User permissions (polkit, risk classes, approval) | VERIFIED | — | `test_broker.py`, `test_hardening.py` (unit) | — | Unauthorized actions are rejected and recorded. | Real polkit prompts on Ubuntu (L1). | — |
| DA.15 | Structured, allowlisted system actions | VERIFIED | — | `test_catalog_actions.py`, `test_catalog_more_actions.py`, `test_catalog_registry.py` (unit) | — | Only typed actions exist; no shell. | — | — |
| DA.16 | Action verification | VERIFIED | — | `test_catalog_actions.py` (unit) | — | Each action's result is checked after it runs. | — | — |

## Companion

| # | Feature | Status | Where it is | Tests | Depends on | Acceptance | Remaining | Blocked by |
|---|---|---|---|---|---|---|---|---|
| DA.17 | Original HANNAH character design (rigged model) | BLOCKED_EXTERNAL_DEPENDENCY | — | — | — | An original, licensed, rigged GLB with face rig, blendshapes and the ten state clips. | Commission or create the model. | A1 |
| DA.18 | 3D model integration (loading, lighting, LOD, fallbacks) | VERIFIED | `client/src/components/AvatarScene.tsx` | `AvatarRig.test.ts`, `CompanionState.test.ts` (unit) | DA.17 | The model renders, animates and falls back when 3D is unavailable. | Replace the temporary model (A1). Rendering on real GPUs is unmeasured. The bundled model is a third-party temporary asset (A1); 2D fallback for no WebGL, software rendering or low memory; reduced motion honoured. | — |
| DA.19 | Facial and body animation | IMPLEMENTED | `client/src/services/avatar/AvatarRig.ts` | `AvatarRig.test.ts` | DA.17 | Expressions and clips for each state. | Face rig, blendshapes and clips for the ten states on an original model (A1). Expressions and procedural motion for the ten states drive the temporary model. | — |
| DA.20 | Voice integration (STT, TTS, wake word) | VERIFIED | — | `VoiceEngines.test.ts`, `WakeWord.test.ts`, `test_voice.py` (unit) | — | The user speaks to HANNAH and hears an answer. | Hinglish mode; voice quality on real speakers. | — |
| DA.21 | Listening and speaking states | VERIFIED | `client/src/services/avatar/expressions.ts` | `CompanionState.test.ts` (unit) | — | The companion shows listening, thinking and speaking. | Explaining has no producer (replies don't stream). Ten states: idle, listening, thinking, speaking, happy, concerned, working, explaining, warning, sleeping. Working comes from the agent acting, warning from a pending approval, concerned from a failed request. | — |
| DA.22 | Desktop companion controls (minimize, move, resize, hide) | IMPLEMENTED | `client/src/components/CompanionWindow.tsx`, `client/src/services/companionWindow.ts` | `CompanionState.test.ts` | — | The companion window can be minimized, moved, resized, hidden and customized. | The Electron window (move, resize, minimize, tray restore) is checked by source-level tests only; not run on Windows, macOS or Linux. | — |

## Autonomous

| # | Feature | Status | Where it is | Tests | Depends on | Acceptance | Remaining | Blocked by |
|---|---|---|---|---|---|---|---|---|
| DA.23 | Application control | IMPLEMENTED | `client/plugins/desktop-tools/electron/dist/control.mjs`, `client/native/linux-control/hannah_atspi_control.py` | `control.test.mjs`, `test_hannah_atspi_control.py` | — | HANNAH opens and operates an authorized app. | Run the AT-SPI adapter against a real GNOME accessibility bus. macOS Accessibility control is tested; the Linux AT-SPI adapter is tested only with a fake Atspi module. | — |
| DA.24 | Browser automation | VERIFIED | `server/workforce/browser.js` | `workforce.liveview.test.js` (server) | — | Playwright tasks run with human handoff; no CAPTCHA or MFA bypass. | — | — |
| DA.25 | Approved file operations with preview | VERIFIED | `hannah-os/platform/hannah_os/catalog/files.py` | `test_catalog_files.py`, `test_files_insight.py` (unit) | — | Bulk operations show a preview and need confirmation. | — Duplicates and project detection added; deletes are never silent. | — |
| DA.26 | Task tracking (durable tasks) | VERIFIED | `server/workforce/tasks.js` | `workforce.test.js` (server) | — | Tasks keep state across restarts. | — | — |
| DA.27 | Agent management | VERIFIED | `server/workforce/bots.js` | `workforce.test.js` (server) | — | Agents with roles, tools and revocable permissions. | — Templates cover the ten named agents of §13. | — |
| DA.28 | Human takeover (stop, pause, resume, inspect) and global pause | VERIFIED | `server/workforce/runner.js`, `server/workforce/pause.js`, `hannah-os/platform/hannah_os/intelligence/pause.py` | `workforce.takeover.test.js`, `test_pause.py`, `test_service_wiring.py`, `WorkforceTakeover.test.ts` (server, unit) | — | A user can stop, pause, resume and take over a running task; a global pause stops the assistant. | — Pause, stop, resume, inspect and take over a running task; an account-wide pause for the server's agents; a per-user pause on HANNAH OS that the Intelligence Service enforces on ask, approve, scheduled runs and app plans. | — |
| DA.29 | Audit history | VERIFIED | — | `test_audit_recovery.py`, `test_broker.py` (unit) | — | Every action is in a hash-chained audit log. | — | — |

## Production

| # | Feature | Status | Where it is | Tests | Depends on | Acceptance | Remaining | Blocked by |
|---|---|---|---|---|---|---|---|---|
| DA.30 | Security review | BLOCKED_EXTERNAL_DEPENDENCY | `hannah-os/HANNAH_OS_SECURITY_ARCHITECTURE.md` | — | — | An independent reviewer signs off. | Engage a reviewer. | H6 |
| DA.31 | Testing (unit, server, browser, image boot) | VERIFIED | `.github/workflows/build.yml` | `router.test.js`, `test_broker.py`, `test_editions.py` (unit, server, browser) | — | CI runs every suite on every push. | Hardware and VM test levels. | — |
| DA.32 | Installation documentation | IMPLEMENTED | `hannah-os/HANNAH_OS_DEPLOYMENT_GUIDE.md` | — | — | A user can follow it to install. | Steps for a released image, once one exists. | — |
| DA.33 | Update strategy (A/B, signed) | VERIFIED | `hannah-os/platform/hannah_os/updates.py` | `test_updates.py` (unit) | — | Updates apply to the inactive slot and roll back on failed boot. | Signing keys and a real A/B boot (L2, H2). | — |
| DA.34 | Recovery strategy | VERIFIED | `hannah-os/platform/hannah_os/recovery.py` | `test_recovery.py` (unit) | — | Diagnostics, failed-service recovery and factory reset with confirmation. | A recovery boot on real disks. | — |
| DA.35 | Performance report for the desktop | NOT_STARTED | — | — | — | Measured startup, memory and inference numbers on named hardware. | Measure on hardware. PERFORMANCE_BASELINE.json covers the device hub only. | — |
| DA.36 | Alpha release documentation | NOT_STARTED | — | — | — | Release notes listing what works, what is simulated and what is blocked. | Write it when the Alpha candidate exists. | — |

## Desktop experience

| # | Feature | Status | Where it is | Tests | Depends on | Acceptance | Remaining | Blocked by |
|---|---|---|---|---|---|---|---|---|
| DA.37 | Settings: the 22 sections of §14, each wired to a service or shown as unavailable | VERIFIED | `client/src/services/settingsMap.ts`, `client/src/components/SettingsPage.tsx` | `SettingsMap.test.ts` (unit) | — | Every section works or says why it's unavailable. | No DOM or browser test of the settings screen. | — |
| DA.38 | Universal, permission-aware search (app palette, server, OS index, GNOME search provider) | VERIFIED | `server/search.js`, `client/src/services/UniversalSearch.ts`, `hannah-os/platform/hannah_os/search.py`, `hannah-os/platform/hannah_os/shell_search.py` | `search.test.js`, `UniversalSearch.test.ts`, `test_search.py`, `test_shell_search.py` (server, unit) | — | Apps, files, folders, settings, skills, notes, projects, tasks, devices and actions; never another user's data. | The GNOME search provider has not run in a GNOME session (L1). | — |
| DA.39 | Optional desktop home: companion, projects, recent work, agents, tasks, resources, notifications, devices, quick actions | VERIFIED | `client/src/components/Dashboard.tsx`, `client/src/services/desktopHome.ts` | `DesktopHome.test.ts` (unit) | — | Each card loads and fails on its own, and can be hidden. | Resources on a real HANNAH OS (L1). | — |
| DA.40 | HANNAH first run in the app: privacy, AI providers, local model, voice, companion | VERIFIED | `client/src/components/firstrun/HannahOSFirstRun.tsx`, `client/src/services/firstRun.ts` | `FirstRun.test.ts`, `test_service_wiring.py` (unit) | — | Shown once on HANNAH OS, every step skippable, rerunnable from Settings; finishing it tells the desktop session (firstrun.done). | Language, network and the account are GNOME's own setup; the handoff has not run in a GNOME session (L1). | — |

## Blockers

| Id | What is missing | What the owner provides |
|---|---|---|
| H2 | No Linux build host with ubuntu-image or snapcraft, and no board to boot | A Linux machine (or CI job) and a target board or virtual machine |
| H5 | No live language model run in the development environment | A provider key the owner is willing to use for tests |
| H6 | No independent security review | A reviewer who did not write the code |
| L1 | No Ubuntu 26.04 machine to run the system services as root under systemd, polkit and a real desktop session | A Linux computer or VM the owner provides, or the CI job once main is pushed |
| A1 | No original HANNAH 3D character: the bundled client/public/models/avatar.glb is byte-identical to a third-party fan model of a real VTuber (uruha_rushia_-_hololive_vtuber.glb), licence unknown | The owner checks that model's licence and commissions or creates an original, rigged HANNAH model (face rig, blendshapes, visemes, state clips) |
