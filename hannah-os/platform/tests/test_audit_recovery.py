"""The audit log after a power loss mid-write, and after damage in the middle."""
import glob
import hashlib
import os
import tempfile
import unittest

from hannah_os import broker as broker_module
from hannah_os.audit import AuditLog
from hannah_os.catalog import security


class AuditRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "audit", "broker.jsonl")
        log = AuditLog(self.path)
        for n in range(3):
            log.append("run", uid=1000, n=n)

    def tearDown(self):
        self.tmp.cleanup()

    def read(self, path=None):
        with open(path or self.path, "rb") as handle:
            return handle.read()

    def tear(self, fragment: bytes):
        with open(self.path, "ab") as handle:
            handle.write(fragment)

    def quarantined(self):
        return glob.glob(self.path + ".torn-*")

    def test_torn_tail_is_moved_aside_and_the_chain_records_it(self):
        clean = self.read()
        torn = b'{"event": "run", "hash": "ab'
        self.tear(torn)
        log = AuditLog(self.path)
        [quarantine] = self.quarantined()
        self.assertEqual(self.read(quarantine), torn)
        self.assertEqual(os.stat(quarantine).st_mode & 0o777, 0o600)
        self.assertTrue(self.read().startswith(clean))
        self.assertEqual(log.verify(), {"ok": True, "checked": 4})
        record = list(log.records())[-1]
        self.assertEqual(record["event"], "audit.recovered")
        self.assertEqual((record["seq"], record["torn_bytes"], record["torn_sha256"], record["quarantine"]),
                         (4, len(torn), hashlib.sha256(torn).hexdigest(), os.path.basename(quarantine)))
        self.assertEqual(log.recovered, record)
        self.assertEqual(log.append("run")["seq"], 5)
        self.assertEqual(AuditLog(self.path).verify(), {"ok": True, "checked": 5})
        self.assertIsNone(AuditLog(self.path).recovered)                      # nothing more to recover

    def test_unreadable_last_line_with_newline_is_recovered_too(self):
        self.tear(b"\x00\x00garbage\n")
        log = AuditLog(self.path)
        self.assertEqual(self.read(self.quarantined()[0]), b"\x00\x00garbage\n")
        self.assertTrue(log.verify()["ok"])

    def test_a_complete_record_missing_only_its_newline_is_kept(self):
        data = self.read()
        with open(self.path, "wb") as handle:
            handle.write(data[:-1])
        log = AuditLog(self.path)
        self.assertEqual(self.quarantined(), [])
        self.assertEqual(log.verify(), {"ok": True, "checked": 4})
        self.assertEqual([r["seq"] for r in log.records()], [1, 2, 3, 4])

    def test_readers_never_cut_the_log(self):
        self.tear(b'{"half')
        before = self.read()
        self.assertFalse(AuditLog(self.path, recover=False).verify()["ok"])
        self.assertTrue(security.broker_audit(0, False, path=self.path)["available"])
        self.assertEqual(self.read(), before)
        self.assertEqual(self.quarantined(), [])

    def test_middle_corruption_is_kept_and_reported_but_the_broker_starts(self):
        lines = self.read().split(b"\n")
        lines[1] = b'{"seq": 2, "broken'
        damaged = b"\n".join(lines)
        with open(self.path, "wb") as handle:
            handle.write(damaged)
        log = AuditLog(self.path)                                            # opening doesn't raise
        self.assertEqual(self.quarantined(), [])                             # only a last line is ever moved
        self.assertEqual(self.read(), damaged)                               # and nothing in the middle is dropped
        result = log.verify()
        self.assertEqual((result["ok"], result["line"], result["brokenAt"], result["damagedLines"]), (False, 2, 2, [2]))
        self.assertEqual(log.append("run")["seq"], 4)                        # carries on after the last readable record
        self.assertFalse(log.verify()["ok"])
        self.assertTrue(self.read().startswith(damaged))

        broker = broker_module.Broker(audit=log)
        with self.assertLogs("hannah_os.broker", level="CRITICAL") as logs:
            self.assertFalse(broker.check_audit_log()["ok"])
        self.assertIn("TAMPERED", "\n".join(logs.output))

    def test_broker_journals_the_recovery(self):
        self.tear(b'{"torn')
        broker = broker_module.Broker(audit=AuditLog(self.path))
        with self.assertLogs("hannah_os.broker", level="INFO") as logs:
            self.assertTrue(broker.check_audit_log()["ok"])
        text = "\n".join(logs.output)
        self.assertIn("audit.recovered", text)
        self.assertNotIn("CRITICAL", text)


if __name__ == "__main__":
    unittest.main()
