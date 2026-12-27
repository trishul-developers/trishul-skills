import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import codex_wsl_headless as cwh  # noqa: E402


class CodexWslHeadlessTests(unittest.TestCase):
    def test_windows_to_wsl_path(self):
        self.assertEqual(
            cwh.windows_to_wsl_path(r"E:\Projects\trishul-tactical-engine"),
            "/mnt/e/Projects/trishul-tactical-engine",
        )
        self.assertEqual(
            cwh.windows_to_wsl_path(r"\\wsl.localhost\Ubuntu\home\dhaka\repo"),
            "/home/dhaka/repo",
        )
        self.assertEqual(cwh.windows_to_wsl_path("/tmp/work"), "/tmp/work")

    def test_resume_and_add_dir_order(self):
        args = cwh.parse_args([
            "--resume", "thread-123",
            "--add-dir", r"E:\Projects\extra",
            "-C", "/tmp/work",
            "Continue",
        ])
        script = cwh.build_dispatch_script(args, "/tmp/prompt.md", "/tmp/last.md", "/tmp/work")
        self.assertIn("codex exec -C /tmp/work", script)
        self.assertIn("--add-dir /mnt/e/Projects/extra resume thread-123", script)
        self.assertNotIn(" -s ", script)
        self.assertIn("timeout -k 10s 1800s", script)
        self.assertIn("< /tmp/prompt.md", script)

    def test_env_note_only_on_windows_mounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_mount = Path(tmp) / "mount_run"
            rc = cwh.main(["-C", tmp, "--out-dir", str(out_mount), "--dry-run", "Hello"])
            self.assertEqual(rc, 0)
            self.assertIn("Environment note (WSL runner)", (out_mount / "prompt.md").read_text(encoding="utf-8"))

            out_posix = Path(tmp) / "posix_run"
            rc2 = cwh.main(["-C", "/tmp", "--out-dir", str(out_posix), "--dry-run", "Hello"])
            self.assertEqual(rc2, 0)
            self.assertEqual((out_posix / "prompt.md").read_text(encoding="utf-8"), "Hello")

    def test_danger_full_access_requires_guard(self):
        with self.assertRaises(SystemExit) as ctx:
            cwh.main(["-s", "danger-full-access", "-C", "/tmp", "--dry-run", "Test"])
        self.assertEqual(ctx.exception.code, 2)

    def test_parse_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            ev = Path(tmp) / "events.jsonl"
            ev.write_text(
                '{"thread_id": "thr_abc"}\n'
                '{"usage": {"input_tokens": 10, "output_tokens": 5}}\n',
                encoding="utf-8",
            )
            tid, usage = cwh.parse_events(ev)
            self.assertEqual(tid, "thr_abc")
            self.assertEqual(usage, {"input_tokens": 10, "output_tokens": 5})


if __name__ == "__main__":
    unittest.main()
