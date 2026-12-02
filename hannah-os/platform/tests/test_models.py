import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from hannah_os import models
from hannah_os.models import GB, Gpu, Resources, detect_servers, recommend


def names(result):
    return [r["model"] for r in result["recommendations"]]


class RecommendTest(unittest.TestCase):
    def test_small_machine_keeps_the_os_reserve(self):
        res = Resources(ram_total=4 * GB, ram_available=int(3.0 * GB), cpu_count=4, disk_free=50 * GB, network=True)
        out = recommend(res, limit=20)
        self.assertEqual(out["reserve"], 2 * GB)
        for item in out["recommendations"]:
            self.assertLessEqual(item["approxMemory"], res.ram_available - 2 * GB)
            self.assertTrue(any("approx" in r for r in item["reasons"]))
        self.assertIn("qwen2.5:0.5b", names(out))
        self.assertNotIn("llama3.2:3b", names(out))
        self.assertIn("mistral:7b", [w["model"] for w in out["wontFit"]])
        self.assertIn("approximate", out["approximate"])

    def test_reserve_is_a_quarter_of_a_big_machine(self):
        res = Resources(ram_total=32 * GB, ram_available=16 * GB, cpu_count=8, disk_free=200 * GB, network=True)
        out = recommend(res, limit=20)
        self.assertEqual(out["reserve"], 8 * GB)
        self.assertIn("qwen2.5:7b", names(out))
        self.assertNotIn("qwen2.5:14b", names(out))  # approx 9.6 GB > 16 - 8
        self.assertIn("qwen2.5:14b", [w["model"] for w in out["wontFit"]])
        self.assertIn(names(out)[0], ("qwen2.5:7b", "mistral:7b"))

    def test_gpu_vram_lets_a_bigger_model_run(self):
        res = Resources(ram_total=16 * GB, ram_available=6 * GB, cpu_count=8, disk_free=200 * GB, network=True,
                        gpus=[Gpu("nvidia", "RTX 4080", 16 * GB, 15 * GB)])
        out = recommend(res, {"latency": "quality"}, limit=20)
        gpu = {r["model"]: r["runsOn"] for r in out["recommendations"]}
        self.assertEqual(gpu.get("qwen2.5:14b"), "gpu")
        self.assertEqual(names(out)[0], "qwen2.5:14b")
        top = out["recommendations"][0]
        self.assertEqual(top["throughput"]["status"], "not estimated")  # only CPU-only speed is estimated
        self.assertEqual(top["latency"], {"status": "not measured", "latencyMs": None, "measuredAt": None,
                                          "reason": models.LATENCY_NOT_MEASURED})

    def test_context_decides_whether_the_14b_fits_an_11_gb_card(self):
        # 9 GB of weights + 0.4 GB runtime + KV (48 layers x 8 KV heads x 128 x 2 x 2 bytes = 192 KiB per token);
        # 90% of 11 GB free is 9.9 GB usable.
        res = Resources(ram_total=16 * GB, ram_available=6 * GB, cpu_count=8, disk_free=200 * GB, network=True,
                        gpus=[Gpu("nvidia", "RTX 4070", 12 * GB, 11 * GB)])
        short = recommend(res, {"latency": "quality", "context": 2048}, limit=20)
        self.assertEqual({r["model"]: r["runsOn"] for r in short["recommendations"]}.get("qwen2.5:14b"), "gpu")
        long = recommend(res, {"latency": "quality"}, limit=20)  # default 8k
        self.assertEqual(long["context"], 8192)
        refused = next(w for w in long["wontFit"] if w["model"] == "qwen2.5:14b")
        self.assertIn("8192-token context", refused["reason"])
        self.assertEqual(refused["approxKvCache"], 192 * 1024 * 8192)

    def test_kv_cache_estimate_grows_with_context(self):
        for cand in models.CANDIDATES:
            self.assertTrue(cand.layers and cand.kv_heads and cand.head_dim and cand.max_context, cand.name)
            sizes = [models.kv_cache_bytes(cand, n) for n in (512, 2048, 8192, 32768)]
            self.assertEqual(sizes, sorted(sizes), cand.name)
            self.assertLess(sizes[0], sizes[-1])
            self.assertLess(models.footprint(cand, 2048), models.footprint(cand, 8192))
        qwen7 = next(c for c in models.CANDIDATES if c.name == "qwen2.5:7b")
        self.assertEqual(models.kv_cache_bytes(qwen7, 8192), 2 * 28 * 4 * 128 * 8192 * 2)
        self.assertEqual(models.kv_cache_bytes(qwen7, 0), 0)
        self.assertIn("estimate", recommend(Resources(ram_total=8 * GB, ram_available=6 * GB))["kvCache"])

    def test_fit_boundary_is_exact(self):
        cand = next(c for c in models.CANDIDATES if c.name == "qwen2.5:0.5b")
        need = models.footprint(cand, 4096)
        reserve = 2 * GB
        fits = recommend(Resources(ram_total=4 * GB, ram_available=reserve + need, cpu_count=8, disk_free=50 * GB),
                         {"context": 4096}, limit=20)
        self.assertIn("qwen2.5:0.5b", names(fits))
        short = recommend(Resources(ram_total=4 * GB, ram_available=reserve + need - 1, cpu_count=8, disk_free=50 * GB),
                          {"context": 4096}, limit=20)
        self.assertNotIn("qwen2.5:0.5b", names(short))
        self.assertEqual(short["recommendations"], [])
        self.assertIn("private mode", short["nothingFits"]["privateMode"])
        self.assertIn("Nothing is sent to a cloud model", short["nothingFits"]["privateMode"])
        self.assertNotIn("cloud", " ".join(short["notes"]))
        self.assertIsNone(fits["nothingFits"])

    def test_context_beyond_a_models_window_and_odd_values(self):
        res = Resources(ram_total=64 * GB, ram_available=48 * GB, cpu_count=16, disk_free=500 * GB, network=True)
        out = recommend(res, {"context": 65536}, limit=20)
        gemma = next(w for w in out["wontFit"] if w["model"] == "gemma2:2b")
        self.assertIn("8192 tokens", gemma["reason"])
        self.assertIn("llama3.2:3b", names(out))  # 128k window
        clamped = recommend(res, {"context": 10 ** 9})
        self.assertEqual(clamped["context"], models.MAX_CONTEXT)
        self.assertTrue(any("outside" in n for n in clamped["notes"]))
        self.assertEqual(recommend(res, {"context": "lots"})["context"], models.DEFAULT_CONTEXT)

    def test_power_profile_and_battery_prefer_smaller_models(self):
        base = dict(ram_total=32 * GB, ram_available=24 * GB, cpu_count=8, disk_free=200 * GB, network=True)
        plugged = recommend(Resources(**base, on_battery=False, power_profile="performance"))
        saver = recommend(Resources(**base, on_battery=False, power_profile="power-saver"))
        low = recommend(Resources(**base, on_battery=True, battery_percent=12))
        battery = recommend(Resources(**base, on_battery=True, battery_percent=80, power_profile="balanced"))
        self.assertEqual((plugged["power"]["mode"], saver["power"]["mode"], low["power"]["mode"], battery["power"]["mode"]),
                         ("performance", "saver", "saver", "battery"))
        size = lambda out: out["recommendations"][0]["approxMemory"]  # noqa: E731
        self.assertLess(size(saver), size(plugged))
        self.assertLessEqual(size(saver), size(battery))
        self.assertLessEqual(size(battery), size(plugged))
        self.assertEqual(size(low), size(saver))
        score = lambda out, name: next(r["score"] for r in out["recommendations"] if r["model"] == name)  # noqa: E731
        self.assertLess(score(battery, "mistral:7b"), score(plugged, "mistral:7b"))
        self.assertTrue(any("power saving" in r for r in saver["recommendations"][0]["reasons"]))

    def test_cpu_throughput_is_labelled_an_estimate(self):
        res = Resources(ram_total=32 * GB, ram_available=24 * GB, cpu_count=8, disk_free=200 * GB, network=True)
        out = recommend(res, limit=20)
        for item in out["recommendations"]:
            self.assertEqual(item["runsOn"], "cpu")
            self.assertEqual(item["throughput"]["status"], "estimate, not measured")
            self.assertIn("estimate, not measured", item["throughput"]["basis"])
        by_name = {c.name: c for c in models.CANDIDATES}
        small = models.cpu_throughput(by_name["qwen2.5:0.5b"], 8)
        big = models.cpu_throughput(by_name["qwen2.5:14b"], 8)
        self.assertEqual((small["class"], big["class"]), ("fast", "very slow"))
        self.assertLess(models.cpu_throughput(by_name["qwen2.5:7b"], 2)["approxTokensPerSecond"],
                        models.cpu_throughput(by_name["qwen2.5:7b"], 8)["approxTokensPerSecond"])

    def test_measured_latency_is_attached_to_the_model(self):
        res = Resources(ram_total=16 * GB, ram_available=12 * GB, cpu_count=8, disk_free=100 * GB, network=True)
        servers = [{"server": "ollama", "endpoint": "http://127.0.0.1:11434/v1", "models": ["mistral:7b"]}]
        timed = {"status": "measured", "model": "mistral:7b", "latencyMs": 812.5, "measuredAt": "2026-12-02T10:00:00Z",
                 "server": "ollama"}
        out = recommend(res, servers=servers, latencies=[timed, {"status": "failed", "model": "qwen2.5:7b"}])
        top = out["recommendations"][0]
        self.assertEqual(top["latency"], {"status": "measured", "latencyMs": 812.5, "measuredAt": "2026-12-02T10:00:00Z",
                                          "server": "ollama"})

    def test_battery_and_latency_prefer_small_and_installed_wins(self):
        res = Resources(ram_total=16 * GB, ram_available=12 * GB, cpu_count=8, disk_free=100 * GB, on_battery=True, network=True)
        fast = recommend(res, {"latency": "fast"})
        self.assertLess(fast["recommendations"][0]["approxMemory"], 3 * GB)
        servers = [{"server": "ollama", "endpoint": "http://127.0.0.1:11434/v1", "models": ["mistral:7b"]}]
        out = recommend(Resources(ram_total=16 * GB, ram_available=12 * GB, cpu_count=8, disk_free=100 * GB, network=True), servers=servers)
        self.assertEqual(out["recommendations"][0]["model"], "mistral:7b")
        self.assertTrue(out["recommendations"][0]["installed"])

    def test_disk_and_network(self):
        res = Resources(ram_total=16 * GB, ram_available=12 * GB, cpu_count=8, disk_free=7 * GB, network=False)
        out = recommend(res, limit=20)
        self.assertIn("qwen2.5:7b", [w["model"] for w in out["wontFit"]])
        self.assertTrue(all("no network" in " ".join(r["reasons"]) for r in out["recommendations"]))

    def test_unmeasured_memory_recommends_nothing(self):
        out = recommend(Resources(cpu_count=2))
        self.assertEqual(out["recommendations"], [])
        self.assertIn("rather than guessing", out["notes"][-1])

    def test_reading_amd_vram_from_sysfs(self):
        tmp = tempfile.mkdtemp()
        try:
            device = os.path.join(tmp, "card0", "device")
            os.makedirs(device)
            for name, value in (("vendor", "0x1002\n"), ("mem_info_vram_total", str(8 * GB)), ("mem_info_vram_used", str(GB))):
                with open(os.path.join(device, name), "w") as handle:
                    handle.write(value)
            os.makedirs(os.path.join(tmp, "card0-HDMI-A-1"))
            gpus = models._drm(tmp)
            self.assertEqual(len(gpus), 1)
            self.assertEqual((gpus[0].vendor, gpus[0].vram_total, gpus[0].vram_free), ("amd", 8 * GB, 7 * GB))
        finally:
            shutil.rmtree(tmp)

    def test_meminfo_and_battery(self):
        values = models._meminfo("MemTotal:       16314800 kB\nMemAvailable:    9000000 kB\n")
        self.assertEqual(values["MemTotal"], 16314800 * 1024)
        tmp = tempfile.mkdtemp()
        try:
            for name, kind, online in (("AC", "Mains", "0"), ("BAT0", "Battery", None)):
                os.makedirs(os.path.join(tmp, name))
                open(os.path.join(tmp, name, "type"), "w").write(kind)
                if online is not None:
                    open(os.path.join(tmp, name, "online"), "w").write(online)
            self.assertTrue(models._on_battery(tmp))
        finally:
            shutil.rmtree(tmp)

    def test_read_resources_on_this_machine(self):
        res = models.read_resources(check_network=False)
        self.assertGreaterEqual(res.cpu_count, 1)
        self.assertTrue(res.ram_total is None or res.ram_total > GB)


