"""Where OS memory is kept: only here, also in a folder you choose, or also on your HANNAH server.

The `memory` section of the Intelligence configuration (intelligence/config.py):

    {"intelligence": {"memory": {
        "storage": "local",                       local | private | cloud | hybrid
        "exportPath": "/home/me/Backups/hannah",  private: a folder, or a file ending in .sqlite or .db
        "server": {"endpoint": "https://hannah.example.com", "token": {"keyring": "hannah-account"}},
        "autoSync": true
    }}}

local    (default) the SQLite file in ~/.local/share/hannah only. Nothing is
         copied anywhere and nothing is sent over the network.
private  local, plus a copy you choose: a folder gets hannah-memory.json (the
         same as memory.export), a .sqlite/.db path gets a copy of the
         database. Written after every change and on memory.sync. Never sent
         over the network.
cloud    local, plus an end-to-end encrypted copy on the HANNAH server's
         /api/sync/memory (server/cloud-sync.js): every memory kind.
hybrid   like cloud, but only preferences, projects, tasks, knowledge,
         applications, workflows and agent memories, and only those with no
         data about this computer (usernames, hostname, paths, addresses,
         serial numbers). Personal, conversation-summary, activity, device and
         system memories stay here.

The server token is the account API key. Keep it in the OS keyring
(`hannah-os secret set hannah-account`, vault.py) and write
{"keyring": "hannah-account"} as the token; a plain string still works but is
logged as deprecated (intelligence/config.py).

Nothing is ever synced unless storage is cloud or hybrid and a server is set.

The server protocol (server/cloud-sync.js): GET /api/sync/memory?syncId=...
answers {blob, version} or 404; POST /api/sync/memory {syncId, blob, version}
stores the blob, and answers 409 when the version is older than what it holds.
The server only ever sees the blob, which is encrypted here:

    passphrase the sync passphrase, in ~/.local/share/hannah/memory-sync.key
               (0600). A random one is made on the first sync; put your own
               there to share the copy with other HANNAH clients. It is never
               sent anywhere.
    syncId     "hos-" + hex(PBKDF2-SHA-256(passphrase, "hannah-memory-sync/id",
               310,000 iterations, 20 bytes)): reveals nothing, and is as slow
               to guess from as the encryption key itself
    blob       the JSON envelope (first defined by the app's encryptForSync,
               since removed; tests/test_memory_sync.py pins it with a vector):
               {"v": 1, "alg": "AES-256-GCM", "kdf": "PBKDF2-SHA-256",
                "iterations": 310000, "salt", "iv", "ciphertext"} with base64
               salt (16 bytes), iv (12 bytes) and ciphertext (with the GCM tag
               appended, as WebCrypto does); the key is PBKDF2-SHA-256 of the
               passphrase with a fresh salt and IV for every upload, and the
               plaintext is the JSON memory set.

AES-256-GCM comes from the `cryptography` package (python3-cryptography),
imported only when cloud or hybrid storage syncs. Without it those modes are
refused with a message saying to install it; there is no weaker fallback.
local and private storage never need it.

A sync pulls the server copy, decrypts and merges it (new memories are added,
forgotten ones are forgotten here too, a correction newer than this copy's
replaces the text, and a forgotten uid never comes back;
memory.Memory.apply_remote), then uploads the merged set. A blob that doesn't decrypt with this device's
passphrase is never overwritten.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Optional

from .memory import Memory

log = logging.getLogger("hannah_os.memory_sync")

STORAGE_MODES = ("local", "private", "cloud", "hybrid")
HYBRID_KINDS = ("preference", "project", "task", "knowledge", "application", "workflow", "agent")
ALGORITHM = "AES-256-GCM"
KDF = "PBKDF2-SHA-256"
ITERATIONS = 310_000                      # the client's ITERATIONS
MIN_ITERATIONS, MAX_ITERATIONS = 100_000, 10_000_000
MIN_PASSPHRASE = 8                        # the client refuses shorter ones too
NEED_CRYPTOGRAPHY = ("Cloud and hybrid memory storage encrypt with AES-256-GCM from the cryptography package, "
                     "which isn't installed; install python3-cryptography (or set memory.storage to local or private).")
MAX_BLOB = 2 * 1024 * 1024   # the server's limit (cloud-sync.js MAX_BLOB_BYTES)
EXPORT_FILE = "hannah-memory.json"


class SyncError(Exception):
    pass


# --- encryption ------------------------------------------------------------------

def aesgcm():
    """cryptography's AESGCM class, imported only when needed; SyncError when the package isn't installed."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise SyncError(NEED_CRYPTOGRAPHY) from None
    return AESGCM


