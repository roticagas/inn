#!/usr/bin/env python3
"""Single-shot check-in script for the `inn` registry.

Creates `$INN_DIR/rooms/R###.md` (default: `~/.inn`) and appends a row to
`$INN_DIR/LOBBY.md` in one call, while enforcing:
- No duplicate active rooms for the same `conversation_id`
- Never reusing `R###` IDs across `LOBBY.md`, `ARCHIVE.md`, and `rooms/`
- Automatic artifact discovery (`.md` files only, skipping dotfiles/metadata/resolved)
- Prefixes the Antigravity conversation title with `[R###]` via local `ConversationService`
  (disable with `--no-prefix-title`; retry prefixing an existing active room with `--prefix-only`;
  API failures warn without rolling back)
- Compact JSON output to stdout so `/inn-checkin` completes in one tool round-trip
"""

from __future__ import annotations

import argparse
import json
import os
import sys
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
    LOBBY_HEADER,
    ROOM_FILE_RE,
    VALID_KINDS,
    VALID_STATUSES,
    build_lobby_row,
    collapse_line,
    extract_room_num,
    format_prefixed_title,
    is_artifact_md,
    normalize_room_id,
    parse_local_date,
    parse_md_table as parse_md_table_text,
    row_id_candidate,
    row_matches_conv,
    sanitize_cell,
    summarize_transcript_lines,
    yaml_scalar,
)

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def parse_md_table(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    if not path.is_file():
        return [], []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [], [f"Cannot read {path}: {exc}"]
    return parse_md_table_text(text), []


def find_existing_lobby_row(rows: list[dict[str, str]], conv_id: str) -> dict[str, str] | None:
    for row in rows:
        if row_matches_conv(row, conv_id):
            return row
    return None


def find_previous_archive_rows(
    rows: list[dict[str, str]],
    conv_id: str,
    rooms_dir: Path,
) -> list[dict[str, str]]:
    seen_ids: set[str] = set()
    previous: list[dict[str, str]] = []
    for row in rows:
        if not row_matches_conv(row, conv_id):
            continue
        raw_id = row_id_candidate(row)
        prev_id = normalize_room_id(raw_id) or raw_id
        if not prev_id or prev_id in seen_ids:
            continue
        seen_ids.add(prev_id)
        previous.append(
            {
                "id": prev_id,
                "title": row.get("title", ""),
                "project": row.get("project", ""),
                "kind": row.get("kind", ""),
                "outcome": row.get("outcome", ""),
                "checked_out": row.get("checked out", ""),
                "room_file": str((rooms_dir / f"{prev_id}.md").resolve()),
            }
        )
    return previous


def max_room_number(
    lobby_rows: list[dict[str, str]],
    archive_rows: list[dict[str, str]],
    rooms_dir: Path,
) -> tuple[int, list[str]]:
    max_num = 0
    warnings: list[str] = []

    for row in lobby_rows:
        num = extract_room_num(row_id_candidate(row))
        if num is not None and num > max_num:
            max_num = num

    for row in archive_rows:
        num = extract_room_num(row_id_candidate(row))
        if num is not None and num > max_num:
            max_num = num

    if rooms_dir.is_dir():
        try:
            for name in os.listdir(rooms_dir):
                match = ROOM_FILE_RE.match(name)
                if match:
                    num = int(match.group(1))
                    if num > max_num:
                        max_num = num
        except OSError as exc:
            warnings.append(f"Cannot list {rooms_dir}: {exc}")

    return max_num, warnings


def clean_summary(text: str, max_len: int = 180) -> str:
    collapsed = collapse_line(text)
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 1].rstrip() + "…"


def scan_artifacts(
    artifact_dir: Path | None,
) -> tuple[list[dict[str, str]], list[str]]:
    if artifact_dir is None:
        return [], []
    warnings: list[str] = []
    artifacts: list[dict[str, str]] = []

    try:
        entries = sorted(os.listdir(artifact_dir))
    except FileNotFoundError:
        return [], []
    except PermissionError as exc:
        return [], [f"PermissionError reading {artifact_dir}: {exc}"]
    except OSError as exc:
        return [], [f"OSError reading {artifact_dir}: {exc}"]

    for name in entries:
        if not is_artifact_md(name):
            continue
        full = artifact_dir / name
        if not full.is_file():
            continue

        summary = ""
        meta_path = Path(str(full) + ".metadata.json")
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(meta, dict) and isinstance(meta.get("summary"), str):
                    summary = clean_summary(meta["summary"])
            except (OSError, json.JSONDecodeError):
                pass

        artifacts.append(
            {
                "name": name,
                "path": str(full.resolve()),
                "uri": full.resolve().as_uri(),
                "summary": summary,
            }
        )

    return artifacts, warnings


