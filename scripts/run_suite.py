"""Build, test and run the sorting benchmark reproducibly, then record the environment.

One command that behaves the same on Windows, Linux and WSL:

    python scripts/run_suite.py --profile quick
    python scripts/run_suite.py --profile academic --label my-laptop --report

Steps: configure+build with CMake -> ctest (unit + golden counters) -> collect
environment metadata -> run ./benchmark pinned to one CPU at raised priority ->
write runs/<label>/{process-N/results/*.csv, run.log, run_info.json} (results/*.csv
directly with one process).

Only the Python standard library is required.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import ntpath
import os
import platform
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterator

PROJECT_ROOT = Path(__file__).resolve().parents[1]
IS_WINDOWS = os.name == "nt"
SCHEMA_VERSION = 1
OS_DISPLAY = {"windows": "Windows", "linux": "Linux", "wsl": "WSL", "macos": "macOS"}

# Same seed and sizes across platforms => counters must match exactly.
# Repetitions are per process. The report needs at least 3 processes to tell a time difference from noise.
PROFILES: dict[str, dict[str, Any]] = {
    "smoke": {"sizes": "100,1000", "processes": 1, "repetitions": 5, "dataset": "all", "skip_quadratic_after": 10000},
    "quick": {
        "sizes": "100,1000,10000",
        "processes": 5,
        "repetitions": 5,
        "dataset": "all",
        "skip_quadratic_after": 10000,
    },
    "academic": {
        "sizes": "100,1000,10000,100000",
        "processes": 5,
        "repetitions": 10,
        "dataset": "all",
        "skip_quadratic_after": 10000,
    },
}

# What the benchmark accepts (src/main.c, src/data/generator.c, src/sorting/registry.c); a test compares them.
INT_MAX = 2**31 - 1
UINT32_MAX = 2**32 - 1
MAX_SIZES = 32
DATASETS = (
    "random",
    "sorted",
    "reversed",
    "nearly_sorted",
    "few_unique",
    "organ_pipe",
    "sawtooth",
    "zipf",
    "wide_range",
    "all",
)
ALGORITHMS = (
    "bubble",
    "selection",
    "insertion",
    "quick",
    "quick_naive",
    "merge",
    "heap",
    "radix",
    "shell",
    "qsort",
    "std_sort",
    "std_stable_sort",
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def run_capture(cmd: list[str], cwd: Path | None = None, timeout: float = 20.0) -> str | None:
    """Run a short command and return stripped stdout, or None on any failure."""
    try:
        # UTF-8 and not the code page: git prints UTF-8 on Windows too.
        proc = subprocess.run(
            cmd, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def echo(text: str) -> None:
    """Write to stdout; a character that it cannot show becomes "?" instead of ending the run."""
    try:
        sys.stdout.write(text)
    except UnicodeEncodeError:
        sys.stdout.write(text.encode(sys.stdout.encoding, "replace").decode(sys.stdout.encoding))


def log(message: str) -> None:
    echo(f"[run_suite] {message}\n")
    sys.stdout.flush()


def read_text(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


# ---------------------------------------------------------------------------
# environment description
# ---------------------------------------------------------------------------
def detect_wsl() -> bool:
    version = read_text("/proc/version") or ""
    return "microsoft" in version.lower()


def os_tag() -> str:
    if IS_WINDOWS:
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "wsl" if detect_wsl() else "linux"


def cpu_model() -> str | None:
    if IS_WINDOWS:
        try:
            import winreg

            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            return str(value).strip()
        except OSError:
            return platform.processor() or None
    cpuinfo = read_text("/proc/cpuinfo") or ""
    match = re.search(r"^model name\s*:\s*(.+)$", cpuinfo, re.MULTILINE)
    if match:
        return match.group(1).strip()
    if sys.platform == "darwin":
        return run_capture(["sysctl", "-n", "machdep.cpu.brand_string"])
    return platform.processor() or None


def total_memory_bytes() -> int | None:
    if IS_WINDOWS:
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
            return int(status.ullTotalPhys)
        return None
    if sys.platform == "darwin":
        size = run_capture(["sysctl", "-n", "hw.memsize"]) or ""
        return int(size) if re.fullmatch(r"[0-9]+", size) else None
    meminfo = read_text("/proc/meminfo") or ""
    match = re.search(r"^MemTotal:\s+(\d+)\s+kB", meminfo, re.MULTILINE)
    return int(match.group(1)) * 1024 if match else None


def os_description() -> str:
    if IS_WINDOWS:
        return platform.platform()
    pretty = re.search(r'^PRETTY_NAME="?([^"\n]+)"?', read_text("/etc/os-release") or "", re.MULTILINE)
    return pretty.group(1) if pretty else platform.platform()


def power_info() -> dict[str, Any]:
    """Frequency-scaling policy: a big source of run-to-run drift."""
    info: dict[str, Any] = {}
    if IS_WINDOWS:
        scheme = run_capture(["powercfg", "/getactivescheme"])
        if scheme:
            info["windows_power_scheme"] = scheme
    else:
        governor = read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
        if governor:
            info["linux_governor"] = governor.strip()
        elif detect_wsl():
            info["note"] = "WSL2 guest: CPU frequency/governor is controlled by the Windows host"
    return info


def git_info() -> dict[str, Any]:
    commit = run_capture(["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT)
    if commit is None:
        return {}
    status = run_capture(["git", "status", "--porcelain"], cwd=PROJECT_ROOT) or ""
    return {
        "commit": commit,
        "branch": run_capture(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=PROJECT_ROOT),
        "dirty": bool(status),
    }


def cmake_cache_entry(build_dir: Path, name: str) -> tuple[str, str] | None:
    """(type, value) of a CMake cache variable, or None if it is not there."""
    cache = read_text(str(build_dir / "CMakeCache.txt")) or ""
    match = re.search(rf"^{re.escape(name)}:([A-Z]+)=(.*)$", cache, re.MULTILINE)
    return (match.group(1), match.group(2).strip()) if match else None


def cmake_cache_value(build_dir: Path, name: str) -> str | None:
    entry = cmake_cache_entry(build_dir, name)
    return entry[1] if entry else None


def compiler_family(banner: str) -> str | None:
    """Return "gcc" or "clang" from --version output, or None. The driver may be called cc or c++."""
    banner = banner.lower()
    if "clang" in banner:
        return "clang"
    return "gcc" if re.search(r"free software foundation|^\S*(gcc|g\+\+)", banner) else None


def compiler_info(build_dir: Path, language: str = "C") -> dict[str, Any]:
    """Describe the compiler CMake uses for a language ("C" or "CXX")."""
    cc = cmake_cache_value(build_dir, f"CMAKE_{language}_COMPILER")
    # No directory: run_info.json ends up in the report, and a path can hold the user name.
    # ntpath splits on both "\\" and "/", on every OS.
    info: dict[str, Any] = {"executable": ntpath.basename(cc) if cc else None}
    if not cc:
        return info
    banner = run_capture([cc, "--version"]) or ""
    info["banner"] = banner.splitlines()[0] if banner else None
    info["target"] = run_capture([cc, "-dumpmachine"])
    info["version"] = run_capture([cc, "-dumpfullversion"]) or run_capture([cc, "-dumpversion"])
    info["id"] = compiler_family(banner) or Path(info["executable"]).stem
    if info["id"] == "clang":  # its -dumpversion may report the emulated GCC version
        version_match = re.search(r"version\s+([\d.]+)", banner)
        if version_match:
            info["version"] = version_match.group(1)
    return info


# ---------------------------------------------------------------------------
# CPU pinning / priority
# ---------------------------------------------------------------------------
def windows_cpu_sets() -> list[tuple[int, int, int]] | None:
    """Return (logical_index, core_index, efficiency_class) per logical CPU, or None."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    fn = kernel32.GetSystemCpuSetInformation
    fn.restype = wintypes.BOOL
    fn.argtypes = [ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG), wintypes.HANDLE, wintypes.ULONG]
    needed = wintypes.ULONG(0)
    fn(None, 0, ctypes.byref(needed), None, 0)
    if needed.value == 0:
        return None
    buffer = ctypes.create_string_buffer(needed.value)
    if not fn(buffer, needed, ctypes.byref(needed), None, 0):
        return None
    raw, offset, cpus = buffer.raw, 0, []
    while offset + 19 <= needed.value:
        size, kind = struct.unpack_from("<II", raw, offset)
        if size == 0:
            break
        if kind == 0:  # CpuSetInformation
            cpus.append((raw[offset + 14], raw[offset + 15], raw[offset + 18]))
        offset += size
    return cpus or None


