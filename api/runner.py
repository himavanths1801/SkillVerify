"""The code runner: runs a student's Python or JavaScript in its own short-lived Docker container.

``Runner`` is the interface the rest of the API uses (``run``, ``availability``, ``cleanup``). ``DockerRunner`` is the
implementation. It is meant to be swapped: a cloud runner, or Judge0, can replace it later behind the same three
methods without touching the routes.

Safety, in one place. The API process is allowed to start Docker containers, which is a powerful permission on the
host. So the runner only ever executes a FIXED argument list (never a shell), passes the student's code on stdin only
(never on the command line, never in a host file, never mounted), gives the container no network, no volumes, no ports,
no host environment, a read-only filesystem and no capabilities, and limits memory, CPU, processes, open files, time
and output. The container is always removed afterwards. Logs hold codes and counts only: never code or program output.

Everything that differs between languages lives in ``LANGUAGES`` below; no other code branches on a language name.
"""
import codecs
import json
import logging
import re
import secrets
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable, Optional

from api import settings
from api.runnable import c_runnable, cpp_runnable, dedent, java_runnable, javascript_runnable, python_runnable, uses_dom

log = logging.getLogger("skillverify.api")

# -- the language table ---------------------------------------------------------------------------------------------
# name: shown to people; image_setting/default_image: the environment variable and the image used when it is unset;
# command: the fixed in-container command (an argument list; the program arrives on stdin); memory_mb: None means
# max(SANDBOX_MEMORY_MB, min_memory_mb), at most MAX_MEMORY_MB (a number here is used as it is); pids: the process
# limit; tmpfs: the options of the one writable folder, /tmp (compiled languages need ``exec``: the program lives there);
# extra_env: more fixed -e values; compiled: True for a language with a compile step inside the same container;
# dedent: remove the indentation all lines share before running (an excerpt cut out of a class); config_env: (variable,
# setting) pairs passed as -e from the settings; table: the program prints one JSON line that becomes ``result_table``
# (SQL); workdir: the container working directory (-w; JavaScript: the folder that holds node_modules, so both
# require() and import find the preinstalled packages); dom_command: a second CONSTANT command used when the code
# mentions browser globals (JavaScript, with the jsdom prelude); check: can the STARTER code of a question be run as it
# stands (a heuristic, see api/runnable.py). The default images are our own (docker/*.Dockerfile, built with
# docker/build-images): a missing one makes the language unavailable ("image_missing"), it is never replaced by a plain
# image.
#
# A compiled language runs ONE fixed ``sh -c`` script (a constant below; the student's code is never part of it). The
# code arrives on stdin and the script writes it to a file under /tmp, compiles it and runs the result. A failed compile
# ends the script with COMPILE_FAILED_CODE; a program that itself exits with that number is changed to 1 first, so the
# program can never pretend to be a compile failure. Compiler messages go to stderr; the program's own stdin is empty.
COMPILE_FAILED_CODE = 222
# The link flags below match the libraries of the GCC image (docker/gcc.Dockerfile): sqlite3, zlib, OpenSSL, math,
# threads. Linking a library a program does not use is harmless. nlohmann/json and Boost (headers only) need no flag.
_AFTER_RUN = r"""rc=$?
if [ "$rc" -eq 222 ]; then rc=1; fi
if [ "$rc" -gt 128 ] && [ "$rc" -ne 137 ]; then echo "The program was stopped by signal $((rc - 128))." >&2; fi
exit "$rc"
"""
C_SCRIPT = r"""cat > /tmp/src.c || exit 222
gcc -x c -O0 -o /tmp/prog /tmp/src.c -lsqlite3 -lz -lssl -lcrypto -lm -lpthread || exit 222
/tmp/prog </dev/null
""" + _AFTER_RUN
CPP_SCRIPT = r"""cat > /tmp/src.cpp || exit 222
g++ -x c++ -std=c++17 -O0 -o /tmp/prog /tmp/src.cpp -lsqlite3 -lz -lssl -lcrypto -lm -lpthread || exit 222
/tmp/prog </dev/null
""" + _AFTER_RUN
# Java: the file must be named after its public class, so the name is read from the code INSIDE the container with a
# fixed expression that can only produce [A-Za-z0-9_] (Main when there is none). A package line is blanked (same line
# numbers). The class to run is the last class declared before "static void main" (else the file's class, else Main).
JAVA_SCRIPT = r"""mkdir -p /tmp/src /tmp/out || exit 222
cat > /tmp/in.java || exit 222
sed -e 's/^[[:space:]]*package[[:space:]][^;]*;/ /' /tmp/in.java > /tmp/in2.java || exit 222
PUB=$(sed -n 's/^.*public[[:space:]][[:space:]]*\(final[[:space:]][[:space:]]*\)\{0,1\}\(abstract[[:space:]][[:space:]]*\)\{0,1\}class[[:space:]][[:space:]]*\([A-Za-z0-9_][A-Za-z0-9_]*\).*$/\3/p' /tmp/in2.java | head -n 1)
case "$PUB" in ""|*[!A-Za-z0-9_]*) PUB=Main ;; esac
cp /tmp/in2.java "/tmp/src/$PUB.java" || exit 222
javac -J-Xmx256m -J-XX:+UseSerialGC -J-XX:TieredStopAtLevel=1 -d /tmp/out "/tmp/src/$PUB.java" || exit 222
MAIN=$(awk '/class[ \t]+[A-Za-z0-9_]+/ { match($0, /class[ \t]+[A-Za-z0-9_]+/); last = substr($0, RSTART + 5, RLENGTH - 5); sub(/^[ \t]+/, "", last) } /static[ \t]+void[ \t]+main/ { print last; exit }' /tmp/in2.java)
case "$MAIN" in ""|*[!A-Za-z0-9_]*) MAIN="$PUB" ;; esac
[ -f "/tmp/out/$MAIN.class" ] || MAIN="$PUB"
[ -f "/tmp/out/$MAIN.class" ] || MAIN=Main
java -Xmx192m -XX:+UseSerialGC -XX:TieredStopAtLevel=1 -XX:-UsePerfData -cp /tmp/out "$MAIN" </dev/null
""" + _AFTER_RUN
# SQL: a constant ``python -c`` program. The input is ONE JSON object on stdin, built by the API on the server:
# {"setup": <the question's sample-database SQL>, "query": <the student's SQL>}. Nothing of it is ever part of the
# command line. The program makes a throwaway in-memory SQLite database, loads the setup, runs the student's statements
# one by one and prints ONE JSON line: {"columns", "rows", "rows_total", "truncated", "changes"} (columns is null when no
# statement returned rows). An SQL error goes to stderr with exit code 1. Rows and cell sizes are capped; ATTACH,
# DETACH, extension loading, virtual tables, triggers and any PRAGMA that is not a read-only table listing are refused.
# PRAGMA query_only is NOT used: it also forbids CREATE TEMP TABLE, which a student may want; the database is a
# throwaway that lives only for this run, so changing the sample tables hurts nobody.
SQL_PROGRAM = r"""import json, os, re, sqlite3, sys
MAX_ROWS = int(os.environ.get("SQL_MAX_ROWS", "200"))
MAX_CHARS = int(os.environ.get("SQL_MAX_CHARS", "20000")) - 200
CELL = 200
COMMENTS = re.compile(r"--[^\n]*|/\*.*?(?:\*/|$)", re.S)
READ_ONLY = ("table_info", "table_xinfo", "table_list", "index_list", "index_info", "index_xinfo", "foreign_key_list")
VACUUM = re.compile(r"\A(?:\s|--[^\n]*\n|/\*.*?\*/)*vacuum\b", re.I | re.S)
def fail(text, code=1):
    sys.stderr.write(text + "\n")
    sys.exit(code)
def has_sql(text):
    return bool(COMMENTS.sub(" ", text).replace(";", " ").strip())
def split(text):
    out, buf = [], ""
    parts = text.split(";")
    for number, part in enumerate(parts):
        buf += part
        if number < len(parts) - 1:
            buf += ";"
            if sqlite3.complete_statement(buf):
                out.append(buf)
                buf = ""
    out.append(buf)
    return [s for s in out if has_sql(s)]
def authorize(action, first, second, *rest):
    if action in (24, 25, 29, 30, 7, 5):  # ATTACH, DETACH, CREATE/DROP VTABLE, CREATE TRIGGER, CREATE TEMP TRIGGER
        return sqlite3.SQLITE_DENY
    if action == 19:  # PRAGMA
        return sqlite3.SQLITE_OK if (first or "").lower() in READ_ONLY else sqlite3.SQLITE_DENY
    if action == 31 and (second or "").lower() == "load_extension":
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK
def cell(value):
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value if abs(value) <= 2 ** 53 else str(value)
    if isinstance(value, float):
        return value if value - value == 0 else str(value)
    if isinstance(value, bytes):
        return "<%d bytes>" % len(value)
    text = str(value)
    return text if len(text) <= CELL else text[:CELL] + "..."
try:
    job = json.loads(sys.stdin.read())
    setup, query = job["setup"], job["query"]
    if not isinstance(setup, str) or not isinstance(query, str):
        raise ValueError
except Exception:
    fail("The request could not be read.", 2)
statements = split(query)
if not statements:
    fail("There is no SQL to run.")
conn = sqlite3.connect(":memory:", isolation_level=None)
try:
    conn.execute("PRAGMA max_page_count=2000")
    conn.execute("PRAGMA hard_heap_limit=67108864")
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1000000)
except Exception:
    pass
steps = [0]
def tick():
    steps[0] += 1
    return 1 if steps[0] > 200000 else 0
conn.set_progress_handler(tick, 10000)
conn.set_authorizer(authorize)
try:
    conn.executescript(setup)
except Exception:
    fail("The sample data could not be loaded.", 3)
base = conn.total_changes
shown = None
for statement in statements:
    if VACUUM.match(statement):
        fail("VACUUM is not allowed here.")
    try:
        cursor = conn.execute(statement)
        if cursor.description is not None:
            columns = [str(d[0])[:CELL] for d in cursor.description]
            rows, total = [], 0
            for row in cursor:
                total += 1
                if len(rows) < MAX_ROWS:
                    rows.append([cell(v) for v in row])
            shown = (columns, rows, total)
    except sqlite3.OperationalError as exc:
        fail("The query used too many steps and was stopped." if "interrupted" in str(exc) else str(exc))
    except sqlite3.Error as exc:
        fail(str(exc))
    except Exception:
        fail("The query could not be run.")
changes = conn.total_changes - base
columns, rows, total = shown if shown is not None else (None, [], 0)
truncated = total > len(rows)
while True:
    line = json.dumps({"columns": columns, "rows": rows, "rows_total": total, "truncated": truncated,
                       "changes": changes or None if shown is not None else changes}, separators=(",", ":"))
    if len(line) <= MAX_CHARS or not rows:
        break
    rows = rows[:len(rows) // 2]
    truncated = True
print(line)
"""
_PLAIN_TMPFS = "rw,size=16m"
_EXEC_TMPFS = "rw,exec,nosuid,size=64m"
_COMPILED_ENV = ["TMPDIR=/tmp", "HOME=/tmp"]
_SQL_ENV = [("SQL_MAX_ROWS", "max_sql_rows"), ("SQL_MAX_CHARS", "max_output_chars")]  # (variable, setting): from settings
MAX_MEMORY_MB = 1024
NODE_WORKDIR = "/opt/sandbox"                      # holds node_modules (docker/node.Dockerfile)
DOM_PRELUDE = "/opt/sandbox/dom-prelude.cjs"       # a constant file in the Node image (docker/dom-prelude.cjs)
BUILD_HINT = "Build the sandbox images: run docker\\build-images.bat (Windows) or sh docker/build-images.sh."

