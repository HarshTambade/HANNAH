# HANNAH repository audit (Desktop Alpha, Phase 0)

Audit of 2 December 2026, at commit `38b2174` (release 1.9.0). It answers what exists, what works and how we know, what is mocked or duplicated, and what is missing for the HANNAH OS Desktop Alpha. Status per requirement is in `HANNAH_IMPLEMENTATION_STATUS.md` (Desktop Alpha) and `HANNAH_OS_IMPLEMENTATION_TRACKER.md` (everything), both generated from `PROGRESS.json`.

"Works" below means a test exercises it and that test passed in CI on 38b2174 (run 46911365174) or locally today. A UI that exists is not counted as working.

## 1. What the repository is

One git repository with 1,809 tracked files:

| Path | Files | What it is |
|---|---|---|
| `client/` | 630 | The HANNAH app: React 19 + Vite + TypeScript. Built as the web/PWA app, the Android and iOS apps (Capacitor 8) and the desktop app (Electron through `@capawesome/capacitor-electron`). Three.js/R3F companion, voice, workforce screens. |
| `server/` | 359 | The API: Node + Express. Model Gateway and router, accounts, workforce (agents, tasks, approvals, vault, browser computers), devices, documents, channels, MCP, downloads/updates. Postgres in production (Neon), PGlite in tests, SQLite/Mongo adapters. |
| `hannah-os/` | 363 | The operating system: `platform/` (stdlib-Python system services: broker, Intelligence Service, memory, models, apps, files, updates, recovery, installer, first boot, voice, skills), `images/` (mkosi image builds for five editions and three boards), `runtime/` (device hub: 9 protocols), `adr/`, `sdk/`, `profiles/`, the tracker. |
| `robot-os/` | 159 | The robot runtime and Robot OS image tests (motors, safety, ROS 2 bridge, sensors, updates). |
| `robotics/` | 96 | Robotics planning, safety design and its own tracker. |
| `e2e/` | 25 | Playwright browser tests. |
| `apps/` | 24 | An older, parallel app (`apps/frontend`, `apps/desktop`, `apps/mobile`) kept as npm workspaces. See §4. |
| `backend/` | 23 | An older Python fallback API (`python3 -m backend.run`). See §4. |
| `docs/`, `scripts/`, `.github/` | 94 | Product docs, release/check scripts, CI. |

## 2. Existing functionality by area