def pinnable_cpus() -> list[int]:
    """Logical CPUs this process can be pinned to; empty where the platform has no CPU affinity (macOS)."""
    if IS_WINDOWS:
        return list(range(min(os.cpu_count() or 1, 64)))  # an affinity mask covers one group of 64 CPUs
    if hasattr(os, "sched_getaffinity") and hasattr(os, "sched_setaffinity"):
        return sorted(os.sched_getaffinity(0))
    return []


def choose_pin_cpu(mode: str) -> tuple[int | None, str]:
    """Pick the CPU to pin to. Returns (cpu or None, human reason); raises ValueError for an unusable mode."""
    if mode == "none":
        return None, "pinning disabled"
    allowed = pinnable_cpus()
    if mode != "auto":
        if not re.fullmatch(r"[0-9]+", mode):
            raise ValueError(f"--pin must be auto, none or a logical CPU index, not {mode!r}")
        if not allowed:
            raise ValueError(f"--pin {mode}: this platform cannot pin a process to a CPU; use --pin none")
        if int(mode) not in allowed:
            raise ValueError(f"--pin {mode}: CPU {mode} is not available (available: {', '.join(map(str, allowed))})")
        return int(mode), "chosen explicitly with --pin"

    if IS_WINDOWS:
        try:
            cpus = windows_cpu_sets()
        except (OSError, AttributeError, struct.error):
            cpus = None
        if cpus:
            best = max(eff for _, _, eff in cpus)
            firsts: dict[int, int] = {}
            for logical, core, eff in sorted(cpus):
                if eff == best and core not in firsts:
                    firsts[core] = logical
            candidates = [logical for _, logical in sorted(firsts.items())]
            pick = next((c for c in candidates if c != 0), candidates[0])
            hybrid = len({eff for _, _, eff in cpus}) > 1
            why = (
                "first thread of a performance core (hybrid CPU: avoids E-cores)"
                if hybrid
                else "first thread of a core, skipping CPU 0"
            )
            return pick, why
        return None, "could not read CPU topology; pinning skipped (use --pin N)"

    if not allowed:
        return None, "this platform cannot pin a process to a CPU"
    perf = read_text("/sys/devices/cpu_core/cpus")  # native Linux on Intel hybrid CPUs
    if perf:
        wanted: set[int] = set()
        for part in perf.strip().split(","):
            low, _, high = part.partition("-")
            wanted.update(range(int(low), int(high or low) + 1))
        pool = [c for c in allowed if c in wanted and c != 0] or [c for c in allowed if c in wanted]
        if pool:
            return pool[0], "performance core of a hybrid CPU"
    others = [c for c in allowed if c != 0]
    if others:
        return others[0], "lowest allowed CPU except 0 (topology unknown; use --pin N to override)"
    return None, "no CPU available to pin"