LANGUAGES: dict[str, dict] = {
    # Python: numpy + pandas + scikit-learn + matplotlib imported together peak at about 145 MB, so 256 MB (measured)
    "python": {"name": "Python", "image_setting": "SANDBOX_IMAGE_PYTHON", "default_image": "skillverify/python:1",
               "command": ["python", "-"], "memory_mb": None, "min_memory_mb": 256, "pids": 64, "tmpfs": _PLAIN_TMPFS,
               "extra_env": [], "compiled": False, "dedent": True, "config_env": [], "table": False, "workdir": None,
               "dom_command": None, "check": python_runnable},
    "javascript": {"name": "JavaScript", "image_setting": "SANDBOX_IMAGE_NODE", "default_image": "skillverify/node:1",
                   "command": ["node", "-"], "memory_mb": None, "min_memory_mb": 0, "pids": 64, "tmpfs": _PLAIN_TMPFS,
                   "extra_env": [], "compiled": False, "dedent": True, "config_env": [], "table": False,
                   "workdir": NODE_WORKDIR, "dom_command": ["node", "-r", DOM_PRELUDE, "-"], "check": javascript_runnable},
    "c": {"name": "C", "image_setting": "SANDBOX_IMAGE_GCC", "default_image": "skillverify/gcc:1",
          "command": ["sh", "-c", C_SCRIPT], "memory_mb": None, "min_memory_mb": 256, "pids": 128, "tmpfs": _EXEC_TMPFS,
          "extra_env": _COMPILED_ENV, "compiled": True, "dedent": False, "config_env": [], "table": False,
          "workdir": None, "dom_command": None, "check": c_runnable},
    # C++: compiling a program that includes nlohmann/json.hpp needs more than 320 MB (measured), so 512 MB
    "cpp": {"name": "C++", "image_setting": "SANDBOX_IMAGE_GCC", "default_image": "skillverify/gcc:1",
            "command": ["sh", "-c", CPP_SCRIPT], "memory_mb": None, "min_memory_mb": 512, "pids": 128,
            "tmpfs": _EXEC_TMPFS, "extra_env": _COMPILED_ENV, "compiled": True, "dedent": False, "config_env": [],
            "table": False, "workdir": None, "dom_command": None, "check": cpp_runnable},
    "java": {"name": "Java", "image_setting": "SANDBOX_IMAGE_JAVA", "default_image": "eclipse-temurin:21-jdk-alpine",
             "command": ["sh", "-c", JAVA_SCRIPT], "memory_mb": None, "min_memory_mb": 512, "pids": 256,
             "tmpfs": _EXEC_TMPFS, "extra_env": _COMPILED_ENV, "compiled": True, "dedent": False, "config_env": [],
             "table": False, "workdir": None, "dom_command": None, "check": java_runnable},
    # SQL: the Python image, run like Python but with its own small memory limit (128 MB: sqlite3 only, no packages);
    # the question's sample database decides whether it can run (see assessments)
    "sql": {"name": "SQL", "image_setting": "SANDBOX_IMAGE_PYTHON", "default_image": "skillverify/python:1",
            "command": ["python", "-c", SQL_PROGRAM], "memory_mb": None, "min_memory_mb": 0, "pids": 64,
            "tmpfs": _PLAIN_TMPFS, "extra_env": [], "compiled": False, "dedent": False, "config_env": _SQL_ENV,
            "table": True, "workdir": None, "dom_command": None, "check": lambda code: True},
}
IMAGES = {spec["image_setting"]: spec["default_image"] for spec in LANGUAGES.values()}