| Area | Where | Evidence it works | Notes |
|---|---|---|---|
| Frontend | `client/src` | 565 Vitest tests, 46 desktop-tool tests, 143 Playwright tests (1 skipped) | Same React code for web, mobile and desktop. |
| Backend API | `server/` | 974 server tests (node:test) | One known flaky test reruns clean. |
| Database | `server/db`, PGlite in tests | `*.pglite.test.js` suites | Production on Neon Postgres (`HANNAH_DATABASE_URL`). |
| Authentication | `server/accounts.js`, `api-security.js` | `accounts.test.js`, `accounts.pglite.test.js`, `api-security.test.js` | Sessions plus developer API keys (`hk_`); sensitive changes need a session. |
| Model Gateway | `server/gateway.js`, `server/router.js`, `server/providers/` | `gateway.test.js`, `router.test.js` | One gateway, 7 modes (quality, balanced, budget, fastest, private, offline, custom); privacy enforced on fallback. Live provider tests need keys (`models-live.test.js`). |
| Agent orchestration | `server/workforce/` | `workforce*.test.js` | Bots, templates, delegation, handoffs, durable tasks, approvals, vault, routines, proactive signals, artifacts. |
| Computer use | `server/workforce/browser.js`; `client/plugins/desktop-tools` | `workforce.liveview.test.js`, `control.test.mjs` | Playwright browser with human handoff; desktop control on macOS (Accessibility). No Linux AT-SPI adapter. |
| Memory (app) | `server/` memory and `client` sync | server and client suites | Account sync in `client/src/services/AccountSync.ts` (live, through `server/account-changes.js`). |
| Memory (OS) | `hannah-os/platform/hannah_os/memory.py` | `test_memory.py`, `test_memory_sync.py` | Per-user SQLite, scopes, retention, export, forget, secrets refused, AES-256-GCM sync matching the client. |
| Voice | `client/src/services/{VoiceEngines,SpeechService,VoiceService,WakeWord}.ts`; `hannah_os/intelligence/voice.py` | `VoiceEngines.test.ts`, `WakeWord.test.ts`, `test_voice.py` | en-US, hi-IN, mr-IN; on-device "Hey HANNAH"; whisper.cpp and Piper on the OS. No Hinglish mode. |
| 3D companion | `client/src/components/AvatarScene.tsx`, `client/src/services/avatar/` | `AvatarRig.test.ts` | Idle, listening, thinking, speaking; blink, gaze, lip-sync, reduced motion. **The model is not original** (§5). |
| Desktop app | Electron via Capacitor | Electron CI jobs (Windows, macOS, Linux) | Auto-update from GitHub releases; macOS builds are unsigned. |
| Mobile | Capacitor Android/iOS | Android and iOS CI jobs | In-app update notice. |
| OS services | `hannah-os/platform` | 379 tests (3 skipped) | Broker with 83 allowlisted actions, polkit, hash-chained audit; Intelligence Service; notifications; schedules. Run on macOS with fakes; never run as root on Ubuntu (blocker L1). |
| OS images | `hannah-os/images` | 85 image tests; CI builds and boots x86-64 images in QEMU | Five editions on Ubuntu 26.04 with GNOME 50 on Wayland for desktop/developer. Boot check reaches multi-user, not a graphical login. |
| Device hub | `hannah-os/runtime` | 180 tests | MQTT, Modbus TCP/RTU, HTTP, OPC UA, BLE, Matter, Z-Wave, Zigbee, against simulators only. |
| Robotics | `robot-os/`, `robotics/` | 421 robot-os tests, 195 robot runtime tests | No ROS 2, Gazebo or robot has run any of it. |
| Build and deploy | `.github/workflows/`, `vercel.json` | Build HANNAH green on 38b2174 | Web deploys to Vercel on push to main; installers publish from `v*` tags. |

## 3. Incomplete functionality and mocks

- **Linux-only paths are fixture-tested.** systemd, polkit prompts, NetworkManager, PipeWire, BlueZ, flatpak/apt installs and AT-SPI are exercised through fakes in `hannah-os/platform/tests/fakes.py` and fixtures. None has run as root on Ubuntu 26.04 (L1).
- **Device protocols are tested against HANNAH's own simulators** (`hannah-os/runtime/hannah_edge/sim/`), never against a product (H1, H3).
- **Live model runs**: provider adapters are tested on recorded responses; `models-live.test.js` needs credentials (H5).
- **Companion states**: only four of the ten states in the spec exist; there is no detachable companion window.
- **Settings**: there is no single map of the 22 sections in spec §14, and nothing shows which are wired to a real service or unavailable.
- **Search**: no universal, permission-aware search across apps, files, settings, skills, tasks and actions.
- **Task takeover**: tasks can be cancelled and approved; there is no pause/resume/inspect/take-over of a running task, and no global assistant pause.
- **First boot**: the OS wizard covers locale, user, hostname, network, enrolment and AI privacy, but not AI providers, local model, voice or character.
- **Performance**: `PERFORMANCE_BASELINE.json` measures the device hub only; there is no desktop benchmark.

These gaps are the Desktop Alpha packages P01 to P14 (see `HANNAH_IMPLEMENTATION_ROADMAP.md`).

## 4. Duplicate services

