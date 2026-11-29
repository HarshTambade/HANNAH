# ADR 0009: Editions

- Status: Accepted (2026-11-29)

## Context

One codebase has to serve desktops, developers, robots, gateways and plant
equipment without becoming five diverging operating systems.

## Decision

Five editions share one common core (`images/mkosi/common`, byte-identical in
every edition; a test checks this), described in `images/editions.json`:

| Edition | Form | Adds to the core |
|---|---|---|
| desktop | GNOME 50 desktop | HANNAH app, Flatpak + Flathub, snapd, desktop integration |
| developer | desktop + tools | build tools, ROS 2 Lyrical desktop + ros-dev-tools, HANNAH SDK and simulators |
| robot | headless | ROS 2 Lyrical ros-base + Nav2, Robot OS services, CAN, motor udev rules, optional RT kernel |
| iot | headless gateway | hannah-edge, mosquitto on localhost only, BlueZ |
| industrial | headless gateway | hannah-edge without Wi-Fi or Bluetooth, two-interface firewall, auditd |

Boards: `uefi-x86-64`, `uefi-arm64`, `rpi`. IoT and Industrial can also ship
as Ubuntu Core 26 (ADR 0003). Every image carries `/etc/hannah/edition.json`.

## Consequences

- A fix to the common core reaches every edition; an edition cannot overwrite
  a common file (the assembler refuses the build).
- Five images to build and test per release.

## Alternatives

- One image with runtime modes: every device carries everything, a larger attack surface.
- A separate tree per edition: they drift.