DOCKER = "docker"
NAME_PREFIX = "sv-run-"
OPEN_FILES = "nofile=64:64"
RUN_USER = "65534:65534"             # nobody
CHUNK = 4096                         # bytes read from a stream at a time: output is never held unbounded
AVAILABILITY_SECONDS = 30
QUICK_SECONDS = 5                    # a docker version / inspect / kill call
CLEANUP_SECONDS = 15
JOIN_SECONDS = 5
OOM_EXIT_CODE = 137                  # killed with SIGKILL, in practice by the memory limit
_CONTAINER_ID = re.compile(r"[0-9a-f]{12,64}")

_clock = time.monotonic              # tests replace it with a fake clock


def _wait(event: threading.Event, seconds: float) -> bool:
    """Wait for ``event`` at most ``seconds``. A function of its own so tests need not really wait."""
    return event.wait(seconds)


def runnable(language: str, starter_code: str) -> bool:
    """Is a question in ``language`` with this starter code one the runner can run?"""
    spec = LANGUAGES.get(language)
    return spec is not None and bool(spec["check"](starter_code))


# -- results --------------------------------------------------------------------------------------------------------
@dataclass
class RunResult:
    status: str                       # ok | error | timeout | busy | unavailable
    stdout: str = ""
    stderr: str = ""
    exit_code: Optional[int] = None
    seconds: float = 0.0
    truncated: bool = False
    phase: str = "run"                # "run" now; "compile" will be added with the compiled languages
    reason: Optional[str] = None      # for unavailable: docker_not_running | image_missing | disabled
    result_table: Optional[dict] = None  # SQL only: {"columns", "rows", "rows_total", "truncated", "changes"}


