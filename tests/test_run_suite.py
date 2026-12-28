"""Unit tests for scripts/run_suite.py (standard library only, nothing is compiled)."""

from __future__ import annotations

import contextlib
import functools
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import build_report as br
import run_suite as rs

REAL_POPEN = subprocess.Popen
RUN_CAPTURE = rs.run_capture

FSF = "Copyright (C) 2025 Free Software Foundation, Inc."
BANNERS = {  # --version output by (made-up) compiler path
    "/fake/gcc": f"gcc (Ubuntu 15.2.0-1) 15.2.0\n{FSF}",
    "/fake/cc": f"cc (Ubuntu 15.2.0-1) 15.2.0\n{FSF}",
    "/fake/g++": f"g++ (Ubuntu 15.2.0-1) 15.2.0\n{FSF}",
    "/fake/c++": f"c++ (Ubuntu 15.2.0-1) 15.2.0\n{FSF}",  # what CMake finds by default on Ubuntu
    "/fake/clang": "Ubuntu clang version 21.1.8\nTarget: x86_64-pc-linux-gnu",
    "/fake/clang++": "Ubuntu clang version 21.1.8\nTarget: x86_64-pc-linux-gnu",
}


@functools.lru_cache(maxsize=None)
def real_run_capture(command: tuple[str, ...], cwd: Path | None) -> str | None:
    return RUN_CAPTURE(list(command), cwd)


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
            rs.build(args, self.build_dir, rs.choose_compilers(args))
        return run.call_args_list[0][0][0]

    def write_cache(self, cc: str, cxx: str, cxx_type: str = "STRING") -> Path:
        """CMake stores a compiler given with -D as STRING and one it found itself as FILEPATH."""
        cache = self.build_dir / "CMakeCache.txt"
        cache.write_text(f"CMAKE_C_COMPILER:STRING={cc}\nCMAKE_CXX_COMPILER:{cxx_type}={cxx}\n", encoding="utf-8")
        (self.build_dir / "CMakeFiles").mkdir(exist_ok=True)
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

    def test_earlier_cxx_option_does_not_outlive_its_run(self) -> None:
        cache = self.write_cache("/no/such/dir/cc", "/no/such/dir/clang++")
        self.assertNotIn("CMAKE_CXX_COMPILER", " ".join(self.configure("--cc", "/no/such/dir/cc")))
        self.assertFalse(cache.exists())

    def test_cxx_compiler_that_cmake_chose_is_kept(self) -> None:
        for cxx_type in ("FILEPATH", "UNINITIALIZED"):
            with self.subTest(cxx_type=cxx_type):
                cache = self.write_cache("/no/such/dir/cc", "/no/such/dir/c++", cxx_type)
                self.configure("--cc", "/no/such/dir/cc")
                self.assertEqual(cache.exists(), cxx_type == "FILEPATH")

    def test_compiler_with_arguments_is_rejected(self) -> None:
        for options, environment in (
            ((), {"CC": "ccache gcc"}),
            (("--cc", "clang"), {"CXX": "ccache clang++"}),
            (("--cc", "clang", "--cxx", "clang++;-m32"), {}),
        ):
            rejected = self.assertRaisesRegex(ValueError, "CMAKE_.*_COMPILER_LAUNCHER")
            with self.subTest(options=options, environment=environment), rejected:
                self.configure(*options, **environment)

    def test_program_path_with_spaces_is_accepted(self) -> None:
        name = "my clang++.exe" if rs.IS_WINDOWS else "my clang++"
        compiler = self.build_dir / name
        compiler.touch()
        compiler.chmod(0o755)
        self.assertIn(f"-DCMAKE_CXX_COMPILER={compiler}", self.configure("--cc", "clang", "--cxx", str(compiler)))


