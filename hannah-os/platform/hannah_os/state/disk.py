"""Storage: mounted filesystems from /proc/mounts and their usage from statvfs."""
from __future__ import annotations

import os
from typing import Callable, List, Optional

from . import read_text, under
from .procfs import parse_mounts

# Filesystems that hold no user data; listing them would only add noise.
PSEUDO_FS = {
    "proc", "sysfs", "devtmpfs", "devpts", "tmpfs", "securityfs", "cgroup", "cgroup2", "pstore", "bpf", "debugfs",
    "tracefs", "configfs", "fusectl", "mqueue", "hugetlbfs", "autofs", "binfmt_misc", "efivarfs", "ramfs",
    "rpc_pipefs", "nsfs", "overlay", "squashfs", "fuse.gvfsd-fuse", "fuse.portal", "fuse.snapfuse", "selinuxfs",
}


def usage(path: str, statvfs: Callable = os.statvfs) -> Optional[dict]:
    try:
        st = statvfs(path)
    except OSError:
        return None
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize  # what an ordinary user can still write
    used = (st.f_blocks - st.f_bfree) * st.f_frsize
    return {"path": path, "totalBytes": total, "usedBytes": used, "availableBytes": free,
            "usedPercent": round(100.0 * used / (used + free), 1) if (used + free) else None,
            "inodesTotal": st.f_files, "inodesFree": st.f_favail}


def filesystems(root: str = "/", statvfs: Callable = os.statvfs) -> Optional[List[dict]]:
    """Real filesystems and their usage, or None when /proc/mounts doesn't exist (not Linux)."""
    text = read_text(under(root, "/proc/mounts"))
    if text is None:
        return None
    out, seen = [], set()
    for mount in parse_mounts(text):
        if mount["fstype"] in PSEUDO_FS or mount["fstype"].startswith("fuse.") and mount["fstype"] != "fuse.sshfs":
            continue
        if mount["device"] in seen and mount["fstype"] == "btrfs":
            continue  # btrfs subvolumes of one device share the same space
        seen.add(mount["device"])
        measured = usage(under(root, mount["mountpoint"]), statvfs)
        if measured is None:
            continue
        measured["path"] = mount["mountpoint"]
        measured.update(device=mount["device"], fstype=mount["fstype"], readOnly="ro" in mount["options"])
        out.append(measured)
    return out
