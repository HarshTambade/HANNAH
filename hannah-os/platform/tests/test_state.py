"""The state parsers against recorded tool output and a recorded /proc + /sys tree."""
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(__file__))
import fakeroot  # noqa: E402
from fakeroot import fixture  # noqa: E402

from hannah_os.state import bluez, disk, gpu, nmcli, procfs, sysfs, systemd, wpctl  # noqa: E402
from hannah_os.state import system as system_state  # noqa: E402


def recorded(outputs):
    """A runner that answers from recorded output: argv tuple -> (code, stdout, stderr); missing means not installed."""
    def run(argv):
        return outputs.get(tuple(argv))
    return run


TOOLS = {tuple(systemd.ANALYZE_TIME): (0, fixture("systemd-analyze-time.txt"), ""),
         tuple(systemd.FAILED_UNITS): (0, fixture("systemctl_list_failed.txt"), "")}


class ProcTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = fakeroot.build(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_meminfo(self):
        info = procfs.parse_meminfo(fixture("proc_meminfo.txt"))
        self.assertEqual(info["MemTotal"], 16303428 * 1024)
        self.assertEqual(info["HugePages_Total"], 0)  # no unit: not multiplied
        memory = procfs.memory(self.root)
        self.assertEqual(memory["availableBytes"], 9876544 * 1024)
        self.assertEqual(memory["swap"]["usedBytes"], (4194300 - 4093180) * 1024)

    def test_loadavg_uptime_cpu(self):
        self.assertEqual(procfs.loadavg(self.root), {"load1": 0.52, "load5": 0.61, "load15": 0.70, "runnable": 2, "tasks": 1234})
        self.assertEqual(procfs.uptime_seconds(self.root), 86423.17)
        stat = fixture("proc_stat.txt")
        self.assertEqual(procfs.parse_cpu_count(stat), 4)
        self.assertEqual(procfs.total_jiffies(stat), 412345 + 1234 + 98765 + 8765432 + 12345 + 0 + 4567 + 0)

    def test_pid_stat_with_parentheses_in_name(self):
        stat = procfs.parse_pid_stat("4242 (my (weird) app) R 1 4242 4242 0 -1 4194560 100 0 0 0 20000 5000 0 0 20 0 4 0 5242 655360 40000 1844")
        self.assertEqual(stat["comm"], "my (weird) app")
        self.assertEqual((stat["state"], stat["ppid"], stat["utime"], stat["stime"], stat["threads"]), ("R", 1, 20000, 5000, 4))
        self.assertIsNone(procfs.parse_pid_stat("garbage"))

    def test_processes_sorted_and_named(self):
        top = procfs.processes(self.root, sort="memory", limit=3, sleep=lambda _s: None)
        self.assertEqual([row["pid"] for row in top["processes"]], [3112, 4242, 1])
        self.assertEqual(top["processes"][0]["user"], "alex")
        self.assertEqual(top["processes"][1]["name"], "my (weird) app")
        self.assertEqual(top["processes"][0]["command"], "/usr/lib/firefox/firefox -contentproc")
        self.assertEqual(top["processCount"], 5)
        # No time passed on the machine between the samples, so CPU use can't be measured: None, not 0.
        cpu = procfs.processes(self.root, sort="cpu", limit=50, sleep=lambda _s: None)
        self.assertTrue(all(row["cpuPercent"] is None for row in cpu["processes"]))

    def test_cpu_percent_from_two_samples(self):
        def tick(_seconds):
            # 100 jiffies pass on the whole machine (4 CPUs), 50 of them in pid 4242: 200% of one CPU.
            fakeroot.write(self.root, "/proc/stat", fixture("proc_stat.txt").replace("cpu  412345", "cpu  412445", 1))
            text = open(os.path.join(self.root, "proc/4242/stat")).read()
            fakeroot.write(self.root, "/proc/4242/stat", text.replace(" 20000 5000 ", " 20050 5000 "))

        try:
            top = procfs.processes(self.root, sort="cpu", limit=1, sleep=tick)
        finally:
            fakeroot.build(self.root)
        self.assertEqual(top["processes"][0]["pid"], 4242)
        self.assertEqual(top["processes"][0]["cpuPercent"], 200.0)

    def test_owner_and_state(self):
        self.assertEqual(procfs.process_owner(3112, self.root), 1000)
        self.assertEqual(procfs.process_state(5000, self.root), "Z")
        self.assertIsNone(procfs.process_owner(99999, self.root))

    def test_passwd_group(self):
        users = {u["name"]: u for u in procfs.passwd(self.root)}
        self.assertEqual(users["alex"]["home"], "/home/alex")
        groups = {g["name"]: g for g in procfs.groups(self.root)}
        self.assertEqual(groups["sudo"]["members"], ["alex"])
        self.assertEqual(groups["users"]["members"], [])

    def test_mounts_and_filesystems(self):
        mounts = procfs.parse_mounts(open(os.path.join(self.root, "proc/mounts")).read())
        self.assertIn("/media/alex/My Disk", [m["mountpoint"] for m in mounts])
        found = disk.filesystems(self.root)
        paths = [f["path"] for f in found]
        self.assertEqual(paths, ["/", "/boot/efi", "/media/alex/My Disk"])  # no sysfs, proc, tmpfs or snap squashfs
        self.assertEqual(found[0]["fstype"], "ext4")
        self.assertGreater(found[0]["totalBytes"], 0)


class SysTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = fakeroot.build(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_temperatures(self):
        zones = sysfs.thermal_zones(self.root)
        self.assertEqual(len(zones), 1)  # the -274 °C zone is a broken sensor and is dropped
        self.assertEqual(zones[0]["type"], "x86_pkg_temp")
        self.assertEqual(zones[0]["celsius"], 54.0)
        self.assertEqual(zones[0]["trips"], [{"type": "passive", "celsius": 95.0}, {"type": "critical", "celsius": 105.0}])
        mons = {m["label"]: m for m in sysfs.hwmon_temperatures(self.root)}
        self.assertEqual(mons["Package id 0"]["criticalCelsius"], 100.0)
        self.assertEqual(mons["Composite"]["chip"], "nvme")
        self.assertEqual(mons["Composite"]["celsius"], 38.9)

    def test_power_supplies(self):
        supplies = {s["name"]: s for s in sysfs.power_supplies(self.root)}
        battery = supplies["BAT0"]
        self.assertEqual(battery["capacityPercent"], 76)
        self.assertEqual(battery["powerWatts"], 8.12)
        self.assertEqual(battery["healthPercent"], round(100 * 54250000 / 57000000, 1))
        self.assertEqual(battery["secondsRemaining"], int(3600 * 41230000 / 8120000))
        self.assertFalse(supplies["AC"]["online"])

    def test_network_interfaces(self):
        ifaces = {i["name"]: i for i in sysfs.net_interfaces(self.root)}
        self.assertEqual({n: i["kind"] for n, i in ifaces.items()},
                         {"lo": "loopback", "wlp2s0": "wifi", "enp3s0": "ethernet", "can0": "can", "docker0": "virtual"})
        self.assertEqual(ifaces["wlp2s0"]["driver"], "iwlwifi")
        self.assertIsNone(ifaces["wlp2s0"]["speedMbps"])  # -1 from the kernel means unknown
        self.assertFalse(ifaces["enp3s0"]["carrier"])
        self.assertEqual(ifaces["wlp2s0"]["rxBytes"], 123456789)

    def test_summary_on_recorded_linux(self):
        summary = system_state.summary(self.root, run=recorded(TOOLS), sleep=lambda _s: None)
        # Only what the recorded tree can't tell: no graphics card, no boot id, and CPU per app (which needs
        # time to pass between the samples) in a tree whose processes aren't in app units.
        self.assertEqual(set(summary["reasons"]), {"gpus", "boot.bootId", "apps.detail"})
        self.assertEqual(summary["hostname"], "workbench")
        self.assertEqual(summary["cpu"]["count"], 4)
        self.assertEqual(summary["battery"]["capacityPercent"], 76)
        self.assertFalse(summary["battery"]["onExternalPower"])
        self.assertEqual(summary["swap"]["totalBytes"], 4194300 * 1024)
        self.assertEqual(summary["uptimeSeconds"], 86423.17)
        self.assertEqual(summary["boot"]["lastBoot"], 1795900000)
        self.assertEqual(summary["boot"]["totalSeconds"], 79.751)
        self.assertEqual([unit["unit"] for unit in summary["failedServices"]], ["fwupd-refresh.service", "snapd.seeded.service"])

    def test_summary_on_an_empty_tree_says_why(self):
        with tempfile.TemporaryDirectory() as empty:
            summary = system_state.summary(empty)
        for key in ("memory", "swap", "disks", "temperatures", "battery", "uptimeSeconds", "network", "cpu", "gpus",
                    "failedServices", "apps"):
            self.assertIsNone(summary[key], key)
            self.assertIn(key, summary["reasons"])
        self.assertIsNone(summary["boot"]["bootId"])
        for key in ("boot.bootId", "boot.lastBoot", "boot.times"):
            self.assertIn(key, summary["reasons"])
        self.assertIn("no runner", summary["reasons"]["failedServices"])

    @unittest.skipIf(sys.platform.startswith("linux"), "this checks the degraded path on a non-Linux development machine")
    def test_summary_live_on_this_machine_is_partial_and_explained(self):
        summary = system_state.summary("/")
        self.assertIsNotNone(summary["cpu"]["count"])
        self.assertIsNotNone(summary["disks"])
        for key in ("memory", "temperatures", "battery", "uptimeSeconds"):
            self.assertIsNone(summary[key])
            self.assertTrue(summary["reasons"][key])


class ToolOutputTest(unittest.TestCase):
    def test_nmcli_terse_escapes(self):
        self.assertEqual(nmcli.split_terse(r"AA\:BB:Cafe\: Free:x\\y"), ["AA:BB", "Cafe: Free", "x\\y"])
        networks = nmcli.wifi_networks(fixture("nmcli_wifi_list.txt"))
        self.assertEqual(networks[0], {"inUse": True, "bssid": "AA:BB:CC:DD:EE:01", "ssid": "HomeNet", "channel": 36,
                                       "frequencyMHz": 5180, "band": "5 GHz", "rate": "540 Mbit/s", "signal": 82,
                                       "security": "WPA2 WPA3"})
        cafe = next(n for n in networks if n["ssid"] == "Cafe: Free")
        self.assertIsNone(cafe["security"])
        self.assertEqual(cafe["band"], "2.4 GHz")
        self.assertIsNone(next(n for n in networks if n["bssid"] == "DE:AD:BE:EF:00:01")["ssid"])  # hidden network
        self.assertEqual(next(n for n in networks if n["ssid"] == "Lab6E")["band"], "6 GHz")

    def test_nmcli_devices_general_active(self):
        devices = nmcli.devices(fixture("nmcli_device.txt"))
        self.assertEqual(devices[0], {"device": "wlp2s0", "type": "wifi", "state": "connected", "connection": "HomeNet"})
        self.assertIsNone(devices[1]["connection"])
        self.assertEqual(devices[3]["state"], "connected (externally)")
        self.assertEqual(nmcli.general("connected:full:enabled:enabled\n"),
                         {"state": "connected", "connectivity": "full", "wifi": "enabled", "networking": "enabled"})
        active = nmcli.active_connections(fixture("nmcli_connection_active.txt"))
        self.assertEqual(active[0]["type"], "802-11-wireless")

    def test_bluetoothctl(self):
        controller = bluez.parse_show(fixture("bluetoothctl_show.txt"))
        self.assertEqual(controller["address"], "00:1A:7D:DA:71:13")
        self.assertTrue(controller["powered"])
        self.assertFalse(controller["discoverable"])
        devices = bluez.parse_devices(fixture("bluetoothctl_devices.txt"))
        self.assertEqual([d["name"] for d in devices], ["WH-1000XM4", "MX Keys", "5C-E9-1E-01-02-03"])
        info = bluez.parse_info(fixture("bluetoothctl_info.txt"))
        self.assertEqual((info["name"], info["connected"], info["paired"], info["batteryPercent"]), ("WH-1000XM4", True, True, 70))
        self.assertEqual(len(info["uuids"]), 5)
        self.assertIsNone(bluez.parse_show("No default controller available\n"))
        self.assertIsNone(bluez.parse_info("Device 11:22:33:44:55:66 not available\n"))
        # Interactive-mode colour codes are ignored.
        self.assertEqual(bluez.parse_devices("\x1b[0;94m[bluetooth]\x1b[0m# \nDevice 38:18:4C:12:34:56 WH\n")[0]["name"], "WH")

    def test_wpctl(self):
        status = wpctl.parse_status(fixture("wpctl_status.txt"))
        self.assertEqual(status["server"], {"name": "pipewire-0", "version": "1.4.7"})
        sinks = status["audio"]["sinks"]
        self.assertEqual([(s["id"], s["name"], s["default"], s["volume"]) for s in sinks],
                         [(52, "Built-in Audio Analog Stereo", False, 0.55), (61, "WH-1000XM4", True, 0.40)])
        self.assertTrue(status["audio"]["sources"][0]["muted"])
        stream = status["audio"]["streams"][0]
        self.assertEqual(stream["name"], "Firefox")
        self.assertEqual(len(stream["ports"]), 2)
        self.assertEqual(wpctl.default_sink(status)["id"], 61)
        self.assertEqual(status["video"]["sources"][0]["name"], "Integrated Camera (V4L2)")
        self.assertEqual(status["defaults"]["Audio/Sink"], "bluez_output.38_18_4C_12_34_56.1")
        self.assertEqual(wpctl.parse_volume("Volume: 0.40\n"), {"volume": 0.40, "percent": 40, "muted": False})
        self.assertEqual(wpctl.parse_volume("Volume: 1.25 [MUTED]\n"), {"volume": 1.25, "percent": 125, "muted": True})
        self.assertIsNone(wpctl.parse_volume("Object not found\n"))

    def test_systemd(self):
        unit = systemd.unit_status(fixture("systemctl_show_networkmanager.txt"))
        self.assertEqual((unit["unit"], unit["activeState"], unit["subState"], unit["enabled"], unit["mainPid"]),
                         ("NetworkManager.service", "active", "running", "enabled", 1042))
        self.assertEqual(unit["memoryBytes"], 18874368)
        missing = systemd.unit_status("Id=nope.service\nLoadState=not-found\nActiveState=inactive\nMainPID=0\nMemoryCurrent=[not set]\n")
        self.assertFalse(missing["exists"])
        self.assertIsNone(missing["mainPid"])
        self.assertIsNone(missing["memoryBytes"])
        failed = systemd.parse_list_units(fixture("systemctl_list_failed.txt"))
        self.assertEqual(failed[0], {"unit": "fwupd-refresh.service", "load": "loaded", "active": "failed", "sub": "failed",
                                     "description": "Refresh fwupd metadata and update motd"})
        self.assertEqual(systemd.parse_list_units("● snapd.seeded.service loaded failed failed Wait\n")[0]["unit"], "snapd.seeded.service")
        entries = systemd.parse_journal(fixture("journal_networkmanager.json"))
        self.assertEqual(len(entries), 3)
        self.assertEqual((entries[1]["level"], entries[1]["unit"], entries[1]["pid"]), ("warning", "NetworkManager.service", 1042))
        self.assertEqual(entries[0]["time"], 1795966364.123456)
        self.assertTrue(entries[2]["message"].startswith("<error> bad byte"))  # byte-array MESSAGE decoded
        time_status = systemd.parse_timedatectl(fixture("timedatectl_show.txt"))
        self.assertEqual((time_status["timezone"], time_status["ntpSynchronized"], time_status["localRtc"]), ("Asia/Kolkata", True, False))


class ResourcesTest(unittest.TestCase):
    """GPUs, boot information, failed services and per-app use, from recorded output and a recorded tree."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fakeroot.build(self.tmp.name)
        fakeroot.write(self.root, "/proc/sys/kernel/random/boot_id", "3f1c0b7e-5a2d-4e8f-9b61-2d7c4a9e0f13\n")
        fakeroot.write(self.root, "/proc/1/cgroup", "0::/init.scope\n")
        fakeroot.write(self.root, "/proc/1042/cgroup", fixture("proc_cgroup_system.txt"))
        fakeroot.write(self.root, "/proc/3112/cgroup", fixture("proc_cgroup_flatpak_firefox.txt"))
        fakeroot.write(self.root, "/proc/4242/cgroup", fixture("proc_cgroup_escaped.txt"))
        # pid 5000 (a zombie) has no cgroup file: it can't be attributed.
        # An AMD card with VRAM numbers and an Intel iGPU without them.
        fakeroot.sysdev(self.root, "pci0000:00/0000:03:00.0", {"vendor": "0x1002", "device": "0x73bf",
                                                               "mem_info_vram_total": str(16 * 1024 ** 3),
                                                               "mem_info_vram_used": str(2 * 1024 ** 3),
                                                               "gpu_busy_percent": "12"}, driver="amdgpu")
        fakeroot.link(self.root, "/sys/class/drm/card1/device", "../../../devices/pci0000:00/0000:03:00.0")
        fakeroot.sysdev(self.root, "pci0000:00/0000:00:02.0", {"vendor": "0x8086", "device": "0x46a6"}, driver="i915")
        fakeroot.link(self.root, "/sys/class/drm/card0/device", "../../../devices/pci0000:00/0000:00:02.0")
        os.makedirs(os.path.join(self.root, "sys/class/drm/card0-eDP-1"))

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self, _seconds):
        # 100 jiffies pass on the whole machine (4 CPUs): 25 in Firefox's content process, 10 in the escaped app.
        fakeroot.write(self.root, "/proc/stat", fixture("proc_stat.txt").replace("cpu  412345", "cpu  412445", 1))
        for pid, old, new in ((3112, " 90000 12000 ", " 90025 12000 "), (4242, " 20000 5000 ", " 20010 5000 ")):
            text = open(os.path.join(self.root, f"proc/{pid}/stat")).read()
            fakeroot.write(self.root, f"/proc/{pid}/stat", text.replace(old, new))

    def test_nvidia_smi_csv(self):
        cards = gpu.parse_nvidia_smi(fixture("nvidia-smi-gpus.csv"))
        self.assertEqual(len(cards), 2)
        rtx = cards[0]
        self.assertEqual((rtx["name"], rtx["index"], rtx["vramTotalBytes"], rtx["vramUsedBytes"], rtx["busyPercent"],
                          rtx["celsius"], rtx["powerWatts"], rtx["driverVersion"]),
                         ("NVIDIA GeForce RTX 4070", 0, 12282 * 1024 ** 2, 1310 * 1024 ** 2, 7.0, 41.0, 18.52, "550.120"))
        self.assertIsNone(cards[1]["powerWatts"])  # [N/A]
        apps = gpu.parse_nvidia_apps(fixture("nvidia-smi-apps.csv"))
        self.assertEqual(apps, [{"pid": 4711, "name": "/usr/bin/ollama", "vramBytes": 5120 * 1024 ** 2},
                                {"pid": 5120, "name": "python3", "vramBytes": None}])
        self.assertEqual(gpu.nvidia(recorded({})), ([], "nvidia-smi isn't installed (no NVIDIA driver)."))
        failed = gpu.nvidia(recorded({tuple(gpu.NVIDIA_QUERY): (9, "", "NVIDIA-SMI has failed because it couldn't communicate")}))
        self.assertEqual(failed[0], [])
        self.assertIn("couldn't communicate", failed[1])

    def test_drm_cards(self):
        cards = {card["card"]: card for card in gpu.drm(self.root)}
        self.assertEqual(sorted(cards), ["card0", "card1"])  # connectors like card0-eDP-1 aren't cards
        amd = cards["card1"]
        self.assertEqual((amd["vendor"], amd["driver"], amd["pciId"], amd["vramTotalBytes"], amd["vramFreeBytes"], amd["busyPercent"]),
                         ("amd", "amdgpu", "0x1002:0x73bf", 16 * 1024 ** 3, 14 * 1024 ** 3, 12))
        intel = cards["card0"]
        self.assertIsNone(intel["vramTotalBytes"])
        self.assertIn("share system memory", intel["vramReason"])

    def test_systemd_analyze(self):
        full = systemd.parse_analyze_time(fixture("systemd-analyze-time.txt"))
        self.assertEqual(full, {"firmwareSeconds": 7.162, "loaderSeconds": 3.024, "kernelSeconds": 2.461, "initrdSeconds": 4.981,
                                "userspaceSeconds": 62.123, "totalSeconds": 79.751, "target": "graphical.target",
                                "targetReachedSeconds": 61.998})
        vm = systemd.parse_analyze_time(fixture("systemd-analyze-time-vm.txt"))
        self.assertEqual((vm["firmwareSeconds"], vm["loaderSeconds"], vm["initrdSeconds"], vm["totalSeconds"]),
                         (None, None, 0.856, 11.966))
        self.assertIsNone(systemd.parse_analyze_time(fixture("systemd-analyze-not-finished.txt")))
        self.assertEqual(systemd.parse_duration("1h 2min 3.5s"), 3723.5)
        self.assertEqual(systemd.parse_duration("12us"), 0.000012)
        self.assertIsNone(systemd.parse_duration("soon"))

    def test_boot_in_the_summary(self):
        tools = dict(TOOLS)
        tools[tuple(systemd.ANALYZE_TIME)] = (0, fixture("systemd-analyze-time-vm.txt"), "")
        summary = system_state.summary(self.root, run=recorded(tools), sleep=self.tick)
        boot = summary["boot"]
        self.assertEqual((boot["bootId"], boot["lastBoot"], boot["kernelSeconds"], boot["target"]),
                         ("3f1c0b7e-5a2d-4e8f-9b61-2d7c4a9e0f13", 1795900000, 1.234, "multi-user.target"))
        self.assertIsNone(boot["firmwareSeconds"])
        self.assertIn("EFI", summary["reasons"]["boot.firmwareSeconds"])
        self.assertIn("boot.loaderSeconds", summary["reasons"])
        not_done = dict(TOOLS)
        not_done[tuple(systemd.ANALYZE_TIME)] = (1, "", fixture("systemd-analyze-not-finished.txt"))
        waiting = system_state.summary(self.root, run=recorded(not_done), sleep=lambda _s: None)
        self.assertIsNone(waiting["boot"]["totalSeconds"])
        self.assertIn("hasn't finished", waiting["reasons"]["boot.times"])
        missing = system_state.summary(self.root, run=recorded({}), sleep=lambda _s: None)
        self.assertIn("systemd-analyze isn't installed", missing["reasons"]["boot.times"])
        self.assertIn("systemctl isn't installed", missing["reasons"]["failedServices"])
        self.assertIsNone(missing["failedServices"])

    def test_gpus_in_the_summary(self):
        tools = dict(TOOLS)
        tools[tuple(gpu.NVIDIA_QUERY)] = (0, fixture("nvidia-smi-gpus.csv"), "")
        summary = system_state.summary(self.root, run=recorded(tools), sleep=lambda _s: None)
        self.assertEqual([card["vendor"] for card in summary["gpus"]], ["nvidia", "nvidia", "intel", "amd"])
        self.assertIn("share system memory", summary["reasons"]["gpus.2.vram"])
        self.assertNotIn("gpus", summary["reasons"])
        no_tools = system_state.summary(self.root, run=recorded({}), sleep=lambda _s: None)
        self.assertEqual([card["vendor"] for card in no_tools["gpus"]], ["intel", "amd"])

    def test_nvidia_smi_failure_keeps_the_card_with_the_reason(self):
        # nvidia-smi is installed but broken (driver/library mismatch): the NVIDIA card in DRM stays listed.
        fakeroot.write(self.root, "/sys/class/drm/card2/device/vendor", "0x10de\n")
        fakeroot.write(self.root, "/sys/class/drm/card2/device/device", "0x2786\n")
        mismatch = {tuple(gpu.NVIDIA_QUERY): (18, "", "Failed to initialize NVML: Driver/library version mismatch")}
        cards, notes = gpu.gpus(self.root, recorded(mismatch))
        nvidia = [card for card in cards if card["vendor"] == "nvidia"]
        self.assertEqual(len(nvidia), 1)
        self.assertIsNone(nvidia[0]["vramTotalBytes"])
        self.assertIn("version mismatch", nvidia[0]["vramReason"])
        self.assertTrue(any("version mismatch" in note for note in notes))
        summary = system_state.summary(self.root, run=recorded({**TOOLS, **mismatch}), sleep=lambda _s: None)
        index = next(i for i, card in enumerate(summary["gpus"]) if card["vendor"] == "nvidia")
        self.assertIn("version mismatch", summary["reasons"][f"gpus.{index}.vram"])
        # When nvidia-smi does report the cards, the DRM entry isn't listed twice.
        working = {tuple(gpu.NVIDIA_QUERY): (0, fixture("nvidia-smi-gpus.csv"), "")}
        cards, notes = gpu.gpus(self.root, recorded(working))
        self.assertEqual([card["source"] for card in cards if card["vendor"] == "nvidia"], ["nvidia-smi", "nvidia-smi"])
        self.assertEqual(notes, [])

    def test_summary_has_one_time_budget_and_lists_its_commands(self):
        now = [100.0]
        tools = {**TOOLS, tuple(gpu.NVIDIA_QUERY): (0, fixture("nvidia-smi-gpus.csv"), "")}

        def slow(argv):  # every tool takes 3 s
            now[0] += 3.0
            return tools.get(tuple(argv))
        summary = system_state.summary(self.root, run=slow, sleep=lambda _s: None, budget=4.0, clock=lambda: now[0])
        ran = [(command["argv"][0], command.get("skipped")) for command in summary["commands"]]
        self.assertEqual(ran, [("nvidia-smi", None), ("systemd-analyze", None), ("systemctl", "deadline")])
        self.assertIsNone(summary["failedServices"])
        self.assertIn("wasn't measured in time", summary["reasons"]["failedServices"])
        self.assertIsNone(summary["apps"])
        self.assertIn("wasn't measured in time", summary["reasons"]["apps"])
        self.assertEqual(summary["boot"]["totalSeconds"], 79.751)
        quick = system_state.summary(self.root, run=recorded(TOOLS), sleep=self.tick)
        self.assertEqual([c["argv"][0] for c in quick["commands"]], ["nvidia-smi", "systemd-analyze", "systemctl"])
        self.assertEqual(quick["commands"][0]["skipped"], "not installed")
        self.assertIsNotNone(quick["apps"])

    def test_boot_times_are_kept_per_boot(self):
        cache = {}
        first = system_state.summary(self.root, run=recorded(TOOLS), sleep=lambda _s: None, boot_cache=cache)
        self.assertEqual(first["boot"]["totalSeconds"], 79.751)
        again = system_state.summary(self.root, run=recorded({}), sleep=lambda _s: None, boot_cache=cache)
        self.assertEqual(again["boot"]["totalSeconds"], 79.751)
        self.assertNotIn("systemd-analyze", [c["argv"][0] for c in again["commands"]])

    def test_run_tool_uses_the_scrubbed_runner(self):
        from hannah_os import syscmd
        recorder = syscmd.Recorder({("nvidia-smi",): (0, "ok\n", "")})
        old = syscmd.set_runner(recorder)
        try:
            with unittest.mock.patch("shutil.which", lambda tool, path=None: f"/usr/bin/{tool}" if path == syscmd.SAFE_PATH else None):
                self.assertEqual(gpu.run_tool(["nvidia-smi"], timeout=1.0), (0, "ok\n", ""))
                self.assertEqual(recorder.calls, [["nvidia-smi"]])
            with unittest.mock.patch("shutil.which", lambda tool, path=None: None):
                self.assertIsNone(gpu.run_tool(["nvidia-smi"]))
        finally:
            syscmd.set_runner(old)

    def test_cgroup_paths_name_the_app(self):
        def app(name):
            return procfs.app_from_cgroup(procfs.parse_cgroup(fixture(name)))
        self.assertEqual(app("proc_cgroup_flatpak_firefox.txt"),
                         {"kind": "app", "appId": "org.mozilla.firefox", "launcher": "flatpak",
                          "unit": "app-flatpak-org.mozilla.firefox-4040.scope"})
        self.assertEqual((app("proc_cgroup_gnome_nautilus.txt")["appId"], app("proc_cgroup_gnome_nautilus.txt")["launcher"]),
                         ("org.gnome.Nautilus", "gnome"))
        terminal = app("proc_cgroup_terminal_shell.txt")  # a shell inside GNOME Terminal belongs to the terminal
        self.assertEqual((terminal["appId"], terminal["launcher"], terminal["unit"]), ("org.gnome.Terminal", None, "app-org.gnome.Terminal.slice"))
        self.assertEqual(app("proc_cgroup_escaped.txt")["appId"], "my-weird-app")
        self.assertEqual(app("proc_cgroup_v1.txt")["appId"], "firefox")
        self.assertEqual(app("proc_cgroup_system.txt")["kind"], "system")
        self.assertEqual(app("proc_cgroup_session.txt")["kind"], "session")
        self.assertEqual(procfs.app_from_cgroup(None)["kind"], "unattributed")
        self.assertEqual(procfs.app_from_cgroup("/user.slice/user-1000.slice/user@1000.service/app.slice/"
                                                "app-dbus\\x2d:1.2\\x2dorg.gnome.Nautilus.slice/dbus-:1.2-org.gnome.Nautilus@0.service")["appId"],
                         "org.gnome.Nautilus")
        self.assertEqual(procfs.app_from_cgroup("/user.slice/user-1000.slice/user@1000.service/app.slice/"
                                                "snap.firefox.firefox-0f1e2d3c.scope")["appId"], "firefox")

    def test_per_app_usage_groups_processes(self):
        usage = procfs.app_usage(self.root, sleep=self.tick)
        self.assertTrue(usage["cpuMeasured"])
        apps = {row["appId"]: row for row in usage["apps"]}
        self.assertEqual(sorted(apps), ["my-weird-app", "org.mozilla.firefox"])
        firefox = apps["org.mozilla.firefox"]
        # 25 of 100 machine jiffies on 4 CPUs: 100% of one CPU.
        self.assertEqual((firefox["launcher"], firefox["processCount"], firefox["cpuPercent"], firefox["pids"]),
                         ("flatpak", 1, 100.0, [3112]))
        self.assertEqual(firefox["rssBytes"], 120000 * procfs.PAGE_SIZE)
        self.assertEqual(apps["my-weird-app"]["cpuPercent"], 40.0)
        self.assertEqual(usage["apps"][0]["appId"], "org.mozilla.firefox")  # busiest first
        self.assertEqual(usage["other"]["system"]["processCount"], 2)  # init.scope and NetworkManager
        self.assertEqual(usage["other"]["unattributed"]["processCount"], 1)  # the zombie without a cgroup file
        self.assertIsNone(usage["reason"])
        self.assertIn("counted more than once", usage["memoryNote"])
        still = procfs.app_usage(self.root, sleep=lambda _s: None)
        self.assertFalse(still["cpuMeasured"])
        self.assertIsNone(still["apps"][0]["cpuPercent"])
        self.assertIn("couldn't be measured", still["reason"])
        with tempfile.TemporaryDirectory() as empty:
            self.assertIsNone(procfs.app_usage(empty, sleep=lambda _s: None))

    def test_apps_in_the_summary(self):
        summary = system_state.summary(self.root, run=recorded(TOOLS), sleep=self.tick)
        self.assertEqual([row["appId"] for row in summary["apps"]["apps"]], ["org.mozilla.firefox", "my-weird-app"])
        self.assertNotIn("apps.detail", summary["reasons"])


if __name__ == "__main__":
    unittest.main()
