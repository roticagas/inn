#!/usr/bin/env python3
"""Pure shared leaf utilities for the `inn` scripts (`Fan-Out = 0`).

Contains only stdlib imports, shared constants/regexes, and stateless
text/table/frontmatter/date transformations. Performs zero file or network I/O.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import date, datetime, timezone, tzinfo
from typing import Any

ROOM_ID_RE = re.compile(r"^(?:R|r|ห้อง\s*)?(\d+)$")
ROOM_FILE_RE = re.compile(r"^[Rr](\d+)\.md$")
ROOM_TITLE_PREFIX_RE = re.compile(r"^(?:\[R\d+\]\s*)+", re.IGNORECASE)
MD_LINK_LABEL_RE = re.compile(r"^\[([^\]]+)\]\([^)]+\)$")
CONV_ID_SAFE_RE = re.compile(r"^[0-9a-fA-F-]+$")
CONV_LINK_RE = re.compile(r"conversation://([0-9a-fA-F-]+)", re.IGNORECASE)
MD_FILE_LINK_RE = re.compile(r"\[([^\]]+\.md)\]\((?:[^()]|\([^()]*\))+\)", re.IGNORECASE)
MD_FILE_REF_RE = re.compile(r"([^/\s\]\[()]+\.md)\b", re.IGNORECASE)
RESOLVED_MD_RE = re.compile(r"\.resolved(?:\.\d+)?\.md$", re.IGNORECASE)
YAML_NEEDS_QUOTE_RE = re.compile(r'[:#"\'\[\]{}&*!|>%@`\\]|^\s|\s$|^[-?]\s|\s#\s')
YAML_RESERVED_SCALARS = frozenset({"true", "false", "null", "yes", "no", "on", "off", "~"})
DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

LOBBY_HEADER = """# inn Lobby

| ID | Project | Kind | Title | Status / Open Point | Artifacts | Updated | Room |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
"""

ARCHIVE_HEADER = """# inn Archive

