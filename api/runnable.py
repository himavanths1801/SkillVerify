"""Can the STARTER code of a question be run by the code runner as it stands?

This is a heuristic and it errs toward "not runnable": a question that is wrongly refused is simply reviewed from the
student's code (as before), while a question that is wrongly allowed shows the student a confusing import error. The
checks only read text; nothing is executed. The packages and libraries that count as available are the ones baked into
our own sandbox images (docker/*.Dockerfile); the constants below are kept equal to the files in docker/ by tests. A starter that uses a name defined elsewhere in the original file still
counts as runnable here and fails with a normal NameError when run (known limit, shown to the student as an error).
"""
import ast
import re
import sys
import textwrap
from pathlib import Path

_PARSE_ERRORS = (SyntaxError, ValueError, RecursionError, MemoryError)


def dedent(code: str) -> str:
    """The code without the indentation all its lines share, so a method or a class body cut out of a class can run.
    Only the columns change (every line stays on its line number). Lines with no common indent are left as they are."""
    return textwrap.dedent(code)


# What docker/python-requirements.txt installs: pip name -> the top-level module names it provides. A test keeps the
# keys equal to the requirements file. Anything else that is not in the standard library makes a question not runnable.
PYTHON_PACKAGES: dict[str, tuple[str, ...]] = {
    "requests": ("requests",),
    "PyYAML": ("yaml",),
    "Flask": ("flask",),
    "Flask-Cors": ("flask_cors",),
    "Flask-SocketIO": ("flask_socketio",),
    "python-socketio": ("socketio",),
    "FastAPI": ("fastapi",),
    "pydantic": ("pydantic",),
    "httpx": ("httpx",),
    "SQLAlchemy": ("sqlalchemy",),
    "pymongo": ("pymongo", "bson", "gridfs"),
    "mongomock": ("mongomock",),
    "numpy": ("numpy",),
    "pandas": ("pandas",),
    "scikit-learn": ("sklearn",),
    "scipy": ("scipy",),
    "matplotlib": ("matplotlib", "mpl_toolkits", "pylab"),
    "pytest": ("pytest", "_pytest"),
    "beautifulsoup4": ("bs4",),
    "python-dateutil": ("dateutil",),
    "Jinja2": ("jinja2",),
    "click": ("click",),
    "tqdm": ("tqdm",),
}
_CHOSEN_PYTHON_MODULES = frozenset(name for names in PYTHON_PACKAGES.values() for name in names)
_DOCKER = Path(__file__).resolve().parent.parent / "docker"


def _load_names(path: Path, fallback: frozenset) -> frozenset:
    """The names in a generated list (one per line, ``#`` lines are comments), or ``fallback`` when it cannot be read."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return fallback
    found = frozenset(line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#"))
    return found or fallback


# EVERYTHING installed in skillverify/python:1, packages and their dependencies (urllib3 comes with requests): the
# generated docker/python-import-names.txt (docker/list-python-modules.py, run inside the image). Names a project almost
# always has of its own (utils, app, config, tests...) are left out of that file on purpose.
_PYTHON_MODULES = _load_names(_DOCKER / "python-import-names.txt", _CHOSEN_PYTHON_MODULES)


_BLOCK_OPENER = re.compile(r"on line (\d+)")
_EMPTY_BLOCK_REPAIRS = 5


def _parse_allowing_empty_blocks(text: str):
    """The parsed tree, or None. A starter that ends in a stub (a function or method whose body is only a comment) is a
    syntax error as it stands, but the student's answer will fill the body. So for THIS CHECK ONLY a copy gets a ``pass``
    one level deeper than the line that opened the empty block, up to ``_EMPTY_BLOCK_REPAIRS`` times (nested stubs). Any
    other error means None. The runner never sees the repaired copy: it runs the student's own text."""
    for _ in range(_EMPTY_BLOCK_REPAIRS + 1):
        try:
            return ast.parse(text)
        except IndentationError as error:
            opener = _BLOCK_OPENER.search(error.msg or "")
            lines = text.split("\n")
            number = int(opener.group(1)) if opener else 0
            if not (error.msg or "").startswith("expected an indented block") or not 1 <= number <= len(lines):
                return None
            indent = lines[number - 1][:len(lines[number - 1]) - len(lines[number - 1].lstrip())] + "    "
            at = min(max(error.lineno or len(lines), 1), len(lines)) - 1  # the line that ended the block
            shown = lines[at].strip()
            if not shown or shown.startswith("#"):
                at = len(lines)   # the file ends in comments: the end of the file ended the block
            before = next((line.strip() for line in reversed(lines[:at]) if line.strip()), "")
            if not before.startswith("#"):
                return None       # not a comment-only body: a block with nothing at all is a real error
            lines.insert(at, indent + "pass")
            text = "\n".join(lines)
        except _PARSE_ERRORS:
            return None
    return None


