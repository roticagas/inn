from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECKIN_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "checkin.py"
CHECKOUT_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "checkout.py"


def run_script(script: Path, *args: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, json.loads(proc.stdout)


class TestCheckin(unittest.TestCase):
    def test_checkin_duplicate_and_previous_rooms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inn_dir = root / "inn"
            brain_dir = root / "brain"
            art_dir = brain_dir / "11111111-1111-1111-1111-111111111111"
            art_dir.mkdir(parents=True)
            (art_dir / "bug.resolved-notes.md").write_text("# Notes\n", encoding="utf-8")
            (art_dir / "plan.md.resolved.0").write_text("# Old\n", encoding="utf-8")

            code, res1 = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--brain-dir", str(brain_dir),
                "--conversation-id", "11111111-1111-1111-1111-111111111111",
                "--project", "inn",
                "--kind", "design",
                "--title", "First check-in",
            )
            self.assertEqual(code, 0)
            self.assertEqual(res1["status"], "checked_in")
            self.assertEqual(res1["id"], "R001")
            self.assertEqual(res1["artifacts"], ["bug.resolved-notes.md"])

            # Duplicate active check-in refuses to mint a second ID.
            code, dup = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--brain-dir", str(brain_dir),
                "--conversation-id", "11111111-1111-1111-1111-111111111111",
                "--title", "Duplicate",
            )
            self.assertEqual(code, 0)
            self.assertEqual(dup["status"], "already_checked_in")
            self.assertEqual(dup["id"], "R001")

            # Check out R001, then check in the same conversation again.
            code, out = run_script(
                CHECKOUT_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--room", "R001",
                "--outcome", "Done phase 1",
            )
            self.assertEqual(code, 0)
            self.assertEqual(out["status"], "checked_out")

            code, res2 = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--brain-dir", str(brain_dir),
                "--conversation-id", "11111111-1111-1111-1111-111111111111",
                "--project", "inn",
                "--kind", "doing",
                "--title", "Follow-up",
            )
            self.assertEqual(code, 0)
            self.assertEqual(res2["status"], "checked_in")
            self.assertEqual(res2["id"], "R002")
            self.assertEqual([r["id"] for r in res2["previous_rooms"]], ["R001"])
            room2_text = (inn_dir / "rooms" / "R002.md").read_text(encoding="utf-8")
            self.assertIn("previous_rooms: R001", room2_text)

    def test_rejects_invalid_conversation_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, res = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(Path(tmp) / "inn"),
                "--conversation-id", "../escape",
                "--title", "Bad",
            )
            self.assertEqual(code, 2)
            self.assertEqual(res["status"], "error")


if __name__ == "__main__":
    unittest.main()
