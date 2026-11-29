#!/usr/bin/env bash
# Boot a HANNAH Robot OS UEFI disk image in QEMU and pass only when it reports
# READY on its serial console. Robot OS is the robot edition of HANNAH OS; this
# runs the shared hannah-os/images/scripts/qemu-smoke.sh with Robot OS's markers:
#
#   HANNAH Robot OS READY            (hannah-robot-os ready: required services report ready)
#   HANNAH-BOOT-CHECK: hannah-robot-os.target active
#   HANNAH-BOOT-CHECK: PASS ...
#
#   qemu-smoke.sh <disk.raw> [--arch x86_64|aarch64] [--log FILE] [--timeout SECONDS]
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$HERE/../../../hannah-os/images/scripts/qemu-smoke.sh" "$@" \
  --pass-marker "HANNAH-BOOT-CHECK: PASS" \
  --fail-marker "HANNAH-BOOT-CHECK: FAIL" \
  --require "HANNAH Robot OS READY" \
  --require "HANNAH-BOOT-CHECK: hannah-robot-os.target active"
