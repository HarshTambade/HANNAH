"""devenv.prepare: a development environment from fixed apt package sets (Ubuntu 26.04 LTS "resolute").

The sets are data, not something a model chooses. ROS 2 is Lyrical Luth, the
distribution whose Tier 1 platform is Ubuntu 26.04. Its apt source is set up
the way docs.ros.org's "Ubuntu (deb packages)" page says (install the
ros2-apt-source package from ros-infrastructure/ros-apt-source), with two
differences: the release is pinned here with its SHA-256 instead of asking
GitHub for "latest" at install time, and each step is an argv list, never
`curl | sh`. The .deb is fetched and checked by this module (`python3 -m
hannah_os.catalog.devenv fetch URL DEST SHA256`) before dpkg sees it. When
ros-apt-source publishes a new release, ros2-apt-source updates itself through
apt; ROS_APT_SOURCE only needs changing here for fresh installs.

Done means every package in the set is installed (dpkg says "ii").
"""
from __future__ import annotations

import hashlib
import os
import sys
import urllib.request
from typing import Dict, List

from .. import syscmd
from ..actions import Risk, Verification, action
from ..schema import obj
from .apps import DPKG_CONF, apt, is_installed

PACKAGES: Dict[str, List[str]] = {
    "python": ["python3-venv", "python3-pip", "pipx", "python3-dev", "build-essential"],
    "node": ["nodejs", "npm"],
    "rust": ["cargo", "rustc"],
    "cpp": ["build-essential", "cmake", "ninja-build", "gdb", "clang"],
    "go": ["golang-go"],
    "java": ["default-jdk", "maven"],
    "ros2": ["ros-lyrical-desktop", "ros-dev-tools"],
}

# github.com/ros-infrastructure/ros-apt-source release 1.3.0 (the latest on 2026-11-29),
# asset ros2-apt-source_1.3.0.resolute_all.deb; digest as GitHub reports it for the asset.
ROS_APT_SOURCE = {
    "version": "1.3.0",
    "codename": "resolute",
    "url": "https://github.com/ros-infrastructure/ros-apt-source/releases/download/1.3.0/ros2-apt-source_1.3.0.resolute_all.deb",
    "sha256": "e70bc980395f4a3b366b9c5e7f8f9b4d63a4064fb115f6ff3bc52f7faa02ef69",
    "size": 4546,
}
ROS_DEB_PATH = "/var/cache/hannah/ros2-apt-source_1.3.0.resolute_all.deb"
MAX_FETCH = 1024 * 1024


def build_prepare(params: dict) -> List[List[str]]:
    kind = params["kind"]
    steps: List[List[str]] = []
    if kind == "ros2":
        steps += [
            apt("-q", "update"),
            apt("install", "-y", "--no-install-recommends", *DPKG_CONF, "--", "software-properties-common", "ca-certificates"),
            ["add-apt-repository", "-y", "universe"],
            [sys.executable, "-m", "hannah_os.catalog.devenv", "fetch", ROS_APT_SOURCE["url"], ROS_DEB_PATH, ROS_APT_SOURCE["sha256"]],
            ["dpkg", "-i", ROS_DEB_PATH],
            apt("-q", "update"),
            # ROS's desktop metapackage relies on its Recommends (as docs.ros.org installs it), so they stay on.
            apt("install", "-y", *DPKG_CONF, "--", *PACKAGES[kind]),
        ]
        return steps
    return [apt("-q", "update"), apt("install", "-y", "--no-install-recommends", *DPKG_CONF, "--", *PACKAGES[kind])]


def parse_prepare(params: dict, results) -> dict:
    return {"kind": params["kind"], "packages": PACKAGES[params["kind"]], "commands": [r.argv for r in results]}


def verify_prepare(params: dict, _parsed) -> Verification:
    run = syscmd.runner()
    missing = [name for name in PACKAGES[params["kind"]] if not is_installed("apt", name, run)]
    if missing:
        return Verification(False, f"Not installed: {', '.join(missing)}.", {"missing": missing})
    return Verification(True, f"The {params['kind']} environment is ready ({', '.join(PACKAGES[params['kind']])}).", {"missing": []})


action(
    id="devenv.prepare", title="Set up a development environment",
    description="Install the compilers, interpreters and tools for one language or for ROS 2 Lyrical, from Ubuntu's archive (and ROS's for ros2).",
    risk=Risk.PRIVILEGED, params=obj({"kind": {"type": "string", "enum": sorted(PACKAGES)}}, ("kind",)),
    build=build_prepare, parse=parse_prepare, verify=verify_prepare, needs=("apt-get",),
    category="apps", timeout=3600,
    examples=("set up python development", "I want to write Rust", "install ROS 2"),
)


def fetch(url: str, dest: str, sha256: str, max_bytes: int = MAX_FETCH) -> str:
    """Download over HTTPS to dest, keeping it only if its SHA-256 matches."""
    if not url.startswith("https://"):
        raise ValueError("only https:// downloads are allowed")
    digest = hashlib.sha256()
    chunks = []
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "hannah-os"}), timeout=60) as response:
        while True:
            chunk = response.read(65536)
            if not chunk:
                break
            chunks.append(chunk)
            digest.update(chunk)
            if sum(map(len, chunks)) > max_bytes:
                raise ValueError("the download is larger than expected")
    if digest.hexdigest() != sha256.lower():
        raise ValueError(f"SHA-256 mismatch: got {digest.hexdigest()}")
    syscmd.Runner().write_file(dest, b"".join(chunks), 0o644)
    return dest


def main(argv: List[str]) -> int:
    if len(argv) == 4 and argv[0] == "fetch":
        try:
            fetch(argv[1], argv[2], argv[3])
        except (OSError, ValueError) as error:
            print(f"fetch failed: {error}", file=sys.stderr)
            return 1
        print(argv[2])
        return 0
    print("usage: python3 -m hannah_os.catalog.devenv fetch URL DEST SHA256", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
