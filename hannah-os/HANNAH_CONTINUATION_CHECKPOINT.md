# HANNAH OS — continuation checkpoint

Generated from `PROGRESS.json` ("checkpoint") by `hannah-os/tools/progress.py`. Edit the JSON, not this page.

Checkpoint of 2026-12-02.

## Completed

- Phase 0 of the Desktop Alpha: repository audit, environment assessment, architecture, decisions, roadmap, generated status and checkpoint (hannah-os/HANNAH_*.md).
- Release 1.9.0 published with installers for Windows, macOS, Linux and Android.
- Desktop Alpha packages P01 to P14 built, adversarially reviewed, fixed and merged: eight routing modes and capability negotiation, ten companion states with a 2D fallback and companion window, task takeover and pauses, the 22-section settings map and first run, universal search (app, server, OS, GNOME provider), app manager, OS memory controls and keyring vault, Shell extension, resource metrics, Linux AT-SPI adapter, desktop home, Hinglish voice, and architecture/security/install docs.
- Integration: the Intelligence Service enforces the pause, answers 'continue my X' from memory, records the first run, measures local model latency and forwards voice language and speed; assistant.* and context.* answer for real; the first run is mounted in the app; the companion is told when the agent works, a request fails or an approval waits; Hinglish mode asks the AI to reply in Hinglish.

## In progress

None.

## Blocked

- A1 original 3D character
- H2 hardware and a published image
- H5 live model runs
- H6 security review
- L1 running the services as root on Ubuntu
- L2 signing keys

## Exact next actions

1. Push and watch Build HANNAH and HANNAH OS Images on the merge.
2. Attach the active-app context (intelligence/context.py context_snapshot) to plans when sharing is on, with a test that it's off by default.
3. Run the system summary's tool commands through the broker executor so they are in the audit record.
4. A desktop benchmark harness (DA.35) measured on a CI VM and labelled as such; Alpha release notes (DA.36).
5. Owner: decide on the bundled avatar model (A1); a VM with a display or a test machine for the GNOME session (L1, H2).

## Relevant files

- hannah-os/PROGRESS.json
- hannah-os/tools/progress.py
- hannah-os/HANNAH_OS_ARCHITECTURE.md
- hannah-os/HANNAH_REPOSITORY_AUDIT.md
- hannah-os/HANNAH_TECHNICAL_DECISIONS.md
- hannah-os/HANNAH_IMPLEMENTATION_ROADMAP.md

## Relevant tests

```sh
npm --prefix client test
cd server && npm test
cd hannah-os/platform && python3 -m unittest discover -s tests -t .
cd hannah-os/images && python3 -m pytest -q tests
cd robot-os && python3 -m pytest -q tests
cd hannah-os/runtime && python3 -m unittest discover -s tests -t .
```

## Known errors

- Client lint: 3 warnings, 0 errors.
- client/public/models/avatar.glb is a third-party model (A1).
- The companion's 'explaining' state has no producer.

## To resume

```sh
git status -sb && git log --oneline -5
python3 hannah-os/tools/progress.py --check && python3 hannah-os/tools/build_catalog.py --check && python3 hannah-os/tools/image_manifest.py --check
cd hannah-os/runtime && python3 -m unittest discover -s tests -t .
cd hannah-os/runtime && python3 -m hannah_edge.benchmark --iterations 100 --output ../PERFORMANCE_BASELINE.json
cd server && node --test devices.test.js devices.sim.test.js devices-sdk.test.js
cd client && npx vitest run src/__tests__/Devices.test.ts && npm run build && npx playwright test hardware.spec.ts
python3 -m hannah_edge simulate    # from hannah-os/runtime: simulated devices to try the Devices screen with
```
