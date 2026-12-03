---
name: agy-session-review
description: Audit an Antigravity or agy CLI session transcript to document what went right and wrong and how to improve the skill the agent was using. Use whenever the user shares a transcript_full.jsonl, agy session log, or agent run trace and asks for a retrospective, postmortem, skill optimization, failure analysis, or quality review; also use when comparing several session reviews to find systemic skill flaws.
---

# Agy Session Review

Turn one raw `agy` transcript into an evidence-backed review of the skill the
agent was given. The output is not a vibe check: every finding cites step
numbers and a skill section, every one of the skill's Five rules gets a verdict,
and two or three findings are checked against the raw rows before delivery.

The pipeline is deliberately boring:

```
step 0 skill text ──► deterministic script ──► [optional cheap notes] ──► strong review
                                                                              │
                                                                      2–3 spot checks
                                                                              │
                                                                      compare across runs
```

The script does the counting and clipping. AI is used only for judgment: the
cheap model (optional) summarizes windows, and the strong model writes the
report. Do not ask either model to parse JSONL by hand.

## Inputs and outputs

Inputs:

- a transcript from an `agy` / Antigravity CLI session, usually
  `transcript_full.jsonl`; JSON arrays and wrapped rows are also accepted;
- the skill text from step 0, which the script extracts from the first user row.
  If the transcript does not include it, pass `--skill-text <path>`.

Outputs in the run directory:

| file | purpose |
|---|---|
| `step0.md` | exact request + skill text the agent saw; read this first |
| `step0_sections.json` | headings, section paths, line numbers |
| `summary.md` | session stats, API errors separated, flags, failures, turn index |
| `windows.md` / `windows/T*.md` | short windows around trouble spots, traceback tails kept |
| `windows_index.json` | machine index for cheap notes and spot checks |
| `api_errors.md` | 503s and other infrastructure noise, explicitly not skill failures |
| `manifest.json` | pipeline sizing decision, tools, files, tokens, turn summaries |
| `cheap_batches.json` | whether cheap notes are needed, and the batches to send |
| `flags.csv` | one row per turn, for quick sorting |

The strong reviewer adds:

| file | purpose |
|---|---|
| `report.md` | human report using `assets/report_template.md` |
| `findings.json` | same findings in the schema required by `compare_runs.py` |
| `notes/` | optional cheap-model notes, one JSON object per window |

## Model roles and cost policy

Use three roles at most:

1. **No model, the script.** Parsing, grouping, failure classification, flagging,
   clipping, and sizing. It must run before any agent sees the transcript.
2. **Cheap note taker, optional.** A flash-class model (for example DeepSeek
   V4.1 Flash Low Thinking, Flint 40B, Nemotron 3.5 Lightning, or
   MiMo-V2.6-Flash). Use it only when `manifest.pipeline.needs_cheap_notes` is
   true. Its job is to turn each window into a small JSON note, not to write the
   report.
3. **Strong reviewer, required.** A high-thinking model (for example DeepSeek
   V4.1 Flash High Thinking, or the strongest model available). It reads
   `step0.md`, `summary.md`, and either `windows.md` or the cheap notes, then
   writes the report.

Do not use the strong model to do the cheap stage. Do not use the cheap model to
decide whether a finding is real. If subagents are unavailable, the current
strong model can do the whole review; the cheap stage is an optimization, not a
requirement.

**Sizing rule:** a small session (roughly 13k transcript tokens, or windows under
about 12k tokens) skips the cheap stage. One strong pass is enough. The script
writes the decision to `manifest.pipeline`; respect it. A 60k-token transcript
can still have only 9k tokens of flagged windows, which also skips the cheap
stage. Cheap notes earn their cost only when the windows themselves are large or
numerous.

## Step 0 — Freeze the skill text

Run the script first. It writes `step0.md`, `step0_sections.json`, and the
extracted headings and Five rules into `manifest.json`.

Then check:

- `manifest.session.skill_hash` is the target version. If the user later edits
  the skill, the hash must change.
- `manifest.step0.headings` includes the sections the agent was actually given.
- `manifest.step0.five_rules` has five rules. If the skill has no `Five rules`
  section, the extraction is empty and the report must say so instead of
  inventing rules.

Do not start by reading the whole transcript. Start with the skill text the
agent was given; that is the thing being reviewed.

## Step 1 — Run the deterministic pass

```bash
python3 scripts/agy_review.py <transcript> --out <run-dir>
```

