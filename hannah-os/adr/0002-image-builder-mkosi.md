# ADR 0002: Image builder — mkosi, systemd-repart, UKI, sysupdate A/B

- Status: Accepted (2026-11-29)

## Context

Every edition is image-based: the same bytes on every machine, a read-only
root, and updates that replace the whole OS and roll back by themselves. The
Robot OS image already used this design on Debian 13.

## Decision

- Images are built with **mkosi** (version pinned in `images/mkosi/VERSIONS`)
  from one shared tree, `images/mkosi/common` + one edition's layers + one
  board, assembled by `images/build.sh` (`images/tools/assemble.py`). mkosi
  builds inside a pinned Ubuntu tools tree, so the host's tools don't matter.
- **systemd-repart** lays out the disk: ESP, root slot A, root slot B
  (`_empty`), and `/var`, the only writable partition.
- **Unified kernel images** (kernel, initrd and command line in one EFI file)
  booted by **systemd-boot** with **boot counting**.
- **systemd-sysupdate** writes the next version into the empty root slot and
  its UKI to the ESP with three tries; `SHA256SUMS` must carry a valid
  signature (`Verify=yes`). A version that never reaches
  `boot-complete.target` falls back to the previous one.
- **Secure Boot**: mkosi signs the UKI and systemd-boot (`[Validation]
  SecureBoot=yes`) with a key and certificate passed to `build.sh` at build
  time (`--secure-boot-key`, `--secure-boot-cert`). No key is ever in the repository.

## Consequences

- Reproducible inputs: mkosi `Seed=`, `SOURCE_DATE_EPOCH`, an optional archive snapshot.
- The root is read-only; state lives on `/var`. Desktop and Developer keep a
  writable `/etc` as an overlay whose upper layer is on `/var` (mounted in the
  initrd; unverified until an image boots).
- The Raspberry Pi has no UEFI: no boot counting there; slot B is reserved but unused.
- Building needs Linux and mkosi; macOS can only `--dry-run`.

## Alternatives

- live-build: makes live and installer ISOs, not A/B disk images; no UKI or repart.
- Cubic: interactive ISO remastering; not reproducible or scriptable in CI.
- debootstrap plus scripts: everything mkosi does, rewritten and maintained by hand.
- ubuntu-image: right for Ubuntu Core (ADR 0003), not for package-based images.
