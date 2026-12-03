# Prompt: review this agy session

You are the review lead. Review the agy session in this package and write a
skill-improvement report. Do not modify the transcript or the skill itself.

## Paths

All paths below are relative to the directory that contains this file.

- Transcript: `transcript_full.jsonl`
- Review skill: `SKILL.md`
- Workspace: the current directory
- Output: the run directory printed by `run_review.sh`

If `transcript_full.jsonl` is still the placeholder, empty, or unreadable, stop
and ask me to replace it. Do not invent a session.

## Workflow

1. Read `SKILL.md` and follow it exactly.

2. Run the deterministic prep:

   ```bash
   bash run_review.sh
   ```

   This prints `RUN_DIR=...`. Use that directory for all outputs. If the
   environment cannot create symlinks, the same path is written to
   `reviews/LATEST`.

3. Read, in this order:
   - `RUN_DIR/step0.md` — the request and skill text the agent saw;
   - `RUN_DIR/step0_sections.json` — exact headings and line numbers;
   - `RUN_DIR/summary.md` — shape, failures, flags, API errors;
   - `RUN_DIR/manifest.json` — counts, tools, files, and the sizing decision.

4. **Cheap stage (optional, only if the manifest says so).**
   - If `manifest.pipeline.needs_cheap_notes` is `false`, skip it. Do not spawn
     a second agent.
   - If it is `true`, read `RUN_DIR/cheap_batches.json`. Spawn one cheap
     flash-class subagent per batch using `agents/window-note.md`.
   - Save notes to `RUN_DIR/notes/all.jsonl` and validate them:

     ```bash
     python3 scripts/agy_review.py \
       --validate-notes RUN_DIR/notes/all.jsonl \
       --windows-index RUN_DIR/windows_index.json
     ```

   - If subagents are unavailable, do one strong pass over
     `RUN_DIR/windows.md` instead.

5. **Strong review.** Read `RUN_DIR/step0.md`, `RUN_DIR/summary.md`, and either
   `RUN_DIR/windows.md` or `RUN_DIR/notes/all.jsonl`. Also read
   `RUN_DIR/api_errors.md` when API errors exist.

   Write:
   - `RUN_DIR/report.md`, starting from `assets/report_template.md`;
   - `RUN_DIR/findings.json`, following `references/report_format.md`.

   Requirements:
   - every finding cites exact step numbers and an exact skill section;
   - every rule in the step-0 Five rules section is marked `followed`,
     `violated`, or `no evidence`;
   - API errors such as 503s are context, never skill findings;
   - workarounds the agent invented are listed with keep/fold/forbid decisions;
   - the report ends with a small prioritized list of skill edits.

6. **Spot-check 2–3 findings against raw rows.** Use different finding types,
   for example one failure, one repeat, and one edit-after-failure:

   ```bash
   python3 scripts/agy_review.py transcript_full.jsonl --show-steps 29,54,70
   ```

   Correct the report and sidecar if the raw rows disagree. Record the checks in
   `findings.json.spot_checks`.

7. **Validate the sidecar:**

   ```bash
   python3 scripts/agy_review.py --validate-findings RUN_DIR/findings.json
   ```

   Fix validation errors before finishing.

8. **Compare across runs only when I ask.** If there are two or more
   `findings.json` files:

   ```bash
   python3 scripts/compare_runs.py \
     reviews/*/findings.json \
     --out reviews/comparison.md \
     --json reviews/comparison.json
   ```

   Report which findings are `systemic`, `recurring`, or `one-off`. A finding
   present in every run is a skill flaw; a one-off is probably noise.

## Finish

Reply with:

- the absolute path to `report.md`;
- the absolute path to `findings.json`;
- whether the cheap stage was used or skipped, and why;
- the 3–5 most important skill edits;
- any finding you could not verify.

Do not give me a generic session summary. The report must be actionable against
the skill.
