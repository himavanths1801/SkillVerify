"""The sandbox images with packages: the allowlists in api/runnable.py against the lists in docker/, the DOM command
variant, the C/C++ header rules, the constant commands and the build scripts. Text checks and a fake executor: no Docker."""
import json
import re
from pathlib import Path

import pytest
from test_api_run_support import GOOD_DOCKER, FakeExecutor, primed_sandbox, run_clock, sandbox_env  # noqa: F401

from api import runnable, runner
from api.runnable import (NODE_CHOSEN_PACKAGES, NODE_PACKAGES, PYTHON_PACKAGES, c_runnable, cpp_runnable, javascript_runnable,
                          python_runnable, uses_dom)
from api.runner import LANGUAGES, DockerRunner

DOCKER = Path(__file__).resolve().parent.parent / "docker"


def normal(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def requirement_names(filename):
    names = {}
    for line in (DOCKER / filename).read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0].strip()
        if line:
            name, _, version = line.partition("==")
            names[normal(name)] = version
    return names


def make():
    executor = FakeExecutor(answers=dict(GOOD_DOCKER))
    return DockerRunner(executor), executor


def after(args, flag):
    return args[args.index(flag) + 1]


# -- Python ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("code", [
    "import os", "import json, sys", "import requests", "import yaml", "import flask", "from flask_cors import CORS",
    "from flask_socketio import SocketIO", "import socketio", "import fastapi", "from pydantic import BaseModel",
    "import httpx", "from sqlalchemy import create_engine", "import pymongo", "import mongomock", "import numpy as np",
    "import pandas as pd", "from sklearn.linear_model import LinearRegression", "import scipy.stats",
    "import matplotlib.pyplot as plt", "import pytest", "from bs4 import BeautifulSoup", "from dateutil import parser",
    "from jinja2 import Template", "import click", "from tqdm import tqdm", "import os, numpy, pandas",
    "def f():\n    import numpy\n    return numpy.zeros(2)",
])
def test_stdlib_and_image_packages_are_runnable(code):
    assert python_runnable(code) and runner.runnable("python", code)


@pytest.mark.parametrize("code", [
    "from . import x", "from .models import User", "import my_local_module", "import tensorflow", "import torch",
    "import numpy, tensorflow", "import sklearn_extra", "import PyYAML", "import scikit_learn", "import beautifulsoup4",
    "import django", "import boto3", "from app import create_app", "import yaml2",
])
def test_relative_local_and_unlisted_imports_are_not_runnable(code):
    assert not python_runnable(code) and not runner.runnable("python", code)


def test_every_package_in_the_requirements_has_an_import_name_and_the_other_way_round():
    installed = requirement_names("python-requirements.txt")
    mapped = {normal(name) for name in PYTHON_PACKAGES}
    assert installed.keys() == mapped
    assert all(names and all(isinstance(n, str) and n for n in names) for names in PYTHON_PACKAGES.values())


def test_the_python_requirements_are_pinned_and_covered_by_the_constraints():
    installed, locked = requirement_names("python-requirements.txt"), requirement_names("python-constraints.txt")
    assert all(re.fullmatch(r"\d+(\.\d+)*", version) for version in installed.values())
    assert all(locked[name] == version for name, version in installed.items())


# -- JavaScript -----------------------------------------------------------------------------------------------------
def test_the_node_allowlist_equals_the_package_file():
    data = json.loads((DOCKER / "node-packages.json").read_text(encoding="utf-8"))
    assert NODE_CHOSEN_PACKAGES == frozenset(data["dependencies"]) and NODE_CHOSEN_PACKAGES <= NODE_PACKAGES
    assert all(re.fullmatch(r"\d+\.\d+\.\d+", version) for version in data["dependencies"].values())


@pytest.mark.parametrize("package", sorted(NODE_CHOSEN_PACKAGES))
def test_each_image_package_is_runnable_with_require_and_import(package):
    assert javascript_runnable(f"const x = require('{package}');\nconsole.log(typeof x);")
    assert javascript_runnable(f'import x from "{package}";\nconsole.log(typeof x);')
    assert javascript_runnable(f"import {{ a }} from '{package}/sub/path';\n")
    assert runner.runnable("javascript", f"const x = require('{package}');")


