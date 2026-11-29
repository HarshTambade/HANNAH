"""HANNAH OS system services.

The pieces every HANNAH OS edition shares, each a separate process with a
documented interface (see api.py):

- the privileged-operation broker (root): runs only allowlisted actions with
  validated parameters, asks polkit before anything privileged, and keeps a
  hash-chained audit log;
- the Intelligence Service (one per signed-in user): turns a request in plain
  words into a structured plan, inspects the system, gets approval, sends each
  step to the broker as that user, verifies the result and reports;
- hardware abstraction, system state, memory, apps and skills, updates and
  recovery, used by both.

Standard library only, Python 3.10 or newer, so the same code runs on every
edition, from a desktop to an IoT gateway.
"""

__version__ = "0.1.0"
