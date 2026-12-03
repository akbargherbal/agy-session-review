from __future__ import annotations

import json
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))

import compare_runs  # noqa: E402


def report(label: str, findings: list[dict], rule_statuses: list[str]) -> dict:
    return {
        "schema_version": "1.0",
        "session": {"id": label, "skill_name": "demo-skill", "model": "test-model", "date": "2026-12-03"},
        "five_rules": [
            {"rule_index": i, "rule": f"Rule {i}", "status": status, "evidence_steps": [1]}
            for i, status in enumerate(rule_statuses, 1)
        ],
        "findings": findings,
    }


def finding(key: str, steps: list[int], severity: str = "medium") -> dict:
    return {
        "id": key.upper(),
        "finding_key": key,
        "category": "workflow",
        "severity": severity,
        "steps": steps,
        "skill_section": "## 2. Build",
        "evidence": "raw evidence",
        "what_happened": f"{key} happened",
        "impact": "wasted turn",
        "skill_change": f"fix {key}",
        "confidence": "high",
    }


def test_compare_marks_systemic_and_one_off(tmp_path):
    a = tmp_path / "a" / "findings.json"
    b = tmp_path / "b" / "findings.json"
    a.parent.mkdir()
    b.parent.mkdir()
    a.write_text(json.dumps(report("run-a", [
        finding("premature-edit", [10, 11]),
        finding("only-in-a", [20], "high"),
    ], ["violated", "followed", "no evidence", "followed", "no evidence"])))
    b.write_text(json.dumps(report("run-b", [
        finding("premature-edit", [14, 15]),
    ], ["violated", "violated", "followed", "followed", "no evidence"])))

    reports, labels = compare_runs.load_reports([tmp_path])
    assert len(reports) == 2
    result = compare_runs.build_comparison(reports, labels)
    by_key = {c["finding_key"]: c for c in result["findings"]}
    assert by_key["premature-edit"]["recurrence"] == "systemic"
    assert by_key["only-in-a"]["recurrence"] == "one-off"
    assert result["summary"]["systemic_findings"] == ["premature-edit"]

    rules = {r["rule_index"]: r for r in result["five_rules"]}
    assert rules[1]["verdict"] == "systemic rule violation"
    assert rules[2]["verdict"] == "one-off violation"

    md = compare_runs.render_markdown(result)
    assert "premature-edit" in md
    assert "systemic rule violation" in md
    assert "one-off" in md.lower()


def test_cli_outputs(tmp_path):
    a = tmp_path / "a" / "findings.json"
    a.parent.mkdir()
    a.write_text(json.dumps(report("run-a", [finding("premature-edit", [1])], ["violated"])))
    out = tmp_path / "comparison.md"
    json_out = tmp_path / "comparison.json"
    assert compare_runs.main([str(a), "--out", str(out), "--json", str(json_out), "--quiet"]) == 0
    assert out.exists() and "Cross-session" in out.read_text()
    data = json.loads(json_out.read_text())
    assert data["summary"]["session_count"] == 1
