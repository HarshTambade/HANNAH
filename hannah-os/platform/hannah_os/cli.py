"""hannah-os: HANNAH OS from the terminal.

    hannah-os ask "is my computer overheating"   plan, approve on the terminal, report
    hannah-os plans | status | summary | devices | apps | catalog | models
    hannah-os memory list|remember|forget|export|sync
    hannah-os voice transcribe FILE | speak TEXT --output FILE
    hannah-os ask --scheduled NAME                what a scheduled request's timer runs
    hannah-os audit [--verify]
    hannah-os assistant pause [--reason TEXT] | resume | status [--json]
                                                  the global pause (intelligence/pause.py); this
                                                  command refuses ask, approve and scheduled runs
                                                  while paused. The Intelligence Service itself
                                                  doesn't check it yet, so the app still can.
    hannah-os secret set LABEL | delete LABEL     a token in the OS keyring (vault.py);
                                                  set reads it from the terminal or stdin

Talks to the user's Intelligence Service when it's running. When it isn't,
the same pipeline runs in this process, connected to the broker's socket, so
nothing is lost but the plan history between runs is the only memory of it.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Callable, List, Optional

from . import api, rpc

RISK_LABEL = {"read": "reads only", "user": "changes your files/session", "privileged": "needs admin password",
              "destructive": "can't be undone; admin password", "hardware": "drives a device; admin password",
              "safety-critical": "robot motion; handed off"}


class Backend:
    """The Intelligence Service over its socket, or the pipeline in this process."""

    def __init__(self, socket_path: Optional[str] = None, in_process: Optional[Callable[[], Any]] = None):
        self.socket_path = socket_path or api.intelligence_socket()
        self._make_local = in_process
        self._local = None
        self.mode = "service"
        try:
            rpc.call(self.socket_path, "intelligence.hello", timeout=10)
        except (OSError, rpc.RpcError):
            self.mode = "in-process"

    def local(self):
        if self._local is None:
            if self._make_local is not None:
                self._local = self._make_local()
            else:
                from .intelligence.link import BrokerLink
                from .intelligence.pipeline import Intelligence
                from .intelligence import config as configuration
                from .memory import Memory
                try:
                    memory = Memory()
                except Exception:  # an unwritable home still lets the user plan
                    memory = None
                self._local = Intelligence(BrokerLink(), configuration.load(), memory)
        return self._local

    def call(self, method: str, params: Optional[dict] = None) -> Any:
        params = params or {}
        if self.mode == "service":
            return rpc.call(self.socket_path, method, params, timeout=900)
        from .intelligence.server import handlers
        intelligence = self.local()
        table = handlers(intelligence, intelligence.memory)
        context = rpc.Context(peer=rpc.PeerCredentials(os.getuid(), os.getgid(), os.getpid()), server=None)  # type: ignore[arg-type]
        return table[method](context, params)


def _print_json(value: Any, out) -> None:
    out.write(json.dumps(value, indent=2, sort_keys=True, default=str) + "\n")


def render_plan(plan: dict) -> str:
    lines = [f"Understood: {plan.get('understood')}", f"Planned by: {plan.get('source')}   Plan: {plan.get('id')}   Status: {plan.get('status')}"]
    if plan.get("capabilities"):
        lines.append("Needs: " + ", ".join(plan["capabilities"]))
    for item in plan.get("inspected") or []:
        state = "error: " + str((item.get("error") or {}).get("message")) if item.get("error") else "ok"
        lines.append(f"  looked at {item['action']} ({state})")
    if plan.get("answer"):
        lines += ["", plan["answer"]]
    if plan.get("steps"):
        lines.append("")
        lines.append("Steps:")
        for step in plan["steps"]:
            mark = "*" if step.get("needsApproval") else " "
            params = ", ".join(f"{k}={v}" for k, v in (step.get("params") or {}).items() if k != "password") or "-"
            if "password" in (step.get("params") or {}):
                params += ", password=•••"
            lines.append(f" {mark}{step['index'] + 1}. {step.get('title')} [{step['action']}] ({params})")
            lines.append(f"     risk: {step.get('risk')} ({RISK_LABEL.get(step.get('risk'), '')}); status: {step.get('status')}")
            if step.get("why"):
                lines.append(f"     why: {step['why']}")
            reason = (step.get("error") or {}).get("message")
            if reason:
                lines.append(f"     {reason}")
    if plan.get("notes") and plan.get("status") == "proposed":
        lines.append("")
        lines += [f"Note: {note}" for note in plan["notes"]]
    if plan.get("report") and plan.get("status") != "proposed":
        lines += ["", "Report:", plan["report"]]
    return "\n".join(lines)


PAUSED_NOTE = ("hannah-os won't plan or run anything until you resume it (hannah-os assistant resume). "
               "The HANNAH app and other clients of the Intelligence Service don't check the pause yet.")


def refuse_if_paused(pause_path: Optional[str], args, out) -> Optional[int]:
    """Exit status 3, with why, while the assistant is paused; None when it isn't. Read from disk on every call."""
    from .intelligence import pause
    state = pause.status(pause_path)
    if not state["paused"]:
        return None
    reason = f" ({state['reason']})" if state.get("reason") else ""
    if getattr(args, "json", False):
        _print_json({"status": "paused", "pause": state}, out)
    sys.stderr.write(f"hannah-os: HANNAH is paused{reason}. {PAUSED_NOTE}\n")
    return 3