@dataclass(frozen=True)
class Availability:
    enabled: bool
    docker: bool                      # the Docker engine answered
    languages: dict                   # language -> its image is present (and the engine answered)

    @property
    def available(self) -> bool:
        return any(self.languages.values())

    def reason_for(self, language: str) -> Optional[str]:
        if not self.enabled:
            return "disabled"
        if not self.docker:
            return "docker_not_running"
        return None if self.languages.get(language) else "image_missing"

    @property
    def reason(self) -> Optional[str]:
        if not self.enabled:
            return "disabled"
        if not self.docker:
            return "docker_not_running"
        return None if all(self.languages.values()) else "image_missing"

    def health(self) -> dict:
        found = {"enabled": self.enabled, "available": self.available, "languages": dict(self.languages),
                 "reason": self.reason}
        if self.reason == "image_missing":
            found["hint"] = BUILD_HINT  # the owner's next step; no student sees health
        return found


class Runner(ABC):
    """What the API needs from a code runner. Swappable: a cloud runner or Judge0 can implement the same methods."""

    @abstractmethod
    def run(self, language: str, code: str) -> RunResult:
        """Run ``code`` once. Never raises; trouble is a status (``unavailable``, ``busy``, ``error``, ``timeout``)."""

    @abstractmethod
    def availability(self) -> Availability:
        """Can this runner run each language right now (cheap to call; may be cached)?"""

    @abstractmethod
    def cleanup(self) -> int:
        """Remove leftovers of earlier runs (at start-up). Returns how many were removed. Never raises."""


