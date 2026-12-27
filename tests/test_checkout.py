from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import checkout as checkout_mod

CHECKIN_SCRIPT = SCRIPTS_DIR / "checkin.py"
CHECKOUT_SCRIPT = SCRIPTS_DIR / "checkout.py"


def run_script(
    script: Path,
    *args: str,
    env_override: dict[str, str | None] | None = None,
) -> tuple[int, dict]:
    env = os.environ.copy()
    env.pop("ANTIGRAVITY_LS_ADDRESS", None)
    env.pop("ANTIGRAVITY_CSRF_TOKEN", None)
    if env_override:
        for key, value in env_override.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
    proc = subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    return proc.returncode, json.loads(proc.stdout)


class _FakeResp:
    def __init__(self, body: str = "{}") -> None:
        self._data = body.encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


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
                "--no-archive-conversation",
            )
            self.assertEqual(code, 0)
            self.assertEqual(res["status"], "checked_out")
            self.assertEqual(res["id"], "R001")
            self.assertFalse(res["conversation_archived"])
            self.assertEqual(res["conversation_archive_status"], "skipped_flag")
            self.assertEqual(res["warnings"], [])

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
                "--no-archive-conversation",
            )
            self.assertEqual(code, 0)
            self.assertEqual(res["status"], "checked_out")
            self.assertEqual(len(res["warnings"]), 1)

    def test_checkout_auto_archives_conversation_by_default(self) -> None:
        captured: list[object] = []

        def fake_urlopen(req, timeout=5):
            captured.append(req)
            return _FakeResp("{}")

        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            conv_id = "dddddddd-4444-4444-4444-444444444444"
            run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", conv_id,
                "--project", "p4",
                "--kind", "design",
                "--title", "Auto archive test",
            )

            env = {
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok-123",
            }
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                checkout_mod.urllib.request, "urlopen", side_effect=fake_urlopen
            ):
                # dry-run must not call UpdateConversation.
                buf_dry = io.StringIO()
                with mock.patch.object(
                    sys,
                    "argv",
                    [
                        "checkout.py",
                        "--inn-dir", str(inn_dir),
                        "--room", "R001",
                        "--outcome", "Done",
                        "--dry-run",
                    ],
                ), redirect_stdout(buf_dry):
                    code_dry = checkout_mod.main()
                res_dry = json.loads(buf_dry.getvalue())
                self.assertEqual(code_dry, 0)
                self.assertEqual(res_dry["status"], "dry_run")
                self.assertFalse(res_dry["conversation_archived"])
                self.assertEqual(res_dry["conversation_archive_status"], "skipped_dry_run")
                self.assertEqual(captured, [])

                buf = io.StringIO()
                with mock.patch.object(
                    sys,
                    "argv",
                    [
                        "checkout.py",
                        "--inn-dir", str(inn_dir),
                        "--room", "R001",
                        "--outcome", "Shipped",
                    ],
                ), redirect_stdout(buf):
                    code = checkout_mod.main()
                res = json.loads(buf.getvalue())

            self.assertEqual(code, 0)
            self.assertEqual(res["status"], "checked_out")
            self.assertTrue(res["conversation_archived"])
            self.assertEqual(res["conversation_archive_status"], "archived")
            self.assertEqual(res["warnings"], [])
            self.assertEqual(len(captured), 1)
            req = captured[0]
            self.assertEqual(
                req.full_url,
                "http://127.0.0.1:9999/product.v1.ConversationService/UpdateConversation",
            )
            self.assertEqual(req.get_method(), "POST")
            self.assertEqual(req.get_header("Content-type"), "application/json")
            self.assertEqual(req.get_header("Connect-protocol-version"), "1")
            self.assertEqual(req.get_header("X-antigravity-csrf-token"), "tok-123")
            self.assertEqual(
                json.loads(req.data.decode("utf-8")),
                {"conversationId": conv_id, "annotations": {"archived": True}},
            )

    def test_checkout_skips_archiving_active_conversation(self) -> None:
        captured: list[object] = []

        def fake_urlopen(req, timeout=5):
            captured.append(req)
            return _FakeResp("{}")

        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            self_conv_id = "12345678-aaaa-bbbb-cccc-111111111111"
            remote_conv_id = "87654321-dddd-eeee-ffff-222222222222"
            run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", self_conv_id,
                "--project", "p-self",
                "--kind", "idea",
                "--title", "Self room",
            )
            run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", remote_conv_id,
                "--project", "p-remote",
                "--kind", "design",
                "--title", "Remote room",
            )

            env = {
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok-self",
                "ANTIGRAVITY_CONVERSATION_ID": self_conv_id.upper(),
            }
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                checkout_mod.urllib.request, "urlopen", side_effect=fake_urlopen
            ):
                # Self-checkout checks env var (case-insensitive), even if --conversation-id differs.
                buf_self = io.StringIO()
                with mock.patch.object(
                    sys,
                    "argv",
                    [
                        "checkout.py",
                        "--inn-dir", str(inn_dir),
                        "--room", "R001",
                        "--conversation-id", remote_conv_id,
                        "--outcome", "Closed from self",
                    ],
                ), redirect_stdout(buf_self):
                    code_self = checkout_mod.main()
                res_self = json.loads(buf_self.getvalue())

                # Remote checkout from this same active conversation still archives.
                buf_remote = io.StringIO()
                with mock.patch.object(
                    sys,
                    "argv",
                    [
                        "checkout.py",
                        "--inn-dir", str(inn_dir),
                        "--room", "R002",
                        "--outcome", "Closed remote",
                    ],
                ), redirect_stdout(buf_remote):
                    code_remote = checkout_mod.main()
                res_remote = json.loads(buf_remote.getvalue())

            self.assertEqual(code_self, 0)
            self.assertEqual(res_self["status"], "checked_out")
            self.assertFalse(res_self["conversation_archived"])
            self.assertEqual(res_self["conversation_archive_status"], "skipped_self")
            self.assertEqual(len(res_self["warnings"]), 1)
            self.assertIn("active conversation", res_self["warnings"][0])

            self.assertEqual(code_remote, 0)
            self.assertEqual(res_remote["status"], "checked_out")
            self.assertTrue(res_remote["conversation_archived"])
            self.assertEqual(res_remote["conversation_archive_status"], "archived")
            self.assertEqual(res_remote["warnings"], [])
            self.assertEqual(len(captured), 1)
            self.assertEqual(
                json.loads(captured[0].data.decode("utf-8")),
                {"conversationId": remote_conv_id, "annotations": {"archived": True}},
            )

    def test_checkout_archive_failure_warns_without_rollback(self) -> None:
        http_err = urllib.error.HTTPError(
            url="http://127.0.0.1:9999/product.v1.ConversationService/UpdateConversation",
            code=500,
            msg="Internal Server Error",
            hdrs=None,
            fp=None,
        )
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            conv_id = "eeeeeeee-5555-5555-5555-555555555555"
            run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", conv_id,
                "--project", "p5",
                "--kind", "idea",
                "--title", "Warn on archive fail",
            )

            env = {
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok-500",
            }
            buf = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                checkout_mod.urllib.request, "urlopen", side_effect=http_err
            ), mock.patch.object(
                sys,
                "argv",
                [
                    "checkout.py",
                    "--inn-dir", str(inn_dir),
                    "--room", "R001",
                    "--outcome", "Closed anyway",
                ],
            ), redirect_stdout(buf):
                code = checkout_mod.main()
            res = json.loads(buf.getvalue())

            self.assertEqual(code, 0)
            self.assertEqual(res["status"], "checked_out")
            self.assertFalse(res["conversation_archived"])
            self.assertEqual(res["conversation_archive_status"], "failed")
            self.assertEqual(len(res["warnings"]), 1)
            self.assertIn("Failed to archive conversation", res["warnings"][0])
            self.assertIn("500", res["warnings"][0])
            self.assertNotIn("R001", (inn_dir / "LOBBY.md").read_text(encoding="utf-8"))
            self.assertIn("R001", (inn_dir / "ARCHIVE.md").read_text(encoding="utf-8"))

    def test_checkout_archive_env_missing_warns_without_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            conv_id = "ffffffff-6666-6666-6666-666666666666"
            run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", conv_id,
                "--project", "p6",
                "--kind", "idea",
                "--title", "No LS env",
            )

            code, res = run_script(
                CHECKOUT_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--room", "R001",
                "--outcome", "Done offline",
            )
            self.assertEqual(code, 0)
            self.assertEqual(res["status"], "checked_out")
            self.assertFalse(res["conversation_archived"])
            self.assertEqual(res["conversation_archive_status"], "failed")
            self.assertEqual(len(res["warnings"]), 1)
            self.assertIn("ANTIGRAVITY_LS_ADDRESS", res["warnings"][0])

    def test_archive_conversation_validation(self) -> None:
        cases = [
            ("", "tok", "not set"),
            ("127.0.0.1:9999", "", "not set"),
            ("http://127.0.0.1:9999", "tok", "Invalid ANTIGRAVITY_LS_ADDRESS"),
            ("example.com:9999", "tok", "non-loopback"),
            ("127.0.0.1:badport", "tok", "Invalid ANTIGRAVITY_LS_ADDRESS port"),
            ("127.0.0.1:9999/extra", "tok", "Invalid ANTIGRAVITY_LS_ADDRESS"),
        ]
        for addr, token, expected in cases:
            with self.subTest(addr=addr, token=token), mock.patch.dict(
                os.environ,
                {"ANTIGRAVITY_LS_ADDRESS": addr, "ANTIGRAVITY_CSRF_TOKEN": token},
                clear=False,
            ):
                ok, err = checkout_mod.archive_conversation("11111111-1111-1111-1111-111111111111")
                self.assertFalse(ok)
                self.assertIsNotNone(err)
                self.assertIn(expected, err)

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
