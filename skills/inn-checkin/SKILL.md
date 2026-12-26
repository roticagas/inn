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
- **Never reuse IDs:** Always allocate the next sequential ID greater than the maximum `R###` found across `LOBBY.md`, `ARCHIVE.md`, and filenames in `rooms/`.
- **Discussion-first:** Rooms track ongoing discussions, ideas, designs, investigations, and runbooks — whether code has been touched or not. Do not require git branches or code handoff fields.
- **Security:** Never write secrets, API keys, tokens, or passwords into `$INN_DIR`.

## Steps

1. Resolve `INN_DIR` (use `$INN_DIR` if set and non-empty, otherwise `~/.inn`).
   Ensure `rooms/` exists and initialize `LOBBY.md` and `ARCHIVE.md` if missing:

   `LOBBY.md`:
   ```markdown
   # inn Lobby

   | ID | Project | Kind | Title | Status / Open Point | Artifacts | Updated | Room |
   | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
   ```

   `ARCHIVE.md`:
   ```markdown
   # inn Archive

   | ID | Project | Kind | Title | Outcome | Checked Out | Room |
   | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
   ```

2. Identify the current conversation:
   - `conversation_id`: from the current environment (`ANTIGRAVITY_CONVERSATION_ID` or session metadata).
   - `conversation_link`: `conversation://<conversation_id>`.
   - `project`: basename of the active workspace directory (or `global` if outside a project).
   - Check the current conversation's artifact directory for user-facing `.md` files (ignore dotfiles, `*.metadata.json`, `*.resolved*`, and `scratch/`).

3. Check `LOBBY.md` for an existing active row matching `conversation://<conversation_id>` (or the same `conversation_id`).
   - If found, report the existing `R###` ID, title, and `[R###.md](file:///...)` link, then stop.

4. Compute the next room ID:
   - Scan all `R<digits>` IDs in `LOBBY.md`, `ARCHIVE.md`, and `rooms/R*.md`.
   - Pick `max + 1`, formatted as `R001`, `R002`, ... (at least 3 digits).

5. Draft concise room metadata and notes from the current conversation (plus any note the user passed alongside `/inn-checkin`):
   - `title`: short, clear topic title
   - `kind`: one of `idea`, `design`, `investigate`, `runbook`, `doing`
   - `status`: `open` (or `waiting` if clearly blocked/waiting)
   - `today`: current local date `YYYY-MM-DD`
   - `open_point`: 1 short phrase capturing what is still open or pending

6. Write `<INN_DIR>/rooms/<ID>.md`:

   ```markdown
   ---
   id: <ID>
   title: <title>
   project: <project>
   kind: <kind>
   status: <status>
   harness: antigravity
   conversation_id: <conversation_id>
   conversation_link: conversation://<conversation_id>
   created: <YYYY-MM-DD>
   updated: <YYYY-MM-DD>
   last_synced: <YYYY-MM-DDTHH:MM:SSZ>
   ---

   # <ID>: <title>

   ## Summary
   2-3 lines on what this conversation is about.

   ## Key Points & Decided
   - Key conclusions or decisions with 1-line rationale.

   ## Rejected Paths / Dead Ends
   - Approaches ruled out and why (or `- None recorded yet.`).

   ## Open Questions / Waiting On
   - Unresolved decisions or pending items.

   ## Artifacts
   - [filename.md](file:///abs/path/to/filename.md) — short note (or `- None.`).

   ## Log
   - <YYYY-MM-DD>: Checked in.
   ```

7. Append one row to `<INN_DIR>/LOBBY.md` (replace any `|` in cell text with `/` and collapse newlines to single spaces so the Markdown table stays valid):

   ```markdown
   | <ID> | <project> | <kind> | <title> | <status>: <open_point> | <artifact_count_or_names> | <YYYY-MM-DD> | [open](conversation://<conversation_id>) |
   ```

   For the `Artifacts` column, show `-` if none, or the count/short filenames (e.g. `1 (design.md)` or `2 files`).

8. Confirm to the user with the assigned `<ID>`, clickable link to `rooms/<ID>.md`, project, kind, and how many artifacts were linked.
