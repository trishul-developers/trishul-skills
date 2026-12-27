import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import ace_cues  # noqa: E402


class ManifestTests(unittest.TestCase):
    def write(self, tmpdir, data):
        path = Path(tmpdir) / "manifest.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_defaults_and_normalization(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, {"cues": [{"name": "ui click", "prompt": "soft blip"}]})
            manifest = ace_cues.load_manifest(path)
        cue = manifest["cues"][0]
        self.assertEqual(cue["safe_name"], "ui_click")
        self.assertEqual(cue["format"], "wav")
        self.assertEqual(manifest["output_dir"], Path("ace_out"))

    def test_list_shorthand(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, [{"name": "a", "prompt": "x", "format": "mp3"}])
            manifest = ace_cues.load_manifest(path)
        self.assertEqual(manifest["cues"][0]["format"], "mp3")

    def test_rejects_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, {"cues": [
                {"name": "a b", "prompt": "x"},
                {"name": "a_b", "prompt": "y"},
            ]})
            with self.assertRaises(ValueError):
                ace_cues.load_manifest(path)

    def test_rejects_missing_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, {"cues": [{"name": "a"}]})
            with self.assertRaises(ValueError):
                ace_cues.load_manifest(path)

    def test_rejects_bad_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, {"cues": [{"name": "a", "prompt": "x", "format": "ogg"}]})
            with self.assertRaises(ValueError):
                ace_cues.load_manifest(path)


class CommandTests(unittest.TestCase):
    def test_full_flags(self):
        cue = {
            "prompt": "boss theme", "format": "flac", "duration": 12, "seed": 7,
            "lyrics": "[Verse]\nla", "lyrics_file": None, "score_output": "boss.abc",
            "score_format": "abc", "example": None, "cover": None,
            "whole_song": True, "concurrency": 2,
        }
        cmd = ace_cues.build_command("acemusic", cue, Path("out/boss.flac"))
        self.assertEqual(cmd[0:3], ["acemusic", "run", "boss theme"])
        joined = " ".join(cmd)
        for fragment in ["--duration 12", "--seed 7", "--score-output boss.abc",
                         "--score-format abc", "--whole-song", "--concurrency 2",
                         "--format flac"]:
            self.assertIn(fragment, joined)

    def test_omits_unset_flags(self):
        cue = {
            "prompt": "x", "format": "wav", "duration": None, "seed": None,
            "lyrics": None, "lyrics_file": None, "score_output": None,
            "score_format": None, "example": None, "cover": None,
            "whole_song": False, "concurrency": None,
        }
        cmd = ace_cues.build_command("acemusic", cue, Path("out/x.wav"))
        self.assertNotIn("--seed", cmd)
        self.assertNotIn("--whole-song", cmd)


class MainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.exe = self.dir / "acemusic.exe"
        self.exe.write_text("", encoding="utf-8")
        self.manifest = self.dir / "manifest.json"
        self.manifest.write_text(json.dumps({"output_dir": str(self.dir / "out"), "cues": [
            {"name": "click", "prompt": "blip", "duration": 1},
            {"name": "hit", "prompt": "thud", "duration": 1},
        ]}), encoding="utf-8")

    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ace_cues.main([str(self.manifest), "--exe", str(self.exe)] + argv)
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_prints_commands(self):
        code, out, _ = self.run_main(["--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("run blip", out)
        self.assertEqual(out.count("\n"), 2)

    def test_skips_existing_outputs(self):
        out_dir = self.dir / "out"
        out_dir.mkdir()
        (out_dir / "click.wav").write_bytes(b"x")
        code, out, err = self.run_main(["--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("click: skipped", err)
        self.assertIn("run thud", out)
        self.assertNotIn("run blip", out)

    def test_force_regenerates(self):
        out_dir = self.dir / "out"
        out_dir.mkdir()
        (out_dir / "click.wav").write_bytes(b"x")
        code, out, _ = self.run_main(["--dry-run", "--force"])
        self.assertEqual(code, 0)
        self.assertEqual(out.count("\n"), 2)

    def test_success_records_results(self):
        with patch.object(ace_cues, "run_cue", return_value=(True, 0, '{"song": "abc"}', "", 1.2)):
            code, _, _ = self.run_main([])
        self.assertEqual(code, 0)
        results = json.loads((self.dir / "out" / "ace_cues_results.json").read_text(encoding="utf-8"))
        self.assertEqual([r["status"] for r in results["results"]], ["ok", "ok"])
        self.assertEqual(results["results"][0]["result"], {"song": "abc"})

    def test_profile_running_hint_and_abort(self):
        with patch.object(ace_cues, "run_cue",
                          return_value=(False, 1, "", "Error: A performance profile is running", 0.1)):
            code, _, _ = self.run_main([])
        self.assertEqual(code, 1)
        results = json.loads((self.dir / "out" / "ace_cues_results.json").read_text(encoding="utf-8"))
        self.assertEqual(len(results["results"]), 1)
        self.assertIn("performance profile", results["results"][0]["hint"])

    def test_continue_on_error(self):
        with patch.object(ace_cues, "run_cue", return_value=(False, 1, "", "boom", 0.1)):
            code, _, _ = self.run_main(["--continue-on-error"])
        self.assertEqual(code, 1)
        results = json.loads((self.dir / "out" / "ace_cues_results.json").read_text(encoding="utf-8"))
        self.assertEqual(len(results["results"]), 2)

    def test_only_filter(self):
        code, out, _ = self.run_main(["--dry-run", "--only", "hit"])
        self.assertEqual(code, 0)
        self.assertEqual(out.count("\n"), 1)


if __name__ == "__main__":
    unittest.main()
