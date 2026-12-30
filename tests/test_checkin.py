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

import checkin as checkin_mod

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

    def test_checkin_prefixes_conversation_title_from_annotations_or_summary(self) -> None:
        cases = [
            (
                "existing_annotation_title",
                {"annotations": {"title": "Auth refactor"}, "state": {"summary": "Auto"}},
                "Room title",
                "[R001] Auth refactor",
                "prefixed",
                2,
            ),
            (
                "fallback_to_summary",
                {"annotations": {"title": ""}, "state": {"summary": "Auto summary"}},
                "Room title",
                "[R001] Auto summary",
                "prefixed",
                2,
            ),
            (
                "fallback_to_cli_title",
                {"annotations": {}, "state": {}},
                "Room title",
                "[R001] Room title",
                "prefixed",
                2,
            ),
            (
                "replaces_old_room_prefix",
                {"annotations": {"title": "[R009] Old topic"}, "state": {}},
                "Room title",
                "[R001] Old topic",
                "prefixed",
                2,
            ),
            (
                "already_prefixed_skips_update",
                {"annotations": {"title": "[R001] Already tagged"}, "state": {}},
                "Room title",
                "[R001] Already tagged",
                "already_prefixed",
                1,
            ),
        ]
        for name, get_resp, cli_title, expected_title, expected_status, expected_calls in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                inn_dir = Path(tmp) / "inn"
                conv_id = "22222222-2222-2222-2222-222222222222"
                requests_seen: list[tuple[str, dict]] = []

                def fake_urlopen(req, timeout=5):
                    body = json.loads(req.data.decode("utf-8"))
                    requests_seen.append((req.full_url, body))
                    if req.full_url.endswith("/GetConversation"):
                        return _FakeResp(json.dumps(get_resp))
                    return _FakeResp("{}")

                stdout = io.StringIO()
                argv = [
                    "checkin.py",
                    "--inn-dir", str(inn_dir),
                    "--conversation-id", conv_id,
                    "--project", "inn",
                    "--kind", "design",
                    "--title", cli_title,
                ]
                with mock.patch.dict(
                    os.environ,
                    {
                        "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:43210",
                        "ANTIGRAVITY_CSRF_TOKEN": "tok-123",
                    },
                    clear=False,
                ), mock.patch.object(sys, "argv", argv), mock.patch(
                    "urllib.request.urlopen", side_effect=fake_urlopen
                ), redirect_stdout(stdout):
                    code = checkin_mod.main()

                res = json.loads(stdout.getvalue())
                self.assertEqual(code, 0)
                self.assertEqual(res["status"], "checked_in")
                self.assertTrue(res["conversation_title_prefixed"])
                self.assertEqual(res["conversation_title_status"], expected_status)
                self.assertEqual(res["conversation_title"], expected_title)
                self.assertEqual(res["warnings"], [])
                self.assertEqual(len(requests_seen), expected_calls)
                self.assertTrue(requests_seen[0][0].endswith("/GetConversation"))
                if expected_calls == 2:
                    self.assertTrue(requests_seen[1][0].endswith("/UpdateConversation"))
                    self.assertEqual(
                        requests_seen[1][1],
                        {
                            "conversationId": conv_id,
                            "annotations": {"title": expected_title},
                        },
                    )

    def test_checkin_no_prefix_flag_and_dry_run_skip_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            conv_id = "33333333-3333-3333-3333-333333333333"

            code, dry = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", conv_id,
                "--title", "Dry run room",
                "--dry-run",
            )
            self.assertEqual(code, 0)
            self.assertEqual(dry["status"], "dry_run")
            self.assertFalse(dry["conversation_title_prefixed"])
            self.assertEqual(dry["conversation_title_status"], "skipped_dry_run")
            self.assertEqual(dry["warnings"], [])

            code, skipped = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", conv_id,
                "--title", "No prefix room",
                "--no-prefix-title",
            )
            self.assertEqual(code, 0)
            self.assertEqual(skipped["status"], "checked_in")
            self.assertFalse(skipped["conversation_title_prefixed"])
            self.assertEqual(skipped["conversation_title_status"], "skipped_flag")
            self.assertEqual(skipped["warnings"], [])

    def test_checkin_prefix_api_failure_warns_without_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            conv_id = "44444444-4444-4444-4444-444444444444"

            stdout = io.StringIO()
            argv = [
                "checkin.py",
                "--inn-dir", str(inn_dir),
                "--conversation-id", conv_id,
                "--title", "Offline room",
            ]
            with mock.patch.dict(
                os.environ,
                {
                    "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:43210",
                    "ANTIGRAVITY_CSRF_TOKEN": "tok-123",
                },
                clear=False,
            ), mock.patch.object(sys, "argv", argv), mock.patch(
                "urllib.request.urlopen",
                side_effect=urllib.error.URLError("connection refused"),
            ), redirect_stdout(stdout):
                code = checkin_mod.main()

            res = json.loads(stdout.getvalue())
            self.assertEqual(code, 0)
            self.assertEqual(res["status"], "checked_in")
            self.assertFalse(res["conversation_title_prefixed"])
            self.assertEqual(res["conversation_title_status"], "failed")
            self.assertEqual(res["conversation_title"], "")
            self.assertEqual(len(res["warnings"]), 1)
            self.assertIn("Failed to prefix conversation title", res["warnings"][0])
            self.assertTrue((inn_dir / "rooms" / "R001.md").is_file())
            self.assertIn("R001", (inn_dir / "LOBBY.md").read_text(encoding="utf-8"))

    def test_prefix_conversation_title_validation(self) -> None:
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
                ok, status, title, err = checkin_mod.prefix_conversation_title(
                    "11111111-1111-1111-1111-111111111111",
                    "R001",
                    "Fallback",
                )
                self.assertFalse(ok)
                self.assertEqual(status, "failed")
                self.assertEqual(title, "")
                self.assertIsNotNone(err)
                self.assertIn(expected, err)

    def test_prefix_only_retries_existing_active_room(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            conv_id = "55555555-5555-5555-5555-555555555555"

            # Initial check-in succeeds on disk while ConversationService is unavailable.
            code, initial = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", conv_id,
                "--project", "inn",
                "--kind", "design",
                "--title", "Retry prefix room",
            )
            self.assertEqual(code, 0)
            self.assertEqual(initial["status"], "checked_in")
            self.assertEqual(initial["id"], "R001")
            self.assertFalse(initial["conversation_title_prefixed"])
            self.assertEqual(initial["conversation_title_status"], "failed")
            lobby_before = (inn_dir / "LOBBY.md").read_text(encoding="utf-8")
            room_before = (inn_dir / "rooms" / "R001.md").read_text(encoding="utf-8")

            # Retry with --prefix-only once ConversationService is reachable.
            requests_seen: list[tuple[str, dict]] = []

            def fake_urlopen(req, timeout=5):
                body = json.loads(req.data.decode("utf-8"))
                requests_seen.append((req.full_url, body))
                if req.full_url.endswith("/GetConversation"):
                    return _FakeResp(json.dumps({"annotations": {"title": "SPF SSO design"}, "state": {}}))
                return _FakeResp("{}")

            stdout = io.StringIO()
            argv = [
                "checkin.py",
                "--inn-dir", str(inn_dir),
                "--prefix-only",
                "--conversation-id", conv_id,
            ]
            with mock.patch.dict(
                os.environ,
                {
                    "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:43210",
                    "ANTIGRAVITY_CSRF_TOKEN": "tok-123",
                },
                clear=False,
            ), mock.patch.object(sys, "argv", argv), mock.patch(
                "urllib.request.urlopen", side_effect=fake_urlopen
            ), redirect_stdout(stdout):
                code = checkin_mod.main()

            res = json.loads(stdout.getvalue())
            self.assertEqual(code, 0)
            self.assertEqual(res["status"], "prefixed")
            self.assertEqual(res["id"], "R001")
            self.assertTrue(res["conversation_title_prefixed"])
            self.assertEqual(res["conversation_title_status"], "prefixed")
            self.assertEqual(res["conversation_title"], "[R001] SPF SSO design")
            self.assertEqual(res["warnings"], [])
            self.assertEqual(len(requests_seen), 2)
            self.assertEqual(
                requests_seen[1][1],
                {"conversationId": conv_id, "annotations": {"title": "[R001] SPF SSO design"}},
            )
            # Files on disk remain untouched and no duplicate room is created.
            self.assertEqual((inn_dir / "LOBBY.md").read_text(encoding="utf-8"), lobby_before)
            self.assertEqual((inn_dir / "rooms" / "R001.md").read_text(encoding="utf-8"), room_before)
            self.assertEqual(sorted(p.name for p in (inn_dir / "rooms").iterdir()), ["R001.md"])

    def test_prefix_only_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inn_dir = Path(tmp) / "inn"
            conv_id = "66666666-6666-6666-6666-666666666666"

            # Not in LOBBY.md -> not_found (exit 1).
            code, missing = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--prefix-only",
                "--conversation-id", conv_id,
            )
            self.assertEqual(code, 1)
            self.assertEqual(missing["status"], "not_found")

            # Incompatible flags -> error (exit 2).
            for bad_flag in ("--no-prefix-title", "--dry-run"):
                code, err = run_script(
                    CHECKIN_SCRIPT,
                    "--inn-dir", str(inn_dir),
                    "--prefix-only",
                    bad_flag,
                    "--conversation-id", conv_id,
                )
                self.assertEqual(code, 2)
                self.assertEqual(err["status"], "error")

            # Check in, then test prefix_failed when API is unavailable.
            code, _ = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--conversation-id", conv_id,
                "--title", "Active room",
                "--no-prefix-title",
            )
            self.assertEqual(code, 0)

            code, failed = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--prefix-only",
                "--conversation-id", conv_id,
            )
            self.assertEqual(code, 1)
            self.assertEqual(failed["status"], "prefix_failed")
            self.assertFalse(failed["conversation_title_prefixed"])
            self.assertEqual(failed["conversation_title_status"], "failed")
            self.assertEqual(len(failed["warnings"]), 1)

    def test_checkin_records_conversation_metrics_from_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inn_dir = root / "inn"
            brain_dir = root / "brain"
            conv_id = "77777777-7777-7777-7777-777777777777"
            logs_dir = brain_dir / conv_id / ".system_generated" / "logs"
            logs_dir.mkdir(parents=True)
            (logs_dir / "transcript.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "USER_INPUT", "created_at": "2026-12-10T12:00:00Z", "content": "start"}),
                        json.dumps({"type": "PLANNER_RESPONSE", "created_at": "2026-12-10T12:00:05Z", "input_tokens": 2000, "cache_read_tokens": 0, "output_tokens": 150}),
                        json.dumps({"type": "USER_INPUT", "created_at": "2026-12-15T12:00:00Z", "content": "follow up"}),
                        json.dumps({"type": "PLANNER_RESPONSE", "created_at": "2026-12-15T12:00:05Z", "input_tokens": 4000, "cache_read_tokens": 26000, "output_tokens": 250}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            code, res = run_script(
                CHECKIN_SCRIPT,
                "--inn-dir", str(inn_dir),
                "--brain-dir", str(brain_dir),
                "--conversation-id", conv_id,
                "--project", "inn",
                "--kind", "design",
                "--title", "Old conversation checked in later",
                "--no-prefix-title",
            )
            self.assertEqual(code, 0)
            self.assertEqual(res["status"], "checked_in")
            self.assertEqual(res["conversation_created"], "2026-12-10")
            self.assertEqual(res["conversation_turns"], 2)
            self.assertEqual(res["conversation_active_days"], 2)
            self.assertEqual(res["conversation_context_tokens"], 30000)
            self.assertEqual(res["conversation_output_tokens"], 400)

            room_text = (inn_dir / "rooms" / "R001.md").read_text(encoding="utf-8")
            self.assertIn("conversation_created: 2026-12-10\n", room_text)
            self.assertIn("conversation_turns: 2\n", room_text)
            self.assertIn("conversation_active_days: 2\n", room_text)
            self.assertIn("conversation_context_tokens: 30000\n", room_text)


if __name__ == "__main__":
    unittest.main()
