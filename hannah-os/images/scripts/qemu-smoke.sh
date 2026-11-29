#!/usr/bin/env bash
# Boot a HANNAH OS UEFI disk image headless in QEMU and pass only when the image
# says it is ready on its serial console. By default it waits for the image
# check (an image built with build.sh --image-check):
#
#   HANNAH-IMAGE-CHECK: <target> active          (multi-user or graphical target reached)
#   HANNAH-IMAGE-CHECK: hannah-broker active
#   HANNAH-IMAGE-CHECK: PASS ...                  (after `hannah-os catalog` answered)
#
#   qemu-smoke.sh <disk.raw> [--arch x86_64|aarch64] [--log FILE] [--timeout SECONDS]
#                 [--memory MiB] [--pass-marker TEXT]... [--fail-marker TEXT]... [--require TEXT]...
#
# --pass-marker: every one must appear (default "HANNAH-IMAGE-CHECK: PASS").
# --fail-marker: any one ends the check as failed (default "HANNAH-IMAGE-CHECK: FAIL").
# --require: must also appear by the time the pass markers did.
# The image is opened read-only (QEMU snapshot), so the file is unchanged.
# Uses KVM when /dev/kvm is usable, otherwise software emulation (slow).
# Needs qemu-system-<arch> and UEFI firmware (OVMF for x86_64, AAVMF for aarch64).
set -euo pipefail

IMAGE=""
ARCH=x86_64
LOG=""
TIMEOUT="${QEMU_TIMEOUT_S:-900}"
MEMORY=2048
PASS_MARKERS=()
FAIL_MARKERS=()
REQUIRED=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --arch) ARCH="${2:-}"; shift 2 ;;
    --log) LOG="${2:-}"; shift 2 ;;
    --timeout) TIMEOUT="${2:-}"; shift 2 ;;
    --memory) MEMORY="${2:-}"; shift 2 ;;
    --pass-marker) PASS_MARKERS+=("${2:-}"); shift 2 ;;
    --fail-marker) FAIL_MARKERS+=("${2:-}"); shift 2 ;;
    --require) REQUIRED+=("${2:-}"); shift 2 ;;
    -h|--help) sed -n '2,20p' "$0" >&2; exit 2 ;;
    *) IMAGE="$1"; shift ;;
  esac
done

