from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import maid as maid_mod

CHECKIN_SCRIPT = SCRIPTS_DIR / "checkin.py"
MAID_SCRIPT = SCRIPTS_DIR / "maid.py"


class _FakeResp:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class TestMaid(unittest.TestCase):
    def test_maid_ignores_fenced_tasks_and_tracks_paren_artifact_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inn_dir = root / "inn"
            brain_dir = root / "brain"
            conv_id = "dddddddd-4444-4444-4444-444444444444"
            art_dir = brain_dir / conv_id
            art_dir.mkdir(parents=True)
            (art_dir / "note(v2).md").write_text(
                "# Plan\n\n- [x] Done\n\n```md\n- [ ] Example inside fence\n```\n",
                encoding="utf-8",
            )
            (art_dir / "bug.resolved-notes.md").write_text("# Keep me\n", encoding="utf-8")

            subprocess.run(
                [
                    sys.executable, str(CHECKIN_SCRIPT),
                    "--inn-dir", str(inn_dir),
                    "--brain-dir", str(brain_dir),
                    "--conversation-id", conv_id,
                    "--project", "inn",
                    "--kind", "investigate",
                    "--title", "Scanner check",
                ],
                capture_output=True,
                text=True,
                check=True,
            )

            proc = subprocess.run(
                [
                    sys.executable, str(MAID_SCRIPT),
                    "--inn-dir", str(inn_dir),
                    "--brain-dir", str(brain_dir),
                    "--room", "001",
                    "--no-api",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            report = json.loads(proc.stdout)
            self.assertEqual(report["active_count"], 1)
            room = report["rooms"][0]
            self.assertEqual(room["new_artifacts"], [])
            self.assertEqual(room["unchecked_tasks"], 0)
            self.assertEqual(room["checked_tasks"], 1)
            self.assertIn("all_artifact_tasks_checked", room["signals"])

    def test_maid_warns_when_api_pagination_truncated(self) -> None:
        env = {
            "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
            "ANTIGRAVITY_CSRF_TOKEN": "tok",
        }
        fake_page = {"conversations": [], "nextPageToken": "more"}
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
            maid_mod.urllib.request, "urlopen", return_value=_FakeResp(fake_page)
        ):
            _, warning = maid_mod.fetch_conversations_map()
        self.assertIsNotNone(warning)
        self.assertIn("truncated", warning)

    def test_maid_default_omits_unchecked_conversations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inn_dir = root / "inn"
            brain_dir = root / "brain"
            conv_id = "11111111-1111-1111-1111-111111111111"
            subprocess.run(
                [
                    sys.executable, str(CHECKIN_SCRIPT),
                    "--inn-dir", str(inn_dir),
                    "--brain-dir", str(brain_dir),
                    "--conversation-id", conv_id,
                    "--project", "inn",
                    "--kind", "design",
                    "--title", "Checked-in room",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            proc = subprocess.run(
                [
                    sys.executable, str(MAID_SCRIPT),
                    "--inn-dir", str(inn_dir),
                    "--brain-dir", str(brain_dir),
                    "--no-api",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            report = json.loads(proc.stdout)
            self.assertNotIn("unchecked_conversations", report)
            self.assertNotIn("latest_checkin_date", report)

    def test_maid_new_since_checkin_with_no_api_warns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inn_dir = root / "inn"
            brain_dir = root / "brain"
            inn_dir.mkdir(parents=True)
            (inn_dir / "LOBBY.md").write_text(
                "# inn Lobby\n\n"
                "| ID | Project | Kind | Title | Status / Open Point | Artifacts | Updated | Room |\n"
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable, str(MAID_SCRIPT),
                    "--inn-dir", str(inn_dir),
                    "--brain-dir", str(brain_dir),
                    "--new-since-checkin",
                    "--no-api",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            report = json.loads(proc.stdout)
            self.assertEqual(report["unchecked_count"], 0)
            self.assertEqual(report["unchecked_conversations"], [])
            self.assertTrue(any("--new-since-checkin" in w for w in report["warnings"]))

    def test_find_new_unchecked_conversations_filters_by_local_date_and_registry(self) -> None:
        bkk = timezone(timedelta(hours=7))
        now = datetime(2026, 12, 27, 16, 0, tzinfo=bkk).astimezone(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inn_dir = root / "inn"
            rooms_dir = inn_dir / "rooms"
            rooms_dir.mkdir(parents=True)

            lobby_cid = "aaaaaaaa-1111-1111-1111-111111111111"
            archive_cid = "bbbbbbbb-2222-2222-2222-222222222222"
            (rooms_dir / "R001.md").write_text(
                "---\n"
                "id: R001\n"
                "project: inn\n"
                f"conversation_id: {lobby_cid}\n"
                "created: 2026-12-27\n"
                "updated: 2026-12-27\n"
                "---\n",
                encoding="utf-8",
            )
            (inn_dir / "ARCHIVE.md").write_text(
                "# inn Archive\n\n"
                "| ID | Project | Kind | Title | Outcome | Checked Out | Room |\n"
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |\n"
                f"| R000 | etax2 | idea | Old | Done | 2026-12-20 | [open](conversation://{archive_cid}) |\n",
                encoding="utf-8",
            )
            all_lobby_rows = [
                {
                    "id": "R001",
                    "project": "inn",
                    "updated": "2026-12-27",
                    "room": f"[open](conversation://{lobby_cid})",
                }
            ]

            known, proj_names, latest_date, reg_warnings = maid_mod.collect_known_registry(
                all_lobby_rows, inn_dir / "ARCHIVE.md", rooms_dir, local_tz=bkk
            )
            self.assertEqual(reg_warnings, [])
            self.assertEqual(latest_date, date(2026, 12, 27))
            self.assertIn(lobby_cid, known)
            self.assertIn(archive_cid, known)

            conv_map = {
                lobby_cid: {
                    "title": "Lobby room",
                    "projectId": "proj-inn",
                    "parentConversationId": "",
                    "createTime": "2026-12-27T02:00:00Z",
                    "updateTime": "2026-12-27T03:00:00Z",
                    "archived": False,
                },
                archive_cid: {
                    "title": "Archived room",
                    "projectId": "proj-etax",
                    "parentConversationId": "",
                    "createTime": "2026-12-27T04:00:00Z",
                    "updateTime": "2026-12-27T04:00:00Z",
                    "archived": False,
                },
                "cccccccc-3333-3333-3333-333333333333": {
                    "title": "Started early local day (UTC prev day)",
                    "projectId": "proj-inn",
                    "parentConversationId": "",
                    "createTime": "2026-12-26T18:30:00Z",  # 2026-12-27 01:30 +07:00
                    "updateTime": "2026-12-26T19:00:00Z",
                    "archived": False,
                },
                "dddddddd-4444-4444-4444-444444444444": {
                    "title": "Created yesterday local time",
                    "projectId": "proj-inn",
                    "parentConversationId": "",
                    "createTime": "2026-12-26T16:59:00Z",  # 2026-12-26 23:59 +07:00
                    "updateTime": "2026-12-27T05:00:00Z",
                    "archived": False,
                },
                "eeeeeeee-5555-5555-5555-555555555555": {
                    "title": "Archived in API",
                    "projectId": "proj-inn",
                    "parentConversationId": "",
                    "createTime": "2026-12-27T06:00:00Z",
                    "updateTime": "2026-12-27T06:00:00Z",
                    "archived": True,
                },
                "ffffffff-6666-6666-6666-666666666666": {
                    "title": "Child subagent",
                    "projectId": "proj-inn",
                    "parentConversationId": lobby_cid,
                    "createTime": "2026-12-27T07:00:00Z",
                    "updateTime": "2026-12-27T07:00:00Z",
                    "archived": False,
                },
                "99999999-7777-7777-7777-777777777777": {
                    "title": "Other project chat today",
                    "projectId": "proj-etax",
                    "parentConversationId": "",
                    "createTime": "2026-12-27T08:00:00Z",
                    "updateTime": "2026-12-27T08:30:00Z",
                    "archived": False,
                },
            }

            result = maid_mod.find_new_unchecked_conversations(
                conv_map,
                known,
                proj_names,
                latest_date,
                now,
                current_conv_id="99999999-7777-7777-7777-777777777777",
                local_tz=bkk,
            )
            self.assertEqual(
                [item["conversation_id"] for item in result],
                [
                    "99999999-7777-7777-7777-777777777777",
                    "cccccccc-3333-3333-3333-333333333333",
                ],
            )
            self.assertTrue(result[0]["is_current"])
            self.assertEqual(result[0]["project"], "etax2")
            self.assertEqual(result[1]["project"], "inn")
            self.assertEqual(result[1]["create_date"], "2026-12-27")

            filtered = maid_mod.find_new_unchecked_conversations(
                conv_map,
                known,
                proj_names,
                latest_date,
                now,
                project_filter="inn",
                local_tz=bkk,
            )
            self.assertEqual(
                [item["conversation_id"] for item in filtered],
                ["cccccccc-3333-3333-3333-333333333333"],
            )

    def test_collect_known_registry_reports_os_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inn_dir = root / "inn"
            rooms_dir = inn_dir / "rooms"
            rooms_dir.mkdir(parents=True)
            (rooms_dir / "R001.md").write_text("---\nid: R001\n---\n", encoding="utf-8")
            archive_path = inn_dir / "ARCHIVE.md"
            archive_path.write_text("# inn Archive\n", encoding="utf-8")

            with mock.patch.object(
                maid_mod.os, "listdir", side_effect=PermissionError("denied")
            ), mock.patch.object(
                Path, "read_text", side_effect=PermissionError("archive denied")
            ):
                _, _, _, warnings = maid_mod.collect_known_registry([], archive_path, rooms_dir)

            self.assertEqual(len(warnings), 2)
            self.assertTrue(any("rooms directory" in w for w in warnings))
            self.assertTrue(any("archive file" in w for w in warnings))

    def test_maid_new_since_checkin_end_to_end_ignores_room_filter_for_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inn_dir = root / "inn"
            brain_dir = root / "brain"
            r1_cid = "11111111-aaaa-aaaa-aaaa-111111111111"
            r2_cid = "22222222-bbbb-bbbb-bbbb-222222222222"
            stray_cid = "33333333-cccc-cccc-cccc-333333333333"
            for cid, title in ((r1_cid, "Room 1"), (r2_cid, "Room 2")):
                subprocess.run(
                    [
                        sys.executable, str(CHECKIN_SCRIPT),
                        "--inn-dir", str(inn_dir),
                        "--brain-dir", str(brain_dir),
                        "--conversation-id", cid,
                        "--project", "inn",
                        "--kind", "idea",
                        "--title", title,
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                )

            today = datetime.now().astimezone().strftime("%Y-%m-%d")
            fake_payload = {
                "conversations": [
                    {
                        "id": r1_cid,
                        "metadata": {"projectId": "p1", "createTime": f"{today}T12:00:00Z"},
                        "state": {"updateTime": f"{today}T12:00:00Z"},
                        "annotations": {"title": "Room 1", "archived": False},
                    },
                    {
                        "id": r2_cid,
                        "metadata": {"projectId": "p1", "createTime": f"{today}T13:00:00Z"},
                        "state": {"updateTime": f"{today}T13:00:00Z"},
                        "annotations": {"title": "Room 2", "archived": False},
                    },
                    {
                        "id": stray_cid,
                        "metadata": {"projectId": "p1", "createTime": f"{today}T14:00:00Z"},
                        "state": {"updateTime": f"{today}T14:30:00Z"},
                        "annotations": {"title": "Forgotten chat", "archived": False},
                    },
                ]
            }
            env = {
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
                "ANTIGRAVITY_CONVERSATION_ID": "",
            }
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                maid_mod.urllib.request, "urlopen", return_value=_FakeResp(fake_payload)
            ), mock.patch.object(
                sys,
                "argv",
                [
                    "maid.py",
                    "--inn-dir", str(inn_dir),
                    "--brain-dir", str(brain_dir),
                    "--room", "001",
                    "--new-since-checkin",
                ],
            ):
                from io import StringIO
                buf = StringIO()
                with mock.patch.object(sys, "stdout", buf):
                    rc = maid_mod.main()
            self.assertEqual(rc, 0)
            report = json.loads(buf.getvalue())
            self.assertEqual(report["active_count"], 1)
            self.assertEqual(report["latest_checkin_date"], today)
            self.assertEqual(report["unchecked_count"], 1)
            self.assertEqual(report["unchecked_conversations"][0]["conversation_id"], stray_cid)

    def test_maid_reports_conversation_age_turns_and_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inn_dir = root / "inn"
            brain_dir = root / "brain"
            conv_id = "eeeeeeee-1111-2222-3333-444444444444"
            logs_dir = brain_dir / conv_id / ".system_generated" / "logs"
            logs_dir.mkdir(parents=True)
            (logs_dir / "transcript.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "USER_INPUT", "created_at": "2026-12-10T12:00:00Z", "content": "first"}),
                        json.dumps({"type": "PLANNER_RESPONSE", "created_at": "2026-12-10T12:00:03Z", "input_tokens": 1200, "cache_read_tokens": 800, "output_tokens": 100}),
                        json.dumps({"type": "USER_INPUT", "created_at": "2026-12-12T12:00:00Z", "content": "second"}),
                        json.dumps({"type": "PLANNER_RESPONSE", "created_at": "2026-12-12T12:00:04Z", "input_tokens": 3000, "cache_read_tokens": 17000, "output_tokens": 350}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            subprocess.run(
                [
                    sys.executable, str(CHECKIN_SCRIPT),
                    "--inn-dir", str(inn_dir),
                    "--brain-dir", str(brain_dir),
                    "--conversation-id", conv_id,
                    "--project", "inn",
                    "--kind", "idea",
                    "--title", "Long running chat",
                    "--no-prefix-title",
                ],
                capture_output=True,
                text=True,
                check=True,
            )

            proc = subprocess.run(
                [
                    sys.executable, str(MAID_SCRIPT),
                    "--inn-dir", str(inn_dir),
                    "--brain-dir", str(brain_dir),
                    "--room", "001",
                    "--no-api",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            report = json.loads(proc.stdout)
            room = report["rooms"][0]
            self.assertTrue(room["created"])
            chat = room["chat"]
            self.assertEqual(chat["createTime"], "2026-12-10T12:00:00Z")
            self.assertEqual(chat["created_date"], "2026-12-10")
            self.assertIsNotNone(chat["age_days"])
            self.assertEqual(chat["turns"], 2)
            self.assertEqual(chat["active_days"], 2)
            self.assertEqual(chat["context_tokens"], 20000)
            self.assertEqual(chat["output_tokens"], 450)

    def test_maid_sync_metrics_backfills_legacy_room_with_dry_run_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inn_dir = root / "inn"
            brain_dir = root / "brain"
            conv_id = "ffffffff-1111-2222-3333-444444444444"
            rooms_dir = inn_dir / "rooms"
            rooms_dir.mkdir(parents=True)

            # Seed a legacy room without conversation_* metrics.
            (inn_dir / "LOBBY.md").write_text(
                "# inn Lobby\n\n"
                "| ID | Project | Kind | Title | Status / Open Point | Artifacts | Updated | Room |\n"
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |\n"
                f"| R001 | inn | idea | Legacy room | open: TBD | - | 2026-12-20 | [open](conversation://{conv_id}) |\n",
                encoding="utf-8",
            )
            room_path = rooms_dir / "R001.md"
            room_path.write_text(
                "---\n"
                "id: R001\n"
                "title: Legacy room\n"
                "project: inn\n"
                "kind: idea\n"
                "status: open\n"
                "harness: antigravity\n"
                f"conversation_id: {conv_id}\n"
                f"conversation_link: conversation://{conv_id}\n"
                "created: 2026-12-20\n"
                "updated: 2026-12-20\n"
                "last_synced: 2026-12-20T00:00:00Z\n"
                "---\n\n"
                "# R001: Legacy room\n",
                encoding="utf-8",
            )

            logs_dir = brain_dir / conv_id / ".system_generated" / "logs"
            logs_dir.mkdir(parents=True)
            (logs_dir / "transcript.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "USER_INPUT", "created_at": "2026-12-10T12:00:00Z", "content": "hi"}),
                        json.dumps({"type": "PLANNER_RESPONSE", "created_at": "2026-12-10T12:00:04Z", "input_tokens": 3000, "cache_read_tokens": 7000, "output_tokens": 120}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            lobby_before = (inn_dir / "LOBBY.md").read_text(encoding="utf-8")
            room_before = room_path.read_text(encoding="utf-8")

            # Dry run previews without modifying files.
            proc_dry = subprocess.run(
                [
                    sys.executable, str(MAID_SCRIPT),
                    "--inn-dir", str(inn_dir),
                    "--brain-dir", str(brain_dir),
                    "--sync-metrics",
                    "--dry-run",
                    "--no-api",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            dry_report = json.loads(proc_dry.stdout)
            self.assertTrue(dry_report["metrics_sync"]["dry_run"])
            self.assertEqual(dry_report["metrics_sync"]["updated_rooms"], ["R001"])
            self.assertEqual(room_path.read_text(encoding="utf-8"), room_before)

            # Real run writes only conversation_* metrics and preserves updated/last_synced/LOBBY.md.
            proc_sync = subprocess.run(
                [
                    sys.executable, str(MAID_SCRIPT),
                    "--inn-dir", str(inn_dir),
                    "--brain-dir", str(brain_dir),
                    "--sync-metrics",
                    "--no-api",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            sync_report = json.loads(proc_sync.stdout)
            self.assertFalse(sync_report["metrics_sync"]["dry_run"])
            self.assertEqual(sync_report["metrics_sync"]["updated_rooms"], ["R001"])
            room_after = room_path.read_text(encoding="utf-8")
            self.assertIn("conversation_created: 2026-12-10\n", room_after)
            self.assertIn("conversation_turns: 1\n", room_after)
            self.assertIn("conversation_active_days: 1\n", room_after)
            self.assertIn("conversation_context_tokens: 10000\n", room_after)
            self.assertIn("updated: 2026-12-20\n", room_after)
            self.assertIn("last_synced: 2026-12-20T00:00:00Z\n", room_after)
            self.assertEqual((inn_dir / "LOBBY.md").read_text(encoding="utf-8"), lobby_before)

            # Re-running --sync-metrics is idempotent (unchanged).
            proc_again = subprocess.run(
                [
                    sys.executable, str(MAID_SCRIPT),
                    "--inn-dir", str(inn_dir),
                    "--brain-dir", str(brain_dir),
                    "--sync-metrics",
                    "--no-api",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            again_report = json.loads(proc_again.stdout)
            self.assertEqual(again_report["metrics_sync"]["updated_count"], 0)
            self.assertEqual(again_report["metrics_sync"]["unchanged_count"], 1)


if __name__ == "__main__":
    unittest.main()