def python_runnable(code: str) -> bool:
    """True when the (dedented) code parses and every import is of a standard library module or of a package in
    ``PYTHON_PACKAGES`` (no relative imports, no project-local modules)."""
    tree = _parse_allowing_empty_blocks(dedent(code))
    if tree is None:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = [node.module or ""] if node.level == 0 else [""]
        else:
            continue
        if any(name.split(".")[0] not in sys.stdlib_module_names and name.split(".")[0] not in _PYTHON_MODULES
               for name in modules):
            return False
    return True


# The modules Node ships with (also reachable with a "node:" prefix or as a sub-path such as "fs/promises").
NODE_BUILTINS = frozenset("""assert async_hooks buffer child_process cluster console constants crypto dgram
diagnostics_channel dns domain events fs http http2 https inspector module net os path perf_hooks process punycode
querystring readline repl stream string_decoder sys test timers tls trace_events tty url util v8 vm wasi worker_threads
zlib""".split())

_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT = re.compile(r"//[^\n]*")
_IMPORT_FROM = re.compile(r"""\b(?:import|export)\b[^'";]*?\bfrom\s*['"]([^'"]*)['"]""")
_IMPORT_PLAIN = re.compile(r"""\bimport\s*['"]([^'"]*)['"]""")
_IMPORT_DYNAMIC = re.compile(r"\bimport\s*\(")
_REQUIRE_ANY = re.compile(r"\brequire\s*\(")
_REQUIRE_LITERAL = re.compile(r"""\brequire\s*\(\s*['"]([^'"]*)['"]\s*\)""")
# The packages chosen in docker/node-packages.json (a test keeps this equal to that file) ...
NODE_CHOSEN_PACKAGES = frozenset({"lodash", "express", "axios", "uuid", "dayjs", "moment", "validator", "cors", "jsdom"})
# ... and EVERYTHING in the image's node_modules, their dependencies included (qs and debug come with express): the
# generated docker/node-package-names.txt (docker/list-node-packages.js, run inside the image).
NODE_PACKAGES = _load_names(_DOCKER / "node-package-names.txt", NODE_CHOSEN_PACKAGES)
# Browser code runs with the jsdom prelude (docker/dom-prelude.cjs). The two names that are also ordinary words in Node
# code (Node, Event) only count in the forms below, so a linked-list ``class Node`` does not switch the DOM on.
_DOM_USE = re.compile(r"(?<![\w$.])(?:document|window|navigator|localStorage|sessionStorage|HTMLElement|CustomEvent)\b"
                      r"|\bnew\s+Event\s*\(|\binstanceof\s+(?:Node|Event)\b")
# TypeScript-only syntax (not run: only plain JavaScript is). Errs toward "not runnable".
_TYPESCRIPT = re.compile(r"\b(?:interface|enum|namespace)\s+\w+[^;\n]*\{|\btype\s+\w+\s*(?:<[^>\n]*>)?\s*=|\bimport\s+type\b"
                         r"|\bas\s+(?:const|string|number|boolean|any|unknown)\b"
                         r"|[\w)\]]\s*:\s*(?:string|number|boolean|any|unknown|void|never)\b|:\s*[\w.]+\[\]\s*[,;)={]")
_JSX = re.compile(r"(?:\breturn|=>|\()\s*\(?\s*<\s*[A-Za-z>]|</[A-Za-z]")


def _available(name: str) -> bool:
    """A Node built-in or a package of the image (``lodash/fp`` is the package ``lodash``, ``@a/b/c`` is ``@a/b``;
    relative and absolute paths are not)."""
    base = name[5:] if name.startswith("node:") else name
    parts = name.split("/")
    package = "/".join(parts[:2]) if name.startswith("@") else parts[0]
    return base.split("/")[0] in NODE_BUILTINS or (not name.startswith("node:") and package in NODE_PACKAGES)


def _code_text(code: str) -> str:
    return _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub("", dedent(code)))


def uses_dom(code: str) -> bool:
    """Does the JavaScript use browser globals (so it runs with the jsdom prelude)? Decided from the text only; the
    runner picks one of two constant commands with the answer."""
    return _DOM_USE.search(_code_text(code)) is not None


