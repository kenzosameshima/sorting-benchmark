"""Unit tests for scripts/run_suite.py (standard library only, nothing is compiled)."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import run_suite as rs

REAL_POPEN = subprocess.Popen


def write_text_py38(self: Path, data: str, encoding: str | None = None, errors: str | None = None) -> int:
    """Path.write_text as it was before Python 3.10 added the newline parameter."""
    with self.open("w", encoding=encoding, errors=errors) as handle:
        return handle.write(data)


class MainTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.build_dir = self.tmp / "build"
        self.build_dir.mkdir()
        self.binary = self.build_dir / ("benchmark.exe" if rs.IS_WINDOWS else "benchmark")
        self.binary.touch()

    def popen(self, command: list[str], *args, **kwargs):
        """Start real processes, except that the benchmark binary is replaced by a Python one-liner."""
        if command[0] == str(self.binary):
            command = [sys.executable, "-c", "print('benchmark output')"]
        return REAL_POPEN(command, *args, **kwargs)

    def run_main(self) -> dict:
        """Run main() on the prepared build directory and return the run_info.json it wrote."""
        argv = ["run_suite.py", "--skip-build", "--skip-tests", "--pin", "none", "--no-priority"]
        argv += ["--build-dir", str(self.build_dir), "--out", str(self.tmp / "runs"), "--label", "x"]
        fake_benchmark = mock.patch.object(subprocess, "Popen", self.popen)
        with mock.patch.object(sys, "argv", argv), fake_benchmark, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rs.main(), 0)
        return json.loads((self.tmp / "runs" / "x" / "run_info.json").read_text(encoding="utf-8"))

    def test_run_info_is_written_with_lf_on_python_38(self) -> None:
        with mock.patch.object(Path, "write_text", write_text_py38):
            info = self.run_main()
        self.assertEqual(info["exit_code"], 0)
        self.assertNotIn(b"\r", (self.tmp / "runs" / "x" / "run_info.json").read_bytes())


if __name__ == "__main__":
    unittest.main()
