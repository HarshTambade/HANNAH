"""Which local models fit this computer right now, and why.

The recommendation is computed from measured resources (RAM, GPU memory, CPU
count, free disk, battery, network) and the user's preferences (privacy,
latency, cost). Memory footprints are approximate: the size of the quantized
weights plus a small runtime and context allowance, as loaded by llama.cpp or
Ollama. They are labelled "approx" everywhere they're shown.

Essential workloads come first: a model is never recommended if loading it
would leave less than the OS reserve free, which is the larger of 2 GB and
25% of total RAM.

Locally running OpenAI-compatible servers (Ollama, llama.cpp server, LM
Studio) are detected with short timeouts so the Intelligence Service can use
what's already there.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

GB = 1024 ** 3
MIN_RESERVE = 2 * GB
RESERVE_FRACTION = 0.25
RUNTIME_OVERHEAD = 0.6 * GB   # runtime, KV cache for a ~4k context, buffers (approx)


@dataclass
class Gpu:
    vendor: str                       # nvidia | amd | intel | apple | unknown
    name: str
    vram_total: Optional[int] = None  # bytes
    vram_free: Optional[int] = None


@dataclass
class Resources:
    ram_total: Optional[int] = None
    ram_available: Optional[int] = None
    cpu_count: int = 1
    gpus: List[Gpu] = field(default_factory=list)
    disk_free: Optional[int] = None
    on_battery: Optional[bool] = None
    network: Optional[bool] = None    # can reach the internet (for downloading a model)
    unified_memory: bool = False      # Apple silicon: the GPU uses system RAM
    notes: List[str] = field(default_factory=list)

    def to_json(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Candidate:
    name: str           # Ollama tag
    family: str
    params_b: float
    quant: str
    file_gb: float      # approx size of the weights file
    quality: int        # 1 (basic) .. 5 (strong), a rough tier for general assistant work
    good_at: str


# Approximate sizes of the common quantizations (Q4_K_M unless said), from the published GGUF files.
CANDIDATES: List[Candidate] = [
    Candidate("qwen2.5:0.5b", "Qwen2.5", 0.5, "Q4_K_M", 0.4, 1, "very small devices; simple commands"),
    Candidate("qwen2.5:1.5b", "Qwen2.5", 1.5, "Q4_K_M", 1.0, 2, "quick replies on small machines"),
    Candidate("llama3.2:1b", "Llama 3.2", 1.2, "Q8_0", 1.3, 2, "quick replies, good instruction following for its size"),
    Candidate("gemma2:2b", "Gemma 2", 2.6, "Q4_K_M", 1.6, 2, "short answers and summaries"),
    Candidate("llama3.2:3b", "Llama 3.2", 3.2, "Q4_K_M", 2.0, 3, "a balanced everyday assistant and tool use"),
    Candidate("qwen2.5:3b", "Qwen2.5", 3.1, "Q4_K_M", 1.9, 3, "structured output and tool use"),
    Candidate("phi3.5:3.8b", "Phi-3.5 mini", 3.8, "Q4_K_M", 2.2, 3, "reasoning for its size"),
    Candidate("qwen2.5:7b", "Qwen2.5", 7.6, "Q4_K_M", 4.7, 4, "planning, tool use and code"),
    Candidate("mistral:7b", "Mistral", 7.2, "Q4_K_M", 4.1, 4, "general writing and chat"),
    Candidate("qwen2.5:7b-instruct-q8_0", "Qwen2.5", 7.6, "Q8_0", 8.1, 4, "the 7B at higher precision"),
    Candidate("qwen2.5:14b", "Qwen2.5", 14.8, "Q4_K_M", 9.0, 5, "stronger planning and code"),
]


def footprint(candidate: Candidate) -> int:
    """Approximate memory needed to run it: the weights plus runtime overhead."""
    return int(candidate.file_gb * GB + RUNTIME_OVERHEAD)


# --- measuring ---------------------------------------------------------------

def _read(path: str) -> Optional[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def _meminfo(text: str) -> Dict[str, int]:
    values = {}
    for line in text.splitlines():
        match = re.match(r"(\w+):\s+(\d+)\s*kB", line)
        if match:
            values[match.group(1)] = int(match.group(2)) * 1024
    return values


def _nvidia() -> List[Gpu]:
    if not shutil.which("nvidia-smi"):
        return []
    try:
        done = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    gpus = []
    for line in done.stdout.splitlines() if done.returncode == 0 else []:
        parts = [part.strip() for part in line.split(",")]
        if len(parts) >= 3:
            try:
                gpus.append(Gpu("nvidia", parts[0], int(float(parts[1])) * 1024 * 1024, int(float(parts[2])) * 1024 * 1024))
            except ValueError:
                gpus.append(Gpu("nvidia", parts[0]))
    return gpus


_DRM_VENDORS = {"0x1002": "amd", "0x8086": "intel", "0x10de": "nvidia"}


def _drm(root: str = "/sys/class/drm") -> List[Gpu]:
    gpus = []
    try:
        cards = sorted(name for name in os.listdir(root) if re.fullmatch(r"card\d+", name))
    except OSError:
        return []
    for card in cards:
        device = os.path.join(root, card, "device")
        vendor = _DRM_VENDORS.get((_read(os.path.join(device, "vendor")) or "").strip(), "unknown")
        if vendor == "nvidia":
            continue  # nvidia-smi reports these with real VRAM numbers
        total = (_read(os.path.join(device, "mem_info_vram_total")) or "").strip()
        used = (_read(os.path.join(device, "mem_info_vram_used")) or "").strip()
        vram_total = int(total) if total.isdigit() else None
        vram_free = vram_total - int(used) if vram_total is not None and used.isdigit() else None
        gpus.append(Gpu(vendor, f"{vendor} GPU ({card})", vram_total, vram_free))
    return gpus


def _on_battery(root: str = "/sys/class/power_supply") -> Optional[bool]:
    try:
        supplies = os.listdir(root)
    except OSError:
        return None
    online, has_battery = None, False
    for name in supplies:
        kind = (_read(os.path.join(root, name, "type")) or "").strip()
        if kind == "Mains":
            value = (_read(os.path.join(root, name, "online")) or "").strip()
            online = (online or False) or value == "1"
        elif kind == "Battery":
            has_battery = True
    if not has_battery:
        return False
    return None if online is None else not online


def _network(timeout: float = 1.0) -> Optional[bool]:
    import socket
    try:
        with socket.create_connection(("1.1.1.1", 443), timeout=timeout):
            return True
    except OSError:
        return False


def read_resources(check_network: bool = True) -> Resources:
    """Measure this computer. Anything that can't be measured stays None and says why in notes."""
    res = Resources(cpu_count=os.cpu_count() or 1)
    meminfo = _read("/proc/meminfo")
    if meminfo:
        values = _meminfo(meminfo)
        res.ram_total = values.get("MemTotal")
        res.ram_available = values.get("MemAvailable", values.get("MemFree"))
    elif sys.platform == "darwin":
        try:
            res.ram_total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=3).stdout.strip())
            vm = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=3).stdout
            page = int(re.search(r"page size of (\d+)", vm).group(1))
            pages = {key: int(value) for key, value in re.findall(r"Pages (free|inactive|speculative|purgeable):\s+(\d+)", vm)}
            res.ram_available = page * sum(pages.values())
        except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
            res.notes.append("Memory couldn't be measured.")
        if os.uname().machine == "arm64":
            res.unified_memory = True
            res.gpus.append(Gpu("apple", "Apple silicon GPU (shares system memory)"))
    else:
        res.notes.append("Memory couldn't be measured.")
    res.gpus += _nvidia() + _drm()
    try:
        res.disk_free = shutil.disk_usage(os.path.expanduser("~")).free
    except OSError:
        res.notes.append("Free disk space couldn't be measured.")
    res.on_battery = _on_battery()
    if check_network:
        res.network = _network()
    return res


