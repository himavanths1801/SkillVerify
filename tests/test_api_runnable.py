"""Which starter code the runner will accept: plain stdlib Python and plain Node code only. Text checks, nothing runs."""
import pytest

from api import runnable, runner
from api.runnable import javascript_runnable, python_runnable


@pytest.mark.parametrize("code", [
    "", "x = 1", "import os, sys\nprint(os.getcwd())", "from collections import Counter\nCounter('aab')",
    "import os.path as p", "from __future__ import annotations", "def f(a):\n    import json\n    return json.dumps(a)",
    "import xml.etree.ElementTree as ET", "# only a comment", "try:\n    import tomllib\nexcept ImportError:\n    pass",
])
def test_plain_stdlib_python_is_runnable(code):
    assert python_runnable(code) and runner.runnable("python", code)


@pytest.mark.parametrize("code", [
    "import requests", "import numpy as np", "from flask import Flask", "import pandas.core", "from . import sibling",
    "from .models import User", "from .. import x", "def f(:\n    pass", "print 'py2'", "x = (", "import os\nimport django",
    "class A:\nreturn", "x = 1\x00", "def f():\n  import yaml\n  return yaml",
])
def test_third_party_relative_and_unparsable_python_is_not_runnable(code):
    assert not python_runnable(code) and not runner.runnable("python", code)


def test_python_that_is_too_deeply_nested_to_parse_is_not_runnable():
    assert not python_runnable("x = " + "(" * 5000 + ")" * 5000)


@pytest.mark.parametrize("code", [
    "", "console.log(1 + 1);", "const total = [1, 2].reduce((a, b) => a + b, 0);\nconsole.log(total);",
    "const fs = require('fs');\nconsole.log(fs.existsSync('.'));", "const { join } = require(\"node:path\");",
    "const p = require('fs/promises');", "import fs from 'fs';", "import { readFile } from 'node:fs/promises';",
    "import 'node:process';", "export { x } from 'path';", "export const a = 1;\nexport default a;",
    "// import axios from 'axios'\nconsole.log(1);", "/* require('lodash') */ console.log(2);",
    "if (a < b) { console.log(a <b); }", "function f(x) { return x.document; }",
    "const total = (a, b) => a + b;\nconsole.log(total(1, 2));",
])
def test_plain_node_code_is_runnable(code):
    assert javascript_runnable(code) and runner.runnable("javascript", code)


@pytest.mark.parametrize("code", [
    "import axios from 'axios';", "import React from 'react';", "const _ = require('lodash');", "require('./local')",
    "import x from './local.js';", "export * from './local';", "export { y } from 'express';", "import 'side-effect-pkg';",
    "const name = 'fs';\nrequire(name);", "const m = await import('left-pad');", "const m = import('fs');",
    "document.getElementById('a').textContent = 1;", "window.addEventListener('load', f);",
    "console.log(navigator.userAgent);", "localStorage.setItem('a', 1);", "sessionStorage.clear();",
    "function App() {\n  return (\n    <div>Hello</div>\n  );\n}", "const App = () => <div />;",
    "const App = () => (\n  <Panel title='x' />\n);", "function A() { return <p>hi</p>; }",
    "const html = '<div>hello</div>';", "const x = (<b>bold</b>);",
])
def test_browser_jsx_and_third_party_javascript_is_not_runnable(code):
    assert not javascript_runnable(code) and not runner.runnable("javascript", code)


def test_other_languages_are_never_runnable():
    for language in ("typescript", "jsx", "tsx", "sql", "html", "css", "other", "", "Python", "go"):
        assert runner.runnable(language, "print(1)") is False


# -- indented excerpts (a method or a class body cut out of a class) -----------------------------------------------
INDENTED_METHOD = """    @staticmethod
    def total(items):
        return sum(items)
"""


def test_an_indented_python_excerpt_is_runnable_once_dedented():
    assert python_runnable(INDENTED_METHOD) and runner.runnable("python", INDENTED_METHOD)
    body = "    x = 1\n    def f(self):\n        return x\n"
    assert python_runnable(body)
    assert python_runnable("\t\tdef f():\n\t\t\treturn 1\n")


def test_dedent_keeps_every_line_where_it_is():
    code = "    @staticmethod\n    def total(items):\n\n        return sum(items)\n"
    text = runnable.dedent(code)
    assert text.splitlines()[1] == "def total(items):" and text.count("\n") == code.count("\n")
    assert [i for i, line in enumerate(text.splitlines()) if "return" in line] == [3]  # the same line number


def test_mixed_or_inconsistent_indentation_is_left_alone_and_may_not_parse():
    assert runnable.dedent("def f():\n    return 1\n  x = 2\n") == "def f():\n    return 1\n  x = 2\n"
    assert not python_runnable("    def f():\n        return 1\n  x = 2\n")   # no common indent: unchanged, no parse
    assert not python_runnable("    import requests\n    requests.get('x')")   # still refused after dedent
    assert not python_runnable("    def f(:\n        pass")


def test_an_indented_javascript_excerpt_is_runnable_and_the_old_refusals_stand():
    assert javascript_runnable("    static add(a, b) {\n        return a + b;\n    }\n".replace("static ", "function "))
    assert javascript_runnable("    const fs = require('fs');\n    console.log(fs.existsSync('.'));\n")
    assert not javascript_runnable("    document.title = 'x';\n")
    assert not javascript_runnable("    function A() {\n      return <div/>;\n    }\n")
    assert not javascript_runnable("    import axios from 'axios';\n")
