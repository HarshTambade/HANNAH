"""What apps.remove refuses to take away.

A removal is refused when the package itself, or anything apt would remove
along with it, is

- on the protected list below (the OS, its boot chain, the desktop shell,
  the package tools, the administrator's way back in, HANNAH itself), or
- marked Essential, or Priority required or important, by dpkg.

The second rule is read from dpkg at the time of the request, so it covers
packages this list doesn't know about. apt's own simulation (`apt-get -s
remove`) says what would go along with the package, so a library whose removal
drags out gnome-shell is refused too.
"""
from __future__ import annotations

import fnmatch
from typing import List, Optional

from .. import syscmd
from .sources import dpkg_status_argv, parse_apt_simulation, parse_dpkg

PROTECTED_DEB = (
    "hannah-*", "hannah",
    "systemd", "systemd-*", "libsystemd*", "udev", "dbus", "dbus-broker", "dbus-daemon", "init", "init-system-helpers",
    "linux-image-*", "linux-modules-*", "linux-generic*", "linux-firmware", "linux-headers-generic*", "initramfs-tools*",
    "grub-*", "grub2-common", "shim-signed", "systemd-boot*",
    "ubuntu-minimal", "ubuntu-standard", "ubuntu-server", "ubuntu-desktop", "ubuntu-desktop-minimal", "ubuntu-session",
    "gnome-shell", "gnome-session*", "gdm3", "mutter", "xwayland",
    "apt", "apt-utils", "libapt-pkg*", "dpkg", "debconf", "snapd", "flatpak",
    "sudo", "sudo-rs", "polkitd", "pkexec", "policykit-1", "libpolkit-*",
    "network-manager", "netplan.io", "openssh-server", "login", "passwd", "adduser", "util-linux", "mount",
    "libc6", "libc-bin", "bash", "dash", "coreutils", "base-files", "base-passwd",
    "python3", "python3-minimal", "python3.[0-9]", "python3.[0-9][0-9]", "python3.[0-9]*-minimal",
    "libpython3.[0-9]*-minimal", "libpython3.[0-9]*-stdlib", "bubblewrap",
)
PROTECTED_SNAP = ("snapd", "core", "core[0-9]*", "bare", "gnome-[0-9]*", "gtk-common-themes", "mesa-*", "snapd-desktop-integration", "hannah-*")
PROTECTED_FLATPAK = ("org.freedesktop.Platform*", "org.gnome.Platform*", "org.kde.Platform*")


def _matches(name: str, patterns) -> Optional[str]:
    for pattern in patterns:
        if fnmatch.fnmatchcase(name, pattern):
            return pattern
    return None


def protected_by_list(source: str, package_id: str) -> Optional[str]:
    patterns = {"apt": PROTECTED_DEB, "snap": PROTECTED_SNAP, "flatpak": PROTECTED_FLATPAK}[source]
    hit = _matches(package_id, patterns)
    return f"{package_id} is part of the operating system (protected: {hit})." if hit else None


def _dpkg_flags(package: str, runner: syscmd.Runner) -> Optional[dict]:
    result = runner.run(dpkg_status_argv(package), timeout=30)
    rows = parse_dpkg(result.stdout, installed_only=False) if result.returncode == 0 else []
    return rows[0] if rows else None


def removal_problems(source: str, package_id: str, runner: Optional[syscmd.Runner] = None) -> List[str]:
    """Every reason not to remove this package; empty means it may go."""
    run = runner or syscmd.runner()
    problem = protected_by_list(source, package_id)
    if problem:
        return [problem]
    if source != "apt":
        return []
    flags = _dpkg_flags(package_id, run)
    if flags is None or not flags["installed"]:
        return [f"{package_id} isn't installed."]
    if flags["essential"] or (flags["priority"] or "") in ("required", "important"):
        return [f"{package_id} is marked {'Essential' if flags['essential'] else 'Priority ' + flags['priority']} by dpkg; removing it could leave the system unbootable."]
    simulation = run.run(["apt-get", "-s", "remove", "--", package_id], timeout=120)
    if simulation.returncode != 0:
        return [f"apt can't plan removing {package_id}: {(simulation.stderr or simulation.stdout).strip()[:300]}"]
    problems = []
    for item in parse_apt_simulation(simulation.stdout)["remove"]:
        name = item["id"]
        if name == package_id:
            continue
        hit = protected_by_list("apt", name)
        if hit:
            problems.append(f"Removing {package_id} would also remove {name}, which is part of the operating system.")
            continue
        other = _dpkg_flags(name, run)
        if other and (other["essential"] or (other["priority"] or "") in ("required", "important")):
            problems.append(f"Removing {package_id} would also remove {name} (Priority {other['priority']}).")
    return problems