class NullRunner(Runner):
    """No runner configured: every language is unavailable for ``reason``."""

    def __init__(self, reason: str = "disabled") -> None:
        self._reason = reason

    def run(self, language: str, code: str) -> RunResult:
        return RunResult("unavailable", reason=self._reason)

    def availability(self) -> Availability:
        return Availability(self._reason != "disabled", self._reason != "docker_not_running",
                            {name: False for name in LANGUAGES})

    def cleanup(self) -> int:
        return 0


# -- starting processes (the part tests replace) ------------------------------------------------------------------
class Process(ABC):
    """One started program with its three pipes."""

    @abstractmethod
    def write_stdin(self, data: bytes) -> None:
        """Send all of ``data`` to the program."""

    @abstractmethod
    def close_stdin(self) -> None:
        """Tell the program its input is complete."""

    @abstractmethod
    def read_stdout(self, size: int) -> bytes:
        """Up to ``size`` bytes of output, waiting for some; ``b""`` at the end."""

    @abstractmethod
    def read_stderr(self, size: int) -> bytes:
        """Up to ``size`` bytes of error output, waiting for some; ``b""`` at the end."""

    @abstractmethod
    def wait(self) -> int:
        """Wait until the program ends; its exit code."""

    @abstractmethod
    def kill(self) -> None:
        """Stop the program (on Windows this stops the docker command, not the container: see ``_stop``)."""


class Executor(ABC):
    """Spawns processes. A fake one makes the normal test suite run without Docker."""

    @abstractmethod
    def start(self, args: list[str]) -> Process:
        """Start ``args`` (an argument list, never a shell). Raises ``OSError`` when the program cannot start."""

    @abstractmethod
    def quick(self, args: list[str], timeout: float) -> tuple[Optional[int], str]:
        """Run a short command to its end: (exit code, its output). ``(None, "")`` when it could not run or hung."""


