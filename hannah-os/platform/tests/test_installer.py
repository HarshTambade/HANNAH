import contextlib
import io
import json
import unittest

from _util import fixture

from hannah_os import installer, syscmd

LSBLK = tuple(installer.LSBLK)
EDITION = {"edition": "desktop", "image_based": False, "version": "26.04.1", "source": "/etc/hannah/edition.json"}
PARTS = json.dumps({"blockdevices": [{"name": "nvme0n1", "path": "/dev/nvme0n1", "children": [
    {"name": "nvme0n1p1", "path": "/dev/nvme0n1p1", "parttype": "c12a7328-f81f-11d2-ba4b-00a0c93ec93b", "partlabel": "hannah-esp", "fstype": "vfat"},
    {"name": "nvme0n1p2", "path": "/dev/nvme0n1p2", "parttype": "4f68bce3-e8cd-4db1-96e7-fbcaf984b709", "partlabel": "hannah-os_26.04.1", "fstype": "ext4"},
    {"name": "nvme0n1p3", "path": "/dev/nvme0n1p3", "parttype": "4f68bce3-e8cd-4db1-96e7-fbcaf984b709", "partlabel": "_empty", "fstype": None},
    {"name": "nvme0n1p4", "path": "/dev/nvme0n1p4", "parttype": "4d21b016-b534-45c2-a9fb-5c16e091fd2d", "partlabel": "hannah-var", "fstype": "ext4"}]}]})


def recorder(extra=None):
    responses = {LSBLK: (0, fixture("lsblk.json")), ("lsblk", "--json", "-o", installer.PART_COLUMNS): (0, PARTS)}
    responses.update(extra or {})
    return syscmd.Recorder(responses)


class AssessTest(unittest.TestCase):
    def setUp(self):
        self.rows = {r["path"]: r for r in installer.assess(json.loads(fixture("lsblk.json"))["blockdevices"])}

    def test_only_the_empty_big_disk_qualifies(self):
        self.assertEqual([p for p, r in self.rows.items() if r["ok"]], ["/dev/nvme0n1"])
        self.assertEqual(self.rows["/dev/nvme0n1"]["model"], "Samsung SSD 980 PRO 500GB")

    def test_refusals(self):
        def reasons(path):
            return " ".join(self.rows[path]["refusals"])
        self.assertIn("running from", reasons("/dev/sda"))             # the live USB: /efi and /usr mounted from it
        self.assertIn("mounted partitions", reasons("/dev/nvme1n1"))
        self.assertIn("32 GB", reasons("/dev/sdb"))
        self.assertIn("read-only", reasons("/dev/sdc"))
        self.assertIn("not a disk", reasons("/dev/loop0"))
        self.assertIn("not a disk", reasons("/dev/sr0"))
        self.assertIn("not a disk", reasons("/dev/zram0"))
        self.assertEqual(installer.boot_device(json.loads(fixture("lsblk.json"))["blockdevices"]), "/dev/sda")

    def test_image_source_disk_is_refused(self):
        rows = {r["path"]: r for r in installer.assess(json.loads(fixture("lsblk.json"))["blockdevices"], copy_from="/dev/nvme0n1p1")}
        self.assertIn("holds the image", " ".join(rows["/dev/nvme0n1"]["refusals"]))


