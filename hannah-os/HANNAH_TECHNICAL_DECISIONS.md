# HANNAH OS — technical decisions

The index of decisions that shape the Desktop Alpha. Long-form records are the ADRs in `hannah-os/adr/`; decisions made for the Desktop Alpha without a separate ADR are recorded here (D-1 onwards). A decision changes only by a new entry that supersedes the old one.

## Architecture decision records

| ADR | Decision |
|---|---|
| [0001](adr/0001-linux-foundation.md) | Ubuntu 26.04 LTS is the base for Desktop, Developer and Robot editions and the package-based IoT/Industrial images. The kernel is Ubuntu's build of upstream Linux 7.0; HANNAH doesn't fork a kernel. |
| [0002](adr/0002-image-builder-mkosi.md) | Images are built with mkosi (pinned) from one shared tree: common core + edition layers + board, assembled by `images/build.sh`. |
| [0003](adr/0003-ubuntu-core-26.md) | IoT and Industrial also have an Ubuntu Core 26 form for unattended gateways. |
| [0004](adr/0004-yocto.md) | Yocto only when a product commits to a board and its vendor BSP. |
| [0005](adr/0005-robot-os-moves-to-ubuntu-26.04.md) | The Robot OS image is the robot edition of the shared tree. |
| [0006](adr/0006-desktop-shell.md) | GNOME 50 on Wayland with gdm3, PipeWire, BlueZ, NetworkManager and gnome-initial-setup. HANNAH writes no compositor or shell; it integrates through the desktop app, a launcher shortcut, autostart, file-manager actions and branding. |
| [0007](adr/0007-privileged-operation-broker.md) | Agents never get a shell. Privileged work goes through `hannah-broker`: allowlisted, validated actions with risk classes, polkit, audit. |
| [0008](adr/0008-application-packaging.md) | deb for the OS and HANNAH's components; Flatpak with Flathub for desktop applications; snap where a vendor ships only snaps. |
| [0009](adr/0009-editions.md) | Five editions share one byte-identical common core (`images/editions.json`). |
| [0010](adr/0010-vendor-bsp-and-firmware.md) | Upstream kernel by default; vendor kernels only in vendor-BSP images. |
| [0011](adr/0011-ros2-lyrical.md) | ROS 2 Lyrical on the robot and developer editions. |

## Desktop Alpha decisions

**D-1. Evolve the existing app; don't start a new desktop project.**
The Desktop Alpha is the existing `client/` app plus `hannah-os/`. The spec's "do not rewrite, reuse what works" rule applies; the audit found working, tested code for every layer.

**D-2. Electron stays the desktop shell; Tauri 2 is not adopted now.**
The spec allows Tauri 2 "where appropriate". The app already ships on Electron for Windows, macOS and Linux with auto-update and a tested bridge to the Intelligence Service. Moving to Tauri would rewrite the native layer and the updater for a smaller binary. Revisit if memory use on modest machines is measured to be a problem (the desktop benchmark, DA.35).

**D-3. No Rust yet.**
The spec prefers Rust for new security-sensitive services "when justified". The broker and the other system services exist in standard-library Python with 379 tests, a fuzzed RPC layer and no third-party dependencies, which keeps the root-side supply chain to the Python runtime. A component moves to Rust when it needs something Python can't give it safely (for example a parser exposed to untrusted input at high rate); none does today.

**D-4. One Model Gateway, in `server/`.**
The OS adds local-model discovery and feasibility (`hannah_os/models.py`) and calls the server gateway for cloud models. It does not get a router of its own. Local Only and Offline are modes of the same router.

**D-5. Local-first memory on the OS, one envelope everywhere.**
`hannah_os/memory.py` is the OS store; sync uses one AES-256-GCM envelope format, pinned by the test vector in `tests/test_memory_sync.py` (it was the app's former `SyncService.ts` format, which the app no longer uses). Credentials are refused by memory and kept in the vault or the user's keyring.

**D-6. Images are built and booted only in CI.**
This development machine is macOS with 17 GiB free and no VM tools by the owner's choice. `hannah-os-images.yml` builds every edition and boots x86-64 in QEMU with OVMF; `--image-check` makes the image report its own health on the serial console. Release images are built without it.

**D-7. The OS boot check is not a desktop check.**
The image check confirms services and the firewall at multi-user. A graphical GNOME login, the tray and the Shell extension are not checked by it and stay unverified until a VM with a display or a real machine runs them (DA.3).

**D-8. The 3D model is a replaceable asset behind a fixed contract.**
The companion code depends on named bones, blendshapes and clips, written down as the asset specification, not on a particular file. The current file is a third-party model and is temporary (A1). When 3D can't render, HANNAH stays fully usable without it.

**D-9. Tracking lives in `PROGRESS.json`.**
Every requirement, including the Desktop Alpha acceptance criteria (stage DA), is one entry in `hannah-os/PROGRESS.json`; `tools/progress.py` checks the rules (VERIFIED needs a passing test and a level) and generates the tracker, `HANNAH_IMPLEMENTATION_STATUS.md` and `HANNAH_CONTINUATION_CHECKPOINT.md`. No hand-edited status page.

**D-10. Legacy duplicates are frozen, not extended.**
`apps/frontend`, `apps/desktop` and `backend/` stay as they are until the owner decides whether to retire them. New work never goes into them.
