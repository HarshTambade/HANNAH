# ADR 0005: Robot OS image moves from Debian 13 to Ubuntu 26.04

- Status: Accepted (2026-11-29)

## Context

The HANNAH Robot OS image was built with mkosi on Debian 13 "trixie", chosen
for Debian's PREEMPT_RT kernel in its main archive. ROS 2 Lyrical Luth
binaries are Tier 1 on Ubuntu 26.04 (amd64, arm64); Debian 13 is Tier 3,
source only. Without packaged ROS 2 every robot would build ROS from source.

## Decision

- The Robot OS image becomes the **robot edition** of the shared HANNAH OS
  tree (`hannah-os/images/mkosi/editions/robot`) on Ubuntu 26.04, with
  `ros-lyrical-ros-base` and Nav2 from packages.ros.org.
- `robot-os/images/build.sh --profile ID` stays, as a thin wrapper: each
  profile in `robot-os/image-profiles/profiles.json` maps to an edition and a board.
- Robot OS's units, udev rules, SocketCAN setup, watchdog and first-boot
  provisioning move into the robot edition with the same behaviour.

## Consequences

- `--rt` installs Ubuntu's real-time kernel package
  (`UBUNTU_RT_KERNEL_PACKAGE` in VERSIONS). It needed Ubuntu Pro on 22.04 and
  24.04; whether 26.04 has it in the public archive is unverified. If it is
  missing the build fails at package installation; it never falls back silently.
- Debian's Pi tooling (raspi-firmware) is replaced by Ubuntu's (linux-raspi,
  flash-kernel); unverified on hardware.
- Robot OS's own `hannah-firstboot.service` is installed as
  `hannah-robot-firstboot.service` so it doesn't collide with the platform
  unit of the same name. Ethernet is managed by NetworkManager (the common
  core); systemd-networkd only brings CAN buses up.

## Alternatives

- Stay on Debian 13 and build ROS 2 from source: slow builds, no upstream binary support.
- ROS 2 in a container on Debian: fine for applications, awkward for drivers and real time.
