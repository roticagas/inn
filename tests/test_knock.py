from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import knock as knock_mod

CHECKIN_SCRIPT = SCRIPTS_DIR / "checkin.py"
CHECKOUT_SCRIPT = SCRIPTS_DIR / "checkout.py"
KNOCK_SCRIPT = SCRIPTS_DIR / "knock.py"


def run_script(script: Path, *args: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, json.loads(proc.stdout)


def seed_lobby_with_dates(inn_dir: Path, rows: list[tuple[str, str, str, str, str, str, str]]) -> None:
    """Create LOBBY.md rows directly so Updated dates can be controlled precisely.

    Each tuple: (room_id, project, kind, title, status_open_point, updated, conv_id)
    """
    (inn_dir / "rooms").mkdir(parents=True, exist_ok=True)
    lines = [
        "# inn Lobby",
        "",
        "| ID | Project | Kind | Title | Status / Open Point | Artifacts | Updated | Room |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for rid, proj, kind, title, status_open, updated, conv_id in rows:
        lines.append(
            f"| {rid} | {proj} | {kind} | {title} | {status_open} | - | {updated} | [open](conversation://{conv_id}) |"
        )
    (inn_dir / "LOBBY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestKnock(unittest.TestCase):
    def test_empty_lobby(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            code, res = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir))
            self.assertEqual(code, 0)
            self.assertEqual(res["status"], "empty")
            self.assertEqual(res["reason"], "lobby_empty")
            self.assertFalse((inn_dir / ".knock.json").exists())

    def test_compute_weight_favors_older_and_never_knocked(self) -> None:
        fresh_knocked = knock_mod.compute_weight(0, "2026-12-27")
        fresh_never = knock_mod.compute_weight(0, None)
        old_knocked = knock_mod.compute_weight(10, "2026-12-10")
        old_never = knock_mod.compute_weight(10, None)
        self.assertGreater(fresh_never, fresh_knocked)
        self.assertGreater(old_knocked, fresh_never)
        self.assertGreater(old_never, old_knocked)

    def test_knock_extracts_sections_and_never_edits_room_or_lobby(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            code_in, _ = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", "aaaaaaaa-1111-1111-1111-111111111111",
                "--project", "dotc",
                "--kind", "design",
                "--title", "ADR path decision",
                "--status", "waiting",
                "--open-point", "Choose docs/adr/ vs .dotc/decisions/",
                "--summary", "Compare two locations for ADR notes.",
                "--decided", "Keep markdown frontmatter minimal",
                "--rejected", "Storing ADRs in GitHub Issues",
            )
            self.assertEqual(code_in, 0)

            lobby_before = (inn_dir / "LOBBY.md").read_text(encoding="utf-8")
            room_before = (inn_dir / "rooms" / "R001.md").read_text(encoding="utf-8")

            code, res = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--seed", "7")
            self.assertEqual(code, 0)
            self.assertEqual(res["status"], "knocked")
            self.assertEqual(res["id"], "R001")
            self.assertEqual(res["room_status"], "waiting")
            self.assertEqual(res["open_point"], "Choose docs/adr/ vs .dotc/decisions/")
            self.assertEqual(res["summary"], "Compare two locations for ADR notes.")
            self.assertEqual(res["decided"], ["Keep markdown frontmatter minimal"])
            self.assertEqual(res["rejected"], ["Storing ADRs in GitHub Issues"])
            self.assertEqual(res["open_questions"], ["Choose docs/adr/ vs .dotc/decisions/"])
            self.assertEqual(res["artifacts"], [])
            self.assertEqual(res["knock_count"], 1)
            self.assertEqual(len(res["recent_log"]), 1)

            # Room and LOBBY must be untouched; only .knock.json is written.
            self.assertEqual((inn_dir / "LOBBY.md").read_text(encoding="utf-8"), lobby_before)
            self.assertEqual((inn_dir / "rooms" / "R001.md").read_text(encoding="utf-8"), room_before)
            state = json.loads((inn_dir / ".knock.json").read_text(encoding="utf-8"))
            self.assertEqual(state["rooms"]["R001"]["knock_count"], 1)

    def test_cooldown_rotates_rooms_and_falls_back_when_all_recent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            today = datetime.now(timezone.utc).astimezone().date()
            seed_lobby_with_dates(
                inn_dir,
                [
                    ("R001", "p1", "idea", "One", "open: Q1", (today - timedelta(days=5)).isoformat(), "aaaaaaaa-1111-1111-1111-111111111111"),
                    ("R002", "p1", "design", "Two", "open: Q2", (today - timedelta(days=5)).isoformat(), "bbbbbbbb-2222-2222-2222-222222222222"),
                ],
            )
            # First knock picks one; second knock must pick the other due to cooldown.
            code1, res1 = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--cooldown-days", "3", "--seed", "1")
            code2, res2 = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--cooldown-days", "3", "--seed", "1")
            self.assertEqual(code1, 0)
            self.assertEqual(code2, 0)
            self.assertNotEqual(res1["id"], res2["id"])
            self.assertFalse(res1["cooldown_fallback"])
            self.assertFalse(res2["cooldown_fallback"])

            # Third knock triggers cooldown fallback because both were knocked today.
            code3, res3 = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--cooldown-days", "3", "--seed", "1")
            self.assertEqual(code3, 0)
            self.assertTrue(res3["cooldown_fallback"])
            self.assertEqual(res3["knock_count"], 2)

    def test_snooze_unsnooze_all_snoozed_and_explicit_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            today = datetime.now(timezone.utc).astimezone().date()
            seed_lobby_with_dates(
                inn_dir,
                [
                    ("R001", "p1", "idea", "One", "open: Q1", today.isoformat(), "aaaaaaaa-1111-1111-1111-111111111111"),
                    ("R002", "p2", "doing", "Two", "open: Q2", today.isoformat(), "bbbbbbbb-2222-2222-2222-222222222222"),
                ],
            )

            # Snooze R001 using Thai room ID format.
            cs1, rs1 = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--snooze", "ห้อง 001", "--days", "7")
            self.assertEqual(cs1, 0)
            self.assertEqual(rs1["status"], "snoozed")
            self.assertEqual(rs1["snooze_until"], (today + timedelta(days=7)).isoformat())

            # Normal knock must skip snoozed R001 and pick R002.
            ck, rk = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--seed", "42")
            self.assertEqual(ck, 0)
            self.assertEqual(rk["id"], "R002")
            self.assertEqual(rk["snoozed_count"], 1)

            # Snooze R002 for 3 days -> all_snoozed reports earliest next_available.
            run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--snooze", "R002", "--days", "3")
            ca, ra = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir))
            self.assertEqual(ca, 0)
            self.assertEqual(ra["status"], "all_snoozed")
            self.assertEqual(ra["next_available"], (today + timedelta(days=3)).isoformat())

            # Explicit --room overrides and clears snooze.
            co, ro = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--room", "r001")
            self.assertEqual(co, 0)
            self.assertEqual(ro["id"], "R001")
            state = json.loads((inn_dir / ".knock.json").read_text(encoding="utf-8"))
            self.assertNotIn("snooze_until", state["rooms"]["R001"])

            # --days 0 clears snooze on R002.
            cu, ru = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--snooze", "002", "--days", "0")
            self.assertEqual(cu, 0)
            self.assertEqual(ru["status"], "unsnoozed")
            self.assertIsNone(ru["snooze_until"])

    def test_filters_and_min_days(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            today = datetime.now(timezone.utc).astimezone().date()
            seed_lobby_with_dates(
                inn_dir,
                [
                    ("R001", "AlphaProj", "idea", "New idea", "open: Q1", today.isoformat(), "aaaaaaaa-1111-1111-1111-111111111111"),
                    ("R002", "AlphaProj", "design", "Old design", "open: Q2", (today - timedelta(days=10)).isoformat(), "bbbbbbbb-2222-2222-2222-222222222222"),
                    ("R003", "BetaProj", "design", "Old beta", "open: Q3", (today - timedelta(days=12)).isoformat(), "cccccccc-3333-3333-3333-333333333333"),
                ],
            )
            code, res = run_script(
                KNOCK_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--project", "alpha",
                "--kind", "design",
                "--min-days", "7",
            )
            self.assertEqual(code, 0)
            self.assertEqual(res["id"], "R002")

            code_none, res_none = run_script(
                KNOCK_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--project", "missing",
            )
            self.assertEqual(code_none, 0)
            self.assertEqual(res_none["status"], "empty")
            self.assertEqual(res_none["reason"], "no_matching_rooms")

    def test_dry_run_and_corrupt_state_and_pruning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", "aaaaaaaa-1111-1111-1111-111111111111",
                "--project", "p1",
                "--kind", "idea",
                "--title", "Active room",
            )
            run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", "bbbbbbbb-2222-2222-2222-222222222222",
                "--project", "p1",
                "--kind", "idea",
                "--title", "Soon closed",
            )

            # Dry run does not create .knock.json.
            cd, rd = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--dry-run")
            self.assertEqual(cd, 0)
            self.assertEqual(rd["status"], "dry_run")
            self.assertFalse((inn_dir / ".knock.json").exists())

            # Corrupt state warns and recovers cleanly.
            (inn_dir / ".knock.json").write_text("{not valid json", encoding="utf-8")
            cc, rc = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--room", "R001")
            self.assertEqual(cc, 0)
            self.assertTrue(any("unreadable" in w.lower() for w in rc["warnings"]))

            # Record R002, check it out, then knock R001 -> stale R002 state is pruned.
            run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--room", "R002")
            run_script(
                CHECKOUT_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--room", "R002",
                "--outcome", "Done",
            )
            run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--room", "R001")
            state = json.loads((inn_dir / ".knock.json").read_text(encoding="utf-8"))
            self.assertIn("R001", state["rooms"])
            self.assertNotIn("R002", state["rooms"])

    def test_load_state_ignores_invalid_dates_and_bool_knock_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / ".knock.json"
            state_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rooms": {
                            "R001": {
                                "last_knocked": "not-a-date",
                                "snooze_until": "2026-99-99",
                                "knock_count": True,
                            },
                            "R002": {
                                "last_knocked": "2026-12-26",
                                "knock_count": 3,
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            loaded, warnings = knock_mod.load_state(state_path)
            self.assertEqual(warnings, [])
            self.assertNotIn("R001", loaded)
            self.assertEqual(loaded["R002"], {"last_knocked": "2026-12-26", "knock_count": 3})

    def test_validation_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            c1, r1 = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--snooze", "R001", "--days", "-1")
            self.assertEqual(c1, 2)
            self.assertEqual(r1["status"], "error")

            c2, r2 = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--room", "R001", "--snooze", "R002")
            self.assertEqual(c2, 2)
            self.assertEqual(r2["status"], "error")

            c3, r3 = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--room", "bad")
            self.assertEqual(c3, 2)
            self.assertEqual(r3["status"], "error")

            c4, r4 = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--room", "R999")
            self.assertEqual(c4, 1)
            self.assertEqual(r4["status"], "not_found")

    def test_knock_reads_conversation_metrics_from_room_frontmatter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inn_dir = root / "inn"
            brain_dir = root / "brain"
            conv_id = "abababab-1111-2222-3333-444444444444"
            logs_dir = brain_dir / conv_id / ".system_generated" / "logs"
            logs_dir.mkdir(parents=True)
            (logs_dir / "transcript.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "USER_INPUT", "created_at": "2026-12-10T12:00:00Z", "content": "hi"}),
                        json.dumps({"type": "PLANNER_RESPONSE", "created_at": "2026-12-10T12:00:05Z", "input_tokens": 5000, "cache_read_tokens": 10000, "output_tokens": 200}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            code_in, _ = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--brain-dir", str(brain_dir),
                "--conversation-id", conv_id,
                "--project", "inn",
                "--kind", "idea",
                "--title", "Old chat room",
                "--no-prefix-title",
            )
            self.assertEqual(code_in, 0)
            room_before = (inn_dir / "rooms" / "R001.md").read_text(encoding="utf-8")

            code, res = run_script(KNOCK_SCRIPT, "--inn-dir", str(inn_dir), "--room", "R001")
            self.assertEqual(code, 0)
            self.assertEqual(res["conversation_created"], "2026-12-10")
            self.assertIsNotNone(res["conversation_age_days"])
            self.assertEqual(res["conversation_turns"], 1)
            self.assertEqual(res["conversation_active_days"], 1)
            self.assertEqual(res["conversation_context_tokens"], 15000)
            self.assertEqual((inn_dir / "rooms" / "R001.md").read_text(encoding="utf-8"), room_before)


if __name__ == "__main__":
    unittest.main()
