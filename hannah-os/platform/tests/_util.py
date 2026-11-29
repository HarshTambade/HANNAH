"""Shared test helpers: fixtures of real tool output, and a swapped-in command recorder."""
from __future__ import annotations

import contextlib
import os

from hannah_os import syscmd
from hannah_os.actions import REGISTRY, CommandResult

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name: str) -> str:
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as handle:
        return handle.read()


def result(argv, stdout="", returncode=0, stderr="") -> CommandResult:
    return CommandResult(argv=list(argv), returncode=returncode, stdout=stdout, stderr=stderr, duration_ms=1)


@contextlib.contextmanager
def recording(responses=None, tools=None, default=(0, "", ""), dry=False):
    recorder = syscmd.Recorder(responses, default=default, tools=tools, dry=dry)
    old = syscmd.set_runner(recorder)
    try:
        yield recorder
    finally:
        syscmd.set_runner(old)


def get(action_id: str):
    import hannah_os.catalog.apps  # noqa: F401  (registers)
    import hannah_os.catalog.devenv  # noqa: F401
    import hannah_os.catalog.recovery  # noqa: F401
    import hannah_os.catalog.skills  # noqa: F401
    import hannah_os.catalog.updates  # noqa: F401
    found = REGISTRY.get(action_id)
    assert found is not None, action_id
    return found