# --- local servers -----------------------------------------------------------

LOCAL_SERVERS = [
    ("ollama", "http://127.0.0.1:11434", "/api/tags", "http://127.0.0.1:11434/v1"),
    ("llama.cpp", "http://127.0.0.1:8080", "/v1/models", "http://127.0.0.1:8080/v1"),
    ("lmstudio", "http://127.0.0.1:1234", "/v1/models", "http://127.0.0.1:1234/v1"),
]


def detect_servers(servers=None, timeout: float = 0.5) -> List[dict]:
    """Locally running OpenAI-compatible servers and the models each has."""
    found = []
    for name, base, probe, openai_base in servers or LOCAL_SERVERS:
        try:
            with urllib.request.urlopen(base + probe, timeout=timeout) as answer:
                body = json.loads(answer.read(1 << 20) or b"{}")
        except (OSError, ValueError):
            continue
        if isinstance(body, dict) and isinstance(body.get("models"), list):
            models = [item.get("name") or item.get("model") for item in body["models"] if isinstance(item, dict)]
        elif isinstance(body, dict) and isinstance(body.get("data"), list):
            models = [item.get("id") for item in body["data"] if isinstance(item, dict)]
        else:
            models = []
        found.append({"server": name, "endpoint": openai_base, "models": [m for m in models if m]})
    return found


# --- recommending ------------------------------------------------------------

