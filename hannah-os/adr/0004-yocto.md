# ADR 0004: Yocto / OpenEmbedded only for a specific embedded board

- Status: Accepted (2026-11-29)

## Context

Some boards (NVIDIA Jetson Orin, NXP i.MX and other SoCs) are supported only
by their vendor's BSP kernel and firmware, shipped as Yocto layers or vendor images.

## Decision

- A Yocto/OpenEmbedded build is made **only** when a product commits to such
  a board and its vendor BSP layer.
- `images/yocto/meta-hannah` is the starting layer: recipes for the hannah-os
  platform package and units, hannah-edge, and `hannah-image-iot`
  (core-image-minimal + systemd + the HANNAH services).
- The layer is **not built** and has no BSP attached. `LAYERSERIES_COMPAT`
  names scarthgap (Yocto 5.0 LTS, 2024) and the expected 2026 LTS release;
  that 2026 name is unverified and must be checked on yoctoproject.org first.

## Consequences

- HANNAH would own a distribution for that board: toolchain, CVE tracking and
  an update system (RAUC or SWUpdate).
- The generic editions stay on Ubuntu; Yocto is per board, not per edition.

## Alternatives

- The vendor's own Ubuntu-based image (such as JetPack's): preferred when it
  exists and its support lifetime fits.
- Buildroot: smaller, with a weaker package and fleet-update story.