@pytest.mark.parametrize("code", [
    "const x = require('left-pad');", "import x from 'react';", "import x from 'lodash.debounce';",
    "import x from '@scope/lodash';", "import x from 'node:lodash';", "const m = await import('lodash');",
    "const m = import('lodash');", "require('./lodash')", "import x from '../uuid';", "import x from '/lodash';",
    "const n = 'lodash';\nrequire(n);", "function App() { return <div>hi</div>; }", "const A = () => <B />;",
    "const x: number = 1;", "interface A { a: string }", "enum Color { Red }", "type A = string;",
    "const y = x as string;", "let a: string[] = [];", "import type { A } from 'uuid';",
])
def test_unlisted_dynamic_local_jsx_and_typescript_javascript_is_not_runnable(code):
    assert not javascript_runnable(code) and not runner.runnable("javascript", code)


@pytest.mark.parametrize("code", [
    "const card = document.createElement('article');\ncard.textContent = 'x';", "window.addEventListener('load', f);",
    "console.log(navigator.userAgent);", "localStorage.setItem('a', 1);", "sessionStorage.clear();",
    "class A extends HTMLElement {}", "const e = new CustomEvent('x');", "const e = new Event('x');",
    "if (a instanceof Node) {}", "if (a instanceof Event) {}",
])
def test_browser_code_is_runnable_and_asks_for_the_dom_variant(code):
    assert javascript_runnable(code) and runner.runnable("javascript", code) and uses_dom(code)


@pytest.mark.parametrize("code", [
    "console.log(1)", "class Node { constructor(v) { this.v = v; } }\nconsole.log(new Node(1));",
    "const e = new EventEmitter();",
])
def test_plain_code_does_not_ask_for_the_dom(code):
    assert not uses_dom(code)


def test_the_dom_variant_is_one_of_two_constant_commands_and_never_contains_the_code():
    docker, executor = make()
    docker.run("javascript", "console.log(1)")
    docker.run("javascript", "console.log(document.title)")
    docker.run("python", "document = 1")
    plain, dom, python = executor.started
    assert plain[-5:] == ["-w", "/opt/sandbox", "skillverify/node:1", "node", "-"]
    assert dom[-7:] == ["-w", "/opt/sandbox", "skillverify/node:1", "node", "-r", "/opt/sandbox/dom-prelude.cjs", "-"]
    assert "-w" not in python and python[-3:] == ["skillverify/python:1", "python", "-"]
    assert all("document" not in arg and "console" not in arg for args in (plain, dom) for arg in args)
    assert LANGUAGES["javascript"]["dom_command"] == ["node", "-r", runner.DOM_PRELUDE, "-"]
    assert docker.command("javascript", "sv-run-x", True)[-1] == "-" and docker.command("python", "sv-run-x", True)[-2:] == ["python", "-"]


def test_the_dom_prelude_exposes_the_documented_globals():
    text = (DOCKER / "dom-prelude.cjs").read_text(encoding="utf-8")
    for name in ("window", "document", "navigator", "localStorage", "HTMLElement", "Node", "Event", "CustomEvent"):
        assert f'"{name}"' in text
    assert "new JSDOM" in text and text.count("new JSDOM") == 1 and "jsdom" in NODE_PACKAGES


# -- C and C++ ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("code", [
    "#include <stdio.h>", "#include <stdlib.h>\n#include <string.h>\n#include <math.h>", "#include <stdint.h>",
    "#include <unistd.h>\n#include <pthread.h>", "#include <sys/socket.h>\n#include <arpa/inet.h>",
    "#include <sqlite3.h>", "#include <zlib.h>", "#include <openssl/sha.h>\n#include <openssl/evp.h>",
    "  #  include  <stdio.h>", "#include<stdio.h>", "#include < stdio.h >",
])
def test_c_allows_standard_posix_and_installed_headers(code):
    assert c_runnable(code) and runner.runnable("c", code)


@pytest.mark.parametrize("code", [
    "#include <iostream>", "#include <vector>", "#include <nlohmann/json.hpp>\n#include <iostream>", "#include <curl/curl.h>",
    "#include <gtest/gtest.h>", "#include <SDL2/SDL.h>", "#include <stdio.h>\n#include <curl/curl.h>",
    '#include "util.h"', '#include "sqlite3.h"', "#include <windows.h>", "#include <conio.h>", "#include <bits/stdc++.h>",
])
def test_c_refuses_cpp_only_unknown_and_local_headers(code):
    assert not c_runnable(code) and not runner.runnable("c", code)