def cmd_scheduled(backend: Backend, args, out, pause_path: Optional[str] = None) -> int:
    """What a scheduled request's systemd user timer runs (intelligence/schedule.py); never asks anything."""
    paused = refuse_if_paused(pause_path, args, out)
    if paused is not None:
        return paused
    final = backend.call("intelligence.run_scheduled", {"name": args.scheduled})
    if args.json:
        _print_json(final, out)
    else:
        out.write((final.get("report") or "") + "\n")
    return 0 if final.get("status") == "done" else 1


def cmd_ask(backend: Backend, args, out, ask: Callable[[str], str], pause_path: Optional[str] = None) -> int:
    paused = refuse_if_paused(pause_path, args, out)
    if paused is not None:
        return paused
    params = {"text": " ".join(args.text), "cwd": os.getcwd()}
    if args.workspace:
        params["workspace"] = args.workspace
    for key in ("agent", "workflow"):
        if getattr(args, key, None):
            params[key] = getattr(args, key)
    if getattr(args, "notify", False):
        params["notify"] = True
    plan = backend.call("intelligence.ask", params)
    if args.json:
        _print_json(plan, out)
    else:
        out.write(render_plan(plan) + "\n")
    if not plan.get("approvable"):
        return 0 if plan.get("status") in ("done", "proposed") else 1
    pending = [s for s in plan["steps"] if s.get("needsApproval")]
    if args.yes:
        answer = "y"
    elif args.json:
        return 0
    else:
        names = ", ".join(str(s["index"] + 1) for s in pending)
        answer = ask(f"\nRun step(s) {names}? Privileged steps then ask for an administrator's password. [y/N] ")
    if answer.strip().lower() not in ("y", "yes"):
        backend.call("intelligence.cancel", {"plan_id": plan["id"]})
        out.write("Cancelled; nothing was run.\n")
        return 0
    if refuse_if_paused(pause_path, argparse.Namespace(json=False), out) is not None:   # paused while we waited
        backend.call("intelligence.cancel", {"plan_id": plan["id"]})
        out.write("Cancelled because HANNAH was paused; nothing was run.\n")
        return 3
    final = backend.call("intelligence.approve", {"plan_id": plan["id"], "plan_hash": plan["hash"]})
    if args.json:
        _print_json(final, out)
    else:
        out.write("\nReport:\n" + (final.get("report") or "") + "\n")
    return 0 if final.get("status") == "done" else 1


def _broker():
    from .intelligence.link import BrokerLink
    return BrokerLink()


INTENTS = {
    "about-files": "Tell me about these files: {paths}",
    "organize-files": "Organize the files in {folder}",
}


def request_text(words: List[str], intent: Optional[str]) -> str:
    """The request in plain words; for an intent, made from the selected paths (Nautilus scripts pass them)."""
    if not intent:
        return " ".join(words).strip()
    paths = [os.path.abspath(word) for word in words if word]
    if not paths:
        return ""
    if intent == "organize-files":
        folder = paths[0] if len(paths) == 1 and os.path.isdir(paths[0]) else os.path.commonpath([os.path.dirname(p) if not os.path.isdir(p) else p for p in paths])
        return INTENTS[intent].format(folder=folder)
    return INTENTS[intent].format(paths=", ".join(paths[:20]) + (f" and {len(paths) - 20} more" if len(paths) > 20 else ""))


