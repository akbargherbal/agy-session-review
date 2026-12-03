#!/usr/bin/env python3
"""
agy_review.py — turn an Antigravity / agy CLI transcript into a review bundle.

The script is deliberately deterministic: it does not call an LLM. It parses a
JSONL transcript, groups rows into turns, separates API/infrastructure errors
from real tool failures, flags suspicious behaviour, and writes short Markdown
windows whose failure tails preserve the end of tracebacks.

Typical use:

    python3 scripts/agy_review.py transcript_full.jsonl --out review/session-01
    python3 scripts/agy_review.py transcript_full.jsonl --show-steps 29,54,70
    python3 scripts/agy_review.py --inspect transcript_full.jsonl

The bundle produced in --out is consumed by a strong reviewer agent. A cheap
model stage is optional and is recommended only when windows are large; see
cheap_batches.json and the `needs_cheap_notes` decision in manifest.json.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

VERSION = "1.0.0"
SCHEMA_VERSION = "1.0"

CONTENT_KEYS = ("content", "text", "message", "output", "result", "tool_result")
THINKING_KEYS = ("thinking", "reasoning", "reasoning_content", "thought")
TOOL_CALL_KEYS = ("tool_calls", "toolCalls", "calls", "tool_call", "toolCall")
ERROR_KEYS = ("error", "error_message", "errorMessage")
TIMESTAMP_KEYS = ("created_at", "timestamp", "time", "createdAt", "created")
STEP_KEYS = ("step_index", "stepIndex", "index", "step", "id")
SOURCE_KEYS = ("source", "role", "actor")
TYPE_KEYS = ("type", "row_type", "rowType", "kind")
STATUS_KEYS = ("status", "state")
MODEL_KEYS = ("model", "model_name", "modelName")
TOKEN_KEYS = {
    "input": ("input_tokens", "inputTokens", "prompt_tokens", "promptTokens"),
    "cache_read": ("cache_read_tokens", "cacheReadTokens", "cached_tokens", "cachedTokens"),
    "output": ("output_tokens", "outputTokens", "completion_tokens", "completionTokens"),
}

READ_TOOLS = {
    "read_file", "read", "view_file", "open_file", "cat", "read_text_file",
}
WRITE_TOOLS = {
    "write_file", "create_file", "write", "save_file", "save", "create",
}
EDIT_TOOLS = {
    "edit_file", "edit", "replace", "apply_patch", "patch", "str_replace",
}
COMMAND_TOOLS = {
    "run_command", "bash", "shell", "execute_command", "terminal", "command",
    "exec", "run_terminal_cmd", "run_shell_command",
}
MUTATION_TOOLS = WRITE_TOOLS | EDIT_TOOLS

META_ARG_KEYS = {
    "toolSummary", "WaitMsBeforeAsync", "waitMsBeforeAsync", "wait_ms_before_async",
    "timeout", "timeoutMs", "timeout_ms", "description",
}

FLAG_ORDER = [
    "tool_fail", "failure_streak", "edit_after_fail", "repeat_call",
    "reread_file", "slow_tool", "big_output", "missing_result",
    "doubt_in_thinking", "gap", "api_retry",
]

FLAG_SCORES = {
    "tool_fail": 100,
    "failure_streak": 80,
    "edit_after_fail": 75,
    "repeat_call": 65,
    "reread_file": 45,
    "slow_tool": 40,
    "big_output": 25,
    "missing_result": 55,
    "doubt_in_thinking": 15,
    "gap": 10,
    "api_retry": 5,
}

API_PATTERNS = (
    r"\b(?:http|status|code|error)[\s:=]*\b(?:429|500|502|503|504|529)\b",
    r"\b(?:429|500|502|503|504|529)\b",
    r"rate[\s_-]*limit",
    r"too many requests",
    r"overloaded",
    r"temporarily unavailable",
    r"service unavailable",
    r"upstream",
    r"connection (?:reset|refused|aborted)",
    r"timed? out",
    r"timeout",
    r"quota",
    r"capacity",
    r"internal server error",
    r"server error",
    r"network error",
    r"unavailable",
)

DOUBT_RE = re.compile(
    r"\b(maybe|perhaps|not sure|unsure|unclear|i think|i guess|probably|"
    r"might be|could be|let me (?:check|verify|inspect)|wait)\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------


def first_present(mapping: Any, keys: Iterable[str]) -> Any:
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def to_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, dict):
                text = first_present(item, ("text", "content", "message", "output"))
                if text is not None:
                    parts.append(as_text(text))
                else:
                    parts.append(json.dumps(item, ensure_ascii=False, default=str))
            else:
                parts.append(as_text(item))
        return "\n".join(p for p in parts if p)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
    return str(value)


def error_to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                value = json.loads(stripped)
            except json.JSONDecodeError:
                return value
        else:
            return value
    if isinstance(value, dict):
        for key in (
            "message", "error", "detail", "details", "description", "code",
            "status", "body", "reason",
        ):
            if value.get(key) is not None:
                head = f"{key}: {as_text(value[key])}"
                rest = {
                    k: v for k, v in value.items()
                    if k not in {"message", "detail", "details", "description", "body", "reason"}
                }
                if rest:
                    return head + "\n" + json.dumps(rest, ensure_ascii=False, indent=2, default=str)
                return head
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
    return as_text(value)


def clean_text(value: Any) -> str:
    text = as_text(value)
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return text.strip("\n")


def parse_timestamp(value: Any) -> Optional[datetime]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds > 10_000_000_000:
            seconds /= 1000.0
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        try:
            return parse_timestamp(float(text))
        except ValueError:
            return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def approx_tokens(text: str) -> int:
    return int(math.ceil(len(text) / 4.0))


def fmt_num(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.1f}"
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value)


def fmt_seconds(value: Optional[float]) -> str:
    if value is None:
        return "—"
    if value < 10:
        return f"{value:.1f}s"
    if value < 120:
        return f"{value:.0f}s"
    return f"{value / 60.0:.1f}m"


def pct(values: list[float], p: float) -> Optional[float]:
    if not values:
        return None
    values = sorted(values)
    if len(values) == 1:
        return float(values[0])
    pos = (len(values) - 1) * p
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(values[lo])
    return float(values[lo] + (values[hi] - values[lo]) * (pos - lo))


def slugify(text: str, max_len: int = 80) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:max_len].strip("-") or "item"


def clip_text(text: str, limit: int, mode: str = "normal") -> str:
    """Clip text, keeping the tail when the tail contains the diagnosis."""
    text = clean_text(text)
    if limit <= 0 or len(text) <= limit:
        return text
    if mode == "failure":
        marker_base = f"\n... [omitted {{n}} chars] ...\n"
        if "Traceback (most recent call last)" in text:
            head = text[: min(260, max(80, limit // 3))]
            budget = max(120, limit - len(head) - 48)
            tail = text[-budget:]
            omitted = len(text) - len(head) - len(tail)
            return head + marker_base.format(n=omitted) + tail
        budget = max(120, limit - 48)
        tail = text[-budget:]
        omitted = len(text) - len(tail)
        return marker_base.format(n=omitted).lstrip("\n") + tail
    if mode == "args":
        budget = max(120, limit - 48)
        head = text[:budget]
        omitted = len(text) - len(head)
        return head + f"\n... [{omitted} chars omitted] ..."
    marker = "\n... [{n} chars omitted] ...\n"
    head_len = max(200, int(limit * 0.55))
    tail_len = max(200, limit - head_len - 48)
    head = text[:head_len]
    tail = text[-tail_len:]
    omitted = max(0, len(text) - len(head) - len(tail))
    return head + marker.format(n=omitted) + tail


# ---------------------------------------------------------------------------
# Transcript loading and normalisation
# ---------------------------------------------------------------------------


def _unwrap_row(obj: Any) -> Any:
    if not isinstance(obj, dict):
        return obj
    if any(k in obj for k in ("step_index", "stepIndex", "source", "type")):
        return obj
    for key in ("step", "row", "record", "event", "data", "payload"):
        inner = obj.get(key)
        if isinstance(inner, dict) and any(
            k in inner for k in ("step_index", "stepIndex", "source", "type")
        ):
            merged = dict(obj)
            merged.update(inner)
            return merged
    return obj


def load_rows(path: Path) -> list[dict]:
    raw_text = path.read_text(encoding="utf-8", errors="replace")
    if not raw_text.strip():
        return []

    data: Any = None
    stripped = raw_text.lstrip()
    if stripped.startswith("[") or stripped.startswith("{"):
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError:
            data = None

    if data is None:
        rows = []
        for lineno, line in enumerate(raw_text.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{path}:{lineno}: invalid JSON: {exc}") from exc
            if isinstance(obj, list):
                rows.extend(obj)
            else:
                rows.append(obj)
        data = rows

    if isinstance(data, dict):
        for key in ("rows", "steps", "transcript", "events", "data", "items"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
        else:
            data = [data]
    if not isinstance(data, list):
        raise SystemExit(f"{path}: expected a JSON array, object, or JSONL rows")

    return [_unwrap_row(obj) for obj in data if isinstance(obj, dict)]


def iter_json_items(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8", errors="replace")
    if not text.strip():
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        for key in ("notes", "findings", "items", "rows"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
        else:
            data = [data]
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    items = []
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"{path}:{lineno}: invalid JSON: {exc}") from exc
        if isinstance(obj, dict):
            items.append(obj)
    return items


@dataclass
class Row:
    step: int
    order: int
    source: str
    type: str
    status: str
    content: str
    error: Any
    thinking: str
    tool_calls_raw: Any
    model: str
    input_tokens: Optional[int]
    cache_read_tokens: Optional[int]
    output_tokens: Optional[int]
    created_at: Optional[datetime]
    raw: dict
    kind: str = "other"

    @property
    def text(self) -> str:
        if self.content:
            return self.content
        return error_to_text(self.error)


def normalise_row(obj: dict, order: int) -> Row:
    step = to_int(first_present(obj, STEP_KEYS))
    if step is None:
        step = order

    source = as_text(first_present(obj, SOURCE_KEYS)).upper()
    row_type = as_text(first_present(obj, TYPE_KEYS)).upper()
    status = as_text(first_present(obj, STATUS_KEYS)).upper()
    model = as_text(first_present(obj, MODEL_KEYS))
    thinking = clean_text(first_present(obj, THINKING_KEYS))
    tool_calls_raw = first_present(obj, TOOL_CALL_KEYS)
    error = first_present(obj, ERROR_KEYS)
    content = clean_text(first_present(obj, CONTENT_KEYS))
    created_at = parse_timestamp(first_present(obj, TIMESTAMP_KEYS))

    input_tokens = to_int(first_present(obj, TOKEN_KEYS["input"]))
    cache_read_tokens = to_int(first_present(obj, TOKEN_KEYS["cache_read"]))
    output_tokens = to_int(first_present(obj, TOKEN_KEYS["output"]))

    source_u = source.upper()
    type_u = row_type.upper()
    if "USER" in source_u or "USER" in type_u:
        kind = "user"
    elif "SYSTEM" in source_u or "ERROR_MESSAGE" in type_u:
        kind = "system"
    elif (
        "PLANNER_RESPONSE" in type_u
        or "ASSISTANT" in type_u
        or "MODEL_RESPONSE" in type_u
        or ("MODEL" in source_u and tool_calls_raw)
    ):
        kind = "assistant"
    elif (
        "GENERIC" in type_u
        or "TOOL_RESULT" in type_u
        or "TOOL_OUTPUT" in type_u
        or source_u in {"TOOL", "TOOL_RESULT"}
    ):
        kind = "result"
    else:
        kind = "other"

    return Row(
        step=step,
        order=order,
        source=source,
        type=row_type,
        status=status,
        content=content,
        error=error,
        thinking=thinking,
        tool_calls_raw=tool_calls_raw,
        model=model,
        input_tokens=input_tokens,
        cache_read_tokens=cache_read_tokens,
        output_tokens=output_tokens,
        created_at=created_at,
        raw=obj,
        kind=kind,
    )


@dataclass
class Call:
    name: str
    args: Any
    args_text: str
    call_id: str
    raw: dict
    start_step: int
    result_text: str = ""
    result_row: Optional[Row] = None
    result_step: Optional[int] = None
    duration_s: Optional[float] = None
    duration_source: str = ""
    status: str = ""
    is_failure: bool = False
    failure_reason: str = ""
    synthetic: bool = False
    flags: list[str] = field(default_factory=list)

    @property
    def tool_key(self) -> str:
        return self.name.strip().lower()

    @property
    def is_read(self) -> bool:
        return self.tool_key in READ_TOOLS

    @property
    def is_mutation(self) -> bool:
        return self.tool_key in MUTATION_TOOLS

    @property
    def is_command(self) -> bool:
        return self.tool_key in COMMAND_TOOLS

    def path(self) -> str:
        args = normalise_args(self.args)
        if isinstance(args, dict):
            for key in (
                "Path", "path", "file", "filename", "filepath", "file_path",
                "Target", "target", "uri", "url",
            ):
                value = args.get(key)
                if isinstance(value, str) and value.strip():
                    return normalise_path(value)
        return ""

    def command(self) -> str:
        args = normalise_args(self.args)
        if isinstance(args, dict):
            for key in ("CommandLine", "command", "cmd", "script", "shell_command"):
                value = args.get(key)
                if isinstance(value, str):
                    return value.strip()
        if isinstance(args, str):
            return args.strip()
        return ""

    def signature(self) -> str:
        args = normalise_args(self.args)
        if isinstance(args, dict):
            args = {k: v for k, v in args.items() if k not in META_ARG_KEYS}
        try:
            stable = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
        except TypeError:
            stable = repr(args)
        return f"{self.tool_key}|{stable}"


def normalise_args(args: Any) -> Any:
    if isinstance(args, str):
        stripped = args.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                return args
    return args


def normalise_path(path: str) -> str:
    path = path.strip().strip("'\"")
    if path.startswith("file://"):
        path = path[7:]
    return path


def extract_calls(row: Row) -> list[Call]:
    raw_calls = row.tool_calls_raw
    if raw_calls is None:
        raw_calls = row.raw.get("toolCalls") or row.raw.get("calls")
    if isinstance(raw_calls, str):
        try:
            raw_calls = json.loads(raw_calls)
        except json.JSONDecodeError:
            raw_calls = None
    if isinstance(raw_calls, dict):
        for key in ("calls", "tool_calls", "items", "results"):
            if isinstance(raw_calls.get(key), list):
                raw_calls = raw_calls[key]
                break
        else:
            raw_calls = [raw_calls]
    if not isinstance(raw_calls, list):
        return []

    calls: list[Call] = []
    for index, item in enumerate(raw_calls):
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else {}
        name = (
            first_present(item, ("name", "tool", "tool_name", "recipient_name", "recipient"))
            or first_present(fn, ("name",))
            or "unknown"
        )
        args = first_present(item, ("args", "arguments", "input", "parameters", "params"))
        if args is None and fn:
            args = first_present(fn, ("arguments", "args"))
        args = normalise_args(args)
        call_id = as_text(
            first_present(item, ("id", "call_id", "tool_call_id", "toolCallId"))
        )
        if not call_id:
            call_id = f"{row.step}:{index}"
        result_inline = first_present(
            item, ("result", "output", "result_text", "tool_result")
        )
        call = Call(
            name=as_text(name) or "unknown",
            args=args,
            args_text=clean_text(args),
            call_id=call_id,
            raw=item,
            start_step=row.step,
        )
        if result_inline is not None:
            call.result_text = clean_text(result_inline)
            call.result_step = row.step
        calls.append(call)
    return calls


def result_text_from_row(row: Row) -> str:
    text = row.content
    if not text and row.error is not None:
        text = error_to_text(row.error)
    if not text:
        for key in ("result", "output", "tool_result", "text", "message", "content"):
            value = row.raw.get(key)
            if value is not None:
                text = clean_text(value)
                if text:
                    break
    return text


def extract_duration_ms(obj: dict) -> Optional[float]:
    for key, multiplier in (
        ("duration_ms", 1.0),
        ("durationMs", 1.0),
        ("elapsed_ms", 1.0),
        ("elapsedMs", 1.0),
        ("latency_ms", 1.0),
        ("latencyMs", 1.0),
        ("time_ms", 1.0),
        ("timeMs", 1.0),
        ("duration_s", 1000.0),
        ("durationSeconds", 1000.0),
        ("elapsed_seconds", 1000.0),
        ("elapsed", 1000.0),
        ("duration", 1000.0),
    ):
        value = obj.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value) * multiplier
    return None


def classify_failure(call: Call) -> tuple[bool, str]:
    call_text = clean_text(call.result_text)
    status = call.status.upper()
    if status in {"ERROR", "FAILED", "FAILURE", "CANCELLED"}:
        return True, f"status={status}"
    if call.raw.get("is_error") is True or call.raw.get("isError") is True:
        return True, "is_error=true"
    if call.raw.get("error"):
        return True, "call error field"
    if call.result_row is not None:
        if call.result_row.status.upper() in {"ERROR", "FAILED", "FAILURE"}:
            return True, f"result status={call.result_row.status}"
        if call.result_row.raw.get("is_error") is True or call.result_row.raw.get("isError") is True:
            return True, "result is_error=true"
        if call.result_row.error:
            return True, "result error field"

    if not call_text:
        return False, ""

    if call.is_command:
        exit_match = re.search(
            r"(?:command|process|shell|script)?\s*exited with (?:code|status)\s+([1-9]\d*)",
            call_text,
            re.IGNORECASE,
        )
        if not exit_match:
            exit_match = re.search(
                r"(?:exit|exit_code|returncode|return code)\s*[:=]\s*([1-9]\d*)",
                call_text,
                re.IGNORECASE,
            )
        if exit_match:
            return True, f"exit code {exit_match.group(1)}"
        if "Traceback (most recent call last)" in call_text:
            return True, "traceback"
        tail_lines = [ln.strip() for ln in call_text.splitlines() if ln.strip()][-8:]
        for line in reversed(tail_lines):
            if re.match(
                r"^(?:[A-Za-z_][\w.]*(?:Error|Exception)|Error|Exception)(?::|$)",
                line,
            ):
                return True, line[:160]
            if re.match(r"^(?:fatal|error):\s", line, re.IGNORECASE):
                return True, line[:160]
        if re.search(
            r"\b(?:command not found|No such file or directory|Permission denied|"
            r"not recognized as an internal or external command)\b",
            call_text,
            re.IGNORECASE,
        ):
            return True, "shell error text"

    if call.tool_key in WRITE_TOOLS | EDIT_TOOLS | READ_TOOLS:
        head = call_text.lstrip()[:240]
        if re.match(r"^(?:error|failed|unable to|could not|not found)\b", head, re.IGNORECASE):
            return True, head.splitlines()[0][:160]
    return False, ""


def api_classification(row: Row) -> tuple[bool, bool, str]:
    """Return (is_infrastructure_row, is_api_like, detail)."""
    if row.kind != "system":
        return False, False, ""
    text = clean_text(row.text)
    if not text:
        text = error_to_text(row.error)
    is_api = any(re.search(pattern, text, re.IGNORECASE) for pattern in API_PATTERNS)
    detail = ""
    code_match = re.search(r"\b(429|500|502|503|504|529)\b", text)
    if code_match:
        detail = f"HTTP {code_match.group(1)}"
    elif is_api:
        for pattern in API_PATTERNS:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                detail = match.group(0)
                break
    if not detail:
        detail = (text.splitlines()[0] if text else "system error")[:120]
    return True, is_api, detail


@dataclass
class Turn:
    index: int
    planner: Row
    result_rows: list[Row] = field(default_factory=list)
    calls: list[Call] = field(default_factory=list)
    flags: set[str] = field(default_factory=set)
    api_group: Optional[str] = None
    api_wait_s: Optional[float] = None
    gap_s: Optional[float] = None

    @property
    def step_start(self) -> int:
        return self.planner.step

    @property
    def step_end(self) -> int:
        steps = [self.planner.step] + [r.step for r in self.result_rows]
        return max(steps) if steps else self.planner.step

    @property
    def thinking(self) -> str:
        return self.planner.thinking

    @property
    def content(self) -> str:
        return self.planner.content

    @property
    def output_tokens(self) -> Optional[int]:
        return self.planner.output_tokens

    def has_failure(self) -> bool:
        return any(c.is_failure for c in self.calls)

    def last_timestamp(self) -> Optional[datetime]:
        stamps = [r.created_at for r in self.result_rows if r.created_at]
        if self.planner.created_at:
            stamps.append(self.planner.created_at)
        return max(stamps) if stamps else None

    def top_tools(self, n: int = 3) -> str:
        counts = Counter(c.name for c in self.calls)
        if not counts:
            return ""
        return ", ".join(f"{name}({count})" for name, count in counts.most_common(n))


@dataclass
class Analysis:
    rows: list[Row]
    turns: list[Turn]
    users: list[Row]
    system_rows: list[Row]
    api_groups: list[dict]
    step0_row: Optional[Row]
    step0_text: str
    skill_text: str
    headings: list[dict]
    sections: list[dict]
    five_rules: list[str]
    rules_section: Optional[dict]
    skill_title: str
    skill_hash: str


def build_analysis(path: Path, skill_text_override: Optional[str] = None) -> Analysis:
    raw_rows = load_rows(path)
    rows = [normalise_row(obj, order) for order, obj in enumerate(raw_rows, 1)]
    rows.sort(key=lambda r: (r.step, r.order))

    turns: list[Turn] = []
    users: list[Row] = []
    system_rows: list[Row] = []
    active: Optional[Turn] = None

    for row in rows:
        if row.kind == "assistant":
            active = Turn(index=len(turns) + 1, planner=row, calls=extract_calls(row))
            turns.append(active)
        elif row.kind == "user":
            users.append(row)
            active = None
        elif row.kind == "result":
            if active is not None:
                active.result_rows.append(row)
        elif row.kind == "system":
            system_rows.append(row)
            active = None

    for turn in turns:
        attach_results(turn)
        compute_durations(turn)
        for call in turn.calls:
            call.is_failure, call.failure_reason = classify_failure(call)

    api_groups = group_api_errors(system_rows, turns)
    attach_api_groups(api_groups, turns)
    compute_gaps(turns)
    compute_repeat_and_reread(turns)
    compute_turn_flags(turns)

    step0_row = users[0] if users else (rows[0] if rows else None)
    step0_text = clean_text(step0_row.text) if step0_row else ""
    skill_text = clean_text(skill_text_override) if skill_text_override else step0_text
    headings = parse_headings(skill_text)
    sections = parse_sections(skill_text, headings)
    five_rules, rules_section = extract_five_rules(sections)
    skill_title = next(
        (h["title"] for h in headings if h["level"] == 1),
        Path(path).stem,
    )
    skill_hash = hashlib.sha256(skill_text.encode("utf-8")).hexdigest()

    return Analysis(
        rows=rows,
        turns=turns,
        users=users,
        system_rows=system_rows,
        api_groups=api_groups,
        step0_row=step0_row,
        step0_text=step0_text,
        skill_text=skill_text,
        headings=headings,
        sections=sections,
        five_rules=five_rules,
        rules_section=rules_section,
        skill_title=skill_title,
        skill_hash=skill_hash,
    )


def attach_results(turn: Turn) -> None:
    calls = turn.calls
    for result_row in turn.result_rows:
        rid = as_text(
            first_present(result_row.raw, ("tool_call_id", "call_id", "toolCallId", "id"))
        )
        rname = as_text(
            first_present(result_row.raw, ("tool_name", "name", "tool", "recipient_name"))
        )
        match: Optional[Call] = None
        if rid:
            for call in calls:
                if call.call_id == rid and call.result_row is None:
                    match = call
                    break
        if match is None and rname:
            for call in calls:
                if call.name.lower() == rname.lower() and call.result_row is None:
                    match = call
                    break
        if match is None:
            for call in calls:
                if call.result_row is None:
                    match = call
                    break

        text = result_text_from_row(result_row)
        if match is None:
            match = Call(
                name=rname or "tool_result",
                args={},
                args_text="",
                call_id=rid or f"result:{result_row.step}",
                raw=result_row.raw,
                start_step=result_row.step,
                synthetic=True,
            )
            calls.append(match)
        match.result_row = result_row
        match.result_step = result_row.step
        match.result_text = text
        match.status = result_row.status or match.status

    # Some transcript formats keep the result inside the tool call itself.
    for call in calls:
        if not call.result_text:
            inline = first_present(call.raw, ("result", "output", "result_text", "tool_result"))
            if inline is not None:
                call.result_text = clean_text(inline)
                call.result_step = call.result_step or call.start_step


def compute_durations(turn: Turn) -> None:
    previous_timestamp = turn.planner.created_at
    for call in turn.calls:
        raw_duration = extract_duration_ms(call.raw)
        if raw_duration is None and call.result_row is not None:
            raw_duration = extract_duration_ms(call.result_row.raw)
        if raw_duration is not None:
            call.duration_s = max(0.0, raw_duration / 1000.0)
            call.duration_source = "reported"
        elif call.result_row is not None and call.result_row.created_at and previous_timestamp:
            call.duration_s = max(
                0.0, (call.result_row.created_at - previous_timestamp).total_seconds()
            )
            call.duration_source = "timestamp gap"
        if call.result_row is not None and call.result_row.created_at:
            previous_timestamp = call.result_row.created_at


def group_api_errors(system_rows: list[Row], turns: list[Turn]) -> list[dict]:
    groups: list[dict] = []
    for row in system_rows:
        is_infra, is_api, detail = api_classification(row)
        if not is_infra:
            continue
        if groups and row.step - groups[-1]["last_step"] <= 2:
            group = groups[-1]
            group["last_step"] = row.step
            group["attempts"] += 1
            group["details"].append(detail)
            group["texts"].append(clean_text(row.text or error_to_text(row.error)))
            group["last_timestamp"] = row.created_at
        else:
            groups.append(
                {
                    "id": f"E{len(groups) + 1:02d}",
                    "first_step": row.step,
                    "last_step": row.step,
                    "attempts": 1,
                    "is_api": is_api,
                    "details": [detail],
                    "texts": [clean_text(row.text or error_to_text(row.error))],
                    "last_timestamp": row.created_at,
                    "next_turn": None,
                    "wait_s": None,
                }
            )

    for group in groups:
        next_turn = next((t for t in turns if t.step_start > group["last_step"]), None)
        if next_turn is not None:
            group["next_turn"] = next_turn.index
            if next_turn.planner.created_at and group["last_timestamp"]:
                group["wait_s"] = max(
                    0.0,
                    (next_turn.planner.created_at - group["last_timestamp"]).total_seconds(),
                )
        group["is_api"] = group["is_api"] or any("HTTP" in d for d in group["details"])
        group["texts"] = [clip_text(text, 1800, "failure") for text in group["texts"]]
    return groups


def attach_api_groups(groups: list[dict], turns: list[Turn]) -> None:
    for group in groups:
        next_index = group.get("next_turn")
        if not next_index:
            continue
        turn = turns[next_index - 1]
        turn.api_group = group["id"]
        turn.api_wait_s = group.get("wait_s")
        turn.flags.add("api_retry")


def compute_gaps(turns: list[Turn], threshold: float = 60.0) -> None:
    for previous, turn in zip(turns, turns[1:]):
        end = previous.last_timestamp()
        if end and turn.planner.created_at:
            gap = (turn.planner.created_at - end).total_seconds()
            turn.gap_s = max(0.0, gap)
            if gap >= threshold and not turn.api_group:
                turn.flags.add("gap")


def compute_repeat_and_reread(turns: list[Turn]) -> None:
    last_signature: dict[str, dict] = {}
    repeated_groups: dict[str, list[dict]] = defaultdict(list)
    mutation_serial = 0
    path_edits: Counter[str] = Counter()
    path_reads: dict[str, dict] = {}
    path_read_count: Counter[str] = Counter()
    reread_groups: dict[str, list[dict]] = defaultdict(list)

    for turn in turns:
        for call in turn.calls:
            signature = call.signature()
            if call.is_read:
                path = call.path()
                if path:
                    path_read_count[path] += 1
                    previous = path_reads.get(path)
                    # "Read many times" starts at the third read of the same
                    # file. A second read is often legitimate context; a third
                    # with no edit in between is a loop signal.
                    if (
                        previous
                        and path_read_count[path] >= 3
                        and path_edits[path] == previous["edits"]
                    ):
                        call.flags.append("reread_file")
                        turn.flags.add("reread_file")
                        reread_groups[path].append(
                            {"turn": turn.index, "step": call.start_step, "call": call}
                        )
                    path_reads[path] = {
                        "turn": turn.index,
                        "step": call.start_step,
                        "edits": path_edits[path],
                    }
            else:
                occurrence = last_signature.get(signature)
                if occurrence and occurrence["mutation_serial"] == mutation_serial:
                    call.flags.append("repeat_call")
                    turn.flags.add("repeat_call")
                    repeated_groups[signature].append(
                        {"turn": turn.index, "step": call.start_step, "call": call}
                    )
                last_signature[signature] = {
                    "turn": turn.index,
                    "step": call.start_step,
                    "mutation_serial": mutation_serial,
                }

            if call.is_mutation and not call.is_failure:
                path = call.path()
                if path:
                    path_edits[path] += 1
                mutation_serial += 1

    # Store compact summaries on the turn objects for later markdown rendering.
    for turn in turns:
        for call in turn.calls:
            call.flags = sorted(set(call.flags), key=lambda f: FLAG_ORDER.index(f) if f in FLAG_ORDER else 99)

    # Attach summaries to the first turn only; useful for manifest/summary.
    for turn in turns:
        if not hasattr(turn, "repeat_groups"):
            turn.repeat_groups = {}  # type: ignore[attr-defined]
    for signature, occurrences in repeated_groups.items():
        if occurrences:
            first_turn = turns[occurrences[0]["turn"] - 1]
            first_turn.repeat_groups[slugify(signature, 90)] = {  # type: ignore[attr-defined]
                "signature": signature,
                "occurrences": [
                    {"turn": o["turn"], "step": o["step"], "tool": o["call"].name}
                    for o in occurrences
                ],
            }
    for turn in turns:
        if not hasattr(turn, "reread_groups"):
            turn.reread_groups = {}  # type: ignore[attr-defined]
    for path, occurrences in reread_groups.items():
        first_turn = turns[occurrences[0]["turn"] - 1]
        first_turn.reread_groups[slugify(path, 90)] = {  # type: ignore[attr-defined]
            "path": path,
            "occurrences": [
                {"turn": o["turn"], "step": o["step"]} for o in occurrences
            ],
        }


def compute_turn_flags(turns: list[Turn], slow_seconds: float = 8.0, big_output_chars: int = 8000) -> None:
    previous_had_failure = False
    for turn in turns:
        if any(c.is_failure for c in turn.calls):
            turn.flags.add("tool_fail")
        if previous_had_failure and any(c.is_mutation for c in turn.calls):
            turn.flags.add("edit_after_fail")

        seen_failure = False
        for call in turn.calls:
            if call.is_failure:
                seen_failure = True
            elif seen_failure and call.is_mutation:
                turn.flags.add("edit_after_fail")
                call.flags.append("edit_after_fail")

            if call.duration_s is not None and call.duration_s >= slow_seconds:
                turn.flags.add("slow_tool")
                call.flags.append("slow_tool")
            if len(call.result_text) >= big_output_chars:
                turn.flags.add("big_output")
                call.flags.append("big_output")
            if (
                call.result_row is None
                and not call.result_text
                and not call.synthetic
            ):
                turn.flags.add("missing_result")
                call.flags.append("missing_result")

        if turn.thinking and DOUBT_RE.search(turn.thinking):
            turn.flags.add("doubt_in_thinking")
        previous_had_failure = turn.has_failure()

    # Consecutive failing turns are a stronger signal than one failed command.
    streak: list[Turn] = []
    for turn in turns + [None]:  # type: ignore[list-item]
        if turn is not None and turn.has_failure():
            streak.append(turn)
        else:
            if len(streak) >= 2:
                for item in streak:
                    item.flags.add("failure_streak")
            streak = []

    for turn in turns:
        for call in turn.calls:
            call.flags = sorted(set(call.flags), key=lambda f: FLAG_ORDER.index(f) if f in FLAG_ORDER else 99)


# ---------------------------------------------------------------------------
# Step-0 / skill structure extraction
# ---------------------------------------------------------------------------


def parse_headings(text: str) -> list[dict]:
    headings = []
    in_fence = False
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if match:
            headings.append(
                {
                    "level": len(match.group(1)),
                    "title": match.group(2).strip(),
                    "line": lineno,
                }
            )
    return headings


def parse_sections(text: str, headings: list[dict]) -> list[dict]:
    lines = text.splitlines()
    sections = []
    stack: list[tuple[int, str]] = []
    for i, heading in enumerate(headings):
        level = heading["level"]
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, heading["title"]))
        path = " > ".join(title for _, title in stack)
        start = heading["line"]
        end = len(lines)
        for later in headings[i + 1:]:
            if later["level"] <= level:
                end = later["line"] - 1
                break
        body = "\n".join(lines[start:end]).strip("\n")
        sections.append(
            {
                "level": level,
                "title": heading["title"],
                "line": heading["line"],
                "end_line": end,
                "path": path,
                "text": body,
            }
        )
    return sections


def extract_five_rules(sections: list[dict]) -> tuple[list[str], Optional[dict]]:
    section = next(
        (s for s in sections if re.search(r"\bfive\s+rules\b", s["title"], re.IGNORECASE)),
        None,
    )
    rules_section = None
    if section is None:
        section = next(
            (s for s in sections if re.search(r"\brules\b", s["title"], re.IGNORECASE)),
            None,
        )
    if section is None:
        return [], None
    rules_section = section
    body = section["text"]
    items: list[str] = []
    current: Optional[str] = None
    for line in body.splitlines():
        bullet = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(.+?)\s*$", line)
        if bullet:
            if current:
                items.append(current.strip())
            current = bullet.group(1).strip()
        elif current and line.strip():
            current += " " + line.strip()
    if current:
        items.append(current.strip())

    # Some skills write the rules as a Markdown table or as one inline list.
    if not items or len(items) < 2:
        table_lines = [
            line.strip() for line in body.splitlines()
            if line.strip().startswith("|") and line.strip().endswith("|")
        ]
        if len(table_lines) >= 3:
            rows = []
            for line in table_lines:
                cells = [cell.strip() for cell in line.strip("|").split("|")]
                if all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells if cell):
                    continue
                rows.append(cells)
            if rows:
                header = [cell.lower() for cell in rows[0]]
                rule_col = 0
                for i, cell in enumerate(header):
                    if "rule" in cell or "instruction" in cell:
                        rule_col = i
                        break
                for cells in rows[1:]:
                    if rule_col < len(cells) and cells[rule_col]:
                        items.append(cells[rule_col])
        if len(items) < 2:
            inline = re.split(r"(?:(?<=^)|(?<=\s))\d+[.)]\s+", body)
            inline_items = [part.strip() for part in inline if part.strip()]
            if len(inline_items) > len(items):
                items = inline_items

    if not items:
        for line in body.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                items.append(stripped)
    return items, rules_section


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


def command_kind(command: str) -> str:
    command = command.strip()
    if not command:
        return "(empty)"
    # First command in a small shell pipeline is the useful label.
    segment = re.split(r"\s*(?:&&|\|\||;|\|)\s*", command)[0].strip()
    tokens = segment.split()
    if not tokens:
        return "(empty)"
    first = tokens[0].lower()
    if re.fullmatch(r"(?:python|python3|python\d+(?:\.\d+)?)", first):
        if len(tokens) > 1:
            if tokens[1] in {"-c", "--command"}:
                return "python -c"
            if tokens[1].startswith("-"):
                return "python " + tokens[1]
            return "python " + Path(tokens[1]).name
        return "python"
    if first in {"bash", "sh", "zsh"} and len(tokens) > 1 and tokens[1] in {"-c"}:
        return first + " -c"
    if first in {"sudo", "env"} and len(tokens) > 1:
        return first + " " + Path(tokens[1]).name
    return Path(tokens[0]).name


def tool_stats(turns: list[Turn]) -> dict:
    stats: dict[str, dict] = {}
    for turn in turns:
        for call in turn.calls:
            bucket = stats.setdefault(
                call.name,
                {
                    "calls": 0,
                    "failed": 0,
                    "durations": [],
                    "result_chars": [],
                    "arg_keys": Counter(),
                },
            )
            bucket["calls"] += 1
            if call.is_failure:
                bucket["failed"] += 1
            if call.duration_s is not None:
                bucket["durations"].append(call.duration_s)
            bucket["result_chars"].append(len(call.result_text))
            if isinstance(call.args, dict):
                for key in call.args:
                    bucket["arg_keys"][str(key)] += 1
    out = {}
    for name, bucket in sorted(stats.items(), key=lambda item: (-item[1]["calls"], item[0])):
        out[name] = {
            "calls": bucket["calls"],
            "failed": bucket["failed"],
            "seconds_p50": pct(bucket["durations"], 0.5),
            "seconds_max": max(bucket["durations"]) if bucket["durations"] else None,
            "result_chars_p50": pct([float(x) for x in bucket["result_chars"]], 0.5),
            "result_chars_max": max(bucket["result_chars"]) if bucket["result_chars"] else 0,
            "arg_keys": dict(bucket["arg_keys"].most_common()),
        }
    return out


def build_stats(analysis: Analysis) -> dict:
    turns = analysis.turns
    all_calls = [call for turn in turns for call in turn.calls]
    failed_calls = [call for call in all_calls if call.is_failure]
    flag_counts = Counter(flag for turn in turns for flag in turn.flags)
    output_tokens = [t.output_tokens for t in turns if t.output_tokens is not None]
    input_tokens = [t.planner.input_tokens for t in turns if t.planner.input_tokens is not None]
    cache_tokens = [
        t.planner.cache_read_tokens for t in turns if t.planner.cache_read_tokens is not None
    ]
    calls_per_turn = [len(t.calls) for t in turns]
    gaps = [t.gap_s for t in turns if t.gap_s is not None]

    timestamps = [r.created_at for r in analysis.rows if r.created_at]
    wall_clock_s = None
    if timestamps:
        wall_clock_s = (max(timestamps) - min(timestamps)).total_seconds()

    read_paths: Counter[str] = Counter()
    edited_paths: Counter[str] = Counter()
    for turn in turns:
        for call in turn.calls:
            path = call.path()
            if call.is_read and path:
                read_paths[path] += 1
            if call.is_mutation and path:
                edited_paths[f"{call.name}: {path}"] += 1

    command_counts: Counter[str] = Counter()
    command_failed: Counter[str] = Counter()
    for call in all_calls:
        if call.is_command:
            kind = command_kind(call.command())
            command_counts[kind] += 1
            if call.is_failure:
                command_failed[kind] += 1

    # Split the session into up to eight phases.
    phase_count = min(8, len(turns))
    phases = []
    if turns:
        chunk_size = max(1, math.ceil(len(turns) / phase_count))
        for i in range(0, len(turns), chunk_size):
            chunk = turns[i:i + chunk_size]
            if not chunk:
                continue
            phase_start = chunk[0].step_start
            phase_end = chunk[-1].step_end
            phase_tools = Counter(call.name for t in chunk for call in t.calls)
            first_ts = chunk[0].planner.created_at
            last_ts = chunk[-1].last_timestamp()
            minutes = None
            if first_ts and last_ts:
                minutes = (last_ts - first_ts).total_seconds() / 60.0
            phases.append(
                {
                    "steps": [phase_start, phase_end],
                    "turns": len(chunk),
                    "calls": sum(len(t.calls) for t in chunk),
                    "failing_turns": sum(1 for t in chunk if t.has_failure()),
                    "output_tokens": sum(t.output_tokens or 0 for t in chunk),
                    "minutes": minutes,
                    "top_tools": ", ".join(
                        f"{name}({count})" for name, count in phase_tools.most_common(3)
                    ),
                }
            )

    result_chars = sum(len(c.result_text) for c in all_calls)
    args_chars = sum(len(c.args_text) for c in all_calls)
    thinking_chars = sum(len(t.thinking) for t in turns)
    step0_chars = len(analysis.step0_text)
    full_chars = (
        step0_chars
        + result_chars
        + args_chars
        + thinking_chars
        + sum(len(t.content) for t in turns)
        + sum(len(error_to_text(r.error)) for r in analysis.system_rows)
    )

    slowest_gaps = sorted(
        [(t.gap_s, t.index, bool(t.api_group)) for t in turns if t.gap_s is not None],
        reverse=True,
    )[:8]

    top_turns = sorted(
        turns,
        key=lambda t: (t.output_tokens or 0),
        reverse=True,
    )[:8]

    failures_by_step = [
        {
            "step": call.start_step,
            "result_step": call.result_step,
            "turn": turn.index,
            "tool": call.name,
            "kind": command_kind(call.command()) if call.is_command else "",
            "reason": call.failure_reason,
        }
        for turn in turns
        for call in turn.calls
        if call.is_failure
    ]

    return {
        "turns": len(turns),
        "calls": len(all_calls),
        "failed_calls": len(failed_calls),
        "turns_with_failure": sum(1 for t in turns if t.has_failure()),
        "api_error_rows": len(analysis.system_rows),
        "api_error_groups": len(analysis.api_groups),
        "flag_counts": dict(flag_counts),
        "tool_stats": tool_stats(turns),
        "command_counts": dict(command_counts),
        "command_failed": dict(command_failed),
        "files_read": dict(read_paths.most_common()),
        "files_edited": dict(edited_paths.most_common()),
        "tokens": {
            "input_tokens": sum(input_tokens),
            "cache_read_tokens": sum(cache_tokens),
            "output_tokens": sum(output_tokens),
            "cache_share": (
                sum(cache_tokens) / (sum(input_tokens) + sum(cache_tokens))
                if (sum(input_tokens) + sum(cache_tokens)) else None
            ),
            "turns_with_thinking": sum(1 for t in turns if t.thinking),
            "turns_with_zero_calls": sum(1 for t in turns if not t.calls),
        },
        "calls_per_turn": {
            "p50": pct([float(x) for x in calls_per_turn], 0.5),
            "p90": pct([float(x) for x in calls_per_turn], 0.9),
            "max": max(calls_per_turn) if calls_per_turn else 0,
        },
        "input_tokens_p50_p90_max": [
            pct([float(x) for x in input_tokens], 0.5),
            pct([float(x) for x in input_tokens], 0.9),
            max(input_tokens) if input_tokens else None,
        ],
        "output_tokens_p50_p90_max": [
            pct([float(x) for x in output_tokens], 0.5),
            pct([float(x) for x in output_tokens], 0.9),
            max(output_tokens) if output_tokens else None,
        ],
        "gaps_p50_p90_max": [
            pct(gaps, 0.5),
            pct(gaps, 0.9),
            max(gaps) if gaps else None,
        ],
        "wall_clock_s": wall_clock_s,
        "phases": phases,
        "slowest_gaps": [
            {"seconds": gap, "turn": turn, "after_api": after_api}
            for gap, turn, after_api in slowest_gaps
        ],
        "top_turns": [
            {
                "turn": t.index,
                "steps": [t.step_start, t.step_end],
                "output_tokens": t.output_tokens,
                "thinking_chars": len(t.thinking),
                "calls": [c.name for c in t.calls],
                "content": clip_text(t.content, 300, "normal"),
            }
            for t in top_turns
        ],
        "failures_by_step": failures_by_step,
        "step0_chars": step0_chars,
        "result_chars": result_chars,
        "args_chars": args_chars,
        "thinking_chars": thinking_chars,
        "full_chars": full_chars,
        "full_approx_tokens": int(math.ceil(full_chars / 4.0)),
    }


# ---------------------------------------------------------------------------
# Markdown windows and bundle
# ---------------------------------------------------------------------------


def window_flags(turn: Turn) -> list[str]:
    flags = [flag for flag in FLAG_ORDER if flag in turn.flags]
    if not flags:
        return []
    if set(flags).issubset({"api_retry", "gap", "doubt_in_thinking"}):
        return []
    return flags


def severity(turn: Turn) -> int:
    return sum(FLAG_SCORES.get(flag, 0) for flag in turn.flags)


def render_call(call: Call, index: int, args_limit: int, result_limit: int) -> str:
    lines = []
    status = "FAIL" if call.is_failure else "ok"
    if call.result_row is None and not call.result_text:
        status = "no result"
    duration = f" · {fmt_seconds(call.duration_s)}" if call.duration_s is not None else ""
    steps = f"step {call.start_step}"
    if call.result_step and call.result_step != call.start_step:
        steps += f" → {call.result_step}"
    reason = f" · {call.failure_reason}" if call.failure_reason else ""
    lines.append(f"#### Call {index} · `{call.name}` · {steps} · {status}{reason}{duration}")
    args_text = call.args_text or (json.dumps(call.args, ensure_ascii=False, indent=2) if call.args else "")
    if args_text:
        lines.append("Args:")
        lines.append("```text")
        lines.append(clip_text(args_text, args_limit, "args"))
        lines.append("```")
    if call.result_text:
        label = "Result (FAIL; tail kept)" if call.is_failure else "Result"
        lines.append(f"{label}:")
        lines.append("```text")
        lines.append(clip_text(call.result_text, result_limit, "failure" if call.is_failure else "normal"))
        lines.append("```")
    else:
        lines.append("Result: _(no result row found)_")
    return "\n".join(lines)


def render_window(
    turn: Turn,
    args_limit: int = 1000,
    result_limit: int = 2400,
    thinking_limit: int = 600,
    message_limit: int = 1200,
) -> str:
    flags = window_flags(turn)
    lines = [
        f"## T{turn.index:02d} · steps {turn.step_start}–{turn.step_end} · score {severity(turn)}",
        f"**Flags:** {', '.join(f'`{flag}`' for flag in flags) or '(none)'}",
    ]
    meta = []
    if turn.planner.model:
        meta.append(f"model `{turn.planner.model}`")
    if turn.output_tokens is not None:
        meta.append(f"output {fmt_num(turn.output_tokens)} tok")
    if turn.planner.input_tokens is not None:
        meta.append(f"input {fmt_num(turn.planner.input_tokens)} tok")
    if meta:
        lines.append("**Turn:** " + " · ".join(meta))
    if turn.api_group:
        wait = f" after {fmt_seconds(turn.api_wait_s)}" if turn.api_wait_s is not None else ""
        lines.append(f"**API context:** {turn.api_group}{wait} (excluded from skill findings)")
    if turn.thinking:
        lines.append("**Thinking (excerpt):**")
        lines.append("```text")
        lines.append(clip_text(turn.thinking, thinking_limit, "normal"))
        lines.append("```")
    if turn.calls:
        for i, call in enumerate(turn.calls, 1):
            lines.append(render_call(call, i, args_limit, result_limit))
    if turn.content:
        lines.append("#### Assistant message")
        lines.append("```text")
        lines.append(clip_text(turn.content, message_limit, "normal"))
        lines.append("```")
    return "\n\n".join(lines)


def build_windows(
    analysis: Analysis,
    args_limit: int,
    result_limit: int,
    thinking_limit: int,
    message_limit: int,
) -> tuple[list[dict], str]:
    index = []
    parts = []
    for turn in analysis.turns:
        flags = window_flags(turn)
        if not flags:
            continue
        text = render_window(turn, args_limit, result_limit, thinking_limit, message_limit)
        file_name = f"windows/T{turn.index:02d}.md"
        index.append(
            {
                "window_id": f"T{turn.index:02d}",
                "turn": turn.index,
                "steps": [turn.step_start, turn.step_end],
                "flags": flags,
                "score": severity(turn),
                "file": file_name,
                "chars": len(text),
                "approx_tokens": approx_tokens(text),
                "failures": [c.failure_reason for c in turn.calls if c.is_failure],
                "calls": [
                    {
                        "tool": c.name,
                        "step": c.start_step,
                        "result_step": c.result_step,
                        "failure": c.is_failure,
                        "duration_s": c.duration_s,
                    }
                    for c in turn.calls
                ],
                "text": text,
            }
        )
        parts.append(text)
    return index, "\n\n---\n\n".join(parts)


def render_api_errors(analysis: Analysis) -> str:
    lines = [
        "# API / infrastructure errors",
        "",
        "These rows are separated from real tool failures. Do **not** count them",
        "as violations of the session's skill. Use them as context for latency,",
        "retries, and turn gaps.",
        "",
    ]
    if not analysis.api_groups:
        lines.append("No API or infrastructure error rows were detected.")
        return "\n".join(lines) + "\n"
    lines.append("| group | steps | attempts | code/detail | next turn | wait |")
    lines.append("|---|---|---|---|---|---|")
    for group in analysis.api_groups:
        lines.append(
            f"| {group['id']} | {group['first_step']}–{group['last_step']} | "
            f"{group['attempts']} | {', '.join(group['details'][:3])} | "
            f"{group['next_turn'] or '—'} | {fmt_seconds(group['wait_s'])} |"
        )
    lines.append("")
    for group in analysis.api_groups:
        lines.append(f"## {group['id']} · steps {group['first_step']}–{group['last_step']}")
        for i, text in enumerate(group["texts"], 1):
            lines.append(f"### Attempt {i}")
            lines.append("```text")
            lines.append(clip_text(text, 1800, "failure"))
            lines.append("```")
        lines.append("")
    return "\n".join(lines) + "\n"


def build_summary(
    analysis: Analysis,
    stats: dict,
    windows: list[dict],
    cheap: dict,
) -> str:
    lines = [
        f"# Review bundle: {analysis.skill_title}",
        "",
        f"Generated by `agy_review.py` v{VERSION}.",
        "",
        "Read `step0.md` first (skill text the agent was given), then this summary,",
        "then `windows.md` or `windows/T*.md`.",
        "",
        "## 1. Size and pipeline sizing",
        "",
        "| metric | value |",
        "|---|---|",
        f"| rows | {len(analysis.rows)} |",
        f"| model turns | {stats['turns']} |",
        f"| tool calls | {stats['calls']} |",
        f"| failed tool calls | {stats['failed_calls']} |",
        f"| API/infra rows | {stats['api_error_rows']} |",
        f"| flagged turns | {len(windows)} |",
        f"| step-0 text | {fmt_num(stats['step0_chars'])} chars (~{fmt_num(approx_tokens(analysis.step0_text))} tok) |",
        f"| tool results | {fmt_num(stats['result_chars'])} chars |",
        f"| tool arguments | {fmt_num(stats['args_chars'])} chars |",
        f"| thinking | {fmt_num(stats['thinking_chars'])} chars |",
        f"| full transcript, approx | {fmt_num(stats['full_approx_tokens'])} tok |",
        f"| windows text, approx | {fmt_num(sum(w['approx_tokens'] for w in windows))} tok |",
        f"| cheap-note stage | {'USE' if cheap['needs_cheap_notes'] else 'SKIP'} — {cheap['reason']} |",
        "",
        "## 2. At a glance",
        "",
        "| metric | value |",
        "|---|---|",
        f"| wall clock | {fmt_seconds(stats['wall_clock_s'])} |",
        f"| models | {', '.join(sorted({t.planner.model for t in analysis.turns if t.planner.model})) or '—'} |",
        f"| turns with failure | {stats['turns_with_failure']} / {stats['turns']} |",
        f"| turns with thinking | {stats['tokens']['turns_with_thinking']} / {stats['turns']} |",
        f"| calls per turn p50/p90/max | {fmt_num(stats['calls_per_turn']['p50'])} / {fmt_num(stats['calls_per_turn']['p90'])} / {fmt_num(stats['calls_per_turn']['max'])} |",
        f"| output tokens p50/p90/max | {' / '.join(fmt_num(x) for x in stats['output_tokens_p50_p90_max'])} |",
        f"| cache share of input | {fmt_num((stats['tokens']['cache_share'] or 0) * 100)}% |",
        "",
        "## 3. API / infrastructure errors (excluded from skill findings)",
        "",
    ]
    if analysis.api_groups:
        lines += [
            "| group | steps | attempts | detail | next turn | wait |",
            "|---|---|---|---|---|---|",
        ]
        for group in analysis.api_groups:
            lines.append(
                f"| {group['id']} | {group['first_step']}–{group['last_step']} | "
                f"{group['attempts']} | {', '.join(group['details'][:2])} | "
                f"{group['next_turn'] or '—'} | {fmt_seconds(group['wait_s'])} |"
            )
    else:
        lines.append("None detected.")
    lines += ["", "## 4. Real tool failures", ""]
    if stats["failures_by_step"]:
        lines += ["| step | result step | turn | tool | kind | reason |", "|---|---|---|---|---|---|"]
        for item in stats["failures_by_step"]:
            lines.append(
                f"| {item['step']} | {item['result_step'] or '—'} | T{item['turn']:02d} | "
                f"`{item['tool']}` | {item['kind'] or '—'} | {item['reason']} |"
            )
    else:
        lines.append("No real tool failures detected.")
    lines += [
        "",
        "## 5. Trouble flags (turns carrying each flag)",
        "",
        "| flag | turns |",
        "|---|---|",
    ]
    for flag in FLAG_ORDER:
        if stats["flag_counts"].get(flag):
            lines.append(f"| `{flag}` | {stats['flag_counts'][flag]} |")
    lines += ["", "## 6. Tools", "", "| tool | calls | failed | result p50/max | seconds p50/max | arg keys |", "|---|---|---|---|---|---|"]
    for name, item in stats["tool_stats"].items():
        keys = ", ".join(list(item["arg_keys"])[:6])
        lines.append(
            f"| `{name}` | {item['calls']} | {item['failed']} | "
            f"{fmt_num(item['result_chars_p50'])}/{fmt_num(item['result_chars_max'])} | "
            f"{fmt_num(item['seconds_p50'])}/{fmt_num(item['seconds_max'])} | {keys} |"
        )
    if stats["command_counts"]:
        lines += ["", "`run_command` by kind (calls / failed):", "", "| kind | calls | failed |", "|---|---|---|"]
        for kind, count in sorted(stats["command_counts"].items(), key=lambda x: -x[1]):
            lines.append(f"| {kind} | {count} | {stats['command_failed'].get(kind, 0)} |")
    lines += ["", "## 7. Files", ""]
    if stats["files_read"]:
        lines += ["Files read (count):", ""]
        for path, count in stats["files_read"].items():
            lines.append(f"- `{path}` — {count}")
    else:
        lines.append("No read_file calls detected.")
    if stats["files_edited"]:
        lines += ["", "Files edited/written:", ""]
        for target, count in stats["files_edited"].items():
            lines.append(f"- `{target}` — {count}")
    lines += ["", "## 8. Shape over time (up to 8 phases)", ""]
    if stats["phases"]:
        lines += ["| steps | turns | calls | failing turns | out tokens | minutes | top tools |", "|---|---|---|---|---|---|---|"]
        for phase in stats["phases"]:
            lines.append(
                f"| {phase['steps'][0]}–{phase['steps'][1]} | {phase['turns']} | {phase['calls']} | "
                f"{phase['failing_turns']} | {fmt_num(phase['output_tokens'])} | "
                f"{fmt_num(phase['minutes'])} | {phase['top_tools']} |"
            )
    lines += ["", "Slowest gaps between turns:", "", "| turn | seconds | after API error? |", "|---|---|---|"]
    for gap in stats["slowest_gaps"]:
        lines.append(f"| T{gap['turn']:02d} | {fmt_num(gap['seconds'])} | {gap['after_api']} |")
    lines += ["", "## 9. Turn index", "", "| turn | steps | flags | calls | failures | out tok | seconds | top tools |", "|---|---|---|---|---|---|---|---|"]
    for turn in analysis.turns:
        flags = ", ".join(f"`{f}`" for f in FLAG_ORDER if f in turn.flags) or "—"
        seconds = (turn.last_timestamp() - turn.planner.created_at).total_seconds() if (
            turn.last_timestamp() and turn.planner.created_at
        ) else None
        lines.append(
            f"| T{turn.index:02d} | {turn.step_start}–{turn.step_end} | {flags} | "
            f"{len(turn.calls)} | {sum(1 for c in turn.calls if c.is_failure)} | "
            f"{fmt_num(turn.output_tokens)} | {fmt_num(seconds)} | {turn.top_tools()} |"
        )
    lines += ["", "## 10. Step-0 structure", ""]
    if analysis.headings:
        lines += ["| line | level | heading |", "|---|---|---|"]
        for heading in analysis.headings:
            lines.append(f"| {heading['line']} | H{heading['level']} | {heading['title']} |")
    else:
        lines.append("No Markdown headings found in the step-0 text.")
    lines += ["", f"Five rules extracted: {len(analysis.five_rules)}"]
    if analysis.five_rules:
        for i, rule in enumerate(analysis.five_rules, 1):
            lines.append(f"{i}. {rule}")
    lines += [
        "",
        "## 11. Spot-check",
        "",
        "Before trusting the report, verify 2–3 findings against raw rows. Use:",
        "",
        "```bash",
        "python3 scripts/agy_review.py <transcript> --show-steps 29,54,70",
        "```",
        "",
        "Pick findings with different flag types (for example one failure, one",
        "repeated call, one edit-after-failure). Record the result in the report's",
        "spot-check table.",
        "",
    ]
    return "\n".join(lines)


def build_cheap_plan(
    windows: list[dict],
    window_tokens: int,
    threshold: int,
    force: Optional[bool],
) -> dict:
    if force is True:
        needs = True
        reason = "forced by --force-cheap"
    elif force is False:
        needs = False
        reason = "disabled by --no-cheap"
    elif window_tokens >= threshold:
        needs = True
        reason = f"windows ≈{window_tokens} tok ≥ threshold {threshold} tok"
    else:
        needs = False
        reason = f"windows ≈{window_tokens} tok < threshold {threshold} tok"

    batches = []
    if needs:
        max_chars = 32000
        max_windows = 6
        current: list[dict] = []
        current_chars = 0
        for window in windows:
            if current and (current_chars + window["chars"] > max_chars or len(current) >= max_windows):
                batches.append(
                    {
                        "batch_id": f"B{len(batches) + 1:02d}",
                        "window_ids": [w["window_id"] for w in current],
                        "files": [w["file"] for w in current],
                        "chars": current_chars,
                        "approx_tokens": int(math.ceil(current_chars / 4.0)),
                    }
                )
                current = []
                current_chars = 0
            current.append(window)
            current_chars += window["chars"]
        if current:
            batches.append(
                {
                    "batch_id": f"B{len(batches) + 1:02d}",
                    "window_ids": [w["window_id"] for w in current],
                    "files": [w["file"] for w in current],
                    "chars": current_chars,
                    "approx_tokens": int(math.ceil(current_chars / 4.0)),
                }
            )
    return {
        "needs_cheap_notes": needs,
        "reason": reason,
        "threshold_tokens": threshold,
        "windows_tokens": window_tokens,
        "batches": batches,
    }


def write_bundle(
    analysis: Analysis,
    outdir: Path,
    args: argparse.Namespace,
) -> tuple[dict, list[dict]]:
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "windows").mkdir(exist_ok=True)

    stats = build_stats(analysis)
    window_index, windows_text = build_windows(
        analysis,
        args.window_args_chars,
        args.window_result_chars,
        args.window_thinking_chars,
        args.window_message_chars,
    )
    window_tokens = int(math.ceil(sum(w["chars"] for w in window_index) / 4.0))
    cheap = build_cheap_plan(
        window_index,
        window_tokens,
        args.cheap_threshold_tokens,
        True if args.force_cheap else (False if args.no_cheap else None),
    )

    # step0.md
    step0_lines = [
        "# Step 0: request + skill text",
        "",
        f"<!-- source: transcript first user row; sha256: {analysis.skill_hash} -->",
        "",
    ]
    if analysis.step0_text:
        step0_lines.append(analysis.step0_text)
    else:
        step0_lines.append("_(no user/step-0 text found)_")
    if args.skill_text and analysis.skill_text != analysis.step0_text:
        step0_lines += ["", "---", "", "# External skill text used for section extraction", "", analysis.skill_text]
    (outdir / "step0.md").write_text("\n".join(step0_lines) + "\n", encoding="utf-8")

    (outdir / "step0_sections.json").write_text(
        json.dumps(analysis.sections, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    (outdir / "windows.md").write_text(
        "# Flagged windows\n\n"
        "Short, self-contained windows around trouble spots. Failure results keep\n"
        "the tail of the output, where tracebacks and exceptions live.\n\n"
        + (windows_text or "_(no flagged turns)_\n"),
        encoding="utf-8",
    )

    for window in window_index:
        path = outdir / window["file"]
        path.write_text(window["text"] + "\n", encoding="utf-8")

    index_without_text = []
    for window in window_index:
        item = dict(window)
        item.pop("text", None)
        index_without_text.append(item)
    (outdir / "windows_index.json").write_text(
        json.dumps(index_without_text, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    (outdir / "api_errors.md").write_text(render_api_errors(analysis), encoding="utf-8")

    # flags.csv
    with (outdir / "flags.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["turn", "step_start", "step_end", "flags", "calls", "failures", "output_tokens"])
        for turn in analysis.turns:
            writer.writerow([
                turn.index,
                turn.step_start,
                turn.step_end,
                "|".join(sorted(turn.flags)),
                len(turn.calls),
                sum(1 for c in turn.calls if c.is_failure),
                turn.output_tokens if turn.output_tokens is not None else "",
            ])

    summary = build_summary(analysis, stats, window_index, cheap)
    (outdir / "summary.md").write_text(summary, encoding="utf-8")

    (outdir / "cheap_batches.json").write_text(
        json.dumps(cheap, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # A compact manifest for tooling and the reviewer.
    turn_manifest = []
    for turn in analysis.turns:
        turn_manifest.append(
            {
                "turn": turn.index,
                "steps": [turn.step_start, turn.step_end],
                "flags": sorted(turn.flags),
                "api_group": turn.api_group,
                "gap_s": turn.gap_s,
                "model": turn.planner.model,
                "input_tokens": turn.planner.input_tokens,
                "cache_read_tokens": turn.planner.cache_read_tokens,
                "output_tokens": turn.planner.output_tokens,
                "thinking_chars": len(turn.thinking),
                "content_chars": len(turn.content),
                "calls": [
                    {
                        "tool": c.name,
                        "id": c.call_id,
                        "step": c.start_step,
                        "result_step": c.result_step,
                        "failure": c.is_failure,
                        "failure_reason": c.failure_reason,
                        "duration_s": c.duration_s,
                        "result_chars": len(c.result_text),
                        "args_chars": len(c.args_text),
                        "flags": c.flags,
                    }
                    for c in turn.calls
                ],
            }
        )

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "tool": {"name": "agy_review.py", "version": VERSION},
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "input": {
            "path": str(args.transcript),
            "sha256": hashlib.sha256(args.transcript.read_bytes()).hexdigest(),
            "bytes": args.transcript.stat().st_size,
            "rows": len(analysis.rows),
        },
        "session": {
            "skill_title": analysis.skill_title,
            "skill_hash": analysis.skill_hash,
            "step0_chars": len(analysis.step0_text),
            "start": min((r.created_at for r in analysis.rows if r.created_at), default=None),
            "end": max((r.created_at for r in analysis.rows if r.created_at), default=None),
            "models": sorted({t.planner.model for t in analysis.turns if t.planner.model}),
        },
        "pipeline": {
            "window_tokens": window_tokens,
            "cheap_threshold_tokens": args.cheap_threshold_tokens,
            "needs_cheap_notes": cheap["needs_cheap_notes"],
            "cheap_reason": cheap["reason"],
            "windows": len(window_index),
            "sizing_verdict": (
                "use cheap notes, then one strong review"
                if cheap["needs_cheap_notes"]
                else "windows + one strong review is enough"
            ),
        },
        "counts": {
            "rows": len(analysis.rows),
            "turns": stats["turns"],
            "calls": stats["calls"],
            "failed_calls": stats["failed_calls"],
            "turns_with_failure": stats["turns_with_failure"],
            "api_error_rows": stats["api_error_rows"],
            "api_error_groups": stats["api_error_groups"],
            "flagged_turns": len(window_index),
        },
        "tokens": stats["tokens"],
        "distributions": {
            "calls_per_turn": stats["calls_per_turn"],
            "input_tokens_p50_p90_max": stats["input_tokens_p50_p90_max"],
            "output_tokens_p50_p90_max": stats["output_tokens_p50_p90_max"],
            "gaps_p50_p90_max": stats["gaps_p50_p90_max"],
        },
        "tools": stats["tool_stats"],
        "commands": {
            "counts": stats["command_counts"],
            "failed": stats["command_failed"],
        },
        "failures": stats["failures_by_step"],
        "api_errors": analysis.api_groups,
        "flags": {
            "counts": stats["flag_counts"],
            "turns": [
                {"turn": t.index, "steps": [t.step_start, t.step_end], "flags": sorted(t.flags)}
                for t in analysis.turns
                if t.flags
            ],
        },
        "files": {
            "read": stats["files_read"],
            "edited": stats["files_edited"],
        },
        "phases": stats["phases"],
        "slowest_gaps": stats["slowest_gaps"],
        "top_turns": stats["top_turns"],
        "step0": {
            "headings": analysis.headings,
            "five_rules": analysis.five_rules,
            "rules_section": (
                {
                    "title": analysis.rules_section["title"],
                    "line": analysis.rules_section["line"],
                    "path": analysis.rules_section["path"],
                }
                if analysis.rules_section else None
            ),
        },
        "windows": index_without_text,
        "cheap_batches": cheap["batches"],
        "turns": turn_manifest,
    }
    (outdir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    return manifest, window_index


# ---------------------------------------------------------------------------
# Inspection, spot-check, validation
# ---------------------------------------------------------------------------


def parse_step_set(spec: str) -> set[int]:
    result: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            result.update(range(int(lo), int(hi) + 1))
        else:
            result.add(int(part))
    return result


def inspect_transcript(path: Path) -> None:
    raw = load_rows(path)
    print(f"file: {path}")
    print(f"rows: {len(raw)}")
    if not raw:
        return
    print("\nfirst row keys:")
    print(", ".join(sorted(raw[0].keys())))
    kinds = Counter()
    for order, obj in enumerate(raw, 1):
        row = normalise_row(obj, order)
        kinds[row.kind] += 1
    print("\ndetected kinds:")
    for kind, count in kinds.most_common():
        print(f"  {kind}: {count}")
    print("\nfirst 8 normalised rows:")
    for order, obj in enumerate(raw[:8], 1):
        row = normalise_row(obj, order)
        print(
            f"  step={row.step} source={row.source or '—'} type={row.type or '—'} "
            f"kind={row.kind} status={row.status or '—'} "
            f"content={len(row.content)}c calls={len(extract_calls(row))}"
        )
    print("\nif kinds look wrong, adapt normalise_row() in agy_review.py (see references/transcript_schema.md).")


def show_steps(path: Path, steps: set[int], max_chars: int) -> None:
    raw = load_rows(path)
    rows = [normalise_row(obj, order) for order, obj in enumerate(raw, 1)]
    wanted = [row for row in rows if row.step in steps]
    if not wanted:
        print(f"no rows found for steps {sorted(steps)}", file=sys.stderr)
        return
    for row in wanted:
        print(f"===== step {row.step} · {row.source}/{row.type} · {row.status} =====")
        data = dict(row.raw)
        if max_chars > 0:
            for key in list(data.keys()):
                if isinstance(data[key], str) and len(data[key]) > max_chars:
                    data[key] = clip_text(data[key], max_chars, "failure" if row.kind == "system" else "normal") + f"\n[agy_review clipped {len(data[key])} chars]"
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        print()


def validate_notes(notes_path: Path, windows_index_path: Optional[Path]) -> int:
    notes = iter_json_items(notes_path)
    errors: list[str] = []
    warnings: list[str] = []
    valid_window_ids = set()
    if windows_index_path:
        try:
            index = json.loads(windows_index_path.read_text(encoding="utf-8"))
            if isinstance(index, list):
                valid_window_ids = {
                    item.get("window_id") for item in index if isinstance(item, dict)
                }
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"cannot read windows index: {exc}")

    required = {
        "window_id": str,
        "steps": list,
        "summary": str,
        "what_went_right": list,
        "what_went_wrong": list,
        "skill_sections": list,
        "workarounds": list,
        "evidence": list,
        "confidence": str,
        "needs_raw_check": bool,
    }
    seen = set()
    for i, note in enumerate(notes, 1):
        for key, typ in required.items():
            if key not in note:
                errors.append(f"note {i}: missing {key}")
            elif not isinstance(note[key], typ):
                errors.append(f"note {i}: {key} must be {typ.__name__}")
        window_id = note.get("window_id")
        if window_id in seen:
            errors.append(f"note {i}: duplicate window_id {window_id}")
        seen.add(window_id)
        if valid_window_ids and window_id not in valid_window_ids:
            errors.append(f"note {i}: unknown window_id {window_id}")
        confidence = note.get("confidence")
        if confidence not in {"high", "medium", "low"}:
            errors.append(f"note {i}: confidence must be high|medium|low")
        steps = note.get("steps")
        if isinstance(steps, list) and not all(isinstance(x, int) for x in steps):
            errors.append(f"note {i}: steps must be integers")

    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    print(f"notes: {len(notes)} · errors: {len(errors)} · warnings: {len(warnings)}")
    return 1 if errors else 0


def validate_findings(path: Path) -> int:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: cannot read findings JSON: {exc}", file=sys.stderr)
        return 1
    errors: list[str] = []
    warnings: list[str] = []
    required_top = {
        "schema_version", "session", "five_rules", "findings",
        "what_went_right", "workarounds", "recommendations", "spot_checks",
    }
    for key in required_top:
        if key not in data:
            errors.append(f"missing top-level key: {key}")
    if not isinstance(data.get("findings"), list):
        errors.append("findings must be a list")
    if not isinstance(data.get("five_rules"), list):
        errors.append("five_rules must be a list")
    if not isinstance(data.get("spot_checks"), list):
        errors.append("spot_checks must be a list")

    statuses = {"followed", "violated", "no evidence"}
    for i, rule in enumerate(data.get("five_rules") or [], 1):
        if not isinstance(rule, dict):
            errors.append(f"five_rules[{i}] must be an object")
            continue
        status = rule.get("status")
        if status not in statuses:
            errors.append(f"five_rules[{i}].status must be followed|violated|no evidence")
        if not isinstance(rule.get("rule"), str) or not rule["rule"].strip():
            errors.append(f"five_rules[{i}].rule must be non-empty text")
        if not isinstance(rule.get("evidence_steps"), list):
            errors.append(f"five_rules[{i}].evidence_steps must be a list")

    required_finding = {
        "id", "finding_key", "category", "severity", "steps", "skill_section",
        "evidence", "what_happened", "impact", "skill_change", "confidence",
    }
    keys = set()
    for i, finding in enumerate(data.get("findings") or [], 1):
        if not isinstance(finding, dict):
            errors.append(f"findings[{i}] must be an object")
            continue
        for key in required_finding:
            if key not in finding:
                errors.append(f"findings[{i}]: missing {key}")
        if finding.get("severity") not in {"high", "medium", "low"}:
            errors.append(f"findings[{i}].severity must be high|medium|low")
        if finding.get("confidence") not in {"high", "medium", "low"}:
            errors.append(f"findings[{i}].confidence must be high|medium|low")
        if not isinstance(finding.get("steps"), list) or not all(
            isinstance(x, int) for x in finding.get("steps", [])
        ):
            errors.append(f"findings[{i}].steps must be a list of integers")
        key = finding.get("finding_key")
        if key in keys:
            errors.append(f"findings[{i}]: duplicate finding_key {key}")
        keys.add(key)
        if not finding.get("skill_section"):
            warnings.append(f"findings[{i}]: empty skill_section")

    if data.get("findings") and len(data.get("spot_checks") or []) < 2:
        warnings.append("fewer than 2 spot checks recorded; the workflow asks for 2–3")

    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    print(
        f"findings: {len(data.get('findings') or [])} · "
        f"five_rules: {len(data.get('five_rules') or [])} · "
        f"spot_checks: {len(data.get('spot_checks') or [])} · "
        f"errors: {len(errors)} · warnings: {len(warnings)}"
    )
    return 1 if errors else 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build a deterministic review bundle from an agy/Antigravity JSONL transcript."
    )
    parser.add_argument("transcript", nargs="?", type=Path, help="transcript JSONL/JSON file")
    parser.add_argument("--out", type=Path, help="output directory (default: <transcript>_review)")
    parser.add_argument("--skill-text", type=Path, help="optional external skill text for section extraction")
    parser.add_argument("--cheap-threshold-tokens", type=int, default=12000, help="recommend cheap notes when windows exceed this (default: 12000)")
    parser.add_argument("--force-cheap", action="store_true", help="force the cheap-note stage")
    parser.add_argument("--no-cheap", action="store_true", help="never recommend the cheap-note stage")
    parser.add_argument("--slow-seconds", type=float, default=8.0, help="flag calls at or above this duration (default: 8)")
    parser.add_argument("--big-output-chars", type=int, default=8000, help="flag results at or above this size (default: 8000)")
    parser.add_argument("--gap-seconds", type=float, default=60.0, help="flag gaps between turns (default: 60)")
    parser.add_argument("--window-args-chars", type=int, default=1000, help="args chars per call in windows")
    parser.add_argument("--window-result-chars", type=int, default=2400, help="result chars per call in windows")
    parser.add_argument("--window-thinking-chars", type=int, default=600, help="thinking chars per window")
    parser.add_argument("--window-message-chars", type=int, default=1200, help="assistant message chars per window")
    parser.add_argument("--inspect", action="store_true", help="inspect row shape and inferred kinds, then exit")
    parser.add_argument("--show-steps", help="print raw rows for comma-separated steps/ranges, then exit")
    parser.add_argument("--max-chars", type=int, default=0, help="with --show-steps, clip fields to this many chars (0 = no clip)")
    parser.add_argument("--validate-notes", type=Path, help="validate notes JSON/JSONL from the cheap stage")
    parser.add_argument("--windows-index", type=Path, help="windows_index.json used with --validate-notes")
    parser.add_argument("--validate-findings", type=Path, help="validate findings.json produced by the strong reviewer")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.validate_notes:
        return validate_notes(args.validate_notes, args.windows_index)
    if args.validate_findings:
        return validate_findings(args.validate_findings)

    if not args.transcript:
        parser.error("transcript is required unless a validation mode is used")
    transcript = args.transcript.resolve()
    if not transcript.exists():
        parser.error(f"transcript not found: {transcript}")

    if args.inspect:
        inspect_transcript(transcript)
        return 0
    if args.show_steps:
        show_steps(transcript, parse_step_set(args.show_steps), args.max_chars)
        return 0

    outdir = (args.out or (transcript.with_suffix("").with_name(transcript.stem + "_review"))).resolve()
    skill_text = None
    if args.skill_text:
        skill_text = args.skill_text.read_text(encoding="utf-8", errors="replace")

    analysis = build_analysis(transcript, skill_text)
    # Recompute threshold-dependent flags from CLI values. Keep only the
    # structural flags computed by build_analysis before re-running the pass.
    structural = {"repeat_call", "reread_file", "api_retry"}
    for turn in analysis.turns:
        turn.flags = {flag for flag in turn.flags if flag in structural}
        for call in turn.calls:
            call.flags = [flag for flag in call.flags if flag in {"repeat_call", "reread_file"}]
    compute_gaps(analysis.turns, threshold=args.gap_seconds)
    compute_turn_flags(analysis.turns, slow_seconds=args.slow_seconds, big_output_chars=args.big_output_chars)

    manifest, windows = write_bundle(analysis, outdir, args)
    if not args.quiet:
        print(f"wrote {outdir}")
        print(
            f"turns={manifest['counts']['turns']} calls={manifest['counts']['calls']} "
            f"failures={manifest['counts']['failed_calls']} "
            f"windows={manifest['counts']['flagged_turns']} "
            f"cheap_notes={'yes' if manifest['pipeline']['needs_cheap_notes'] else 'no'}"
        )
        if windows:
            print("windows: " + ", ".join(w["window_id"] for w in windows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