def scan_transcript_stats(
    artifact_dir: Path | None,
) -> tuple[dict[str, Any], list[str]]:
    empty: dict[str, Any] = {
        "conversation_created": "",
        "conversation_turns": None,
        "conversation_active_days": None,
        "conversation_context_tokens": None,
        "conversation_output_tokens": None,
    }
    if artifact_dir is None:
        return empty, []
    transcript_path = artifact_dir / ".system_generated" / "logs" / "transcript.jsonl"
    if not transcript_path.is_file():
        return empty, []
    try:
        with transcript_path.open("rb") as fh:
            stats = summarize_transcript_lines(fh)
    except OSError as exc:
        return empty, [f"Cannot read transcript {transcript_path}: {exc}"]

    created_date = parse_local_date(stats.get("first_at"))
    return (
        {
            "conversation_created": created_date.isoformat() if created_date else "",
            "conversation_turns": stats.get("turns"),
            "conversation_active_days": stats.get("active_days"),
            "conversation_context_tokens": stats.get("context_tokens"),
            "conversation_output_tokens": stats.get("output_tokens"),
        },
        [],
    )


def format_artifacts_cell(artifacts: list[dict[str, str]]) -> str:
    count = len(artifacts)
    if count == 0:
        return "-"
    if count == 1:
        return f"1 ({sanitize_cell(artifacts[0]['name'])})"
    return f"{count} files"


def format_bullets(items: list[str], fallback: str) -> str:
    cleaned = [collapse_line(x) for x in items if collapse_line(x)]
    if not cleaned:
        return f"- {fallback}"
    return "\n".join(f"- {item}" for item in cleaned)


def build_room_markdown(
    *,
    room_id: str,
    title: str,
    project: str,
    kind: str,
    status: str,
    conv_id: str,
    today: str,
    last_synced: str,
    summary: str,
    decided: list[str],
    rejected: list[str],
    open_questions: list[str],
    artifacts: list[dict[str, str]],
    previous_rooms: list[dict[str, str]],
    conversation_stats: dict[str, Any] | None = None,
) -> str:
    if artifacts:
        art_lines = []
        for art in artifacts:
            note = f" — {art['summary']}" if art["summary"] else ""
            art_lines.append(f"- [{art['name']}]({art['uri']}){note}")
        artifacts_block = "\n".join(art_lines)
    else:
        artifacts_block = "- None."

    summary_text = summary.strip() if summary.strip() else f"{collapse_line(title)}."
    decided_block = format_bullets(decided, "None recorded yet.")
    rejected_block = format_bullets(rejected, "None recorded yet.")
    open_block = format_bullets(open_questions, "None recorded yet.")
    prev_ids = ", ".join(r["id"] for r in previous_rooms)
    prev_fm_line = f"previous_rooms: {prev_ids}\n" if prev_ids else ""
    stats = conversation_stats or {}
    conv_metric_lines = ""
    if stats.get("conversation_created"):
        conv_metric_lines += f"conversation_created: {stats['conversation_created']}\n"
    if stats.get("conversation_turns") is not None:
        conv_metric_lines += f"conversation_turns: {stats['conversation_turns']}\n"
    if stats.get("conversation_active_days") is not None:
        conv_metric_lines += f"conversation_active_days: {stats['conversation_active_days']}\n"
    if stats.get("conversation_context_tokens") is not None:
        conv_metric_lines += f"conversation_context_tokens: {stats['conversation_context_tokens']}\n"
    checkin_log_line = (
        f"- {today}: Checked in (previously opened in {prev_ids}).\n"
        if prev_ids
        else f"- {today}: Checked in.\n"
    )

    return (
        "---\n"
        f"id: {room_id}\n"
        f"title: {yaml_scalar(title)}\n"
        f"project: {yaml_scalar(project)}\n"
        f"kind: {kind}\n"
        f"status: {status}\n"
        "harness: antigravity\n"
        f"conversation_id: {conv_id}\n"
        f"conversation_link: conversation://{conv_id}\n"
        f"{conv_metric_lines}"
        f"{prev_fm_line}"
        f"created: {today}\n"
        f"updated: {today}\n"
        f"last_synced: {last_synced}\n"
        "---\n"
        "\n"
        f"# {room_id}: {collapse_line(title)}\n"
        "\n"
        "## Summary\n"
        f"{summary_text}\n"
        "\n"
        "## Key Points & Decided\n"
        f"{decided_block}\n"
        "\n"
        "## Rejected Paths / Dead Ends\n"
        f"{rejected_block}\n"
        "\n"
        "## Open Questions / Waiting On\n"
        f"{open_block}\n"
        "\n"
        "## Artifacts\n"
        f"{artifacts_block}\n"
        "\n"
        "## Log\n"
        f"{checkin_log_line}"
    )


