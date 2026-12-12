"""Can the STARTER code of a question be run by the code runner as it stands?

This is a heuristic and it errs toward "not runnable": a question that is wrongly refused is simply reviewed from the
student's code (as before), while a question that is wrongly allowed shows the student a confusing import error. The
checks only read text; nothing is executed. A starter that uses a name defined elsewhere in the original file still
counts as runnable here and fails with a normal NameError when run (known limit, shown to the student as an error).
"""
import ast
import re
import sys
import textwrap

_PARSE_ERRORS = (SyntaxError, ValueError, RecursionError, MemoryError)


def dedent(code: str) -> str:
    """The code without the indentation all its lines share, so a method or a class body cut out of a class can run.
    Only the columns change (every line stays on its line number). Lines with no common indent are left as they are."""
    return textwrap.dedent(code)


def python_runnable(code: str) -> bool:
    """True when the (dedented) code parses and every import is of a standard library module (no relative imports)."""
    try:
        tree = ast.parse(dedent(code))
    except _PARSE_ERRORS:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = [node.module or ""] if node.level == 0 else [""]
        else:
            continue
        if any(name.split(".")[0] not in sys.stdlib_module_names for name in modules):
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
_BROWSER_GLOBAL = re.compile(r"(?<![\w$.])(?:document|window|navigator|localStorage|sessionStorage)\b")
_JSX = re.compile(r"(?:\breturn|=>|\()\s*\(?\s*<\s*[A-Za-z>]|</[A-Za-z]")


def _builtin(name: str) -> bool:
    base = name[5:] if name.startswith("node:") else name
    return base.split("/")[0] in NODE_BUILTINS


def javascript_runnable(code: str) -> bool:
    """True for plain Node code: only Node built-in imports, no browser globals, no JSX."""
    text = _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub("", dedent(code)))
    if _IMPORT_DYNAMIC.search(text) or _BROWSER_GLOBAL.search(text) or _JSX.search(text):
        return False
    modules = _IMPORT_FROM.findall(text) + _IMPORT_PLAIN.findall(text) + _REQUIRE_LITERAL.findall(text)
    if len(_REQUIRE_ANY.findall(text)) != len(_REQUIRE_LITERAL.findall(text)):
        return False  # a require() whose argument is not a plain string
    return all(_builtin(name) for name in modules)


_LOCAL_INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]*"', re.MULTILINE)
_JAVA_IMPORT = re.compile(r"^[ \t]*import[ \t]+(?:static[ \t]+)?([A-Za-z0-9_.*$]+)[ \t]*;", re.MULTILINE)


def c_runnable(code: str) -> bool:
    """C and C++: true unless the code includes a local header (``#include "x.h"``): only the one file is sent."""
    return _LOCAL_INCLUDE.search(code) is None


def java_runnable(code: str) -> bool:
    """Java: true when every import is from ``java.`` or ``javax.`` (the JDK). A package line is fine (it is blanked
    before compiling). A ``main`` method is not required: the student adds their own."""
    return all(name.startswith(("java.", "javax.")) for name in _JAVA_IMPORT.findall(code))
