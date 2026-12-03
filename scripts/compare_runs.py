#!/usr/bin/env python3
"""
compare_runs.py — compare findings.json sidecars from several session reviews.

A finding that appears in every reviewed session is a skill flaw. A finding
that appears once is probably session noise. This script makes that distinction
explicit instead of averaging everything into one pass rate.

Usage:

    python3 scripts/compare_runs.py reviews/*/findings.json --out reviews/comparison.md
    python3 scripts/compare_runs.py reviews/ --json reviews/comparison.json

Each input can be a findings.json file or a directory containing one or more
findings.json files.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional

VERSION = "1.0.0"
STATUSES = ("followed", "violated", "no evidence")


def slugify(text: str, max_len: int = 80) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:max_len].strip("-") or "item"


def find_findings_files(paths: list[Path]) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        path = path.resolve()
        if path.is_dir():
            candidates = sorted(path.rglob("findings.json"))
            # Also accept report.findings.json, but do not double-count a
            # directory that already has the canonical findings.json.
            for candidate in sorted(path.rglob("report.findings.json")):
                if not (candidate.parent / "findings.json").exists():
                    candidates.append(candidate)
        else:
            candidates = [path]
        for candidate in candidates:
            if candidate.is_file() and candidate not in seen:
                seen.add(candidate)
                found.append(candidate)
    return found


def load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"{path}: cannot read findings JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"{path}: findings JSON must be an object")
    return data


def session_label(data: dict, path: Path, index: int) -> str:
    session = data.get("session") or {}
    label = (
        session.get("id")
        or session.get("label")
        or session.get("skill_name")
        or path.parent.name
    )
    date = session.get("date") or ""
    label = str(label)
    if date and str(date) not in label:
        label = f"{label} ({date})"
    if not label or label == ".":
        label = f"session-{index:02d}"
    return label


def normalised_key(finding: dict) -> str:
    explicit = finding.get("finding_key")
    if isinstance(explicit, str) and explicit.strip():
        return slugify(explicit)
    category = finding.get("category") or "finding"
    section = finding.get("skill_section") or "no-section"
    title = finding.get("what_happened") or finding.get("evidence") or ""
    return slugify(f"{category}-{section}-{title}", 120)


def normalise_finding(finding: dict) -> dict:
    steps = finding.get("steps")
    if not isinstance(steps, list):
        steps = []
    return {
        "id": finding.get("id") or "",
        "finding_key": normalised_key(finding),
        "category": finding.get("category") or "other",
        "severity": finding.get("severity") or "medium",
        "steps": [x for x in steps if isinstance(x, int)],
        "skill_section": finding.get("skill_section") or "",
        "skill_line": finding.get("skill_line"),
        "evidence": finding.get("evidence") or "",
        "what_happened": finding.get("what_happened") or "",
        "impact": finding.get("impact") or "",
        "skill_change": finding.get("skill_change") or "",
        "workaround": finding.get("workaround") or "",
        "confidence": finding.get("confidence") or "medium",
    }


def load_reports(paths: list[Path]) -> tuple[list[dict], list[str]]:
    files = find_findings_files(paths)
    if not files:
        raise SystemExit("no findings.json files found")
    reports = []
    labels: list[str] = []
    for i, path in enumerate(files, 1):
        data = load_json(path)
        label = session_label(data, path, i)
        if label in labels:
            label = f"{label} #{i}"
        labels.append(label)
        reports.append({"path": path, "label": label, "data": data})
    return reports, labels


def cluster_findings(reports: list[dict]) -> list[dict]:
    clusters: dict[str, dict] = {}
    for report in reports:
        label = report["label"]
        data = report["data"]
        for finding in data.get("findings") or []:
            if not isinstance(finding, dict):
                continue
            item = normalise_finding(finding)
            key = item["finding_key"]
            cluster = clusters.setdefault(
                key,
                {
                    "finding_key": key,
                    "category": item["category"],
                    "skill_section": item["skill_section"],
                    "skill_line": item["skill_line"],
                    "severities": Counter(),
                    "occurrences": [],
                    "recommendations": [],
                },
            )
            cluster["severities"][item["severity"]] += 1
            cluster["occurrences"].append(
                {
                    "session": label,
                    "id": item["id"],
                    "steps": item["steps"],
                    "severity": item["severity"],
                    "evidence": item["evidence"],
                    "what_happened": item["what_happened"],
                    "skill_change": item["skill_change"],
                    "workaround": item["workaround"],
                    "confidence": item["confidence"],
                }
            )
            if item["skill_change"]:
                cluster["recommendations"].append(item["skill_change"])

    out = []
    total = len(reports)
    for cluster in clusters.values():
        sessions = sorted({o["session"] for o in cluster["occurrences"]})
        count = len(sessions)
        if total < 2:
            recurrence = "insufficient sample"
        elif count == total:
            recurrence = "systemic"
        elif count >= max(2, math.ceil(total / 2)):
            recurrence = "recurring"
        elif count >= 2:
            recurrence = "repeated but not majority"
        else:
            recurrence = "one-off"
        severity_order = {"high": 3, "medium": 2, "low": 1}
        best_severity = max(
            cluster["severities"],
            key=lambda s: severity_order.get(s, 0),
            default="medium",
        )
        out.append(
            {
                "finding_key": cluster["finding_key"],
                "category": cluster["category"],
                "skill_section": cluster["skill_section"],
                "skill_line": cluster["skill_line"],
                "severity": best_severity,
                "sessions": sessions,
                "session_count": count,
                "total_sessions": total,
                "recurrence": recurrence,
                "occurrences": cluster["occurrences"],
                "recommendation": (
                    Counter(cluster["recommendations"]).most_common(1)[0][0]
                    if cluster["recommendations"] else ""
                ),
            }
        )
    out.sort(key=lambda c: (
        {"systemic": 0, "recurring": 1, "repeated but not majority": 2,
         "one-off": 3, "insufficient sample": 4}.get(c["recurrence"], 9),
        -c["session_count"],
        c["finding_key"],
    ))
    return out


def rule_key(rule: dict, index: int) -> tuple[str, str]:
    rule_index = rule.get("rule_index")
    if rule_index is not None:
        return f"rule-{rule_index}", f"Rule {rule_index}"
    text = str(rule.get("rule") or f"Rule {index}").strip()
    return slugify(text, 80), text


def build_rule_matrix(reports: list[dict]) -> list[dict]:
    matrix: dict[str, dict] = {}
    for report in reports:
        label = report["label"]
        rules = report["data"].get("five_rules") or []
        for index, rule in enumerate(rules, 1):
            if not isinstance(rule, dict):
                continue
            key, default_label = rule_key(rule, index)
            item = matrix.setdefault(
                key,
                {
                    "rule_key": key,
                    "rule": rule.get("rule") or default_label,
                    "rule_index": rule.get("rule_index") or index,
                    "statuses": {},
                    "notes": {},
                },
            )
            item["statuses"][label] = rule.get("status") or "no evidence"
            if rule.get("notes"):
                item["notes"][label] = rule["notes"]

    rows = []
    total = len(reports)
    for item in sorted(matrix.values(), key=lambda x: int(x["rule_index"] or 0)):
        counts = Counter(item["statuses"].values())
        violated = counts.get("violated", 0)
        followed = counts.get("followed", 0)
        if total < 2:
            verdict = "insufficient sample"
        elif violated == total:
            verdict = "systemic rule violation"
        elif violated >= max(2, math.ceil(total / 2)):
            verdict = "recurring rule violation"
        elif violated == 1:
            verdict = "one-off violation"
        elif followed == total:
            verdict = "consistently followed"
        else:
            verdict = "mixed"
        rows.append({**item, "counts": dict(counts), "verdict": verdict})
    return rows


def build_comparison(reports: list[dict], labels: list[str]) -> dict:
    clusters = cluster_findings(reports)
    rules = build_rule_matrix(reports)
    finding_counts = {
        label: len((report["data"].get("findings") or []))
        for label, report in zip(labels, reports)
    }
    high_counts = {
        label: sum(
            1 for f in (report["data"].get("findings") or [])
            if isinstance(f, dict) and f.get("severity") == "high"
        )
        for label, report in zip(labels, reports)
    }
    violated_counts = {
        label: sum(
            1 for r in (report["data"].get("five_rules") or [])
            if isinstance(r, dict) and r.get("status") == "violated"
        )
        for label, report in zip(labels, reports)
    }
    systemic = [c for c in clusters if c["recurrence"] == "systemic"]
    recurring = [c for c in clusters if c["recurrence"] == "recurring"]
    one_off = [c for c in clusters if c["recurrence"] == "one-off"]
    rule_systemic = [r for r in rules if r["verdict"] == "systemic rule violation"]
    rule_recurring = [r for r in rules if r["verdict"] == "recurring rule violation"]

    return {
        "schema_version": "1.0",
        "tool": {"name": "compare_runs.py", "version": VERSION},
        "sessions": [
            {
                "label": label,
                "path": str(report["path"]),
                "skill_name": (report["data"].get("session") or {}).get("skill_name"),
                "model": (report["data"].get("session") or {}).get("model"),
                "findings": finding_counts[label],
                "high_findings": high_counts[label],
                "rules_violated": violated_counts[label],
            }
            for label, report in zip(labels, reports)
        ],
        "summary": {
            "session_count": len(reports),
            "finding_clusters": len(clusters),
            "systemic_findings": [c["finding_key"] for c in systemic],
            "recurring_findings": [c["finding_key"] for c in recurring],
            "one_off_findings": [c["finding_key"] for c in one_off],
            "systemic_rule_violations": [r["rule"] for r in rule_systemic],
            "recurring_rule_violations": [r["rule"] for r in rule_recurring],
        },
        "findings": clusters,
        "five_rules": rules,
    }


def render_markdown(result: dict) -> str:
    lines = [
        "# Cross-session skill comparison",
        "",
        "A finding that appears in every run is a skill flaw. A finding that",
        "appears once is probably session noise. Use this file to decide what to",
        "change in the skill, not to grade individual agents.",
        "",
        "## 1. Sessions",
        "",
        "| session | skill | model | findings | high | rules violated |",
        "|---|---|---|---|---|---|",
    ]
    for session in result["sessions"]:
        lines.append(
            f"| {session['label']} | {session.get('skill_name') or '—'} | "
            f"{session.get('model') or '—'} | {session['findings']} | "
            f"{session['high_findings']} | {session['rules_violated']} |"
        )

    lines += ["", "## 2. Verdict", ""]
    summary = result["summary"]
    if summary["systemic_findings"]:
        lines.append(
            f"**{len(summary['systemic_findings'])} finding(s) appear in every session.** "
            "Treat these as skill flaws, not agent mistakes."
        )
    elif summary["recurring_findings"]:
        lines.append(
            f"**{len(summary['recurring_findings'])} finding(s) recur in a majority of sessions.** "
            "These are likely skill flaws; check whether the same section is responsible."
        )
    elif summary["session_count"] < 2:
        lines.append("Only one session supplied; run at least two before calling anything systemic.")
    else:
        lines.append("No finding recurs across sessions. Most issues look session-specific.")
    if summary["systemic_rule_violations"]:
        lines.append("")
        lines.append("**Five-rules verdict:** " + "; ".join(summary["systemic_rule_violations"]) + " violated in every session.")
    if summary["recurring_rule_violations"]:
        lines.append("")
        lines.append("**Recurring rule violations:** " + "; ".join(summary["recurring_rule_violations"]) + ".")

    lines += ["", "## 3. Findings by recurrence", ""]
    groups = [
        ("Systemic — every session", "systemic"),
        ("Recurring — majority", "recurring"),
        ("Repeated, not majority", "repeated but not majority"),
        ("One-off — likely noise", "one-off"),
    ]
    any_group = False
    for title, recurrence in groups:
        items = [c for c in result["findings"] if c["recurrence"] == recurrence]
        if not items:
            continue
        any_group = True
        lines += [f"### {title}", "", "| key | category | skill section | sessions | severity | recommendation |", "|---|---|---|---|---|---|"]
        for item in items:
            steps = ", ".join(
                f"{o['session']}: {','.join(str(s) for s in o['steps'])}"
                for o in item["occurrences"]
            )
            rec = item["recommendation"] or "—"
            rec = rec.replace("\n", " ")[:300]
            section = (item["skill_section"] or "—").replace("|", "\\|")
            lines.append(
                f"| `{item['finding_key']}` | {item['category']} | {section} | "
                f"{', '.join(item['sessions'])} ({steps}) | {item['severity']} | {rec} |"
            )
        lines.append("")
    if not any_group:
        lines.append("No findings to compare.")
        lines.append("")

    lines += [
        "## 4. Five rules matrix",
        "",
        "| # | rule | " + " | ".join(s["label"] for s in result["sessions"]) + " | verdict |",
        "|---|---|" + "---|" * len(result["sessions"]) + "---|",
    ]
    for rule in result["five_rules"]:
        statuses = " | ".join(
            rule["statuses"].get(session["label"], "—")
            for session in result["sessions"]
        )
        lines.append(
            f"| {rule['rule_index']} | {rule['rule'].replace('|', '\\|')} | "
            f"{statuses} | {rule['verdict']} |"
        )
    if not result["five_rules"]:
        lines.append("| — | No Five rules section found in the reports | — | — |")

    lines += [
        "",
        "## 5. How to use this",
        "",
        "1. Start with systemic findings. They point at a missing instruction, a bad example, or a tool the skill should bundle.",
        "2. Then look at recurring findings. A problem in half the runs is still a skill problem, but check whether the sessions share a task shape.",
        "3. Treat one-off findings as noise unless the report has high-confidence raw evidence and the same failure could happen every run.",
        "4. Change the skill, then run new sessions and compare again. Do not “fix” the agent's style in the report.",
        "",
    ]
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Compare findings.json sidecars across agy session reviews.")
    parser.add_argument("paths", nargs="+", type=Path, help="findings.json files or directories")
    parser.add_argument("--out", type=Path, help="Markdown output path (default: comparison.md)")
    parser.add_argument("--json", dest="json_out", type=Path, help="optional JSON output path")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    args = parser.parse_args(argv)

    reports, labels = load_reports(args.paths)
    result = build_comparison(reports, labels)

    out = args.out or Path("comparison.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_markdown(result) + "\n", encoding="utf-8")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    if not args.quiet:
        print(f"wrote {out}")
        print(
            f"sessions={len(reports)} clusters={len(result['findings'])} "
            f"systemic={len(result['summary']['systemic_findings'])} "
            f"recurring={len(result['summary']['recurring_findings'])} "
            f"one_off={len(result['summary']['one_off_findings'])}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