Then read, in this order:

1. `summary.md` — shape, failures, flags, API errors, turn index.
2. `manifest.json` — counts, tool stats, pipeline decision, step-0 structure.
3. `api_errors.md` — infrastructure noise that must not become a skill finding.
4. `windows.md` — only when the cheap stage is skipped.

The script separates:

- **real tool failures** such as a nonzero exit code or a traceback at the end
  of a `run_command` result;
- **API/infrastructure errors** such as HTTP 503, 429, overload, timeout, or
  capacity errors. These are reported as `E01`, `E02`, … and are excluded from
  skill findings.

If the session has no model turns or no tool calls, stop and tell the user the
transcript shape is unsupported. If `--inspect` shows the row kinds are wrong,
read `references/transcript_schema.md`, adapt only the normalisation layer in
`scripts/agy_review.py`, and run the tests again.

Useful checks:

```bash
python3 scripts/agy_review.py <transcript> --inspect
python3 scripts/agy_review.py <transcript> --show-steps 29,54,70
```

The script's flags are clues, not verdicts. A failed probe can be the right
action; an edit after a failure can be the correct fix; a repeated build after
an edit can be verification. The report must inspect the surrounding turn
before calling any flag a mistake.

## Step 2 — Cheap notes, only if the manifest says so

Read `cheap_batches.json`:

- If `needs_cheap_notes` is `false`, skip this step and say so in the report.
- If `true`, spawn one cheap agent per batch using `agents/window-note.md`.
  Pass the batch's `files` (or the window Markdown), not the whole transcript.
  Ask for strict JSONL, one object per window.
- Save all notes to `notes/all.jsonl` and validate:

```bash
python3 scripts/agy_review.py --validate-notes <run-dir>/notes/all.jsonl \
  --windows-index <run-dir>/windows_index.json
```

If a batch's notes are malformed, rerun only that batch. Do not let the cheap
agent write recommendations about the skill; it should describe what happened
and which section seems relevant, with confidence and a raw-check flag.

## Step 3 — Strong review

The strong reviewer reads:

- `step0.md` — the skill text and request;
- `summary.md` — shape and flags;
- `notes/all.jsonl` if the cheap stage ran, otherwise `windows.md`;
- `api_errors.md` when API errors are present;
- selected sections of `manifest.json` for counts and turn metadata.

If delegating, use `agents/strong-review.md`. Otherwise follow the same
instructions inline.

Write `report.md` with `assets/report_template.md` and `findings.json` with the
schema in `references/report_format.md`.

Non-negotiable content:

- **Every finding** has step numbers, a skill section heading, the line number
  when available, quoted evidence, impact, and a concrete proposed skill change.
- **Every rule in the Five rules section** is marked `followed`, `violated`, or
  `no evidence`, using the rule text extracted from step 0. Do not merge or
  renumber rules.
- **Workarounds** the agent invented are listed separately. For each, say
  whether it should be folded into the skill, kept as agent judgment, or
  forbidden.
- **What went right** is specific and evidenced, not generic praise.
- **API errors** are context, never findings against the skill.
- **No style nitpicks** unless they caused a concrete failure.

A finding is only useful if someone could edit the skill after reading it. Prefer
"the skill never says to inspect `lines.json` before the first edit, so the agent
patched it blindly at steps 98–108" over "the agent should be more careful."

Validate before moving on:

```bash
python3 scripts/agy_review.py --validate-findings <run-dir>/findings.json
```

## Step 4 — Spot-check two or three findings against raw rows

Pick findings that cover different evidence types, for example:

- the highest-severity tool failure;
- one repeated-call or re-read finding;
- one edit-after-failure or workaround finding.

Pull the exact rows:

```bash
python3 scripts/agy_review.py <transcript> --show-steps 29,54,70
```

Compare the raw row with the report's quoted evidence. If the report
overstates, correct `report.md` and `findings.json`. If the raw data does not
settle the question, mark the check `unverifiable` and lower confidence.

Record each check in the report's spot-check table and in
`findings.json.spot_checks` with one of `confirmed`, `corrected`, or
`unverifiable`. Do this before delivery; a report without spot checks is a draft.

## Step 5 — Compare across sessions

After two or more sessions have `findings.json`:

```bash
python3 scripts/compare_runs.py reviews/*/findings.json \
  --out reviews/comparison.md \
  --json reviews/comparison.json
```

Read the recurrence labels:

