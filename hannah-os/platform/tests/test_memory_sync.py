"""Memory storage modes, against a fake HANNAH server that speaks server/cloud-sync.js's /api/sync/memory.

The AES-256-GCM tests need the cryptography package (python3-cryptography) and are skipped without it. The sync
protocol and merge tests run everywhere: where cryptography is missing they use a test-only stand-in cipher.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from fakes import Env
from hannah_os import rpc
from hannah_os.intelligence import config as configuration
from hannah_os.intelligence.redact import Redactor
from hannah_os.intelligence.server import handlers
from hannah_os.memory import Memory
from hannah_os import memory_sync
from hannah_os.memory_sync import MemoryStorage, SyncError

SYNC_ID = re.compile(r"[A-Za-z0-9_-]{16,128}")


class FakeSyncServer:
    """POST/GET /api/sync/memory exactly as server/cloud-sync.js answers them (blobs stored verbatim)."""

    def __init__(self, token="acct-key"):
        self.store, self.requests, self.token = {}, [], token
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _authorized(self):
                return self.headers.get("Authorization") == f"Bearer {owner.token}"

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                owner.requests.append(("GET", parsed.path, dict(self.headers), None))
                if parsed.path != "/api/sync/memory":
                    return self._send(404, {"error": "Not found."})
                if not self._authorized():
                    return self._send(401, {"error": "Sign in."})
                sync_id = (urllib.parse.parse_qs(parsed.query).get("syncId") or [""])[0]
                if not SYNC_ID.fullmatch(sync_id):
                    return self._send(400, {"error": "A valid syncId is required."})
                record = owner.store.get(sync_id)
                if not record:
                    return self._send(404, {"error": "No synced memory found."})
                return self._send(200, {"ok": True, **record})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                owner.requests.append(("POST", self.path, dict(self.headers), raw))
                if not self._authorized():
                    return self._send(401, {"error": "Sign in."})
                body = json.loads(raw or b"{}")
                if not SYNC_ID.fullmatch(body.get("syncId", "")) or not isinstance(body.get("blob"), str) or not body["blob"]:
                    return self._send(400, {"error": "bad"})
                version = int(body.get("version") or 0)
                existing = owner.store.get(body["syncId"])
                if existing and version > 0 and version <= existing["version"]:
                    return self._send(409, {"error": "Stale sync version.", "version": existing["version"]})
                record = {"blob": body["blob"], "version": version or ((existing or {}).get("version", 0) + 1), "updatedAt": "now"}
                owner.store[body["syncId"]] = record
                return self._send(200, {"ok": True, "version": record["version"], "updatedAt": "now"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:  # the crypto tests are skipped; the protocol tests use the stand-in below
    AESGCM = None

needs_cryptography = unittest.skipUnless(AESGCM, "the cryptography package isn't installed here (python3-cryptography)")


class StandInAESGCM:
    """TEST DOUBLE ONLY, never shipped: AESGCM's interface (keyed, authenticated) so the sync protocol and merge
    logic run on machines without the cryptography package. Production code only ever uses cryptography's AESGCM."""

    def __init__(self, key):
        self.key = key

    def _pad(self, iv, n):
        out = b""
        while len(out) < n:
            out += hashlib.sha256(self.key + iv + len(out).to_bytes(4, "big")).digest()
        return out[:n]

    def encrypt(self, iv, data, aad):
        ct = bytes(a ^ b for a, b in zip(data, self._pad(iv, len(data))))
        return ct + hmac.new(self.key, iv + ct, hashlib.sha256).digest()[:16]

    def decrypt(self, iv, data, aad):
        ct, tag = data[:-16], data[-16:]
        if not hmac.compare_digest(tag, hmac.new(self.key, iv + ct, hashlib.sha256).digest()[:16]):
            raise ValueError("InvalidTag")
        return bytes(a ^ b for a, b in zip(ct, self._pad(iv, len(ct))))


CIPHER = AESGCM or StandInAESGCM