class SubprocessProcess(Process):
    def __init__(self, popen: subprocess.Popen) -> None:
        self._popen = popen

    def write_stdin(self, data: bytes) -> None:
        self._popen.stdin.write(data)  # type: ignore[union-attr]

    def close_stdin(self) -> None:
        self._popen.stdin.close()  # type: ignore[union-attr]

    def read_stdout(self, size: int) -> bytes:
        return self._popen.stdout.read(size)  # type: ignore[union-attr]

    def read_stderr(self, size: int) -> bytes:
        return self._popen.stderr.read(size)  # type: ignore[union-attr]

    def wait(self) -> int:
        return self._popen.wait()

    def kill(self) -> None:
        self._popen.kill()


class SubprocessExecutor(Executor):
    _FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # Windows: no console window flashes up

    def start(self, args: list[str]) -> Process:
        return SubprocessProcess(subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                  stderr=subprocess.PIPE, bufsize=0, shell=False,
                                                  creationflags=self._FLAGS))

    def quick(self, args: list[str], timeout: float) -> tuple[Optional[int], str]:
        try:
            done = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, shell=False,
                                  creationflags=self._FLAGS)
        except (OSError, subprocess.SubprocessError):
            return None, ""
        return done.returncode, done.stdout.decode("utf-8", "replace")


# -- running one process with all the limits ---------------------------------------------------------------------------
class _Capture:
    """Decoded text of one stream, never more than ``limit`` characters."""

    def __init__(self, limit: int) -> None:
        self.limit, self.size, self.truncated = limit, 0, False
        self._parts: list[str] = []
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def _add(self, text: str) -> bool:
        room = self.limit - self.size
        if len(text) > room:
            text, self.truncated = text[:room], True
        self._parts.append(text)
        self.size += len(text)
        return self.truncated

    def feed(self, data: bytes) -> bool:
        """Add a chunk. True once the cap has been exceeded (the rest of the output is dropped)."""
        return self._add(self._decoder.decode(data))

    def finish(self) -> None:
        self._add(self._decoder.decode(b"", final=True))

    @property
    def text(self) -> str:
        return "".join(self._parts)


@dataclass
class _Outcome:
    exit_code: Optional[int]
    stdout: str
    stderr: str
    truncated: bool
    timed_out: bool
    stopped: bool                     # we killed it (timeout or too much output)
    seconds: float


def _stop(executor: Executor, name: str, process: Process) -> None:
    """Stop a run for good. On Windows killing the docker command does not stop the container, so the container is
    killed by name first, and removed by name afterwards as a safety net (``--rm`` normally does that)."""
    executor.quick([DOCKER, "kill", name], QUICK_SECONDS)
    process.kill()
    executor.quick([DOCKER, "rm", "-f", name], QUICK_SECONDS)


def _run_process(executor: Executor, args: list[str], name: str, stdin: bytes, timeout: float, limit: int) -> _Outcome:
    """Start ``args``, feed it ``stdin``, read at most ``limit`` characters from each output stream and wait at most
    ``timeout`` seconds. Written for one process at a time that may be followed by another (a compile phase)."""
    started = _clock()
    process = executor.start(args)
    wake, exited, overflow = threading.Event(), threading.Event(), threading.Event()
    streams = (("stdout", process.read_stdout, _Capture(limit)), ("stderr", process.read_stderr, _Capture(limit)))
    code: list[int] = []

    def feed() -> None:
        try:
            process.write_stdin(stdin)
        except (OSError, ValueError):
            pass                      # the program ended without reading its input: its own result says why
        try:
            process.close_stdin()
        except (OSError, ValueError):
            pass

    def waiter() -> None:
        code.append(process.wait())
        exited.set()
        wake.set()

    def reader(read: Callable[[int], bytes], capture: _Capture) -> None:
        try:
            while True:
                chunk = read(CHUNK)
                if not chunk:
                    capture.finish()
                    return
                if capture.feed(chunk):
                    overflow.set()
                    wake.set()
                    return
        except (OSError, ValueError):
            return                    # the pipe was closed under us (the process was stopped)

    threads = [threading.Thread(target=feed, daemon=True), threading.Thread(target=waiter, daemon=True)]
    threads += [threading.Thread(target=reader, args=(read, capture), daemon=True) for _, read, capture in streams]
    for thread in threads:
        thread.start()
    _wait(wake, timeout)
    stopped = timed_out = False
    if exited.is_set():
        for thread in threads[2:]:
            thread.join(JOIN_SECONDS)  # the output still in the pipes
        stopped = any(thread.is_alive() for thread in threads[2:])
    else:
        timed_out = not overflow.is_set()
        stopped = True
    if stopped:
        _stop(executor, name, process)
        for thread in threads[1:]:
            thread.join(JOIN_SECONDS)
    out, err = streams[0][2], streams[1][2]
    return _Outcome(code[0] if code and not stopped else None, out.text, err.text, out.truncated or err.truncated,
                    timed_out, stopped, _clock() - started)


