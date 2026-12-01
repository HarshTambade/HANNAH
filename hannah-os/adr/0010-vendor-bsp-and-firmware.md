# ADR 0010: Vendor BSPs, kernels and firmware

- Status: Accepted (2026-12-01)
- Builds on: ADR 0001 (Ubuntu 26.04 kernel), ADR 0002 (image builder), ADR 0004 (Yocto)

## Context

A board boots and works only with the right kernel, device trees and firmware
blobs. On PCs and Arm SystemReady machines Ubuntu's kernel and the
`linux-firmware` package cover that. Some boards need their vendor's board
support package (BSP): NVIDIA Jetson's GPU, cameras, video engines and
carrier-board peripherals come only with NVIDIA's L4T kernel and BSP from
JetPack (`images/hardware.json`, class `nvidia-jetson-orin`).

What the mkosi tree builds today (`images/mkosi/boards/*/mkosi.conf.d/50-board.conf`):

| Board | Kernel (`images/mkosi/VERSIONS`) | Firmware packages | Boot |
|---|---|---|---|
| `uefi-x86-64` | `linux-image-generic` (`--rt`: `linux-image-realtime`) | `linux-firmware`, `intel-microcode`, `amd64-microcode` | UEFI, systemd-boot, UKI, boot counting |
| `uefi-arm64` | `linux-image-generic` (`--rt`: `linux-image-realtime`) | `linux-firmware` | UEFI, systemd-boot, UKI, boot counting |
| `rpi` | `linux-image-raspi` | `linux-firmware-raspi`, copied with the kernel, initrd and `bcm27*.dtb` device trees to the FAT firmware partition by `boards/rpi/postinst.chroot` | the Pi's EEPROM boot loader; no UEFI, no boot counting, slot A only |

The initrd carries only the storage, filesystem and console modules needed to
find the root (`common/mkosi.conf`, `KernelModulesInitrdInclude=`), and only
their firmware; the root keeps every module and blob. A UKI with every module
was 797 MB and did not load in a 2 GB VM (CI, 2026-11-29).

No image has been built and booted on hardware (`hardware.json`: `"tested": "none"` for every class).

## Decision

- **Upstream kernel by default.** Every generic board uses Ubuntu's build of
  upstream Linux 7.0. HANNAH does not carry kernel patches or out-of-tree
  drivers in the generic images.
- **Vendor kernel only in a vendor-BSP image.** A board whose essential
  hardware needs a vendor kernel gets its own image built from the vendor's
  BSP, never the generic one with drivers bolted on. In order of preference:
  the vendor's own Ubuntu-based image with HANNAH packages added (for Jetson,
  JetPack's image), then a Yocto build with the vendor's layer plus
  `images/yocto/meta-hannah` (for Jetson, `meta-tegra`; ADR 0004). Neither
  exists yet.
- **Firmware blobs come from Ubuntu's archive**, as packages, in the
  read-only root: `linux-firmware` and CPU microcode on UEFI boards,
  `linux-firmware-raspi` on the Pi. HANNAH redistributes no blob of its own.
  Blobs update with the image (systemd-sysupdate replaces the whole root),
  never in place. On a package-based install the broker refuses to remove
  `linux-firmware` and kernel packages (`platform/hannah_os/apps/protect.py`).
- **Device firmware updates (fwupd/LVFS): planned, not in any image.** No
  edition installs `fwupd` today (mkosi installs no recommended packages, and
  no package list names it). When added, it goes to the desktop, developer and
  industrial editions first, with updates applied only through a broker action
  that needs administrator approval (ADR 0007). Robot motor-controller
  firmware is separate: it is flashed only through the robot's signed
  firmware-package flow (`server/robotics/firmware.js`), never by fwupd or the broker.
- **Raspberry Pi boot EEPROM** is not updated by the image (no `rpi-eeprom`).
  The board's own boot loader is the owner's to update.
- **Which boards get images, and why:**

  | Class (`hardware.json`) | Board | Editions | Why |
  |---|---|---|---|
  | Generic x86-64 PC (UEFI) | `uefi-x86-64` | all five | Ubuntu's kernel and firmware cover it; QEMU q35 + OVMF is the CI target |
  | Generic arm64 (UEFI, SystemReady) | `uefi-arm64` | all five | Same generic kernel; standard UEFI boot. Desktop and developer need an arm64 app `.deb`, which `client/electron-builder.yml` doesn't build yet |
  | Raspberry Pi 4 and 5 | `rpi` | robot, iot | Ubuntu publishes a Pi kernel and firmware package. Pi 4 is the primary target; Pi 5 depends on 26.04's `linux-raspi` |
  | Industrial x86-64 box | `uefi-x86-64` | industrial, iot, robot | Same as a PC; two Ethernet ports expected by the industrial firewall |
  | NVIDIA Jetson Orin | none | none | Needs the L4T BSP; the generic arm64 image may boot but has no GPU or camera drivers |

- **Refused:** a generic image for a board without a validated BSP. A board
  is listed with an image only when Ubuntu's archive (or a named vendor BSP)
  provides its kernel and firmware. The Jetson entry stays `"boards": []`, and
  the Robot OS profile `robotos-jetson-orin-arm64` stays `not_supported` and
  out of CI (`robot-os/image-profiles/profiles.json`).

## Support policy

- A board class is "supported" only after an image built from this tree has
  booted on that hardware and its checks passed; until then `hardware.json`
  says `"tested": "none"` and documents say "unverified". Today no class is supported.
- Kernel and firmware security fixes follow Ubuntu 26.04 LTS's archive and
  reach devices as image updates. A vendor-BSP image follows its vendor's
  support lifetime, which must cover the product's before it is chosen.
- `tools/hwcheck.py` tells a person which image fits a machine (UEFI or not,
  Secure Boot, TPM, Jetson or Pi model) and why others don't. It reads `/proc`
  and `/sys` only.

## Consequences

- One kernel and one firmware feed for every generic board; no driver
  backports to maintain.
- Hardware support is what Ubuntu 26.04 ships. A peripheral without an
  upstream driver is unsupported on the generic images.
- The Pi updates neither its firmware partition nor its kernel through
  sysupdate yet: the update transfers write the root slot and a UKI on the
  ESP, which the Pi doesn't boot from.
- Whether Pi Wi-Fi and Bluetooth blobs arrive through `linux-firmware-raspi`
  and the kernel package's dependencies on 26.04 is unverified.
- Jetson support costs a separate image line (a vendor image or Yocto
  distribution) with its own update system and CVE tracking. The JetPack
  release's Ubuntu version must be checked first: if it is not 26.04, ROS 2
  Lyrical is not Tier 1 there (ADR 0011).

## Alternatives

- Ship vendor kernels in the generic images: one image per vendor kernel in
  practice, and security fixes wait for each vendor. Rejected.
- Generic arm64 image on Jetson "as is": boots without the hardware that makes
  the board worth using. Refused.
- Bundle HANNAH's own firmware set: blob redistribution licences and a second
  security feed for no gain over Ubuntu's packages.
- fwupd in every edition now: unverified on a read-only root, and on robots it
  could reflash a controller outside the robot's safety and commissioning checks.
