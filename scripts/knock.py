#!/usr/bin/env python3
"""Single-shot knock script for the `inn` registry.

Selects one active checked-in room from `$INN_DIR/LOBBY.md` (default: `~/.inn`)
using weighted random selection that favors long-stay / quiet rooms, while
tracking cooldown and snooze state separately in `$INN_DIR/.knock.json`.

Never modifies `LOBBY.md`, `ARCHIVE.md`, or `rooms/*.md`.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from inn_common import (
    VALID_KINDS,
    days_ago,
    extract_row_conv_id,
    normalize_room_id,
    parse_frontmatter,
    parse_md_table,
    parse_nonneg_int,
    row_id_candidate,
)

STATE_FILENAME = ".knock.json"
STATE_VERSION = 1
HEADING_H2_RE = re.compile(r"^##\s+(.*)$")
BULLET_RE = re.compile(r"^[-*]\s+(.*)$")
PLACEHOLDER_BULLETS = frozenset({"none.", "none", "none recorded yet."})
STATUS_PREFIX_RE = re.compile(r"^(open|waiting)\s*:\s*", re.IGNORECASE)


def emit_json(payload: dict[str, Any], code: int = 0, pretty: bool = False) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2 if pretty else None))
    return code


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def load_state(state_path: Path) -> tuple[dict[str, dict[str, Any]], list[str]]:
    if not state_path.exists():
        return {}, []
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError) as exc:
        return {}, [f"Ignoring unreadable knock state {state_path}: {exc}"]
    if not isinstance(raw, dict):
        return {}, [f"Ignoring malformed knock state {state_path}: expected JSON object"]
    rooms_raw = raw.get("rooms", {})
    if not isinstance(rooms_raw, dict):
        return {}, [f"Ignoring malformed knock state {state_path}: 'rooms' must be an object"]

    cleaned: dict[str, dict[str, Any]] = {}
    for key, entry in rooms_raw.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            continue
        norm = normalize_room_id(key)
        if not norm:
            continue
        item: dict[str, Any] = {}
        last_knocked = entry.get("last_knocked")
        if isinstance(last_knocked, str) and parse_iso_date(last_knocked) is not None:
            item["last_knocked"] = last_knocked.strip()
        knock_count = entry.get("knock_count")
        if isinstance(knock_count, int) and not isinstance(knock_count, bool) and knock_count >= 0:
            item["knock_count"] = knock_count
        snooze_until = entry.get("snooze_until")
        if isinstance(snooze_until, str) and parse_iso_date(snooze_until) is not None:
            item["snooze_until"] = snooze_until.strip()
        if item:
            cleaned[norm] = item
    return cleaned, []


def save_state(
    state_path: Path,
    rooms_state: dict[str, dict[str, Any]],
    active_ids: set[str] | None = None,
) -> None:
    if active_ids is not None:
        pruned = {rid: data for rid, data in rooms_state.items() if rid in active_ids and data}
    else:
        pruned = {rid: data for rid, data in rooms_state.items() if data}
    payload = {
        "version": STATE_VERSION,
        "rooms": pruned,
    }
    atomic_write_json(state_path, payload)


def parse_lobby_rows(lobby_path: Path) -> tuple[list[dict[str, str]], list[str]]:
    if not lobby_path.is_file():
        return [], []
    try:
        text = lobby_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [], [f"Cannot read {lobby_path}: {exc}"]

    rows: list[dict[str, str]] = []
    warnings: list[str] = []
    for raw_row in parse_md_table(text):
        candidate = row_id_candidate(raw_row)
        norm_id = normalize_room_id(candidate)
        if not norm_id:
            if candidate:
                warnings.append(f"Skipped unrecognized room ID '{candidate}' in LOBBY.md")
            continue
        row = dict(raw_row)
        row["id"] = norm_id
        rows.append(row)
    return rows, warnings


def split_status_open_point(raw_cell: str) -> tuple[str, str]:
    text = raw_cell.strip()
    if not text:
        return "open", ""
    match = STATUS_PREFIX_RE.match(text)
    if match:
        return match.group(1).lower(), text[match.end() :].strip()
    lowered = text.lower()
    if lowered in ("open", "waiting"):
        return lowered, ""
    return "open", text


def parse_sections(body: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in body.splitlines():
        match = HEADING_H2_RE.match(line.strip())
        if match:
            current = match.group(1).strip().lower()
            sections.setdefault(current, [])
            continue
        if current is not None:
            sections[current].append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}


def find_section(sections: dict[str, str], prefix: str) -> str:
    for heading, content in sections.items():
        if heading.startswith(prefix):
            return content
    return ""


def extract_bullets(section_text: str) -> list[str]:
    items: list[str] = []
    for line in section_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = BULLET_RE.match(stripped)
        text = match.group(1).strip() if match else stripped
        if text.lower() in PLACEHOLDER_BULLETS:
            continue
        items.append(text)
    return items


def read_room_context(room_path: Path, now_utc: datetime) -> tuple[dict[str, Any], list[str]]:
    empty: dict[str, Any] = {
        "conversation_created": "",
        "conversation_age_days": None,
        "conversation_turns": None,
        "conversation_active_days": None,
        "conversation_context_tokens": None,
        "summary": "",
        "decided": [],
        "rejected": [],
        "open_questions": [],
        "artifacts": [],
        "recent_log": [],
    }
    if not room_path.is_file():
        return empty, [f"Room file not found: {room_path}"]
    try:
        text = room_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return empty, [f"Cannot read {room_path}: {exc}"]

    meta, body = parse_frontmatter(text)
    sections = parse_sections(body)
    log_items = extract_bullets(find_section(sections, "log"))
    conv_created = meta.get("conversation_created", "").strip()
    return (
        {
            "conversation_created": conv_created,
            "conversation_age_days": days_ago(conv_created, now_utc) if conv_created else None,
            "conversation_turns": parse_nonneg_int(meta.get("conversation_turns")),
            "conversation_active_days": parse_nonneg_int(meta.get("conversation_active_days")),
            "conversation_context_tokens": parse_nonneg_int(meta.get("conversation_context_tokens")),
            "summary": find_section(sections, "summary"),
            "decided": extract_bullets(find_section(sections, "key points")),
            "rejected": extract_bullets(find_section(sections, "rejected")),
            "open_questions": extract_bullets(find_section(sections, "open questions")),
            "artifacts": extract_bullets(find_section(sections, "artifact")),
            "recent_log": log_items[-3:],
        },
        [],
    )


def parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def compute_weight(days_idle: int | None, last_knocked: str | None) -> float:
    idle = max(0, days_idle) if days_idle is not None else 0
    never_knocked_bonus = 2.0 if not last_knocked else 0.0
    return 1.0 + float(idle) + never_knocked_bonus


def select_candidate(
    candidates: list[dict[str, Any]],
    rng: random.Random,
) -> dict[str, Any]:
    weights = [c["weight"] for c in candidates]
    return rng.choices(candidates, weights=weights, k=1)[0]


def pick_least_recently_knocked(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def sort_key(item: dict[str, Any]) -> tuple[int, str]:
        lk = item.get("last_knocked")
        if not lk:
            return (0, "")
        return (1, lk)

    min_key = min(sort_key(c) for c in candidates)
    return [c for c in candidates if sort_key(c) == min_key]


def build_candidate(
    row: dict[str, str],
    rooms_state: dict[str, dict[str, Any]],
    now_utc: datetime,
    today_date: date,
) -> dict[str, Any]:
    room_id = row["id"]
    state = rooms_state.get(room_id, {})
    updated = row.get("updated", "").strip()
    days_idle = days_ago(updated, now_utc)
    last_knocked = state.get("last_knocked")
    days_since_knocked = days_ago(last_knocked, now_utc) if last_knocked else None
    snooze_until = state.get("snooze_until")
    snooze_date = parse_iso_date(snooze_until)
    is_snoozed = snooze_date is not None and snooze_date > today_date
    weight = compute_weight(days_idle, last_knocked)
    return {
        "row": row,
        "id": room_id,
        "days_since_updated": days_idle,
        "last_knocked": last_knocked,
        "days_since_knocked": days_since_knocked,
        "knock_count": int(state.get("knock_count", 0)),
        "snooze_until": snooze_until if is_snoozed else None,
        "is_snoozed": is_snoozed,
        "weight": round(weight, 2),
    }


def resolve_active_room(
    raw_id: str,
    rows_by_id: dict[str, dict[str, str]],
    lobby_path: Path,
    warnings: list[str],
) -> tuple[str | None, dict[str, Any] | None, int]:
    target_id = normalize_room_id(raw_id)
    if not target_id:
        return None, {"status": "error", "error": f"Invalid room ID: {raw_id.strip()}"}, 2
    if target_id not in rows_by_id:
        return (
            None,
            {
                "status": "not_found",
                "id": target_id,
                "error": f"Active room {target_id} not found in {lobby_path}",
                "warnings": warnings,
            },
            1,
        )
    return target_id, None, 0


def handle_snooze(
    *,
    raw_id: str,
    days: int,
    no_record: bool,
    today_date: date,
    rows_by_id: dict[str, dict[str, str]],
    active_ids: set[str],
    rooms_state: dict[str, dict[str, Any]],
    lobby_path: Path,
    state_path: Path,
    warnings: list[str],
) -> tuple[dict[str, Any], int]:
    target_id, err_payload, err_code = resolve_active_room(raw_id, rows_by_id, lobby_path, warnings)
    if target_id is None or err_payload is not None:
        return err_payload or {"status": "error", "error": "Room resolution failed."}, err_code

    entry = dict(rooms_state.get(target_id, {}))
    snooze_until: str | None
    if days == 0:
        entry.pop("snooze_until", None)
        snooze_until = None
        status = "unsnoozed"
    else:
        snooze_until = (today_date + timedelta(days=days)).isoformat()
        entry["snooze_until"] = snooze_until
        status = "snoozed"
    if entry:
        rooms_state[target_id] = entry
    else:
        rooms_state.pop(target_id, None)

    if not no_record:
        try:
            save_state(state_path, rooms_state, active_ids=active_ids)
        except OSError as exc:
            return {"status": "error", "error": f"Cannot write {state_path}: {exc}"}, 1

    row = rows_by_id[target_id]
    return (
        {
            "status": status,
            "id": target_id,
            "title": row.get("title", ""),
            "project": row.get("project", ""),
            "days": days,
            "snooze_until": snooze_until,
            "state_file": str(state_path.resolve()),
            "warnings": warnings,
        },
        0,
    )


def select_knock_target(
    *,
    args: argparse.Namespace,
    lobby_rows: list[dict[str, str]],
    rows_by_id: dict[str, dict[str, str]],
    rooms_state: dict[str, dict[str, Any]],
    lobby_path: Path,
    state_path: Path,
    now_utc: datetime,
    today_date: date,
    warnings: list[str],
) -> tuple[dict[str, Any] | None, dict[str, int | bool], dict[str, Any] | None, int]:
    empty_stats: dict[str, int | bool] = {
        "cooldown_fallback": False,
        "snoozed_count": 0,
        "cooldown_count": 0,
        "eligible_count": 0,
    }
    if args.room.strip():
        target_id, err_payload, err_code = resolve_active_room(
            args.room, rows_by_id, lobby_path, warnings
        )
        if target_id is None or err_payload is not None:
            return None, empty_stats, err_payload, err_code
        chosen = build_candidate(rows_by_id[target_id], rooms_state, now_utc, today_date)
        return chosen, {**empty_stats, "eligible_count": 1}, None, 0

    if not lobby_rows:
        return (
            None,
            empty_stats,
            {
                "status": "empty",
                "reason": "lobby_empty",
                "total_active": 0,
                "state_file": str(state_path.resolve()),
                "warnings": warnings,
            },
            0,
        )

    project_filter = args.project.strip().lower()
    matching: list[dict[str, Any]] = []
    for row in lobby_rows:
        if project_filter and project_filter not in row.get("project", "").lower():
            continue
        if args.kind and row.get("kind", "").strip().lower() != args.kind:
            continue
        cand = build_candidate(row, rooms_state, now_utc, today_date)
        if args.min_days > 0:
            idle = cand["days_since_updated"]
            if idle is None or idle < args.min_days:
                continue
        matching.append(cand)

    if not matching:
        return (
            None,
            empty_stats,
            {
                "status": "empty",
                "reason": "no_matching_rooms",
                "total_active": len(lobby_rows),
                "state_file": str(state_path.resolve()),
                "warnings": warnings,
            },
            0,
        )

    non_snoozed = [c for c in matching if not c["is_snoozed"]]
    snoozed_count = len(matching) - len(non_snoozed)
    if not non_snoozed:
        soonest = min(c["snooze_until"] for c in matching if c["snooze_until"])
        return (
            None,
            empty_stats,
            {
                "status": "all_snoozed",
                "total_active": len(lobby_rows),
                "snoozed_count": snoozed_count,
                "next_available": soonest,
                "state_file": str(state_path.resolve()),
                "warnings": warnings,
            },
            0,
        )

    if args.cooldown_days > 0:
        eligible = [
            c
            for c in non_snoozed
            if c["days_since_knocked"] is None or c["days_since_knocked"] >= args.cooldown_days
        ]
    else:
        eligible = list(non_snoozed)
    cooldown_count = len(non_snoozed) - len(eligible)

    rng = random.Random(args.seed)
    if eligible:
        cooldown_fallback = False
        pool = eligible
    else:
        cooldown_fallback = True
        pool = pick_least_recently_knocked(non_snoozed)
        warnings.append(
            f"All {len(non_snoozed)} matching room(s) are inside the "
            f"{args.cooldown_days}-day cooldown; picked from least recently knocked."
        )

    stats: dict[str, int | bool] = {
        "cooldown_fallback": cooldown_fallback,
        "snoozed_count": snoozed_count,
        "cooldown_count": cooldown_count,
        "eligible_count": len(pool),
    }
    return select_candidate(pool, rng), stats, None, 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Single-shot weighted room knocker for the `inn` registry."
    )
    parser.add_argument(
        "--inn-dir",
        default=os.environ.get("INN_DIR") or "~/.inn",
        help="Global inn data directory (default: $INN_DIR or ~/.inn).",
    )
    parser.add_argument(
        "--room",
        default="",
        help="Knock a specific active room ID (bypasses filters, cooldown, and snooze).",
    )
    parser.add_argument(
        "--snooze",
        default="",
        help="Snooze a specific active room ID instead of knocking (pair with --days).",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="Number of days to snooze (default: 7; 0 clears snooze).",
    )
    parser.add_argument(
        "--project",
        default="",
        help="Optional case-insensitive project filter.",
    )
    parser.add_argument(
        "--kind",
        choices=VALID_KINDS,
        default=None,
        help="Optional room kind filter.",
    )
    parser.add_argument(
        "--min-days",
        type=int,
        default=0,
        help="Only consider rooms updated at least N days ago (default: 0).",
    )
    parser.add_argument(
        "--cooldown-days",
        type=int,
        default=3,
        help="Skip rooms knocked within the last N days when alternatives exist (default: 3).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Optional RNG seed for reproducible picks.",
    )
    parser.add_argument(
        "--dry-run",
        "--no-record",
        dest="no_record",
        action="store_true",
        help="Do not update .knock.json.",
    )
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()

    if args.days < 0:
        return emit_json({"status": "error", "error": "--days must be >= 0."}, code=2, pretty=args.pretty)
    if args.min_days < 0:
        return emit_json({"status": "error", "error": "--min-days must be >= 0."}, code=2, pretty=args.pretty)
    if args.cooldown_days < 0:
        return emit_json(
            {"status": "error", "error": "--cooldown-days must be >= 0."}, code=2, pretty=args.pretty
        )
    if args.room.strip() and args.snooze.strip():
        return emit_json(
            {"status": "error", "error": "Use either --room or --snooze, not both."},
            code=2,
            pretty=args.pretty,
        )

    inn_dir = Path(os.path.expanduser(args.inn_dir))
    lobby_path = inn_dir / "LOBBY.md"
    rooms_dir = inn_dir / "rooms"
    state_path = inn_dir / STATE_FILENAME

    now_utc = datetime.now(timezone.utc)
    today_date = now_utc.astimezone().date()
    today_str = today_date.isoformat()

    lobby_rows, lobby_warnings = parse_lobby_rows(lobby_path)
    rooms_state, state_warnings = load_state(state_path)
    warnings = lobby_warnings + state_warnings
    active_ids = {r["id"] for r in lobby_rows}
    rows_by_id = {r["id"]: r for r in lobby_rows}

    if args.snooze.strip():
        payload, code = handle_snooze(
            raw_id=args.snooze,
            days=args.days,
            no_record=args.no_record,
            today_date=today_date,
            rows_by_id=rows_by_id,
            active_ids=active_ids,
            rooms_state=rooms_state,
            lobby_path=lobby_path,
            state_path=state_path,
            warnings=warnings,
        )
        return emit_json(payload, code=code, pretty=args.pretty)

    chosen, stats, early_payload, early_code = select_knock_target(
        args=args,
        lobby_rows=lobby_rows,
        rows_by_id=rows_by_id,
        rooms_state=rooms_state,
        lobby_path=lobby_path,
        state_path=state_path,
        now_utc=now_utc,
        today_date=today_date,
        warnings=warnings,
    )
    if chosen is None:
        return emit_json(
            early_payload or {"status": "error", "error": "Failed to select room."},
            code=early_code,
            pretty=args.pretty,
        )

    row = chosen["row"]
    room_id = chosen["id"]
    conv_id = extract_row_conv_id(row)
    room_status, open_point = split_status_open_point(row.get("status / open point", ""))
    room_path = rooms_dir / f"{room_id}.md"
    context, ctx_warnings = read_room_context(room_path, now_utc)
    warnings.extend(ctx_warnings)

    prev_last_knocked = chosen["last_knocked"]
    prev_knock_count = chosen["knock_count"]
    new_knock_count = prev_knock_count if args.no_record else prev_knock_count + 1
    new_last_knocked = prev_last_knocked if args.no_record else today_str

    if not args.no_record:
        entry = dict(rooms_state.get(room_id, {}))
        entry["last_knocked"] = today_str
        entry["knock_count"] = new_knock_count
        # An explicit knock on a snoozed room clears the expired/overridden snooze.
        if args.room.strip() and chosen["is_snoozed"]:
            entry.pop("snooze_until", None)
        rooms_state[room_id] = entry
        try:
            save_state(state_path, rooms_state, active_ids=active_ids)
        except OSError as exc:
            warnings.append(f"Could not save knock state to {state_path}: {exc}")

    return emit_json(
        {
            "status": "dry_run" if args.no_record else "knocked",
            "id": room_id,
            "project": row.get("project", ""),
            "kind": row.get("kind", ""),
            "title": row.get("title", ""),
            "room_status": room_status,
            "open_point": open_point,
            "artifacts_cell": row.get("artifacts", "-"),
            "updated": row.get("updated", ""),
            "days_since_updated": chosen["days_since_updated"],
            "previous_last_knocked": prev_last_knocked,
            "days_since_knocked": chosen["days_since_knocked"],
            "last_knocked": new_last_knocked,
            "knock_count": new_knock_count,
            "weight": chosen["weight"],
            "cooldown_days": args.cooldown_days,
            "total_active": len(lobby_rows),
            **stats,
            "room_file": str(room_path.resolve()),
            "conversation_id": conv_id,
            "conversation_link": f"conversation://{conv_id}" if conv_id else "",
            "state_file": str(state_path.resolve()),
            **context,
            "warnings": warnings,
        },
        code=0,
        pretty=args.pretty,
    )


if __name__ == "__main__":
    raise SystemExit(main())
