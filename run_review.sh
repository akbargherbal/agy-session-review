#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_DIR="${AGY_REVIEW_SKILL:-$HERE}"
TRANSCRIPT="${TRANSCRIPT:-$HERE/transcript_full.jsonl}"
PYTHON="${PYTHON:-python3}"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "ERROR: $PYTHON not found. Install Python 3.9+ or set PYTHON=python." >&2
  exit 1
fi

if [[ ! -f "$TRANSCRIPT" ]]; then
  echo "ERROR: transcript not found: $TRANSCRIPT" >&2
  echo "Drop the agy session file there, named transcript_full.jsonl." >&2
  exit 1
fi

if [[ ! -s "$TRANSCRIPT" ]]; then
  echo "ERROR: transcript is empty: $TRANSCRIPT" >&2
  exit 1
fi

if head -c 500 "$TRANSCRIPT" | grep -q '"_placeholder"'; then
  echo "ERROR: transcript_full.jsonl is still the placeholder." >&2
  echo "Replace it with the real agy transcript, then run this again." >&2
  exit 1
fi

if [[ ! -f "$SKILL_DIR/scripts/agy_review.py" ]]; then
  echo "ERROR: agy_review.py not found under: $SKILL_DIR" >&2
  echo "Set AGY_REVIEW_SKILL=/path/to/agy-session-review and retry." >&2
  exit 1
fi

STAMP="$(date +%Y%m%d-%H%M%S)"
RUN_DIR="$(mktemp -d "$HERE/reviews/$STAMP-XXXXXX")"
chmod 755 "$RUN_DIR"

"$PYTHON" "$SKILL_DIR/scripts/agy_review.py" "$TRANSCRIPT" --out "$RUN_DIR" "$@"

# A symlink is convenient on macOS/Linux. Keep a plain-text pointer for
# Windows and for environments where symlinks are not permitted.
LATEST_LINK="$HERE/reviews/latest"
rm -rf "$LATEST_LINK"
if ln -s "$(basename "$RUN_DIR")" "$LATEST_LINK" 2>/dev/null; then
  :
fi
printf '%s\n' "$RUN_DIR" > "$HERE/reviews/LATEST"

"$PYTHON" - "$RUN_DIR/manifest.json" <<'PY'
import json
import sys

path = sys.argv[1]
with open(path, encoding="utf-8") as handle:
    manifest = json.load(handle)
counts = manifest["counts"]
pipeline = manifest["pipeline"]
print()
print(f"RUN_DIR={path.rsplit('/', 1)[0]}")
print(f"TURNS={counts['turns']} CALLS={counts['calls']} FAILURES={counts['failed_calls']} WINDOWS={counts['flagged_turns']}")
print(f"CHEAP_NOTES={'yes' if pipeline['needs_cheap_notes'] else 'no'} — {pipeline['cheap_reason']}")
PY

cat <<EOF

Bundle: $RUN_DIR
Latest: $HERE/reviews/latest (or read $HERE/reviews/LATEST)
Next: follow $HERE/PROMPT.md and write report.md + findings.json in the bundle.
EOF
