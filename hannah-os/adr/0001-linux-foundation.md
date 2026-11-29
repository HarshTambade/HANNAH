# ADR 0001: Linux foundation — Ubuntu 26.04 LTS

- Status: Accepted (2026-11-29)
- Supersedes: the Ubuntu 24.04 / Core 24 choices in `HANNAH_OS_MASTER_ARCHITECTURE.md` §5

## Context

HANNAH OS needs a base that runs on ordinary PCs, generic arm64 machines,
Raspberry Pi boards and industrial x86 boxes, that ROS 2 publishes binaries
for, and that a small team can keep patched for years. Writing a kernel or a
distribution would spend the team on drivers, toolchains and security
backports instead of on HANNAH.

Ubuntu 26.04 LTS "Resolute Raccoon" (codename `resolute`) was released on
2026-04-23 with Linux 7.0 and GNOME 50 (Wayland only), supported to 2031.
ROS 2 Lyrical Luth (May 2026, LTS to 2031) is Tier 1 on Ubuntu 26.04 for
amd64 and arm64.

## Decision

- Ubuntu 26.04 LTS is the reference base for the Desktop, Developer and Robot
  editions and for the package-based IoT and Industrial images.
- The kernel is Ubuntu's build of upstream Linux 7.0 (`linux-image-generic`;
  `linux-image-raspi` on the Pi). HANNAH does not write or fork a kernel.
- Boards that need a vendor kernel (NVIDIA Jetson with its L4T/JetPack BSP,
  SoCs with out-of-tree drivers) get a vendor-BSP image (ADR 0004), not the
  generic one.
- Archives are pinned by codename; a build can pin every package to one day
  with snapshot.ubuntu.com (`UBUNTU_SNAPSHOT` in `images/mkosi/VERSIONS`).

## Consequences

- One package set and one security feed for all editions; the LTS lifetime
  matches ROS 2 Lyrical's.
- Hardware support is what Ubuntu 26.04's kernel and firmware cover.
- Ubuntu's real-time kernel needed Ubuntu Pro on 22.04 and 24.04; the Robot
  edition's `--rt` option depends on its availability (ADR 0005).
- The Robot image leaves Debian 13 (ADR 0005).

## Alternatives

- Write a kernel or an own distribution: years before the first useful image. Rejected.
- Debian 13: a good base, but ROS 2 Lyrical is Tier 3 (source only) there.
- Fedora / CentOS Stream: no ROS 2 Tier 1 binaries; Fedora's lifecycle is short.
- Ubuntu 24.04: older kernel and GNOME, ROS 2 Jazzy instead of Lyrical. Superseded.