class InstallTest(unittest.TestCase):
    def test_argv_sequence(self):
        rec = recorder()
        report = installer.install("/dev/nvme0n1", "/dev/nvme0n1", rec, live_edition=EDITION, now=1764400000, exists=lambda p: True)
        self.assertEqual(rec.calls, [
            list(LSBLK),
            ["systemd-repart", "--dry-run=no", "--empty=force", "--copy-from=/run/hannah-live.raw", "--definitions=/usr/lib/repart.d", "/dev/nvme0n1"],
            ["udevadm", "settle", "--timeout=30"],
            ["lsblk", "--json", "-o", installer.PART_COLUMNS, "/dev/nvme0n1"],
            ["mkdir", "-p", "/run/hannah-installer/esp", "/run/hannah-installer/var"],
            ["mount", "/dev/nvme0n1p1", "/run/hannah-installer/esp"],
            ["bootctl", "install", "--esp-path=/run/hannah-installer/esp"],
            ["umount", "/run/hannah-installer/esp"],
            ["mount", "/dev/nvme0n1p4", "/run/hannah-installer/var"],
            ["umount", "/run/hannah-installer/var"],
            ["sync"],
        ])
        path = "/run/hannah-installer/var/lib/hannah/etc-overlay/upper/hannah/edition.json"
        content, mode = rec.files[path]
        written = json.loads(content)
        self.assertEqual(written, {"edition": "desktop", "image_based": True, "version": "26.04.1", "installed_at": 1764400000,
                                   "installed_to": "/dev/nvme0n1"})
        self.assertEqual(mode, 0o644)
        self.assertTrue(report["done"])

    def test_boot_device_is_the_source_without_a_live_raw(self):
        rec = recorder()
        report = installer.install("/dev/nvme0n1", "/dev/nvme0n1", rec, live_edition=EDITION, exists=lambda p: False)
        self.assertEqual(report["copiedFrom"], "/dev/sda")
        self.assertIn("--copy-from=/dev/sda", rec.calls[1])

    def test_refusals_run_nothing_destructive(self):
        cases = [("/dev/sda", "/dev/sda", "running from"), ("/dev/nvme1n1", "/dev/nvme1n1", "mounted"), ("/dev/sdb", "/dev/sdb", "32 GB"),
                 ("/dev/sdc", "/dev/sdc", "read-only"), ("/dev/loop0", "/dev/loop0", "not a disk"),
                 ("/dev/nvme0n1", "/dev/nvme1n1", "repeat its path"), ("/dev/nvme0n1", "nvme0n1", "repeat its path"),
                 ("/dev/nvme0n1", "", "repeat its path"), ("/dev/nvme9n1", "/dev/nvme9n1", "isn't a disk")]
        for disk, confirm, message in cases:
            rec = recorder()
            with self.assertRaises(installer.InstallError) as caught:
                installer.install(disk, confirm, rec, live_edition=EDITION, exists=lambda p: True)
            self.assertIn(message, str(caught.exception), disk)
            self.assertTrue(all(call == list(LSBLK) for call in rec.calls), rec.calls)

    def test_failed_step_stops_and_unmounts(self):
        rec = recorder({("bootctl", "install"): (1, "", "Failed to install systemd-boot")})
        with self.assertRaises(installer.InstallError) as caught:
            installer.install("/dev/nvme0n1", "/dev/nvme0n1", rec, live_edition=EDITION, exists=lambda p: True)
        self.assertIn("Install systemd-boot failed", str(caught.exception))
        self.assertEqual(rec.calls[-1], ["umount", "/run/hannah-installer/esp"])
        self.assertEqual(rec.files, {})

    def test_plan_mode_runs_only_lsblk(self):
        rec = recorder()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = installer.main(["--disk", "/dev/nvme0n1", "--confirm-erase", "/dev/nvme0n1", "--plan", "--copy-from", "/run/hannah-live.raw"], runner=rec)
        self.assertEqual(code, 0)
        self.assertEqual(rec.calls, [list(LSBLK)])                     # the real runner only listed disks
        text = out.getvalue()
        self.assertIn("Plan for /dev/nvme0n1", text)
        self.assertIn("systemd-repart --dry-run=no --empty=force --copy-from=/run/hannah-live.raw", text)
        self.assertIn("bootctl install", text)

    def test_cli_refuses_mismatched_confirmation(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = installer.main(["--disk", "/dev/nvme0n1", "--confirm-erase", "/dev/sda", "--plan"], runner=recorder())
        self.assertEqual(code, 1)
        self.assertIn("repeat its path exactly", err.getvalue())

    def test_list(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(installer.main(["--list", "--json"], runner=recorder()), 0)
        disks = json.loads(out.getvalue())["disks"]
        self.assertEqual([d["path"] for d in disks if d["ok"]], ["/dev/nvme0n1"])


if __name__ == "__main__":
    unittest.main()
