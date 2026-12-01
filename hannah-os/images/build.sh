#!/usr/bin/env bash
# Build a HANNAH OS disk image for one edition (images/editions.json) on one board.
#
#   build.sh --edition desktop|developer|robot|iot|industrial --board uefi-x86-64|uefi-arm64|rpi
#            [--version X.Y.Z] [--out DIR] [--secure-boot-key KEY --secure-boot-cert CERT]
#            [--desktop-app-deb PATH] [--rt] [--splash] [--image-check]
#            [--update-url URL --update-pubring FILE] [--ros-keyring FILE]
#            [--robot-profile ID] [--platform-dir DIR] [--dry-run]
#
# Assembles an mkosi project from images/mkosi/common + the edition's layers +
# images/mkosi/boards/<board> + the hannah-os platform package (tools/assemble.py),
# then runs mkosi on it. Building needs Linux and mkosi (images/mkosi/VERSIONS);
# --dry-run assembles the project and prints the mkosi command on any system,
# macOS included, and builds nothing. Desktop and developer need --desktop-app-deb.
# The robot and developer editions fetch the ROS archive key at build time and
# check its fingerprint (or take a verified keyring with --ros-keyring).
# Secure Boot keys are passed in, never kept in the repository.
#
# Output: DIR/output/hannah-os-<edition>_<version>.raw (a GPT disk image), the
# mkosi manifest, and DIR/output/SHA256SUMS.
set -euo pipefail

IMAGES="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$IMAGES/../.." && pwd)"
MKOSI_SRC="$IMAGES/mkosi"

EDITION=""
BOARD=""
VERSION=""
OUT=""
DRY_RUN=0
PLATFORM_DIR="${HANNAH_PLATFORM_DIR:-$REPO/hannah-os/platform}"
ROS_KEYRING=""
PASS=()

usage() {
  sed -n '2,21p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

need_value() {
  if [[ $# -lt 2 || -z "$2" ]]; then echo "$1 needs a value" >&2; exit 2; fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --edition) need_value "$@"; EDITION="$2"; shift 2 ;;
    --board) need_value "$@"; BOARD="$2"; shift 2 ;;
    --version) need_value "$@"; VERSION="$2"; shift 2 ;;
    --out) need_value "$@"; OUT="$2"; shift 2 ;;
    --platform-dir) need_value "$@"; PLATFORM_DIR="$2"; shift 2 ;;
    --ros-keyring) need_value "$@"; ROS_KEYRING="$2"; shift 2 ;;
    --secure-boot-key|--secure-boot-cert|--desktop-app-deb|--update-url|--update-pubring|--robot-profile)
      need_value "$@"; PASS+=("$1" "$2"); shift 2 ;;
    --rt|--splash|--image-check) PASS+=("$1"); shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage ;;
    *) echo "Unknown argument: $1" >&2; usage ;;
  esac
done

[[ -n "$EDITION" && -n "$BOARD" ]] || usage

# Pinned versions.
# shellcheck source=mkosi/VERSIONS
. "$MKOSI_SRC/VERSIONS"

if [[ -z "$VERSION" ]]; then
  VERSION="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["version"])' "$IMAGES/editions.json")"
fi
if ! [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+([.~+-][A-Za-z0-9.]+)?$ ]]; then
  echo "Invalid version: $VERSION" >&2; exit 2
fi

OUT="${OUT:-$IMAGES/out/$EDITION-$BOARD}"
mkdir -p "$OUT/output"
OUT="$(cd "$OUT" && pwd)"
PROJECT="$OUT/project"

NEEDS_ROS="$(python3 - "$IMAGES/editions.json" "$EDITION" <<'PY'
import json, sys
for edition in json.load(open(sys.argv[1]))["editions"]:
    if edition["id"] == sys.argv[2]:
        print("yes" if edition["ros"] else "no")
        break
else:
    print("unknown")
PY
)"
if [[ "$NEEDS_ROS" == unknown ]]; then
  echo "Unknown edition: $EDITION" >&2; exit 3
fi