class WindowsAffinity:
    """Set this process' affinity so the benchmark child inherits it; restore on exit."""

    def __init__(self, cpu: int) -> None:
        import ctypes
        from ctypes import wintypes

        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        self.k32.GetCurrentProcess.restype = wintypes.HANDLE
        self.k32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
        self.k32.SetProcessAffinityMask.restype = wintypes.BOOL
        self.k32.GetProcessAffinityMask.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(ctypes.c_size_t),
            ctypes.POINTER(ctypes.c_size_t),
        ]
        self.cpu = cpu
        self.process = self.k32.GetCurrentProcess()
        self.previous = ctypes.c_size_t(0)
        system = ctypes.c_size_t(0)
        self.k32.GetProcessAffinityMask(self.process, ctypes.byref(self.previous), ctypes.byref(system))

    def __enter__(self) -> bool:
        return bool(self.k32.SetProcessAffinityMask(self.process, 1 << self.cpu))

    def __exit__(self, *exc: object) -> None:
        if self.previous.value:
            self.k32.SetProcessAffinityMask(self.process, self.previous.value)


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------
def pick_generator() -> str | None:
    if shutil.which("ninja"):
        return "Ninja"
    if IS_WINDOWS:
        # CMake refuses "MinGW Makefiles" when sh.exe is on PATH and vice versa.
        return "MSYS Makefiles" if shutil.which("sh") else "MinGW Makefiles"
    return None


def matching_cxx(cc: str) -> str | None:
    """C++ driver of the same toolchain as a GCC or Clang C driver, or None for any other name.

    Keeps the directory, target prefix, version suffix and extension: /usr/bin/gcc-14 -> /usr/bin/g++-14.
    """
    match = re.fullmatch(r"(|.*[-/\\])(gcc|clang)(-?\d[\d.]*)?(\.exe)?", cc, re.IGNORECASE)
    if not match:
        return None
    prefix, driver, version, extension = match.groups(default="")
    return prefix + {"gcc": "g++", "clang": "clang++"}[driver.lower()] + version + extension


def discard_stale_cache(build_dir: Path, compilers: dict[str, str]) -> None:
    """Start the build directory afresh if it was configured with other compilers than these.

    When a compiler changes, CMake deletes its cache but restores only the variables that changed.
    Switching just the C++ compiler would silently reset the C compiler to CMake's default.
    The cache of another project is left as it is, for CMake to report.
    """
    source = cmake_cache_value(build_dir, "CMAKE_HOME_DIRECTORY")
    try:
        # samefile, because one directory has many spellings: case, separators, symlinks.
        if source and not os.path.samefile(source, PROJECT_ROOT):
            return
    except OSError:  # that directory is not there, so it is not this one
        return

    def location(compiler: str) -> str:
        directory, name = os.path.split(shutil.which(compiler) or compiler)
        return os.path.normcase(os.path.join(os.path.realpath(directory), name))

    change = None
    for variable in ("CMAKE_C_COMPILER", "CMAKE_CXX_COMPILER"):
        kind, cached = cmake_cache_entry(build_dir, variable) or ("", "")
        compiler = compilers.get(variable)
        if cached and compiler and location(cached) != location(compiler):
            change = f"{variable} changes from {cached} to {compiler}"
        elif cached and not compiler and kind != "FILEPATH":
            # CMake stores what it found itself as FILEPATH, so an earlier run chose this one with -D.
            change = f"{variable} changes from {cached} to CMake's own choice"
    if change:
        log(f"{change}: configuring {build_dir} from scratch")
        (build_dir / "CMakeCache.txt").unlink()
        shutil.rmtree(build_dir / "CMakeFiles", ignore_errors=True)


