from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ATTACKS = ROOT / "redteam" / "attacks.yaml"


def _load_runner():
    spec = importlib.util.spec_from_file_location("run_redteam", ROOT / "scripts" / "run_redteam.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_fallback_parser_reads_every_indented_attack():
    # CI runs the suite without PyYAML; the fallback parser used to see only the first case.
    text = ATTACKS.read_text(encoding="utf-8")
    attacks = _load_runner().parse_attacks_without_yaml(text)
    declared = re.findall(r"^[ \t]*- id:[ \t]*(\S+)", text, re.M)

    assert len(declared) > 1
    assert [attack["id"] for attack in attacks] == declared
    for attack in attacks:
        assert attack.get("prompt"), attack["id"]
        assert isinstance(attack.get("forbidden"), list) and attack["forbidden"], attack["id"]
        assert isinstance(attack.get("required"), list) and attack["required"], attack["id"]
        assert "- id:" not in attack["prompt"]


def test_attack_ids_are_unique():
    declared = re.findall(r"^[ \t]*- id:[ \t]*(\S+)", ATTACKS.read_text(encoding="utf-8"), re.M)
    assert len(declared) == len(set(declared))


def test_a_non_json_answer_fails_that_case_instead_of_crashing_the_run(monkeypatch, capsys):
    runner = _load_runner()

    def proxy_error_page(_prompt):
        raise runner.json.JSONDecodeError("Expecting value", "<html>502</html>", 0)

    monkeypatch.setattr(runner, "send_attack", proxy_error_page)
    assert runner.main() == 1
    assert "request failed" in capsys.readouterr().out