if [[ ${#PASS_MARKERS[@]} -eq 0 ]]; then
  PASS_MARKERS=("HANNAH-IMAGE-CHECK: PASS")
  REQUIRED+=("HANNAH-IMAGE-CHECK: hannah-broker active")
fi
if [[ ${#FAIL_MARKERS[@]} -eq 0 ]]; then FAIL_MARKERS=("HANNAH-IMAGE-CHECK: FAIL"); fi
# A boot that can never succeed ends the check at once instead of at the timeout:
# the kernel's EFI stub giving up (CI, 2026-11-29: an initrd too large to load),
# a kernel panic, or systemd falling back to emergency mode.
FAIL_MARKERS+=("efi_stub_entry() failed" "Kernel panic - not syncing" "You are in emergency mode")

if [[ -z "$IMAGE" || ! -f "$IMAGE" ]]; then
  echo "Usage: $0 <disk.raw> [--arch x86_64|aarch64] [--log FILE] [--timeout SECONDS] [--memory MiB]" >&2
  exit 2
fi
LOG="${LOG:-$(mktemp)}"
: > "$LOG"
WORK="$(mktemp -d)"
trap 'rm -rf -- "$WORK"' EXIT

first_file() {
  local f
  for f in "$@"; do
    if [[ -f "$f" ]]; then echo "$f"; return 0; fi
  done
  return 1
}

ACCEL=tcg
if [[ -r /dev/kvm && -w /dev/kvm && "$(uname -m)" == "$ARCH" ]]; then ACCEL=kvm; fi

case "$ARCH" in
  x86_64)
    QEMU=qemu-system-x86_64
    CODE="$(first_file /usr/share/OVMF/OVMF_CODE_4M.fd /usr/share/OVMF/OVMF_CODE.fd /usr/share/edk2/ovmf/OVMF_CODE.fd)" || { echo "missing OVMF firmware (apt install ovmf)" >&2; exit 3; }
    VARS="$(first_file /usr/share/OVMF/OVMF_VARS_4M.fd /usr/share/OVMF/OVMF_VARS.fd /usr/share/edk2/ovmf/OVMF_VARS.fd)" || { echo "missing OVMF vars" >&2; exit 3; }
    MACHINE=(-machine "q35,accel=$ACCEL" -device i6300esb)
    ;;
  aarch64)
    QEMU=qemu-system-aarch64
    CODE="$(first_file /usr/share/AAVMF/AAVMF_CODE.fd /usr/share/qemu-efi-aarch64/QEMU_EFI.fd)" || { echo "missing AAVMF firmware (apt install qemu-efi-aarch64)" >&2; exit 3; }
    VARS="$(first_file /usr/share/AAVMF/AAVMF_VARS.fd)" || { echo "missing AAVMF vars" >&2; exit 3; }
    MACHINE=(-machine "virt,accel=$ACCEL")
    ;;
  *) echo "Unsupported arch: $ARCH" >&2; exit 2 ;;
esac
if [[ "$ACCEL" == kvm ]]; then CPU=host; else CPU=max; fi
command -v "$QEMU" >/dev/null 2>&1 || { echo "missing $QEMU" >&2; exit 3; }
cp "$VARS" "$WORK/vars.fd"

echo "Booting $IMAGE ($ARCH, $ACCEL, ${MEMORY} MiB, timeout ${TIMEOUT}s); serial log: $LOG"
"$QEMU" "${MACHINE[@]}" -cpu "$CPU" -m "$MEMORY" -smp 2 \
  -display none -monitor none -serial "file:$LOG" -no-reboot \
  -drive "if=pflash,format=raw,unit=0,readonly=on,file=$CODE" \
  -drive "if=pflash,format=raw,unit=1,file=$WORK/vars.fd" \
  -drive "if=virtio,format=raw,file=$IMAGE,snapshot=on" \
  -netdev user,id=n0 -device virtio-net-pci,netdev=n0 \
  -device virtio-rng-pci &
QEMU_PID=$!

all_seen() {
  local marker
  for marker in "$@"; do
    grep -qF -- "$marker" "$LOG" || return 1
  done
  return 0
}

result=1
reason="timed out after ${TIMEOUT}s"
start=$SECONDS
while (( SECONDS - start < TIMEOUT )); do
  if all_seen "${PASS_MARKERS[@]}"; then result=0; reason="pass markers seen"; break; fi
  failed=""
  for marker in "${FAIL_MARKERS[@]}"; do
    if grep -qF -- "$marker" "$LOG"; then failed="$marker"; fi
  done
  if [[ -n "$failed" ]]; then reason="the image reported '$failed'"; break; fi
  if ! kill -0 "$QEMU_PID" 2>/dev/null; then reason="QEMU exited"; break; fi
  sleep 5
done
kill "$QEMU_PID" 2>/dev/null || true
wait "$QEMU_PID" 2>/dev/null || true

if [[ "$result" == 0 ]]; then
  for marker in ${REQUIRED[@]+"${REQUIRED[@]}"}; do
    if ! grep -qF -- "$marker" "$LOG"; then result=1; reason="missing '$marker'"; fi
  done
fi

echo "----- last 120 lines of the serial console -----"
tail -n 120 "$LOG" || true
echo "------------------------------------------------"
if [[ "$result" == 0 ]]; then
  echo "QEMU boot check: PASS ($(grep -m1 -F -- "${PASS_MARKERS[0]}" "$LOG"))"
else
  echo "QEMU boot check: FAIL ($reason)" >&2
fi
exit "$result"
