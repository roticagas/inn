---
name: inn-maid
description: >-
  Housekeeping audit for checked-in inn rooms ONLY. Runs scripts/maid.py to
  inspect artifact updates, unchecked tasks, staleness, and recent chat context
  for rooms listed in ~/.inn/LOBBY.md (or $INN_DIR/LOBBY.md). Report-only until
  the user explicitly confirms updates or checkouts.
disable-model-invocation: true
---

# inn-maid

Audit **only** the rooms already checked in to `<INN_DIR>/LOBBY.md` (default: `~/.inn/LOBBY.md`). Works both manually and when triggered by a Scheduled Automation.

## Strict Rules

- **Checked-in rooms ONLY (by default):** Never scan, list, or suggest checking in unrelated/unchecked-in conversations unless the user explicitly asks to spot new conversations since the latest check-in date (in which case pass `--new-since-checkin`).
- **Report-first — NEVER auto-edit or auto-checkout:** Do **not** modify any `rooms/R###.md`, `LOBBY.md`, or `ARCHIVE.md` file during the audit pass.
- **Always ask before checking out:** If a room looks finished, archived, or stale, explicitly ask the user whether to check it out. Never check out a room on your own.
- **Security:** Never copy secrets, API keys, tokens, or credentials into room notes when applying approved updates.

## Steps

1. Run the single-shot scanner script [maid.py](../../scripts/maid.py) (requires sibling `inn_common.py` in `scripts/`):
   ```bash
   python3 <path-to-maid.py>
   ```
   Optional flags:
   - `--project <name>` if the user asked to audit one project
   - `--room <ID>` if the user asked to audit one room (accepts `R001`, `r001`, `001`)
   - `--stale-days <N>` to adjust the staleness threshold (default: `7`)
   - `--new-since-checkin` **only when explicitly requested** to also list unarchived top-level conversations created on or after the latest check-in date (local date, compared against `rooms/R###.md` `created`, falling back to `LOBBY.md` `Updated` / `ARCHIVE.md` `Checked Out`)
   - `--sync-metrics` **only when explicitly requested** to backfill/update only `conversation_*` frontmatter metrics (`conversation_created`, `conversation_turns`, `conversation_active_days`, `conversation_context_tokens`) in active `rooms/R###.md` files without touching `updated`, `last_synced`, body sections, or `LOBBY.md` (pair with `--dry-run` to preview)
   - `--no-api` if the local `ConversationService` is unavailable

   If the sandbox blocks the local `ConversationService` call, rerun with `--no-api` (the script still inspects `LOBBY.md`, `rooms/*.md`, artifacts, and local transcripts if accessible) or mention the warning in the report.

2. If `active_count` is `0` and `unchecked_count` is absent or `0`, report that the lobby has no checked-in rooms (mentioning any warnings) and stop.

3. Review the JSON output for each room using:
   - `signals`: `new_artifacts`, `modified_artifacts`, `chat_activity_after_note`, `all_artifact_tasks_checked`, `conversation_archived`, `stale`
   - `unchecked_tasks` / `checked_tasks`
   - `new_artifacts` / `modified_artifacts` / `artifacts`
   - `chat.days_idle`, `chat.age_days`, `chat.created_date`, `chat.turns`, `chat.active_days`, `chat.context_tokens`, `chat.archived`, `days_since_updated`
   - `recent_messages` (to judge whether the discussion sounds wrapped up vs still open)
   - `warnings` (for example permission errors reading a room's brain directory)

4. Present a concise housekeeping report grouped by recommended action:
   - **Looks ready to check out** — rooms whose `recent_messages`, `all_artifact_tasks_checked`, or `conversation_archived` indicate the topic is done. Include a brief reason and clickable `conversation://` link.
   - **Has new activity / needs note refresh** — rooms with `new_artifacts`, `modified_artifacts`, or `chat_activity_after_note`. Summarize what changed.
   - **Stale / quiet** — rooms idle for `>= stale_days` without clear completion.
   - **Still open / no changes** — brief one-line summary or compact table.
   - **New unchecked-in conversations** (only when `--new-since-checkin` was passed) — list `unchecked_conversations` created on or after `latest_checkin_date` with clickable `conversation://` links, `create_date`, and inferred `project` (or `project_id`). Note any item with `is_current: true`.
   - **Warnings** (only if any) — any unreadable brain directories or missing room files.

5. **Stop and ask the user** before modifying anything:
   - For each room that looks finished, ask: *"Do you want me to check out `R###` (and with what final outcome)?"*
   - For rooms with new activity/artifacts, ask: *"Do you want me to refresh the notes in `rooms/R###.md` and `LOBBY.md`?"*
   - For new unchecked-in conversations (when `--new-since-checkin` was passed), ask: *"Do you want to check in any of these conversations with `/inn-checkin`?"*

6. **Only after explicit user confirmation:**
   - For approved note refreshes: update only the confirmed `rooms/R###.md` files (sections, `Artifacts`, `conversation_created`, `conversation_turns`, `conversation_active_days`, `conversation_context_tokens`, `updated`, `last_synced` in ISO 8601 UTC, `## Log`) and their corresponding rows in `LOBBY.md`.
   - For approved checkouts: follow the `/inn-checkout` procedure (record `Outcome`, update frontmatter to `status: checked-out` + `checked_out: YYYY-MM-DD`, remove from `LOBBY.md`, append to `ARCHIVE.md`).
