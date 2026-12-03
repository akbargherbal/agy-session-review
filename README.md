# agy-session-review

A self-contained package for reviewing an `agy` / Antigravity CLI session and
turning it into an evidence-backed plan for improving the skill the agent was
given.

It contains two things in one folder:

1. the **review skill** (`SKILL.md`, scripts, prompts, references, template);
2. a **ready-to-use workspace** (`opencode.json`, `PROMPT.md`, `run_review.sh`,
   `transcript_full.jsonl`, `reviews/`).

Everything uses paths relative to this folder, so it works after download and
extraction.

## Requirements

- Python 3.9 or newer.
- Bash for `run_review.sh` (Linux, macOS, WSL, or Git Bash).
- OpenCode is optional. It is used to run the agents automatically.

No third-party Python packages are required at runtime. The tests use `pytest`.

## Quick start with OpenCode

1. Extract the zip and enter the folder:

   ```bash
   cd agy-session-review
   ```

2. Replace the placeholder with the real transcript:

   ```text
   transcript_full.jsonl
   ```

3. Start OpenCode **from this folder**:

   ```bash
   opencode
   ```

4. Run:

   ```text
   /review
   ```

   Or say: `Review this session`.

   For a scripted run:

   ```bash
   opencode run --auto "/review"
   ```

5. Read the result:

   ```text
   reviews/latest/report.md
   ```

   The script prints the exact `RUN_DIR`; on systems without symlinks, the same
   path is written to `reviews/LATEST`.

## Quick start without OpenCode

The deterministic half works on its own:

```bash
cd agy-session-review
bash run_review.sh
```

Then give `PROMPT.md` and `SKILL.md` to any strong chat model, along with the
bundle printed by the script. The model writes `report.md` and `findings.json`
inside that bundle. This is the manual version of the same pipeline; the model
still has to follow the spot-check and validation steps.

## What the pipeline does

```text
step 0 skill text
      │
      ▼
deterministic script ──► short windows ──► optional cheap notes ──► strong review
                                                                        │
                                                                 2–3 spot checks
                                                                        │
                                                                 compare across runs
```

1. **Deterministic script** — `scripts/agy_review.py` parses the transcript,
   groups rows into turns, pairs tool calls with results, separates API errors
   from real failures, flags trouble spots, clips traceback tails, and writes a
   review bundle. No model is involved, so the same transcript produces the
   same bundle.
2. **Cheap note-taker (optional)** — a low-thinking flash model turns each
   flagged window into a small JSON note. It runs only when
   `manifest.pipeline.needs_cheap_notes` is true.
3. **Strong reviewer** — a high-thinking model reads `step0.md`, `summary.md`,
   and the windows or notes, then writes `report.md` and `findings.json`.
4. **Spot-check** — two or three findings are checked against raw rows with
   `--show-steps` before delivery.
5. **Comparison** — `scripts/compare_runs.py` clusters findings across sessions
   and labels them `systemic`, `recurring`, or `one-off`.

## What `opencode.json` sets up

| Item | Value |
|---|---|
| Default agent | `agy-review` (primary) |
| Strong model | `opencode/deepseek-v4.1-flash-free#high` |
| Cheap subagent | `window-note`, `opencode/deepseek-v4.1-flash-free#low` |
| Command | `/review` |
| Writable paths | `reviews/**` only |
| Runnable commands | `run_review.sh` and `scripts/*` only |
| Blocked | transcript/skill edits, `.env` reads, web access, other subagents |

The agent can read the transcript, the skill, and the bundle, but it cannot edit
the transcript or the skill itself. The `window-note` subagent has read-only
access and no shell.

If you move the folder, no path changes are needed. If you install the skill
elsewhere, you can point `run_review.sh` at it with:

```bash
AGY_REVIEW_SKILL=/path/to/agy-session-review bash run_review.sh
```