- **systemic** — appears in every session. This is a skill flaw. Fix the
  instruction, example, or bundled tool.
- **recurring** — appears in a majority. Likely a skill flaw; check whether the
  sessions share a task shape.
- **repeated but not majority** — investigate, but do not rewrite the skill for
  it yet.
- **one-off** — probably session noise. A one-off can still matter if severity is
  high and the raw evidence shows a repeatable trap; label it as such.

The comparison also builds a Five rules matrix. A rule violated in every session
is a skill-design problem, not five independent agent mistakes.

## Step 6 — Propose the skill edit, then re-run

The report ends with a prioritized list of skill edits, each tied to a finding
and a section. Keep the patch small:

- add a missing check or command;
- replace an ambiguous instruction with a concrete decision rule;
- bundle a helper script the agent keeps reinventing;
- add a short example of the correct artifact shape;
- remove an instruction that caused wasted work.

Do not rewrite the whole skill from one session. After editing, run new sessions
and compare again. The loop is: review → edit → new sessions → compare → keep or
revert.

## Judgment rules

Use these when a flag could be either skill failure or sensible behavior:

| signal | usually means | check before calling it a flaw |
|---|---|---|
| `tool_fail` | command/script failed | did the agent read the error and change the right thing? |
| `failure_streak` | agent is stuck | is the same failure repeating, or is each attempt a new probe? |
| `edit_after_fail` | possible blind patch | did the edit address the exception, or just change output? |
| `repeat_call` | loop, or verification | was there an edit between the calls? did the first call succeed? |
| `reread_file` | lost context or verification | was the file edited since the last read? |
| `slow_tool` | expensive step | is the slowness inherent (compile, install) or avoidable? |
| `big_output` | context bloat | did the agent ask for a range, or dump a whole file? |
| `api_retry` | infrastructure | never a skill finding; use only as latency context |

What went right deserves the same evidence standard. Examples: read the skill
sections before acting, used the bundled script instead of reinventing it,
verified the final artifact, recovered from an error by inspecting the actual
exception, or kept edits scoped. If the final answer claims success while a
failure is unresolved, that is a finding even if the transcript ends politely.

## Report contract

`report.md` must follow `assets/report_template.md` exactly. `findings.json`
must follow `references/report_format.md`. The important invariants:

- stable `finding_key` values so `compare_runs.py` can cluster them;
- exact status strings `followed`, `violated`, `no evidence`;
- `steps` as integers, not ranges or strings;
- `skill_section` copied from a step-0 heading, with `skill_line` when known;
- at least two `spot_checks` for a report with findings;
- a `workarounds` array even when empty;
- a `limitations` array that says what could not be verified.

## Package map

```
agy-session-review/
├── SKILL.md
├── scripts/
│   ├── agy_review.py        # deterministic parser + bundle writer
│   └── compare_runs.py      # cross-session recurrence analysis
├── agents/
│   ├── window-note.md       # cheap note-taker prompt
│   └── strong-review.md     # strong reviewer prompt
├── references/
│   ├── transcript_schema.md # supported row shapes and adaptation points
│   └── report_format.md     # report + findings.json contract
├── assets/
│   └── report_template.md   # copy this for report.md
├── tests/                   # synthetic fixture + parser/comparison tests
├── opencode.json            # workspace agents, models, permissions
├── PROMPT.md                # review-lead workflow for the workspace
├── run_review.sh            # portable launcher for the deterministic pass
├── transcript_full.jsonl    # drop the session transcript here
└── reviews/                 # generated bundles and final reports
```

The workspace files are optional for skill use, but make the folder runnable
after download. When the user runs `bash run_review.sh`, the script uses the
local `scripts/agy_review.py`; no absolute paths are required.

Run the tests after any parser change:

```bash
python3 -m pytest -q tests
```

## Done checklist

- [ ] `step0.md` and the skill hash were checked.
- [ ] The script parsed the transcript; unexpected row kinds were investigated.
- [ ] API/infrastructure errors were separated and excluded from findings.
- [ ] The cheap stage was used only when `needs_cheap_notes` was true.
- [ ] Every finding cites step numbers and a skill section.
- [ ] Every Five rule has exactly one of the three verdicts.
- [ ] Workarounds are listed with a keep/fold/forbid decision.
- [ ] Two or three findings were spot-checked against raw rows.
- [ ] `findings.json` passes `--validate-findings`.
- [ ] If several sessions exist, `compare_runs.py` was run and systemic findings
      are called out as skill flaws.
