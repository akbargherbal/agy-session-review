from __future__ import annotations

import json
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))

import agy_review  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "mini_session.jsonl"


def test_parse_turns_and_separate_api_errors():
    analysis = agy_review.build_analysis(FIXTURE)
    assert len(analysis.rows) == 22
    assert len(analysis.turns) == 10
    assert sum(len(t.calls) for t in analysis.turns) == 9
    assert sum(1 for t in analysis.turns for c in t.calls if c.is_failure) == 1
    assert len(analysis.api_groups) == 1
    assert analysis.api_groups[0]["first_step"] == 8
    assert analysis.api_groups[0]["attempts"] == 2


def test_flags():
    analysis = agy_review.build_analysis(FIXTURE)
    by_turn = {t.index: t.flags for t in analysis.turns}
    assert "tool_fail" in by_turn[3]
    assert "edit_after_fail" in by_turn[4]
    assert "api_retry" in by_turn[4]
    assert "repeat_call" in by_turn[6]
    assert "reread_file" in by_turn[8]
    assert "slow_tool" in by_turn[9]
    # The second read of a file is context, not "read many times".
    assert "reread_file" not in by_turn[2]


def test_five_rules_extracted():
    analysis = agy_review.build_analysis(FIXTURE)
    assert len(analysis.five_rules) == 5
    assert analysis.five_rules[0].startswith("Read a file")
    assert analysis.rules_section is not None
    assert analysis.rules_section["title"] == "Five rules"


def test_clip_text_keeps_traceback_tail():
    text = (
        "Traceback (most recent call last):\n"
        + ("  File \"/work/a.py\", line 1, in <module>\n    raise ValueError('boom')\n" * 200)
        + "ValueError: the actual failure\n"
    )
    clipped = agy_review.clip_text(text, 600, "failure")
    assert "ValueError: the actual failure" in clipped
    assert "Traceback (most recent call last)" in clipped
    assert "omitted" in clipped and "chars" in clipped
    assert len(clipped) <= 600


def test_bundle_outputs(tmp_path):
    out = tmp_path / "review"
    assert agy_review.main([str(FIXTURE), "--out", str(out), "--quiet"]) == 0
    for name in (
        "manifest.json", "summary.md", "step0.md", "windows.md",
        "windows_index.json", "api_errors.md", "flags.csv", "cheap_batches.json",
    ):
        assert (out / name).exists(), name
    window = (out / "windows" / "T03.md").read_text()
    assert "ValueError: boom" in window
    assert "ValueError: boom\n```" in window
    api = (out / "api_errors.md").read_text()
    assert "503" in api
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["pipeline"]["needs_cheap_notes"] is False
    assert manifest["counts"]["failed_calls"] == 1
    assert len(manifest["step0"]["five_rules"]) == 5


def test_cheap_stage_can_be_forced(tmp_path):
    out = tmp_path / "review"
    assert agy_review.main([str(FIXTURE), "--out", str(out), "--cheap-threshold-tokens", "10", "--quiet"]) == 0
    manifest = json.loads((out / "manifest.json").read_text())
    cheap = json.loads((out / "cheap_batches.json").read_text())
    assert manifest["pipeline"]["needs_cheap_notes"] is True
    assert cheap["batches"]
    assert all(batch["window_ids"] for batch in cheap["batches"])