@pytest.mark.parametrize("code", [
    "#include <iostream>\n#include <vector>", "#include <bits/stdc++.h>", "#include <cstdio>\n#include <cmath>",
    "#include <stdio.h>\n#include <iostream>", "#include <sqlite3.h>", "#include <zlib.h>", "#include <openssl/sha.h>",
    "#include <nlohmann/json.hpp>", "#include <boost/algorithm/string.hpp>\n#include <boost/lexical_cast.hpp>",
    "#include <unistd.h>\n#include <thread>", "// #include <curl/curl.h>\n#include <iostream>",
])
def test_cpp_allows_standard_posix_and_installed_headers(code):
    assert cpp_runnable(code) and runner.runnable("cpp", code)


@pytest.mark.parametrize("code", [
    "#include <curl/curl.h>", "#include <gtest/gtest.h>", "#include <SDL2/SDL.h>", "#include <iostream>\n#include <eigen3/Eigen/Dense>",
    '#include "mine.hpp"', "#include <windows.h>", "#include <QtCore>", "#include <boostx/a.hpp>", "#include <nlohmann.h>",
])
def test_cpp_refuses_unknown_and_local_headers(code):
    assert not cpp_runnable(code) and not runner.runnable("cpp", code)


def test_c_and_cpp_link_the_installed_libraries_and_share_one_image():
    flags = "-lsqlite3 -lz -lssl -lcrypto -lm -lpthread"
    assert flags in runner.C_SCRIPT and flags in runner.CPP_SCRIPT
    assert LANGUAGES["c"]["image_setting"] == LANGUAGES["cpp"]["image_setting"] == "SANDBOX_IMAGE_GCC"
    assert LANGUAGES["c"]["check"] is c_runnable and LANGUAGES["cpp"]["check"] is cpp_runnable


# -- images, settings, build scripts --------------------------------------------------------------------------------------
def test_the_default_images_are_ours_and_java_is_unchanged():
    assert runner.IMAGES == {"SANDBOX_IMAGE_PYTHON": "skillverify/python:1", "SANDBOX_IMAGE_NODE": "skillverify/node:1",
                             "SANDBOX_IMAGE_GCC": "skillverify/gcc:1", "SANDBOX_IMAGE_JAVA": "eclipse-temurin:21-jdk-alpine"}
    for image, dockerfile in (("skillverify/python:1", "python.Dockerfile"), ("skillverify/node:1", "node.Dockerfile"),
                              ("skillverify/gcc:1", "gcc.Dockerfile")):
        for script in ("build-images.sh", "build-images.bat"):
            text = (DOCKER / script).read_text(encoding="utf-8")
            assert f"-f {dockerfile} -t {image} " in text, (script, image)
        assert (DOCKER / dockerfile).is_file()


def test_the_dockerfiles_install_what_the_lists_say():
    assert "python:3.12-slim" in (DOCKER / "python.Dockerfile").read_text(encoding="utf-8")
    assert "node:22-alpine" in (DOCKER / "node.Dockerfile").read_text(encoding="utf-8")
    gcc = (DOCKER / "gcc.Dockerfile").read_text(encoding="utf-8")
    for library in ("libsqlite3-dev", "nlohmann-json3-dev", "libboost-dev", "zlib1g-dev", "libssl-dev"):
        assert library in gcc
    python = (DOCKER / "python.Dockerfile").read_text(encoding="utf-8")
    for line in ("HOME=/tmp", "MPLCONFIGDIR=/tmp/mpl", "MPLBACKEND=Agg", "PYTHONDONTWRITEBYTECODE=1", "OMP_NUM_THREADS=1",
                 "OPENBLAS_NUM_THREADS=1", "MKL_NUM_THREADS=1"):
        assert line in python


def test_the_memory_limits_follow_the_measurements():
    assert LANGUAGES["python"]["min_memory_mb"] == 256 and LANGUAGES["cpp"]["min_memory_mb"] == 512
    assert LANGUAGES["sql"]["min_memory_mb"] == 0 and LANGUAGES["sql"]["image_setting"] == "SANDBOX_IMAGE_PYTHON"
    docker, executor = make()
    docker.run("sql", json.dumps({"setup": "", "query": "select 1"}))
    assert after(executor.started[0], "--memory") == "128m"  # the SQL language keeps its own small limit


def test_a_missing_image_says_which_script_to_run():
    from api.runner import Availability
    health = Availability(True, True, {"python": False, "javascript": True}).health()
    assert health["reason"] == "image_missing" and "build-images" in health["hint"]
    assert "hint" not in Availability(True, True, {"python": True}).health()
    assert "hint" not in Availability(True, False, {"python": False}).health()
    assert runnable.python_runnable("import numpy") is True  # the check does not look at the images: availability does