| Duplicate | Of | State | Recommendation |
|---|---|---|---|
| `apps/frontend` (own `LLMRouter.ts`, `NativeLLM.ts`, `VoiceService.ts`, `Avatar.tsx`) | `client/` and the server gateway | An early prototype; still an npm workspace; not deployed | Retire once the owner agrees; nothing depends on it. |
| `apps/desktop` (Electron static server) | the Capacitor Electron build in `client/` | Not used by the release workflow | Retire with `apps/frontend`. |
| `backend/` (Python `llm_router.py`, `task_spine.py`, `audit_logger.py`) | `server/` gateway, workforce and audit | Run in CI (`pytest backend/tests`, 17 tests); `npm run dev:python-fallback` | Keep only if the Python fallback is wanted; otherwise retire. It must not grow a second gateway. |
| `CONTINUATION_CHECKPOINT.json` | `HANNAH_CONTINUATION_CHECKPOINT.md` (generated) | Last updated 2026-11-23 | Superseded; the generated page is the checkpoint now. |

Nothing was deleted in this phase.

## 5. Security and legal issues

1. **The 3D model is a third-party fan model.** `client/public/models/avatar.glb` (and `apps/frontend/public/models/avatar.glb`) is byte-identical to `uruha_rushia_-_hololive_vtuber.glb` in the repository root, a fan model of a real VTuber. Its licence is unknown and it is not an original HANNAH character. Blocker **A1**; the owner decides whether it may stay as a temporary asset.
2. **Unsigned builds.** macOS desktop builds are unsigned, so macOS auto-update can't install; Windows builds are unsigned unless certificates are configured. No Secure Boot or update-signing keys exist (L2).
3. **No independent security review** (H6). The design is in `HANNAH_OS_SECURITY_ARCHITECTURE.md`; tests cover the broker, hardening and the red-team suite.
4. **Dependency advisories** are gated in CI (`scripts/audit-gate.mjs`). Today's tar, minimatch and cross-spawn advisories were fixed in all four lockfile targets, including the generated `client/electron`.
5. **Duplicate code paths** (§4) are attack surface that receives less attention than the main code.

## 6. Missing dependencies

For the work that can be done here, none. Node 25, npm 11, Python 3.14, git and gh are present; the OS services use the Python standard library (plus `cryptography` for memory sync).

Not installed, by the owner's decision, and done in CI instead: Docker, QEMU, mkosi, ROS 2, Gazebo. Rust is not installed and isn't needed: no component requires it yet (see `HANNAH_TECHNICAL_DECISIONS.md`, D-3).

## 7. Development environment

| | |
|---|---|
| Machine | Apple M2, 8 cores, 16 GiB RAM, macOS 27.0.1 (arm64) |
| Disk | 228 GiB, **17 GiB free**: too little for local image builds even if mkosi were installed |
| Virtualization | Hypervisor.framework is supported (`kern.hv_support=1`); no VM tool is installed |
| Toolchains | Node v25.9.0, npm 11.12.1, Python 3.14.6, git 2.53, gh 2.102; no Rust, Go, Docker, QEMU, mkosi, flatpak |
| Linux builds and boots | GitHub Actions: `hannah-os-images.yml` builds every edition for x86-64 and arm64 and boots x86-64 in QEMU with OVMF (`--image-check`); `build.yml` runs every test suite and the installers |
| What this machine can't verify | Anything that needs Linux as the running OS: systemd units, polkit prompts, GNOME session, AT-SPI, PipeWire, NetworkManager, real package installs |

## 8. Baseline build

At 38b2174 every Build HANNAH job passed: security and test gates (lint, types, client, server, backend, platform, hub, robot runtime, images, robot-os, audit and licence checks), browser end-to-end, web/PWA, Electron on Windows, macOS and Linux, Android, iOS and the red-team suite. The HANNAH OS image workflow on 8bf3e4c and 38b2174 built every edition; the x86-64 images booted in QEMU and passed the image check (desktop on 38b2174 was still running at the time of writing). Client lint has 3 warnings and no errors.