def ask_link(text: str) -> str:
    from urllib.parse import quote
    return "hannah://ask" + (f"?q={quote(text[:2000], safe='')}" if text else "")


def open_in_app(text: str, opener: Optional[Callable[[List[str]], int]] = None) -> int:
    """Hand the request to the HANNAH app (its ask box is filled, never sent): xdg-open hannah://ask?q=…"""
    import subprocess
    argv = ["xdg-open", ask_link(text)]
    if opener is not None:
        return opener(argv)
    try:
        return subprocess.run(argv, check=False).returncode
    except FileNotFoundError:
        sys.stderr.write("xdg-open isn't installed, so the HANNAH app can't be opened from here.\n")
        return 1


def cmd_assistant(args, out, pause_path: Optional[str]) -> int:
    """The global pause: a per-user state file. This CLI checks it before ask, approve and scheduled runs;
    the Intelligence Service (server.py, pipeline.py) doesn't check it yet."""
    from .intelligence import pause
    try:
        if args.assistant_command == "pause":
            state = pause.pause(args.reason, pause_path)
        elif args.assistant_command == "resume":
            state = pause.resume(pause_path)
        else:
            state = pause.status(pause_path)
    except OSError as error:
        sys.stderr.write(f"hannah-os: the pause state couldn't be changed ({error.strerror or error}).\n")
        return 2
    if args.json:
        _print_json(state, out)
    elif state["paused"]:
        reason = f" ({state['reason']})" if state.get("reason") else ""
        out.write(f"HANNAH is paused{reason}. {PAUSED_NOTE}\n")
    else:
        out.write("HANNAH is running.\n")
    return 0


def read_secret(label: str, stdin, prompt: Callable[[str], str]) -> str:
    """The secret from the terminal (not echoed) or, when stdin isn't a terminal, its first line."""
    if stdin.isatty():
        return prompt(f"Secret for {label} (not shown): ")
    return stdin.readline(16385).rstrip("\r\n")


def cmd_secret(args, out, vault, stdin, prompt: Callable[[str], str]) -> int:
    from .vault import Vault, VaultError
    vault = vault or Vault()
    try:
        if args.secret_command == "set":
            secret = read_secret(args.label, stdin, prompt)
            if not secret:
                sys.stderr.write("hannah-os: no secret was given; nothing was stored.\n")
                return 1
            vault.store(args.label, secret)
            del secret
            value = {"label": args.label, "stored": True, "config": {"keyring": args.label}}
            text = (f"Stored {args.label} in the OS keyring. In ~/.config/hannah/os.json use "
                    f"\"token\": {{\"keyring\": \"{args.label}\"}}.")
        else:
            deleted = vault.delete(args.label)
            value = {"label": args.label, "deleted": deleted}
            text = f"Deleted {args.label} from the OS keyring." if deleted else f"There was no {args.label} in the OS keyring."
    except VaultError as error:
        sys.stderr.write(f"hannah-os: {error}\n")
        return 2
    if args.json:
        _print_json(value, out)
    else:
        out.write(text + "\n")
    return 0


