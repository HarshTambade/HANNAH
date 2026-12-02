"""The interfaces between HANNAH OS processes.

Every service speaks the same protocol (rpc.py): one JSON object per line over
a Unix stream socket. A request is {"id", "method", "params"}; the answer is
{"id", "result"} or {"id", "error": {"code", "message", "data"?}}. The caller
is identified by the kernel (SO_PEERCRED), never by anything it sends.

Sockets
-------
BROKER_SOCKET          /run/hannah/broker.sock, root-owned, group "hannah".
                       Every local user in that group may connect; what they may
                       do is decided per call from their uid and polkit.
INTELLIGENCE_SOCKET    $XDG_RUNTIME_DIR/hannah/intelligence.sock, one per user,
                       mode 0600. Only that user (and the desktop app running as
                       them) can reach their Intelligence Service.

Directories can be moved for tests and development with HANNAH_OS_RUNTIME_DIR,
HANNAH_OS_STATE_DIR and HANNAH_OS_CONFIG.
"""
from __future__ import annotations

import os

PROTOCOL_VERSION = 1

# Broker methods (privileged-operation broker, runs as root).
BROKER_METHODS = {
    "broker.hello": "Protocol version, the broker's version, and who the kernel says the caller is.",
    "broker.catalog": "Every allowlisted action: id, title, risk, parameter schema, whether it can run on this system.",
    "broker.check": "Validate {action, params} and return the decision (allowed, needs confirmation, polkit action) without running anything.",
    "broker.run": "Run one action: {action, params, confirmed, plan_hash?, request_id?}. Validates, asks polkit when the risk needs it, runs, verifies, audits.",
    "broker.audit": "Audit records: the caller's own, or every record for an administrator. {limit, since_seq}.",
    "broker.audit_verify": "Check the audit log's hash chain from the first record.",
}

