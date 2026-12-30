from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from inn_common import (
    CONV_LINK_RE,
    MD_FILE_LINK_RE,
    days_ago,
    format_prefixed_title,
    is_artifact_md,
    normalize_room_id,
    parse_frontmatter,
    parse_nonneg_int,
    remove_lobby_row,
    split_md_row,
    summarize_transcript_lines,
    update_room_checkout,
    update_room_conversation_metrics,
    yaml_scalar,
)


class TestInnCommon(unittest.TestCase):
    def test_normalize_room_id_variants(self) -> None:
        self.assertEqual(normalize_room_id("R001"), "R001")
        self.assertEqual(normalize_room_id("r7"), "R007")
        self.assertEqual(normalize_room_id("42"), "R042")
        self.assertEqual(normalize_room_id("ห้อง 12"), "R012")
        self.assertEqual(normalize_room_id("R1234"), "R1234")
        self.assertIsNone(normalize_room_id("abc"))

    def test_split_md_row_unescapes_pipe(self) -> None:
        cells = split_md_row(r"| R001 | proj | design | A \| B | open |")
        self.assertEqual(cells, ["R001", "proj", "design", "A | B", "open"])

    def test_conv_link_case_insensitive(self) -> None:
        match = CONV_LINK_RE.search("[open](CONVERSATION://ABCDEF-1234)")
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), "ABCDEF-1234")

    def test_md_file_link_handles_parentheses(self) -> None:
        line = "- [note(v2).md](file:///tmp/note(v2).md) — summary"
        self.assertEqual(MD_FILE_LINK_RE.findall(line), ["note(v2).md"])

    def test_is_artifact_md_precision(self) -> None:
        self.assertTrue(is_artifact_md("plan.md"))
        self.assertTrue(is_artifact_md("bug.resolved-notes.md"))
        self.assertFalse(is_artifact_md(".hidden.md"))
        self.assertFalse(is_artifact_md("plan.md.resolved"))
        self.assertFalse(is_artifact_md("plan.md.resolved.0"))
        self.assertFalse(is_artifact_md("plan.resolved.md"))
        self.assertFalse(is_artifact_md("plan.resolved.2.md"))
        self.assertFalse(is_artifact_md("plan.md.metadata.json"))

    def test_yaml_scalar_quotes_specials_and_reserved(self) -> None:
        self.assertEqual(yaml_scalar("true"), '"true"')
        self.assertEqual(yaml_scalar("null"), '"null"')
        self.assertEqual(yaml_scalar(r"path\to\file"), r'"path\\to\\file"')
        self.assertEqual(yaml_scalar("- dash item"), '"- dash item"')
        self.assertEqual(yaml_scalar("plain title"), "plain title")

    def test_parse_frontmatter_crlf_and_issue_hash(self) -> None:
        raw = (
            "---\r\n"
            "id: R001\r\n"
            "title: Fix #195 # inline note\r\n"
            'project: "my:proj"\r\n'
            "---\r\n"
            "# Body\r\n"
        )
        meta, body = parse_frontmatter(raw)
        self.assertEqual(meta["id"], "R001")
        self.assertEqual(meta["title"], "Fix #195")
        self.assertEqual(meta["project"], "my:proj")
        self.assertEqual(body, "# Body\n")

    def test_days_ago_uses_local_timezone_for_date_only(self) -> None:
        bangkok = timezone(timedelta(hours=7))
        # 2026-12-26 20:00Z == 2026-12-27 03:00+07
        now_utc = datetime(2026, 12, 26, 20, 0, tzinfo=timezone.utc)
        self.assertEqual(days_ago("2026-12-27", now_utc, tz=bangkok), 0)
        self.assertEqual(days_ago("2026-12-26", now_utc, tz=bangkok), 1)
        # Negative offset check: 2026-12-27 02:00Z == 2026-12-26 21:00-05
        est = timezone(timedelta(hours=-5))
        now_est_utc = datetime(2026, 12, 27, 2, 0, tzinfo=timezone.utc)
        self.assertEqual(days_ago("2026-12-26", now_est_utc, tz=est), 0)
        self.assertEqual(days_ago("2026-12-25", now_est_utc, tz=est), 1)

    def test_update_room_checkout_inserts_outcome_and_log(self) -> None:
        original = (
            "---\r\n"
            "id: R001\r\n"
            "status: open\r\n"
            "updated: 2026-12-20\r\n"
            "---\r\n\r\n"
            "# R001: Demo\r\n\r\n"
            "## Summary\r\n"
            "Hello.\r\n\r\n"
            "## Log\r\n"
            "- 2026-12-20: Checked in.\r\n"
        )
        updated = update_room_checkout(original, outcome="Merged PR #12", today="2026-12-27")
        self.assertIn("status: checked-out", updated)
        self.assertIn("checked_out: 2026-12-27", updated)
        self.assertIn("updated: 2026-12-27", updated)
        self.assertLess(updated.index("## Outcome"), updated.index("## Log"))
        self.assertIn("- 2026-12-27: Checked out — Merged PR #12.", updated)

    def test_remove_lobby_row_preserves_other_lines(self) -> None:
        lobby = (
            "# inn Lobby\n\n"
            "| ID | Project | Kind | Title | Status / Open Point | Artifacts | Updated | Room |\n"
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |\n"
            "| R001 | p1 | idea | First | open | - | 2026-12-20 | [open](conversation://aaa) |\n"
            "| R002 | p2 | design | Second  | waiting: x | - | 2026-12-21 | [open](conversation://bbb) |\n"
        )
        out, removed = remove_lobby_row(lobby, "r1")
        self.assertTrue(removed)
        self.assertNotIn("R001", out)
        self.assertIn(
            "| R002 | p2 | design | Second  | waiting: x | - | 2026-12-21 | [open](conversation://bbb) |\n",
            out,
        )

    def test_format_prefixed_title(self) -> None:
        self.assertEqual(
            format_prefixed_title("R001", "Auth refactor", "Fallback"),
            "[R001] Auth refactor",
        )
        self.assertEqual(
            format_prefixed_title("R002", "[R001] Auth refactor", "Fallback"),
            "[R002] Auth refactor",
        )
        self.assertEqual(
            format_prefixed_title("R003", "[r001] [R002] Auth refactor", "Fallback"),
            "[R003] Auth refactor",
        )
        self.assertEqual(
            format_prefixed_title("R004", "", "Fallback title"),
            "[R004] Fallback title",
        )
        self.assertEqual(
            format_prefixed_title("R005", "[R001]", "Fallback title"),
            "[R005] Fallback title",
        )
        self.assertEqual(
            format_prefixed_title("R006", "", ""),
            "[R006]",
        )

    def test_parse_nonneg_int(self) -> None:
        self.assertEqual(parse_nonneg_int(0), 0)
        self.assertEqual(parse_nonneg_int(42), 42)
        self.assertEqual(parse_nonneg_int(" 128 "), 128)
        self.assertIsNone(parse_nonneg_int(-1))
        self.assertIsNone(parse_nonneg_int(True))
        self.assertIsNone(parse_nonneg_int("abc"))
        self.assertIsNone(parse_nonneg_int("²"))
        self.assertIsNone(parse_nonneg_int(None))

    def test_summarize_transcript_lines(self) -> None:
        bkk = timezone(timedelta(hours=7))
        lines = [
            b"not-json\n",
            # 2026-12-15 01:00+07 -> local date 2026-12-15
            b'{"type":"USER_INPUT","created_at":"2026-12-14T18:00:00Z","content":"hi"}\n',
            b'{"type":"PLANNER_RESPONSE","created_at":"2026-12-14T18:00:05Z","input_tokens":1000,"cache_read_tokens":0,"output_tokens":120}\n',
            # 2026-12-15 23:00+07 -> same local date 2026-12-15
            b'{"type":"USER_INPUT","created_at":"2026-12-15T16:00:00Z","content":"more"}\n',
            # 2026-12-20 10:00+07 -> second distinct local date 2026-12-20
            b'{"type":"USER_INPUT","created_at":"2026-12-20T03:00:00Z","content":"later"}\n',
            b'{"type":"PLANNER_RESPONSE","created_at":"2026-12-20T03:00:10Z","input_tokens":5000,"cache_read_tokens":45000,"output_tokens":380}\n',
        ]
        stats = summarize_transcript_lines(lines, tz=bkk)
        self.assertTrue(stats["has_data"])
        self.assertEqual(stats["first_at"], "2026-12-14T18:00:00Z")
        self.assertEqual(stats["last_at"], "2026-12-20T03:00:10Z")
        self.assertEqual(stats["turns"], 3)
        self.assertEqual(stats["active_days"], 2)
        self.assertEqual(stats["context_tokens"], 50000)
        self.assertEqual(stats["output_tokens"], 500)

        empty = summarize_transcript_lines([], tz=bkk)
        self.assertFalse(empty["has_data"])
        self.assertEqual(empty["first_at"], "")
        self.assertIsNone(empty["turns"])
        self.assertIsNone(empty["context_tokens"])

    def test_update_room_conversation_metrics_inserts_updates_and_preserves_other_fields(self) -> None:
        legacy = (
            "---\n"
            "id: R001\n"
            "conversation_id: aaa\n"
            "conversation_link: conversation://aaa\n"
            "created: 2026-12-20\n"
            "updated: 2026-12-20\n"
            "last_synced: 2026-12-20T00:00:00Z\n"
            "---\n\n"
            "# R001: Legacy\n"
        )
        updated, changed = update_room_conversation_metrics(
            legacy,
            {
                "conversation_created": "2026-12-10",
                "conversation_turns": "5",
                "conversation_active_days": "2",
                "conversation_context_tokens": "12000",
                "updated": "2099-01-01",  # ignored
            },
        )
        self.assertTrue(changed)
        self.assertIn("conversation_link: conversation://aaa\nconversation_created: 2026-12-10\n", updated)
        self.assertIn("conversation_turns: 5\n", updated)
        self.assertIn("conversation_active_days: 2\n", updated)
        self.assertIn("conversation_context_tokens: 12000\n", updated)
        self.assertIn("updated: 2026-12-20\n", updated)
        self.assertIn("last_synced: 2026-12-20T00:00:00Z\n", updated)
        self.assertNotIn("2099-01-01", updated)

        # Idempotent when values already match.
        same, changed_again = update_room_conversation_metrics(
            updated,
            {
                "conversation_created": "2026-12-10",
                "conversation_turns": "5",
                "conversation_active_days": "2",
                "conversation_context_tokens": "12000",
            },
        )
        self.assertFalse(changed_again)
        self.assertEqual(same, updated)


if __name__ == "__main__":
    unittest.main()
