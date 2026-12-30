---
name: inn-knock
description: >-
  Gently knock on one active checked-in room in ~/.inn/LOBBY.md (or $INN_DIR)
  using scripts/knock.py (weighted toward long-stay/quiet rooms) and present a
  compact teaser with quick options (decide, tiny next step, snooze, or check out).
  Tracks cooldown and snooze state separately in $INN_DIR/.knock.json without
  auto-editing room notes. Use only when the user invokes /inn-knock.
disable-model-invocation: true
---

# inn-knock

Knock on **one** active checked-in room in `<INN_DIR>/LOBBY.md` (default: `~/.inn/`) to spark curiosity and keep momentum without turning into a guilty backlog list.

## Rules

- **Explicit only:** Run only when invoked by the user (or a Scheduled Automation running `/inn-knock`). Never knock automatically during normal chats.
- **One room, short message:** Keep the knock crisp (~8–10 lines max). Do **not** dump the full lobby list or list every open task.
- **State isolation:** `scripts/knock.py` writes only cooldown/snooze metadata to `<INN_DIR>/.knock.json`. Never modify `rooms/R###.md`, `LOBBY.md`, or `ARCHIVE.md` unless the user explicitly confirms an update or checkout.
- **Security:** Never copy secrets, API keys, tokens, or passwords into `$INN_DIR`.

## Fast Path (One Tool Call)

Run [knock.py](../../scripts/knock.py) **once on your first turn** (requires sibling `inn_common.py` in `scripts/`). Do **not** read `LOBBY.md` or `rooms/` beforehand — the script returns all needed context in one JSON payload.

```bash
python3 '<path-to-knock.py>'
```

Optional flags (pass only when the user asks):
- `--room '<ID>'` to knock a specific room (accepts `R001`, `r001`, `001`, or `ห้อง 001`; bypasses cooldown/snooze)
- `--project '<name>'` to filter by project (case-insensitive substring)
- `--kind '<idea|design|investigate|runbook|doing>'` to filter by kind
- `--min-days <N>` to knock only rooms updated at least `N` days ago
- `--cooldown-days <N>` to adjust repeat cooldown (default: `3`)
- `--snooze '<ID>' --days <N>` to pause knocking on a room (`--days 7` default; `--days 0` clears snooze)
- `--dry-run` (alias `--no-record`) to preview without updating `.knock.json`

If the sandbox blocks writing `.knock.json` inside `~/.inn/`, retry outside the sandbox (or use `--no-record` if read-only is preferred).

## Handling the Response

- `status: "empty"`:
  - `reason: "lobby_empty"` → say the lobby is empty and mention `/inn-checkin`.
  - `reason: "no_matching_rooms"` → say no active room matched the filter.
- `status: "all_snoozed"`: say all matching rooms are resting right now and mention `next_available` (plus `--room <ID>` if they want to knock anyway).
- `status: "snoozed"` / `status: "unsnoozed"`: confirm the room ID, title, and `snooze_until` date (or that snooze was cleared).
- `status: "not_found"`: report no matching active room was found and suggest `/inn-lobby`.
- `status: "error"`: report the error clearly.
- `status: "knocked"` (or `status: "dry_run"`): craft a short, inviting knock message (~8–10 lines) in the user's language:
  1. **Header:** `🚪` + clickable room link `[<ID>](file://<room_file>)` + `project` · `kind` + stay duration (`days_since_updated` days; also mention `conversation_age_days` / `conversation_turns` / `conversation_context_tokens` briefly when present and helpful) + clickable `[chat](conversation://<uuid>)`.
  2. **Teaser (1–2 lines):** distill `title` and `summary` (mention a `rejected` dead end or `decided` point only if it makes the prompt sharper).
  3. **One crisp prompt:**
     - If `open_point` / `open_questions` looks like a choice → frame it as a quick **`A` vs `B`** decision duel.
     - Otherwise → propose **one tiny 15-minute next step**.
  4. **Quick reply options (1 line):** invite a short reply such as deciding (`A` / `B`), doing the step, **`snooze 7 วัน`** (พักต่อ), or **`checkout`** (ปิดห้อง).
  5. If `cooldown_fallback` is true, briefly note that every matching room was knocked recently so this picked the least recently knocked one.

## Follow-Up After User Replies

- If the user says **snooze / พักต่อ** (e.g. `snooze 7 วัน`): run `knock.py --snooze '<ID>' --days <N>` and confirm `snooze_until`.
- If the user says **checkout / ปิดห้อง**: follow `/inn-checkout` (`scripts/checkout.py --room '<ID>' --outcome '<outcome>'`).
- If the user makes a decision (`A` / `B`) or asks to update the room notes: only update `rooms/<ID>.md` and `LOBBY.md` after confirming what to record.
