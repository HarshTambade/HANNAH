"""Which local models fit this computer right now, and why.

The recommendation is computed from measured resources (RAM, GPU memory, CPU
count, free disk, battery and power profile, network), the context length the
user wants, and their preferences (privacy, latency, cost).

Memory need = the quantized weights + a runtime allowance + the KV cache for
the requested context (default 8k tokens). The KV cache is an estimate from
each model's architecture as published in its config.json on Hugging Face
(num_hidden_layers, num_key_value_heads, head_dim = hidden_size /
num_attention_heads), at 16 bits per value, which is the default cache type of
llama.cpp and Ollama:

    kv bytes = 2 (K and V) x layers x kv heads x head dim x context x 2 bytes

Weight sizes are those of the published GGUF files. Everything is labelled
"approx" or "estimate" where it is shown.

CPU-only speed is an estimate, not a measurement: decoding a token reads every
weight once, so tokens per second is roughly usable memory bandwidth divided
by the weights' size. `measure_latency` times one tiny completion on a local
server, only when called, and reports it as measured with the time it ran.
It is library code for now: no RPC, CLI command or catalog action calls it,
and the Intelligence Service's models.recommend doesn't pass `latencies`, so
every recommendation it returns says latency is "not measured" and why.

Essential workloads come first: a model is never recommended if loading it
would leave less than the OS reserve free, which is the larger of 2 GB and
25% of total RAM. When nothing fits, the answer says so and points to private
mode (a HANNAH server you run); it never moves the work to a cloud model.

Locally running OpenAI-compatible servers (Ollama, llama.cpp server, LM
Studio) are detected with short timeouts so the Intelligence Service can use
what's already there.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional

from .state import gpu as gpu_state
from .state import sysfs

GB = 1024 ** 3
MIN_RESERVE = 2 * GB
RESERVE_FRACTION = 0.25
RUNTIME_BASE = int(0.4 * GB)   # runtime, compute and output buffers, without the KV cache (approx)
DEFAULT_CONTEXT = 8192
MIN_CONTEXT, MAX_CONTEXT = 512, 131072
KV_BYTES_PER_VALUE = 2         # f16 cache, the llama.cpp / Ollama default

# CPU-only decoding speed. Usable bandwidth of a dual-channel DDR4/DDR5 desktop or laptop as llama.cpp sees it;
# an assumption, not measured on this machine.
CPU_BANDWIDTH_GBPS = 25.0
THROUGHPUT_CLASSES = ((20.0, "fast"), (8.0, "usable"), (3.0, "slow"), (0.0, "very slow"))
THROUGHPUT_BASIS = ("estimate, not measured: about {bw:g} GB/s of usable memory bandwidth (typical dual-channel DDR4/DDR5) "
                    "divided by the size of the weights, since each token reads them all once")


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
    battery_percent: Optional[int] = None
    power_profile: Optional[str] = None   # power-saver | balanced | performance (power-profiles-daemon or ACPI)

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
    layers: int = 0     # num_hidden_layers
    kv_heads: int = 0   # num_key_value_heads
    head_dim: int = 0   # hidden_size / num_attention_heads (or head_dim where the config gives it)
    max_context: int = 0  # the context window the model was trained for (without rope scaling)


# Approximate sizes of the common quantizations (Q4_K_M unless said), from the published GGUF files.
# Architecture numbers from each model's config.json on Hugging Face (Qwen/Qwen2.5-*-Instruct,
# meta-llama/Llama-3.2-*-Instruct, google/gemma-2-2b-it, microsoft/Phi-3.5-mini-instruct,
# mistralai/Mistral-7B-Instruct-v0.3).
CANDIDATES: List[Candidate] = [
    Candidate("qwen2.5:0.5b", "Qwen2.5", 0.5, "Q4_K_M", 0.4, 1, "very small devices; simple commands", 24, 2, 64, 32768),
    Candidate("qwen2.5:1.5b", "Qwen2.5", 1.5, "Q4_K_M", 1.0, 2, "quick replies on small machines", 28, 2, 128, 32768),
    Candidate("llama3.2:1b", "Llama 3.2", 1.2, "Q8_0", 1.3, 2, "quick replies, good instruction following for its size", 16, 8, 64, 131072),
    Candidate("gemma2:2b", "Gemma 2", 2.6, "Q4_K_M", 1.6, 2, "short answers and summaries", 26, 4, 256, 8192),
    Candidate("llama3.2:3b", "Llama 3.2", 3.2, "Q4_K_M", 2.0, 3, "a balanced everyday assistant and tool use", 28, 8, 128, 131072),
    Candidate("qwen2.5:3b", "Qwen2.5", 3.1, "Q4_K_M", 1.9, 3, "structured output and tool use", 36, 2, 128, 32768),
    Candidate("phi3.5:3.8b", "Phi-3.5 mini", 3.8, "Q4_K_M", 2.2, 3, "reasoning for its size", 32, 32, 96, 131072),
    Candidate("qwen2.5:7b", "Qwen2.5", 7.6, "Q4_K_M", 4.7, 4, "planning, tool use and code", 28, 4, 128, 32768),
    Candidate("mistral:7b", "Mistral", 7.2, "Q4_K_M", 4.1, 4, "general writing and chat", 32, 8, 128, 32768),
    Candidate("qwen2.5:7b-instruct-q8_0", "Qwen2.5", 7.6, "Q8_0", 8.1, 4, "the 7B at higher precision", 28, 4, 128, 32768),
    Candidate("qwen2.5:14b", "Qwen2.5", 14.8, "Q4_K_M", 9.0, 5, "stronger planning and code", 48, 8, 128, 32768),
]


def kv_cache_bytes(candidate: Candidate, context: int = DEFAULT_CONTEXT) -> int:
    """Estimated KV cache for `context` tokens: 2 x layers x kv heads x head dim x tokens x bytes per value."""
    return 2 * candidate.layers * candidate.kv_heads * candidate.head_dim * max(int(context), 0) * KV_BYTES_PER_VALUE


def footprint(candidate: Candidate, context: int = DEFAULT_CONTEXT) -> int:
    """Approximate memory needed to run it: the weights, the runtime, and the KV cache for `context` tokens."""
    return int(candidate.file_gb * GB) + RUNTIME_BASE + kv_cache_bytes(candidate, context)


def cpu_throughput(candidate: Candidate, cpu_count: int, bandwidth_gbps: float = CPU_BANDWIDTH_GBPS) -> dict:
    """A rough tokens-per-second class for running on the CPU alone. An estimate, never a measurement."""
    tokens = bandwidth_gbps / candidate.file_gb
    if cpu_count < 4:
        tokens /= 2  # with few cores decoding is compute-bound before it is bandwidth-bound
    label = next(name for floor, name in THROUGHPUT_CLASSES if tokens >= floor)
    return {"class": label, "approxTokensPerSecond": round(tokens, 1), "status": "estimate, not measured",
            "basis": THROUGHPUT_BASIS.format(bw=bandwidth_gbps) + (f"; halved for {cpu_count} CPU cores" if cpu_count < 4 else "")}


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


def _as_gpu(card: dict) -> Gpu:
    return Gpu(card["vendor"], card["name"], card.get("vramTotalBytes"), card.get("vramFreeBytes"))


def _nvidia(run: gpu_state.Runner = gpu_state.run_tool) -> List[Gpu]:
    cards, _reason = gpu_state.nvidia(run)
    return [_as_gpu(card) for card in cards]


def _drm(root: str = "/sys/class/drm") -> List[Gpu]:
    """Non-NVIDIA cards from a DRM class directory (amdgpu reports VRAM; others leave it None)."""
    return [_as_gpu(card) for card in gpu_state.drm_dir(root)]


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


POWER_PROFILES = ("power-saver", "balanced", "performance")
POWERPROFILESCTL_GET = ["powerprofilesctl", "get"]
_ACPI_PROFILES = {"low-power": "power-saver", "quiet": "power-saver", "cool": "power-saver", "balanced": "balanced",
                  "balanced-performance": "performance", "performance": "performance"}


def read_power(root: str = "/", run: Optional[gpu_state.Runner] = gpu_state.run_tool) -> dict:
    """{onBattery, batteryPercent, profile, profileSource, reasons}: from /sys/class/power_supply,
    `powerprofilesctl get` (power-profiles-daemon) and, without it, /sys/firmware/acpi/platform_profile."""
    reasons: Dict[str, str] = {}
    supplies = sysfs.power_supplies(root)
    batteries = [item for item in supplies if item["type"] == "Battery" and item.get("present")]
    mains = [item for item in supplies if item["type"] in ("Mains", "USB", "USB_C", "USB_PD")]
    on_battery = None
    if not supplies:
        reasons["onBattery"] = "/sys/class/power_supply lists nothing here."
    elif not batteries:
        on_battery = False
    elif any(item.get("online") for item in mains):
        on_battery = False
    elif mains:
        on_battery = True
    else:
        on_battery = batteries[0].get("status") == "Discharging" if batteries[0].get("status") else None
        if on_battery is None:
            reasons["onBattery"] = "There's a battery but no adapter or status to say whether it's in use."
    percent = batteries[0].get("capacityPercent") if batteries else None
    if percent is None and batteries:
        reasons["batteryPercent"] = "The battery doesn't report its charge."
    profile, source = None, None
    result = run(POWERPROFILESCTL_GET) if run is not None else None
    if result is not None and result[0] == 0 and result[1].strip() in POWER_PROFILES:
        profile, source = result[1].strip(), "powerprofilesctl"
    else:
        acpi = (_read(os.path.join(root, "sys/firmware/acpi/platform_profile")) or "").strip()
        if acpi in _ACPI_PROFILES:
            profile, source = _ACPI_PROFILES[acpi], "acpi platform_profile"
        else:
            reasons["profile"] = ("powerprofilesctl isn't installed and the firmware has no ACPI platform profile."
                                  if result is None else "Neither powerprofilesctl nor the ACPI platform profile gave a profile.")
    return {"onBattery": on_battery, "batteryPercent": percent, "profile": profile, "profileSource": source, "reasons": reasons}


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
    cards, gpu_notes = gpu_state.gpus("/", gpu_state.run_tool)
    res.gpus += [_as_gpu(card) for card in cards]
    res.notes += [note for note in gpu_notes if note != gpu_state.NVIDIA_NOT_INSTALLED]
    try:
        res.disk_free = shutil.disk_usage(os.path.expanduser("~")).free
    except OSError:
        res.notes.append("Free disk space couldn't be measured.")
    res.on_battery = _on_battery()
    if os.path.isdir("/sys/class/power_supply"):
        power = read_power("/")
        res.battery_percent = power["batteryPercent"]
        res.power_profile = power["profile"]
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
            with _local_opener().open(base + probe, timeout=timeout) as answer:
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


LATENCY_PROMPT = "Reply with the single word: ok"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A loopback request must not be sent on somewhere else: a redirect is an error, never followed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"redirect to {newurl} refused (local servers only)", headers, fp)


def _local_opener() -> urllib.request.OpenerDirector:
    """An opener for loopback servers: no proxies (HTTP(S)_PROXY is ignored) and no redirects."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _loopback_url(url: str) -> str:
    """'localhost' is pinned to 127.0.0.1, so a hosts-file or resolver entry can't send it elsewhere."""
    parts = urllib.parse.urlsplit(url)
    if (parts.hostname or "").lower() == "localhost":
        netloc = "127.0.0.1" + (f":{parts.port}" if parts.port else "")
        return urllib.parse.urlunsplit(parts._replace(netloc=netloc))
    return url


