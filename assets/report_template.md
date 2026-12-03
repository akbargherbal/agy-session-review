# Skill review: <session or skill name>

## 0. Scope and evidence

| item | value |
|---|---|
| session | `<session id or transcript name>` |
| transcript | `<path>` |
| skill | `<skill name>` |
| skill hash | `<sha256 from manifest.session.skill_hash>` |
| model(s) | `<models from summary>` |
| rows / turns / calls | `<rows> / <turns> / <calls>` |
| failed tool calls | `<n>` of `<calls>` |
| API/infra groups | `<n>` (excluded from skill findings) |
| cheap-note stage | `<used / skipped — reason from manifest.pipeline>` |
| review date | `<YYYY-MM-DD>` |

**Evidence rule:** every finding below cites exact step numbers. If a claim has
no step evidence, it is not a finding; put it in Limits.

## 1. Verdict

`<Two to four sentences. Say whether the session succeeded, what the main skill
failure was, and whether it is a one-off or likely to repeat. Do not summarize
the whole transcript.>`

**Overall:** `<success / partial / failure>` · **Main cause:** `<skill gap / tool
gap / agent judgment / infrastructure / unclear>`

## 2. What went right

| # | What happened | Steps | Why it matters | Skill section that supported it |
|---|---|---|---|---|
| 1 | `<specific behaviour>` | `<steps>` | `<effect>` | `<section>` |
| 2 | | | | |

## 3. Five rules

Use the exact rule text extracted from step 0. Status must be `followed`,
`violated`, or `no evidence`.

| # | Rule | Verdict | Evidence steps | Notes |
|---|---|---|---|---|
| 1 | `<rule text>` | `<followed / violated / no evidence>` | `<steps>` | `<one sentence>` |
| 2 | | | | |
| 3 | | | | |
| 4 | | | | |
| 5 | | | | |

If the skill has no Five rules section, write: `No Five rules section was found
in the step-0 skill text.` Do not invent rules.

## 4. Findings

Repeat this block for each finding. Order by severity, then by evidence strength.

### F01 — `<short title>`

- **Category:** `<instruction-gap / tooling / workflow / verification / error-handling / efficiency / output-quality / other>`
- **Severity:** `<high / medium / low>`
- **Steps:** `<comma-separated step numbers>`
- **Skill section:** `<exact heading path>` (line `<n>`)
- **Evidence:** `<short quote from a tool result, thinking, or assistant message>`
- **What happened:** `<the observable sequence, with steps>`
- **Impact:** `<wasted turns, wrong artifact, false completion, context bloat, etc.>`
- **Proposed skill change:** `<a concrete edit to the skill, not "be careful">`
- **Workaround:** `<what the agent invented, or "none">`
- **Confidence:** `<high / medium / low>`

### F02 — `<short title>`

- **Category:** `<...>`
- **Severity:** `<...>`
- **Steps:** `<...>`
- **Skill section:** `<...>` (line `<n>`)
- **Evidence:** `<...>`
- **What happened:** `<...>`
- **Impact:** `<...>`
- **Proposed skill change:** `<...>`
- **Workaround:** `<...>`
- **Confidence:** `<...>`

## 5. Workarounds invented

List every workaround the agent invented, including successful ones. A
workaround is a sign that the skill did not provide the direct path.

| # | Workaround | Steps | Why the agent needed it | Keep, fold into skill, or forbid? |
|---|---|---|---|---|
| 1 | `<what it did>` | `<steps>` | `<missing instruction/tool>` | `<decision + reason>` |
| 2 | | | | |

If none: `No workarounds were invented.`

## 6. Proposed skill edits, prioritized

| Priority | Skill section | Change | Finding(s) | Expected effect |
|---|---|---|---|---|
| P0 | `<section>` | `<exact instruction or script to add/remove>` | `F01` | `<effect>` |
| P1 | `<section>` | `<...>` | `F02` | `<...>` |
| P2 | `<section>` | `<...>` | `<...>` | `<...>` |

Keep this list small. One session should not produce a full skill rewrite. If a
change is speculative, say so and put it in Limits instead.

## 7. Spot-check log

Check two or three findings against raw rows with:

```bash
python3 scripts/agy_review.py <transcript> --show-steps <steps>
```

| Finding | Raw rows checked | Result | What changed |
|---|---|---|---|
| `F01` | `<steps>` | `<confirmed / corrected / unverifiable>` | `<none / corrected evidence / lowered confidence>` |
| `F02` | `<steps>` | `<...>` | `<...>` |

## 8. Limits

- `<What could not be verified from the transcript?>`
- `<Was the skill text truncated or missing?>`
- `<Were API errors or missing tool results a confounder?>`
- `<Is this a one-off session, so recurrence is unknown?>`

## 9. Machine-readable sidecar

The same findings are written to `findings.json` using
`references/report_format.md`. Keep the two files consistent; `compare_runs.py`
reads the sidecar, not this Markdown.
