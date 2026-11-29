# ADR 0008: Application packaging

- Status: Accepted (2026-11-29)

## Context

The root filesystem is read-only and replaced on every update, so software a
person adds must live outside it.

## Decision

- **deb**: the OS and HANNAH's own components are Ubuntu packages baked into
  the image, the desktop app's `.deb` included.
- **Flatpak** with the **Flathub** remote preconfigured: the default way to add
  desktop applications; installations live on `/var`.
- **snap** (snapd installed) for software published only as snaps, and for Ubuntu Core (ADR 0003).
- **HANNAH skills** are signed packages: the signature is checked before
  installation, and each skill runs in a **bubblewrap** sandbox with only the
  permissions its manifest declares, asking the broker (ADR 0007) for anything privileged.

## Consequences

- No `apt install` on a running system: changes to the base arrive as image updates.
- Developer tooling (ROS workspaces, venvs, containers) lives in `/var/home`.

## Alternatives

- apt on a writable root: breaks A/B updates and rollback.
- Snaps only: confinement friction for desktop applications and developer tools.
