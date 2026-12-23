"""Unit tests for scripts/run_suite.py (standard library only, nothing is compiled)."""

from __future__ import annotations

import contextlib
import io
import json
import os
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

FSF = "Copyright (C) 2025 Free Software Foundation, Inc."
BANNERS = {  # --version output by (made-up) compiler path
    "/fake/gcc": f"gcc (Ubuntu 15.2.0-1) 15.2.0\n{FSF}",
    "/fake/g++": f"g++ (Ubuntu 15.2.0-1) 15.2.0\n{FSF}",
    "/fake/c++": f"c++ (Ubuntu 15.2.0-1) 15.2.0\n{FSF}",  # what CMake finds by default on Ubuntu
    "/fake/clang": "Ubuntu clang version 21.1.8\nTarget: x86_64-pc-linux-gnu",
    "/fake/clang++": "Ubuntu clang version 21.1.8\nTarget: x86_64-pc-linux-gnu",
}


def write_text_py38(self: Path, data: str, encoding: str | None = None, errors: str | None = None) -> int:
    """Path.write_text as it was before Python 3.10 added the newline parameter."""
    with self.open("w", encoding=encoding, errors=errors) as handle:
        return handle.write(data)


class MatchingCxxTests(unittest.TestCase):
    def test_known_c_compilers_map_to_their_cxx_driver(self) -> None:
        for cc, cxx in (
            ("gcc", "g++"),
            ("clang", "clang++"),
            ("gcc-14", "g++-14"),
            ("clang-18", "clang++-18"),
            ("clang18", "clang++18"),
            ("gcc-4.9", "g++-4.9"),
            ("gcc.exe", "g++.exe"),
            ("clang-18.exe", "clang++-18.exe"),
            ("/usr/bin/clang-18", "/usr/bin/clang++-18"),
            ("/opt/gcc/bin/gcc", "/opt/gcc/bin/g++"),
            ("C:\\msys64\\ucrt64\\bin\\gcc.exe", "C:\\msys64\\ucrt64\\bin\\g++.exe"),
            ("C:/Program Files/LLVM/bin/clang.EXE", "C:/Program Files/LLVM/bin/clang++.EXE"),
            ("x86_64-w64-mingw32-gcc", "x86_64-w64-mingw32-g++"),
        ):
            with self.subTest(cc=cc):
                self.assertEqual(rs.matching_cxx(cc), cxx)

    def test_unrecognised_names_give_none(self) -> None:
        for cc in ("cc", "tcc", "icx", "clang-cl", "mygcc", "/opt/gcc/bin/cc", "gcc-wrapper", "ccache gcc-14 -m32"):
            with self.subTest(cc=cc):
                self.assertIsNone(rs.matching_cxx(cc))