@unittest.skipUnless(shutil.which("cmake"), "needs cmake")
class RecordedFlagsTests(unittest.TestCase):
    """The flags that CMakeLists.txt records in the CSV, read from the generated compile commands."""

    WARNINGS = (
        "-Wall_-Wextra_-Wpedantic_-Wconversion_-Wsign-conversion_-Wshadow_-Wformat=2_-Wcast-align"
        "_-Wmissing-declarations_-Wstrict-overflow=5_-Wundef_-Werror"
    )

    def test_recorded_flags_are_the_ones_used(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        generator = rs.pick_generator()
        # The first two are what earlier results hold: a change makes the report warn about different flags.
        for build_type, user_flags, expected in (
            ("Release", "", "-O2"),
            ("Debug", "", "-O0_-g"),
            ("debug", "", "-O0_-g"),
            ("RelWithDebInfo", "", "-O2_-g_-DNDEBUG"),
            ("MinSizeRel", "", "-Os_-DNDEBUG"),
            ("Release", " -fno-common  -Wl,-z,now", "-fno-common_-Wl,-z,now_-O2"),
            ("Release", r"-DSB_NOTE=\"a*b\"", "-DSB_NOTE=__a_b___-O2"),
            # Paths can hold the user name.
            (
                "Release",
                (
                    '-DSB_A="x y" -I/opt/a -I"/home/Alice Smith/inc" -I /home/alice/inc -ffile-prefix-map=/home/alice=. '
                    r'-Wl,-rpath,/home/alice/lib,-z,now -I"C:\Users\alice\inc" -IC:/Users/alice/inc -I../alice -fno-common'
                ),
                (
                    "-DSB_A=_x_y__-IPATH_-IPATH_-I_PATH_-ffile-prefix-map=PATH=."
                    "_-Wl,-rpath,PATH,-z,now_-IPATH_-IPATH_-I..PATH_-fno-common_-O2"
                ),
            ),
        ):
            with self.subTest(build_type=build_type, user_flags=user_flags):
                command = ["cmake", "-S", str(SCRIPTS.parent), "-B", tmp.name, "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON"]
                command += [f"-DCMAKE_BUILD_TYPE={build_type}", f"-DCMAKE_C_FLAGS={user_flags}"]
                command += ["-G", generator] if generator else []
                done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False)
                self.assertEqual(done.returncode, 0, done.stdout)
                entries = json.loads((Path(tmp.name) / "compile_commands.json").read_text(encoding="utf-8"))
                (compile_command,) = (e["command"] for e in entries if e["file"].endswith("csv_writer.c"))
                match = re.search(r'COMPILATION_FLAGS=\\?"([^"\\]*)\\?"', compile_command)
                assert match is not None, compile_command
                self.assertEqual(match.group(1), f"-std=c17_{expected}_{self.WARNINGS}")
                if not re.search(r'["/]', user_flags):  # nothing in them is replaced
                    self.assertLessEqual(set(match.group(1).split("_")), set(compile_command.split()))


class MemoryTests(unittest.TestCase):
    def test_macos_memory_comes_from_sysctl(self) -> None:
        def sysctl(command: list[str]) -> str | None:
            return answer if command == ["sysctl", "-n", "hw.memsize"] else None

        macos = mock.patch.multiple(rs, IS_WINDOWS=False, read_text=lambda path: None, run_capture=sysctl)
        with macos, mock.patch.object(sys, "platform", "darwin"):
            for answer, expected in (("17179869184", 17179869184), (None, None), ("unknown", None)):
                with self.subTest(answer=answer):
                    self.assertEqual(rs.total_memory_bytes(), expected)


class MainTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.build_dir = self.tmp / "build"
        self.build_dir.mkdir()
        self.binary = self.build_dir / ("benchmark.exe" if rs.IS_WINDOWS else "benchmark")
        self.binary.touch()
        self.benchmark_code = "print('benchmark output')"

    def popen(self, command: list[str], *args, **kwargs):
        """Start real processes, except that the benchmark is a Python one-liner."""
        if command[0] == str(self.binary):
            command = [sys.executable, "-c", self.benchmark_code]
        return REAL_POPEN(command, *args, **kwargs)

    @staticmethod
    def run_capture(command: list[str], cwd: Path | None = None) -> str | None:
        """Answer for the made-up compilers; ask real programs (git, powercfg) once per test process."""
        if command[0].startswith("/fake/"):
            return BANNERS.get(command[0]) if command[1] == "--version" else None
        return real_run_capture(tuple(command), cwd)

    def use_compilers(self, cc: str, cxx: str) -> None:
        cache = f"CMAKE_C_COMPILER:FILEPATH={cc}\nCMAKE_CXX_COMPILER:FILEPATH={cxx}\n"
        (self.build_dir / "CMakeCache.txt").write_text(cache, encoding="utf-8")

    def main(self, *options: str) -> int:
        """Run main() on the prepared build directory; later options override the defaults given here."""
        argv = ["run_suite.py", "--skip-build", "--skip-tests", "--pin", "none", "--no-priority"]
        argv += ["--build-dir", str(self.build_dir), "--out", str(self.tmp / "runs"), *options]
        fake_programs = mock.patch.object(subprocess, "Popen", self.popen)
        self.stderr = io.StringIO()
        captures = mock.patch.object(rs, "run_capture", self.run_capture)
        quiet, errors = contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(self.stderr)
        with mock.patch.object(sys, "argv", argv), fake_programs, captures, quiet, errors:
            return rs.main()

    def run_main(self) -> dict:
        """Run main() successfully and return the run_info.json it wrote."""
        self.assertEqual(self.main("--label", "x", "--force"), 0)
        return self.read_info()

    def read_info(self) -> dict:
        return json.loads((self.tmp / "runs" / "x" / "run_info.json").read_text(encoding="utf-8"))

    def test_run_info_is_written_with_lf_on_python_38(self) -> None:
        with mock.patch.object(Path, "write_text", write_text_py38):
            info = self.run_main()
        self.assertEqual(info["exit_code"], 0)
        self.assertNotIn(b"\r", (self.tmp / "runs" / "x" / "run_info.json").read_bytes())

    def test_report_accepts_the_run_info_that_is_written(self) -> None:
        self.use_compilers("/fake/clang", "/fake/clang++")
        info = self.run_main()
        self.assertEqual(br.load_info(self.tmp / "runs" / "x" / "run_info.json"), info)

    def test_run_info_records_both_compilers(self) -> None:
        self.use_compilers("/fake/clang", "/fake/clang++")
        info = self.run_main()
        self.assertEqual((info["compiler"]["executable"], info["compiler"]["id"]), ("clang", "clang"))
        self.assertEqual((info["cxx_compiler"]["executable"], info["cxx_compiler"]["id"]), ("clang++", "clang"))
        self.assertEqual(info["cxx_compiler"]["version"], "21.1.8")

    def test_run_info_records_no_compiler_directory(self) -> None:
        for cc, cxx in (
            ("/fake/home/alice/bin/mycc", "/fake/home/alice/bin/my++"),
            (r"C:\Users\alice\bin\mycc.exe", "C:/Users/alice/bin/my++.exe"),
        ):
            with self.subTest(cc=cc):
                self.use_compilers(cc, cxx)
                # No program answers to these names, so the id falls back to the file name.
                with mock.patch.object(self, "run_capture", lambda command, cwd=None: None):
                    info = self.run_main()
                recorded = [info["compiler"], info["cxx_compiler"]]
                self.assertNotIn("alice", json.dumps(recorded))
                self.assertEqual([c["id"] for c in recorded], ["mycc", "my++"])
                self.assertEqual([c["executable"].split(".")[0] for c in recorded], ["mycc", "my++"])

    def test_generic_driver_names_are_identified_by_their_banner(self) -> None:
        self.use_compilers("/fake/cc", "/fake/c++")
        info = self.run_main()
        self.assertEqual((info["compiler"]["id"], info["cxx_compiler"]["id"]), ("gcc", "gcc"))

    def test_compiler_with_arguments_stops_before_building(self) -> None:
        argv = ["run_suite.py", "--cc", "ccache gcc", "--pin", "none", "--build-dir", str(self.build_dir)]
        errors = io.StringIO()
        options, quiet = mock.patch.object(sys, "argv", argv), contextlib.redirect_stderr(errors)
        with options, quiet, mock.patch.object(subprocess, "run") as run:
            self.assertEqual(rs.main(), 2)
        run.assert_not_called()
        self.assertIn("ccache gcc", errors.getvalue())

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
                if mixed:  # shown only locally, so the full paths stay
                    self.assertIn(f"({cc})", self.stderr.getvalue())
                    self.assertIn(f"({cxx})", self.stderr.getvalue())

    def write_results(self, rows: str) -> None:
        results = self.tmp / "runs" / "x" / "results"
        results.mkdir(parents=True, exist_ok=True)
        (results / "results.csv").write_text("algorithm,size,rep\n" + rows, encoding="utf-8")

    def test_each_process_runs_in_its_own_directory(self) -> None:
        self.assertEqual(self.main("--label", "x", "--processes", "3"), 0)
        run = self.tmp / "runs" / "x"
        self.assertEqual(sorted(p.name for p in run.glob("process-*")), ["process-1", "process-2", "process-3"])
        self.assertEqual(self.read_info()["processes"], 3)
        self.assertEqual((run / "run.log").read_text(encoding="utf-8").count("benchmark output"), 3)

    def test_single_process_writes_into_the_run_directory(self) -> None:
        self.assertEqual(self.main("--label", "x", "--profile", "smoke"), 0)
        self.assertEqual(list((self.tmp / "runs" / "x").glob("process-*")), [])

    def test_failed_process_stops_the_run(self) -> None:
        self.benchmark_code = "print('benchmark output'); raise SystemExit(4)"
        self.assertEqual(self.main("--label", "x", "--processes", "3"), 4)
        self.assertEqual(self.read_info()["exit_code"], 4)
        self.assertEqual((self.tmp / "runs" / "x" / "run.log").read_text(encoding="utf-8").count("output"), 1)

    def test_forced_run_leaves_no_results_of_earlier_processes(self) -> None:
        run = self.tmp / "runs" / "x"
        self.assertEqual(self.main("--label", "x", "--processes", "3"), 0)
        results = run / "process-3" / "results"
        results.mkdir()
        (results / "results.csv").write_text("algorithm\nquick\n", encoding="utf-8")
        self.assertEqual(self.main("--label", "x", "--processes", "2"), 2)
        self.assertTrue((results / "results.csv").exists())
        self.assertEqual(self.main("--label", "x", "--processes", "2", "--force"), 0)
        self.assertFalse((run / "process-3").exists())

    def make_earlier_run(self) -> Path:
        run = self.tmp / "runs" / "x"
        self.assertEqual(self.main("--label", "x", "--processes", "2"), 0)
        for number in (1, 2):
            (run / f"process-{number}" / "results").mkdir()
            (run / f"process-{number}" / "results" / "results.csv").write_text("algorithm\nold\n", encoding="utf-8")
        return run

    def test_forced_run_that_measures_nothing_keeps_the_earlier_run(self) -> None:
        run = self.make_earlier_run()
        before = {p.relative_to(run): p.read_bytes() for p in run.rglob("*") if p.is_file()}
        self.benchmark_code = "raise SystemExit(1)"
        self.assertEqual(self.main("--label", "x", "--processes", "3", "--force"), 1)
        self.assertEqual({p.relative_to(run): p.read_bytes() for p in run.rglob("*") if p.is_file()}, before)
        self.assertIn("kept", self.stderr.getvalue())

    def test_forced_run_with_results_replaces_the_earlier_run(self) -> None:
        run = self.make_earlier_run()
        self.benchmark_code = (
            "import os; os.makedirs('results'); open('results/results.csv', 'w').write('algorithm\\nnew\\n')"
        )
        self.assertEqual(self.main("--label", "x", "--processes", "1", "--force"), 0)
        files = {p.relative_to(run).as_posix() for p in run.rglob("*") if p.is_file()}
        self.assertEqual(files, {"results/results.csv", "run.log", "run_info.json"})

    def test_summary_rows_alone_count_as_results(self) -> None:
        results = self.tmp / "runs" / "x" / "results"
        results.mkdir(parents=True)
        (results / "summary.csv").write_text("algorithm\nquick\n", encoding="utf-8")
        self.assertEqual(self.main("--label", "x"), 2)

    def test_file_in_place_of_a_process_directory_is_an_error(self) -> None:
        run = self.make_earlier_run()
        (run / "process-3").touch()
        self.assertEqual(self.main("--label", "x", "--processes", "3", "--force"), 2)
        self.assertIn("process-3 is not a directory", self.stderr.getvalue())
        self.assertTrue((run / "process-1" / "results" / "results.csv").exists())

    def test_process_count_below_one_is_rejected(self) -> None:
        self.assertEqual(self.main("--label", "x", "--processes", "0"), 2)
        self.assertIn("--processes", self.stderr.getvalue())

    def test_run_directory_without_results_is_reused(self) -> None:
        # What a run whose benchmark failed at once leaves behind.
        self.assertEqual(self.main("--label", "x"), 0)
        self.assertEqual(self.main("--label", "x"), 0)
        self.write_results("")
        self.assertEqual(self.main("--label", "x"), 0)

    def test_directory_with_unrelated_files_is_not_used(self) -> None:
        (self.tmp / "runs" / "x").mkdir(parents=True)
        (self.tmp / "runs" / "x" / "notes.txt").touch()
        self.assertEqual(self.main("--label", "x"), 2)

    def test_file_in_place_of_the_run_directory_is_an_error(self) -> None:
        (self.tmp / "runs").mkdir()
        (self.tmp / "runs" / "x").write_text("a file", encoding="utf-8")
        for options in ((), ("--force",)):
            with self.subTest(options=options):
                self.assertEqual(self.main("--label", "x", *options), 2)
                self.assertIn("not a directory", self.stderr.getvalue())

    def test_failed_report_is_a_one_line_error(self) -> None:
        self.assertEqual(self.main("--label", "x", "--report"), 1)  # the fake benchmark writes no results.csv
        self.assertRegex(self.stderr.getvalue(), r"^\[run_suite\] report failed.*\n$")

    def test_existing_run_is_kept_unless_forced(self) -> None:
        self.assertEqual(self.main("--label", "x"), 0)
        self.write_results("quick,100,1\n")
        info = self.tmp / "runs" / "x" / "run_info.json"
        info.write_text("precious", encoding="utf-8")
        with mock.patch.object(rs, "build") as build:
            self.assertEqual(self.main("--label", "x"), 2)
        build.assert_not_called()
        self.assertEqual(info.read_text(encoding="utf-8"), "precious")
        self.assertIn("--force", self.stderr.getvalue())
        self.assertEqual(self.main("--label", "x", "--force"), 0)
        self.assertNotEqual(info.read_text(encoding="utf-8"), "precious")

    def test_empty_run_directory_is_accepted(self) -> None:
        (self.tmp / "runs" / "x").mkdir(parents=True)
        self.assertEqual(self.main("--label", "x"), 0)

    def test_automatic_label_includes_seconds(self) -> None:
        self.assertEqual(self.main(), 0)
        (run_dir,) = (self.tmp / "runs").iterdir()
        self.assertRegex(run_dir.name, r"-\d{8}-\d{6}$")

    def test_relative_build_dir_reaches_the_benchmark_as_an_absolute_path(self) -> None:
        # The benchmark runs with the run directory as its working directory.
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.tmp)
        self.binary = Path(os.getcwd()) / "build" / self.binary.name
        self.assertEqual(self.main("--build-dir", "build", "--label", "x"), 0)

    def test_invalid_pin_is_rejected_before_building(self) -> None:
        for pin in ("foo", "-1", "99999", ""):
            with self.subTest(pin=pin), mock.patch.object(rs, "build") as build:
                self.assertEqual(self.main(f"--pin={pin}", "--label", "x"), 2)
                build.assert_not_called()
                self.assertIn("--pin", self.stderr.getvalue())
        self.assertFalse((self.tmp / "runs").exists())

    def test_invalid_benchmark_options_are_rejected_before_building(self) -> None:
        for option, values in (
            ("--seed", ("-1", "4294967296", "1.5", "+1", " 1", "1_0", "\u0661", "")),
            ("--repetitions", ("0", "-1", "2147483648", "x")),
            ("--skip-quadratic-after", ("-1", "2147483648", "")),
            ("--dataset", ("nope", "Random", "")),
            (
                "--sizes",
                ("100,100", "100,0100", "0", "-5", "2147483648", "10, 20", "10,", ",10", "10;20", "")
                + (",".join(map(str, range(1, 34))),),
            ),
        ):
            for value in values:
                with self.subTest(option=option, value=value), mock.patch.object(rs, "build") as build:
                    self.assertEqual(self.main(f"{option}={value}", "--label", "x"), 2)
                    build.assert_not_called()
                    self.assertRegex(self.stderr.getvalue(), rf"^\[run_suite\] {option} .*\n$")
        self.assertFalse((self.tmp / "runs").exists())

    def test_extreme_benchmark_options_reach_the_benchmark(self) -> None:
        sizes = ",".join(map(str, [*range(1, 32), 2147483647]))
        options = ["--seed", "4294967295", "--repetitions", "2147483647", "--sizes", sizes]
        options += ["--dataset", "wide_range", "--skip-quadratic-after", "0"]
        self.assertEqual(self.main("--label", "x", *options), 0)
        self.assertEqual(self.read_info()["benchmark_args"], options)

    def test_limits_match_the_benchmark_sources(self) -> None:
        source = Path(__file__).resolve().parents[1] / "src"
        generator = (source / "data" / "generator.c").read_text(encoding="utf-8")
        body = generator.split("dataset_type_name(DatasetType type) {", 1)[1].split("\n}", 1)[0]
        names = re.findall(r'return "(\w+)";', body)
        self.assertEqual(sorted(rs.DATASETS), sorted(set(names) - {"unknown"}))
        self.assertIn(f"#define MAX_CUSTOM_SIZES {rs.MAX_SIZES}\n", (source / "main.c").read_text(encoding="utf-8"))


