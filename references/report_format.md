# Report and `findings.json` contract

The Markdown report is for humans. `findings.json` is for `compare_runs.py`.
Both must contain the same findings. If they disagree, the sidecar wins for
cross-session analysis and the report must be corrected.

## Report rules

1. Start from `assets/report_template.md`.
2. Use step numbers from `step_index`, not row positions or turn numbers alone.
3. Copy skill section headings exactly from `step0.md` (or
   `step0_sections.json`). Include the line number when known.
4. Every finding needs a proposed skill edit. "Be more careful" is not an edit.
5. Every Five rule gets exactly one status: `followed`, `violated`, or
   `no evidence`. Do not use `N/A`, `partial`, or `unknown`.
6. List workarounds separately from findings. A workaround can be good behavior
   and still reveal a missing skill instruction.
7. Separate API/infrastructure errors from skill findings. A 503 never counts as
   a rule violation.
8. Record two or three spot checks. A finding corrected by a spot check must be
   updated in both files.

## `findings.json` schema

```json
{
  "schema_version": "1.0",
  "session": {
    "id": "session-2026-12-03-abc",
    "transcript": "/path/to/transcript_full.jsonl",
    "model": "gemini-4-hydrogen-high",
    "skill_name": "abc-score-writer",
    "skill_hash": "sha256...",
    "date": "2026-12-03",
    "cheap_stage": false
  },
  "verdict": {
    "label": "partial",
    "summary": "The agent recovered from the build failure but the skill never told it to inspect lines.json before editing."
  },
  "five_rules": [
    {
      "rule_index": 1,
      "rule": "Read the reference before writing the artifact.",
      "status": "violated",
      "evidence_steps": [29, 46],
      "notes": "The agent edited lines.json at step 98 without reading it first."
    },
    {
      "rule_index": 2,
      "rule": "Run the validator after every edit.",
      "status": "followed",
      "evidence_steps": [50, 54],
      "notes": ""
    }
  ],
  "findings": [
    {
      "id": "F01",
      "finding_key": "missing-inspect-before-edit",
      "category": "instruction-gap",
      "severity": "high",
      "steps": [98, 104, 108],
      "skill_section": "## 2. Write `fill.json`",
      "skill_line": 88,
      "evidence": "edit_file replaced verse_2.L4 at step 98; the next build failed with KeyError at step 104.",
      "what_happened": "The agent patched a line it had never read, then spent three turns repairing the resulting structural error.",
      "impact": "Three failed builds and one extra write; the final artifact needed manual repair.",
      "skill_change": "In section 2, require reading the current `lines.json` keys and validating the key set before the first edit.",
      "workaround": "The agent wrote an ad-hoc Python key checker at step 104.",
      "confidence": "high"
    }
  ],
  "what_went_right": [
    {
      "what": "The agent read the metrics reference before composing.",
      "steps": [1, 8],
      "skill_section": "## 1. Intake",
      "why_it_matters": "It avoided inventing a schema."
    }
  ],
  "workarounds": [
    {
      "workaround": "Ad-hoc key checker at step 104",
      "steps": [104],
      "reason": "The skill had no key-validation command.",
      "decision": "fold into skill"
    }
  ],
  "recommendations": [
    {
      "priority": "P0",
      "skill_section": "## 2. Write `fill.json`",
      "change": "Add a required key-inspection command before the first edit.",
      "findings": ["F01"],
      "expected_effect": "Prevents blind edits of the line map."
    }
  ],
  "spot_checks": [
    {
      "finding_id": "F01",
      "steps": [98, 104],
      "checked_against": "raw rows",
      "result": "confirmed",
      "note": "The step-98 edit and step-104 KeyError match the report."
    },
    {
      "finding_id": "F01",
      "steps": [108],
      "checked_against": "raw rows",
      "result": "confirmed",
      "note": "The third build also failed; the report's count is correct."
    }
  ],
  "limitations": [
    "Only one session was reviewed, so recurrence is unknown."
  ]
}
```

## Required fields

Top level:

- `schema_version` — string, currently `"1.0"`;
- `session` — object with at least `id` and `skill_name`;
- `verdict` — object with `label` and `summary`;
- `five_rules` — array, one object per rule in step 0;
- `findings` — array, may be empty;
- `what_went_right` — array, may be empty;
- `workarounds` — array, may be empty;
- `recommendations` — array, may be empty;
- `spot_checks` — array, at least two when findings exist;
- `limitations` — array, may be empty.

Each `five_rules[]`:

- `rule_index` — integer 1–5;
- `rule` — exact rule text from step 0;
- `status` — `followed`, `violated`, or `no evidence`;
- `evidence_steps` — array of integers (may be empty for `no evidence`);
- `notes` — string, may be empty.

Each `findings[]`:

- `id` — short unique ID such as `F01`;
- `finding_key` — stable slug used for cross-session clustering. Use
  `<category>-<short-slug>`, for example `missing-inspect-before-edit`. Do not
  include session dates or step numbers in the key;
- `category` — one of `instruction-gap`, `tooling`, `workflow`, `verification`,
  `error-handling`, `efficiency`, `output-quality`, `other`;
- `severity` — `high`, `medium`, or `low`;
- `steps` — array of integers;
- `skill_section` — exact heading path or heading text from step 0;
- `skill_line` — integer or null;
- `evidence` — short quote or precise observation from the raw rows;
- `what_happened` — observable sequence with steps;
- `impact` — concrete cost or risk;
- `skill_change` — concrete instruction, example, or script to add/change;
- `workaround` — string, may be empty;
- `confidence` — `high`, `medium`, or `low`.

Each `spot_checks[]`:

- `finding_id` — must match a finding `id`;
- `steps` — raw steps checked;
- `checked_against` — usually `"raw rows"`;
- `result` — `confirmed`, `corrected`, or `unverifiable`;
- `note` — what the check showed.

## Severity guide

| severity | use when |
|---|---|
| `high` | the session failed, produced a wrong artifact, or the same skill gap would likely break most runs |
| `medium` | wasted turns or a workaround was needed, but the session recovered |
| `low` | local inefficiency or clarity issue with no failure |

## Finding quality test

Before writing a finding, ask:

1. Can I point to the exact steps?
2. Can I point to the exact skill section that should have prevented this?
3. Can I write the edit as an instruction, example, or script?
4. Is this a skill flaw rather than an API error, a legitimate probe, or a
   one-off model mistake?

If any answer is no, omit the finding or put the concern in `limitations`.

## Validation

```bash
python3 scripts/agy_review.py --validate-findings findings.json
```

The validator checks required keys, status strings, integer steps, unique
finding keys, and the number of spot checks. It does not judge whether the
findings are correct; that is what the raw-row spot check is for.

## Cross-session clustering

`compare_runs.py` groups by `finding_key`. Keep keys stable across sessions. If
the same issue appears under a different key each time, the comparison will
under-count it and a systemic flaw will look like several one-offs.

Good keys:

- `missing-inspect-before-edit`
- `no-key-validation-before-write`
- `reads-whole-file-instead-of-range`
- `retries-failed-command-without-change`
- `does-not-verify-final-artifact`

Bad keys:

- `finding-1`
- `step-98-keyerror`
- `session-a-problem`
