from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