# The client's encryptForSync (client/src/services/SyncService.ts), run once in Node's WebCrypto with a fixed salt
# (bytes 1..16) and IV (bytes 0xa0..0xab): the envelope every HANNAH client reads and writes.
VECTOR_PASSPHRASE = "correct horse battery staple"
VECTOR_KEY_HEX = "5c837843e743497215de10d525da4ebd495bde7152dc65d2fa0ef034c36c762b"
VECTOR_VALUE = {"version": 1, "memories": [{"uid": "0123456789abcdef0123456789abcdef", "workspace": "default", "kind": "preference",
                                            "text": "I prefer dark mode", "source": "user", "created": 1700000000, "meta": {}}],
                "forgotten": {}}
VECTOR = {"v": 1, "alg": "AES-256-GCM", "kdf": "PBKDF2-SHA-256", "iterations": 310000, "salt": "AQIDBAUGBwgJCgsMDQ4PEA==",
          "iv": "oKGio6Slpqeoqaqr",
          "ciphertext": "xEXSw2vl3opesMhJ+ORT4zhFX45bmfoEVAgfHb0H6RcfcW+gck0+D65EnIhMh0k2u8qw4bqJnXMgIel1+yPrKwH2YM6s4evnqt2UVo0HWu"
                        "ukD1vKwuBrimk1E1Ls9IdKTORwZYw0K8rIxXDn5OxjAHhd3QXLNK+vx0h/nw86tjYZrbeHy7ppla4g3Vbkz8VLqb+yOJWhQIi3fTiW"
                        "qlDIJDRopzkUGSl5r9vJ5fC4fFuiorjUD2IMENBKRxcEBiIQcOAPCXFZfqo33aqoM7YHPAbpYDtAENHMhQ=="}
CLIENT_FIELDS = {"v", "alg", "kdf", "iterations", "salt", "iv", "ciphertext"}   # SyncService.ts EncryptedEnvelope


class Device:
    def __init__(self, tmp, name, storage, server=None, key_path=None, **extra):
        self.memory = Memory(os.path.join(tmp, name, "mem.sqlite"))
        section = {"storage": storage, "autoSync": False, **extra}
        if server is not None:
            section["server"] = {"endpoint": server.url, "token": server.token}
        self.config = {"memory": section}
        redactor = Redactor(usernames=["alice"], hostnames=["alice-laptop"], homes=["/home/alice"])
        self.storage = MemoryStorage(self.memory, self.config, redactor, key_path=key_path or os.path.join(tmp, name, "sync.key"),
                                     cipher=CIPHER)


