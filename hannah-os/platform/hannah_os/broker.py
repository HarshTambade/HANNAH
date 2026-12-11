"""The privileged-operation broker: the only HANNAH process that runs as root.

It answers the methods in api.BROKER_METHODS on api.broker_socket() (mode
0660, group "hannah"). For broker.run it:

 1. looks the action up in the allowlist (unknown -> unknown-action);
 2. validates the params against the action's schema, then its semantic checks
    with the kernel-identified caller attached (-> invalid-params);
 3. checks the tools it needs exist (-> unavailable);
 4. applies the risk rule (policy.decide); safety-critical or runs_as="never"
    -> refused;
 5. requires confirmed: true when the rule asks for it (-> needs-confirmation);
 6. asks polkit for privileged, hardware and destructive actions
    (-> not-authorized);
 7. runs each argument vector with shell=False, stdin closed, a scrubbed
    environment (fixed PATH, LC_ALL=C) and the action's time limit, as root or
    dropped to the caller's uid, gid and groups (runs_as="caller");
 8. parses the output and reads the result back (-> failed / not-verified);
 9. appends a hash-chained audit record (secrets redacted) and logs it to the
    journal, for every attempt, allowed or not.

The executor (what runs a command) and the authorizer (polkit) are injected,
so tests run the whole broker over a real socket as an ordinary user.
"""
from __future__ import annotations

import grp
import json
import logging
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol

from . import __version__, api, policy
from .actions import REGISTRY, Action, CommandResult, Registry, Risk
from .audit import AuditLog
from .catalog.common import CALLER_KEY, SYSTEM_PATH, SecretFile
from .rpc import Context, PeerCredentials, RpcError, RpcServer
from .schema import obj, validate

log = logging.getLogger("hannah_os.broker")
audit_log = logging.getLogger("hannah_os.broker.audit")

ADMIN_GROUPS = ("sudo", "hannah-admin")
MAX_OUTPUT = 4 << 20  # characters kept from a command's stdout or stderr
MAX_AUDIT_PARAMS = 16 << 10  # JSON characters of a rejected request's params kept in its audit record
RUN_KEYS = {"action", "params", "confirmed", "plan_hash", "request_id"}
AUDIT_PARAMS = obj({"limit": {"type": "integer", "minimum": 1, "maximum": 1000},
                    "since_seq": {"type": "integer", "minimum": 0}})
CHECK_PARAMS = obj({"action": {"type": "string", "maxLength": 128}, "params": {"type": "object", "additionalProperties": True}},
                   ("action",))


@dataclass
class Identity:
    """A local account, as the system's user database describes it."""

    uid: int
    gid: int
    user: str
    home: Optional[str]
    groups: List[int] = field(default_factory=list)
    group_names: List[str] = field(default_factory=list)

    @property
    def admin(self) -> bool:
        return self.uid == 0 or any(name in ADMIN_GROUPS for name in self.group_names)

    def public(self) -> dict:
        return {"uid": self.uid, "gid": self.gid, "user": self.user, "home": self.home, "groups": list(self.groups)}


def lookup_account(uid: int, gid: int) -> Identity:
    """The caller's account from pwd/grp (NSS), with every group they belong to."""
    try:
        entry = pwd.getpwuid(uid)
    except KeyError:
        return Identity(uid=uid, gid=gid, user=str(uid), home=None, groups=[gid], group_names=_group_names([gid]))
    try:
        groups = sorted(set(os.getgrouplist(entry.pw_name, entry.pw_gid)))
    except OSError:
        groups = [entry.pw_gid]
    return Identity(uid=uid, gid=entry.pw_gid, user=entry.pw_name, home=entry.pw_dir, groups=groups,
                    group_names=_group_names(groups))


def _group_names(gids) -> List[str]:
    names = []
    for gid in gids:
        try:
            names.append(grp.getgrgid(gid).gr_name)
        except KeyError:
            pass
    return names


class Executor(Protocol):
    def run(self, argv: List[str], *, timeout: float, env: Dict[str, str], identity: Optional[Identity],
            cwd: str) -> CommandResult:
        ...


