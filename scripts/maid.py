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
import tempfile
import urllib.error
import urllib.request
from datetime import date, datetime, timezone, tzinfo
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from inn_common import (
    CONV_ID_SAFE_RE,
    CONV_LINK_RE,
    MD_FILE_LINK_RE,
    MD_FILE_REF_RE,
    MD_LINK_LABEL_RE,
    ROOM_FILE_RE,
    days_ago,
    extract_row_conv_id,
    is_artifact_md,
    is_separator_row,
    normalize_room_id,
    parse_frontmatter,
    parse_iso_dt,
    parse_local_date,
    parse_md_table,
    split_md_row,
    summarize_transcript_lines,
    update_room_conversation_metrics,
)

FENCED_BLOCK_RE = re.compile(r"^([`~]{3,})[^\n]*\n.*?^\1[ \t]*$", re.MULTILINE | re.DOTALL)
UNCHECKED_RE = re.compile(r"^\s*[-*]\s+\[\s\]\s+", re.MULTILINE)
CHECKED_RE = re.compile(r"^\s*[-*]\s+\[[xX]\]\s+", re.MULTILINE)
USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
MAX_API_PAGES = 10
API_PAGE_SIZE = 100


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
    for _ in range(MAX_API_PAGES):
        payload: dict[str, Any] = {"pageSize": API_PAGE_SIZE, "includeArchived": True}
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
                "parentConversationId": meta.get("parentConversationId") or "",
                "createTime": meta.get("createTime") or "",
                "updateTime": st.get("updateTime") or "",
                "runState": st.get("runState") or "",
                "archived": bool(ann.get("archived")),
                "pinned": bool(ann.get("pinned")),
            }

        page_token = data.get("nextPageToken") or None
        if not page_token:
            break
    else:
        if page_token:
            return (
                conv_map,
                f"ConversationService results truncated at {MAX_API_PAGES * API_PAGE_SIZE} conversations",
            )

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