# Intelligence Service methods (one process per user).
INTELLIGENCE_METHODS = {
    "intelligence.hello": "Protocol version, the model configuration (local, private, cloud, hybrid) and whether a model is reachable.",
    "intelligence.ask": "{text, workspace?, agent? | workflow?, notify?} -> \"continue my X\" is answered from stored memory ({continuation, answer}, nothing planned); anything else -> a plan: what was understood, the capabilities needed, what was inspected, the steps with their risk and decision, and what needs approval. A request for an agent or workflow may only use the skills assigned to it; a recurring request (\"... every morning\") becomes a plan to schedule it.",
    "intelligence.run_scheduled": "{name} -> plan a scheduled request again (what its systemd user timer runs) and run it only if it needs nothing beyond the reads and user changes approved when it was scheduled.",
    "intelligence.transcribe": "{path | audio (base64 WAV), language?} -> {text}: speech to text with whisper.cpp, on this computer.",
    "intelligence.speak": "{text, output?, language?, speed?} -> a WAV (base64, or written to output): text to speech with Piper, on this computer; language (en, hi, hinglish, ...) picks the voice and speed (0.75-1.5) the pace.",
    "intelligence.approve": "{plan_id, plan_hash, steps?} -> run the approved steps through the broker as this user, verify each, and return the report.",
    "intelligence.cancel": "{plan_id} -> drop a plan that wasn't approved.",
    "intelligence.plans": "Recent plans and their reports.",
    "system.summary": "CPU, memory, storage, temperature, battery and network, measured; anything not measurable says so.",
    "devices.list": "Hardware found through the hardware abstraction: USB, serial, I2C, SPI, GPIO, CAN, network, Bluetooth, with capabilities and limits.",
    "apps.list": "Installed applications (deb, snap, flatpak, desktop entries) and HANNAH skills.",
    "apps.info": "{source: apt|deb|snap|flatpak, id} -> one package: version, origin and whether that source is verified, size, licence, and for a Flatpak its sandbox permissions (apps.info through the broker, as this user).",
    "apps.search": "{query, source?} -> matching packages in apt, the Snap Store and Flathub (apps.search through the broker).",
    "apps.plan": "{op: launch|install|remove|update, desktop_id? | source?, id?, workspace?} -> a plan with one step, exactly as intelligence.ask makes one: checked, the package's source and permissions attached, waiting for intelligence.approve. Nothing runs here.",
    # Reserved for other HANNAH OS packages; each is a thin call into its module, imported when first used.
    # Until that module is installed the method answers the error "not-available".
    "search.query": "{text, kinds?, limit?} -> hannah_os.search.query(text, kinds, limit, uid): this user's indexed apps, files, settings and more.",
    "memory.update": "{id, text?, kind?} -> Memory.update(id, text=, kind=): correct one memory.",
    "memory.kinds": "Memory.kinds(): each memory kind and whether it is enabled.",
    "memory.set_kind_enabled": "{kind, enabled} -> Memory.set_kind_enabled(kind, enabled): stop or resume remembering one kind.",
    "assistant.pause": "{paused, reason?} -> hannah_os.assistant.pause(paused=, reason=): the global assistant pause. While paused, intelligence.ask, intelligence.approve, intelligence.run_scheduled and apps.plan answer \"refused\".",
    "assistant.status": "hannah_os.assistant.status(): whether the assistant is paused, and since when.",
    "context.status": "hannah_os.context.status(uid=): whether the focused app and window title are shared with HANNAH (off by default).",
    "context.set": "{enabled, sources?} -> hannah_os.context.set(uid=, enabled=, sources=): turn active-app sharing on or off; the only sources are app and window.",
    "models.measure_latency": "{endpoint (a loopback URL), model} -> time one tiny completion on a local model server on this computer; measured or failed with the reason.",
    "firstrun.complete": "Record that the HANNAH first run is finished ($XDG_STATE_HOME/hannah/firstrun.done), so the app starts in the tray at login.",
    "memory.list": "{workspace?, kind?, limit?, search?} -> this user's OS memory for a workspace, newest first; search is a plain substring.",
    "memory.remember": "{text, kind, workspace?} -> store one memory.",
    "memory.forget": "{id} -> delete one memory.",
    "memory.export": "Everything stored for this user, as JSON.",
    "memory.sync": "Bring the memory copy up to date for the storage setting: private writes the chosen folder or file, cloud and hybrid sync the end-to-end encrypted server copy; local does nothing. Returns what happened and the storage status.",
    "models.recommend": "Which models fit this computer now, and why.",
}

ERROR_CODES = {
    "bad-request": "The message isn't a valid request.",
    "unknown-method": "No such method.",
    "busy": "The caller already holds as many connections as one account may.",
    "unknown-action": "The action isn't in the allowlist.",
    "invalid-params": "The parameters don't match the action's schema.",
    "unavailable": "The action can't run on this system (a tool or device is missing).",
    "not-authorized": "The caller isn't allowed to do this.",
    "needs-confirmation": "The caller must confirm this action explicitly first.",
    "refused": "The action is never run by the broker (for example, safety-critical robot motion).",
    "failed": "The action ran and failed.",
    "not-verified": "The action ran but the result couldn't be confirmed.",
    "internal": "An unexpected error in the service.",
    "not-available": "The method is reserved for a HANNAH OS part that isn't installed on this computer yet.",
}


def runtime_dir() -> str:
    return os.environ.get("HANNAH_OS_RUNTIME_DIR", "/run/hannah")


def state_dir() -> str:
    return os.environ.get("HANNAH_OS_STATE_DIR", "/var/lib/hannah")


def config_path() -> str:
    return os.environ.get("HANNAH_OS_CONFIG", "/etc/hannah/os.json")


def broker_socket() -> str:
    return os.environ.get("HANNAH_OS_BROKER_SOCKET", os.path.join(runtime_dir(), "broker.sock"))


def user_runtime_dir() -> str:
    base = os.environ.get("XDG_RUNTIME_DIR") or os.path.join(runtime_dir(), "user", str(os.getuid()))
    return os.path.join(base, "hannah")


def intelligence_socket() -> str:
    return os.environ.get("HANNAH_OS_INTELLIGENCE_SOCKET", os.path.join(user_runtime_dir(), "intelligence.sock"))
