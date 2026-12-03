"""Keep a developer's own state out of the tests.

The global assistant pause is read from $XDG_STATE_HOME/hannah/assistant-paused.json.
If the person running the tests has paused HANNAH on this machine, every test that
asks or approves would be refused. Point the pause at a file no test creates unless
it sets its own.
"""
import os
import tempfile

os.environ.setdefault("HANNAH_OS_PAUSE_FILE", os.path.join(tempfile.mkdtemp(prefix="hos-pause"), "assistant-paused.json"))
