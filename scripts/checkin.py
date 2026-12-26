#!/usr/bin/env python3
"""Single-shot check-in script for the `inn` registry.

Creates `$INN_DIR/rooms/R###.md` (default: `~/.inn`) and appends a row to
`$INN_DIR/LOBBY.md` in one call, while enforcing:
- No duplicate active rooms for the same `conversation_id`
- Never reusing `R###` IDs across `LOBBY.md`, `ARCHIVE.md`, and `rooms/`
- Automatic artifact discovery (`.md` files only, skipping dotfiles/metadata/resolved)
- Compact JSON output to stdout so `/inn-checkin` completes in one tool round-trip
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOM_ID_RE = re.compile(r"^(?:R|r|ห้อง\s*)?(\d+)$")
ROOM_FILE_RE = re.compile(r"^[Rr](\d+)\.md$")
MD_LINK_LABEL_RE = re.compile(r"^\[([^\]]+)\]\([^)]+\)$")
CONV_ID_SAFE_RE = re.compile(r"^[0-9a-fA-F-]+$")
CONV_LINK_RE = re.compile(r"conversation://([0-9a-fA-F-]+)", re.IGNORECASE)
YAML_NEEDS_QUOTE_RE = re.compile(r'[:#"\'\[\]{}&*!|>%@`]|^\s|\s$|\s#\s')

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
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", stripped)]


def is_separator_row(cells: list[str]) -> bool:
    if not cells:
        return False
    return all(re.match(r"^:?-{2,}:?$", c.replace(" ", "")) for c in cells if c)


def parse_md_table(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    if not path.is_file():
        return [], []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [], [f"Cannot read {path}: {exc}"]

    headers: list[str] | None = None
    rows: list[dict[str, str]] = []
    for line in text.splitlines():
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
        padded = cells + [""] * max(0, len(headers) - len(cells))
        rows.append({headers[i]: padded[i] for i in range(len(headers))})
    return rows, []


def row_id_candidate(row: dict[str, str]) -> str:
    raw_id = row.get("id", "").strip()
    link_match = MD_LINK_LABEL_RE.match(raw_id)
    return link_match.group(1).strip() if link_match else raw_id


def _row_matches_conv(row: dict[str, str], target_lower: str) -> bool:
    room_cell = row.get("room", "").strip()
    match = CONV_LINK_RE.search(room_cell)
    if match:
        return match.group(1).lower() == target_lower
    return room_cell.lower() == target_lower


def find_existing_lobby_row(rows: list[dict[str, str]], conv_id: str) -> dict[str, str] | None:
    target = conv_id.lower()
    for row in rows:
        if _row_matches_conv(row, target):
            return row
    return None


def find_previous_archive_rows(
    rows: list[dict[str, str]],
    conv_id: str,
    rooms_dir: Path,
) -> list[dict[str, str]]:
    target = conv_id.lower()
    seen_ids: set[str] = set()
    previous: list[dict[str, str]] = []
    for row in rows:
        if not _row_matches_conv(row, target):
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


def sanitize_cell(text: str) -> str:
    return " ".join(text.replace("|", "/").split())


def collapse_line(text: str) -> str:
    return " ".join(text.split())


def clean_summary(text: str, max_len: int = 180) -> str:
    collapsed = collapse_line(text)
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 1].rstrip() + "…"


def yaml_scalar(value: str) -> str:
    cleaned = collapse_line(value)
    if not cleaned:
        return '""'
    if YAML_NEEDS_QUOTE_RE.search(cleaned):
        escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return cleaned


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
        if name.startswith(".") or not name.endswith(".md"):
            continue
        if ".resolved" in name or name.endswith(".metadata.json"):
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
    status_cell = f"{status}: {sanitize_cell(open_point)}" if sanitize_cell(open_point) else status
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
        "artifact_count": len(artifacts),
        "artifacts": [a["name"] for a in artifacts],
        "artifacts_cell": artifacts_cell,
        "previous_rooms": previous_rooms,
        "warnings": warnings,
    }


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
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")
    args = parser.parse_args()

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

    warnings = art_dir_warnings + art_scan_warnings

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
        warnings=warnings,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