# -- the Docker runner ----------------------------------------------------------------------------------------------------
class DockerRunner(Runner):
    def __init__(self, executor: Optional[Executor] = None) -> None:
        self._executor = executor if executor is not None else SubprocessExecutor()
        self._lock = threading.Lock()
        self._cached: Optional[tuple[float, Availability]] = None
        self._slots: Optional[threading.BoundedSemaphore] = None

    @staticmethod
    def _settings() -> dict:
        return settings.sandbox(IMAGES)

    def command(self, language: str, name: str, dom: bool = False) -> list[str]:
        """The exact argument list of one run (public so the tests can check every flag). ``dom`` picks the second
        constant command of a language that has one (JavaScript with the jsdom prelude); it never changes the text."""
        config, spec = self._settings(), LANGUAGES[language]
        program = spec["dom_command"] if dom and spec["dom_command"] else spec["command"]
        memory = f"{spec['memory_mb'] or min(MAX_MEMORY_MB, max(config['memory_mb'], spec['min_memory_mb']))}m"
        return [DOCKER, "run", "--rm", "-i", "--name", name, "--pull", "never", "--network", "none",
                "--memory", memory, "--memory-swap", memory, "--cpus", f"{config['cpus']:g}",
                "--pids-limit", str(spec["pids"]), "--read-only", "--tmpfs", f"/tmp:{spec['tmpfs']}", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--user", RUN_USER,
                "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "PYTHONUNBUFFERED=1",
                *[part for value in spec["extra_env"] for part in ("-e", value)],
                *[part for variable, key in spec["config_env"] for part in ("-e", f"{variable}={config[key]}")],
                "--ulimit", OPEN_FILES,
                *(["-w", spec["workdir"]] if spec["workdir"] else []),
                config["images"][spec["image_setting"]], *program]

    # -- availability ---------------------------------------------------------------------------------------------------
    def availability(self) -> Availability:
        with self._lock:
            now = _clock()
            if self._cached is not None and now - self._cached[0] < AVAILABILITY_SECONDS:
                return self._cached[1]
            found = self._check()
            self._cached = (now, found)
            return found

    def _check(self) -> Availability:
        config = self._settings()
        if not config["enabled"]:
            return Availability(False, False, {name: False for name in LANGUAGES})
        code, _ = self._executor.quick([DOCKER, "version", "--format", "{{.Server.Version}}"], QUICK_SECONDS)
        if code != 0:
            return Availability(True, False, {name: False for name in LANGUAGES})
        images = {config["images"][spec["image_setting"]] for spec in LANGUAGES.values()}
        found = {image: self._executor.quick([DOCKER, "image", "inspect", "--format", "{{.Id}}", image],
                                             QUICK_SECONDS)[0] == 0 for image in sorted(images)}  # once per image
        return Availability(True, True, {name: found[config["images"][spec["image_setting"]]]
                                         for name, spec in LANGUAGES.items()})

    # -- start-up cleanup ------------------------------------------------------------------------------------------------------
    def cleanup(self) -> int:
        """Remove containers named sv-run-* left by a crash. A failure is one plain log line, never an error."""
        if not self.availability().docker:
            return 0
        code, listing = self._executor.quick([DOCKER, "ps", "-aq", "--filter", f"name={NAME_PREFIX}"], CLEANUP_SECONDS)
        ids = [line.strip() for line in listing.splitlines() if _CONTAINER_ID.fullmatch(line.strip())]
        if code != 0:
            log.warning("Could not list old sandbox containers.")
            return 0
        if not ids:
            return 0
        removed, _ = self._executor.quick([DOCKER, "rm", "-f", *ids], CLEANUP_SECONDS)
        if removed != 0:
            log.warning("Could not remove old sandbox containers.")
            return 0
        log.info("Old sandbox containers removed: %d", len(ids))
        return len(ids)

    # -- running ---------------------------------------------------------------------------------------------------------------
    def _semaphore(self) -> threading.BoundedSemaphore:
        with self._lock:
            if self._slots is None:
                self._slots = threading.BoundedSemaphore(self._settings()["max_concurrent"])
            return self._slots

    def run(self, language: str, code: str) -> RunResult:
        if language not in LANGUAGES:
            return RunResult("unavailable", reason="image_missing")
        slots = self._semaphore()
        if not slots.acquire(blocking=False):
            return RunResult("busy")
        try:
            return self._run(language, code)
        finally:
            slots.release()

    def _run(self, language: str, code: str) -> RunResult:
        config = self._settings()
        name = NAME_PREFIX + secrets.token_hex(8)
        spec = LANGUAGES[language]
        if spec["dedent"]:
            code = dedent(code)  # an excerpt cut out of a class has every line indented
        limit = config["timeout_seconds"] + (config["compile_extra_seconds"] if spec["compiled"] else 0)
        try:
            outcome = _run_process(self._executor, self.command(language, name, bool(spec["dom_command"]) and uses_dom(code)),
                                   name, code.encode("utf-8"),
                                   limit, config["max_output_chars"])
        except OSError:
            return RunResult("unavailable", reason="docker_not_running")
        stderr = outcome.stderr
        if outcome.timed_out:
            status = "timeout"
            stderr = _line(stderr, f"The run took longer than {limit} seconds and was stopped.")
        elif outcome.stopped:
            status = "error"
            stderr = _line(stderr, "The run was stopped because it printed too much output." if outcome.truncated
                           else "The run could not be finished and was stopped.")
        elif spec["compiled"] and outcome.exit_code == COMPILE_FAILED_CODE:
            return RunResult("error", outcome.stdout, stderr, None, outcome.seconds, outcome.truncated, "compile")
        elif outcome.exit_code == 0:
            if spec["table"]:
                return _table_result(outcome)
            status = "ok"
        else:
            status = "error"
            if outcome.exit_code == OOM_EXIT_CODE:
                stderr = _line(stderr, "The run was stopped because it used too much memory.")
        return RunResult(status, outcome.stdout, stderr, outcome.exit_code, outcome.seconds, outcome.truncated)


