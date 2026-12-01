"""Memory storage modes, against a fake HANNAH server that speaks server/cloud-sync.js's /api/sync/memory."""
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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


class Device:
    def __init__(self, tmp, name, storage, server=None, key_path=None, **extra):
        self.memory = Memory(os.path.join(tmp, name, "mem.sqlite"))
        section = {"storage": storage, "autoSync": False, **extra}
        if server is not None:
            section["server"] = {"endpoint": server.url, "token": server.token}
        self.config = {"memory": section}
        redactor = Redactor(usernames=["alice"], hostnames=["alice-laptop"], homes=["/home/alice"])
        self.storage = MemoryStorage(self.memory, self.config, redactor, key_path=key_path or os.path.join(tmp, name, "sync.key"))


class EncryptionTest(unittest.TestCase):
    def test_round_trip_and_tampering(self):
        key, other = os.urandom(32), os.urandom(32)
        blob = memory_sync.encrypt(key, b"I prefer dark mode" * 10)
        self.assertNotIn("dark", blob)
        self.assertEqual(memory_sync.decrypt(key, blob), b"I prefer dark mode" * 10)
        self.assertNotEqual(memory_sync.encrypt(key, b"x"), memory_sync.encrypt(key, b"x"))     # a fresh nonce each time
        with self.assertRaises(SyncError):
            memory_sync.decrypt(other, blob)
        envelope = json.loads(blob)
        envelope["ct"] = envelope["ct"][:-4] + ("AAAA" if envelope["ct"][-4:] != "AAAA" else "BBBB")
        with self.assertRaises(SyncError):
            memory_sync.decrypt(key, json.dumps(envelope))
        with self.assertRaises(SyncError):
            memory_sync.decrypt(key, "plain text")
        self.assertRegex(memory_sync.sync_id(key), r"\Ahos-[0-9a-f]{40}\Z")

    def test_the_key_is_private_and_reused(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "k", "memory-sync.key")
            self.assertIsNone(memory_sync.load_key(path, create=False))
            key = memory_sync.load_key(path)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(memory_sync.load_key(path), key)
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
        key = memory_sync.load_key(phone.storage.key_path)
        blob = next(iter(self.server.store.values()))["blob"]
        shared = json.loads(memory_sync.decrypt(key, blob))
        self.assertEqual([m["text"] for m in shared["memories"]], ["I prefer dark mode"])

    def test_a_copy_made_with_another_key_is_never_overwritten(self):
        a = Device(self.tmp, "a", "cloud", self.server)
        a.memory.remember("I prefer dark mode", "preference")
        a.storage.sync()
        sync_id = next(iter(self.server.store))
        self.server.store[sync_id]["blob"] = memory_sync.encrypt(os.urandom(32), b"{}")
        before = dict(self.server.store[sync_id])
        posts = len([r for r in self.server.requests if r[0] == "POST"])
        with self.assertRaises(SyncError) as caught:
            a.storage.sync()
        self.assertIn("doesn't open with this device's key", str(caught.exception))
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


class ServiceAndConfigTest(unittest.TestCase):
    def test_memory_sync_method_and_config(self):
        server = FakeSyncServer()
        env = Env(config={"memory": {"storage": "cloud", "autoSync": False, "server": {"endpoint": server.url, "token": "acct-key"}}})
        try:
            env.intelligence.storage.key_path = os.path.join(env.tmp, "sync.key")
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
            self.assertEqual(added, {"added": 1, "removed": 0, "skipped": 1})
            self.assertEqual([m["text"] for m in memory.list()], ["fine"])
            memory.close()
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
