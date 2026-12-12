"""Which starter code the runner will accept: stdlib or image-package Python and plain Node code. Text checks only."""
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
    "import tensorflow", "import torch.nn", "from . import sibling", "import my_local_module",
    "from .models import User", "from .. import x", "def f(:\n    pass", "print 'py2'", "x = (", "import os\nimport django",
    "class A:\nreturn", "x = 1\x00", "def f():\n  import tensorflow\n  return 1", "import requests\nimport boto3",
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
    "import React from 'react';", "const _ = require('left-pad');", "require('./local')",
    "import x from './local.js';", "export * from './local';", "export { y } from 'socket.io';", "import 'side-effect-pkg';",
    "const name = 'fs';\nrequire(name);", "const m = await import('left-pad');", "const m = import('fs');",
    "const x: number = 1;", "interface A { b: string }", "type A = { b: string };", "import type { A } from 'a';",
    "function App() {\n  return (\n    <div>Hello</div>\n  );\n}", "const App = () => <div />;",
    "const App = () => (\n  <Panel title='x' />\n);", "function A() { return <p>hi</p>; }",
    "const html = '<div>hello</div>';", "const x = (<b>bold</b>);",
])
def test_browser_jsx_and_third_party_javascript_is_not_runnable(code):
    assert not javascript_runnable(code) and not runner.runnable("javascript", code)


def test_other_languages_are_never_runnable():
    for language in ("typescript", "jsx", "tsx", "html", "css", "other", "", "Python", "go"):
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
    assert not python_runnable("    import tensorflow\n    tensorflow.x()")   # still refused after dedent
    assert not python_runnable("    def f(:\n        pass")


def test_an_indented_javascript_excerpt_is_runnable_and_the_old_refusals_stand():
    assert javascript_runnable("    static add(a, b) {\n        return a + b;\n    }\n".replace("static ", "function "))
    assert javascript_runnable("    const fs = require('fs');\n    console.log(fs.existsSync('.'));\n")
    assert javascript_runnable("    document.title = 'x';\n")
    assert not javascript_runnable("    import left from 'left-pad';\n")
    assert not javascript_runnable("    function A() {\n      return <div/>;\n    }\n")
    assert javascript_runnable("    import axios from 'axios';\n")


# -- starters that end in an empty stub (a comment-only body) ------------------------------------------------------
FUNCTION_STUB = """import requests
import yaml
from typing import List, Tuple
from urllib.parse import urlparse

def split_topic_tags(topic_tags: List[dict]) -> Tuple[List[str], List[str]]:
    # TODO: implement"""
METHOD_STUB = """class Spider:
    @staticmethod
    def format_question_detail(question_detail: dict, qid: str = None) -> dict:
        # TODO: implement
"""
NESTED_STUBS = "class A:\n    def method(self):\n        # nothing yet\n\n        def inner():\n            # nothing either"


@pytest.mark.parametrize("code", [
    FUNCTION_STUB, FUNCTION_STUB + "\n", METHOD_STUB, NESTED_STUBS, "def f(\n    a,\n    b,\n):\n    # x\n\nx = 1\n",
    "if True:\n    # x\nprint(1)", "    @staticmethod\n    def f(a):\n        # TODO\n",   # an indented excerpt, dedented first
    "def f():\n    # a\n    # b\n\n\nclass B:\n    # c\n",
])
def test_a_stub_with_a_comment_only_body_is_runnable(code):
    assert python_runnable(code) and runner.runnable("python", code)


@pytest.mark.parametrize("code", [
    "def f(:\n    # x", "def f():\n    # x\n  y = (", FUNCTION_STUB + "\nfrom util import *", "import my_local_module\ndef f():\n    # x",
    "import tensorflow\ndef f():\n    # x", "from . import x\ndef f():\n    # x", "x = 1\n  y = 2", "def f():\nreturn 1",
])
def test_a_stub_is_not_runnable_when_anything_else_is_wrong(code):
    assert not python_runnable(code) and not runner.runnable("python", code)


def test_more_empty_stubs_than_the_repair_limit_are_not_runnable():
    def stubs(count):
        return "".join(f"def f{i}():\n    # nothing yet\n" for i in range(count))
    assert python_runnable(stubs(5)) and not python_runnable(stubs(7))


def test_the_repair_is_for_the_check_only_the_text_is_not_changed():
    assert FUNCTION_STUB.endswith("# TODO: implement") and "pass" not in FUNCTION_STUB
    with pytest.raises(IndentationError):
        compile(FUNCTION_STUB, "<stub>", "exec")


def test_other_languages_get_no_repair():
    assert runner.runnable("c", "int f() {") is True and runner.runnable("sql", "x") is True  # no parse step at all
