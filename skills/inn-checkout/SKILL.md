---
name: inn-checkout
description: >-
  Close and archive a checked-in inn room by recording its final outcome,
  removing it from ~/.inn/LOBBY.md, and appending it to ~/.inn/ARCHIVE.md
  (or $INN_DIR). Use only when the user invokes /inn-checkout or explicitly
  confirms checking out a specific room.
disable-model-invocation: true
---

# inn-checkout

Close an active room in the global `inn` registry (`~/.inn/`, overrideable via `$INN_DIR`) and move it from `LOBBY.md` to `ARCHIVE.md`.

## Rules

- **Explicit only:** Run only when invoked by the user or after the user explicitly confirms a checkout proposal from `/inn-maid`.
- **Keep history searchable:** Never delete `rooms/R###.md`. Update it with the final outcome and keep its row in `ARCHIVE.md` so the `R###` ID stays searchable and is never reused.
- **Security:** Never write secrets, API keys, tokens, or passwords into `$INN_DIR`.

## Steps

1. Resolve `INN_DIR` (use `$INN_DIR` if set and non-empty, otherwise `~/.inn`).
2. Identify the target room in `<INN_DIR>/LOBBY.md`:
   - If the user provided a room ID (accept `R001`, `r001`, `001`, or `ห้อง 001`), normalize it to `R###` (at least 3 digits).
   - Otherwise, match the current `conversation_id` against the `Room` column (`conversation://<uuid>`) in `LOBBY.md`.
   - If no active room matches, stop and tell the user (suggest `/inn-lobby` to inspect active rooms).
3. Determine the final outcome (1–2 concise lines):
   - Use any outcome the user provided with `/inn-checkout`.
   - Otherwise, summarize from the current conversation if checking out the current room.
   - If checking out a different room from afar and no outcome is known yet, ask the user briefly for the outcome (or record a neutral note like `Closed via /inn-checkout` only if the user explicitly asked to close without details).
4. Update `<INN_DIR>/rooms/<ID>.md` (if it exists):
   - Set frontmatter `status: checked-out`, add `checked_out: <YYYY-MM-DD>`, and set `updated: <YYYY-MM-DD>`.
   - Add or update the `## Outcome` section with the final resolution (place before `## Log` if adding it).
   - Append `- <YYYY-MM-DD>: Checked out — <short outcome>.` to `## Log`.
5. Remove the `<ID>` row from `<INN_DIR>/LOBBY.md` while keeping all other rows untouched.
6. Ensure `<INN_DIR>/ARCHIVE.md` exists with the header:

   ```markdown
   # inn Archive

   | ID | Project | Kind | Title | Outcome | Checked Out | Room |
   | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
   ```

   Append one row (replace any `|` inside cell text with `/` and collapse newlines to single spaces):

   ```markdown
   | <ID> | <project> | <kind> | <title> | <outcome> | <YYYY-MM-DD> | [open](conversation://<conversation_id>) |
   ```

7. Confirm checkout to the user with the `<ID>`, recorded outcome, and clickable links to `ARCHIVE.md` and `rooms/<ID>.md`.