def ensure_file(path: Path, initial_content: str) -> None:
    if not path.exists():
        path.write_text(initial_content, encoding="utf-8")


def append_line(path: Path, line: str) -> None:
    existing_size = path.stat().st_size if path.exists() else 0
    needs_leading_nl = False
    if existing_size > 0:
        with path.open("rb") as fh:
            fh.seek(-1, os.SEEK_END)
            needs_leading_nl = fh.read(1) != b"\n"
    with path.open("a", encoding="utf-8") as fh:
        if needs_leading_nl:
            fh.write("\n")
        fh.write(line + "\n")


def resolve_artifact_dir(
    explicit_dir: str | None,
    brain_root: Path,
    conv_id: str,
) -> tuple[Path | None, list[str]]:
    if explicit_dir:
        candidate = Path(os.path.expanduser(explicit_dir))
        if not candidate.is_dir():
            return None, [f"Artifact directory not found: {candidate}"]
        return candidate, []

    resolved_root = brain_root.resolve()
    candidate = (brain_root / conv_id).resolve()
    if not candidate.is_relative_to(resolved_root):
        return None, [f"Invalid conversation_id outside brain_dir: {conv_id}"]
    if not candidate.is_dir():
        return None, []
    return candidate, []


def build_result(
    *,
    status: str,
    room_id: str,
    title: str,
    project: str,
    kind: str,
    room_status: str,
    open_point: str,
    today: str,
    last_synced: str,
    room_file: Path,
    lobby_file: Path,
    conv_id: str,
    artifacts: list[dict[str, str]],
    artifacts_cell: str,
    previous_rooms: list[dict[str, str]],
    conversation_stats: dict[str, Any],
    conversation_title_prefixed: bool,
    conversation_title_status: str,
    conversation_title: str,
    warnings: list[str],
) -> dict[str, Any]:
    return {
        "status": status,
        "id": room_id,
        "title": title,
        "project": project,
        "kind": kind,
        "room_status": room_status,
        "open_point": open_point,
        "updated": today,
        "last_synced": last_synced,
        "room_file": str(room_file),
        "lobby_file": str(lobby_file),
        "conversation_id": conv_id,
        "conversation_link": f"conversation://{conv_id}",
        "conversation_created": conversation_stats.get("conversation_created", ""),
        "conversation_turns": conversation_stats.get("conversation_turns"),
        "conversation_active_days": conversation_stats.get("conversation_active_days"),
        "conversation_context_tokens": conversation_stats.get("conversation_context_tokens"),
        "conversation_output_tokens": conversation_stats.get("conversation_output_tokens"),
        "artifact_count": len(artifacts),
        "artifacts": [a["name"] for a in artifacts],
        "artifacts_cell": artifacts_cell,
        "previous_rooms": previous_rooms,
        "conversation_title_prefixed": conversation_title_prefixed,
        "conversation_title_status": conversation_title_status,
        "conversation_title": conversation_title,
        "warnings": warnings,
    }


