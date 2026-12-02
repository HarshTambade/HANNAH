"""Graphics cards: nvidia-smi's CSV and the DRM sysfs tree (amdgpu's mem_info_vram_*, gpu_busy_percent).

The parsers take text or a root directory, like the rest of this package. The
one tool these readers need (nvidia-smi) is run through a `run` callable so
tests hand in recorded output; `run_tool` is the default for the live system:
a fixed argument list, no shell, a timeout, the C locale, and None when the
tool isn't installed.

Anything a card doesn't report is None (an Intel iGPU has no VRAM of its own;
nvidia-smi says "[N/A]" for power on some boards), never a guess.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import Callable, List, Optional, Tuple

from . import link_name, listdir, read_int, read_line, under

MIB = 1024 * 1024

# (returncode, stdout, stderr), or None when the tool isn't installed.
RunResult = Optional[Tuple[int, str, str]]
Runner = Callable[[List[str]], RunResult]


def run_tool(argv: List[str], timeout: float = 5.0) -> RunResult:
    """Run one read-only tool by name; None if it isn't on PATH. Never a shell."""
    if not shutil.which(argv[0]):
        return None
    env = dict(os.environ, LC_ALL="C", LANG="C")
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        return (-1, "", str(error))
    return (done.returncode, done.stdout, done.stderr)


NVIDIA_FIELDS = ("index", "name", "memory.total", "memory.used", "memory.free", "utilization.gpu", "temperature.gpu",
                 "power.draw", "driver_version")
NVIDIA_QUERY = ["nvidia-smi", "--query-gpu=" + ",".join(NVIDIA_FIELDS), "--format=csv,noheader,nounits"]
NVIDIA_APPS_QUERY = ["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader,nounits"]


def _number(value: str) -> Optional[float]:
    value = value.strip()
    if not value or value.startswith("[") or value.upper() in ("N/A", "NOT SUPPORTED"):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def parse_nvidia_smi(text: str) -> List[dict]:
    """`nvidia-smi --query-gpu=<NVIDIA_FIELDS> --format=csv,noheader,nounits` -> one dict per card (bytes, %, °C, W)."""
    out = []
    for line in text.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3 or not parts[1]:
            continue
        parts += [""] * (len(NVIDIA_FIELDS) - len(parts))
        total, used, free = (_number(parts[i]) for i in (2, 3, 4))
        index = _number(parts[0])
        out.append({
            "vendor": "nvidia", "name": parts[1], "source": "nvidia-smi",
            "index": int(index) if index is not None else None,
            "vramTotalBytes": int(total * MIB) if total is not None else None,
            "vramUsedBytes": int(used * MIB) if used is not None else None,
            "vramFreeBytes": int(free * MIB) if free is not None else None,
            "busyPercent": _number(parts[5]), "celsius": _number(parts[6]), "powerWatts": _number(parts[7]),
            "driver": "nvidia", "driverVersion": parts[8] or None,
        })
    return out


def parse_nvidia_apps(text: str) -> List[dict]:
    """`nvidia-smi --query-compute-apps=pid,process_name,used_memory ...` -> [{pid, name, vramBytes}]."""
    out = []
    for line in text.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        used = _number(parts[2])
        out.append({"pid": int(parts[0]), "name": parts[1], "vramBytes": int(used * MIB) if used is not None else None})
    return out


def nvidia(run: Runner = run_tool) -> Tuple[List[dict], Optional[str]]:
    """NVIDIA cards and, when there are none, why (not installed, or nvidia-smi failed)."""
    result = run(NVIDIA_QUERY)
    if result is None:
        return [], "nvidia-smi isn't installed (no NVIDIA driver)."
    code, stdout, stderr = result
    if code != 0:
        return [], f"nvidia-smi failed: {(stderr or stdout).strip()[:200] or f'exit {code}'}"
    return parse_nvidia_smi(stdout), None


DRM_VENDORS = {"0x1002": "amd", "0x8086": "intel", "0x10de": "nvidia", "0x1af4": "virtio", "0x15ad": "vmware",
               "0x1234": "qemu", "0x14e4": "broadcom", "0x5143": "qualcomm"}
_CARD = re.compile(r"card\d+")


def drm(root: str = "/", skip_nvidia: bool = True) -> List[dict]:
    """Cards in /sys/class/drm. VRAM comes from amdgpu's mem_info_vram_*; other drivers leave it None.

    NVIDIA cards are skipped by default because nvidia-smi reports them with real numbers.
    """
    return drm_dir(under(root, "/sys/class/drm"), skip_nvidia)


def drm_dir(base: str, skip_nvidia: bool = True) -> List[dict]:
    """The cardN entries of one DRM class directory (see drm())."""
    out = []
    for card in listdir(base):
        if not _CARD.fullmatch(card):
            continue
        device = os.path.join(base, card, "device")
        vendor_id = (read_line(os.path.join(device, "vendor")) or "").lower()
        vendor = DRM_VENDORS.get(vendor_id, "unknown")
        if skip_nvidia and vendor == "nvidia":
            continue
        total = read_int(os.path.join(device, "mem_info_vram_total"))
        used = read_int(os.path.join(device, "mem_info_vram_used"))
        driver = link_name(os.path.join(device, "driver"))
        item = {
            "vendor": vendor, "name": f"{vendor} GPU ({card})", "source": "drm", "card": card,
            "pciId": f"{vendor_id}:{(read_line(os.path.join(device, 'device')) or '').lower()}" if vendor_id else None,
            "vramTotalBytes": total, "vramUsedBytes": used,
            "vramFreeBytes": total - used if total is not None and used is not None else None,
            "busyPercent": read_int(os.path.join(device, "gpu_busy_percent")),
            "celsius": None, "powerWatts": None, "driver": driver, "driverVersion": None,
        }
        if total is None:
            item["vramReason"] = ("Integrated graphics share system memory; there is no separate VRAM." if vendor == "intel"
                                  else f"The {driver or 'kernel'} driver doesn't report VRAM in sysfs.")
        out.append(item)
    return out


def gpus(root: str = "/", run: Optional[Runner] = None) -> Tuple[List[dict], List[str]]:
    """Every card that can be seen, NVIDIA via nvidia-smi (when `run` is given) and the rest via DRM; plus notes."""
    notes: List[str] = []
    found: List[dict] = []
    if run is not None:
        cards, reason = nvidia(run)
        found += cards
        if reason and not os.path.isdir(under(root, "/sys/class/drm")):
            notes.append(reason)
    else:
        notes.append("nvidia-smi wasn't run (no runner for a recorded tree).")
    found += drm(root, skip_nvidia=run is not None)
    return found, notes