class SubprocessExecutor:
    """Runs one argument vector: no shell, stdin closed, output captured, dropped to `identity` when given."""

    def run(self, argv: List[str], *, timeout: float, env: Dict[str, str], identity: Optional[Identity],
            cwd: str) -> CommandResult:
        kwargs: Dict[str, Any] = {}
        if identity is not None and os.geteuid() == 0 and identity.uid != 0:
            # Popen applies these in the child before exec: setgroups, then setgid, then setuid.
            kwargs.update(user=identity.uid, group=identity.gid, extra_groups=list(identity.groups), umask=0o022)
        started = time.monotonic()
        try:
            done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                                  timeout=timeout, env=env, cwd=cwd, close_fds=True, shell=False, **kwargs)
            code, out, err = done.returncode, done.stdout, done.stderr
        except subprocess.TimeoutExpired as expired:
            code = 124
            out = expired.stdout.decode(errors="replace") if isinstance(expired.stdout, bytes) else (expired.stdout or "")
            err = f"Timed out after {timeout:.0f}s."
        except FileNotFoundError:
            code, out, err = 127, "", f"{argv[0]} isn't installed."
        except OSError as error:
            code, out, err = 126, "", f"{argv[0]} couldn't be started: {error.strerror}."
        return CommandResult(argv=list(argv), returncode=code, stdout=out[:MAX_OUTPUT], stderr=err[:MAX_OUTPUT],
                             duration_ms=int((time.monotonic() - started) * 1000))


def secret_keys(schema: dict) -> List[str]:
    return [key for key, spec in schema.get("properties", {}).items() if isinstance(spec, dict) and spec.get("secret")]


def redact(schema: dict, params: Any) -> Any:
    """params with every property marked "secret": true replaced, recursively through nested objects."""
    if not isinstance(params, dict):
        return params
    properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
    out = {}
    for key, value in params.items():
        if key == CALLER_KEY:
            continue
        spec = properties.get(key, {})
        if isinstance(spec, dict) and spec.get("secret"):
            out[key] = "[redacted]"
        elif isinstance(value, dict):
            out[key] = redact(spec, value)
        else:
            out[key] = value
    return out


def _secret_values(schema: dict, params: dict) -> List[str]:
    return [str(params[key]) for key in secret_keys(schema) if params.get(key)]