# The ROS archive key: downloaded at build time, accepted only with the pinned
# fingerprint, converted to a binary keyring for apt's Signed-By.
fetch_ros_keyring() {
  local dir="$OUT/ros-key" fpr
  rm -rf "$dir"
  mkdir -p "$dir"
  command -v curl >/dev/null 2>&1 || { echo "curl is needed to fetch the ROS archive key" >&2; exit 4; }
  command -v gpg >/dev/null 2>&1 || { echo "gpg is needed to check the ROS archive key" >&2; exit 4; }
  curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 "$ROS_KEY_URL" -o "$dir/ros.key"
  fpr="$(gpg --show-keys --with-colons "$dir/ros.key" | awk -F: '$1 == "fpr" { print $10; exit }')"
  if [[ "$fpr" != "$ROS_KEY_FINGERPRINT" ]]; then
    echo "The ROS archive key from $ROS_KEY_URL has fingerprint '${fpr:-none}', expected $ROS_KEY_FINGERPRINT. Refusing it." >&2
    exit 4
  fi
  gpg --dearmor < "$dir/ros.key" > "$dir/ros-archive-keyring.gpg"
  ROS_KEYRING="$dir/ros-archive-keyring.gpg"
  echo "ROS key:  $ROS_KEY_FINGERPRINT verified"
}

if [[ "$NEEDS_ROS" == yes && -z "$ROS_KEYRING" && "$DRY_RUN" == 0 ]]; then
  fetch_ros_keyring
fi
if [[ -n "$ROS_KEYRING" ]]; then
  [[ -f "$ROS_KEYRING" ]] || { echo "--ros-keyring $ROS_KEYRING does not exist" >&2; exit 2; }
  PASS+=(--ros-keyring "$ROS_KEYRING")
fi
if [[ "$DRY_RUN" == 1 ]]; then
  PASS+=(--dry-run)
fi

GIT_COMMIT="$(git -C "$REPO" rev-parse --short=12 HEAD 2>/dev/null || echo unknown)"

# --- Assemble the mkosi project ---------------------------------------------
python3 "$IMAGES/tools/assemble.py" \
  --edition "$EDITION" --board "$BOARD" --version "$VERSION" \
  --project "$PROJECT" --output "$OUT/output" --platform-dir "$PLATFORM_DIR" \
  --git-commit "$GIT_COMMIT" --summary "$OUT/assembly.json" \
  ${PASS[@]+"${PASS[@]}"}

MKOSI_CMD=(mkosi --directory "$PROJECT"
  --tools-tree=default
  "--tools-tree-distribution=$TOOLS_TREE_DISTRIBUTION"
  "--tools-tree-release=$TOOLS_TREE_RELEASE"
  --force build)
# A closer Ubuntu mirror for the image and its tools tree (CI sets the Azure one its runners sit next to).
# Only an http(s) URL is taken; without it mkosi uses the default archive.
if [[ -n "${HANNAH_MIRROR:-}" ]]; then
  if [[ ! "$HANNAH_MIRROR" =~ ^https?://[A-Za-z0-9.-]+(/[A-Za-z0-9._/-]*)?$ ]]; then
    echo "HANNAH_MIRROR must be an http(s) URL; got: $HANNAH_MIRROR" >&2
    exit 2
  fi
  MKOSI_CMD=("${MKOSI_CMD[@]:0:${#MKOSI_CMD[@]}-2}" "--mirror=$HANNAH_MIRROR" "--tools-tree-mirror=$HANNAH_MIRROR" --force build)
fi

echo "Base:     Ubuntu $UBUNTU_VERSION ($UBUNTU_RELEASE)"
echo "Project:  $PROJECT"
echo "mkosi:    $MKOSI_VERSION pinned (images/mkosi/VERSIONS)"
echo "Command:  ${MKOSI_CMD[*]}"

if [[ "$DRY_RUN" == 1 ]]; then
  echo "Dry run: project assembled, no image built."
  exit 0
fi

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "Building the image needs Linux (mkosi builds with Linux namespaces). Nothing was built; use --dry-run here." >&2
  exit 4
fi
if ! command -v mkosi >/dev/null 2>&1; then
  echo "mkosi is not installed (pinned: $MKOSI_VERSION; see images/mkosi/VERSIONS). Nothing was built." >&2
  exit 4
fi

if git -C "$REPO" log -1 --format=%ct >/dev/null 2>&1; then
  SOURCE_DATE_EPOCH="$(git -C "$REPO" log -1 --format=%ct)"
  export SOURCE_DATE_EPOCH
fi

"${MKOSI_CMD[@]}"

cd "$OUT/output" || exit 5
shopt -s nullglob
files=("hannah-os-${EDITION}_${VERSION}"*)
if [[ ${#files[@]} -eq 0 ]]; then
  echo "mkosi finished but wrote no hannah-os-${EDITION}_${VERSION}* output" >&2
  exit 5
fi
sha256sum "${files[@]}" > SHA256SUMS
cat SHA256SUMS