If your OpenCode account does not have the `opencode` provider or the DeepSeek
V4.1 Flash model, change the two `model` lines in `opencode.json` to a
high-thinking model and a cheap flash model that you do have.

## Package layout

```text
agy-session-review/
├── README.md                  # this file
├── SKILL.md                   # the review skill and orchestration rules
├── opencode.json              # agents, models, permissions, /review command
├── PROMPT.md                  # step-by-step prompt for the review lead
├── run_review.sh              # deterministic prep launcher
├── transcript_full.jsonl      # drop the real transcript here
├── reviews/                   # generated bundles and final reports
├── scripts/
│   ├── agy_review.py          # parser, flagger, bundle writer
│   └── compare_runs.py        # cross-session recurrence analysis
├── agents/
│   ├── window-note.md         # cheap note-taker prompt
│   └── strong-review.md       # strong reviewer prompt
├── references/
│   ├── transcript_schema.md   # supported row shapes and adaptation points
│   └── report_format.md       # report + findings.json contract
├── assets/
│   └── report_template.md     # copy this for report.md
├── tests/                     # synthetic fixture + parser/comparison tests
└── evals/
    └── evals.json             # sample review prompts
```

## Bundle contents

`run_review.sh` creates `reviews/<timestamp>/` with:

| file | purpose |
|---|---|
| `step0.md` | exact request + skill text the agent saw; read this first |
| `step0_sections.json` | headings, section paths, line numbers |
| `summary.md` | session stats, API errors separated, flags, failures, turn index |
| `windows.md` / `windows/T*.md` | short windows around trouble spots |
| `windows_index.json` | machine index for cheap notes and spot checks |
| `api_errors.md` | 503s and other infrastructure noise, not skill failures |
| `manifest.json` | counts, tools, files, tokens, sizing decision |
| `cheap_batches.json` | whether cheap notes are needed, and the batches |
| `flags.csv` | one row per turn, for quick sorting |

The strong reviewer adds `report.md`, `findings.json`, and optionally
`notes/all.jsonl`.

## Model roles and cost

| Role | Model class | Job |
|---|---|---|
| Script | none | parse, group, classify, clip, size |
| Cheap note-taker | flash / low-thinking | one JSON note per window |
| Strong reviewer | high-thinking | final report and findings |

A small session (roughly 13k transcript tokens, or windows under about 12k
tokens) skips the cheap stage. A 60k-token transcript can still produce only 9k
tokens of flagged windows, which also skips it. The decision is written to
`manifest.pipeline`; follow it. Override with `--cheap-threshold-tokens`,
`--force-cheap`, or `--no-cheap`.

## Useful commands

```bash
# inspect an unfamiliar exporter before trusting a review
python3 scripts/agy_review.py transcript_full.jsonl --inspect

# pull raw rows for a spot check
python3 scripts/agy_review.py transcript_full.jsonl --show-steps 29,54,70

# validate cheap notes
python3 scripts/agy_review.py --validate-notes RUN_DIR/notes/all.jsonl \
  --windows-index RUN_DIR/windows_index.json

# validate the report sidecar
python3 scripts/agy_review.py --validate-findings RUN_DIR/findings.json

# compare several sessions
python3 scripts/compare_runs.py reviews/*/findings.json \
  --out reviews/comparison.md \
  --json reviews/comparison.json
```

## Tests

```bash
python3 -m pytest -q tests
```

The synthetic fixture covers a tool failure, API retries, edit-after-failure, a
repeated call, a third read, and a slow call.

## Adapting to a different exporter

Run `--inspect` first. If row kinds are wrong, read
`references/transcript_schema.md`, change only the normalisation layer in
`scripts/agy_review.py`, and rerun the tests.

## Security

Session transcripts can contain source code, credentials, customer data, and
local paths. The workspace blocks `.env` reads, but treat transcripts as
sensitive. Use approved models and storage, and redact before sharing outside
your team.
