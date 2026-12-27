#!/usr/bin/env python3
"""Single-shot check-out script for the `inn` registry.

Closes an active room in `$INN_DIR/LOBBY.md` (default: `~/.inn`) in one call:
- Updates `$INN_DIR/rooms/R###.md` (status, checked_out, updated, Outcome, Log)
- Appends the closed row to `$INN_DIR/ARCHIVE.md`
- Removes only the matching row from `$INN_DIR/LOBBY.md` (preserving all other lines)
- Uses atomic temp-file replacement and restores modified files on partial failure
- Archives the linked Antigravity conversation by default via local `ConversationService`
  (skips self-checkout of the active conversation to avoid canceling the turn; disable with
  `--no-archive-conversation`); API failures emit warnings without rolling back
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from inn_common import (
    ARCHIVE_HEADER,
    CONV_ID_SAFE_RE,
    build_archive_row,
    collapse_line,
    extract_row_conv_id,
    normalize_room_id,
    parse_md_table,
    remove_lobby_row,
    row_id_candidate,
    row_matches_conv,
    update_room_checkout,
)

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Single-shot check-out script for the `inn` registry."
    )
    parser.add_argument(
        "--inn-dir",
        default=os.environ.get("INN_DIR") or "~/.inn",
        help="Global inn data directory (default: $INN_DIR or ~/.inn).",
    )
    parser.add_argument(
        "--room",
        default="",
        help="Room ID to check out (accepts R001, r001, 001, or 'ห้อง 001').",
    )
    parser.add_argument(
        "--conversation-id",
        "--conv-id",
        dest="conversation_id",
        default=os.environ.get("ANTIGRAVITY_CONVERSATION_ID", ""),
        help="Conversation UUID fallback when --room is omitted.",
    )
    parser.add_argument(
        "--outcome",
        default="",
        help="Concise final outcome (1-2 lines, required).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the planned checkout result without modifying any files.",
    )
    parser.add_argument(
        "--no-archive-conversation",
        action="store_true",
        help="Skip archiving the Antigravity conversation after checkout.",
    )
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")
    args = parser.parse_args()

    room_raw = args.room.strip()
    conv_arg = args.conversation_id.strip()
    target_room_id: str | None = None

    if room_raw:
        target_room_id = normalize_room_id(room_raw)
        if not target_room_id:
            return emit_json(
                {"status": "error", "error": f"Invalid room ID: {room_raw}"},
                code=2,
                pretty=args.pretty,
            )
    elif not conv_arg:
        return emit_json(
            {
                "status": "error",
                "error": "Missing --room or --conversation-id (and ANTIGRAVITY_CONVERSATION_ID is not set).",
            },
            code=2,
            pretty=args.pretty,
        )
    elif not CONV_ID_SAFE_RE.match(conv_arg):
        return emit_json(
            {"status": "error", "error": f"Invalid conversation_id format: {conv_arg}"},
            code=2,
            pretty=args.pretty,
        )

    outcome = args.outcome.strip()
    if not outcome:
        return emit_json(
            {"status": "error", "error": "Missing --outcome for checkout."},
            code=2,
            pretty=args.pretty,
        )

    inn_dir = Path(os.path.expanduser(args.inn_dir))
    lobby_path = inn_dir / "LOBBY.md"
    archive_path = inn_dir / "ARCHIVE.md"
    rooms_dir = inn_dir / "rooms"

    if not lobby_path.is_file():
        return emit_json(
            {
                "status": "not_found",
                "error": f"Lobby file not found: {lobby_path}",
                **({"id": target_room_id} if target_room_id else {"conversation_id": conv_arg}),
            },
            code=1,
            pretty=args.pretty,
        )

    try:
        lobby_text = lobby_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return emit_json(
            {"status": "error", "error": f"Cannot read {lobby_path}: {exc}"},
            code=1,
            pretty=args.pretty,
        )

    lobby_rows = parse_md_table(lobby_text)
    target_row = resolve_target_row(
        lobby_rows,
        target_room_id=target_room_id,
        conv_id=conv_arg,
    )
    if target_row is None:
        payload: dict[str, Any] = {
            "status": "not_found",
            "error": (
                f"Active room {target_room_id} not found in {lobby_path}"
                if target_room_id
                else f"No active room found for conversation_id {conv_arg} in {lobby_path}"
            ),
        }
        if target_room_id:
            payload["id"] = target_room_id
        else:
            payload["conversation_id"] = conv_arg
        return emit_json(payload, code=1, pretty=args.pretty)

    raw_id = row_id_candidate(target_row)
    room_id = normalize_room_id(raw_id) or raw_id
    conv_id = extract_row_conv_id(target_row) or conv_arg
    project = target_row.get("project", "")
    kind = target_row.get("kind", "")
    title = target_row.get("title", "")
    room_path = rooms_dir / f"{room_id}.md"

    today = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
    warnings: list[str] = []

    updated_room: str | None = None
    if room_path.is_file():
        try:
            room_text = room_path.read_text(encoding="utf-8", errors="replace")
            updated_room = update_room_checkout(room_text, outcome=outcome, today=today)
        except OSError as exc:
            return emit_json(
                {"status": "error", "error": f"Cannot read {room_path}: {exc}"},
                code=1,
                pretty=args.pretty,
            )
    else:
        warnings.append(f"Room file not found (archived lobby row only): {room_path}")

    archive_row = build_archive_row(
        room_id=room_id,
        project=project,
        kind=kind,
        title=title,
        outcome=outcome,
        today=today,
        conv_id=conv_id,
    )
    updated_lobby, removed = remove_lobby_row(lobby_text, room_id)
    if not removed:
        return emit_json(
            {
                "status": "error",
                "error": f"Failed to locate row {room_id} for removal in {lobby_path}",
                "id": room_id,
            },
            code=1,
            pretty=args.pretty,
        )

    result_status = "dry_run" if args.dry_run else "checked_out"
    conversation_archived = False
    if args.dry_run:
        conversation_archive_status = "skipped_dry_run"
    else:
        commit_error = apply_checkout(
            room_path=room_path,
            lobby_path=lobby_path,
            archive_path=archive_path,
            updated_room=updated_room,
            archive_row=archive_row,
            updated_lobby=updated_lobby,
        )
        if commit_error:
            return emit_json(
                {"status": "error", "error": commit_error, "id": room_id},
                code=1,
                pretty=args.pretty,
            )

        current_conv_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
        if args.no_archive_conversation:
            conversation_archive_status = "skipped_flag"
        elif not conv_id:
            conversation_archive_status = "skipped_no_conversation_id"
            warnings.append("Conversation ID missing; skipped archiving conversation.")
        elif not CONV_ID_SAFE_RE.match(conv_id):
            conversation_archive_status = "failed"
            warnings.append(
                f"Invalid conversation_id format; skipped archiving conversation: {conv_id}"
            )
        elif current_conv_id and conv_id.lower() == current_conv_id.lower():
            conversation_archive_status = "skipped_self"
            warnings.append(
                "Skipped archiving the active conversation; archive it manually or via another chat."
            )
        else:
            archived, archive_err = archive_conversation(conv_id)
            if archived:
                conversation_archived = True
                conversation_archive_status = "archived"
            else:
                conversation_archive_status = "failed"
                warnings.append(f"Failed to archive conversation {conv_id}: {archive_err}")

    result: dict[str, Any] = {
        "status": result_status,
        "id": room_id,
        "title": title,
        "project": project,
        "kind": kind,
        "outcome": collapse_line(outcome),
        "checked_out": today,
        "room_file": str(room_path.resolve()),
        "lobby_file": str(lobby_path.resolve()),
        "archive_file": str(archive_path.resolve()),
        "conversation_id": conv_id,
        "conversation_link": f"conversation://{conv_id}" if conv_id else "",
        "conversation_archived": conversation_archived,
        "conversation_archive_status": conversation_archive_status,
        "warnings": warnings,
    }
    return emit_json(result, code=0, pretty=args.pretty)


def resolve_target_row(
    rows: list[dict[str, str]],
    *,
    target_room_id: str | None,
    conv_id: str,
) -> dict[str, str] | None:
    for row in rows:
        if target_room_id is not None:
            candidate = row_id_candidate(row)
            norm = normalize_room_id(candidate) or candidate.strip().upper()
            if norm == target_room_id:
                return row
        elif conv_id and row_matches_conv(row, conv_id):
            return row
    return None


def apply_checkout(
    *,
    room_path: Path,
    lobby_path: Path,
    archive_path: Path,
    updated_room: str | None,
    archive_row: str,
    updated_lobby: str,
) -> str | None:
    room_snapshot: bytes | None = None
    archive_existed = archive_path.exists()
    archive_snapshot: bytes | None = None

    try:
        if updated_room is not None and room_path.is_file():
            room_snapshot = room_path.read_bytes()
        if archive_existed:
            archive_snapshot = archive_path.read_bytes()
    except OSError as exc:
        return f"Cannot snapshot files before checkout: {exc}"

    room_written = False
    archive_written = False
    try:
        if updated_room is not None:
            atomic_write(room_path, updated_room)
            room_written = True

        archive_base = (
            archive_snapshot.decode("utf-8", errors="replace")
            if archive_snapshot and archive_snapshot.strip()
            else ARCHIVE_HEADER
        )
        if archive_base and not archive_base.endswith("\n"):
            archive_base += "\n"
        atomic_write(archive_path, archive_base + archive_row + "\n")
        archive_written = True

        atomic_write(lobby_path, updated_lobby)
        return None
    except OSError as exc:
        rollback_errors: list[str] = []
        if archive_written:
            try:
                if archive_existed and archive_snapshot is not None:
                    atomic_write_bytes(archive_path, archive_snapshot)
                elif not archive_existed and archive_path.exists():
                    archive_path.unlink()
            except OSError as rb_exc:
                rollback_errors.append(f"archive={rb_exc}")
        if room_written and room_snapshot is not None:
            try:
                atomic_write_bytes(room_path, room_snapshot)
            except OSError as rb_exc:
                rollback_errors.append(f"room={rb_exc}")
        if rollback_errors:
            return f"Checkout failed ({exc}); rollback incomplete: {', '.join(rollback_errors)}"
        return f"Checkout failed and rolled back: {exc}"


def atomic_write(path: Path, content: str) -> None:
    atomic_write_bytes(path, content.encode("utf-8"))


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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


def archive_conversation(conv_id: str) -> tuple[bool, str | None]:
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not token:
        return False, "ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN not set"

    if "://" in addr:
        return False, f"Invalid ANTIGRAVITY_LS_ADDRESS (expected host:port): {addr}"
    parsed = urlparse(f"http://{addr}")
    try:
        _ = parsed.port
    except ValueError:
        return False, f"Invalid ANTIGRAVITY_LS_ADDRESS port: {addr}"
    if (parsed.hostname or "").lower() not in LOOPBACK_HOSTS:
        return False, f"Refusing non-loopback ANTIGRAVITY_LS_ADDRESS host: {parsed.hostname or addr}"
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False, f"Invalid ANTIGRAVITY_LS_ADDRESS (expected host:port): {addr}"

    url = f"http://{addr}/product.v1.ConversationService/UpdateConversation"
    headers = {
        "Content-Type": "application/json",
        "Connect-Protocol-Version": "1",
        "x-antigravity-csrf-token": token,
    }
    payload = {
        "conversationId": conv_id,
        "annotations": {"archived": True},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode("utf-8", errors="replace").strip()
            if body:
                json.loads(body)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return False, f"ConversationService unavailable: {exc}"
    return True, None


def emit_json(payload: dict[str, Any], code: int = 0, pretty: bool = False) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2 if pretty else None))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