# -- everything installed in the image, dependencies included (docker/python-import-names.txt, node-package-names.txt) ---
def generated(filename):
    lines = (DOCKER / filename).read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("# Generated file")
    return [line for line in lines if not line.startswith("#")]


PROJECT_LOCAL = ["test", "tests", "util", "utils", "main", "app", "config", "models", "solution", "src", "lib", "common",
                 "core", "helpers", "settings", "setup", "docs", "examples", "scripts"]


@pytest.mark.parametrize("name", ["urllib3", "certifi", "idna", "werkzeug", "jinja2", "markupsafe", "typing_extensions",
                                  "charset_normalizer", "itsdangerous", "blinker", "starlette", "anyio", "soupsieve", "bs4"])
def test_dependencies_installed_in_the_python_image_are_runnable_imports(name):
    assert python_runnable(f"import {name}") and python_runnable(f"from {name} import x") and python_runnable(f"import {name}.sub")


@pytest.mark.parametrize("name", PROJECT_LOCAL + ["tensorflow", "six", "my_local_module"])
def test_project_local_and_uninstalled_python_names_are_refused(name):
    assert not python_runnable(f"import {name}") and not python_runnable(f"from {name} import *")
    assert not python_runnable(f"from {name} import *\ndef f():\n    # x")


def test_the_generated_python_list_is_clean_and_covers_the_chosen_packages():
    names = generated("python-import-names.txt")
    assert len(names) == len(set(names)) > 50 and names == sorted(names)
    assert all(name.isidentifier() and not name.startswith("__") for name in names)
    assert {name for module in PYTHON_PACKAGES.values() for name in module} <= set(names)
    assert not set(names) & set(PROJECT_LOCAL) and not set(names) & sys_stdlib()
    assert runnable._PYTHON_MODULES == frozenset(names)


def sys_stdlib():
    import sys
    return set(sys.stdlib_module_names)


@pytest.mark.parametrize("code,expected", [
    ("const qs = require('qs');", True), ("import debug from 'debug';", True), ("import x from 'lodash/fp';", True),
    ("import b from '@exodus/bytes';", True), ("import b from '@exodus/bytes/sub/path';", True), ("import x from 'body-parser';", True),
    ("import React from 'react';", False), ("import x from 'react-dom';", False), ("require('./helpers')", False),
    ("require('../qs')", False), ("require('util-local')", False), ("import x from '@exodus/other';", False),
    ("import x from '@exodus';", False), ("const m = import('qs');", False), ("const a: number = 1;\nrequire('qs')", False),
])
def test_dependencies_in_the_node_image_are_runnable_imports(code, expected):
    assert javascript_runnable(code) is expected


def test_the_generated_node_list_is_clean_and_has_no_react():
    names = generated("node-package-names.txt")
    assert len(names) == len(set(names)) > 50 and names == sorted(names)
    assert all(re.fullmatch(r"(@[a-z0-9._-]+/)?[a-z0-9][a-z0-9._-]*", name) for name in names)
    assert NODE_CHOSEN_PACKAGES <= set(names) and {"qs", "debug", "accepts"} <= set(names)
    assert not set(names) & {"react", "react-dom", "typescript"} and not set(names) & set(PROJECT_LOCAL)
    assert NODE_PACKAGES == frozenset(names)


def test_a_missing_or_empty_generated_list_falls_back_to_the_chosen_packages(tmp_path):
    fallback = frozenset({"a"})
    assert runnable._load_names(tmp_path / "nope.txt", fallback) == fallback
    (tmp_path / "empty.txt").write_text("# only a comment\n\n", encoding="utf-8")
    assert runnable._load_names(tmp_path / "empty.txt", fallback) == fallback
    (tmp_path / "list.txt").write_text("# header\nx\n  y  \n\n", encoding="utf-8")
    assert runnable._load_names(tmp_path / "list.txt", fallback) == {"x", "y"}


def test_the_scripts_that_generate_the_lists_exist_and_are_documented():
    readme = (DOCKER / "README.md").read_text(encoding="utf-8")
    for name in ("list-python-modules.py", "list-node-packages.js", "python-import-names.txt", "node-package-names.txt"):
        assert (DOCKER / name).is_file() and name in readme
        assert name in (DOCKER / "build-images.sh").read_text(encoding="utf-8")
        assert name in (DOCKER / "build-images.bat").read_text(encoding="utf-8")
