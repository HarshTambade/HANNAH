# ADR 0003: When an edition ships as Ubuntu Core 26

- Status: Accepted (2026-11-29)

## Context

Ubuntu Core 26 (May 2026, base snap `core26`) is made of strictly confined
snaps run by snapd, with transactional updates that roll back on failure.
From core26 on, Python is not in the base snap: a snap brings its own interpreter.

## Decision

- The IoT and Industrial editions have two forms: the package-based mkosi
  image (the default, ADR 0002), and an **Ubuntu Core 26** image for
  unattended gateways whose operators want snap-based fleet updates.
- The Core image is made with `ubuntu-image snap` from a model assertion
  (`images/ubuntu-core/model-iot.json`, `model-industrial.json`) and the
  `hannah-edge` snap (`images/snap/snapcraft.yaml`: `base: core26`, python3 staged in the snap).
- The model inputs use `grade: dangerous` for development.

## Consequences

- A signed model needs a HANNAH brand account and key registered with the
  Snap Store (`snapcraft create-key`, `snapcraft register-key`, `snap sign`).
  **This is blocked**: no brand account exists. Until then only
  dangerous-grade development images are possible.
- Production Core images also need a brand (dedicated) Snap Store and a gadget snap per board.
- The hannah-os platform services are not packaged as a snap yet; the Core form carries hannah-edge only.

## Alternatives

- Ubuntu Core for every edition: robots and desktops would need every tool as a snap. Rejected.
- No Core form: loses snapd's fleet tooling for gateway operators who already use it.
