"""Running external tools from library code, through one replaceable object.

An action's `build` returns argument vectors that the broker runs. Some code
must run tools itself: a `verify` that re-queries the system (dpkg-query says
"not installed" with exit status 1, which is an answer, not a failure), an
`extra_check` that simulates an apt removal before allowing it, the installer
and the first-boot wizard. They all go through `runner()`, so

- every command is an argv list run with shell=False, LC_ALL=C and a fixed PATH;
- tests swap in a Recorder and check the exact argv, with canned output;
- the installer's --plan mode uses a Recorder that runs nothing at all.

Exit status is returned, never raised: callers decide what it means.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple, Union

from .actions import CommandResult

SAFE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


class Runner:
    """Runs commands for real."""

    dry = False

    def run(self, argv: Sequence[str], timeout: float = 60.0, input: Optional[str] = None,
            env: Optional[Dict[str, str]] = None) -> CommandResult:
        argv = [str(item) for item in argv]
        environment = {"LC_ALL": "C", "LANG": "C", "PATH": SAFE_PATH}
        environment.update(env or {})
        started = time.monotonic()
        try:
            done = subprocess.run(argv, input=input, capture_output=True, text=True, timeout=timeout,
                                  env=environment, shell=False, check=False)
            code, out, err = done.returncode, done.stdout, done.stderr
        except FileNotFoundError:
            code, out, err = 127, "", f"{argv[0]}: not found"
        except subprocess.TimeoutExpired:
            code, out, err = 124, "", f"{argv[0]}: timed out after {timeout:g}s"
        return CommandResult(argv=argv, returncode=code, stdout=out, stderr=err,
                             duration_ms=int((time.monotonic() - started) * 1000))

    def which(self, tool: str) -> Optional[str]:
        return shutil.which(tool, path=SAFE_PATH) or shutil.which(tool)

    def write_file(self, path: str, content: Union[str, bytes], mode: int = 0o644) -> None:
        """Write a file atomically with the given mode (created with it, never wider first)."""
        data = content.encode("utf-8") if isinstance(content, str) else content
        folder = os.path.dirname(path) or "."
        os.makedirs(folder, exist_ok=True)
        temp = os.path.join(folder, f".{os.path.basename(path)}.{os.getpid()}.tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(temp, mode)
        os.replace(temp, path)


Response = Union[Tuple[int, str], Tuple[int, str, str], Callable[[List[str], Optional[str]], Tuple[int, str, str]]]


class Recorder(Runner):
    """Records every call and answers from canned responses; runs nothing.

    `responses` maps an argv prefix (a tuple) to (returncode, stdout[, stderr]) or
    to a function (argv, input) -> (returncode, stdout, stderr). The longest
    matching prefix wins; anything unmatched answers `default`.
    """

    def __init__(self, responses: Optional[Dict[Tuple[str, ...], Response]] = None,
                 default: Tuple[int, str, str] = (0, "", ""), tools: Optional[Sequence[str]] = None,
                 dry: bool = False):
        self.responses = dict(responses or {})
        self.default = default
        self.calls: List[List[str]] = []
        self.inputs: List[Optional[str]] = []
        self.envs: List[Optional[Dict[str, str]]] = []
        self.files: Dict[str, Tuple[bytes, int]] = {}
        self.tools = None if tools is None else set(tools)
        self.dry = dry

    def run(self, argv: Sequence[str], timeout: float = 60.0, input: Optional[str] = None,
            env: Optional[Dict[str, str]] = None) -> CommandResult:
        argv = [str(item) for item in argv]
        self.calls.append(argv)
        self.inputs.append(input)
        self.envs.append(env)
        best, answer = -1, None
        for prefix, response in self.responses.items():
            if tuple(argv[:len(prefix)]) == tuple(prefix) and len(prefix) > best:
                best, answer = len(prefix), response
        if answer is None:
            answer = self.default
        if callable(answer):
            answer = answer(argv, input)
        code, out, err = (tuple(answer) + ("",))[:3]
        return CommandResult(argv=argv, returncode=code, stdout=out, stderr=err, duration_ms=0)

    def which(self, tool: str) -> Optional[str]:
        if self.tools is None:
            return f"/usr/bin/{tool}"
        return f"/usr/bin/{tool}" if tool in self.tools else None

    def write_file(self, path: str, content: Union[str, bytes], mode: int = 0o644) -> None:
        data = content.encode("utf-8") if isinstance(content, str) else content
        self.files[path] = (data, mode)


_RUNNER: Runner = Runner()


def runner() -> Runner:
    return _RUNNER


def set_runner(new: Runner) -> Runner:
    """Swap the process-wide runner (tests). Returns the previous one."""
    global _RUNNER
    old, _RUNNER = _RUNNER, new
    return old
