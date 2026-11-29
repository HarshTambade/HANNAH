import json
import os
import shutil
import tempfile
import threading
import unittest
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
                        gpus=[Gpu("nvidia", "RTX 4070", 12 * GB, 11 * GB)])
        out = recommend(res, {"latency": "quality"}, limit=20)
        gpu = {r["model"]: r["runsOn"] for r in out["recommendations"]}
        self.assertEqual(gpu.get("qwen2.5:14b"), "gpu")
        self.assertEqual(names(out)[0], "qwen2.5:14b")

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