def read_transcript_stats(
    transcript_path: Path,
) -> tuple[dict[str, Any], str | None]:
    empty = summarize_transcript_lines(())
    try:
        with transcript_path.open("rb") as fh:
            return summarize_transcript_lines(fh), None
    except FileNotFoundError:
        return empty, None
    except OSError as exc:
        return empty, f"Cannot read transcript {transcript_path}: {exc}"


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
        if not is_artifact_md(name):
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
            elif baseline_mtime is None and baseline_date is not None and mtime_dt.astimezone().date() > baseline_date.date():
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
    room_days_old = days_ago(updated_str, now)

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
    transcript_stats = summarize_transcript_lines(())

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
            if transcript_mtime is not None:
                transcript_stats, stats_err = read_transcript_stats(transcript_path)
                if stats_err and not tr_err:
                    warnings.append(stats_err)

    effective_chat_dt = chat_updated_dt or transcript_mtime
    chat_days_idle = days_ago(effective_chat_dt, now)
    chat_created_raw = (
        (chat_info.get("createTime") or "").strip()
        or str(transcript_stats.get("first_at") or "").strip()
        or meta.get("conversation_created", "").strip()
    )
    chat_created_date = parse_local_date(chat_created_raw)
    chat_age_days = days_ago(chat_created_raw, now)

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
        "created": meta.get("created") or "",
        "updated": updated_str,
        "last_synced": last_synced_str,
        "days_since_updated": room_days_old,
        "open_point": open_point,
        "room_file": str(room_path),
        "conversation_id": conv_id,
        "conversation_link": f"conversation://{conv_id}" if conv_id else "",
        "chat": {
            "title": chat_info.get("title", ""),
            "createTime": chat_created_raw,
            "created_date": chat_created_date.isoformat() if chat_created_date else "",
            "age_days": chat_age_days,
            "updateTime": effective_chat_dt.isoformat() if effective_chat_dt else "",
            "days_idle": chat_days_idle,
            "turns": transcript_stats.get("turns"),
            "active_days": transcript_stats.get("active_days"),
            "context_tokens": transcript_stats.get("context_tokens"),
            "output_tokens": transcript_stats.get("output_tokens"),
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


def collect_known_registry(
    all_lobby_rows: list[dict[str, str]],
    archive_path: Path,
    rooms_dir: Path,
    local_tz: tzinfo | None = None,
) -> tuple[set[str], dict[str, str], date | None, list[str]]:
    known_conv_ids: set[str] = set()
    conv_project_names: dict[str, str] = {}
    latest_created: date | None = None
    warnings: list[str] = []

    if rooms_dir.is_dir():
        try:
            entries = sorted(os.listdir(rooms_dir))
        except OSError as exc:
            entries = []
            warnings.append(f"Cannot list rooms directory {rooms_dir}: {exc}")
        for name in entries:
            if not ROOM_FILE_RE.match(name):
                continue
            room_path = rooms_dir / name
            if not room_path.is_file():
                continue
            try:
                raw = room_path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                warnings.append(f"Cannot read room file {room_path}: {exc}")
                continue
            meta, _ = parse_frontmatter(raw)
            cid = meta.get("conversation_id", "").strip().lower()
            project = meta.get("project", "").strip()
            if cid:
                known_conv_ids.add(cid)
                if project:
                    conv_project_names[cid] = project
            created_date = parse_local_date(meta.get("created"), tz=local_tz)
            if created_date is not None and (latest_created is None or created_date > latest_created):
                latest_created = created_date

    lobby_latest_updated: date | None = None
    for row in all_lobby_rows:
        cid = extract_row_conv_id(row).strip().lower()
        project = row.get("project", "").strip()
        if cid:
            known_conv_ids.add(cid)
            if project and cid not in conv_project_names:
                conv_project_names[cid] = project
        updated_date = parse_local_date(row.get("updated"), tz=local_tz)
        if updated_date is not None and (
            lobby_latest_updated is None or updated_date > lobby_latest_updated
        ):
            lobby_latest_updated = updated_date

    archive_latest_checked_out: date | None = None
    if archive_path.is_file():
        try:
            archive_rows = parse_md_table(archive_path.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            archive_rows = []
            warnings.append(f"Cannot read archive file {archive_path}: {exc}")
        for row in archive_rows:
            cid = extract_row_conv_id(row).strip().lower()
            project = row.get("project", "").strip()
            if cid:
                known_conv_ids.add(cid)
                if project and cid not in conv_project_names:
                    conv_project_names[cid] = project
            co_date = parse_local_date(row.get("checked out"), tz=local_tz)
            if co_date is not None and (
                archive_latest_checked_out is None or co_date > archive_latest_checked_out
            ):
                archive_latest_checked_out = co_date

    latest_checkin = latest_created or lobby_latest_updated or archive_latest_checked_out
    return known_conv_ids, conv_project_names, latest_checkin, warnings


def find_new_unchecked_conversations(
    conv_map: dict[str, dict[str, Any]],
    known_conv_ids: set[str],
    conv_project_names: dict[str, str],
    latest_checkin_date: date | None,
    now: datetime,
    *,
    project_filter: str | None = None,
    current_conv_id: str = "",
    local_tz: tzinfo | None = None,
) -> list[dict[str, Any]]:
    resolved_tz = local_tz or datetime.now().astimezone().tzinfo or timezone.utc
    project_id_to_name: dict[str, str] = {}
    for cid, info in conv_map.items():
        pid = (info.get("projectId") or "").strip()
        pname = conv_project_names.get(cid.lower(), "")
        if pid and pname and pid not in project_id_to_name:
            project_id_to_name[pid] = pname

    needle = project_filter.strip().lower() if project_filter else ""
    current_lower = current_conv_id.strip().lower()
    candidates: list[tuple[float, float, str, dict[str, Any]]] = []

    for cid, info in conv_map.items():
        if info.get("archived"):
            continue
        if (info.get("parentConversationId") or "").strip():
            continue
        if cid.lower() in known_conv_ids:
            continue

        raw_create = (info.get("createTime") or "").strip()
        raw_update = (info.get("updateTime") or "").strip()
        create_date = parse_local_date(raw_create or raw_update, tz=resolved_tz)
        if latest_checkin_date is not None and (
            create_date is None or create_date < latest_checkin_date
        ):
            continue

        project_id = (info.get("projectId") or "").strip()
        project_name = project_id_to_name.get(project_id, "")
        if needle and needle not in project_name.lower() and needle not in project_id.lower():
            continue

        create_dt = parse_iso_dt(raw_create) or parse_iso_dt(raw_update)
        update_dt = parse_iso_dt(raw_update) or create_dt
        candidates.append(
            (
                create_dt.timestamp() if create_dt else 0.0,
                update_dt.timestamp() if update_dt else 0.0,
                cid,
                {
                    "conversation_id": cid,
                    "conversation_link": f"conversation://{cid}",
                    "title": info.get("title", ""),
                    "project_id": project_id,
                    "project": project_name,
                    "create_date": create_date.isoformat() if create_date else "",
                    "createTime": raw_create,
                    "updateTime": raw_update,
                    "days_idle": days_ago(update_dt, now, tz=resolved_tz),
                    "runState": info.get("runState", ""),
                    "pinned": bool(info.get("pinned")),
                    "is_current": bool(current_lower and cid.lower() == current_lower),
                },
            )
        )

    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return [item[3] for item in candidates]


def _atomic_write_text(path: Path, content: str) -> None:
    data = content.encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def sync_rooms_metrics(
    rooms: list[dict[str, Any]],
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    updated_rooms: list[str] = []
    unchanged_count = 0
    skipped_count = 0
    errors: list[str] = []

    for room in rooms:
        room_id = str(room.get("id") or "")
        room_file = str(room.get("room_file") or "")
        room_path = Path(room_file) if room_file else None
        if room_path is None or not room_path.is_file():
            skipped_count += 1
            continue

        chat = room.get("chat") or {}
        metrics: dict[str, str] = {}
        if chat.get("created_date"):
            metrics["conversation_created"] = str(chat["created_date"])
        if chat.get("turns") is not None:
            metrics["conversation_turns"] = str(chat["turns"])
        if chat.get("active_days") is not None:
            metrics["conversation_active_days"] = str(chat["active_days"])
        if chat.get("context_tokens") is not None:
            metrics["conversation_context_tokens"] = str(chat["context_tokens"])

        if not metrics:
            skipped_count += 1
            continue

        try:
            raw = room_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            errors.append(f"Cannot read {room_path}: {exc}")
            continue

        new_text, changed = update_room_conversation_metrics(raw, metrics)
        if not changed:
            unchanged_count += 1
            continue

        if not dry_run:
            try:
                _atomic_write_text(room_path, new_text)
            except OSError as exc:
                errors.append(f"Cannot write {room_path}: {exc}")
                continue

        updated_rooms.append(room_id)

    return {
        "dry_run": dry_run,
        "updated_count": len(updated_rooms),
        "unchanged_count": unchanged_count,
        "skipped_count": skipped_count,
        "updated_rooms": updated_rooms,
        "errors": errors,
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
        "--new-since-checkin",
        action="store_true",
        help="Also list unarchived top-level conversations created on or after the latest check-in date.",
    )
    parser.add_argument(
        "--sync-metrics",
        action="store_true",
        help="Backfill/update only conversation_* frontmatter metrics in active rooms/R###.md files (preserves updated, last_synced, body, and LOBBY.md).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview --sync-metrics without modifying any files.",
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
    archive_path = inn_dir / "ARCHIVE.md"
    rooms_dir = inn_dir / "rooms"
    now = datetime.now(timezone.utc)

    all_lobby_rows, lobby_warnings = parse_lobby(lobby_path)
    lobby_rows = list(all_lobby_rows)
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
    if (lobby_rows or args.new_since_checkin) and not args.no_api:
        conv_map, api_warning = fetch_conversations_map()
    elif args.new_since_checkin and args.no_api:
        api_warning = "--new-since-checkin requires ConversationService API (skipped with --no-api)"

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

    if args.sync_metrics:
        sync_result = sync_rooms_metrics(rooms, dry_run=args.dry_run)
        report["metrics_sync"] = sync_result
        report["warnings"].extend(sync_result["errors"])

    if args.new_since_checkin:
        local_tz = datetime.now().astimezone().tzinfo or timezone.utc
        known_conv_ids, conv_project_names, latest_checkin, registry_warnings = (
            collect_known_registry(
                all_lobby_rows, archive_path, rooms_dir, local_tz=local_tz
            )
        )
        report["warnings"].extend(registry_warnings)
        unchecked = (
            find_new_unchecked_conversations(
                conv_map,
                known_conv_ids,
                conv_project_names,
                latest_checkin,
                now,
                project_filter=args.project,
                current_conv_id=os.environ.get("ANTIGRAVITY_CONVERSATION_ID", ""),
                local_tz=local_tz,
            )
            if not args.no_api
            else []
        )
        report["latest_checkin_date"] = latest_checkin.isoformat() if latest_checkin else None
        report["unchecked_count"] = len(unchecked)
        report["unchecked_conversations"] = unchecked

    indent = 2 if args.pretty else None
    print(json.dumps(report, ensure_ascii=False, indent=indent))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