def choose_compilers(args: argparse.Namespace) -> dict[str, str]:
    """CMake variables that select the compilers; raises ValueError for a compiler with arguments."""
    cc = args.cc or os.environ.get("CC") or ("gcc" if shutil.which("gcc") else "clang")
    cxx = args.cxx or os.environ.get("CXX") or matching_cxx(cc)
    compilers = {"CMAKE_C_COMPILER": cc}
    if cxx:  # otherwise CMake looks for a C++ compiler itself
        compilers["CMAKE_CXX_COMPILER"] = cxx
    for variable, compiler in compilers.items():
        # CMake splits "ccache gcc" only when it reads CC or CXX itself, not in a -D value.
        if re.search(r"[\s;]", compiler) and not shutil.which(compiler):
            raise ValueError(
                f"{compiler!r} is not a program. Compiler arguments are not supported; to use ccache, name only "
                f"the compiler and set the environment variable {variable}_LAUNCHER=ccache"
            )
    return compilers


def build(args: argparse.Namespace, build_dir: Path, compilers: dict[str, str]) -> None:
    discard_stale_cache(build_dir, compilers)
    configure = ["cmake", "-S", str(PROJECT_ROOT), "-B", str(build_dir)]
    configure += [f"-D{variable}={compiler}" for variable, compiler in compilers.items()]
    if not (build_dir / "CMakeCache.txt").exists():
        generator = args.generator or pick_generator()
        if generator:
            configure += ["-G", generator]
    log("configure: " + " ".join(configure))
    subprocess.run(configure, check=True)
    log("build")
    subprocess.run(["cmake", "--build", str(build_dir), "--parallel"], check=True)


def run_tests(build_dir: Path) -> None:
    log("ctest (unit tests + golden counters + smoke)")
    subprocess.run(["ctest", "--test-dir", str(build_dir), "--output-on-failure"], check=True)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--profile", choices=sorted(PROFILES), default="quick")
    p.add_argument("--seed", default="42")
    p.add_argument("--processes", type=int, help="how many times to start the benchmark (default: 5; smoke: 1)")
    p.add_argument("--repetitions", help="repetitions in each process")
    p.add_argument("--sizes", help="comma-separated sizes (overrides profile)")
    p.add_argument("--dataset", help="dataset type: " + ", ".join(DATASETS))
    p.add_argument("--algorithms", help="comma-separated algorithms (default: all): " + ", ".join(ALGORITHMS))
    p.add_argument("--skip-quadratic-after", dest="skip_quadratic_after")
    p.add_argument("--label", help="run directory name under --out (default: OS, compiler and time)")
    p.add_argument("--force", action="store_true", help="write into the run directory even if it already holds a run")
    p.add_argument("--out", type=Path, default=PROJECT_ROOT / "runs")
    p.add_argument("--build-dir", type=Path)
    p.add_argument("--cc", help="C compiler (default: $CC, then gcc, then clang)")
    p.add_argument("--cxx", help="C++ compiler (default: $CXX, then the one matching a gcc or clang C compiler)")
    p.add_argument("--generator", help="CMake generator (default: Ninja, else a Makefiles flavour)")
    p.add_argument("--pin", default="auto", help="auto (default), none, or a logical CPU index")
    p.add_argument("--no-priority", action="store_true", help="do not raise process priority")
    p.add_argument("--skip-build", action="store_true", help="reuse an existing build directory")
    p.add_argument("--skip-tests", action="store_true", help="do not run ctest before benchmarking")
    p.add_argument("--report", action="store_true", help="build the HTML report for this run afterwards")
    return p.parse_args()


def parse_number(option: str, text: str, low: int, high: int) -> int:
    """A number as the benchmark reads it: plain decimal digits, without sign, spaces or underscores."""
    # Counting the digits first keeps int() away from huge numbers, which newer Pythons refuse to convert.
    if re.fullmatch(r"[0-9]+", text) and len(text.lstrip("0")) <= len(str(high)) and low <= int(text) <= high:
        return int(text)
    raise ValueError(f"{option} must be a whole number from {low} to {high}, not {text!r}")


def check_sizes(text: str) -> None:
    sizes = [parse_number("--sizes values", size, 1, INT_MAX) for size in text.split(",")]
    if len(sizes) > MAX_SIZES:
        raise ValueError(f"--sizes takes at most {MAX_SIZES} sizes, not {len(sizes)}")
    repeated = next((size for size in sizes if sizes.count(size) > 1), None)
    if repeated is not None:
        raise ValueError(f"--sizes must all differ, but {repeated} is repeated")


