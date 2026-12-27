import subprocess
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "opencode_headless.py"


class OpenCodeHeadlessTests(unittest.TestCase):
    def test_dry_run_astra_max(self):
        res = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "-m",
                "openai/gpt-6.3-astra",
                "-e",
                "max",
                "--dry-run",
                "Test verification",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("openai/gpt-6.3-astra#max", res.stdout)


if __name__ == "__main__":
    unittest.main()
