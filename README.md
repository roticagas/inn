# inn

A local-first session and artifact registry across projects using an **Inn** metaphor.

Built for keeping track of *ongoing discussions, ideas, designs, investigations, and runbooks*—whether implementation has started or not—without pushing half-baked notes into GitHub Issues and without interfering with normal chats.

## Design Principles

- **Explicit and zero-interference:** No hooks and no always-on rules. Normal conversations never read or modify `~/.inn/` unless you invoke a command.
- **Checked-in rooms only:** `/inn-maid` audits only the rooms you intentionally checked in with `/inn-checkin`. It does not sweep unrelated chats.
- **Report-first housekeeping:** `/inn-maid` never silently updates notes or checks out rooms. It reports findings and asks before making any changes.
- **Global & portable:** Data lives outside any repo in `~/.inn/` (overrideable with `INN_DIR`), so rooms can be listed and archived across projects.
- **GitHub-safe IDs:** Sequential IDs use `R001`, `R002`, ... (never reused) so they never collide with GitHub issue numbers like `#195`.

## Commands

| Command | Role | Behavior |
| :--- | :--- | :--- |
| **`/inn-checkin`** | Check in current room | Runs `scripts/checkin.py` in one pass to assign the next `R###` ID, write `~/.inn/rooms/R###.md`, link session artifacts, append a row to `~/.inn/LOBBY.md`, and prefix the Antigravity conversation title with `[R###]` by default (pass `--no-prefix-title` to skip, or `--prefix-only` to retry prefixing an active room outside the sandbox; API failures warn without rolling back). Refuses to duplicate active rooms; if the conversation was previously checked out, mints a new ID and notes the prior archived room(s) without reopening them. |
| **`/inn-lobby`** | View active rooms | Fast, read-only lookup of `~/.inn/LOBBY.md` with optional filtering (e.g. `/inn-lobby etax2`) and clickable `conversation://` links. |
| **`/inn-maid`** | Housekeeping audit | Runs `scripts/maid.py` in one pass to inspect **checked-in rooms only** (artifact changes, remaining `- [ ]` tasks, staleness, and recent chat context). Pass `--new-since-checkin` explicitly to also list unarchived top-level conversations created on or after the latest check-in date. Reports findings and **asks before** updating any notes or checking out rooms that look finished. |
| **`/inn-knock`** | Knock on one room | Runs `scripts/knock.py` to pick **one** active room weighted toward long-stay/quiet rooms (tracking cooldown and snooze in `~/.inn/.knock.json`) and presents a short teaser with quick options: decide, 15-min next step, snooze, or check out. |
| **`/inn-checkout`** | Close & archive room | Runs `scripts/checkout.py` in one pass to record the final outcome in `~/.inn/rooms/R###.md`, append to `~/.inn/ARCHIVE.md`, remove only the matching row from `~/.inn/LOBBY.md` (with atomic writes and rollback), and archive the linked Antigravity conversation by default for remote rooms (skips self-checkout of the active conversation with `skipped_self` so the turn completes cleanly; pass `--no-archive-conversation` to keep a remote chat open; API failures warn without rolling back). For remote rooms without a provided outcome, reads `maid.py --room <ID> --no-api` + `rooms/<ID>.md` first and asks before closing if tasks/questions remain. |

## Data Layout

Default location: `~/.inn/` (override with the `INN_DIR` environment variable).

```text
~/.inn/
├── LOBBY.md       # Compact 1-row-per-room active index
├── ARCHIVE.md     # Checked-out history with final outcomes
├── .knock.json    # Optional cooldown & snooze state for /inn-knock
└── rooms/
    ├── R001.md
    └── R002.md
```

Each room file (`rooms/R###.md`) is discussion-first rather than tied to git branches or code handoffs:

- `Summary` — 2–3 lines on what the conversation is about
- `Key Points & Decided` — decisions reached with short rationale
- `Rejected Paths / Dead Ends` — ruled-out ideas so you don't retry them
- `Open Questions / Waiting On` — unresolved decisions or pending items
- `Artifacts` — links to `.md` artifacts in the conversation's brain directory
- `Outcome` — recorded at checkout
- `Log` — short dated entries

## Repository Structure

```text
inn/
├── plugin.json
├── README.md
├── scripts/
│   ├── inn_common.py
│   ├── checkin.py
│   ├── maid.py
│   ├── knock.py
│   └── checkout.py
└── skills/
    ├── inn-checkin/SKILL.md
    ├── inn-lobby/SKILL.md
    ├── inn-maid/SKILL.md
    ├── inn-knock/SKILL.md
    └── inn-checkout/SKILL.md
```

## Installation

### As an Antigravity Plugin (recommended)

Clone or symlink this repository into your global Antigravity plugins directory:

```bash
git clone https://github.com/roticagas/inn.git ~/.gemini/config/plugins/inn
```

The plugin exposes `/inn-checkin`, `/inn-lobby`, `/inn-maid`, `/inn-knock`, and `/inn-checkout` automatically on the next turn (with no hooks and no always-on rules).

### As Standalone Skills

Copy the `skills/inn-*` directories into your skills folder (for example `~/.gemini/config/skills/`). If you install `/inn-checkin`, `/inn-maid`, `/inn-knock`, or `/inn-checkout` standalone, also keep `scripts/inn_common.py` alongside `checkin.py` / `maid.py` / `knock.py` / `checkout.py` at the expected relative path (`../../scripts/` from `skills/inn-*/`) or point to them explicitly.

### Optional Configuration

- **`INN_DIR`**: Override the global data directory (default: `~/.inn`).
- **`INN_BRAIN_DIR`**: Override the Antigravity brain directory used by `scripts/checkin.py` and `scripts/maid.py` (default: `~/.gemini/antigravity/brain`).
- **Permissions**: Grant read/write access to `~/.inn/` once in your settings if you want to avoid repeated approval prompts.

## Using `/inn-maid` with Scheduled Automations

`/inn-maid` is designed to work either manually or on a schedule (for example, an end-of-day cron automation running `/inn-maid` with a fast model). Because `/inn-maid` is report-only until confirmed, scheduled runs safely summarize room status and ask which rooms to update or check out without ever modifying files on their own.

## Security

Never store secrets, API keys, passwords, or tokens inside `~/.inn/`.
