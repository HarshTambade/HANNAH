"""Graphics cards: nvidia-smi's CSV and the DRM sysfs tree (amdgpu's mem_info_vram_*, gpu_busy_percent).

The parsers take text or a root directory, like the rest of this package. The
one tool these readers need (nvidia-smi) is run through a `run` callable so
tests hand in recorded output. On the live system the default is `run_tool`,
which goes through the package's one command runner (`syscmd.runner()`): a
fixed argument list, no shell, a timeout, the C locale and a scrubbed
environment with the fixed system PATH. It returns None when the tool isn't
installed. `ToolBudget` wraps a runner with one deadline for a whole read
and records every command it ran, so a caller can report them.

Anything a card doesn't report is None (an Intel iGPU has no VRAM of its own;
nvidia-smi says "[N/A]" for power on some boards), never a guess.
"""
from __future__ import annotations

import inspect
import os
import re
import shutil
import time
from typing import Callable, List, Optional, Tuple

from .. import syscmd
from . import link_name, listdir, read_int, read_line, under

MIB = 1024 * 1024

# (returncode, stdout, stderr), or None when the tool isn't installed.
RunResult = Optional[Tuple[int, str, str]]
Runner = Callable[[List[str]], RunResult]

# The return code a ToolBudget gives a command it didn't start because the deadline had passed.
NOT_RUN = -2


def run_tool(argv: List[str], timeout: float = 5.0) -> RunResult:
    """Run one read-only tool through syscmd's runner; None if it isn't on the system PATH. Never a shell."""
    if not shutil.which(argv[0], path=syscmd.SAFE_PATH):
        return None
    result = syscmd.runner().run(argv, timeout=timeout)
    if result.returncode == 127 and not result.stdout and "not found" in (result.stderr or ""):
        return None
    return (result.returncode, result.stdout, result.stderr)


class ToolBudget:
    """A runner with one deadline for every command it runs, and a record of them.

    Each command gets at most `per_call` seconds and never more than what is left of `total`.
    Once the deadline has passed nothing more is started: the call answers (NOT_RUN, "", why),
    which reason helpers report as "not measured in time". `commands` lists what was run
    ({argv, returncode, durationMs}), so a result can say which tools it used.
    """

    def __init__(self, run: Optional[Callable[..., RunResult]] = None, total: float = 4.0, per_call: float = 2.0,
                 clock: Callable[[], float] = time.monotonic):
        self._run = run or run_tool
        try:
            self._timed = "timeout" in inspect.signature(self._run).parameters
        except (TypeError, ValueError):
            self._timed = False
        self.total = total
        self.per_call = per_call
        self._clock = clock
        self.deadline = clock() + total
        self.commands: List[dict] = []

    def remaining(self) -> float:
        return self.deadline - self._clock()

    def __call__(self, argv: List[str]) -> RunResult:
        left = self.remaining()
        if left <= 0.05:
            self.commands.append({"argv": list(argv), "returncode": None, "durationMs": 0, "skipped": "deadline"})
            return (NOT_RUN, "", f"not run: the {self.total:g}s budget for reading the system was used up")
        started = self._clock()
        # A recorded runner (tests) takes only argv; the live one is told how long it may take.
        result = self._run(list(argv), timeout=min(self.per_call, left)) if self._timed else self._run(list(argv))
        self.commands.append({"argv": list(argv), "returncode": None if result is None else result[0],
                              "durationMs": int((self._clock() - started) * 1000),
                              **({"skipped": "not installed"} if result is None else {})})
        return result


def tool_reason(result: RunResult, tool: str) -> str:
    """Why a tool gave no answer: not installed, not run in time, or failed (with its message)."""
    if result is None:
        return f"{tool} isn't installed here."
    code, stdout, stderr = result
    detail = (stderr or stdout).strip()[:200]
    if code == NOT_RUN:
        return f"{tool} wasn't measured in time ({detail})."
    return f"{tool} failed: {detail or f'exit {code}'}"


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
        return [], NVIDIA_NOT_INSTALLED
    if result[0] != 0:
        return [], tool_reason(result, "nvidia-smi")
    return parse_nvidia_smi(result[1]), None


NVIDIA_NOT_INSTALLED = "nvidia-smi isn't installed (no NVIDIA driver)."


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
    """Every card that can be seen, NVIDIA via nvidia-smi (when `run` is given) and the rest via DRM; plus notes.

    NVIDIA cards in DRM are left out only when nvidia-smi actually reported cards. When nvidia-smi
    is installed but fails (a driver/library mismatch, say), the card stays in the list from DRM,
    its VRAM is None with nvidia-smi's failure as the reason, and the failure is also a note.
    """
    notes: List[str] = []
    found: List[dict] = []
    reason = None
    if run is not None:
        cards, reason = nvidia(run)
        found += cards
        if reason and (reason != NVIDIA_NOT_INSTALLED or not os.path.isdir(under(root, "/sys/class/drm"))):
            notes.append(reason)
        skip = bool(cards)
    else:
        notes.append("nvidia-smi wasn't run (no runner for a recorded tree).")
        skip = False
    for card in drm(root, skip_nvidia=skip):
        if card["vendor"] == "nvidia" and card["vramTotalBytes"] is None:
            card["vramReason"] = card["vramReason"].rstrip(".") + "; " + (reason or "nvidia-smi wasn't run.")
        found.append(card)
    return found, notes
