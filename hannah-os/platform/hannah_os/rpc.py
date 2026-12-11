"""JSON lines over a Unix socket, with the caller identified by the kernel.

One request per line, one answer per line, any number per connection. A
handler gets a Context (the peer's uid, gid and pid as the kernel reports them)
and the params, and returns something JSON-serialisable or raises RpcError.

Peer credentials: SO_PEERCRED on Linux; LOCAL_PEERCRED and LOCAL_PEERPID on
macOS, so the services can be developed and tested on a Mac. Nothing a client
sends can change who it is.
"""
from __future__ import annotations

import json
import os
import socket
import socketserver
import struct
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

MAX_LINE = 1 << 20  # 1 MiB per message
# Each connection holds a thread in the service (the broker runs as root). Without a limit one local
# account could open connections until the broker can't start a thread for anyone else.
MAX_CONNECTIONS_PER_UID = 32


class RpcError(Exception):
    def __init__(self, code: str, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data

    def to_json(self) -> dict:
        out = {"code": self.code, "message": self.message}
        if self.data is not None:
            out["data"] = self.data
        return out


@dataclass(frozen=True)
class PeerCredentials:
    uid: int
    gid: int
    pid: Optional[int]


@dataclass
class Context:
    peer: PeerCredentials
    server: "RpcServer"


def peer_credentials(sock: socket.socket) -> PeerCredentials:
    """Who is on the other end of a connected AF_UNIX socket, from the kernel."""
    if sys.platform.startswith("linux"):
        so_peercred = getattr(socket, "SO_PEERCRED", 17)
        raw = sock.getsockopt(socket.SOL_SOCKET, so_peercred, struct.calcsize("3i"))
        pid, uid, gid = struct.unpack("3i", raw)
        return PeerCredentials(uid=uid, gid=gid, pid=pid)
    if sys.platform == "darwin":
        sol_local, local_peercred, local_peerpid = 0, 0x001, 0x002
        # struct xucred { u_int cr_version; uid_t cr_uid; short cr_ngroups; gid_t cr_groups[16]; }
        raw = sock.getsockopt(sol_local, local_peercred, 4 + 4 + 2 + 2 + 16 * 4)
        _version, uid, ngroups = struct.unpack_from("IIh", raw, 0)
        gid = struct.unpack_from("I", raw, 12)[0] if ngroups > 0 else -1
        try:
            pid = struct.unpack("i", sock.getsockopt(sol_local, local_peerpid, 4))[0]
        except OSError:
            pid = None
        return PeerCredentials(uid=uid, gid=gid, pid=pid)
    raise RpcError("internal", f"Peer credentials aren't supported on {sys.platform}.")


Handler = Callable[[Context, dict], Any]


class _Handler(socketserver.StreamRequestHandler):
    server: "RpcServer"

    def handle(self) -> None:
        try:
            peer = peer_credentials(self.connection)
        except (OSError, RpcError):
            return
        if not self.server.admit(peer.uid):
            self._send({"id": None, "error": RpcError("busy", "Too many open connections from your account.").to_json()})
            return
        try:
            self._serve(peer)
        finally:
            self.server.release(peer.uid)

    def _serve(self, peer: PeerCredentials) -> None:
        context = Context(peer=peer, server=self.server)
        while True:
            line = self.rfile.readline(MAX_LINE + 1)
            if not line:
                return
            if len(line) > MAX_LINE:
                self._send({"id": None, "error": RpcError("bad-request", "The message is too long.").to_json()})
                return
            self._send(self.server.dispatch(context, line))

    def _send(self, message: dict) -> None:
        try:
            self.wfile.write((json.dumps(message, separators=(",", ":"), default=str) + "\n").encode())
            self.wfile.flush()
        except OSError:
            pass


class RpcServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """A threaded server on a Unix socket path. The socket file is created with `mode` and, when given, `group`."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, path: str, handlers: Dict[str, Handler], mode: int = 0o600, group: Optional[int] = None,
                 on_error: Optional[Callable[[BaseException], None]] = None):
        self.path = path
        self.handlers = dict(handlers)
        self.on_error = on_error
        self.max_connections_per_uid = MAX_CONNECTIONS_PER_UID
        self._open: Dict[int, int] = {}
        self._open_lock = threading.Lock()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if os.path.exists(path):
            os.unlink(path)
        old = os.umask(0o177)
        try:
            super().__init__(path, _Handler)
        finally:
            os.umask(old)
        os.chmod(path, mode)
        if group is not None:
            os.chown(path, -1, group)

    def admit(self, uid: int) -> bool:
        """Count one more connection for `uid`; False when that account already holds the most it may (root is never limited)."""
        with self._open_lock:
            count = self._open.get(uid, 0)
            if uid != 0 and count >= self.max_connections_per_uid:
                return False
            self._open[uid] = count + 1
            return True

    def release(self, uid: int) -> None:
        with self._open_lock:
            count = self._open.get(uid, 0) - 1
            if count > 0:
                self._open[uid] = count
            else:
                self._open.pop(uid, None)

    def dispatch(self, context: Context, line: bytes) -> dict:
        request_id = None
        try:
            try:
                request = json.loads(line)
            except ValueError:
                raise RpcError("bad-request", "The message isn't JSON.")
            if not isinstance(request, dict) or not isinstance(request.get("method"), str):
                raise RpcError("bad-request", "A request needs a method.")
            request_id = request.get("id")
            params = request.get("params") or {}
            if not isinstance(params, dict):
                raise RpcError("bad-request", "params must be an object.")
            handler = self.handlers.get(request["method"])
            if handler is None:
                raise RpcError("unknown-method", f"No method {request['method']!r}.")
            return {"id": request_id, "result": handler(context, params)}
        except RpcError as error:
            return {"id": request_id, "error": error.to_json()}
        except Exception as error:  # a bug in a handler must not take the service down
            if self.on_error:
                self.on_error(error)
            return {"id": request_id, "error": {"code": "internal", "message": "The service hit an unexpected error."}}

    def serve_in_thread(self) -> threading.Thread:
        thread = threading.Thread(target=self.serve_forever, name=f"rpc:{os.path.basename(self.path)}", daemon=True)
        thread.start()
        return thread

    def server_close(self) -> None:
        super().server_close()
        try:
            os.unlink(self.path)
        except OSError:
            pass


class Client:
    """A connection to one service. Calls are sequential; use one Client per thread."""

    def __init__(self, path: str, timeout: float = 30.0):
        self.path = path
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._file = None
        self._next = 0

    def _connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.path)
        self._sock = sock
        self._file = sock.makefile("rwb")

    def call(self, method: str, params: Optional[dict] = None) -> Any:
        if self._sock is None:
            self._connect()
        self._next += 1
        request = {"id": self._next, "method": method, "params": params or {}}
        assert self._file is not None
        try:
            self._file.write((json.dumps(request) + "\n").encode())
            self._file.flush()
        except (BrokenPipeError, ConnectionResetError):
            # The service may answer and close before reading the request (a refused
            # connection, e.g. "busy"): its answer is still waiting to be read.
            pass
        except OSError:
            self.close()
            raise
        try:
            line = self._file.readline(MAX_LINE + 1)
        except ConnectionResetError:
            line = b""
        except OSError:
            # A timeout (or any other failure) mid-answer leaves that answer unread on the connection; a later
            # call on it would read this call's answer as its own. Drop the connection instead.
            self.close()
            raise
        if not line:
            self.close()
            raise RpcError("internal", "The service closed the connection.")
        try:
            answer = json.loads(line)
        except ValueError:
            answer = None
        if not isinstance(answer, dict) or answer.get("id") not in (request["id"], None):
            self.close()
            raise RpcError("internal", "The service's answer couldn't be read.")
        if "error" in answer:
            error = answer["error"] if isinstance(answer["error"], dict) else {}
            raise RpcError(error.get("code", "internal"), error.get("message", ""), error.get("data"))
        return answer.get("result")

    def close(self) -> None:
        for item in (self._file, self._sock):
            try:
                if item is not None:
                    item.close()
            except OSError:
                pass
        self._sock = None
        self._file = None

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def call(path: str, method: str, params: Optional[dict] = None, timeout: float = 30.0) -> Any:
    with Client(path, timeout=timeout) as client:
        return client.call(method, params)