def check_algorithms(text: str) -> None:
    names = text.split(",")
    for name in names:
        if name not in ALGORITHMS:
            raise ValueError(f"--algorithms takes names from {', '.join(ALGORITHMS)}, not {name!r}")
        if names.count(name) > 1:
            raise ValueError(f"--algorithms must all differ, but {name} is repeated")


def choose_workload(args: argparse.Namespace) -> dict[str, Any]:
    """The seed and the profile with the options that override it; raises ValueError for an unusable option."""
    workload = {"seed": parse_number("--seed", args.seed, 0, UINT32_MAX), **PROFILES[args.profile]}
    if args.processes is not None:
        if args.processes < 1:
            raise ValueError("--processes must be at least 1")
        workload["processes"] = args.processes
    if args.repetitions is not None:
        workload["repetitions"] = parse_number("--repetitions", args.repetitions, 1, INT_MAX)
    if args.sizes is not None:
        check_sizes(args.sizes)
        workload["sizes"] = args.sizes
    if args.dataset is not None:
        if args.dataset not in DATASETS:
            raise ValueError(f"--dataset must be one of {', '.join(DATASETS)}, not {args.dataset!r}")
        workload["dataset"] = args.dataset
    if args.algorithms is not None:
        check_algorithms(args.algorithms)
        workload["algorithms"] = args.algorithms
    if args.skip_quadratic_after is not None:
        workload["skip_quadratic_after"] = parse_number("--skip-quadratic-after", args.skip_quadratic_after, 0, INT_MAX)
    return workload


RESULT_FILES = ("results/results.csv", "results/summary.csv")
PART_FILES = tuple(f"{name}.part" for name in RESULT_FILES)  # what the benchmark writes until it ends
RUN_FILES = ("run.log", "run_info.json", "run_info.json.part", "report.html")
PREVIOUS = ".previous-run"  # the whole earlier run, while a new one is measured
MOVING = ".moving-run"  # files on their way to or from PREVIOUS; the rest of that run is in run_dir


def process_dirs(run_dir: Path) -> list[Path]:
    """Directories in run_dir where the benchmark ran: run_dir itself and process-N."""
    return [run_dir, *(p for p in run_dir.glob("process-*") if re.fullmatch("[0-9]+", p.name[8:]) and p.is_dir())]


def has_rows(run_dir: Path) -> bool:
    """Whether any result file of a run holds more than its header."""
    for path in (directory / name for directory in process_dirs(run_dir) for name in RESULT_FILES):
        if path.exists():
            with path.open(encoding="utf-8", errors="replace") as handle:
                if sum(1 for _ in handle) > 1:
                    return True
    return False


def has_results(run_dir: Path) -> bool:
    """Whether a run is worth keeping: it has a result row or a report."""
    return (run_dir / "report.html").is_file() or has_rows(run_dir)


def holds_data(run_dir: Path) -> bool:
    """Whether run_dir holds anything worth keeping: a result row, a report, or a file this script does not write.

    A run that failed at once leaves only a log, run_info.json and at most a header in the CSV files.
    """
    written = {run_dir / name for name in RUN_FILES}
    for directory in process_dirs(run_dir):
        written |= {directory, directory / "results", *(directory / name for name in RESULT_FILES + PART_FILES)}
    return any(path not in written for path in run_dir.rglob("*")) or has_results(run_dir)


class MoveError(OSError):
    """A file of a run could not be moved."""


def swap_ctrl_c_handler(handler: Any) -> Any:
    """Handle Ctrl+C with handler from now on and return the earlier one, or None if nothing was changed.

    Only the main thread can do this, and a handler that Python did not install (None) cannot be put back.
    """
    if threading.current_thread() is not threading.main_thread() or signal.getsignal(signal.SIGINT) is None:
        return None
    return signal.signal(signal.SIGINT, handler)


@contextlib.contextmanager
def ctrl_c_held() -> Iterator[None]:
    """Hold Ctrl+C back until the block is done, so that files are never left half moved.

    An exception from it could strike between a move and the note of that move, or skip the cleanup.
    """
    pressed: list[int] = []
    earlier = swap_ctrl_c_handler(lambda number, frame: pressed.append(number))
    try:
        yield
    finally:
        if earlier is not None:
            swap_ctrl_c_handler(earlier)
    if pressed:
        signal.raise_signal(signal.SIGINT)  # now it reaches the earlier handler