def main(argv: Optional[List[str]] = None, out=None, ask: Callable[[str], str] = input, backend: Optional[Backend] = None,
         broker=None, opener: Optional[Callable[[List[str]], int]] = None, vault=None, stdin=None,
         secret_prompt: Optional[Callable[[str], str]] = None, pause_path: Optional[str] = None) -> int:
    out = out or sys.stdout
    parser = argparse.ArgumentParser(prog="hannah-os", description="HANNAH OS from the terminal.")
    parser.add_argument("--json", action="store_true", help="print JSON")
    sub = parser.add_subparsers(dest="command", required=True)
    p_ask = sub.add_parser("ask", help="ask HANNAH to do something")
    p_ask.add_argument("text", nargs="*", help="the request; with --intent, the selected file paths")
    p_ask.add_argument("--gui", action="store_true", help="open the request in the HANNAH app's ask box (Super+Space, file manager) instead of the terminal")
    p_ask.add_argument("--intent", choices=sorted(INTENTS), help="turn the file paths given into a request")
    p_ask.add_argument("--json", action="store_true", dest="ask_json")
    p_ask.add_argument("--yes", "-y", action="store_true", help="approve without asking (polkit still asks for passwords)")
    p_ask.add_argument("--workspace")
    p_ask.add_argument("--notify", action="store_true", help="show a desktop notification when it finishes")
    who = p_ask.add_mutually_exclusive_group()
    who.add_argument("--agent", help="make the request for one of your agents (only its assigned skills may run)")
    who.add_argument("--workflow", help="make the request for one of your workflows (only its assigned skills may run)")
    p_ask.add_argument("--scheduled", metavar="NAME", help="run a scheduled request (what its systemd user timer runs)")
    p_voice = sub.add_parser("voice", help="offline speech to text and text to speech")
    vsub = p_voice.add_subparsers(dest="voice_command", required=True)
    p_tr = vsub.add_parser("transcribe")
    p_tr.add_argument("file", help="a 16 kHz WAV file")
    p_tr.add_argument("--language")
    p_sp = vsub.add_parser("speak")
    p_sp.add_argument("text", nargs="+")
    p_sp.add_argument("--output", required=True, help="the WAV file to write")
    p_plans = sub.add_parser("plans", help="recent plans and reports")
    p_plans.add_argument("--limit", type=int, default=10)
    for name, text in (("status", "the services' state"), ("summary", "the system's state"), ("devices", "connected hardware"),
                       ("apps", "installed apps and skills"), ("catalog", "every action the broker allows"),
                       ("models", "which local models fit this computer")):
        sub.add_parser(name, help=text)
    p_mem = sub.add_parser("memory", help="OS memory")
    msub = p_mem.add_subparsers(dest="memory_command", required=True)
    p_list = msub.add_parser("list")
    p_list.add_argument("--workspace", default="default")
    p_list.add_argument("--kind")
    p_rem = msub.add_parser("remember")
    p_rem.add_argument("kind")
    p_rem.add_argument("text", nargs="+")
    p_rem.add_argument("--workspace", default="default")
    p_forget = msub.add_parser("forget")
    p_forget.add_argument("id", type=int)
    msub.add_parser("export")
    msub.add_parser("sync", help="update the private copy or the encrypted server copy (memory.storage)")
    p_assistant = sub.add_parser("assistant", help="pause or resume HANNAH (hannah-os refuses requests while paused; the app doesn't check it yet)")
    asub = p_assistant.add_subparsers(dest="assistant_command", required=True)
    for name, text in (("pause", "stop hannah-os planning or running anything until resumed"), ("resume", "lift the pause"),
                       ("status", "whether HANNAH is paused")):
        p_a = asub.add_parser(name, help=text)
        p_a.add_argument("--json", action="store_true", dest="assistant_json")
        if name == "pause":
            p_a.add_argument("--reason", help="shown while paused")
    p_secret = sub.add_parser("secret", help="tokens in the OS keyring, for {\"keyring\": LABEL} in the configuration")
    ssub = p_secret.add_subparsers(dest="secret_command", required=True)
    for name, text in (("set", "store a secret (read from the terminal, or from stdin; never an argument)"),
                       ("delete", "remove a stored secret")):
        p_s = ssub.add_parser(name, help=text)
        p_s.add_argument("label", help="letters, digits, dots, dashes, underscores")
        p_s.add_argument("--json", action="store_true", dest="secret_json")
    p_audit = sub.add_parser("audit", help="the broker's audit log")
    p_audit.add_argument("--verify", action="store_true")
    p_audit.add_argument("--limit", type=int, default=30)
    args = parser.parse_args(argv)
    as_json = args.json = bool(args.json or getattr(args, "ask_json", False) or getattr(args, "assistant_json", False)
                               or getattr(args, "secret_json", False))
    if args.command == "assistant":   # a local state file: works whether or not the service is running
        return cmd_assistant(args, out, pause_path)
    if args.command == "secret":
        import getpass
        return cmd_secret(args, out, vault, stdin or sys.stdin, secret_prompt or getpass.getpass)
    try:
        if args.command in ("audit", "catalog"):
            link = broker or _broker()
            if args.command == "catalog":
                catalog = link.catalog(refresh=True)
                if as_json:
                    _print_json([entry.data for entry in catalog.all()], out)
                else:
                    if catalog.source != "broker":
                        out.write("(The broker isn't reachable; this is the built-in catalog.)\n")
                    for entry in catalog.all():
                        flag = "" if entry.available else f"  [unavailable: {', '.join(entry.missing)}]"
                        out.write(f"{entry.id:28} {entry.risk:15} {entry.title}{flag}\n")
                return 0
            value = link.audit_verify() if args.verify else link.audit(limit=args.limit)
            if as_json or args.verify:
                _print_json(value, out)
            else:
                records = value.get("records", value) if isinstance(value, dict) else value
                for record in records or []:
                    out.write(f"#{record.get('seq')} {record.get('event')} {record.get('action', '')} "
                              f"{record.get('outcome', record.get('status', ''))}\n")
            return 0
        if args.command == "ask" and args.gui:  # the app takes it from here; no service needed
            return open_in_app(request_text(args.text, args.intent), opener)
        backend = backend or Backend()
        if args.command == "ask" and args.scheduled:
            return cmd_scheduled(backend, args, out, pause_path)
        if args.command == "voice":
            if args.voice_command == "transcribe":
                params = {"path": os.path.abspath(args.file)}
                if args.language:
                    params["language"] = args.language
                value = backend.call("intelligence.transcribe", params)
                out.write((json.dumps(value, indent=2) if as_json else value.get("text", "")) + "\n")
            else:
                value = backend.call("intelligence.speak", {"text": " ".join(args.text), "output": os.path.abspath(args.output)})
                out.write((json.dumps(value, indent=2) if as_json else f"Wrote {value.get('path')}") + "\n")
            return 0
        if args.command == "ask":
            text = request_text(args.text, args.intent)
            if not text:
                parser.error("ask needs a request")
            args.text = [text]
            return cmd_ask(backend, args, out, ask, pause_path)
        if args.command == "plans":
            plans = backend.call("intelligence.plans", {"limit": args.limit})["plans"]
            if as_json:
                _print_json(plans, out)
            for plan in [] if as_json else plans:
                out.write(f"{plan.get('id')}  {plan.get('status'):9}  {plan.get('request')}\n")
            return 0
        if args.command == "status":
            hello = backend.call("intelligence.hello")
            hello["intelligenceService"] = "running" if backend.mode == "service" else "not running (used in-process)"
            if as_json:
                _print_json(hello, out)
            else:
                out.write(f"Intelligence Service: {hello['intelligenceService']}\nPrivacy: {hello['privacy']}\n"
                          f"Planner: {hello['planner']}\nBroker: {'reachable' if hello['broker']['reachable'] else 'not reachable'} ({hello['broker']['socket']})\n")
                for model in hello.get("models", []):
                    out.write(f"Model ({model['role']}): {model['model']} at {model['endpoint']} — {'reachable' if model['reachable'] else 'not reachable'}\n")
                for note in hello.get("notes", []):
                    out.write(f"Note: {note}\n")
            return 0
        if args.command == "memory":
            method, params = {
                "list": ("memory.list", lambda: {"workspace": args.workspace, "kind": args.kind}),
                "remember": ("memory.remember", lambda: {"kind": args.kind, "text": " ".join(args.text), "workspace": args.workspace}),
                "forget": ("memory.forget", lambda: {"id": args.id}),
                "export": ("memory.export", lambda: {}),
                "sync": ("memory.sync", lambda: {}),
            }[args.memory_command]
            value = backend.call(method, params())
            if args.memory_command == "list" and not as_json:
                for item in value["memories"]:
                    out.write(f"{item['id']:5}  {item['kind']:11}  {item['text']}\n")
            else:
                _print_json(value, out)
            return 0
        method = {"summary": "system.summary", "devices": "devices.list", "apps": "apps.list", "models": "models.recommend"}[args.command]
        value = backend.call(method)
        if args.command == "models" and not as_json:
            for item in value.get("recommendations", []):
                out.write(f"{item['model']:28} runs on {item['runsOn']:7} approx {item['approxMemory'] / 1024 ** 3:.1f} GB  — " + "; ".join(item["reasons"]) + "\n")
            for item in value.get("wontFit", []):
                out.write(f"won't fit: {item['model']}: {item['reason']}\n")
            for note in value.get("notes", []):
                out.write(f"Note: {note}\n")
            for server in value.get("servers", []):
                out.write(f"Running: {server['server']} at {server['endpoint']} with {', '.join(server['models']) or 'no models'}\n")
        else:
            _print_json(value, out)
        return 0
    except rpc.RpcError as error:
        sys.stderr.write(f"hannah-os: {error.message} ({error.code})\n")
        return 2
    except Exception as error:
        from .intelligence.link import BrokerUnavailable
        if isinstance(error, BrokerUnavailable):
            sys.stderr.write(f"hannah-os: {error}\n")
            return 2
        raise


if __name__ == "__main__":
    sys.exit(main())
