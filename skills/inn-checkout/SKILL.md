---
name: inn-checkout
description: >-
  Close and archive a checked-in inn room using scripts/checkout.py to record
  its final outcome, remove it from ~/.inn/LOBBY.md, append it to
  ~/.inn/ARCHIVE.md (or $INN_DIR), and archive the Antigravity conversation by
  default. Use only when the user invokes /inn-checkout or explicitly confirms
  checking out a specific room.
disable-model-invocation: true
---

# inn-checkout

Close an active room in the global `inn` registry (`~/.inn/`, overrideable via `$INN_DIR`), move it from `LOBBY.md` to `ARCHIVE.md`, and archive the linked Antigravity conversation by default when checking out another room (keeping its transcript intact; self-checkout of the active conversation returns `skipped_self` so this turn finishes cleanly; pass `--no-archive-conversation` to leave a remote chat unarchived).

## Rules

- **Explicit only:** Run only when invoked by the user or after the user explicitly confirms a checkout proposal from `/inn-maid`.
- **Keep history searchable:** Never delete `rooms/R###.md`. Update it with the final outcome and keep its row in `ARCHIVE.md` so the `R###` ID stays searchable and is never reused.
- **Security:** Never write secrets, API keys, tokens, or passwords into `$INN_DIR`.

## Steps

1. Identify the target and whether you already have the outcome:
   - Target: `--room '<ID>'` if the user gave a room ID (accepts `R001`, `r001`, `001`, or `ห้อง 001`), otherwise omit `--room` and pass `--conversation-id '<conversation_id>'` (or rely on `$ANTIGRAVITY_CONVERSATION_ID`).
   - **Fast path (1 call):** If the user already provided an outcome **or** you are checking out the **current** conversation, summarize a concise 1–2 line outcome immediately and jump to Step 3.

2. **Remote room without outcome** (closing a *different* room and no outcome was provided):
   - Fetch that room's context in parallel in one turn:
     - Run [maid.py](../../scripts/maid.py) with `--room '<ID>' --no-api` (gets `recent_messages`, `artifacts`, `unchecked_tasks`, `signals`, and `open_point`).
     - Read `<INN_DIR>/rooms/<ID>.md` (gets `Summary`, `Key Points & Decided`, and `Open Questions`).
   - Draft a concise 1–2 line `outcome` from that context.
   - **If** `unchecked_tasks > 0`, open questions look unresolved, or `recent_messages` does not clearly indicate completion → stop and show the draft `outcome` plus the pending item(s), asking the user to confirm or adjust before running `checkout.py`.
   - **Otherwise** (looks cleanly finished with no unchecked tasks) → proceed to Step 3 with the drafted `outcome`.

3. Run [checkout.py](../../scripts/checkout.py) once (requires sibling `inn_common.py` in `scripts/`):

   ```bash
   python3 '<path-to-checkout.py>' \
     --room '<ID>' \
     --outcome '<1-2 line outcome>'
   ```

   *(Omit `--room` and pass `--conversation-id '<conversation_id>'` when checking out the current conversation by ID. Use single quotes and escape any literal `'` as `'\''`. Optional flags: `--no-archive-conversation`, `--inn-dir '<path>'`, `--dry-run`, `--pretty`.)*

   If the sandbox blocks writing to `~/.inn/`, retry that single `checkout.py` command outside the sandbox.

   If `status: "checked_out"` succeeds **but** `conversation_archive_status: "failed"` (for example, because the sandbox blocked `ANTIGRAVITY_LS_ADDRESS`), do **not** re-run `checkout.py` (it will return `not_found`). Either call `ConversationService/UpdateConversation` directly outside the sandbox with the returned `conversation_id` (`{"conversationId": "<id>", "annotations": {"archived": true}}`) or report the warning to the user. If `conversation_archive_status` is `"skipped_self"`, do **not** call `UpdateConversation` manually—report the warning and let the user archive this chat manually or from another chat.

4. Handle the JSON response and confirm to the user:
   - `status: "checked_out"`: report the `<ID>`, recorded `outcome`, clickable `[<ID>.md](file://<room_file>)` and `[ARCHIVE.md](file://<archive_file>)` links, whether the Antigravity conversation was archived (`conversation_archived` / `conversation_archive_status`), and any `warnings`.
   - `status: "not_found"`: tell the user no active room matched and suggest `/inn-lobby`.
   - `status: "error"`: report the error clearly.