class MeasureLatencyTest(unittest.TestCase):
    def test_times_one_tiny_completion_with_a_fake_runner(self):
        sent = []
        ticks = iter([100.0, 100.4375])

        def runner(url, body, timeout):
            sent.append((url, body, timeout))
            return {"choices": [{"message": {"content": "ok"}}], "usage": {"completion_tokens": 1}}

        server = {"server": "ollama", "endpoint": "http://127.0.0.1:11434/v1", "models": ["llama3.2:3b"]}
        out = models.measure_latency(server, "llama3.2:3b", runner, clock=lambda: next(ticks), now=lambda: 1796212800.0)
        self.assertEqual(out["status"], "measured")
        self.assertEqual(out["latencyMs"], 437.5)
        self.assertEqual(out["measuredAt"], "2026-12-02T12:00:00Z")
        self.assertEqual(out["completionTokens"], 1)
        url, body, _timeout = sent[0]
        self.assertEqual(url, "http://127.0.0.1:11434/v1/chat/completions")
        self.assertEqual((body["model"], body["max_tokens"], body["stream"]), ("llama3.2:3b", 4, False))

    def test_failure_and_non_local_servers(self):
        def broken(url, body, timeout):
            raise OSError("connection refused")
        failed = models.measure_latency("http://localhost:8080/v1", "x", broken)
        self.assertEqual((failed["status"], failed["latencyMs"]), ("failed", None))
        self.assertIn("connection refused", failed["reason"])

        def never(url, body, timeout):
            raise AssertionError("a remote server must not be contacted")
        for endpoint in ("https://api.example.com/v1", "http://192.168.1.20:11434/v1", ""):
            refused = models.measure_latency({"server": "x", "endpoint": endpoint}, "m", never)
            self.assertEqual(refused["status"], "refused", endpoint)
        self.assertEqual(models.measure_latency("http://[::1]:1234/v1", "m", lambda u, b, t: {})["status"], "measured")


