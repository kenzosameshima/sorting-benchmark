"""Unit tests for scripts/run_suite.py (standard library only, nothing is compiled)."""

from __future__ import annotations

import contextlib
import functools
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Callable
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import build_report as br
import run_suite as rs

REAL_POPEN = subprocess.Popen
RUN_CAPTURE = rs.run_capture
# What MainTests passes to main() unless a test asks for something else.
DEFAULT_OPTIONS = ("--skip-build", "--skip-tests", "--pin", "none", "--no-priority")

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

    def write_cache_of(self, source: str) -> Path:
        """A cache configured from that source directory, with a compiler that no test asks for."""
        cache = self.write_cache("/no/such/dir/cc", "/no/such/dir/c++")
        with cache.open("a", encoding="utf-8") as handle:
            handle.write(f"CMAKE_HOME_DIRECTORY:INTERNAL={source}\n")
        return cache

    def test_cache_of_another_project_is_left_alone(self) -> None:
        other = self.build_dir / "other-project"
        other.mkdir()
        for source in (str(other), "/no/such/project"):
            with self.subTest(source=source):
                cache = self.write_cache_of(source)
                before = cache.read_bytes()
                self.configure("--cc", "clang")
                self.assertEqual(cache.read_bytes(), before)
                self.assertTrue((self.build_dir / "CMakeFiles").is_dir())

    def test_cache_of_this_project_is_discarded_however_its_path_is_spelled(self) -> None:
        root = str(SCRIPTS.parent)
        spellings = [root, root.replace(os.sep, "/") + "/"]
        if rs.IS_WINDOWS:
            spellings.append(root.upper())
        else:
            link = self.build_dir / "link-to-project"
            link.symlink_to(root, target_is_directory=True)
            spellings.append(str(link))
        for source in spellings:
            with self.subTest(source=source):
                cache = self.write_cache_of(source)
                self.configure("--cc", "clang")
                self.assertFalse(cache.exists())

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


class CaptureTests(unittest.TestCase):
    def test_output_is_read_as_utf8_and_a_bad_byte_is_replaced(self) -> None:
        # For example a branch name with an accent, which the Windows code page cannot always decode.
        code = r"import sys; sys.stdout.buffer.write(b'feature/\xc3\x81 \xff\n')"
        self.assertEqual(RUN_CAPTURE([sys.executable, "-c", code]), "feature/\u00c1 \ufffd")


class Console(io.StringIO):
    """A stdout on which an error strikes when a given text is written: how the tests press Ctrl+C."""

    def __init__(self, at: str, error: BaseException) -> None:
        super().__init__()
        self.at, self.error = at, error

    def write(self, text: str) -> int:
        if self.at in text:
            raise self.error
        return super().write(text)


def snapshot(directory: Path) -> dict[str, bytes]:
    """Every file below directory and its content."""
    return {p.relative_to(directory).as_posix(): p.read_bytes() for p in directory.rglob("*") if p.is_file()}


# A benchmark that measures something, unlike the one that MainTests starts by default.
MEASURING = (
    "import os; os.makedirs('results'); open('results/results.csv', 'w').write('algorithm\\nnew\\n'); "
    "print('benchmark output', flush=True)"
)


# How a program ends that Ctrl+C stops: with this status on Windows, by the signal elsewhere.
DIES_OF_CTRL_C = (
    "import os; os._exit(0xC000013A - 2**32)"
    if rs.IS_WINDOWS
    else "import os, signal; signal.signal(signal.SIGINT, signal.SIG_DFL); os.kill(os.getpid(), signal.SIGINT)"
)


