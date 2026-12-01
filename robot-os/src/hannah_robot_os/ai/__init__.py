"""On-robot local intelligence: plain-language requests mapped to approved missions only.

interpreter.py  offline rules (and an optional localhost model) -> a Proposal
assistant.py    routes proposals: stop at once, missions only after approval and the safety gateway
local_model.py  an OpenAI-compatible endpoint on this machine, limited to the allowlist
"""
from .assistant import OperatorAssistant
from .interpreter import ApprovedMission, CatalogError, Interpreter, Proposal, load_missions, parse_missions

__all__ = ["ApprovedMission", "CatalogError", "Interpreter", "OperatorAssistant", "Proposal", "load_missions", "parse_missions"]