class LoopbackOnlyRequestsTest(unittest.TestCase):
    """The latency request ignores HTTP(S)_PROXY and never follows a redirect."""

    def setUp(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/away/chat/completions":
                    self.send_response(307)
                    self.send_header("Location", "http://203.0.113.9/v1/chat/completions")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = json.dumps({"usage": {"completion_tokens": 1}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_proxy_ignored_redirect_refused(self):
        proxy = "http://127.0.0.1:9"  # nothing listens there: going through it would fail
        with mock.patch.dict(os.environ, {"HTTP_PROXY": proxy, "http_proxy": proxy, "NO_PROXY": "", "no_proxy": ""}):
            ok = models.measure_latency(f"http://localhost:{self.port}/v1", "m")
            self.assertEqual(ok["status"], "measured", ok.get("reason"))
            moved = models.measure_latency(f"http://127.0.0.1:{self.port}/away", "m")
        self.assertEqual(moved["status"], "failed")
        self.assertIn("redirect", moved["reason"])
        with self.assertRaises(ValueError):
            models._post_json("http://203.0.113.9/v1/chat/completions", {}, 1.0)
        self.assertEqual(models._loopback_url("http://localhost:11434/v1"), "http://127.0.0.1:11434/v1")

    def test_recommendations_say_why_latency_is_not_measured(self):
        res = Resources(ram_total=32 * GB, ram_available=24 * GB, cpu_count=8, disk_free=200 * GB)
        out = recommend(res)
        self.assertTrue(out["recommendations"])
        for item in out["recommendations"]:
            self.assertEqual(item["latency"]["status"], "not measured")
            self.assertIn("doesn't run latency measurements", item["latency"]["reason"])


class PowerAndGpuReadersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write(self, path, value):
        full = os.path.join(self.tmp, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as handle:
            handle.write(value)

    def test_power_from_sysfs_and_powerprofilesctl(self):
        self.write("sys/class/power_supply/BAT0/type", "Battery\n")
        self.write("sys/class/power_supply/BAT0/present", "1\n")
        self.write("sys/class/power_supply/BAT0/status", "Discharging\n")
        self.write("sys/class/power_supply/BAT0/capacity", "17\n")
        self.write("sys/class/power_supply/AC/type", "Mains\n")
        self.write("sys/class/power_supply/AC/online", "0\n")
        ppd = lambda argv: (0, "power-saver\n", "") if argv == ["powerprofilesctl", "get"] else None  # noqa: E731
        power = models.read_power(self.tmp, ppd)
        self.assertEqual((power["onBattery"], power["batteryPercent"], power["profile"], power["profileSource"]),
                         (True, 17, "power-saver", "powerprofilesctl"))
        # Without power-profiles-daemon the ACPI platform profile is used; without either, the profile is unknown.
        self.write("sys/firmware/acpi/platform_profile", "performance\n")
        self.write("sys/class/power_supply/AC/online", "1\n")
        acpi = models.read_power(self.tmp, lambda argv: None)
        self.assertEqual((acpi["onBattery"], acpi["profile"], acpi["profileSource"]), (False, "performance", "acpi platform_profile"))
        os.remove(os.path.join(self.tmp, "sys/firmware/acpi/platform_profile"))
        unknown = models.read_power(self.tmp, lambda argv: None)
        self.assertIsNone(unknown["profile"])
        self.assertIn("powerprofilesctl isn't installed", unknown["reasons"]["profile"])
        desktop = models.read_power(os.path.join(self.tmp, "empty"), None)
        self.assertIsNone(desktop["onBattery"])
        self.assertIn("onBattery", desktop["reasons"])

    def test_nvidia_reader_feeds_resources(self):
        from hannah_os.state import gpu
        with open(os.path.join(os.path.dirname(__file__), "fixtures", "nvidia-smi-gpus.csv")) as handle:
            csv = handle.read()
        cards = models._nvidia(lambda argv: (0, csv, "") if argv == gpu.NVIDIA_QUERY else None)
        self.assertEqual([(g.vendor, g.name, g.vram_total, g.vram_free) for g in cards],
                         [("nvidia", "NVIDIA GeForce RTX 4070", 12282 * 1024 * 1024, 10972 * 1024 * 1024),
                          ("nvidia", "Tesla T4", 15360 * 1024 * 1024, 15360 * 1024 * 1024)])
        self.assertEqual(models._nvidia(lambda argv: None), [])
        self.assertEqual(models._nvidia(lambda argv: (9, "", "NVIDIA-SMI has failed")), [])


class DetectServersTest(unittest.TestCase):
    def test_detects_ollama_and_openai_style_servers(self):
        bodies = {"/api/tags": {"models": [{"name": "llama3.2:3b"}]}, "/v1/models": {"data": [{"id": "qwen2.5-7b-instruct"}]}}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                data = json.dumps(bodies.get(self.path, {})).encode()
                self.send_response(200 if self.path in bodies else 404)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            found = detect_servers([("ollama", base, "/api/tags", base + "/v1"), ("llama.cpp", base, "/v1/models", base + "/v1"),
                                    ("lmstudio", "http://127.0.0.1:1", "/v1/models", "x")], timeout=0.5)
        finally:
            httpd.shutdown()
            httpd.server_close()
        self.assertEqual([(f["server"], f["models"]) for f in found], [("ollama", ["llama3.2:3b"]), ("llama.cpp", ["qwen2.5-7b-instruct"])])


if __name__ == "__main__":
    unittest.main()
