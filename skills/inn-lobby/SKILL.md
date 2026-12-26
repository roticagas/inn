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
4. Present the matching rooms in a clean Markdown table, keeping clickable `conversation://` links intact and linking each room ID to its note file (`[R001](file://<abs_inn_dir>/rooms/R001.md)`). Show total count (and note the filter if applied).
