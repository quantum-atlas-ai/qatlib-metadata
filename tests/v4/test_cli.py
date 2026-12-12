"""Command-line entry points exposed by the shared Metadata package."""
import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from qatlib_metadata.cli import main


class CommandTests(unittest.TestCase):
    def test_retired_commands_have_no_entry_points(self):
        for name in ("inventory", "seed"):
            with self.subTest(command=name):
                self.assertFalse((ROOT / "scripts/v4" / f"{name}.py").exists())
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                    main([name, "--help"])
                self.assertEqual(error.exception.code, 2)

    def test_supported_commands_still_offer_help(self):
        for name in ("validate", "check", "indexes", "query", "propose", "apply",
                     "declarations", "tasks", "collect", "dispatch", "finalize",
                     "sources", "transition"):
            with self.subTest(command=name):
                with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as result:
                    main([name, "--help"])
                self.assertEqual(result.exception.code, 0)