class PinTests(unittest.TestCase):
    """CPU choice on POSIX, simulated so that it runs on every OS."""

    def setUp(self) -> None:
        self.start_patch(mock.patch.object(rs, "IS_WINDOWS", False))
        self.start_patch(mock.patch.object(rs, "read_text", return_value=None))

    def start_patch(self, patch) -> None:
        patch.start()
        self.addCleanup(patch.stop)

    def allow_cpus(self, cpus: set[int]) -> None:
        self.start_patch(mock.patch.object(os, "sched_getaffinity", lambda pid: cpus, create=True))
        self.start_patch(mock.patch.object(os, "sched_setaffinity", lambda pid, cpus: None, create=True))

    def test_available_cpu_is_accepted(self) -> None:
        self.allow_cpus({0, 2, 3})
        self.assertEqual(rs.choose_pin_cpu("3")[0], 3)
        self.assertEqual(rs.choose_pin_cpu("auto")[0], 2)

    def test_unavailable_cpu_is_named_in_the_error(self) -> None:
        self.allow_cpus({0, 2, 3})
        with self.assertRaisesRegex(ValueError, "CPU 1 is not available.*0, 2, 3"):
            rs.choose_pin_cpu("1")

    def test_platform_without_affinity_rejects_a_cpu_but_not_auto(self) -> None:
        for name in ("sched_getaffinity", "sched_setaffinity"):
            if hasattr(os, name):
                patch = mock.patch.object(os, name)
                patch.start()
                self.addCleanup(patch.stop)
                delattr(os, name)
        with self.assertRaisesRegex(ValueError, "cannot pin"):
            rs.choose_pin_cpu("0")
        self.assertIsNone(rs.choose_pin_cpu("auto")[0])


if __name__ == "__main__":
    unittest.main()