def derive_key(passphrase: str, salt: bytes, iterations: int) -> bytes:
    """The AES-256 key, exactly as the client's deriveKey: PBKDF2-SHA-256 over the UTF-8 passphrase."""
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, iterations, 32)


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def encrypt(passphrase: str, value: Any, iterations: int = ITERATIONS, cipher=None,
            salt: Optional[bytes] = None, iv: Optional[bytes] = None) -> dict:
    """Seal `value` in the sync envelope: a dict (fresh salt and IV unless given, for test vectors)."""
    if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE:
        raise SyncError(f"The sync passphrase must be at least {MIN_PASSPHRASE} characters.")
    cipher = cipher or aesgcm()
    salt = salt if salt is not None else secrets.token_bytes(16)
    iv = iv if iv is not None else secrets.token_bytes(12)
    plaintext = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ciphertext = cipher(derive_key(passphrase, salt, iterations)).encrypt(iv, plaintext, None)
    return {"v": 1, "alg": ALGORITHM, "kdf": KDF, "iterations": iterations, "salt": _b64(salt), "iv": _b64(iv),
            "ciphertext": _b64(ciphertext)}


def decrypt(passphrase: str, envelope: Any, cipher=None) -> Any:
    """The client's decryptFromSync. SyncError for anything that isn't an envelope, a wrong passphrase or a changed byte."""
    cipher = cipher or aesgcm()
    try:
        if not isinstance(envelope, dict) or envelope.get("v") != 1 or envelope.get("alg") != ALGORITHM:
            raise ValueError("not an envelope")
        if envelope.get("kdf", KDF) != KDF:
            raise ValueError("unknown kdf")
        iterations = envelope.get("iterations")
        if not isinstance(iterations, int) or isinstance(iterations, bool) or not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS:
            raise ValueError("iterations out of range")
        salt, iv, ciphertext = (base64.b64decode(envelope[name], validate=True) for name in ("salt", "iv", "ciphertext"))
        if not salt or len(iv) != 12 or len(ciphertext) < 16:
            raise ValueError("bad sizes")
    except (ValueError, TypeError, KeyError):
        raise SyncError("The server copy isn't a HANNAH encrypted sync envelope, so it was left alone.") from None
    try:
        plain = cipher(derive_key(passphrase, salt, iterations)).decrypt(iv, ciphertext, None)
    except Exception:  # cryptography raises InvalidTag; anything else here is the same failure
        raise SyncError("The server copy doesn't open with this device's sync passphrase (another passphrase made it, "
                        "or it was changed), so it was left alone and nothing was uploaded.") from None
    try:
        return json.loads(plain.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise SyncError("The server copy decrypted to something that isn't JSON; it was left alone.") from None


def sync_id(passphrase: str) -> str:
    return "hos-" + hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), b"hannah-memory-sync/id", ITERATIONS, 20).hex()


def default_key_path() -> str:
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(data_home, "hannah", "memory-sync.key")