class ClientEnvelopeTest(unittest.TestCase):
    def test_key_derivation_and_field_names_match_the_client(self):
        salt = base64.b64decode(VECTOR["salt"])
        self.assertEqual(memory_sync.derive_key(VECTOR_PASSPHRASE, salt, VECTOR["iterations"]).hex(), VECTOR_KEY_HEX)
        envelope = memory_sync.encrypt(VECTOR_PASSPHRASE, VECTOR_VALUE, cipher=CIPHER, salt=salt, iv=base64.b64decode(VECTOR["iv"]))
        self.assertEqual(set(envelope), CLIENT_FIELDS)
        same = ("v", "alg", "kdf", "iterations", "salt", "iv")
        self.assertEqual({k: envelope[k] for k in same}, {k: VECTOR[k] for k in same})

    @needs_cryptography
    def test_decrypts_the_clients_envelope_and_produces_the_same_bytes(self):
        self.assertEqual(memory_sync.decrypt(VECTOR_PASSPHRASE, VECTOR), VECTOR_VALUE)
        again = memory_sync.encrypt(VECTOR_PASSPHRASE, VECTOR_VALUE, salt=base64.b64decode(VECTOR["salt"]),
                                    iv=base64.b64decode(VECTOR["iv"]))
        self.assertEqual(again, VECTOR)                                 # byte for byte what the client makes

    @needs_cryptography
    def test_round_trip_wrong_passphrase_and_tampering(self):
        envelope = memory_sync.encrypt("a long passphrase", {"text": "I prefer dark mode"})
        self.assertNotIn("dark", json.dumps(envelope))
        self.assertEqual(memory_sync.decrypt("a long passphrase", envelope), {"text": "I prefer dark mode"})
        self.assertNotEqual(memory_sync.encrypt("a long passphrase", 1)["iv"], memory_sync.encrypt("a long passphrase", 1)["iv"])
        with self.assertRaises(SyncError):
            memory_sync.decrypt("another passphrase", envelope)
        raw = bytearray(base64.b64decode(envelope["ciphertext"]))
        raw[0] ^= 1
        with self.assertRaises(SyncError):
            memory_sync.decrypt("a long passphrase", dict(envelope, ciphertext=base64.b64encode(bytes(raw)).decode()))
        with self.assertRaises(SyncError):
            memory_sync.decrypt(VECTOR_PASSPHRASE, dict(VECTOR, iv=base64.b64encode(b"\xa0" * 12).decode()))

    def test_envelopes_that_arent_ours_or_are_weakened_are_refused(self):
        for bad in ("plain text", {"v": 2}, dict(VECTOR, alg="HS256"), dict(VECTOR, kdf="MD5"),
                    dict(VECTOR, iterations=1000), dict(VECTOR, iv="AAAA"), dict(VECTOR, ciphertext="%%%")):
            with self.assertRaises(SyncError):
                memory_sync.decrypt(VECTOR_PASSPHRASE, bad, cipher=CIPHER)
        with self.assertRaises(SyncError):
            memory_sync.encrypt("short", {}, cipher=CIPHER)

    def test_without_the_cryptography_package_cloud_is_refused_and_local_private_work(self):
        tmp = tempfile.mkdtemp()
        server = FakeSyncServer()
        try:
            with mock.patch.dict(sys.modules, {"cryptography": None, "cryptography.hazmat.primitives.ciphers.aead": None}):
                with self.assertRaises(SyncError) as caught:
                    memory_sync.encrypt("a long passphrase", {})
                self.assertIn("install python3-cryptography", str(caught.exception))
                for mode in ("cloud", "hybrid"):
                    device = Device(tmp, mode, mode, server)
                    device.memory.remember("I prefer dark mode", "preference")
                    device.storage._cipher = None                       # the real lookup, which fails
                    with self.assertRaises(SyncError) as caught:
                        device.storage.sync()
                    self.assertIn("install python3-cryptography", str(caught.exception))
                    self.assertIn("install python3-cryptography", device.storage.status()["problem"])
                    self.assertFalse(os.path.exists(device.storage.key_path))
                self.assertEqual(server.requests, [])                    # refused before anything was sent
                local = Device(tmp, "local", "local", server)
                local.memory.remember("I prefer dark mode", "preference")
                self.assertFalse(local.storage.sync()["synced"])
                private = Device(tmp, "private", "private", exportPath=os.path.join(tmp, "copy"))
                private.storage._cipher = None
                private.memory.remember("I prefer dark mode", "preference")
                self.assertTrue(private.storage.sync()["exported"].endswith("hannah-memory.json"))
        finally:
            server.close()
            shutil.rmtree(tmp)

    def test_the_passphrase_file_is_private_and_reused(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "k", "memory-sync.key")
            self.assertIsNone(memory_sync.load_passphrase(path, create=False))
            passphrase = memory_sync.load_passphrase(path)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(memory_sync.load_passphrase(path), passphrase)
            self.assertRegex(memory_sync.sync_id(passphrase), r"\Ahos-[0-9a-f]{40}\Z")
            with open(path, "w") as handle:
                handle.write("short\n")
            with self.assertRaises(SyncError):
                memory_sync.load_passphrase(path)
        finally:
            shutil.rmtree(tmp)


class StorageModesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.server = FakeSyncServer()

    def tearDown(self):
        self.server.close()
        shutil.rmtree(self.tmp)

    def test_local_never_touches_the_network_even_with_a_server_configured(self):
        device = Device(self.tmp, "a", "local", self.server, autoSync=True)
        device.memory.remember("I prefer dark mode", "preference")
        device.storage.changed()
        result = device.storage.sync()
        self.assertFalse(result["synced"])
        self.assertEqual(self.server.requests, [])
        self.assertFalse(os.path.exists(device.storage.key_path))

    def test_private_writes_the_chosen_folder_or_database(self):
        folder = os.path.join(self.tmp, "backup")
        device = Device(self.tmp, "a", "private", self.server, exportPath=folder, autoSync=True)
        device.memory.remember("I prefer dark mode", "preference")
        device.storage.changed()
        with open(os.path.join(folder, "hannah-memory.json")) as handle:
            self.assertEqual(json.load(handle)["memories"][0]["text"], "I prefer dark mode")
        self.assertEqual(os.stat(os.path.join(folder, "hannah-memory.json")).st_mode & 0o777, 0o600)
        target = os.path.join(self.tmp, "copy", "memory.sqlite")
        device.storage.config["exportPath"] = target
        self.assertEqual(device.storage.sync()["exported"], target)
        with sqlite3.connect(target) as db:
            self.assertEqual(db.execute("SELECT text FROM memories").fetchone()[0], "I prefer dark mode")
        self.assertEqual(self.server.requests, [])
        device.storage.config["exportPath"] = "relative/path"
        with self.assertRaises(SyncError):
            device.storage.sync()

    def test_cloud_sync_is_end_to_end_encrypted_and_merges_between_devices(self):
        key_path = os.path.join(self.tmp, "shared.key")   # the same key copied to a second device by its owner
        laptop = Device(self.tmp, "laptop", "cloud", self.server, key_path=key_path)
        desk = Device(self.tmp, "desk", "cloud", self.server, key_path=key_path)
        dark = laptop.memory.remember("I prefer dark mode", "preference")
        laptop.memory.remember("asked: check disk space -> done", "activity")
        first = laptop.storage.sync()
        self.assertEqual((first["synced"], first["pushed"]), (True, 2))
        stored = next(iter(self.server.store.values()))["blob"]
        self.assertNotIn("dark mode", stored)
        self.assertNotIn("disk space", stored)
        posted = [r for r in self.server.requests if r[0] == "POST"][0]
        self.assertNotIn(b"dark mode", posted[3])
        self.assertEqual(posted[2]["Authorization"], "Bearer acct-key")
        desk.memory.remember("The rover project uses ROS 2", "project")
        pulled = desk.storage.sync()
        self.assertEqual(pulled["pulled"], 2)
        self.assertEqual(sorted(m["text"] for m in desk.memory.list(None)),
                         ["I prefer dark mode", "The rover project uses ROS 2", "asked: check disk space -> done"])
        # Forgetting on one device forgets everywhere, and never comes back.
        laptop.storage.sync()
        laptop.memory.forget(dark["id"])
        laptop.storage.sync()
        desk.storage.sync()
        self.assertNotIn("I prefer dark mode", [m["text"] for m in desk.memory.list(None)])
        desk.storage.sync()
        laptop.storage.sync()
        self.assertNotIn("I prefer dark mode", [m["text"] for m in laptop.memory.list(None)])
        self.assertIn("The rover project uses ROS 2", [m["text"] for m in laptop.memory.list(None)])

    def test_hybrid_keeps_system_data_and_activity_on_this_computer(self):
        phone = Device(self.tmp, "a", "hybrid", self.server)
        phone.memory.remember("I prefer dark mode", "preference")
        phone.memory.remember("My files live in /home/alice/work", "project")
        phone.memory.remember("asked: reboot -> done", "activity")
        phone.memory.remember("The laptop has 16 GB RAM", "system")
        self.assertEqual(phone.storage.sync()["pushed"], 1)
        passphrase = memory_sync.load_passphrase(phone.storage.key_path)
        envelope = json.loads(next(iter(self.server.store.values()))["blob"])
        self.assertEqual(set(envelope), CLIENT_FIELDS)
        shared = memory_sync.decrypt(passphrase, envelope, cipher=CIPHER)
        self.assertEqual([m["text"] for m in shared["memories"]], ["I prefer dark mode"])

    def test_a_copy_made_with_another_key_is_never_overwritten(self):
        a = Device(self.tmp, "a", "cloud", self.server)
        a.memory.remember("I prefer dark mode", "preference")
        a.storage.sync()
        sync_id = next(iter(self.server.store))
        self.server.store[sync_id]["blob"] = json.dumps(memory_sync.encrypt("someone else's passphrase", {}, cipher=CIPHER))
        before = dict(self.server.store[sync_id])
        posts = len([r for r in self.server.requests if r[0] == "POST"])
        with self.assertRaises(SyncError) as caught:
            a.storage.sync()
        self.assertIn("doesn't open with this device's sync passphrase", str(caught.exception))
        self.assertEqual(self.server.store[sync_id], before)
        self.assertEqual(len([r for r in self.server.requests if r[0] == "POST"]), posts)
        self.assertFalse(a.storage.status()["last"]["ok"])

    def test_bad_server_settings_and_refusals(self):
        a = Device(self.tmp, "a", "cloud", None)
        with self.assertRaises(SyncError):
            a.storage.sync()                                   # no endpoint
        a.storage.config["server"] = {"endpoint": "http://example.com"}
        with self.assertRaises(SyncError) as caught:
            a.storage.sync()
        self.assertIn("https", str(caught.exception))
        a.storage.config["server"] = {"endpoint": self.server.url, "token": "wrong"}
        with self.assertRaises(SyncError) as caught:
            a.storage.sync()
        self.assertIn("token", str(caught.exception))
        a.storage.config["server"] = {"endpoint": "http://127.0.0.1:1", "token": "x"}
        with self.assertRaises(SyncError) as caught:
            a.storage.sync()
        self.assertIn("couldn't be reached", str(caught.exception))
        with self.assertRaises(SyncError):
            memory_sync.settings({"memory": {"storage": "everywhere"}})

    def test_a_conflicting_save_is_merged_again_not_lost(self):
        a = Device(self.tmp, "a", "cloud", self.server)
        a.memory.remember("I prefer dark mode", "preference")
        a.storage.sync()
        sync_id = next(iter(self.server.store))
        self.server.store[sync_id]["version"] = 10 ** 15          # another device saved "later"
        result = a.storage.sync()
        self.assertTrue(result["synced"])
        self.assertGreater(self.server.store[sync_id]["version"], 10 ** 15)

    def test_auto_sync_runs_in_the_background_for_cloud(self):
        a = Device(self.tmp, "a", "cloud", self.server)
        a.storage.config["autoSync"] = True
        a.memory.remember("I prefer dark mode", "preference")
        a.storage.changed()
        a.storage.thread.join(10)
        self.assertEqual(len(self.server.store), 1)

    def test_corrections_sync_and_forgotten_memories_never_come_back(self):
        key_path = os.path.join(self.tmp, "shared.key")
        laptop = Device(self.tmp, "laptop", "cloud", self.server, key_path=key_path)
        desk = Device(self.tmp, "desk", "cloud", self.server, key_path=key_path)
        due = laptop.memory.remember("The thesis is due in May", "task")
        gone = laptop.memory.remember("Rover demo on Friday", "task")
        laptop.storage.sync()
        desk.storage.sync()
        self.assertEqual(sorted(m["text"] for m in desk.memory.list()), ["Rover demo on Friday", "The thesis is due in May"])
        # Corrected on the laptop: the desk takes the correction, keeping the same uid.
        laptop.memory.update(due["id"], "The thesis is due in June")
        laptop.storage.sync()
        result = desk.storage.sync()
        self.assertEqual(result["updated"], 1)
        on_desk = {m["uid"]: m for m in desk.memory.list()}
        self.assertEqual(on_desk[due["uid"]]["text"], "The thesis is due in June")
        # A later correction on the desk wins back on the laptop.
        desk.memory.update(on_desk[due["uid"]]["id"], "The thesis is due in July")
        desk.storage.sync()
        laptop.storage.sync()
        self.assertEqual({m["uid"]: m["text"] for m in laptop.memory.list()}[due["uid"]], "The thesis is due in July")
        # Forgotten on the laptop while the desk corrects it: the correction never brings it back.
        laptop.memory.forget(gone["id"])
        desk_gone = {m["uid"]: m for m in desk.memory.list()}[gone["uid"]]
        desk.memory.update(desk_gone["id"], "Rover demo moved to Monday")
        laptop.storage.sync()
        desk.storage.sync()
        laptop.storage.sync()
        for device in (laptop, desk):
            self.assertNotIn(gone["uid"], [m["uid"] for m in device.memory.list()])
        # An old copy of a corrected memory doesn't undo the correction.
        stale = dict(laptop.memory.sync_state()["memories"][0], text="The thesis is due in May", updated=1.0)
        self.assertEqual(laptop.memory.apply_remote([stale], {})["updated"], 0)
        # A remote correction that carries a secret is skipped.
        bad = dict(laptop.memory.sync_state()["memories"][0], text="password=hunter22", updated=time.time() + 60)
        self.assertEqual(laptop.memory.apply_remote([bad], {})["skipped"], 1)
        self.assertEqual(laptop.memory.list()[0]["text"], "The thesis is due in July")

    def test_hybrid_shares_tasks_and_knowledge_but_not_personal_or_conversations(self):
        phone = Device(self.tmp, "a", "hybrid", self.server)
        phone.memory.remember("Draft the grant report", "task")
        phone.memory.remember("The Kalman filter fuses odometry and IMU", "knowledge")
        phone.memory.remember("My sister is called Asha", "personal")
        phone.memory.remember("We talked about the rover budget", "conversation")
        self.assertEqual(phone.storage.sync()["pushed"], 2)

    def test_the_server_token_can_come_from_the_keyring(self):
        from hannah_os.vault import Vault
        from _util import recording
        with recording({("secret-tool", "lookup"): (0, "acct-key\n")}) as recorder:
            device = Device(self.tmp, "a", "cloud", None)
            device.config["memory"]["server"] = {"endpoint": self.server.url, "token": {"keyring": "hannah-account"}}
            device.storage = MemoryStorage(device.memory, device.config, None, key_path=os.path.join(self.tmp, "k"),
                                           cipher=CIPHER, vault=Vault(recorder))
        device.memory.remember("I prefer dark mode", "preference")
        self.assertTrue(device.storage.sync()["synced"])
        self.assertEqual([r for r in self.server.requests if r[0] == "POST"][0][2]["Authorization"], "Bearer acct-key")
        with recording(tools=[]):   # secret-tool isn't installed
            device = Device(self.tmp, "b", "cloud", None)
            device.config["memory"]["server"] = {"endpoint": self.server.url, "token": {"keyring": "hannah-account"}}
            device.storage = MemoryStorage(device.memory, device.config, None, key_path=os.path.join(self.tmp, "k2"), cipher=CIPHER)
        requests = len(self.server.requests)
        with self.assertRaises(SyncError) as caught:
            device.storage.sync()
        self.assertIn("keyring", str(caught.exception))
        self.assertEqual(len(self.server.requests), requests)
        self.assertIn("keyring", device.storage.status()["problem"])


