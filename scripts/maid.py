#!/usr/bin/env python3
"""Read-only, single-shot housekeeping scanner for `inn` checked-in rooms.

Inspects ONLY rooms currently active in `$INN_DIR/LOBBY.md` (default: `~/.inn`).
Outputs a compact JSON report to stdout so `/inn-maid` can assess room status,
artifact changes, remaining checklists, staleness, and checkout readiness in one turn.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOM_ID_RE = re.compile(r"^(?:R|r|ห้อง\s*)?(\d+)$")
MD_LINK_LABEL_RE = re.compile(r"^\[([^\]]+)\]\([^)]+\)$")
CONV_ID_SAFE_RE = re.compile(r"^[0-9a-fA-F-]+$")
CONV_LINK_RE = re.compile(r"conversation://([0-9a-fA-F-]+)")
MD_FILE_LINK_RE = re.compile(r"\[([^\]]+\.md)\]\([^)]+\)", re.IGNORECASE)
MD_FILE_REF_RE = re.compile(r"([^/\s\]\[()]+\.md)\b", re.IGNORECASE)
FENCED_BLOCK_RE = re.compile(r"^([`~]{3,})[^\n]*\n.*?^\1[ \t]*$", re.MULTILINE | re.DOTALL)
UNCHECKED_RE = re.compile(r"^\s*[-*]\s+\[\s\]\s+", re.MULTILINE)
CHECKED_RE = re.compile(r"^\s*[-*]\s+\[[xX]\]\s+", re.MULTILINE)
USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def normalize_room_id(raw: str) -> str | None:
    match = ROOM_ID_RE.match(raw.strip())
    if not match:
        return None
    return f"R{int(match.group(1)):03d}"


def split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", stripped)]


def is_separator_row(cells: list[str]) -> bool:
    if not cells:
        return False
    return all(re.match(r"^:?-{2,}:?$", c.replace(" ", "")) for c in cells if c)


def parse_lobby(lobby_path: Path) -> tuple[list[dict[str, str]], list[str]]:
    if not lobby_path.exists():
        return [], [f"Lobby file not found: {lobby_path}"]
    try:
        text = lobby_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [], [f"Cannot read lobby file: {exc}"]

    headers: list[str] | None = None
    rows: list[dict[str, str]] = []
    warnings: list[str] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if not line.strip().startswith("|"):
            continue
        cells = split_md_row(line)
        if not cells:
            continue
        if headers is None:
            lowered = [c.lower() for c in cells]
            if "id" in lowered and ("title" in lowered or "room" in lowered):
                headers = lowered
            continue
        if is_separator_row(cells):
            continue
        # Pad or trim cells to match header count.
        padded = cells + [""] * max(0, len(headers) - len(cells))
        row = {headers[i]: padded[i] for i in range(len(headers))}
        raw_id = row.get("id", "").strip()
        link_match = MD_LINK_LABEL_RE.match(raw_id)
        candidate_id = link_match.group(1).strip() if link_match else raw_id
        norm_id = normalize_room_id(candidate_id)
        if not norm_id:
            if raw_id:
                warnings.append(f"Skipped LOBBY.md line {line_no}: unrecognized room ID '{raw_id}'")
            continue
        row["id"] = norm_id
        rows.append(row)
    return rows, warnings


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}, text
    fm_block = text[4:end]
    body = text[end + 5 :]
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


def extract_linked_artifact_names(body: str) -> set[str]:
    names: set[str] = set()
    in_artifacts = False
    for line in body.splitlines():
        heading = re.match(r"^#{1,6}\s+(.*)$", line.strip())
        if heading:
            in_artifacts = heading.group(1).strip().lower().startswith("artifact")
            continue
        if in_artifacts:
            linked_labels = [m.strip() for m in MD_FILE_LINK_RE.findall(line)]
            if linked_labels:
                names.update(linked_labels)
            else:
                for match in MD_FILE_REF_RE.findall(line):
                    names.add(match)
    return names


def parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        if len(raw) == 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", raw):
            return datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def days_ago(dt: datetime | None, now: datetime) -> int | None:
    if dt is None:
        return None
    return max(0, (now.date() - dt.date()).days)


def fetch_conversations_map() -> tuple[dict[str, dict[str, Any]], str | None]:
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not token:
        return {}, "ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN not set"

    if "://" in addr:
        return {}, f"Invalid ANTIGRAVITY_LS_ADDRESS (expected host:port): {addr}"
    parsed = urlparse(f"http://{addr}")
    if (parsed.hostname or "").lower() not in LOOPBACK_HOSTS:
        return {}, f"Refusing non-loopback ANTIGRAVITY_LS_ADDRESS host: {parsed.hostname or addr}"

    url = f"http://{addr}/product.v1.ConversationService/ListConversations"
    headers = {
        "Content-Type": "application/json",
        "Connect-Protocol-Version": "1",
        "x-antigravity-csrf-token": token,
    }

    conv_map: dict[str, dict[str, Any]] = {}
    page_token: str | None = None
    for _ in range(10):
        payload: dict[str, Any] = {"pageSize": 100, "includeArchived": True}
        if page_token:
            payload["pageToken"] = page_token
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            return conv_map, f"ConversationService unavailable: {exc}"

        for conv in data.get("conversations", []):
            cid = conv.get("id")
            if not cid:
                continue
            ann = conv.get("annotations") or {}
            st = conv.get("state") or {}
            meta = conv.get("metadata") or {}
            conv_map[cid] = {
                "title": ann.get("title") or st.get("summary") or "",
                "summary": st.get("summary") or "",
                "projectId": meta.get("projectId") or "",
                "updateTime": st.get("updateTime") or "",
                "runState": st.get("runState") or "",
                "archived": bool(ann.get("archived")),
                "pinned": bool(ann.get("pinned")),
            }

        page_token = data.get("nextPageToken") or None
        if not page_token:
            break

    return conv_map, None


def clean_text(text: str, max_len: int = 280, head_tail: bool = False) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_len:
        return collapsed
    if not head_tail:
        return collapsed[: max_len - 1].rstrip() + "…"
    head_len = max_len // 2 - 1
    tail_len = max_len - head_len - 3
    return f"{collapsed[:head_len].rstrip()} … {collapsed[-tail_len:].lstrip()}"


def parse_transcript_lines(raw_lines: list[bytes]) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    for raw_line in raw_lines:
        try:
            rec = json.loads(raw_line.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            continue
        rec_type = rec.get("type")
        content = rec.get("content")
        if not isinstance(content, str) or not content.strip():
            continue

        if rec_type == "USER_INPUT":
            match = USER_REQ_RE.search(content)
            body = match.group(1) if match else content
            messages.append(
                {
                    "role": "user",
                    "at": rec.get("created_at") or "",
                    "text": clean_text(body),
                }
            )
        elif rec_type == "PLANNER_RESPONSE":
            messages.append(
                {
                    "role": "assistant",
                    "at": rec.get("created_at") or "",
                    "text": clean_text(content, head_tail=True),
                }
            )
    return messages


def read_transcript_tail(
    transcript_path: Path, max_messages: int = 4
) -> tuple[list[dict[str, str]], datetime | None, str | None]:
    try:
        stat = transcript_path.stat()
    except FileNotFoundError:
        return [], None, None
    except OSError as exc:
        return [], None, f"Cannot stat transcript {transcript_path}: {exc}"

    mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
    if stat.st_size == 0:
        return [], mtime, None

    chunk_sizes = (65536, 262144, 1048576)
    messages: list[dict[str, str]] = []
    exhausted = False
    try:
        with transcript_path.open("rb") as fh:
            for chunk_size in chunk_sizes:
                if stat.st_size <= chunk_size:
                    fh.seek(0)
                    raw_lines = fh.read().splitlines()
                    exhausted = True
                else:
                    fh.seek(stat.st_size - chunk_size)
                    raw_lines = fh.read().splitlines()[1:]  # Drop potentially partial first line.
                messages = parse_transcript_lines(raw_lines)
                if len(messages) >= max_messages or exhausted:
                    break
    except OSError as exc:
        return [], mtime, f"Cannot read transcript {transcript_path}: {exc}"

    if not messages and not exhausted:
        return [], mtime, f"Transcript tail exceeded {chunk_sizes[-1]} bytes without a complete message"

    return messages[-max_messages:], mtime, None


def scan_artifacts(
    brain_dir: Path,
    linked_names: set[str],
    baseline_mtime: float | None,
    baseline_date: datetime | None,
) -> tuple[list[dict[str, Any]], list[str], list[str], int, int, str | None]:
    artifacts: list[dict[str, Any]] = []
    new_names: list[str] = []
    modified_names: list[str] = []
    total_unchecked = 0
    total_checked = 0

    try:
        entries = sorted(os.listdir(brain_dir))
    except FileNotFoundError:
        return [], [], [], 0, 0, None
    except PermissionError as exc:
        return [], [], [], 0, 0, f"PermissionError reading {brain_dir}: {exc}"
    except OSError as exc:
        return [], [], [], 0, 0, f"OSError reading {brain_dir}: {exc}"

    for name in entries:
        if name.startswith("."):
            continue
        if not name.endswith(".md"):
            continue
        if ".resolved" in name or name.endswith(".metadata.json"):
            continue

        full = brain_dir / name
        if not full.is_file():
            continue

        try:
            stat = full.stat()
            content = full.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            artifacts.append({"name": name, "path": str(full), "error": str(exc)})
            continue

        mtime_dt = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        meta_summary: str | None = None
        meta_path = Path(str(full) + ".metadata.json")
        if meta_path.is_file():
            try:
                meta_data = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(meta_data.get("summary"), str):
                    meta_summary = clean_text(meta_data["summary"], 220)
            except (OSError, json.JSONDecodeError):
                pass

        prose = FENCED_BLOCK_RE.sub("", content)
        unchecked = len(UNCHECKED_RE.findall(prose))
        checked = len(CHECKED_RE.findall(prose))
        total_unchecked += unchecked
        total_checked += checked

        is_new = name not in linked_names
        is_modified = False
        if not is_new:
            if baseline_mtime is not None and stat.st_mtime > baseline_mtime + 2:
                is_modified = True
            elif baseline_mtime is None and baseline_date is not None and mtime_dt.date() > baseline_date.date():
                is_modified = True

        if is_new:
            new_names.append(name)
        elif is_modified:
            modified_names.append(name)

        artifacts.append(
            {
                "name": name,
                "path": str(full),
                "mtime": mtime_dt.isoformat(),
                "summary": meta_summary,
                "unchecked": unchecked,
                "checked": checked,
                "is_new": is_new,
                "is_modified": is_modified,
            }
        )

    return artifacts, new_names, modified_names, total_unchecked, total_checked, None


def inspect_room(
    lobby_row: dict[str, str],
    rooms_dir: Path,
    brain_root: Path,
    conv_map: dict[str, dict[str, Any]],
    now: datetime,
    stale_days: int,
) -> dict[str, Any]:
    room_id = lobby_row["id"]
    room_path = rooms_dir / f"{room_id}.md"
    warnings: list[str] = []

    meta: dict[str, str] = {}
    body = ""
    room_mtime: float | None = None
    if room_path.is_file():
        try:
            room_mtime = room_path.stat().st_mtime
            raw = room_path.read_text(encoding="utf-8", errors="replace")
            meta, body = parse_frontmatter(raw)
        except OSError as exc:
            warnings.append(f"Cannot read room file: {exc}")
    else:
        warnings.append(f"Missing room file: {room_path}")

    conv_id = meta.get("conversation_id", "").strip()
    if not conv_id:
        match = CONV_LINK_RE.search(lobby_row.get("room", ""))
        if match:
            conv_id = match.group(1)
    if not conv_id:
        warnings.append("Missing conversation_id")

    updated_str = meta.get("updated") or lobby_row.get("updated") or ""
    updated_dt = parse_iso_dt(updated_str)
    last_synced_str = meta.get("last_synced", "").strip()
    last_synced_dt = parse_iso_dt(last_synced_str)
    baseline_mtime = last_synced_dt.timestamp() if last_synced_dt is not None else room_mtime
    room_days_old = days_ago(updated_dt, now)

    chat_info: dict[str, Any] = conv_map.get(conv_id, {}) if conv_id else {}
    chat_updated_dt = parse_iso_dt(chat_info.get("updateTime"))

    linked_names = extract_linked_artifact_names(body)
    artifacts: list[dict[str, Any]] = []
    new_artifacts: list[str] = []
    modified_artifacts: list[str] = []
    total_unchecked = 0
    total_checked = 0
    recent_messages: list[dict[str, str]] = []
    transcript_mtime: datetime | None = None

    if conv_id:
        resolved_root = brain_root.resolve()
        candidate_dir = (brain_root / conv_id).resolve()
        if not CONV_ID_SAFE_RE.match(conv_id) or not candidate_dir.is_relative_to(resolved_root):
            warnings.append(f"Invalid conversation_id outside brain_dir: {conv_id}")
        else:
            (
                artifacts,
                new_artifacts,
                modified_artifacts,
                total_unchecked,
                total_checked,
                art_err,
            ) = scan_artifacts(candidate_dir, linked_names, baseline_mtime, updated_dt)
            if art_err:
                warnings.append(art_err)

            transcript_path = candidate_dir / ".system_generated" / "logs" / "transcript.jsonl"
            recent_messages, transcript_mtime, tr_err = read_transcript_tail(transcript_path)
            if tr_err:
                warnings.append(tr_err)

    effective_chat_dt = chat_updated_dt or transcript_mtime
    chat_days_idle = days_ago(effective_chat_dt, now)

    signals: list[str] = []
    if new_artifacts:
        signals.append("new_artifacts")
    if modified_artifacts:
        signals.append("modified_artifacts")
    if (
        effective_chat_dt is not None
        and baseline_mtime is not None
        and effective_chat_dt.timestamp() > baseline_mtime + 60
    ):
        signals.append("chat_activity_after_note")
    if total_checked > 0 and total_unchecked == 0:
        signals.append("all_artifact_tasks_checked")
    if chat_info.get("archived"):
        signals.append("conversation_archived")
    if chat_days_idle is not None and chat_days_idle >= stale_days:
        signals.append("stale")
    elif chat_days_idle is None and room_days_old is not None and room_days_old >= stale_days:
        signals.append("stale")

    open_point = lobby_row.get("status / open point") or lobby_row.get("status") or ""

    return {
        "id": room_id,
        "title": meta.get("title") or lobby_row.get("title") or "",
        "project": meta.get("project") or lobby_row.get("project") or "",
        "kind": meta.get("kind") or lobby_row.get("kind") or "",
        "status": meta.get("status") or "",
        "updated": updated_str,
        "last_synced": last_synced_str,
        "days_since_updated": room_days_old,
        "open_point": open_point,
        "room_file": str(room_path),
        "conversation_id": conv_id,
        "conversation_link": f"conversation://{conv_id}" if conv_id else "",
        "chat": {
            "title": chat_info.get("title", ""),
            "updateTime": effective_chat_dt.isoformat() if effective_chat_dt else "",
            "days_idle": chat_days_idle,
            "runState": chat_info.get("runState", ""),
            "archived": bool(chat_info.get("archived")),
            "pinned": bool(chat_info.get("pinned")),
        },
        "artifacts": artifacts,
        "new_artifacts": new_artifacts,
        "modified_artifacts": modified_artifacts,
        "unchecked_tasks": total_unchecked,
        "checked_tasks": total_checked,
        "recent_messages": recent_messages,
        "signals": signals,
        "warnings": warnings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only scanner for checked-in `inn` rooms."
    )
    parser.add_argument(
        "--inn-dir",
        default=os.environ.get("INN_DIR", "~/.inn"),
        help="Global inn data directory (default: $INN_DIR or ~/.inn).",
    )
    parser.add_argument(
        "--brain-dir",
        default=os.environ.get("INN_BRAIN_DIR", "~/.gemini/antigravity/brain"),
        help="Antigravity brain directory (default: $INN_BRAIN_DIR or ~/.gemini/antigravity/brain).",
    )
    parser.add_argument("--project", help="Filter rooms by project (case-insensitive substring).")
    parser.add_argument("--room", help="Filter to a single room ID (e.g. R001, r001, 001).")
    parser.add_argument(
        "--stale-days",
        type=int,
        default=7,
        help="Days without activity before flagging a room as stale (default: 7).",
    )
    parser.add_argument(
        "--no-api",
        action="store_true",
        help="Skip calling the local ConversationService API.",
    )
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")
    args = parser.parse_args()

    inn_dir = Path(os.path.expanduser(args.inn_dir))
    brain_root = Path(os.path.expanduser(args.brain_dir))
    lobby_path = inn_dir / "LOBBY.md"
    rooms_dir = inn_dir / "rooms"
    now = datetime.now(timezone.utc)

    lobby_rows, lobby_warnings = parse_lobby(lobby_path)
    if args.room:
        target = normalize_room_id(args.room)
        if not target:
            print(json.dumps({"error": f"Invalid room ID: {args.room}"}), file=sys.stderr)
            return 2
        lobby_rows = [r for r in lobby_rows if r["id"] == target]

    if args.project:
        needle = args.project.strip().lower()
        lobby_rows = [r for r in lobby_rows if needle in r.get("project", "").lower()]

    conv_map: dict[str, dict[str, Any]] = {}
    api_warning: str | None = None
    if lobby_rows and not args.no_api:
        conv_map, api_warning = fetch_conversations_map()

    rooms = [
        inspect_room(row, rooms_dir, brain_root, conv_map, now, max(1, args.stale_days))
        for row in lobby_rows
    ]

    report: dict[str, Any] = {
        "inn_dir": str(inn_dir),
        "brain_dir": str(brain_root),
        "generated_at": now.isoformat(),
        "active_count": len(rooms),
        "warnings": lobby_warnings + ([api_warning] if api_warning else []),
        "rooms": rooms,
    }

    indent = 2 if args.pretty else None
    print(json.dumps(report, ensure_ascii=False, indent=indent))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
