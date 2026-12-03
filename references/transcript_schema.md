# Agy / Antigravity transcript shape

This package is built around the shape of a typical `agy` CLI session, not
around one exact exporter version. The parser is intentionally tolerant: it
accepts JSONL or a JSON array, and it looks for common field aliases. Use
`--inspect` on a new transcript before trusting a review.

## Typical row mix

A normal session looks like this:

| source | type | status | rows in a sample | meaning |
|---|---|---|---|---|
| `USER_EXPLICIT` | `USER_INPUT` | `DONE` | 1 | the request plus the skill text the agent was given |
| `MODEL` | `PLANNER_RESPONSE` | `DONE` | 46 | one assistant turn; may contain thinking, text, tokens, and tool calls |
| `MODEL` | `GENERIC` | `DONE` | 75 | one tool result / generic model row |
| `SYSTEM` | `ERROR_MESSAGE` | `DONE` | 4 | API or infrastructure errors (for example 503s) |

In that sample, the 46 planner rows contain 75 tool calls and the 75 `GENERIC`
rows are their results, one per call. A turn with six tool calls has six result
rows after it. A turn with no tool calls still has a `PLANNER_RESPONSE` row and
may carry the final answer.

Do not assume the counts always match. The parser pairs calls to results by
tool-call ID when present, then by tool name, then by order. It creates a
synthetic call if a result has no matching call and flags a missing result if a
call has no row.

## Fields

| field | sample meaning |
|---|---|
| `step_index` | global row number; the report cites these |
| `source` | `USER_EXPLICIT`, `MODEL`, `SYSTEM` |
| `type` | `USER_INPUT`, `PLANNER_RESPONSE`, `GENERIC`, `ERROR_MESSAGE` |
| `status` | often `DONE` even when the tool failed; do not use it as the only failure signal |
| `created_at` | ISO timestamp, usually UTC |
| `content` | assistant text, user text, or tool-result text |
| `model` | model name on planner rows |
| `input_tokens` / `cache_read_tokens` / `output_tokens` | token accounting on planner rows |
| `tool_calls` | list on planner rows; usually absent on result rows |
| `thinking` | optional reasoning text |
| `error` | object/text on system error rows |

A tool call usually looks like this:

```json
{
  "id": "call-7",
  "name": "run_command",
  "args": {
    "CommandLine": "python author_fill.py",
    "WaitMsBeforeAsync": 1000,
    "toolSummary": "run the filler"
  }
}
```

Arg keys are often PascalCase (`Path`, `Content`, `Target`, `Replacement`,
`CommandLine`, `StartLine`, `EndLine`) but the parser also accepts lowercase
variants. `WaitMsBeforeAsync` and `toolSummary` are ignored when detecting
repeated calls.

A successful result looks like:

```text
Command exited with code 0.
Command output:
...
```

A failed result looks like:

```text
Command exited with code 1.
Command output:
Traceback (most recent call last):
  ...
ValueError: boom
```

That is why `status: DONE` is not enough. The script looks for nonzero exit
codes, tracebacks on command tools, exception lines at the end of the output,
explicit error fields, and error statuses. It keeps the tail of failures when
clipping windows because the exception is at the bottom.

An API error row is separate:

```json
{
  "step_index": 16,
  "source": "SYSTEM",
  "type": "ERROR_MESSAGE",
  "status": "DONE",
  "error": {"code": 503, "message": "503 UNAVAILABLE"}
}
```

These are grouped into `E01`, `E02`, … and written to `api_errors.md`. They are
never counted as real tool failures or Five-rules violations.

## Step 0

The first `USER_INPUT` usually contains both the user request and the full skill
text. That is what the agent saw, so it is the review target. The script writes
it verbatim to `step0.md`, extracts Markdown headings, and pulls the
`## Five rules` list into `manifest.step0.five_rules`.

If the first user row does not contain the skill (some exporters split it), pass
the skill file explicitly:

```bash
python3 scripts/agy_review.py transcript_full.jsonl \
  --skill-text path/to/SKILL.md \
  --out review/session-01
```

The transcript text still goes to `step0.md`; the external text is appended and
used for section extraction. The skill hash is computed from the text used for
sections.

## Adapting to a different exporter

Run:

```bash
python3 scripts/agy_review.py transcript_full.jsonl --inspect
```

Look at the reported kinds and the first eight rows. If user/assistant/result/
system rows are misclassified, change only the normalisation layer:

1. **Field aliases** — `STEP_KEYS`, `SOURCE_KEYS`, `TYPE_KEYS`, `CONTENT_KEYS`,
   `TOOL_CALL_KEYS`, `ERROR_KEYS`, `TIMESTAMP_KEYS`, `TOKEN_KEYS`.
2. **Kind classification** — `normalise_row()`; the `kind` decides how rows are
   grouped.
3. **Tool call extraction** — `extract_calls()`; add wrappers such as
   `function.name` / `function.arguments`, or a different result key.
4. **Result pairing** — `attach_results()`; add ID/name fields if the exporter
   uses them.
5. **Failure classification** — `classify_failure()`; add exporter-specific
   error flags, but keep traceback detection restricted to command tools so a
   read_file result containing a log is not mistaken for a failed command.
6. **API classification** — `api_classification()`; add infrastructure patterns,
   never classify ordinary exit-code failures as API errors.
7. **Durations** — `extract_duration_ms()`; add duration fields. If absent, the
   parser falls back to the gap between the planner row and the result row.
8. **Step-0 structure** — only if the skill uses a different heading style than
   Markdown `#` headings.

After any change:

```bash
python3 -m pytest -q tests
python3 scripts/agy_review.py tests/fixtures/mini_session.jsonl --out /tmp/agy_check
```

The synthetic fixture exercises a turn, a failed command, API retries, an
edit-after-failure, a repeated call, a third read, and a slow call. If those
still show up, the parser is healthy.

## What the parser does not know

- It cannot tell whether a failed probe was sensible. That is a judgment call
  for the reviewer.
- It cannot tell whether an edit after a failure was the right fix without
  reading the error and the diff.
- It cannot know that a repeated command was a verification step unless it sees
  an edit between the calls; it uses that as a heuristic.
- It cannot recover missing tool results. A call with no result is flagged as
  `missing_result` and must be treated as a transcript limitation.
- It does not redact secrets. Treat transcripts as sensitive; use approved
  models and storage.

## Security note

Session transcripts can contain source code, credentials, customer data, and
local paths. Do not send the whole transcript to a third-party model by default.
The cheap stage is designed to send only clipped windows; the strong stage can
run locally or in the same trusted environment. Redact before sharing outside
the team.