class Broker:
    def __init__(self, registry: Registry = REGISTRY, executor: Optional[Executor] = None,
                 authorizer: Optional[policy.Authorizer] = None, audit: Optional[AuditLog] = None,
                 accounts: Callable[[int, int], Identity] = lookup_account, secret_dir: Optional[str] = None):
        self.registry = registry
        self.executor = executor or SubprocessExecutor()
        self.authorizer = authorizer or policy.DenyAll()
        self.audit = audit or AuditLog(os.path.join(api.state_dir(), "audit", "broker.jsonl"))
        self.accounts = accounts
        self.secret_dir = secret_dir or os.path.join(api.runtime_dir(), "secrets")

    def handlers(self) -> Dict[str, Callable[[Context, dict], Any]]:
        handlers = {
            "broker.hello": self.hello, "broker.catalog": self.catalog, "broker.check": self.check,
            "broker.run": self.run, "broker.audit": self.audit_records, "broker.audit_verify": self.audit_verify,
        }
        assert set(handlers) == set(api.BROKER_METHODS)
        return handlers

    # ---- read-only methods -------------------------------------------------

    def hello(self, ctx: Context, params: dict) -> dict:
        who = self.accounts(ctx.peer.uid, ctx.peer.gid)
        return {"protocol": api.PROTOCOL_VERSION, "version": __version__,
                "caller": {"uid": ctx.peer.uid, "gid": ctx.peer.gid, "pid": ctx.peer.pid, "user": who.user, "admin": who.admin},
                "runningAsRoot": os.geteuid() == 0, "actions": len(self.registry.all())}

    def catalog(self, ctx: Context, params: dict) -> dict:
        return {"actions": self.registry.describe()}

    def _caller_params(self, params: dict, who: Identity) -> dict:
        with_caller = dict(params)
        with_caller[CALLER_KEY] = who.public()
        return with_caller

    def _validate(self, act: Action, params: Any, who: Identity) -> List[str]:
        if not isinstance(params, dict):
            return ["params must be an object"]
        errors = validate(act.params, params)
        if not errors and act.extra_check:
            errors = list(act.extra_check(self._caller_params(params, who)))
        return errors

    def check(self, ctx: Context, params: dict) -> dict:
        errors = validate(CHECK_PARAMS, params)
        if errors:
            raise RpcError("invalid-params", "; ".join(errors), {"errors": errors})
        act = self.registry.get(params["action"])
        if act is None:
            raise RpcError("unknown-action", f"{params['action']!r} isn't an action HANNAH can run.")
        who = self.accounts(ctx.peer.uid, ctx.peer.gid)
        errors = self._validate(act, params.get("params") or {}, who)
        decision = policy.decide(act)
        if act.runs_as == "never":
            decision.allowed = False
        return {"action": act.id, "risk": act.risk.value, "valid": not errors, "errors": errors,
                "available": not act.missing(), "missing": act.missing(), "decision": decision.to_json()}

    def audit_records(self, ctx: Context, params: dict) -> dict:
        errors = validate(AUDIT_PARAMS, params)
        if errors:
            raise RpcError("invalid-params", "; ".join(errors), {"errors": errors})
        who = self.accounts(ctx.peer.uid, ctx.peer.gid)
        records = self.audit.tail(limit=params.get("limit", 100), uid=None if who.admin else ctx.peer.uid,
                                  since_seq=params.get("since_seq", 0))
        return {"records": records, "scope": "all" if who.admin else "own"}

    def audit_verify(self, ctx: Context, params: dict) -> dict:
        return self.audit.verify()

    def check_audit_log(self) -> dict:
        """At startup: journal a recovered torn tail, and shout if the chain is broken.

        The broker starts either way (refusing would stop every action, and the
        damaged log is kept exactly as it is for whoever investigates); the
        damage stays visible in every broker.audit_verify and security.events.
        """
        if self.audit.recovered is not None:
            log.warning("The audit log's last line was torn (power lost mid-write); it was moved to %s and the log "
                        "was repaired.", self.audit.recovered.get("quarantine") or "nowhere (it was complete)")
            audit_log.info(json.dumps(self.audit.recovered, sort_keys=True, default=str))
        result = self.audit.verify()
        if not result.get("ok"):
            log.critical("THE AUDIT LOG IS DAMAGED OR WAS TAMPERED WITH at record %s: %s The broker keeps running and "
                         "appends after the last readable record; the damaged part is left in place for inspection.",
                         result.get("brokenAt"), result.get("reason"))
            audit_log.error(json.dumps({"event": "audit.chain_broken", **result}, sort_keys=True, default=str))
        return result

    # ---- running an action -------------------------------------------------

    def _record(self, peer: PeerCredentials, who: Identity, action_id: str, act: Optional[Action], params: Any,
                request: dict, decision: str, status: str, started: float, **extra) -> dict:
        recorded = redact(act.params, params) if act is not None else None
        size = len(json.dumps(recorded, default=str)) if status == "invalid-params" else 0
        if size > MAX_AUDIT_PARAMS:
            # Params that failed the schema are whatever the caller sent (up to a 1 MiB line); valid ones are
            # bounded by the schema. For the invalid ones the audit log keeps their size, not them.
            recorded = {"[omitted]": f"{size} bytes of parameters"}
        record = self.audit.append(
            "run", uid=peer.uid, gid=peer.gid, pid=peer.pid, user=who.user, action=action_id,
            params=recorded,
            plan_hash=request.get("plan_hash"), request_id=request.get("request_id"),
            decision=decision, status=status, duration_ms=int((time.monotonic() - started) * 1000), **extra)
        audit_log.info(json.dumps(record, sort_keys=True, default=str))
        return record

    def _deny(self, code: str, message: str, data: Any = None, **record_args) -> None:
        record = self._record(decision="denied", status=code, error=message, **record_args)
        payload = dict(data or {})
        payload["auditSeq"] = record["seq"]
        raise RpcError(code, message, payload)

    def run(self, ctx: Context, request: dict) -> dict:
        started = time.monotonic()
        peer = ctx.peer
        unknown_keys = sorted(set(request) - RUN_KEYS)
        if unknown_keys or not isinstance(request.get("action"), str):
            raise RpcError("bad-request", "broker.run takes {action, params, confirmed, plan_hash?, request_id?}"
                           + (f"; unknown: {', '.join(unknown_keys)}" if unknown_keys else ""))
        for key in ("plan_hash", "request_id"):
            if request.get(key) is not None and (not isinstance(request[key], str) or len(request[key]) > 128):
                raise RpcError("bad-request", f"{key} must be a string of at most 128 characters.")
        action_id = request["action"][:128]
        params = request.get("params") if request.get("params") is not None else {}
        who = self.accounts(peer.uid, peer.gid)
        base = {"peer": peer, "who": who, "action_id": action_id, "request": request, "started": started}

        act = self.registry.get(action_id)
        if act is None:
            self._deny("unknown-action", f"{action_id!r} isn't an action HANNAH can run.", act=None, params=None, **base)
        base.update(act=act, params=params if isinstance(params, dict) else None)
        errors = self._validate(act, params, who)
        if errors:
            self._deny("invalid-params", "; ".join(errors), {"errors": errors}, **base)
        missing = act.missing()
        if missing:
            self._deny("unavailable", f"This needs {', '.join(missing)}, which isn't installed.", {"missing": missing}, **base)
        decision = policy.decide(act)
        if not decision.allowed or act.runs_as == "never" or act.risk is Risk.SAFETY_CRITICAL:
            self._deny("refused", decision.reason if not decision.allowed else
                       "This action is described for planning only and is never run by the broker.", **base)
        if decision.needs_confirmation and request.get("confirmed") is not True:
            self._deny("needs-confirmation", f"{act.title}: confirm it first (confirmed: true).",
                       {"decision": decision.to_json()}, **base)
        if act.runs_as == "caller" and who.home is None:
            self._deny("not-authorized", "Your uid has no account entry, so nothing can run as you.", **base)
        if act.runs_as == "caller" and os.geteuid() != 0 and peer.uid != os.geteuid():
            self._deny("unavailable", "The broker isn't running as root, so it can't run this as another user.", **base)
        authorization = None
        if decision.polkit_action:
            ok, why = self.authorizer.authorize(decision.polkit_action, peer, {
                "action": act.id, "title": act.title, "params": json.dumps(redact(act.params, params), sort_keys=True)})
            authorization = {"polkitAction": decision.polkit_action, "granted": ok, "detail": why}
            if not ok:
                self._deny("not-authorized", why, {"polkitAction": decision.polkit_action}, **base)

        return self._execute(act, params, who, decision, authorization, base)

    def _environment(self, identity: Optional[Identity]) -> Dict[str, str]:
        env = {"PATH": SYSTEM_PATH, "LC_ALL": "C", "LANG": "C"}
        if identity is None:
            env["HOME"] = "/root" if os.geteuid() == 0 else (os.environ.get("HOME") or "/")
            return env
        env.update(HOME=identity.home or "/", USER=identity.user, LOGNAME=identity.user)
        runtime = f"/run/user/{identity.uid}"
        if os.path.isdir(runtime):
            env["XDG_RUNTIME_DIR"] = runtime  # PipeWire, the session bus and other per-user services live here
            if os.path.exists(os.path.join(runtime, "bus")):
                env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={runtime}/bus"
        return env

    def _materialize(self, argv: List[str], identity: Optional[Identity]):
        """Write each SecretFile to a private 0600 file and return the argv with their paths, plus a cleanup."""
        if not any(isinstance(item, SecretFile) for item in argv):
            return [str(item) for item in argv], lambda: None
        os.makedirs(self.secret_dir, mode=0o700, exist_ok=True)
        directory = tempfile.mkdtemp(prefix="run-", dir=self.secret_dir)
        real = []
        try:
            for index, item in enumerate(argv):
                if isinstance(item, SecretFile):
                    path = os.path.join(directory, f"s{index}")
                    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "w") as handle:
                        handle.write(item.content)
                    if identity is not None and os.geteuid() == 0:
                        os.chown(path, identity.uid, identity.gid)
                        os.chown(directory, identity.uid, identity.gid)
                    real.append(path)
                else:
                    real.append(str(item))
        except BaseException:
            # A secret already written must not outlive a run that never started.
            shutil.rmtree(directory, ignore_errors=True)
            raise
        return real, lambda: shutil.rmtree(directory, ignore_errors=True)

    def _execute(self, act: Action, params: dict, who: Identity, decision: policy.Decision,
                 authorization: Optional[dict], base: dict) -> dict:
        identity = who if act.runs_as == "caller" else None
        full = self._caller_params(params, who)
        secrets = _secret_values(act.params, params)

        def shown(argv):
            out = []
            for item in argv:
                text = str(item)
                out.append("[redacted]" if any(secret and secret in text for secret in secrets) else text)
            return out

        commands: List[CommandResult] = []
        summaries: List[dict] = []
        status, message, parsed, verification = "done", None, None, None
        try:
            argvs = act.build(full)
        except Exception as error:  # a build that can't produce commands is the action failing, not the broker
            log.exception("build failed for %s", act.id)
            argvs, status, message = [], "failed", f"The commands couldn't be prepared: {error}"
        deadline = time.monotonic() + act.timeout
        cwd = (who.home if identity and who.home and os.path.isdir(who.home) else "/")
        for argv in argvs:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                status, message = "failed", f"The action ran out of time ({act.timeout:.0f}s)."
                break
            try:
                real, cleanup = self._materialize(argv, identity)
            except OSError as error:
                # Still an attempt that was allowed: it falls through to the audit record below as a failure.
                log.error("couldn't write the secret files for %s: %s", act.id, error)
                status, message = "failed", f"The secret this needs couldn't be handed to the command: {error.strerror or error}."
                break
            try:
                result = self.executor.run(real, timeout=remaining, env=self._environment(identity), identity=identity, cwd=cwd)
            finally:
                cleanup()
            result.argv = shown(argv)
            commands.append(result)
            summaries.append({"argv": result.argv, "returncode": result.returncode, "durationMs": result.duration_ms})
            if result.returncode != 0:
                detail = (result.stderr or result.stdout).strip().splitlines()[-3:]
                status = "failed"
                message = f"{result.argv[0]} exited with status {result.returncode}" + (f": {' '.join(detail)}" if detail else ".")
                break
        if status == "done":
            try:
                parsed = act.parse(full, commands) if act.parse else None
            except Exception as error:
                log.exception("parse failed for %s", act.id)
                status, message = "failed", f"The result couldn't be read: {error}"
        if status == "done" and act.verify:
            try:
                check = act.verify(full, parsed)
                verification = {"verified": check.verified, "detail": check.detail, "observed": check.observed}
            except Exception as error:
                log.exception("verify failed for %s", act.id)
                verification = {"verified": False, "detail": f"The result couldn't be read back: {error}", "observed": None}
            if not verification["verified"]:
                status, message = "not-verified", verification["detail"]
        record = self._record(decision="allowed", status=status, returncodes=[c.returncode for c in commands],
                              commands=[s["argv"] for s in summaries], authorization=authorization,
                              runs_as=act.runs_as,
                              verification={k: verification[k] for k in ("verified", "detail")} if verification else None,
                              error=message, **base)
        answer = {"action": act.id, "status": status, "result": parsed, "verification": verification,
                  "commands": summaries, "decision": decision.to_json(), "auditSeq": record["seq"],
                  "requestId": base["request"].get("request_id")}
        if status != "done":
            raise RpcError(status, message or status, answer)
        return answer