| ID | Project | Kind | Title | Outcome | Checked Out | Room |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
"""

VALID_KINDS = ("idea", "design", "investigate", "runbook", "doing")
VALID_STATUSES = ("open", "waiting")


def normalize_room_id(raw: str) -> str | None:
    match = ROOM_ID_RE.match(raw.strip())
    if not match:
        return None
    return f"R{int(match.group(1)):03d}"


def extract_room_num(raw: str) -> int | None:
    match = ROOM_ID_RE.match(raw.strip())
    return int(match.group(1)) if match else None


def split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith(r"\|"):
        stripped = stripped[:-1]
    parts = re.split(r"(?<!\\)\|", stripped)
    return [cell.replace(r"\|", "|").strip() for cell in parts]


def is_separator_row(cells: list[str]) -> bool:
    if not cells:
        return False
    return all(re.match(r"^:?-{2,}:?$", c.replace(" ", "")) for c in cells if c)


def _is_table_header(cells: list[str]) -> bool:
    lowered = [c.lower() for c in cells]
    return "id" in lowered and ("title" in lowered or "room" in lowered)


def parse_md_table(text: str) -> list[dict[str, str]]:
    headers: list[str] | None = None
    rows: list[dict[str, str]] = []
    for line in text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = split_md_row(line)
        if not cells:
            continue
        if headers is None:
            if _is_table_header(cells):
                headers = [c.lower() for c in cells]
            continue
        if is_separator_row(cells):
            continue
        padded = cells + [""] * max(0, len(headers) - len(cells))
        rows.append({headers[i]: padded[i] for i in range(len(headers))})
    return rows


def row_id_candidate(row: dict[str, str]) -> str:
    raw_id = row.get("id", "").strip()
    link_match = MD_LINK_LABEL_RE.match(raw_id)
    return link_match.group(1).strip() if link_match else raw_id


def row_matches_conv(row: dict[str, str], conv_id: str) -> bool:
    target_lower = conv_id.strip().lower()
    room_cell = row.get("room", "").strip()
    match = CONV_LINK_RE.search(room_cell)
    if match:
        return match.group(1).lower() == target_lower
    return room_cell.lower() == target_lower


def extract_row_conv_id(row: dict[str, str]) -> str:
    room_cell = row.get("room", "").strip()
    match = CONV_LINK_RE.search(room_cell)
    if match:
        return match.group(1)
    if CONV_ID_SAFE_RE.match(room_cell):
        return room_cell
    return ""


def sanitize_cell(text: str) -> str:
    return " ".join(text.replace("|", "/").split())


def collapse_line(text: str) -> str:
    return " ".join(text.split())


def format_prefixed_title(room_id: str, existing_title: str, fallback_title: str) -> str:
    norm_id = normalize_room_id(room_id) or room_id.strip().upper()
    cleaned_existing = collapse_line(existing_title)
    base = ROOM_TITLE_PREFIX_RE.sub("", cleaned_existing).strip()
    if not base:
        base = ROOM_TITLE_PREFIX_RE.sub("", collapse_line(fallback_title)).strip()
    if not base:
        return f"[{norm_id}]"
    return f"[{norm_id}] {base}"


def yaml_scalar(value: str) -> str:
    cleaned = collapse_line(value)
    if not cleaned:
        return '""'
    if cleaned.lower() in YAML_RESERVED_SCALARS or YAML_NEEDS_QUOTE_RE.search(cleaned):
        escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return cleaned


def is_artifact_md(name: str) -> bool:
    if name.startswith(".") or not name.endswith(".md"):
        return False
    return RESOLVED_MD_RE.search(name) is None


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    normalized = _normalize_newlines(text)
    if not normalized.startswith("---\n"):
        return {}, normalized
    end = normalized.find("\n---\n", 4)
    if end == -1:
        return {}, normalized
    fm_block = normalized[4:end]
    body = normalized[end + 5 :]
    meta: dict[str, str] = {}
    for line in fm_block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            continue
        key, val = stripped.split(":", 1)
        val = val.strip()
        if val.startswith('"') and val.endswith('"') and len(val) >= 2:
            val = re.sub(r'\\(["\\])', r"\1", val[1:-1])
        elif val.startswith("'") and val.endswith("'") and len(val) >= 2:
            val = val[1:-1].replace("''", "'")
        else:
            # Strip YAML-style inline comments (" # ...") while keeping issue refs like "#195".
            val = re.sub(r"\s+#\s+.*$", "", val).strip()
        meta[key.strip().lower()] = val
    return meta, body


def _update_frontmatter_lines(fm_block: str, updates: dict[str, str]) -> str:
    lines = fm_block.splitlines()
    seen: set[str] = set()
    updated_lines: list[str] = []
    for line in lines:
        if ":" in line and not line.lstrip().startswith("#"):
            key = line.split(":", 1)[0].strip()
            key_lower = key.lower()
            if key_lower in updates:
                updated_lines.append(f"{key}: {updates[key_lower]}")
                seen.add(key_lower)
                continue
        updated_lines.append(line)
    for key, val in updates.items():
        if key not in seen:
            updated_lines.append(f"{key}: {val}")
    return "\n".join(updated_lines)


CONVERSATION_METRIC_KEYS = (
    "conversation_created",
    "conversation_turns",
    "conversation_active_days",
    "conversation_context_tokens",
)


def update_room_conversation_metrics(
    text: str,
    metrics: dict[str, str],
) -> tuple[str, bool]:
    """Update only `conversation_*` metric keys in room frontmatter.

    Preserves all other frontmatter fields, body content, `updated`, and `last_synced`.
    Returns `(updated_text, changed)`.
    """
    filtered = {
        k: v.strip()
        for k, v in metrics.items()
        if k in CONVERSATION_METRIC_KEYS and isinstance(v, str) and v.strip()
    }
    if not filtered:
        return text, False

    normalized = _normalize_newlines(text)
    if not normalized.startswith("---\n"):
        return text, False
    end = normalized.find("\n---\n", 4)
    if end == -1:
        return text, False

    fm_block = normalized[4:end]
    body = normalized[end + 5 :]
    lines = fm_block.splitlines()
    seen: set[str] = set()
    updated_lines: list[str] = []

    for line in lines:
        if ":" in line and not line.lstrip().startswith("#"):
            key = line.split(":", 1)[0].strip()
            key_lower = key.lower()
            if key_lower in filtered:
                updated_lines.append(f"{key}: {filtered[key_lower]}")
                seen.add(key_lower)
                continue
        updated_lines.append(line)

    missing_lines = [
        f"{k}: {filtered[k]}"
        for k in CONVERSATION_METRIC_KEYS
        if k in filtered and k not in seen
    ]
    if missing_lines:
        insert_at = len(updated_lines)
        for anchor in ("conversation_context_tokens", "conversation_active_days", "conversation_turns", "conversation_created", "conversation_link", "conversation_id"):
            for idx, line in enumerate(updated_lines):
                if ":" in line and not line.lstrip().startswith("#"):
                    if line.split(":", 1)[0].strip().lower() == anchor:
                        insert_at = idx + 1
                        break
            if insert_at != len(updated_lines):
                break
        updated_lines[insert_at:insert_at] = missing_lines

    new_text = f"---\n" + "\n".join(updated_lines) + f"\n---\n{body}"
    return new_text, new_text != normalized


def _find_section_bounds(lines: list[str], section_prefix: str) -> tuple[int, int] | None:
    start: int | None = None
    for idx, line in enumerate(lines):
        match = re.match(r"^##\s+(.*)$", line.strip())
        if not match:
            continue
        heading = match.group(1).strip().lower()
        if start is None and heading.startswith(section_prefix):
            start = idx
        elif start is not None:
            return start, idx
    if start is not None:
        return start, len(lines)
    return None


def update_room_checkout(text: str, *, outcome: str, today: str) -> str:
    normalized = _normalize_newlines(text)
    outcome_body = "\n".join(line.rstrip() for line in outcome.strip().splitlines()).strip()
    outcome_one_line = collapse_line(outcome_body)
    if outcome_one_line.endswith("."):
        log_entry = f"- {today}: Checked out — {outcome_one_line}"
    else:
        log_entry = f"- {today}: Checked out — {outcome_one_line}."

    prefix = ""
    body = normalized
    if normalized.startswith("---\n"):
        end = normalized.find("\n---\n", 4)
        if end != -1:
            fm_block = normalized[4:end]
            body = normalized[end + 5 :]
            new_fm = _update_frontmatter_lines(
                fm_block,
                {
                    "status": "checked-out",
                    "checked_out": today,
                    "updated": today,
                },
            )
            prefix = f"---\n{new_fm}\n---\n"

    lines = body.splitlines()
    outcome_bounds = _find_section_bounds(lines, "outcome")
    if outcome_bounds is not None:
        start, end_idx = outcome_bounds
        replacement = [lines[start], *outcome_body.splitlines(), ""]
        lines[start:end_idx] = replacement
    else:
        log_bounds = _find_section_bounds(lines, "log")
        if log_bounds is not None:
            log_start, _ = log_bounds
            insert_block = ["## Outcome", *outcome_body.splitlines(), ""]
            lines[log_start:log_start] = insert_block
        else:
            if lines and lines[-1].strip() != "":
                lines.append("")
            lines.extend(["## Outcome", *outcome_body.splitlines()])

    log_bounds = _find_section_bounds(lines, "log")
    if log_bounds is not None:
        start, end_idx = log_bounds
        insert_at = end_idx
        while insert_at > start + 1 and lines[insert_at - 1].strip() == "":
            insert_at -= 1
        lines.insert(insert_at, log_entry)
    else:
        if lines and lines[-1].strip() != "":
            lines.append("")
        lines.extend(["## Log", log_entry])

    return prefix + "\n".join(lines).rstrip("\n") + "\n"


def remove_lobby_row(text: str, room_id: str) -> tuple[str, bool]:
    target = normalize_room_id(room_id) or room_id.strip().upper()
    headers: list[str] | None = None
    removed = False
    kept_lines: list[str] = []

    for line in text.splitlines(keepends=True):
        if line.strip().startswith("|"):
            cells = split_md_row(line)
            if cells:
                if headers is None:
                    if _is_table_header(cells):
                        headers = [c.lower() for c in cells]
                    kept_lines.append(line)
                    continue
                if is_separator_row(cells):
                    kept_lines.append(line)
                    continue
                padded = cells + [""] * max(0, len(headers) - len(cells))
                row: dict[str, str] = {headers[i]: padded[i] for i in range(len(headers))}
                candidate = row_id_candidate(row)
                norm = normalize_room_id(candidate) or candidate.strip().upper()
                if norm == target:
                    removed = True
                    continue
        kept_lines.append(line)

    return "".join(kept_lines), removed


def build_lobby_row(
    *,
    room_id: str,
    project: str,
    kind: str,
    title: str,
    status: str,
    open_point: str,
    artifacts_cell: str,
    today: str,
    conv_id: str,
) -> str:
    clean_open = sanitize_cell(open_point)
    status_cell = f"{status}: {clean_open}" if clean_open else status
    return (
        f"| {room_id} "
        f"| {sanitize_cell(project)} "
        f"| {sanitize_cell(kind)} "
        f"| {sanitize_cell(title)} "
        f"| {status_cell} "
        f"| {artifacts_cell} "
        f"| {today} "
        f"| [open](conversation://{conv_id}) |"
    )


def build_archive_row(
    *,
    room_id: str,
    project: str,
    kind: str,
    title: str,
    outcome: str,
    today: str,
    conv_id: str,
) -> str:
    room_cell = f"[open](conversation://{conv_id})" if conv_id else "-"
    return (
        f"| {room_id} "
        f"| {sanitize_cell(project)} "
        f"| {sanitize_cell(kind)} "
        f"| {sanitize_cell(title)} "
        f"| {sanitize_cell(outcome)} "
        f"| {today} "
        f"| {room_cell} |"
    )


def parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        if DATE_ONLY_RE.match(raw):
            return datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _resolve_tz(now: datetime, tz: tzinfo | None) -> tzinfo:
    if tz is not None:
        return tz
    if now.tzinfo is None:
        return datetime.now().astimezone().tzinfo or timezone.utc
    return now.astimezone().tzinfo or timezone.utc


def parse_local_date(
    value: datetime | str | None,
    *,
    tz: tzinfo | None = None,
) -> date | None:
    if value is None:
        return None
    local_tz = tz or datetime.now().astimezone().tzinfo or timezone.utc
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if DATE_ONLY_RE.match(raw):
            try:
                return date.fromisoformat(raw)
            except ValueError:
                return None
        parsed = parse_iso_dt(raw)
        if parsed is None:
            return None
        return parsed.astimezone(local_tz).date()
    dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return dt.astimezone(local_tz).date()


def days_ago(
    value: datetime | str | None,
    now: datetime,
    *,
    tz: tzinfo | None = None,
) -> int | None:
    if value is None:
        return None
    local_tz = _resolve_tz(now, tz)
    now_aware = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    today_local = now_aware.astimezone(local_tz).date()
    target_date = parse_local_date(value, tz=local_tz)
    if target_date is None:
        return None
    return max(0, (today_local - target_date).days)


def parse_nonneg_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str):
        raw = value.strip()
        if raw.isascii() and raw.isdigit():
            return int(raw)
    return None


def summarize_transcript_lines(
    lines: Iterable[bytes | str],
    *,
    tz: tzinfo | None = None,
) -> dict[str, Any]:
    """Compute pure conversation metrics from `transcript.jsonl` lines."""
    local_tz = tz or datetime.now().astimezone().tzinfo or timezone.utc
    first_dt: datetime | None = None
    first_at = ""
    last_dt: datetime | None = None
    last_at = ""
    turns = 0
    user_dates: set[date] = set()
    all_dates: set[date] = set()
    context_tokens: int | None = None
    output_tokens_sum = 0
    saw_output_tokens = False
    record_count = 0

    for raw_line in lines:
        if isinstance(raw_line, bytes):
            line_str = raw_line.decode("utf-8", errors="replace").strip()
        else:
            line_str = raw_line.strip()
        if not line_str:
            continue
        try:
            rec = json.loads(line_str)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        record_count += 1

        rec_type = rec.get("type")
        created_at = rec.get("created_at")
        created_str = created_at.strip() if isinstance(created_at, str) else ""
        if created_str:
            dt = parse_iso_dt(created_str)
            if dt is not None:
                if first_dt is None or dt < first_dt:
                    first_dt = dt
                    first_at = created_str
                if last_dt is None or dt > last_dt:
                    last_dt = dt
                    last_at = created_str
                local_d = dt.astimezone(local_tz).date()
                all_dates.add(local_d)
                if rec_type == "USER_INPUT":
                    user_dates.add(local_d)

        if rec_type == "USER_INPUT":
            turns += 1
        elif rec_type == "PLANNER_RESPONSE":
            inp = parse_nonneg_int(rec.get("input_tokens"))
            if inp is not None:
                cache_read = parse_nonneg_int(rec.get("cache_read_tokens")) or 0
                context_tokens = inp + cache_read
            out = parse_nonneg_int(rec.get("output_tokens"))
            if out is not None:
                output_tokens_sum += out
                saw_output_tokens = True

    active_days = len(user_dates) if user_dates else len(all_dates)
    return {
        "has_data": record_count > 0,
        "first_at": first_at,
        "last_at": last_at,
        "turns": turns if record_count > 0 else None,
        "active_days": active_days if record_count > 0 else None,
        "context_tokens": context_tokens,
        "output_tokens": output_tokens_sum if saw_output_tokens else None,
    }
