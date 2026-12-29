---
name: inn-checkin
description: >-
  Explicitly check in the current conversation as a numbered room (R001, R002, ...)
  in ~/.inn/ (or $INN_DIR). Use only when the user invokes /inn-checkin or
  explicitly asks to check in / register this conversation in the inn registry.
disable-model-invocation: true
---

# inn-checkin

Register the current conversation as a numbered room in the global `inn` registry (`~/.inn/`, overrideable via `$INN_DIR`).

## Rules

- **Explicit only:** Run only when invoked by the user. Never check in conversations automatically.
- **No duplicates:** If the current `conversation_id` is already active in `LOBBY.md`, report its existing `R###` ID and stop. Do not create a duplicate room and do not silently overwrite it (point the user to `/inn-maid` to inspect changes or `/inn-checkout` to close it).
- **Never reopen checked-out rooms:** If the current `conversation_id` was previously checked out (present in `ARCHIVE.md`), do not reopen or modify the archived room. Still allocate a new `R###` ID and note the previous room(s) in the new room's frontmatter (`previous_rooms`) and `## Log`.
- **Never reuse IDs:** Always allocate the next sequential ID greater than the maximum `R###` found across `LOBBY.md`, `ARCHIVE.md`, and filenames in `rooms/`.
- **Discussion-first:** Rooms track ongoing discussions, ideas, designs, investigations, and runbooks — whether code has been touched or not. Do not require git branches or code handoff fields.
- **Security:** Never write secrets, API keys, tokens, or passwords into `$INN_DIR`.

## Fast Path (One Tool Call)

Run [checkin.py](../../scripts/checkin.py) **once on your first turn** (requires sibling `inn_common.py` in `scripts/`). Do **not** run `env`, `ls`, or read `LOBBY.md`, `ARCHIVE.md`, or `rooms/` beforehand — the script handles directory initialization, duplicate detection, ID allocation, artifact discovery, timestamps, Markdown table escaping, and file writes in one shot.

1. Pull these values directly from the session metadata already in context (plus any note the user passed with `/inn-checkin`):
   - `--conversation-id`: `Conversation ID` from session metadata (or omit to let the script read `$ANTIGRAVITY_CONVERSATION_ID`).
   - `--project`: basename of the active workspace directory (or `global` if outside a project).
   - `--artifact-dir`: `Artifact Directory Path` from session metadata (optional; defaults to `<INN_BRAIN_DIR>/<conversation_id>`).
   - `--kind`: one of `idea`, `design`, `investigate`, `runbook`, `doing`.
   - `--title`: short, clear topic title.
   - `--status`: `open` (default) or `waiting` if clearly blocked/waiting.
   - `--open-point`: 1 short phrase capturing what is still open or pending.
   - Keep notes lean for speed (you can always enrich later with `/inn-maid`): pass `--summary` (1–2 lines) and optional repeatable `--decided`, `--rejected`, `--open-question` bullets only if worth capturing immediately.

2. Invoke the script in a single command (use single quotes so shell metacharacters like `$`, backticks, or spaces are not expanded; escape any literal `'` as `'\''`):

   ```bash
   python3 '<path-to-checkin.py>' \
     --conversation-id '<conversation_id>' \
     --project '<project>' \
     --artifact-dir '<artifact_dir>' \
     --kind '<kind>' \
     --title '<title>' \
     --status '<open|waiting>' \
     --open-point '<open_point>' \
     --summary '<1-2 line summary>'
   ```

   Optional flags: `--decided '...'`, `--rejected '...'`, `--open-question '...'` (repeatable), `--no-prefix-title` (skip prefixing the Antigravity conversation title with `[R###]`), `--prefix-only` (only prefix an already checked-in active room's conversation title without touching `~/.inn/` files), `--inn-dir '<path>'`, `--dry-run`, `--pretty`.

   By default, `checkin.py` prefixes the Antigravity conversation title with `[R###]` via local `ConversationService` (replacing any prior `[R###]` prefix on re-check-in).
   - If the sandbox blocks writing to `~/.inn/` (the command errors before check-in), retry that single `checkin.py` command outside the sandbox.
   - If `status: "checked_in"` succeeds **but** `conversation_title_status: "failed"` (for example, because `~/.inn/` was writable in the sandbox while local `ConversationService` was blocked), do **not** re-run a full check-in (it will return `already_checked_in`). Run a single follow-up command outside the sandbox to apply only the title prefix:

     ```bash
     python3 '<path-to-checkin.py>' --prefix-only --conversation-id '<conversation_id>'
     ```

     API failures emit a warning without rolling back the check-in.

3. Handle the JSON response and reply immediately:
   - `status: "already_checked_in"`: report the existing `id`, `title`, and clickable `[<id>.md](file://<room_file>)` link, point to `/inn-maid` or `/inn-checkout`, and stop.
   - `status: "checked_in"`: confirm the assigned `id`, clickable `[<id>.md](file://<room_file>)` link, `project`, `kind`, and `artifact_count` (mentioning any `warnings`). If `previous_rooms` is non-empty, also mention that this conversation was previously opened/closed in those room(s) with clickable `[<prev_id>.md](file://<prev_room_file>)` links and their `checked_out` date / `outcome`.
   - `status: "error"`: report the error clearly.
