#!/usr/bin/env bash
# Build a HANNAH Robot OS disk image for one profile in image-profiles/profiles.json.
#
#   build.sh --profile robotos-dev-x86_64 [--out DIR] [--version X.Y.Z] [--rt]
#            [--splash] [--image-check] [--update-url URL --update-pubring FILE]
#            [--secure-boot-key KEY --secure-boot-cert CERT] [--dry-run]
#
# A thin wrapper: Robot OS is the robot edition of HANNAH OS. Each profile maps
# to that edition and a board (image.board uefi + image.arch -> uefi-x86-64 or
# uefi-arm64; rpi -> rpi; image.kernel rt -> --rt), and this script runs
# hannah-os/images/build.sh --edition robot --board <board>. See
# hannah-os/adr/0005-robot-os-moves-to-ubuntu-26.04.md.
#
# Output: DIR/output/hannah-os-robot_<version>.raw, the mkosi manifest, SHA256SUMS.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SHARED="$ROOT/../hannah-os/images/build.sh"

PROFILE=""
OUT=""
VERSION=""
FORCE_RT=0
PASS=()

usage() {
  sed -n '2,14p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile) PROFILE="${2:-}"; shift 2 ;;
    --out) OUT="${2:-}"; shift 2 ;;
    --version) VERSION="${2:-}"; shift 2 ;;
    --rt) FORCE_RT=1; shift ;;
    --splash|--image-check|--dry-run) PASS+=("$1"); shift ;;
    --update-url|--update-pubring|--secure-boot-key|--secure-boot-cert) PASS+=("$1" "${2:-}"); shift 2 ;;
    -h|--help) usage ;;
    *) echo "Unknown argument: $1" >&2; usage ;;
  esac
done

[[ -n "$PROFILE" ]] || usage

python3 "$ROOT/tools/validate_manifests.py"

# The profile's image settings: arch, board, kernel.
IMAGE_VARS="$(python3 - "$ROOT/image-profiles/profiles.json" "$PROFILE" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
for p in data["profiles"]:
    if p["id"] == sys.argv[2]:
        img = p["image"]
        board = "rpi" if img["board"] == "rpi" else f"uefi-{img['arch']}"
        print(f"BOARD={board}")
        print(f"KERNEL={img['kernel']}")
        print(f"STATUS={p['status']}")
        sys.exit(0)
sys.exit(3)
PY
)" || { echo "Unknown profile: $PROFILE" >&2; exit 3; }
BOARD="$(printf '%s\n' "$IMAGE_VARS" | sed -n 's/^BOARD=//p')"
KERNEL="$(printf '%s\n' "$IMAGE_VARS" | sed -n 's/^KERNEL=//p')"
STATUS="$(printf '%s\n' "$IMAGE_VARS" | sed -n 's/^STATUS=//p')"
if [[ "$FORCE_RT" == 1 || "$KERNEL" == rt ]]; then PASS+=(--rt); fi

if [[ -z "$VERSION" ]]; then
  VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/pyproject.toml" | head -n 1)"
fi

echo "Profile:  $PROFILE ($STATUS) -> hannah-os/images/build.sh --edition robot --board $BOARD"
exec bash "$SHARED" --edition robot --board "$BOARD" --robot-profile "$PROFILE" \
  --version "$VERSION" --out "${OUT:-$ROOT/images/out/$PROFILE}" ${PASS[@]+"${PASS[@]}"}