class ServiceAndConfigTest(unittest.TestCase):
    def test_memory_sync_method_and_config(self):
        server = FakeSyncServer()
        env = Env(config={"memory": {"storage": "cloud", "autoSync": False, "server": {"endpoint": server.url, "token": "acct-key"}}})
        try:
            env.intelligence.storage.key_path = os.path.join(env.tmp, "sync.key")
            env.intelligence.storage._cipher = CIPHER
            table = handlers(env.intelligence, env.memory)
            ctx = rpc.Context(peer=rpc.PeerCredentials(os.getuid(), os.getgid(), os.getpid()), server=None)
            table["memory.remember"](ctx, {"text": "I prefer dark mode", "kind": "preference"})
            result = table["memory.sync"](ctx, {})
            self.assertTrue(result["synced"])
            self.assertEqual(result["status"]["storage"], "cloud")
            hello = env.intelligence.hello()
            self.assertEqual(hello["memoryStorage"]["storage"], "cloud")
            self.assertEqual(hello["config"]["memory"]["server"]["token"], "(set)")
            self.assertNotIn("acct-key", json.dumps(hello))
        finally:
            env.close()
            server.close()
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "os.json")
            with open(path, "w") as handle:
                json.dump({"intelligence": {"memory": {"storage": "sideways"}}}, handle)
            with self.assertRaises(configuration.ConfigError):
                configuration.load(path, os.path.join(tmp, "none.json"))
            self.assertEqual(configuration.load(os.path.join(tmp, "none.json"), os.path.join(tmp, "none2.json"))["memory"]["storage"], "local")
        finally:
            shutil.rmtree(tmp)

    def test_old_databases_get_ids_and_forgetting_is_remembered(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "old.sqlite")
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE memories (id INTEGER PRIMARY KEY AUTOINCREMENT, workspace TEXT NOT NULL, kind TEXT NOT NULL,"
                           " text TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'user', created REAL NOT NULL, meta TEXT NOT NULL DEFAULT '{}')")
                db.execute("INSERT INTO memories (workspace, kind, text, created) VALUES ('default', 'preference', 'old one', 1)")
            memory = Memory(path)
            item = memory.list()[0]
            self.assertRegex(item["uid"], r"\A[0-9a-f]{32}\Z")
            memory.forget(item["id"])
            self.assertIn(item["uid"], memory.sync_state()["forgotten"])
            added = memory.apply_remote([{"uid": item["uid"], "text": "old one", "kind": "preference"},
                                         {"uid": "b" * 32, "text": "password=hunter22", "kind": "preference"},
                                         {"uid": "c" * 32, "text": "fine", "kind": "preference"}], {})
            self.assertEqual(added, {"added": 1, "removed": 0, "skipped": 1, "updated": 0})
            self.assertEqual([m["text"] for m in memory.list()], ["fine"])
            memory.close()
        finally:
            shutil.rmtree(tmp)

    def test_remote_times_far_in_the_future_are_not_trusted(self):
        tmp = tempfile.mkdtemp()
        try:
            memory = Memory(os.path.join(tmp, "m.sqlite"))
            item = memory.remember("The thesis is due in July", "project")
            now = time.time()
            # A peer with a broken or tampered clock can't pin its version over every later correction here.
            future = {"uid": item["uid"], "text": "The thesis is due in May", "kind": "project", "workspace": "default",
                      "created": item["created"], "updated": 1e18}
            self.assertEqual(memory.apply_remote([future], {}, now=now), {"added": 0, "removed": 0, "skipped": 1, "updated": 0})
            self.assertEqual(memory.list()[0]["text"], "The thesis is due in July")
            # Within the allowed skew a newer correction still wins.
            near = dict(future, updated=now + 3600)
            self.assertEqual(memory.apply_remote([near], {}, now=now)["updated"], 1)
            self.assertEqual(memory.list()[0]["text"], "The thesis is due in May")
            # A new memory stamped in the future is stored as made now, so a later local correction wins.
            fresh = {"uid": "d" * 32, "text": "Rover demo on Friday", "kind": "task", "workspace": "default",
                     "created": 1e18, "updated": 2e18}
            self.assertEqual(memory.apply_remote([fresh], {}, now=now)["added"], 1)
            stored = {m["uid"]: m for m in memory.list()}["d" * 32]
            self.assertLess(stored["created"], now + 3600)
            self.assertLess(stored["updated"], now + 3600)
            memory.close()
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
