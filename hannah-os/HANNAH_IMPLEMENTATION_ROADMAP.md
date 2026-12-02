# HANNAH OS Desktop Alpha — implementation roadmap

The phases of the Desktop Alpha master prompt (§21), what already exists for each, what is being built, and what stays blocked. Status per requirement: `HANNAH_IMPLEMENTATION_STATUS.md`. Where to resume: `HANNAH_CONTINUATION_CHECKPOINT.md`.

Two workstreams run in parallel: **A, operating system** (phases 1–4, 11–12) and **B, intelligence** (phases 5–10). They meet at the Intelligence Service socket and the broker's action schema.

## Phases

| Phase | State on 2026-12-02 | Done | Being built now | Blocked by |
|---|---|---|---|---|
| 0 Codebase audit | **Done** | `HANNAH_REPOSITORY_AUDIT.md`, `HANNAH_OS_ARCHITECTURE.md`, `HANNAH_TECHNICAL_DECISIONS.md`, this roadmap, generated status and checkpoint | — | — |
| 1 Foundation and dev infrastructure | Done for CI | CI builds every suite, installers and images; dev environment assessed | — | Local VM by owner's choice (D-6) |
| 2 HANNAH Linux image | Built, VM boot-checked in CI | Five editions, x86-64 and arm64; x86-64 boots in QEMU and passes the image check | GNOME session wiring and first-run handoff (P09) | H2 (hardware, published image), L2 (signing) |
| 3 System services | Built, unit-tested | Broker (83 actions), state, notifications, updates, recovery, installer, first boot | Resource metrics: GPU/VRAM, per-app, boot, service health; printers and input devices (P10) | L1 (run as root on Ubuntu) |
| 4 Desktop experience | Partial | Super+Space, tray autostart, Nautilus actions, branding | Settings map of 22 sections + first-run (P04), universal search (P05, P08), desktop home (P12), app manager UI (P06), Shell extension and search provider (P08, P09) | L1 for a real GNOME session |
| 5 AI intelligence core | Built | Gateway with 7 modes, Intelligence Service, plans from the allowlist, approvals, verification | Local Only and Offline modes in the app, honest capability negotiation (P01) | H5 (live model run) |
| 6 Memory and context | Built | OS and app memory, scopes, retention, export, forget, encrypted sync | Category controls, "continue my X", keyring vault, OS-side global pause (P07) | — |
| 7 Voice | Built | STT/TTS engines, wake word, en/hi/mr | Hinglish, voice style and prosody, same authorization path for voice (P13) | Voice evaluation on real audio hardware |
| 8 3D character | Partial | R3F scene, rig, lip-sync, four states, reduced motion | Ten states, labelled temporary asset, asset spec, no-GPU fallback, companion window (P02) | **A1** (original rigged model) |
| 9 Computer use | Partial | Playwright browser with human handoff; macOS desktop control | Linux AT-SPI adapter (P11); takeover controls (P03) | L1 for real AT-SPI |
| 10 Autonomous workforce | Built | Bots, templates, delegation, durable tasks, approvals, vault, routines | Pause/resume/inspect/take over, global pause, the ten named agents (P03) | — |
| 11 Apps, files, devices | Built in the services | deb/snap/Flatpak via the broker, file plans with preview | App manager UI and bridge (P06), duplicates and project detection (P08), device classes (P10) | Real installs on Ubuntu (L1) |
| 12 Updates, install, recovery | Built, unit-tested | A/B sysupdate, rollback, installer, factory reset | — | L2 (signing), H2 (real disks) |
| 13 Integration and Alpha release | Not started | — | Architecture and security docs (P14) | All of the above; H6 (security review) |

## Packages in flight

The Desktop Alpha workflow builds each package in its own git worktree; a reviewer tries to refute it; a fixer addresses what the reviewer found; the lead merges what survives, one package at a time, with the full suites run after each.

| Package | Spec | Owns |
|---|---|---|
| P01 gateway modes and capabilities | §5, §16 | `server/router.js`, `server/gateway.js` and tests |
| P02 companion character | §10, §20, §23 | `client/src/components/AvatarScene.tsx`, `client/src/services/avatar/` |
| P03 workforce takeover and pause | §7, §13, §17 | `server/workforce/{runner,tasks,routines,proactive}.js` |
| P04 settings map and first run | §14, §18 | `client/src/components/SettingsPage.tsx`, `client/src/services/settingsMap.ts` |
| P05 universal search (app/server) | §4 | `server/search.js`, `client/src/services/UniversalSearch.ts` |
| P06 OS app manager and bridge | §11, §6 | `hannah_os/catalog/apps.py`, `hannah_os/apps/`, `hannah_os/api.py` |
| P07 OS memory, continuity, vault, pause | §8, §17 | `hannah_os/memory.py`, `memory_sync.py`, `vault.py` |
| P08 OS search index and files | §4, §12 | `hannah_os/search.py`, `shell_search.py`, `files_insight.py` |
| P09 GNOME desktop integration | §3, §4, §5, §17 | `images/mkosi/editions/desktop/`, ADR 0012 |
| P10 resources, local AI, devices | §3, §15, §16 | `hannah_os/state/` |
| P11 Linux AT-SPI control | §7 | `client/plugins/desktop-tools/electron/dist/control.mjs`, `client/native/linux-control/` |
| P12 desktop home | §4, §23 | `client/src/components/Dashboard.tsx`, `client/src/components/home/` |
| P13 voice: Hinglish and style | §9 | `client/src/services/{VoiceEngines,SpeechService,VoiceService}.ts` |
| P14 architecture and security docs | §2, §17, §24 | `HANNAH_OS_MASTER_ARCHITECTURE.md`, `HANNAH_OS_SECURITY_ARCHITECTURE.md`, `HANNAH_OS_DEPLOYMENT_GUIDE.md` |

## After the packages

1. Merge and wire integration points (navigation, settings registration, image package lists).
2. Update the DA entries in `PROGRESS.json` from each package's tests; regenerate the pages.
3. Push; watch Build HANNAH and HANNAH OS Images.
4. Next Mac-buildable work: desktop benchmark harness (DA.35, measured in CI on a VM, labelled as such), Alpha release notes (DA.36), retiring the legacy duplicates if the owner agrees.
5. Owner actions that unblock the rest: an original 3D model and a decision on the bundled one (A1); a test machine or VM with a display for the GNOME session (L1, H2); a provider key for live runs (H5); signing keys (L2); a security reviewer (H6).