class BuildTests(unittest.TestCase):
    """The configure command that build() runs, with cmake itself replaced by a recorder."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.build_dir = Path(tmp.name)

    def configure(self, *options: str, **environment: str) -> list[str]:
        env = {k: v for k, v in os.environ.items() if k not in ("CC", "CXX")}
        env.update(environment)
        with mock.patch.object(sys, "argv", ["run_suite.py", *options]):
            args = rs.parse_args()
        environ, quiet = mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO())
        with environ, quiet, mock.patch.object(subprocess, "run") as run:
            rs.build(args, self.build_dir)
        return run.call_args_list[0][0][0]

    def write_cache(self, cc: str, cxx: str) -> Path:
        cache = self.build_dir / "CMakeCache.txt"
        cache.write_text(f"CMAKE_C_COMPILER:FILEPATH={cc}\nCMAKE_CXX_COMPILER:STRING={cxx}\n", encoding="utf-8")
        (self.build_dir / "CMakeFiles").mkdir()
        return cache

    def test_cxx_compiler_follows_cc(self) -> None:
        self.assertIn("-DCMAKE_CXX_COMPILER=clang++-18", self.configure("--cc", "clang-18"))
        self.assertIn("-DCMAKE_CXX_COMPILER=g++-14", self.configure(CC="gcc-14"))

    def test_cxx_option_wins_over_environment_which_wins_over_cc(self) -> None:
        self.assertIn("-DCMAKE_CXX_COMPILER=my++", self.configure("--cc", "clang", CXX="my++"))
        self.assertIn("-DCMAKE_CXX_COMPILER=other++", self.configure("--cc", "clang", "--cxx", "other++", CXX="my++"))

    def test_unrecognised_cc_leaves_cxx_detection_to_cmake(self) -> None:
        self.assertNotIn("CMAKE_CXX_COMPILER", " ".join(self.configure("--cc", "tcc")))

    def test_cache_of_another_cxx_compiler_is_discarded(self) -> None:
        # Given only a new C++ compiler, CMake resets its cache and forgets the C compiler.
        cache = self.write_cache("/no/such/dir/clang", "/no/such/dir/c++")
        self.configure("--cc", "/no/such/dir/clang")
        self.assertFalse(cache.exists())
        self.assertFalse((self.build_dir / "CMakeFiles").exists())

    def test_cache_of_the_same_compilers_is_kept(self) -> None:
        cache = self.write_cache("/no/such/dir/clang", "/no/such/dir/clang++")
        command = self.configure("--cc", "/no/such/dir/clang")
        self.assertTrue(cache.exists())
        self.assertNotIn("-G", command)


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
        """Start real processes, except that the benchmark and the compilers are Python one-liners."""
        output = "benchmark output" if command[0] == str(self.binary) else BANNERS.get(command[0])
        if output:
            command = [sys.executable, "-c", f"print({output!r})"]
        return REAL_POPEN(command, *args, **kwargs)

    def use_compilers(self, cc: str, cxx: str) -> None:
        cache = f"CMAKE_C_COMPILER:FILEPATH={cc}\nCMAKE_CXX_COMPILER:FILEPATH={cxx}\n"
        (self.build_dir / "CMakeCache.txt").write_text(cache, encoding="utf-8")

    def run_main(self) -> dict:
        """Run main() on the prepared build directory and return the run_info.json it wrote."""
        argv = ["run_suite.py", "--skip-build", "--skip-tests", "--pin", "none", "--no-priority"]
        argv += ["--build-dir", str(self.build_dir), "--out", str(self.tmp / "runs"), "--label", "x"]
        fake_programs = mock.patch.object(subprocess, "Popen", self.popen)
        self.stderr = io.StringIO()
        quiet, errors = contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(self.stderr)
        with mock.patch.object(sys, "argv", argv), fake_programs, quiet, errors:
            self.assertEqual(rs.main(), 0)
        return json.loads((self.tmp / "runs" / "x" / "run_info.json").read_text(encoding="utf-8"))

    def test_run_info_is_written_with_lf_on_python_38(self) -> None:
        with mock.patch.object(Path, "write_text", write_text_py38):
            info = self.run_main()
        self.assertEqual(info["exit_code"], 0)
        self.assertNotIn(b"\r", (self.tmp / "runs" / "x" / "run_info.json").read_bytes())

    def test_run_info_records_both_compilers(self) -> None:
        self.use_compilers("/fake/clang", "/fake/clang++")
        info = self.run_main()
        self.assertEqual((info["compiler"]["path"], info["compiler"]["id"]), ("/fake/clang", "clang"))
        self.assertEqual((info["cxx_compiler"]["path"], info["cxx_compiler"]["id"]), ("/fake/clang++", "clang"))
        self.assertEqual(info["cxx_compiler"]["version"], "21.1.8")

    def test_mixed_compiler_families_print_a_warning(self) -> None:
        for cc, cxx, mixed in (
            ("/fake/clang", "/fake/g++", True),
            ("/fake/clang", "/fake/c++", True),
            ("/fake/gcc", "/fake/clang++", True),
            ("/fake/gcc", "/fake/g++", False),
            ("/fake/gcc", "/fake/c++", False),
            ("/fake/clang", "/fake/clang++", False),
            ("/fake/gcc", "/fake/unknown++", False),
        ):
            with self.subTest(cc=cc, cxx=cxx):
                self.use_compilers(cc, cxx)
                self.run_main()
                self.assertEqual("warning" in self.stderr.getvalue(), mixed)


if __name__ == "__main__":
    unittest.main()