def reserve_for(res: Resources) -> int:
    total = res.ram_total or 0
    return max(MIN_RESERVE, int(total * RESERVE_FRACTION))


def _gb(value: Optional[float]) -> str:
    return "unknown" if value is None else f"{value / GB:.1f} GB"


def recommend(res: Resources, preferences: Optional[dict] = None, servers: Optional[List[dict]] = None, limit: int = 4) -> dict:
    """Rank the candidates for this computer. preferences: {privacy, latency: fast|balanced|quality, cost}."""
    prefs = {"privacy": "local", "latency": "balanced", "cost": "free"}
    prefs.update({k: v for k, v in (preferences or {}).items() if v})
    reserve = reserve_for(res)
    notes = list(res.notes)
    if res.ram_total is None or res.ram_available is None:
        return {"recommendations": [], "wontFit": [], "reserve": reserve, "resources": res.to_json(), "preferences": prefs,
                "servers": servers or [], "notes": notes + ["Memory couldn't be measured, so nothing is recommended rather than guessing."]}
    ram_budget = res.ram_available - reserve
    gpu = max((g for g in res.gpus if g.vram_total and g.vendor in ("nvidia", "amd")), key=lambda g: g.vram_total or 0, default=None)
    vram_budget = None
    if gpu:
        vram_budget = int((gpu.vram_free if gpu.vram_free is not None else gpu.vram_total) * 0.9)
    disk_needed_margin = 5 * GB
    installed = {model for server in servers or [] for model in server.get("models", [])}
    ranked, wont_fit = [], []
    for cand in CANDIDATES:
        need = footprint(cand)
        reasons: List[str] = [f"needs approx {_gb(need)} ({cand.quant}, {cand.params_b:g}B parameters)"]
        place = None
        if vram_budget is not None and need <= vram_budget and int(0.5 * GB) <= ram_budget:
            place = "gpu"
            reasons.append(f"fits in the {gpu.vendor} GPU's free memory ({_gb(vram_budget)} usable)")
        elif need <= ram_budget:
            place = "unified" if res.unified_memory else "cpu"
            reasons.append(f"leaves {_gb(res.ram_available - need)} free of {_gb(res.ram_total)}, above the {_gb(reserve)} kept for the system")
        if place is None:
            wont_fit.append({"model": cand.name, "approxMemory": need, "reason":
                             f"needs approx {_gb(need)}, but only {_gb(max(ram_budget, 0))} can be used without going under the {_gb(reserve)} kept for the system"})
            continue
        if cand.name not in installed and res.disk_free is not None and res.disk_free - cand.file_gb * GB < disk_needed_margin:
            wont_fit.append({"model": cand.name, "approxMemory": need, "reason": f"the download (approx {cand.file_gb:g} GB) would leave less than 5 GB of disk free"})
            continue
        score = cand.quality * 10.0
        if place == "cpu":
            # Without a GPU, speed falls with size; about 1 point per GB of weights.
            score -= cand.file_gb * (2.0 if prefs["latency"] == "fast" else 1.0)
            if res.cpu_count < 4 and cand.params_b > 3:
                score -= 10
                reasons.append(f"only {res.cpu_count} CPU cores, so replies will be slow")
        if prefs["latency"] == "fast":
            score -= cand.params_b * 2
        elif prefs["latency"] == "quality":
            score += cand.params_b
        if res.on_battery:
            score -= cand.file_gb * 1.5
            reasons.append("on battery, so smaller models are preferred")
        if cand.name in installed:
            score += 8
            reasons.append("already downloaded")
        elif res.network is False:
            score -= 30
            reasons.append("not downloaded, and there's no network to download it")
        reasons.append(f"good at {cand.good_at}")
        ranked.append({"model": cand.name, "family": cand.family, "quant": cand.quant, "approxMemory": need,
                       "approxDownload": int(cand.file_gb * GB), "runsOn": place, "installed": cand.name in installed,
                       "score": round(score, 1), "reasons": reasons})
    ranked.sort(key=lambda item: item["score"], reverse=True)
    if prefs["privacy"] in ("local", "private"):
        notes.append("Every model listed runs on this computer, so requests and system data stay here.")
    if prefs["cost"] == "free":
        notes.append("Local models cost nothing per request.")
    if not ranked:
        notes.append("No local model fits without squeezing the system; use a HANNAH server you run (private mode) instead.")
    return {"recommendations": ranked[:limit], "wontFit": wont_fit, "reserve": reserve, "ramBudget": max(ram_budget, 0),
            "resources": res.to_json(), "preferences": prefs, "servers": servers or [], "notes": notes,
            "approximate": "Memory and download sizes are approximate."}
