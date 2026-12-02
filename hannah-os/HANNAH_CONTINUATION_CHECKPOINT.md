# HANNAH OS — continuation checkpoint

Generated from `PROGRESS.json` ("checkpoint") by `hannah-os/tools/progress.py`. Edit the JSON, not this page.

Checkpoint of 2026-12-02.

## Completed

- Phase 0 of the Desktop Alpha: repository audit, development environment assessment, baseline build and tests, architecture, decisions, roadmap and this checkpoint (hannah-os/HANNAH_*.md).
- Release 1.9.0 tagged on 38b2174 after every Build HANNAH job passed.
- CI: the x86-64 HANNAH OS images (desktop, developer, iot, industrial, robot) boot in QEMU and pass the image check after the firewall, growfs and developer-image fixes.

## In progress

- Desktop Alpha workflow wf_156f4e2a-034: 14 packages (P01 to P14) built in separate git worktrees, each reviewed adversarially and fixed; the lead merges what survives into main.

## Blocked

- A1 original 3D character
- H2 hardware and a published image
- H5 live model runs
- H6 security review
- L1 running the services as root on Ubuntu
- L2 signing keys

## Exact next actions

1. Merge the Desktop Alpha packages that pass review, one at a time, running the full suites after each.
2. Update DA items from each merged package's evidence; run python3 hannah-os/tools/progress.py.
3. Push to main and watch Build HANNAH and HANNAH OS Images.
4. Owner: decide on the bundled avatar model (A1).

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