def _post_json(url: str, body: dict, timeout: float) -> dict:
    if not _is_loopback(url):
        raise ValueError(f"{url} isn't on this computer; only loopback servers are contacted.")
    request = urllib.request.Request(_loopback_url(url), data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    with _local_opener().open(request, timeout=timeout) as answer:
        return json.loads(answer.read(1 << 20) or b"{}")


def _is_loopback(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def measure_latency(server, model: str, runner: Optional[Callable[[str, dict, float], dict]] = None,
                    timeout: float = 120.0, clock: Callable[[], float] = time.monotonic,
                    now: Callable[[], float] = time.time) -> dict:
    """Time one tiny completion (a few tokens) on a local server. Runs only when called; nothing calls it on a schedule.

    `server` is an item from detect_servers() or an OpenAI-compatible base URL. Only loopback servers are
    timed, and the request is sent with no proxy and no redirects ("localhost" pinned to 127.0.0.1), so the
    prompt goes only to this computer. The Intelligence Service's models.measure_latency calls it when asked. The result is "measured" with the time it ran, or
    "failed" with the reason; the latency includes loading the model if it wasn't loaded yet.
    """
    endpoint = server.get("endpoint") if isinstance(server, dict) else str(server)
    name = server.get("server") if isinstance(server, dict) else None
    base = {"server": name, "endpoint": endpoint, "model": model, "latencyMs": None, "measuredAt": None}
    if not endpoint or not _is_loopback(endpoint):
        return {**base, "status": "refused", "reason": "Only a server on this computer (localhost) is timed."}
    body = {"model": model, "messages": [{"role": "user", "content": LATENCY_PROMPT}], "max_tokens": 4,
            "temperature": 0, "stream": False}
    started_at = now()
    start = clock()
    try:
        answer = (runner or _post_json)(endpoint.rstrip("/") + "/chat/completions", body, timeout)
    except (OSError, ValueError) as error:
        return {**base, "status": "failed", "reason": f"The completion failed: {error}"[:300],
                "measuredAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started_at))}
    elapsed = clock() - start
    usage = answer.get("usage") if isinstance(answer, dict) else None
    tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
    return {**base, "status": "measured", "latencyMs": round(elapsed * 1000.0, 1),
            "measuredAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started_at)),
            "completionTokens": tokens if isinstance(tokens, int) else None, "prompt": LATENCY_PROMPT,
            "note": "One short completion, including model load time if it wasn't loaded."}


# --- recommending ------------------------------------------------------------

def reserve_for(res: Resources) -> int:
    total = res.ram_total or 0
    return max(MIN_RESERVE, int(total * RESERVE_FRACTION))


def _gb(value: Optional[float]) -> str:
    return "unknown" if value is None else f"{value / GB:.1f} GB"


def _context(value, notes: List[str]) -> int:
    if value in (None, ""):
        return DEFAULT_CONTEXT
    try:
        number = int(value)
    except (TypeError, ValueError):
        notes.append(f"The context length {value!r} isn't a number; {DEFAULT_CONTEXT} tokens were used.")
        return DEFAULT_CONTEXT
    if not MIN_CONTEXT <= number <= MAX_CONTEXT:
        clamped = min(max(number, MIN_CONTEXT), MAX_CONTEXT)
        notes.append(f"A context of {number} tokens is outside {MIN_CONTEXT}-{MAX_CONTEXT}; {clamped} was used.")
        return clamped
    return number


def power_mode(res: Resources) -> str:
    """saver | battery | performance | normal, from the battery and the power profile."""
    if res.power_profile == "power-saver" or (res.on_battery and res.battery_percent is not None and res.battery_percent < 20):
        return "saver"
    if res.on_battery:
        return "battery"
    if res.power_profile == "performance":
        return "performance"
    return "normal"


LATENCY_NOT_MEASURED = ("No latency was measured: nothing timed this model on this computer "
                        "(HANNAH doesn't run latency measurements on its own yet).")

PRIVATE_MODE_HINT = ("Use private mode: a HANNAH server you run on another computer you own. "
                     "Nothing is sent to a cloud model unless you switch to cloud or hybrid mode yourself.")


def recommend(res: Resources, preferences: Optional[dict] = None, servers: Optional[List[dict]] = None, limit: int = 4,
              latencies: Optional[List[dict]] = None) -> dict:
    """Rank the candidates for this computer.

    preferences: {privacy, latency: fast|balanced|quality, cost, context: tokens (default 8192)}.
    latencies: results of measure_latency() to show next to the models they timed.
    """
    prefs = {"privacy": "local", "latency": "balanced", "cost": "free"}
    prefs.update({k: v for k, v in (preferences or {}).items() if v})
    reserve = reserve_for(res)
    notes = list(res.notes)
    context = _context(prefs.get("context"), notes)
    prefs["context"] = context
    mode = power_mode(res)
    power = {"onBattery": res.on_battery, "batteryPercent": res.battery_percent, "profile": res.power_profile, "mode": mode}
    if res.ram_total is None or res.ram_available is None:
        return {"recommendations": [], "wontFit": [], "reserve": reserve, "resources": res.to_json(), "preferences": prefs,
                "context": context, "power": power, "servers": servers or [],
                "nothingFits": {"reason": "Memory couldn't be measured.", "privateMode": PRIVATE_MODE_HINT},
                "notes": notes + ["Memory couldn't be measured, so nothing is recommended rather than guessing."]}
    ram_budget = res.ram_available - reserve
    gpu = max((g for g in res.gpus if g.vram_total and g.vendor in ("nvidia", "amd")), key=lambda g: g.vram_total or 0, default=None)
    vram_budget = None
    if gpu:
        vram_budget = int((gpu.vram_free if gpu.vram_free is not None else gpu.vram_total) * 0.9)
    disk_needed_margin = 5 * GB
    installed = {model for server in servers or [] for model in server.get("models", [])}
    measured = {item.get("model"): item for item in latencies or [] if isinstance(item, dict) and item.get("status") == "measured"}
    ranked, wont_fit = [], []
    for cand in CANDIDATES:
        kv = kv_cache_bytes(cand, context)
        need = footprint(cand, context)
        if cand.max_context and context > cand.max_context:
            wont_fit.append({"model": cand.name, "approxMemory": need, "approxKvCache": kv, "reason":
                             f"its context window is {cand.max_context} tokens, less than the {context} asked for"})
            continue
        reasons: List[str] = [f"needs approx {_gb(need)} ({cand.quant}, {cand.params_b:g}B parameters; "
                              f"estimate includes {_gb(kv)} of KV cache for {context} tokens)"]
        place = None
        if vram_budget is not None and need <= vram_budget and int(0.5 * GB) <= ram_budget:
            place = "gpu"
            reasons.append(f"fits in the {gpu.vendor} GPU's free memory ({_gb(vram_budget)} usable)")
        elif need <= ram_budget:
            place = "unified" if res.unified_memory else "cpu"
            reasons.append(f"leaves {_gb(res.ram_available - need)} free of {_gb(res.ram_total)}, above the {_gb(reserve)} kept for the system")
        if place is None:
            wont_fit.append({"model": cand.name, "approxMemory": need, "approxKvCache": kv, "reason":
                             f"needs approx {_gb(need)} with a {context}-token context, but only {_gb(max(ram_budget, 0))} "
                             f"can be used without going under the {_gb(reserve)} kept for the system"
                             + (f" and the GPU has {_gb(vram_budget)} usable" if vram_budget is not None else "")})
            continue
        if cand.name not in installed and res.disk_free is not None and res.disk_free - cand.file_gb * GB < disk_needed_margin:
            wont_fit.append({"model": cand.name, "approxMemory": need, "approxKvCache": kv,
                             "reason": f"the download (approx {cand.file_gb:g} GB) would leave less than 5 GB of disk free"})
            continue
        score = cand.quality * 10.0
        throughput = None
        if place == "cpu":
            # Without a GPU, speed falls with size; about 1 point per GB of weights.
            score -= cand.file_gb * (2.0 if prefs["latency"] == "fast" else 1.0)
            throughput = cpu_throughput(cand, res.cpu_count)
            if throughput["class"] == "very slow":
                score -= 10
                reasons.append(f"on the CPU alone it would be very slow (approx {throughput['approxTokensPerSecond']:g} "
                               "tokens/s, an estimate)")
            if res.cpu_count < 4 and cand.params_b > 3:
                score -= 10
                reasons.append(f"only {res.cpu_count} CPU cores, so replies will be slow")
        if prefs["latency"] == "fast":
            score -= cand.params_b * 2
        elif prefs["latency"] == "quality":
            score += cand.params_b
        if mode == "saver":
            score -= cand.file_gb * 4.5
            reasons.append("power saving (power-saver profile or a low battery), so the smallest models are preferred")
        elif mode == "battery":
            score -= cand.file_gb * 1.5
            reasons.append("on battery, so smaller models are preferred")
        elif mode == "performance":
            score += cand.params_b * 0.5
        if cand.name in installed:
            score += 8
            reasons.append("already downloaded")
        elif res.network is False:
            score -= 30
            reasons.append("not downloaded, and there's no network to download it")
        reasons.append(f"good at {cand.good_at}")
        latency = measured.get(cand.name)
        ranked.append({"model": cand.name, "family": cand.family, "quant": cand.quant, "approxMemory": need,
                       "approxKvCache": kv, "contextWindow": cand.max_context,
                       "approxDownload": int(cand.file_gb * GB), "runsOn": place, "installed": cand.name in installed,
                       "throughput": throughput if throughput else
                       {"class": None, "status": "not estimated", "basis": f"runs on the {place}; only CPU-only speed is estimated"},
                       "latency": {k: latency[k] for k in ("status", "latencyMs", "measuredAt", "server")} if latency else
                       {"status": "not measured", "latencyMs": None, "measuredAt": None, "reason": LATENCY_NOT_MEASURED},
                       "score": round(score, 1), "reasons": reasons})
    ranked.sort(key=lambda item: item["score"], reverse=True)
    if prefs["privacy"] in ("local", "private"):
        notes.append("Every model listed runs on this computer, so requests and system data stay here.")
    if prefs["cost"] == "free":
        notes.append("Local models cost nothing per request.")
    nothing = None
    if not ranked:
        nothing = {"reason": f"No local model fits with a {context}-token context without squeezing the system.",
                   "privateMode": PRIVATE_MODE_HINT}
        notes.append("No local model fits without squeezing the system; use a HANNAH server you run (private mode) instead.")
    if mode == "saver":
        notes.append("Power saving is on, so smaller models rank higher.")
    return {"recommendations": ranked[:limit], "wontFit": wont_fit, "reserve": reserve, "ramBudget": max(ram_budget, 0),
            "context": context, "power": power, "nothingFits": nothing,
            "resources": res.to_json(), "preferences": prefs, "servers": servers or [], "notes": notes,
            "approximate": "Memory and download sizes are approximate.",
            "kvCache": "estimate: 2 x layers x KV heads x head size x tokens x 2 bytes (f16), from each model's published config"}
