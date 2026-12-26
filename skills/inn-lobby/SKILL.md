---
name: inn-lobby
description: >-
  Read-only front-desk view of all active rooms checked into ~/.inn/LOBBY.md
  (or $INN_DIR/LOBBY.md). Use when the user invokes /inn-lobby or asks to see
  their checked-in inn rooms.
disable-model-invocation: true
---

# inn-lobby

Display active rooms from `<INN_DIR>/LOBBY.md` (default: `~/.inn/LOBBY.md`).

## Rules

- **Strictly read-only:** Never create, edit, or delete files.
- **Fast single-file read:** Read **only** `<INN_DIR>/LOBBY.md`. Do not scan `rooms/`, `~/.gemini/antigravity/brain/`, or call `ConversationService`.

## Steps

1. Resolve `INN_DIR` (use `$INN_DIR` if set and non-empty, otherwise `~/.inn`).
2. Read `<INN_DIR>/LOBBY.md`.
   - If the file does not exist or contains no room rows, reply that the lobby is empty and mention `/inn-checkin`.
3. If the user passed a filter argument (for example `/inn-lobby etax2` or `/inn-lobby design`), filter rows case-insensitively across `Project`, `Kind`, `Title`, `Status / Open Point`, and `ID` (accepting `R001`, `r001`, or `001` as `R001`).
4. Present the matching rooms in a **compact 2-line list** (do **not** dump the raw 8-column table), keeping clickable `conversation://` links intact and linking each room ID to its note file (`[R001](file://<abs_inn_dir>/rooms/R001.md)`):
   - **Summary line** at the top: e.g. `**18 active** · 2 waiting · 3 with docs · updated 2026-12-20 – 2026-12-26 · as of 2026-12-26 14:08`
     - Omit `waiting` / `with docs` when zero.
     - For `updated`, compute the min–max range from matching rows' `Updated` column (show a single date like `updated 2026-12-26` when all rows share the same date; omit if missing).
     - For `as of`, use the current local date and time (`YYYY-MM-DD HH:MM`, from session metadata when available) so the user can tell how fresh the snapshot is when scrolling back.
     - Append `· filter: <query>` when filtered.
   - **Waiting first:** If any matching rows have status `waiting`, put them under `### ⏳ Waiting (<n>)` and include the project tag inline so context isn't lost. Do not repeat those rooms under their project sections.
   - **Group remaining rows by `Project`:** Render each project under `### 📁 <project> (<n>)`.
   - **Each room is 2 short lines:**
     - Line 1 (project section): ``- [R001](file://<abs_inn_dir>/rooms/R001.md) `investigate` **<Title>** · [chat](conversation://<uuid>)``
     - Line 1 (Waiting section): ``- [R008](file://<abs_inn_dir>/rooms/R008.md) `GitHubProjects` · `design` **<Title>** · [chat](conversation://<uuid>)``
     - Include a compact artifact badge (e.g. `` `📄 1` `` or `` `📄 2` ``) on line 1 only when `Artifacts` is not `-` (omit the full filename from the overview).
     - Show a short date (e.g. `· 12-20`) only when rooms span more than one `Updated` date.
     - Line 2 (indented, omit if empty): `  ↳ <open point>` — strip the leading `open:` / `waiting:` prefix because the section already indicates status.