_TABLE_KEYS = {"columns", "rows", "rows_total", "truncated", "changes"}


def _table_result(outcome: _Outcome) -> RunResult:
    """The result of a SQL run: the program's one JSON line becomes ``result_table`` (null when no statement returned
    rows, with a one-line stdout instead). A line that cannot be read is an error, never a crash."""
    try:
        data = json.loads(outcome.stdout.strip().splitlines()[-1])
        if (not isinstance(data, dict) or set(data) != _TABLE_KEYS or not isinstance(data["rows"], list)
                or not (data["columns"] is None or isinstance(data["columns"], list))):
            raise ValueError
    except (IndexError, ValueError):
        return RunResult("error", "", "The result could not be read.", outcome.exit_code, outcome.seconds,
                         outcome.truncated)
    if data["columns"] is None:
        changes = data["changes"] or 0
        text = "OK." if not changes else f"OK. {changes} row{'' if changes == 1 else 's'} changed."
        return RunResult("ok", text, outcome.stderr, 0, outcome.seconds, outcome.truncated)
    return RunResult("ok", "", outcome.stderr, 0, outcome.seconds, outcome.truncated, result_table=data)


def _line(text: str, line: str) -> str:
    """``line`` added under ``text`` (on a new line when ``text`` does not already end with one)."""
    return text + ("" if not text or text.endswith("\n") else "\n") + line