def load_passphrase(path: str, create: bool = True) -> Optional[str]:
    """The sync passphrase from its 0600 file; a random one is made (O_EXCL) on first use when `create`."""
    try:
        with open(path, encoding="utf-8") as handle:
            passphrase = handle.read().strip()
        if len(passphrase) < MIN_PASSPHRASE:
            raise ValueError(f"it is shorter than {MIN_PASSPHRASE} characters")
        return passphrase
    except FileNotFoundError:
        if not create:
            return None
    except (OSError, ValueError, UnicodeDecodeError) as error:
        raise SyncError(f"The sync passphrase file {path} can't be used ({error}).") from None
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    passphrase = secrets.token_hex(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(passphrase + "\n")
    return passphrase


# --- the storage setting ---------------------------------------------------------------

def settings(config: Optional[dict], vault=None) -> dict:
    section = (config or {}).get("memory") or {}
    out = {"storage": section.get("storage") or "local", "exportPath": section.get("exportPath"),
           "server": dict(section.get("server") or {}), "autoSync": section.get("autoSync", True) is not False}
    if out["storage"] in ("cloud", "hybrid") and isinstance(out["server"].get("token"), dict):
        # Not resolved by intelligence.config.load (a config dict built elsewhere): look it up in the keyring now.
        from .intelligence.config import resolve_token
        token, problem = resolve_token(out["server"]["token"], "intelligence.memory.server.token", vault)
        out["server"]["token"] = token
        if problem:
            out["server"]["tokenProblem"] = problem
    if out["storage"] not in STORAGE_MODES:
        raise SyncError(f"memory.storage must be one of {', '.join(STORAGE_MODES)}")
    return out


def _open_url(request, timeout: float):
    # Never follow a redirect: the request carries the account key (Authorization) and the encrypted memory set.
    from .intelligence.config import open_url
    return open_url(request, timeout=timeout)


def _check_endpoint(endpoint: Optional[str]) -> str:
    from .intelligence.config import is_local_endpoint
    if not endpoint or not isinstance(endpoint, str):
        raise SyncError("memory.server.endpoint isn't set, so there's nowhere to sync to.")
    parsed = urllib.parse.urlsplit(endpoint)
    if parsed.scheme == "https" and parsed.hostname:
        pass
    elif parsed.scheme == "http" and is_local_endpoint(endpoint):
        pass  # a server on this computer (development, tests)
    else:
        raise SyncError("memory.server.endpoint must be an https:// URL (plain http only to this computer).")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise SyncError("memory.server.endpoint must be a plain server URL, without credentials, query or fragment.")
    return endpoint.rstrip("/")


class MemoryStorage:
    """The storage mode for one user's Memory: exports, and the encrypted server sync."""

    def __init__(self, memory: Memory, config: Optional[dict] = None, redactor=None, key_path: Optional[str] = None,
                 opener: Optional[Callable[..., Any]] = None, timeout: float = 15.0, cipher=None, vault=None):
        self.memory = memory
        self.config = settings(config, vault)
        self.redactor = redactor
        self.key_path = key_path or default_key_path()
        self.opener = opener or _open_url
        self.timeout = timeout
        self._cipher = cipher        # an AESGCM-compatible class; None: cryptography's, imported when syncing
        self._ids: Dict[str, str] = {}
        self.last: Optional[dict] = None
        self._sync_lock = threading.Lock()
        self.thread: Optional[threading.Thread] = None

    def cipher(self):
        return self._cipher or aesgcm()

    def _sync_id(self, passphrase: str) -> str:
        if passphrase not in self._ids:
            self._ids = {passphrase: sync_id(passphrase)}
        return self._ids[passphrase]

    @property
    def mode(self) -> str:
        return self.config["storage"]

    @property
    def syncs(self) -> bool:
        return self.mode in ("cloud", "hybrid")

    def status(self) -> dict:
        server = self.config["server"]
        out = {"storage": self.mode, "exportPath": self.config["exportPath"] if self.mode == "private" else None,
               "server": server.get("endpoint") if self.syncs else None, "autoSync": self.config["autoSync"],
               "last": self.last}
        if self.syncs:
            passphrase = None
            try:
                self.cipher()
                passphrase = load_passphrase(self.key_path, create=False)
            except SyncError as error:
                out["problem"] = str(error)
            if server.get("tokenProblem"):
                out["problem"] = server["tokenProblem"]
            out["encryption"] = f"{ALGORITHM}, {KDF} ({ITERATIONS} iterations)"
            out["syncId"] = self._sync_id(passphrase) if passphrase else None
            out["passphrasePath"] = self.key_path
        return out

    # --- private: a copy in a place the person chose --------------------------------

    def export(self) -> dict:
        target = self.config["exportPath"]
        if not target or not isinstance(target, str):
            raise SyncError("memory.exportPath isn't set; choose a folder or a .sqlite file for the copy.")
        target = os.path.expanduser(target)
        if not os.path.isabs(target):
            raise SyncError("memory.exportPath must be an absolute path.")
        if os.path.realpath(target) == os.path.realpath(self.memory.path):
            raise SyncError("memory.exportPath is the memory database itself.")
        if target.endswith((".sqlite", ".db", ".sqlite3")):
            os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
            if os.path.islink(target):
                raise SyncError(f"{target} is a symbolic link; not writing through it.")
            self.memory.backup_to(target)
            written = target
        else:
            os.makedirs(target, mode=0o700, exist_ok=True)
            written = os.path.join(target, EXPORT_FILE)
            tmp = written + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self.memory.export(), handle, indent=1, sort_keys=True)
            os.replace(tmp, written)
        return {"storage": "private", "exported": written, "memories": len(self.memory.sync_state()["memories"])}

    # --- cloud / hybrid: the encrypted server copy -------------------------------------

    def _shareable(self, item: dict) -> bool:
        if self.mode == "cloud":
            return True
        if item["kind"] not in HYBRID_KINDS:
            return False
        return not (self.redactor is not None and self.redactor.contains_system_data(item["text"]))

    def _request(self, method: str, url: str, body: Optional[dict] = None) -> tuple:
        headers = {"Accept": "application/json", "User-Agent": "hannah-os-memory-sync"}
        token = self.config["server"].get("token")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self.opener(request, timeout=self.timeout) as response:
                payload = json.loads(response.read(MAX_BLOB * 2 + 65536) or b"{}")
                return response.status, payload if isinstance(payload, dict) else {}
        except urllib.error.HTTPError as error:
            try:
                payload = json.loads(error.read(65536) or b"{}")
            except (ValueError, OSError, AttributeError):
                payload = {}
            return error.code, payload if isinstance(payload, dict) else {}
        except (urllib.error.URLError, OSError, ValueError) as error:
            raise SyncError(f"The HANNAH server couldn't be reached ({getattr(error, 'reason', error)}).") from None

    def sync(self) -> dict:
        if self.mode == "local":
            return {"storage": "local", "synced": False, "reason": "Memory is stored on this computer only (memory.storage is local)."}
        if self.mode == "private":
            result = self.export()
            self.last = {"at": time.time(), "ok": True, **result}
            return {"synced": False, **result}
        with self._sync_lock:
            try:
                result = self._sync_server()
                self.last = {"at": time.time(), "ok": True}
            except SyncError as error:
                self.last = {"at": time.time(), "ok": False, "error": str(error)}
                raise
        return result

    def _sync_server(self) -> dict:
        cipher = self.cipher()       # refused before anything else when cryptography isn't installed
        base = _check_endpoint(self.config["server"].get("endpoint"))
        if self.config["server"].get("tokenProblem"):
            raise SyncError(self.config["server"]["tokenProblem"])
        passphrase = load_passphrase(self.key_path, create=True)
        for attempt in range(2):
            result = self._round(base, passphrase, cipher)
            if result is not None:
                return result
        raise SyncError("Another device kept saving its copy at the same time; try the sync again.")

    def _round(self, base: str, passphrase: str, cipher) -> Optional[dict]:
        """Pull, merge, push. None when the server says another copy was saved in between (409)."""
        ident = self._sync_id(passphrase)
        url = f"{base}/api/sync/memory"
        status, payload = self._request("GET", f"{url}?{urllib.parse.urlencode({'syncId': ident})}")
        remote_version = int(payload.get("version") or 0) if status == 200 and isinstance(payload.get("version"), (int, float)) else 0
        merged = {"added": 0, "removed": 0, "skipped": 0}
        if status == 200 and isinstance(payload.get("blob"), str):
            try:
                envelope = json.loads(payload["blob"])
            except ValueError:
                raise SyncError("The server copy isn't a HANNAH encrypted sync envelope, so it was left alone.") from None
            remote = decrypt(passphrase, envelope, cipher)
            if not isinstance(remote, dict):
                raise SyncError("The server copy isn't a memory set; it was left alone.")
            memories = remote.get("memories") if isinstance(remote.get("memories"), list) else []
            forgotten = remote.get("forgotten") if isinstance(remote.get("forgotten"), dict) else {}
            merged = self.memory.apply_remote(memories, forgotten)
        elif status in (401, 403):
            raise SyncError("The HANNAH server refused the request; check memory.server.token (an account API key).")
        elif status != 404:
            raise SyncError(f"The HANNAH server answered {status} when reading the memory copy: {payload.get('error', '')}".rstrip(": "))
        state = self.memory.sync_state()
        shared = [{k: item[k] for k in ("uid", "workspace", "kind", "text", "source", "created", "updated", "meta")}
                  for item in state["memories"] if self._shareable(item)]
        envelope = encrypt(passphrase, {"version": 1, "memories": shared, "forgotten": state["forgotten"]}, cipher=cipher)
        blob = json.dumps(envelope, separators=(",", ":"))
        if len(blob.encode()) > MAX_BLOB:
            raise SyncError("The encrypted memory set is larger than the server's 2 MB limit; forget some memories first.")
        version = max(int(time.time() * 1000), remote_version + 1)
        status, payload = self._request("POST", url, {"syncId": ident, "blob": blob, "version": version})
        if status == 409:
            return None
        if status != 200:
            raise SyncError(f"The HANNAH server answered {status} when saving the memory copy: {payload.get('error', '')}".rstrip(": "))
        return {"storage": self.mode, "synced": True, "syncId": ident, "pulled": merged["added"], "removed": merged["removed"],
                "updated": merged.get("updated", 0), "skipped": merged["skipped"], "pushed": len(shared), "version": payload.get("version", version)}

    # --- after a change -----------------------------------------------------------------

    def changed(self) -> None:
        """Keep the copy current after a memory was added, corrected or forgotten (never for local)."""
        if self.mode == "local" or not self.config["autoSync"]:
            return
        if self.mode == "private":
            try:
                self.sync()
            except (SyncError, OSError) as error:
                log.warning("memory export failed: %s", error)
            return

        def run():
            try:
                self.sync()
            except (SyncError, OSError) as error:
                log.warning("memory sync failed: %s", error)

        self.thread = threading.Thread(target=run, name="memory-sync", daemon=True)
        self.thread.start()
