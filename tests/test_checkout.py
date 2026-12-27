from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import checkout as checkout_mod

CHECKIN_SCRIPT = SCRIPTS_DIR / "checkin.py"
CHECKOUT_SCRIPT = SCRIPTS_DIR / "checkout.py"


def run_script(script: Path, *args: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, json.loads(proc.stdout)


class TestCheckout(unittest.TestCase):
    def test_checkout_by_thai_room_id_preserves_other_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", "aaaaaaaa-1111-1111-1111-111111111111",
                "--project", "p1",
                "--kind", "idea",
                "--title", "Room one",
            )
            run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", "bbbbbbbb-2222-2222-2222-222222222222",
                "--project", "p2",
                "--kind", "design",
                "--title", "Room two",
            )

            code, res = run_script(
                CHECKOUT_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--room", "ห้อง 001",
                "--outcome", "Adopted option A",
            )
            self.assertEqual(code, 0)
            self.assertEqual(res["status"], "checked_out")
            self.assertEqual(res["id"], "R001")

            lobby_text = (inn_dir / "LOBBY.md").read_text(encoding="utf-8")
            self.assertNotIn("R001", lobby_text)
            self.assertIn("R002", lobby_text)

            archive_text = (inn_dir / "ARCHIVE.md").read_text(encoding="utf-8")
            self.assertIn("R001", archive_text)
            self.assertIn("Adopted option A", archive_text)

            room1_text = (inn_dir / "rooms" / "R001.md").read_text(encoding="utf-8")
            self.assertIn("status: checked-out", room1_text)
            self.assertIn("## Outcome\nAdopted option A", room1_text)

            # Second checkout returns not_found (exit 1).
            code2, res2 = run_script(
                CHECKOUT_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--room", "R001",
                "--outcome", "Repeat",
            )
            self.assertEqual(code2, 1)
            self.assertEqual(res2["status"], "not_found")

    def test_checkout_validation_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            code1, res1 = run_script(
                CHECKOUT_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--room", "abc",
                "--outcome", "x",
            )
            self.assertEqual(code1, 2)
            self.assertEqual(res1["status"], "error")

            code2, res2 = run_script(
                CHECKOUT_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--room", "R001",
            )
            self.assertEqual(code2, 2)
            self.assertEqual(res2["status"], "error")

    def test_checkout_missing_room_file_still_archives_with_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", "cccccccc-3333-3333-3333-333333333333",
                "--project", "p3",
                "--kind", "runbook",
                "--title", "Ghost room",
            )
            (inn_dir / "rooms" / "R001.md").unlink()

            code, res = run_script(
                CHECKOUT_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", "cccccccc-3333-3333-3333-333333333333",
                "--outcome", "Closed without note",
            )
            self.assertEqual(code, 0)
            self.assertEqual(res["status"], "checked_out")
            self.assertEqual(len(res["warnings"]), 1)

    def test_apply_checkout_rolls_back_on_lobby_write_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp)
            room_path = inn_dir / "rooms" / "R001.md"
            room_path.parent.mkdir(parents=True)
            room_path.write_text("ORIGINAL ROOM\n", encoding="utf-8")
            archive_path = inn_dir / "ARCHIVE.md"
            archive_path.write_text("ORIGINAL ARCHIVE\n", encoding="utf-8")
            lobby_path = inn_dir / "LOBBY.md"
            lobby_path.write_text("ORIGINAL LOBBY\n", encoding="utf-8")

            real_atomic = checkout_mod.atomic_write

            def failing_atomic(path: Path, content: str) -> None:
                if path == lobby_path:
                    raise OSError("disk full")
                real_atomic(path, content)

            with mock.patch.object(checkout_mod, "atomic_write", side_effect=failing_atomic):
                err = checkout_mod.apply_checkout(
                    room_path=room_path,
                    lobby_path=lobby_path,
                    archive_path=archive_path,
                    updated_room="UPDATED ROOM\n",
                    archive_row="| R001 | ... |",
                    updated_lobby="UPDATED LOBBY\n",
                )

            self.assertIsNotNone(err)
            self.assertEqual(room_path.read_text(encoding="utf-8"), "ORIGINAL ROOM\n")
            self.assertEqual(archive_path.read_text(encoding="utf-8"), "ORIGINAL ARCHIVE\n")
            self.assertEqual(lobby_path.read_text(encoding="utf-8"), "ORIGINAL LOBBY\n")

    def test_apply_checkout_reports_incomplete_rollback_and_handles_empty_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp)
            room_path = inn_dir / "rooms" / "R001.md"
            room_path.parent.mkdir(parents=True)
            room_path.write_text("ORIGINAL ROOM\n", encoding="utf-8")
            archive_path = inn_dir / "ARCHIVE.md"
            archive_path.write_text("", encoding="utf-8")
            lobby_path = inn_dir / "LOBBY.md"
            lobby_path.write_text("ORIGINAL LOBBY\n", encoding="utf-8")

            real_atomic = checkout_mod.atomic_write
            real_atomic_bytes = checkout_mod.atomic_write_bytes
            lobby_failed = False

            def fail_lobby(path: Path, content: str) -> None:
                nonlocal lobby_failed
                if path == lobby_path:
                    lobby_failed = True
                    raise OSError("disk full")
                real_atomic(path, content)

            def fail_restore(path: Path, data: bytes) -> None:
                if lobby_failed:
                    raise OSError("read-only")
                real_atomic_bytes(path, data)

            with mock.patch.object(checkout_mod, "atomic_write", side_effect=fail_lobby), mock.patch.object(
                checkout_mod, "atomic_write_bytes", side_effect=fail_restore
            ):
                err = checkout_mod.apply_checkout(
                    room_path=room_path,
                    lobby_path=lobby_path,
                    archive_path=archive_path,
                    updated_room="UPDATED ROOM\n",
                    archive_row="| R001 | p | idea | T | done | 2026-12-27 | - |",
                    updated_lobby="UPDATED LOBBY\n",
                )

            self.assertIsNotNone(err)
            self.assertIn("rollback incomplete", err)
            self.assertIn("archive=read-only", err)
            self.assertIn("room=read-only", err)
            self.assertIn("# inn Archive", archive_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