def javascript_runnable(code: str) -> bool:
    """True for plain JavaScript: imports of Node built-ins or image packages only, no dynamic import(), no JSX, no
    TypeScript. Browser globals are fine (they run with the jsdom prelude)."""
    text = _code_text(code)
    if _IMPORT_DYNAMIC.search(text) or _JSX.search(text) or _TYPESCRIPT.search(text):
        return False
    modules = _IMPORT_FROM.findall(text) + _IMPORT_PLAIN.findall(text) + _REQUIRE_LITERAL.findall(text)
    if len(_REQUIRE_ANY.findall(text)) != len(_REQUIRE_LITERAL.findall(text)):
        return False  # a require() whose argument is not a plain string
    return all(_available(name) for name in modules)


_LOCAL_INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]*"', re.MULTILINE)
_JAVA_IMPORT = re.compile(r"^[ \t]*import[ \t]+(?:static[ \t]+)?([A-Za-z0-9_.*$]+)[ \t]*;", re.MULTILINE)


_ANGLE_INCLUDE = re.compile(r"^[ \t]*#[ \t]*include[ \t]*<([^>\n]*)>", re.MULTILINE)
_C_HEADERS = frozenset("""assert.h complex.h ctype.h errno.h fenv.h float.h inttypes.h iso646.h limits.h locale.h math.h
setjmp.h signal.h stdalign.h stdarg.h stdatomic.h stdbool.h stddef.h stdint.h stdio.h stdlib.h stdnoreturn.h string.h
tgmath.h threads.h time.h uchar.h wchar.h wctype.h""".split())
_POSIX_HEADERS = frozenset("""unistd.h pthread.h fcntl.h dirent.h strings.h poll.h sched.h semaphore.h regex.h getopt.h
libgen.h dlfcn.h termios.h utime.h netdb.h arpa/inet.h netinet/in.h netinet/tcp.h sys/types.h sys/stat.h sys/time.h
sys/wait.h sys/socket.h sys/select.h sys/mman.h sys/resource.h sys/un.h sys/utsname.h sys/ioctl.h sys/uio.h""".split())
_CPP_HEADERS = frozenset("""algorithm any array atomic barrier bit bitset charconv chrono codecvt compare complex concepts
condition_variable coroutine deque exception execution expected filesystem format forward_list fstream functional future
initializer_list iomanip ios iosfwd iostream istream iterator latch limits list locale map memory memory_resource mutex
new numbers numeric optional ostream print queue random ranges ratio regex scoped_allocator semaphore set shared_mutex
source_location span spanstream sstream stack stdexcept stop_token streambuf string string_view syncstream system_error
thread tuple type_traits typeindex typeinfo unordered_map unordered_set utility valarray variant vector version
cassert cctype cerrno cfenv cfloat cinttypes climits clocale cmath csetjmp csignal cstdarg cstddef cstdint cstdio cstdlib
cstring ctime cuchar cwchar cwctype bits/stdc++.h""".split())
# What docker/gcc.Dockerfile installs: SQLite, zlib, OpenSSL, nlohmann/json and Boost (headers only). The prefixes end in "/".
_LIBRARY_HEADERS = frozenset({"sqlite3.h", "zlib.h", "zconf.h"})
_LIBRARY_PREFIXES = ("openssl/", "nlohmann/", "boost/")


def _headers_runnable(code: str, standard: frozenset) -> bool:
    if _LOCAL_INCLUDE.search(code) is not None:
        return False  # a local header: only the one file is sent
    known = standard | _POSIX_HEADERS | _LIBRARY_HEADERS
    return all(name in known or name.startswith(_LIBRARY_PREFIXES)
               for name in (found.strip() for found in _ANGLE_INCLUDE.findall(code)))


def c_runnable(code: str) -> bool:
    """C: no local ``#include "x.h"``, and every ``#include <...>`` is a standard C or POSIX header or one of the
    installed libraries (``<iostream>`` is C++ only)."""
    return _headers_runnable(code, _C_HEADERS)


def cpp_runnable(code: str) -> bool:
    """C++: like C, and the standard C++ headers (``<iostream>``, ``<vector>``, ``<bits/stdc++.h>``...) as well."""
    return _headers_runnable(code, _C_HEADERS | _CPP_HEADERS)


def java_runnable(code: str) -> bool:
    """Java: true when every import is from ``java.`` or ``javax.`` (the JDK). A package line is fine (it is blanked
    before compiling). A ``main`` method is not required: the student adds their own."""
    return all(name.startswith(("java.", "javax.")) for name in _JAVA_IMPORT.findall(code))
