"""python -m evaluation.run [--model qwen3.5:9b] [--url http://127.0.0.1:11434] [--json results.json]

Measures the analysis on the synthetic cases, without and with a local model.
"""
from __future__ import annotations

import argparse
import json
import statistics
import time

from hannah_email_security.analysis import engine
from hannah_email_security.analysis.ollama import ModelUnavailable, OllamaClassifier
from hannah_email_security.domain.enums import Provider

from .cases import CASES, MAILBOX

FLAGGED = {"warn", "review", "quarantine"}


def judge(expect: str, action: str, classification: str) -> str:
    if expect == "threat":
        return "ok" if action in FLAGGED else "MISSED"
    if expect == "safe":
        return "ok" if action == "none" else "FALSE ALARM (quarantine)" if action == "quarantine" else "FALSE ALARM"
    benign = {"legitimate", "promotional", "transactional", "newsletter"}
    return "CALLED SAFE" if classification in benign else "QUARANTINED" if action == "quarantine" else "ok"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model")
    parser.add_argument("--url", default="http://127.0.0.1:11434")
    parser.add_argument("--json")
    options = parser.parse_args()
    classifier = OllamaClassifier(options.url, options.model, timeout=900) if options.model else None
    rows, seconds = [], []
    for case in CASES:
        findings = engine.check(case.email, Provider.GMAIL, MAILBOX)
        began = time.perf_counter()
        try:
            result = engine.analyze(findings, classifier)
            problem = ""
        except ModelUnavailable as error:
            result, problem = engine.analyze(findings, None), str(error)
        seconds.append(time.perf_counter() - began)
        outcome = judge(case.expect, result.recommended_action, result.classification.value)
        rows.append({"case": case.name, "expect": case.expect, "classification": result.classification.value, "action": result.recommended_action, "confidence": result.confidence, "outcome": outcome, "seconds": round(seconds[-1], 1), "evidence": [f"{item.severity.value}:{item.code}" for item in result.evidence if item.severity.value != "info"], "problem": problem})
        print(f"{case.expect:8} {outcome:26} {result.classification.value:26} {result.recommended_action:11} {seconds[-1]:6.1f}s  {case.name} {' '.join(rows[-1]['evidence'])} {problem}", flush=True)
    threats, safe, unclear = ([row for row in rows if row["expect"] == kind] for kind in ("threat", "safe", "unclear"))
    caught = sum(row["outcome"] == "ok" for row in threats)
    alarms = sum(row["outcome"] != "ok" for row in safe)
    quarantine = [row for row in rows if row["action"] == "quarantine"]
    right = sum(row["expect"] == "threat" for row in quarantine)
    summary = {
        "model": options.model or "none", "cases": len(rows), "threats_flagged": f"{caught}/{len(threats)}", "false_alarms": f"{alarms}/{len(safe)}", "unclear_handled": f"{sum(row['outcome'] == 'ok' for row in unclear)}/{len(unclear)}",
        "recall": round(caught / len(threats), 3), "precision": round(caught / max(1, caught + alarms), 3), "quarantine": f"{len(quarantine)}, {right} right", "model_failures": sum(bool(row["problem"]) for row in rows),
        "safe_called_safe": f"{sum(row['classification'] in {'legitimate', 'promotional', 'transactional', 'newsletter'} for row in safe)}/{len(safe)}",
        "seconds_median": round(statistics.median(seconds), 2), "seconds_max": round(max(seconds), 2),
    }
    print(json.dumps(summary, indent=2))
    if options.json:
        with open(options.json, "w", encoding="utf-8") as file:
            json.dump({"summary": summary, "rows": rows}, file, indent=1)


if __name__ == "__main__":
    main()