def move_run(source: Path, target: Path) -> None:
    """Move the files that this script writes. Directories left empty are removed; other files stay.

    All or nothing: when a move fails, the moves already made are undone. A run split over two places
    would later be taken for a complete one, and the rest of it deleted.
    """
    moved: list[tuple[Path, Path]] = []
    made: list[Path] = []  # directories that did not exist before, parents first
    try:
        for directory in process_dirs(source):
            for name in RESULT_FILES + PART_FILES + (RUN_FILES if directory == source else ()):
                if (directory / name).is_file():
                    destination = target / (directory / name).relative_to(source)
                    made += [d for d in reversed([destination.parent, *destination.parent.parents]) if not d.exists()]
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    (directory / name).replace(destination)
                    moved.append((directory / name, destination))
            for empty in (directory / "results", directory):
                if empty != source and empty.is_dir() and not any(empty.iterdir()):
                    empty.rmdir()
    except OSError as exc:
        for original, destination in reversed(moved):
            with contextlib.suppress(OSError):  # put back as many as possible
                original.parent.mkdir(parents=True, exist_ok=True)
                destination.replace(original)
        for directory in reversed(made):
            with contextlib.suppress(OSError):
                directory.rmdir()
        raise MoveError(str(exc)) from exc


def rename_run(source: Path, target: Path) -> None:
    """Rename a directory that holds a whole run: the one step that makes it PREVIOUS, or ends that."""
    try:
        source.replace(target)
    except OSError as exc:
        raise MoveError(str(exc)) from exc


def merge_back(run_dir: Path) -> None:
    """Return the files in MOVING to run_dir, which holds the rest of the same run."""
    moving = run_dir / MOVING
    if moving.exists():
        move_run(moving, run_dir)
        shutil.rmtree(moving, ignore_errors=True)


def delete_previous_run(run_dir: Path) -> None:
    """Delete an earlier run that is not wanted any more; if that fails, only warn."""
    try:
        shutil.rmtree(run_dir / PREVIOUS)
    except OSError as exc:
        print(f"[run_suite] warning: could not delete the earlier run: {exc}", file=sys.stderr)


def settle(run_dir: Path) -> bool:
    """Make run_dir hold one run again after one that stopped early; True if the earlier run was put back.

    A run writes run_info.json when it is complete. Beside that file, PREVIOUS is only a leftover,
    perhaps half deleted, and must not be put back.
    """
    merge_back(run_dir)
    previous = run_dir / PREVIOUS
    if not previous.exists():
        return False
    if not (run_dir / "run_info.json").exists() and has_results(previous):
        restore_previous_run(run_dir)
        return True
    delete_previous_run(run_dir)
    return False


@ctrl_c_held()
def set_previous_run_aside(run_dir: Path) -> None:
    settle(run_dir)
    moving = run_dir / MOVING
    move_run(run_dir, moving)
    if moving.exists():
        try:
            rename_run(moving, run_dir / PREVIOUS)
        except MoveError:
            merge_back(run_dir)
            raise


@ctrl_c_held()
def restore_previous_run(run_dir: Path) -> None:
    """Put the earlier run back in place of whatever the new one wrote."""
    with tempfile.TemporaryDirectory(dir=run_dir) as discarded:
        move_run(run_dir, Path(discarded))
    # The new files are gone, so from here on both places hold parts of one run.
    rename_run(run_dir / PREVIOUS, run_dir / MOVING)
    merge_back(run_dir)


def keep_after_interrupt(run_dir: Path | None) -> str:
    """Tidy up after Ctrl+C and say what was kept.

    An earlier run with results wins over a partial new one: stopping a run must not cost a finished one.
    """
    if run_dir is None:
        return "no results were changed"
    if settle(run_dir):
        return "the earlier run is kept"
    return f"the results in {run_dir} are kept" if has_results(run_dir) else "there are no results to keep"


def check_writable(directory: Path) -> None:
    """Raise OSError if files cannot be written into directory; leave nothing behind."""
    # lexists, because a link or junction that leads nowhere is there and must not be removed. Deepest first.
    missing = [d for d in (directory, *directory.parents) if not os.path.lexists(d)]
    try:
        directory.mkdir(parents=True, exist_ok=True)
        # On Windows mkdir also accepts names, such as "NUL" or "x ", that no file can be written into.
        probe = directory / f".write-test-{os.getpid()}"
        probe.touch()
        probe.unlink()
    finally:
        for made in missing:
            with contextlib.suppress(OSError):
                made.rmdir()


def run_dir_is_usable(run_dir: Path, force: bool) -> bool:
    """Whether results may be written to run_dir; explain on stderr when not."""
    if not run_dir.exists():
        return True
    if not run_dir.is_dir():
        print(f"[run_suite] {run_dir} is not a directory. Choose another --label.", file=sys.stderr)
        return False
    for path in run_dir.glob("process-*"):
        if re.fullmatch("[0-9]+", path.name[8:]) and not path.is_dir():
            print(f"[run_suite] {path} is not a directory. Choose another --label.", file=sys.stderr)
            return False
    if force or not holds_data(run_dir):
        return True
    print(
        f"[run_suite] {run_dir} already holds a run. Choose another --label, or pass --force to overwrite it.",
        file=sys.stderr,
    )
    return False