def scheduling() -> tuple[list[int], int]:
    """The CPUs this process may run on, and its priority (Windows: the class; elsewhere: the niceness)."""
    if not rs.IS_WINDOWS:
        return sorted(os.sched_getaffinity(0)), os.nice(0)
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
    pointer = ctypes.POINTER(ctypes.c_size_t)
    kernel32.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, pointer, pointer]
    mask, system = ctypes.c_size_t(), ctypes.c_size_t()
    process = kernel32.GetCurrentProcess()
    kernel32.GetProcessAffinityMask(process, ctypes.byref(mask), ctypes.byref(system))
    return [cpu for cpu in range(64) if mask.value >> cpu & 1], kernel32.GetPriorityClass(process)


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
        self.tools: dict[str, str] = {}  # one-liners that stand in for cmake or ctest
        self.benchmarks: list[subprocess.Popen] = []
        # After an interrupted run main() goes on ignoring Ctrl+C, as its process is about to end.
        self.addCleanup(signal.signal, signal.SIGINT, signal.getsignal(signal.SIGINT))

    def popen(self, command: list[str], *args, **kwargs):
        """Start real processes, except that the benchmark and self.tools are Python one-liners."""
        is_benchmark = command[0] == str(self.binary)
        code = self.benchmark_code if is_benchmark else self.tools.get(command[0])
        if code is not None:
            command = [sys.executable, "-c", code]
        process = REAL_POPEN(command, *args, **kwargs)
        if is_benchmark:
            self.benchmarks.append(process)
        return process

    @staticmethod
    def run_capture(command: list[str], cwd: Path | None = None) -> str | None:
        """Answer for the made-up compilers; ask real programs (git, powercfg) once per test process."""
        if command[0].startswith("/fake/"):
            return BANNERS.get(command[0]) if command[1] == "--version" else None
        return real_run_capture(tuple(command), cwd)

    def use_compilers(self, cc: str, cxx: str) -> None:
        cache = f"CMAKE_C_COMPILER:FILEPATH={cc}\nCMAKE_CXX_COMPILER:FILEPATH={cxx}\n"
        (self.build_dir / "CMakeCache.txt").write_text(cache, encoding="utf-8")

    def main(
        self, *options: str, defaults: tuple[str, ...] = DEFAULT_OPTIONS, stdout: io.TextIOBase | None = None
    ) -> int:
        """Run main() on the prepared build directory; later options override the defaults given here."""
        argv = ["run_suite.py", *defaults]
        argv += ["--build-dir", str(self.build_dir), "--out", str(self.tmp / "runs"), *options]
        fake_programs = mock.patch.object(subprocess, "Popen", self.popen)
        self.stderr = io.StringIO()
        captures = mock.patch.object(rs, "run_capture", self.run_capture)
        quiet = contextlib.redirect_stdout(io.StringIO() if stdout is None else stdout)
        errors = contextlib.redirect_stderr(self.stderr)
        with mock.patch.object(sys, "argv", argv), fake_programs, captures, quiet, errors:
            return rs.main()

    def run_main(self) -> dict:
        """Run main() successfully and return the run_info.json it wrote."""
        self.assertEqual(self.main("--label", "x", "--force"), 0)
        return self.read_info()

    def read_info(self, label: str = "x") -> dict:
        return json.loads((self.tmp / "runs" / label / "run_info.json").read_text(encoding="utf-8"))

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

    def test_run_info_records_whether_the_build_was_skipped(self) -> None:
        self.assertIs(self.run_main()["skip_build"], True)
        self.tools = {"cmake": "pass"}
        self.assertEqual(self.main("--label", "x", "--force", defaults=("--skip-tests", "--pin", "none")), 0)
        self.assertIs(self.read_info()["skip_build"], False)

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

    def test_benchmark_output_is_read_as_utf8_and_a_bad_byte_is_replaced(self) -> None:
        self.benchmark_code = r"import sys; sys.stdout.buffer.write(b'\xc3\x81 \xff\n')"
        self.assertEqual(self.main("--label", "x", "--processes", "1"), 0)
        self.assertEqual((self.tmp / "runs" / "x" / "run.log").read_bytes(), b"\xc3\x81 \xef\xbf\xbd\n")

    def test_console_that_cannot_show_a_character_does_not_end_the_run(self) -> None:
        # What a redirected stdout is on Windows.
        self.benchmark_code = r"import sys; sys.stdout.buffer.write(b'odd \xff\n')"
        console = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        self.assertEqual(self.main("--label", "x", "--processes", "1", stdout=console), 0)
        console.flush()
        self.assertIn(b"odd ?", console.buffer.getvalue())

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

    def test_benchmark_is_not_left_running_when_reading_it_fails(self) -> None:
        self.benchmark_code = "import time; print('benchmark output', flush=True); time.sleep(60)"
        self.addCleanup(lambda: [process.kill() for process in self.benchmarks])
        with self.assertRaisesRegex(OSError, "console gone"):
            self.main("--label", "x", stdout=Console("benchmark output", OSError("console gone")))
        self.assertIsNotNone(self.benchmarks[0].poll())

    def interrupt(self, at: str, *options: str) -> None:
        """Run main() and press Ctrl+C when it writes `at`."""
        self.assertEqual(self.main("--label", "x", *options, stdout=Console(at, KeyboardInterrupt())), 130)
        self.assertRegex(self.stderr.getvalue(), r"^\[run_suite\] interrupted; .*\n$")
        for process in self.benchmarks:
            self.assertIsNotNone(process.poll())

    def test_interrupted_forced_run_keeps_the_earlier_run(self) -> None:
        run = self.make_earlier_run()
        before = snapshot(run)
        self.benchmark_code = MEASURING
        for at in ("benchmark output", "process 2 of"):  # during a process, and between two
            with self.subTest(at=at):
                self.interrupt(at, "--processes", "3", "--force")
                self.assertEqual(snapshot(run), before)
                self.assertFalse((run / ".previous-run").exists())
                self.assertIn("earlier run is kept", self.stderr.getvalue())

    def test_interrupted_first_run_keeps_what_it_measured(self) -> None:
        self.benchmark_code = MEASURING
        self.interrupt("process 2 of", "--processes", "3")
        run = self.tmp / "runs" / "x"
        self.assertEqual((run / "process-1" / "results" / "results.csv").read_text(), "algorithm\nnew\n")
        self.assertIn(f"results in {run} are kept", self.stderr.getvalue())

    def test_interrupted_run_replaces_an_earlier_run_without_results(self) -> None:
        self.write_results("")
        self.benchmark_code = MEASURING
        self.interrupt("process 2 of", "--processes", "3")
        run = self.tmp / "runs" / "x"
        self.assertEqual(sorted(snapshot(run)), ["process-1/results/results.csv", "run.log"])
        self.assertFalse((run / ".previous-run").exists())

    def test_interrupt_while_deleting_the_replaced_run_keeps_the_new_one(self) -> None:
        run = self.make_earlier_run()
        self.benchmark_code = MEASURING
        rmtree = shutil.rmtree

        def interrupted_once(path: Path, *args, **kwargs) -> None:
            if Path(path).name == ".previous-run" and not interrupted:
                interrupted.append(path)
                raise KeyboardInterrupt
            rmtree(path, *args, **kwargs)

        interrupted: list[Path] = []
        with mock.patch.object(shutil, "rmtree", interrupted_once):
            self.assertEqual(self.main("--label", "x", "--processes", "1", "--force"), 130)
        self.assertEqual((run / "results" / "results.csv").read_text(), "algorithm\nnew\n")
        self.assertFalse((run / ".previous-run").exists())

    def test_interrupted_build_is_a_one_line_message(self) -> None:
        with mock.patch.object(rs, "build", side_effect=KeyboardInterrupt):
            self.assertEqual(self.main("--label", "x", defaults=("--skip-tests", "--pin", "none")), 130)
        self.assertEqual(self.stderr.getvalue(), "[run_suite] interrupted; no results were changed\n")
        self.assertFalse((self.tmp / "runs" / "x").exists())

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

    @contextlib.contextmanager
    def refuse_to_move(self, path: Path, error: BaseException):
        """Fail to move that one file, as Windows does for a CSV that is open in Excel."""
        replace = Path.replace

        def refusing(source: Path, target: Path):
            if source == path:
                raise error
            return replace(source, target)

        with mock.patch.object(Path, "replace", refusing):
            yield

    def test_earlier_run_stays_whole_when_a_file_cannot_be_set_aside(self) -> None:
        run = self.make_earlier_run()
        before = snapshot(run)
        locked = run / "process-2" / "results" / "results.csv"
        with self.refuse_to_move(locked, PermissionError("in use")):
            self.assertEqual(self.main("--label", "x", "--force"), 2)
        self.assertEqual(snapshot(run), before)
        self.assertFalse((run / ".previous-run").exists())
        self.assertRegex(self.stderr.getvalue(), r"^\[run_suite\] .*in use.*\n$")
        self.assertEqual(self.benchmarks[2:], [])  # only make_earlier_run started any

    def test_earlier_run_stays_whole_when_a_file_cannot_be_moved_back(self) -> None:
        run = self.make_earlier_run()
        before = snapshot(run)
        replace = Path.replace

        def refusing(source: Path, target: Path):
            parts = source.relative_to(run).parts
            if parts[0].startswith(".") and parts[1:] == ("process-2", "results", "results.csv"):
                raise PermissionError("in use")
            return replace(source, target)

        self.benchmark_code = "raise SystemExit(1)"
        with mock.patch.object(Path, "replace", refusing):
            self.assertEqual(self.main("--label", "x", "--force"), 2)
        self.assertRegex(self.stderr.getvalue(), r"^\[run_suite\] .*in use.*earlier run is still in.*\n$")
        (left,) = run.glob(".*")
        self.assertEqual(snapshot(left), before)
        self.assertEqual(self.main("--label", "x", "--force"), 1)  # the next run puts it back
        self.assertEqual(snapshot(run), before)

    @unittest.skipUnless(rs.IS_WINDOWS, "only Windows refuses to move an open file")
    def test_open_result_file_is_a_one_line_error(self) -> None:
        run = self.make_earlier_run()
        before = snapshot(run)
        with (run / "process-2" / "results" / "results.csv").open(encoding="utf-8"):
            self.assertEqual(self.main("--label", "x", "--force"), 2)
        self.assertEqual(snapshot(run), before)
        self.assertRegex(self.stderr.getvalue(), r"^\[run_suite\] .*results\.csv.*\n$")

    @contextlib.contextmanager
    def ctrl_c_after_move(self, wanted: Callable[[int], bool]):
        """Press Ctrl+C just as a move returns, for each move number that is wanted; yield the moves made."""
        replace, moves = Path.replace, []

        def moving(source: Path, target: Path):
            result = replace(source, target)
            moves.append(source)
            if wanted(len(moves)):
                signal.raise_signal(signal.SIGINT)
            return result

        earlier = signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            with mock.patch.object(Path, "replace", moving):
                yield moves
        finally:
            signal.signal(signal.SIGINT, earlier)

    def test_ctrl_c_while_moving_a_run_loses_nothing(self) -> None:
        # Every move of setting the run aside and of putting it back, one at a time.
        run = self.make_earlier_run()
        before = snapshot(run)
        self.benchmark_code = "raise SystemExit(1)"
        for number in range(1, 30):
            with self.subTest(number=number), self.ctrl_c_after_move(number.__eq__) as moves:
                status = self.main("--label", "x", "--processes", "1", "--force")
                if len(moves) < number:
                    break  # there was no such move, so no Ctrl+C
                self.assertEqual(status, 130)
                self.assertEqual(snapshot(run), before)
                self.assertRegex(self.stderr.getvalue(), r"\[run_suite\] interrupted; .*\n$")
        self.assertGreater(number, 8)

    def test_ctrl_c_again_during_the_cleanup_loses_nothing(self) -> None:
        run = self.make_earlier_run()
        before = snapshot(run)
        with self.ctrl_c_after_move(lambda number: True):
            self.assertEqual(self.main("--label", "x", "--force"), 130)
            try:  # nor does one that comes when main() is done and the process is about to end
                signal.raise_signal(signal.SIGINT)
            except KeyboardInterrupt:
                self.fail("a later Ctrl+C would end in a traceback")
        self.assertEqual(snapshot(run), before)
        self.assertRegex(self.stderr.getvalue(), r"^\[run_suite\] interrupted; .*\n$")

    def test_benchmark_that_ctrl_c_ended_first_counts_as_ctrl_c(self) -> None:
        run = self.make_earlier_run()
        before = snapshot(run)
        self.benchmark_code = f"{MEASURING}; {DIES_OF_CTRL_C}"
        for late in (False, True):  # whether this process gets its own Ctrl+C afterwards, during the cleanup
            started = len(self.benchmarks)

            def wanted(number: int, late: bool = late, started: int = started) -> bool:
                return late and len(self.benchmarks) > started

            with self.subTest(late=late), self.ctrl_c_after_move(wanted):
                self.assertEqual(self.main("--label", "x", "--processes", "3", "--force"), 130)
                self.assertEqual(snapshot(run), before)
                self.assertRegex(self.stderr.getvalue(), r"^\[run_suite\] interrupted; .*\n$")

    def test_run_info_of_the_new_run_is_written_before_the_earlier_run_is_deleted(self) -> None:
        run = self.make_earlier_run()
        (run / "run_info.json").write_text("earlier", encoding="utf-8")
        seen: list[bool] = []
        rmtree = shutil.rmtree

        def watching(path: Path, *args, **kwargs) -> None:
            if Path(path).name == ".previous-run":
                seen.append((run / "run_info.json").is_file())
            rmtree(path, *args, **kwargs)

        self.benchmark_code = MEASURING
        with mock.patch.object(shutil, "rmtree", watching):
            self.assertEqual(self.main("--label", "x", "--force"), 0)
        self.assertEqual(seen, [True])

    def test_run_info_appears_only_when_it_is_whole(self) -> None:
        # Its presence says that the run is complete, so a half written one must not have that name.
        with mock.patch.object(rs.json, "dumps", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.main("--label", "x")
        self.assertFalse((self.tmp / "runs" / "x" / "run_info.json").exists())

    def test_earlier_run_that_cannot_be_deleted_is_only_a_warning(self) -> None:
        run = self.make_earlier_run()
        rmtree = shutil.rmtree

        def refusing(path: Path, *args, **kwargs) -> None:
            if Path(path).name != ".previous-run":
                return rmtree(path, *args, **kwargs)
            (Path(path) / "run.log").unlink(missing_ok=True)  # deleted in part, then one file is in use
            raise PermissionError("in use")

        self.benchmark_code = MEASURING
        with mock.patch.object(shutil, "rmtree", refusing):
            self.assertEqual(self.main("--label", "x", "--processes", "1", "--force"), 0)
        self.assertRegex(self.stderr.getvalue(), r"^\[run_suite\] warning: .*in use.*\n$")
        self.assertEqual(self.read_info()["exit_code"], 0)
        new = {name: data for name, data in snapshot(run).items() if not name.startswith(".previous-run/")}
        self.benchmark_code = "raise SystemExit(1)"
        self.assertEqual(self.main("--label", "x", "--processes", "1", "--force"), 1)
        self.assertEqual(snapshot(run), new)  # the leftover is gone and was not put back

    @unittest.skipUnless(rs.IS_WINDOWS, "only Windows refuses to delete an open file")
    def test_open_file_of_the_earlier_run_is_only_a_warning(self) -> None:
        run = self.make_earlier_run()
        rmtree = shutil.rmtree
        handles: list[io.TextIOWrapper] = []

        def opened_meanwhile(path: Path, *args, **kwargs) -> None:
            if Path(path).name == ".previous-run" and not handles:
                handles.append((Path(path) / "process-2" / "results" / "results.csv").open(encoding="utf-8"))
                self.addCleanup(handles[0].close)
            rmtree(path, *args, **kwargs)

        self.benchmark_code = MEASURING
        with mock.patch.object(shutil, "rmtree", opened_meanwhile):
            self.assertEqual(self.main("--label", "x", "--processes", "1", "--force"), 0)
        self.assertRegex(self.stderr.getvalue(), r"^\[run_suite\] warning: [^\n]*\n$")
        new = {name: data for name, data in snapshot(run).items() if not name.startswith(".previous-run/")}
        self.assertIn("run_info.json", new)
        self.assertEqual(self.main("--label", "x", "--force"), 2)  # still open: nowhere to set this run aside
        self.assertEqual({n: d for n, d in snapshot(run).items() if not n.startswith(".previous-run/")}, new)
        handles[0].close()
        self.benchmark_code = "raise SystemExit(1)"
        self.assertEqual(self.main("--label", "x", "--processes", "1", "--force"), 1)
        self.assertEqual(snapshot(run), new)

    def test_part_of_a_replaced_run_is_never_put_back(self) -> None:
        # Killed while it deleted the earlier run: the new run is complete, the earlier one is there in part.
        run = self.make_earlier_run()
        before = snapshot(run)
        fragment = run / ".previous-run" / "process-2" / "results"
        fragment.mkdir(parents=True)
        (fragment / "results.csv").write_text("algorithm\nolder\n", encoding="utf-8")
        self.benchmark_code = "raise SystemExit(1)"
        self.assertEqual(self.main("--label", "x", "--processes", "1", "--force"), 1)
        self.assertEqual(snapshot(run), before)

    def test_run_split_by_a_kill_is_put_together(self) -> None:
        # Killed halfway through setting a run aside, or through putting it back.
        run = self.make_earlier_run()
        before = snapshot(run)
        second = "process-2/results/results.csv"
        for moved, fragment in (
            (("run_info.json",), False),
            (("run.log", "run_info.json", "process-1"), False),
            (("run.log", "process-1"), False),  # run_info.json still in place: a split run that looks complete
            ((second,), False),
            (("run.log", "run_info.json", "process-1", "process-2"), False),
            (("run_info.json", second), True),  # and a replaced run that was never fully deleted
        ):
            with self.subTest(moved=moved, fragment=fragment):
                for name in moved:
                    destination = run / ".moving-run" / name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    (run / name).rename(destination)
                if fragment:
                    (run / ".previous-run").mkdir()
                    (run / ".previous-run" / "run.log").write_text("older", encoding="utf-8")
                self.benchmark_code = "raise SystemExit(1)"
                self.assertEqual(self.main("--label", "x", "--processes", "1", "--force"), 1)
                self.assertEqual(snapshot(run), before)

    def test_unusable_out_or_label_is_rejected_before_building(self) -> None:
        file = self.tmp / "file"
        file.touch()
        cases = [("--out", str(file)), ("--out", str(file), "--label", "x"), ("--out", str(file / "sub"))]
        cases.append(("--label", "a" * 300))
        if rs.IS_WINDOWS:  # "NUL" and a trailing space make a directory that nothing can be written into
            cases += [("--label", label) for label in ("a*b", "what?", "NUL", "x ", "...")]
        for options in cases:
            with self.subTest(options=options), mock.patch.object(rs, "build") as build:
                self.assertEqual(self.main(*options, defaults=("--skip-tests", "--pin", "none")), 2)
                build.assert_not_called()
                self.assertRegex(self.stderr.getvalue(), r"^\[run_suite\] [^\n]*\n$")
        self.assertFalse((self.tmp / "runs").exists())

    def test_dangling_link_given_as_out_is_left_alone(self) -> None:
        # For example runs/ that leads to a drive which is not connected just now.
        target, link = self.tmp / "drive", self.tmp / "link"
        target.mkdir()
        if rs.IS_WINDOWS:  # a junction needs no permission, unlike a symlink
            command = ["cmd", "/c", "mklink", "/J", str(link), str(target)]
            subprocess.run(command, check=True, capture_output=True)
        else:
            link.symlink_to(target, target_is_directory=True)
        target.rmdir()
        for options in ((), ("--label", "x")):
            with self.subTest(options=options):
                self.assertEqual(self.main("--out", str(link), *options), 2)
                self.assertTrue(os.path.lexists(link))

    def run_without_the_current_directory_setting(self) -> None:
        """main(), in an environment where nothing has set the Windows variable yet."""
        os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
        self.assertEqual(self.main("--label", "x"), 0)

    @unittest.skipUnless(rs.IS_WINDOWS, "Windows looks for programs in the current directory")
    def test_program_lying_in_the_current_directory_is_not_run(self) -> None:
        shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe", self.tmp / "planted-probe.exe")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.tmp)
        with mock.patch.dict(os.environ):
            self.run_without_the_current_directory_setting()
            with self.assertRaises(FileNotFoundError):
                subprocess.run(["planted-probe"], capture_output=True, check=False)
            # A path that the user names, as in --cc ./gcc, still works.
            for path in ("./planted-probe", ".\\planted-probe"):
                self.assertEqual(subprocess.run([path], capture_output=True, check=False).returncode, 0, path)

    @unittest.skipIf(rs.IS_WINDOWS, "the setting is for Windows only")
    def test_environment_is_left_alone_outside_windows(self) -> None:
        with mock.patch.dict(os.environ):
            self.run_without_the_current_directory_setting()
            self.assertNotIn("NoDefaultCurrentDirectoryInExePath", os.environ)

    def test_run_that_was_killed_is_recovered(self) -> None:
        # A run that could not clean up: the complete run is set aside, a partial one is in its place.
        run = self.make_earlier_run()
        before = snapshot(run)
        (run / ".previous-run").mkdir()
        for name in ("process-1", "process-2", "run.log", "run_info.json"):
            (run / name).rename(run / ".previous-run" / name)
        self.write_results("partial\n")
        self.assertEqual(self.main("--label", "x"), 2)
        self.benchmark_code = "raise SystemExit(1)"
        self.assertEqual(self.main("--label", "x", "--processes", "1", "--force"), 1)
        self.assertEqual(snapshot(run), before)

    def test_leftover_without_results_does_not_replace_the_run(self) -> None:
        # Killed just as it began to set the run aside: the directory is there, the results have not moved.
        run = self.make_earlier_run()
        before = snapshot(run)
        (run / ".previous-run").mkdir()
        self.benchmark_code = "raise SystemExit(1)"
        self.assertEqual(self.main("--label", "x", "--processes", "1", "--force"), 1)
        self.assertEqual(snapshot(run), before)

    def test_failed_build_or_test_stops_before_benchmarking(self) -> None:
        for tool, defaults in (
            ("cmake", ("--skip-tests", "--pin", "none")),
            ("ctest", ("--skip-build", "--pin", "none")),
        ):
            with self.subTest(tool=tool):
                self.tools = {tool: "raise SystemExit(1)"}
                self.assertEqual(self.main("--label", "x", defaults=defaults), 2)
                self.assertIn("refusing to benchmark", self.stderr.getvalue())
                self.assertEqual(self.benchmarks, [])
                self.assertFalse((self.tmp / "runs").exists())  # nor an empty directory

    @unittest.skipUnless(rs.pinnable_cpus(), "this platform cannot pin a process to a CPU")
    def test_benchmark_is_pinned_and_prioritised_and_this_process_restored(self) -> None:
        before = scheduling()
        cpus, priority = before
        tests = str(Path(__file__).resolve().parent)
        self.benchmark_code = f"import sys; sys.path.insert(0, {tests!r}); import json, test_run_suite as t"
        self.benchmark_code += "; print(json.dumps(t.scheduling()))"
        defaults = ("--skip-build", "--skip-tests", "--pin", str(cpus[-1]))
        self.assertEqual(self.main("--label", "x", "--processes", "1", defaults=defaults), 0)
        child_cpus, child_priority = json.loads((self.tmp / "runs" / "x" / "run.log").read_text(encoding="utf-8"))
        self.assertEqual(child_cpus, [cpus[-1]])
        if rs.IS_WINDOWS:
            self.assertEqual(child_priority, subprocess.HIGH_PRIORITY_CLASS)
        else:  # raising the priority needs a permission that the run may not have
            self.assertIn(child_priority, (priority, max(priority - 5, -20)))
        self.assertEqual(scheduling(), before)

    def test_process_count_below_one_is_rejected(self) -> None:
        self.assertEqual(self.main("--label", "x", "--processes", "0"), 2)
        self.assertIn("--processes", self.stderr.getvalue())

    def test_partial_file_of_a_benchmark_that_died_is_no_result(self) -> None:
        self.benchmark_code = (
            "import os; os.makedirs('results'); "
            "open('results/results.csv.part', 'w').write('algorithm\\nnew\\n'); raise SystemExit(1)"
        )
        self.assertEqual(self.main("--label", "x", "--processes", "1"), 1)
        self.assertEqual(self.main("--label", "x", "--processes", "1"), 1)  # needs no --force
        self.benchmark_code = MEASURING
        self.assertEqual(self.main("--label", "x", "--processes", "1"), 0)
        self.assertEqual(set(snapshot(self.tmp / "runs" / "x")), {"results/results.csv", "run.log", "run_info.json"})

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

    def test_directory_with_a_report_is_kept_unless_forced(self) -> None:
        run = self.tmp / "runs" / "x"
        run.mkdir(parents=True)
        (run / "report.html").write_text("a report", encoding="utf-8")
        self.assertEqual(self.main("--label", "x"), 2)
        self.assertEqual((run / "report.html").read_text(encoding="utf-8"), "a report")
        self.benchmark_code = "raise SystemExit(1)"  # nor does a forced run that measures nothing replace it
        self.assertEqual(self.main("--label", "x", "--force"), 1)
        self.assertEqual(snapshot(run), {"report.html": b"a report"})
        self.benchmark_code = MEASURING
        self.assertEqual(self.main("--label", "x", "--processes", "1", "--force"), 0)
        self.assertNotIn("report.html", snapshot(run))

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
            ("--algorithms", ("nope", "Quick", "quick,", ",quick", "quick, heap", "quick,quick", "all", "")),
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

    def test_chosen_algorithms_reach_the_benchmark(self) -> None:
        self.assertEqual(self.main("--label", "x", "--algorithms", "radix,quick"), 0)
        self.assertEqual(self.read_info()["benchmark_args"][-2:], ["--algorithms", "radix,quick"])

        self.assertEqual(self.main("--label", "y"), 0)
        self.assertNotIn("--algorithms", self.read_info("y")["benchmark_args"])

    def test_limits_match_the_benchmark_sources(self) -> None:
        source = Path(__file__).resolve().parents[1] / "src"
        generator = (source / "data" / "generator.c").read_text(encoding="utf-8")
        body = generator.split("dataset_type_name(DatasetType type) {", 1)[1].split("\n}", 1)[0]
        names = re.findall(r'return "(\w+)";', body)
        self.assertEqual(sorted(rs.DATASETS), sorted(set(names) - {"unknown"}))
        registry = (source / "sorting" / "registry.c").read_text(encoding="utf-8")
        self.assertEqual(list(rs.ALGORITHMS), re.findall(r'^    \{"(\w+)", ', registry, re.MULTILINE))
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
