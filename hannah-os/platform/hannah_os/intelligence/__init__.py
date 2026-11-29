"""The HANNAH OS Intelligence Service.

One process per signed-in user (systemd --user unit hannah-intelligence),
listening on api.intelligence_socket(). It turns a request in plain words into
a plan.Plan, inspects the system through the broker's read actions, gets
approval, sends approved steps to the broker as this user, verifies them and
reports. See pipeline.py for the steps and config.py for the privacy modes.

    python3 -m hannah_os.intelligence     # run the service
"""
from .pipeline import Intelligence

__all__ = ["Intelligence"]