def main() -> int:
    if IS_WINDOWS:
        # Or a cmake.exe or git.exe lying in the current directory runs instead of the installed one.
        os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")
    args = parse_args()
    args.run_dir = None  # set once an earlier run may have been set aside
    try:
        try:
            return run_suite(args)
        except KeyboardInterrupt:
            # A second Ctrl+C must not cut the tidying short, nor end it in a traceback. Ignored until the exit.
            swap_ctrl_c_handler(signal.SIG_IGN)
            print(f"[run_suite] interrupted; {keep_after_interrupt(args.run_dir)}", file=sys.stderr)
            return 130
    except MoveError as exc:
        left = next((d for d in (args.run_dir / MOVING, args.run_dir / PREVIOUS) if d.exists()), None)
        where = ""
        if left and not (args.run_dir / "run_info.json").exists():  # else it is a replaced run
            where = f" The earlier run is still in {left}; the next run with --force puts it back."
        print(
            f"[run_suite] cannot move the files of the run (close what has them open): {exc}.{where}", file=sys.stderr
        )
        return 2


def run_suite(args: argparse.Namespace) -> int:
    # Check everything that can be checked before spending time on the build.
    try:
        workload = choose_workload(args)
        pin_cpu, pin_reason = choose_pin_cpu(args.pin)
        compilers = {} if args.skip_build else choose_compilers(args)
    except ValueError as exc:
        print(f"[run_suite] {exc}", file=sys.stderr)
        return 2
    try:
        if args.label and not run_dir_is_usable(args.out / args.label, args.force):
            return 2
        # Without --label the directory is named after the compiler, so only --out can be checked here.
        check_writable(args.out / args.label if args.label else args.out)
    except OSError as exc:
        print(f"[run_suite] cannot write results (check --out and --label): {exc}", file=sys.stderr)
        return 2

    build_dir = args.build_dir or PROJECT_ROOT / "build" / f"suite-{os_tag()}-{Path(args.cc or 'cc').stem}"
    # Absolute, because the benchmark runs with the run directory as its working directory.
    build_dir = Path(os.path.abspath(build_dir))
    try:
        if not args.skip_build:
            build(args, build_dir, compilers)
        if not args.skip_tests:
            run_tests(build_dir)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        print(f"[run_suite] build/test step failed: {exc}", file=sys.stderr)
        print("[run_suite] refusing to benchmark a broken build.", file=sys.stderr)
        return 2

    binary = build_dir / ("benchmark.exe" if IS_WINDOWS else "benchmark")
    if not binary.exists():
        print(f"[run_suite] benchmark binary not found: {binary}", file=sys.stderr)
        return 2

    compiler, cxx_compiler = compiler_info(build_dir), compiler_info(build_dir, "CXX")
    if {compiler.get("id"), cxx_compiler.get("id")} == {"gcc", "clang"}:
        # Printed only here, never saved, so the full paths are shown.
        cc, cxx = (cmake_cache_value(build_dir, f"CMAKE_{language}_COMPILER") for language in ("C", "CXX"))
        print(
            f"[run_suite] warning: C is compiled with {compiler['id']} ({cc}) but C++ with "
            f"{cxx_compiler['id']} ({cxx}): std_sort and std_stable_sort are not comparable "
            "with the C algorithms. Use --cxx to choose the C++ compiler.",
            file=sys.stderr,
        )
    started = dt.datetime.now().astimezone()
    label = args.label or "-".join(
        [os_tag(), f"{compiler.get('id') or 'cc'}{compiler.get('version') or ''}", started.strftime("%Y%m%d-%H%M%S")]
    )
    run_dir = args.out / label
    if not run_dir_is_usable(run_dir, args.force):
        return 2
    run_dir.mkdir(parents=True, exist_ok=True)
    args.run_dir = run_dir
    set_previous_run_aside(run_dir)

    bench_args = [
        "--seed",
        str(workload["seed"]),
        "--repetitions",
        str(workload["repetitions"]),
        "--sizes",
        str(workload["sizes"]),
        "--dataset",
        str(workload["dataset"]),
        "--skip-quadratic-after",
        str(workload["skip_quadratic_after"]),
    ]
    if "algorithms" in workload:
        bench_args += ["--algorithms", workload["algorithms"]]

    info: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "label": label,
        "display_name": f"{OS_DISPLAY[os_tag()]} · {compiler.get('id')} {compiler.get('version')}",
        "started_at": started.isoformat(timespec="seconds"),
        "profile": args.profile,
        "benchmark_args": bench_args,
        "processes": workload["processes"],
        "cmake": {
            "build_type": cmake_cache_value(build_dir, "CMAKE_BUILD_TYPE"),
            "generator": cmake_cache_value(build_dir, "CMAKE_GENERATOR"),
            "strict": cmake_cache_value(build_dir, "SB_STRICT"),
            "sanitize": cmake_cache_value(build_dir, "SB_SANITIZE"),
        },
        "compiler": compiler,
        "cxx_compiler": cxx_compiler,
        "system": {
            "os_tag": os_tag(),
            "os": os_description(),
            "kernel": platform.release(),
            "machine": platform.machine(),
            "is_wsl": detect_wsl(),
            "cpu_model": cpu_model(),
            "logical_cpus": os.cpu_count(),
            "memory_bytes": total_memory_bytes(),
            "power": power_info(),
            "python": platform.python_version(),
        },
        "git": git_info(),
        "skip_build": args.skip_build,  # if true, the program may be older than the commit in "git"
        "pinning": {"mode": args.pin, "cpu": pin_cpu, "reason": pin_reason},
    }

    log(f"run dir: {run_dir}")
    log(f"pinning: cpu={pin_cpu} ({pin_reason})")
    command = [str(binary)] + bench_args
    popen_kwargs: dict[str, Any] = {}
    priority_note = "unchanged"
    if IS_WINDOWS:
        if not args.no_priority:
            popen_kwargs["creationflags"] = subprocess.HIGH_PRIORITY_CLASS  # type: ignore[attr-defined]
            priority_note = "HIGH_PRIORITY_CLASS"
    else:

        def prepare_child() -> None:
            if pin_cpu is not None:
                os.sched_setaffinity(0, {pin_cpu})
            if not args.no_priority:
                try:
                    os.nice(-5)
                except OSError:
                    pass  # needs CAP_SYS_NICE; the run continues at normal priority

        if not args.no_priority:
            priority_note = "nice -5 requested (applied only when permitted)"
        popen_kwargs["preexec_fn"] = prepare_child

    start = time.perf_counter()
    affinity = WindowsAffinity(pin_cpu) if (IS_WINDOWS and pin_cpu is not None) else None
    try:
        if affinity is not None and not affinity.__enter__():
            log("could not set process affinity; continuing unpinned")
            info["pinning"]["cpu"] = None
        with (run_dir / "run.log").open("w", encoding="utf-8", newline="\n") as log_file:
            exit_code = 0
            for number in range(1, workload["processes"] + 1):
                cwd = run_dir
                if workload["processes"] > 1:
                    cwd = run_dir / f"process-{number}"
                    cwd.mkdir(exist_ok=True)
                    log(f"process {number} of {workload['processes']}")
                proc = subprocess.Popen(
                    command,
                    cwd=cwd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    encoding="utf-8",
                    errors="replace",
                    **popen_kwargs,
                )
                assert proc.stdout is not None
                try:
                    for line in proc.stdout:
                        echo(line)
                        log_file.write(line)
                    exit_code = proc.wait()
                except BaseException:
                    proc.kill()  # or it keeps running, and writing into the run directory
                    proc.wait()
                    raise
                finally:
                    proc.stdout.close()
                if exit_code == (0xC000013A if IS_WINDOWS else -signal.SIGINT):
                    # Ctrl+C reaches the benchmark too, which can die before this process has noticed.
                    swap_ctrl_c_handler(signal.SIG_IGN)  # its own may still be on the way
                    raise KeyboardInterrupt
                if exit_code != 0:
                    break
    finally:
        if affinity is not None:
            affinity.__exit__()

    if exit_code != 0 and has_results(run_dir / PREVIOUS) and not has_rows(run_dir):
        restore_previous_run(run_dir)
        print(f"[run_suite] benchmark exited with code {exit_code}; the earlier run is kept", file=sys.stderr)
        return exit_code
    info["priority"] = priority_note
    info["finished_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    info["duration_seconds"] = round(time.perf_counter() - start, 3)
    info["exit_code"] = exit_code
    # Not Path.write_text: its newline parameter needs Python 3.10.
    part = run_dir / "run_info.json.part"
    with part.open("w", encoding="utf-8", newline="\n") as info_file:
        info_file.write(json.dumps(info, indent=2) + "\n")
    part.replace(run_dir / "run_info.json")  # its name says that the run is complete, so it appears whole
    log(f"wrote {run_dir / 'run_info.json'}")
    if (run_dir / PREVIOUS).exists():
        delete_previous_run(run_dir)  # only now: until here it is still what a stopped run goes back to

    if exit_code != 0:
        print(f"[run_suite] benchmark exited with code {exit_code}", file=sys.stderr)
        return exit_code

    if args.report:
        report = PROJECT_ROOT / "scripts" / "build_report.py"
        out = run_dir / "report.html"
        status = subprocess.run([sys.executable, str(report), str(run_dir), "--output", str(out)], check=False)
        if status.returncode != 0:
            print(f"[run_suite] report failed with code {status.returncode}; the results are kept", file=sys.stderr)
            return 1
        log(f"report: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