def serve(broker: Broker, path: Optional[str] = None) -> RpcServer:
    try:
        group = grp.getgrnam("hannah").gr_gid
    except KeyError:
        group = None
        log.warning("There is no 'hannah' group; only root can reach the broker socket.")
    if group is not None and os.geteuid() != 0 and group not in os.getgroups():
        group = None  # development: an ordinary user can't give the socket to a group they aren't in
    return RpcServer(path or api.broker_socket(), broker.handlers(), mode=0o660, group=group,
                     on_error=lambda error: log.error("handler error", exc_info=error))


def main() -> None:
    from . import catalog  # noqa: F401  registers every action
    from .service import configure_logging, run

    configure_logging(os.environ.get("HANNAH_OS_LOG_LEVEL", "INFO"))
    to_journal = logging.StreamHandler(sys.stdout)  # journald stores the service's stdout
    to_journal.setFormatter(logging.Formatter("AUDIT %(message)s"))
    audit_log.addHandler(to_journal)
    audit_log.propagate = False
    broker = Broker(executor=SubprocessExecutor(), authorizer=policy.PolkitAuthorizer())
    broker.check_audit_log()
    state: Dict[str, Any] = {}

    def start() -> None:
        state["server"] = serve(broker)
        state["thread"] = state["server"].serve_in_thread()
        log.info("broker listening on %s with %d actions", state["server"].path, len(broker.registry.all()))

    def stop() -> None:
        server = state.get("server")
        if server is not None:
            server.shutdown()
            server.server_close()

    run("hannah-broker", start, stop, healthy=lambda: bool(state.get("thread") and state["thread"].is_alive()))


if __name__ == "__main__":
    main()