def _conversation_service_post(
    method: str,
    payload: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not token:
        return None, "ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN not set"

    if "://" in addr:
        return None, f"Invalid ANTIGRAVITY_LS_ADDRESS (expected host:port): {addr}"
    parsed = urlparse(f"http://{addr}")
    try:
        _ = parsed.port
    except ValueError:
        return None, f"Invalid ANTIGRAVITY_LS_ADDRESS port: {addr}"
    if (parsed.hostname or "").lower() not in LOOPBACK_HOSTS:
        return None, f"Refusing non-loopback ANTIGRAVITY_LS_ADDRESS host: {parsed.hostname or addr}"
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return None, f"Invalid ANTIGRAVITY_LS_ADDRESS (expected host:port): {addr}"

    url = f"http://{addr}/product.v1.ConversationService/{method}"
    headers = {
        "Content-Type": "application/json",
        "Connect-Protocol-Version": "1",
        "x-antigravity-csrf-token": token,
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
            data = json.loads(body) if body else {}
            if not isinstance(data, dict):
                return None, f"ConversationService {method} returned non-object JSON"
            return data, None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return None, f"ConversationService unavailable: {exc}"


def prefix_conversation_title(
    conv_id: str,
    room_id: str,
    fallback_title: str,
) -> tuple[bool, str, str, str | None]:
    data, err = _conversation_service_post("GetConversation", {"conversationId": conv_id})
    if err is not None or data is None:
        return False, "failed", "", err or "ConversationService unavailable"

    conv = data.get("conversation") if isinstance(data.get("conversation"), dict) else data
    ann = conv.get("annotations") if isinstance(conv.get("annotations"), dict) else {}
    st = conv.get("state") if isinstance(conv.get("state"), dict) else {}
    current_title = collapse_line(ann.get("title") or "") if isinstance(ann.get("title"), str) else ""
    current_summary = collapse_line(st.get("summary") or "") if isinstance(st.get("summary"), str) else ""

    desired_title = format_prefixed_title(room_id, current_title or current_summary, fallback_title)
    if current_title == desired_title:
        return True, "already_prefixed", desired_title, None

    _, update_err = _conversation_service_post(
        "UpdateConversation",
        {
            "conversationId": conv_id,
            "annotations": {"title": desired_title},
        },
    )
    if update_err is not None:
        return False, "failed", "", update_err
    return True, "prefixed", desired_title, None


def emit_error(message: str, code: int = 2) -> int:
    print(json.dumps({"status": "error", "error": message}, ensure_ascii=False))
    return code


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Single-shot check-in script for the `inn` registry."
    )
    parser.add_argument(
        "--inn-dir",
        default=os.environ.get("INN_DIR") or "~/.inn",
        help="Global inn data directory (default: $INN_DIR or ~/.inn).",
    )
    parser.add_argument(
        "--brain-dir",
        default=os.environ.get("INN_BRAIN_DIR") or "~/.gemini/antigravity/brain",
        help="Antigravity brain directory (default: $INN_BRAIN_DIR or ~/.gemini/antigravity/brain).",
    )
    parser.add_argument(
        "--artifact-dir",
        help="Explicit artifact directory for the current conversation (overrides <brain-dir>/<conversation-id>).",
    )
    parser.add_argument(
        "--conversation-id",
        "--conv-id",
        dest="conversation_id",
        default=os.environ.get("ANTIGRAVITY_CONVERSATION_ID", ""),
        help="Conversation UUID (default: $ANTIGRAVITY_CONVERSATION_ID).",
    )
    parser.add_argument(
        "--project",
        default="global",
        help="Project name (basename of active workspace, or 'global').",
    )
    parser.add_argument(
        "--kind",
        choices=VALID_KINDS,
        default="idea",
        help="Room kind.",
    )
    parser.add_argument(
        "--title",
        default="",
        help="Short, clear topic title.",
    )
    parser.add_argument(
        "--status",
        choices=VALID_STATUSES,
        default="open",
        help="Initial room status (default: open).",
    )
    parser.add_argument(
        "--open-point",
        default="",
        help="One short phrase capturing what is still open or pending.",
    )
    parser.add_argument(
        "--summary",
        default="",
        help="2-3 lines on what this conversation is about.",
    )
    parser.add_argument(
        "--decided",
        action="append",
        default=[],
        help="Key conclusion or decision bullet (repeatable).",
    )
    parser.add_argument(
        "--rejected",
        action="append",
        default=[],
        help="Rejected path / dead end bullet (repeatable).",
    )
    parser.add_argument(
        "--open-question",
        action="append",
        default=[],
        help="Unresolved question / pending item bullet (repeatable).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the planned result without writing any files.",
    )
    parser.add_argument(
        "--no-prefix-title",
        action="store_true",
        help="Skip prefixing the Antigravity conversation title with [R###].",
    )
    parser.add_argument(
        "--prefix-only",
        action="store_true",
        help="Prefix the Antigravity conversation title for an already checked-in room in LOBBY.md without modifying inn files.",
    )
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")
    args = parser.parse_args()

    if args.prefix_only and args.no_prefix_title:
        return emit_error("Cannot combine --prefix-only with --no-prefix-title.")
    if args.prefix_only and args.dry_run:
        return emit_error("Cannot combine --prefix-only with --dry-run.")

    conv_id = args.conversation_id.strip()
    if not conv_id:
        return emit_error("Missing --conversation-id (and ANTIGRAVITY_CONVERSATION_ID is not set).")
    if not CONV_ID_SAFE_RE.match(conv_id):
        return emit_error(f"Invalid conversation_id format: {conv_id}")

    inn_dir = Path(os.path.expanduser(args.inn_dir))
    brain_root = Path(os.path.expanduser(args.brain_dir))
    lobby_path = inn_dir / "LOBBY.md"
    archive_path = inn_dir / "ARCHIVE.md"
    rooms_dir = inn_dir / "rooms"

    lobby_rows, lobby_warnings = parse_md_table(lobby_path)
    if lobby_warnings:
        return emit_error("; ".join(lobby_warnings), code=1)
    existing = find_existing_lobby_row(lobby_rows, conv_id)
    if args.prefix_only:
        if existing is None:
            result = {
                "status": "not_found",
                "conversation_id": conv_id,
                "lobby_file": str(lobby_path.resolve()),
                "warnings": [],
            }
            print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
            return 1

        existing_id = normalize_room_id(row_id_candidate(existing)) or row_id_candidate(existing)
        fallback_title = collapse_line(args.title) or collapse_line(existing.get("title", ""))
        prefixed, title_status, new_title, title_err = prefix_conversation_title(
            conv_id,
            existing_id,
            fallback_title,
        )
        prefix_warnings = (
            [f"Failed to prefix conversation title for {conv_id}: {title_err}"]
            if title_err
            else []
        )
        result = {
            "status": "prefixed" if prefixed else "prefix_failed",
            "id": existing_id,
            "title": existing.get("title", ""),
            "project": existing.get("project", ""),
            "kind": existing.get("kind", ""),
            "room_file": str((rooms_dir / f"{existing_id}.md").resolve()),
            "lobby_file": str(lobby_path.resolve()),
            "conversation_id": conv_id,
            "conversation_link": f"conversation://{conv_id}",
            "conversation_title_prefixed": prefixed,
            "conversation_title_status": title_status,
            "conversation_title": new_title,
            "warnings": prefix_warnings,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
        return 0 if prefixed else 1

    if existing is not None:
        existing_id = normalize_room_id(row_id_candidate(existing)) or row_id_candidate(existing)
        result: dict[str, Any] = {
            "status": "already_checked_in",
            "id": existing_id,
            "title": existing.get("title", ""),
            "project": existing.get("project", ""),
            "kind": existing.get("kind", ""),
            "room_file": str((rooms_dir / f"{existing_id}.md").resolve()),
            "lobby_file": str(lobby_path.resolve()),
            "conversation_id": conv_id,
            "conversation_link": f"conversation://{conv_id}",
            "warnings": [],
        }
        print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
        return 0

    title = collapse_line(args.title)
    if not title:
        return emit_error("Missing --title for new check-in.")

    project = collapse_line(args.project) or "global"
    open_questions = list(args.open_question)
    open_point = collapse_line(args.open_point)
    if not open_point and open_questions:
        open_point = collapse_line(open_questions[0])
    if open_point and not open_questions:
        open_questions = [open_point]

    archive_rows, archive_warnings = parse_md_table(archive_path)
    if archive_warnings:
        return emit_error("; ".join(archive_warnings), code=1)
    previous_rooms = find_previous_archive_rows(archive_rows, conv_id, rooms_dir)
    max_num, dir_warnings = max_room_number(lobby_rows, archive_rows, rooms_dir)
    if dir_warnings:
        return emit_error("; ".join(dir_warnings), code=1)

    artifact_dir, art_dir_warnings = resolve_artifact_dir(args.artifact_dir, brain_root, conv_id)
    artifacts, art_scan_warnings = scan_artifacts(artifact_dir)
    artifacts_cell = format_artifacts_cell(artifacts)
    conversation_stats, transcript_warnings = scan_transcript_stats(artifact_dir)

    warnings = art_dir_warnings + art_scan_warnings + transcript_warnings

    now_utc = datetime.now(timezone.utc)
    today = now_utc.astimezone().strftime("%Y-%m-%d")
    last_synced = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    room_id = f"R{max_num + 1:03d}"
    room_path = rooms_dir / f"{room_id}.md"

    if args.dry_run:
        result = build_result(
            status="dry_run",
            room_id=room_id,
            title=title,
            project=project,
            kind=args.kind,
            room_status=args.status,
            open_point=open_point,
            today=today,
            last_synced=last_synced,
            room_file=room_path,
            lobby_file=lobby_path,
            conv_id=conv_id,
            artifacts=artifacts,
            artifacts_cell=artifacts_cell,
            previous_rooms=previous_rooms,
            conversation_stats=conversation_stats,
            conversation_title_prefixed=False,
            conversation_title_status="skipped_dry_run",
            conversation_title="",
            warnings=warnings,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
        return 0

    try:
        rooms_dir.mkdir(parents=True, exist_ok=True)
        ensure_file(lobby_path, LOBBY_HEADER)
        ensure_file(archive_path, ARCHIVE_HEADER)
    except OSError as exc:
        return emit_error(f"Cannot initialize inn directory {inn_dir}: {exc}", code=1)

    created_path: Path | None = None
    next_num = max_num + 1
    for _ in range(10):
        candidate_id = f"R{next_num:03d}"
        candidate_path = rooms_dir / f"{candidate_id}.md"
        content = build_room_markdown(
            room_id=candidate_id,
            title=title,
            project=project,
            kind=args.kind,
            status=args.status,
            conv_id=conv_id,
            today=today,
            last_synced=last_synced,
            summary=args.summary,
            decided=args.decided,
            rejected=args.rejected,
            open_questions=open_questions,
            artifacts=artifacts,
            previous_rooms=previous_rooms,
            conversation_stats=conversation_stats,
        )
        try:
            with candidate_path.open("x", encoding="utf-8") as fh:
                fh.write(content)
            room_id = candidate_id
            created_path = candidate_path
            break
        except FileExistsError:
            next_num += 1
        except OSError as exc:
            return emit_error(f"Cannot write room file {candidate_path}: {exc}", code=1)

    if created_path is None:
        return emit_error("Could not allocate a unique room file after 10 attempts.", code=1)

    lobby_row = build_lobby_row(
        room_id=room_id,
        project=project,
        kind=args.kind,
        title=title,
        status=args.status,
        open_point=open_point,
        artifacts_cell=artifacts_cell,
        today=today,
        conv_id=conv_id,
    )
    try:
        append_line(lobby_path, lobby_row)
    except OSError as exc:
        try:
            created_path.unlink()
        except OSError:
            pass
        return emit_error(f"Cannot append to {lobby_path}: {exc}", code=1)

    conversation_title_prefixed = False
    conversation_title = ""
    if args.no_prefix_title:
        conversation_title_status = "skipped_flag"
    else:
        prefixed, title_status, new_title, title_err = prefix_conversation_title(
            conv_id,
            room_id,
            title,
        )
        conversation_title_prefixed = prefixed
        conversation_title_status = title_status
        conversation_title = new_title
        if title_err:
            warnings.append(f"Failed to prefix conversation title for {conv_id}: {title_err}")

    result = build_result(
        status="checked_in",
        room_id=room_id,
        title=title,
        project=project,
        kind=args.kind,
        room_status=args.status,
        open_point=open_point,
        today=today,
        last_synced=last_synced,
        room_file=created_path.resolve(),
        lobby_file=lobby_path.resolve(),
        conv_id=conv_id,
        artifacts=artifacts,
        artifacts_cell=artifacts_cell,
        previous_rooms=previous_rooms,
        conversation_stats=conversation_stats,
        conversation_title_prefixed=conversation_title_prefixed,
        conversation_title_status=conversation_title_status,
        conversation_title=conversation_title,
        warnings=warnings,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
