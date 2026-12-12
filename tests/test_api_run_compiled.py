"""C, C++ and Java in the runner: the exact commands, the constant script, compile failures, the longer deadline,
detection, runnable checks and can_run per image. Fake command executor and fake clock: no Docker is used here."""
import logging

import pytest
from test_api_assessments_support import build, clock, folder, make_env  # noqa: F401 (fixtures)
from test_api_run_route import ALL_TRUE, ScriptRunner, can_run, custom, run  # noqa: F401
from test_api_run_support import CODE_MARK, GOOD_DOCKER, OUTPUT_MARK, FakeExecutor, FakeProcess, endless  # noqa: F401
from test_api_run_support import primed_sandbox, run_clock, sandbox_env  # noqa: F401 (fixtures)

from api import assessments, runner
from api.runnable import c_runnable, java_runnable
from api.runner import COMPILE_FAILED_CODE, LANGUAGES, DockerRunner, RunResult

NAME = r"sv-run-[0-9a-f]{16}"
HOSTILE = ('int main() { /* $(touch /tmp/x) `id` \'" ; */ puts("EOF"); return 0; }\n'
           "// EOF\n'; touch /tmp/pwned; echo '\nEOF\n$(rm -rf /)\n" + CODE_MARK + "\n")


def make(process=None, answers=None, **kwargs):
    executor = FakeExecutor(process=process, answers=answers if answers is not None else dict(GOOD_DOCKER), **kwargs)
    return DockerRunner(executor), executor


def after(args, flag):
    return args[args.index(flag) + 1]


def envs(args):
    return [args[i + 1] for i, a in enumerate(args) if a == "-e"]


EXPECTED = {  # language: (image, memory, pids, script)
    "c": ("gcc:14", "256m", "128", runner.C_SCRIPT),
    "cpp": ("gcc:14", "384m", "128", runner.CPP_SCRIPT),
    "java": ("eclipse-temurin:21-jdk-alpine", "512m", "256", runner.JAVA_SCRIPT),
}


@pytest.mark.parametrize("language", ["c", "cpp", "java"])
def test_the_command_of_a_compiled_language(language):
    image, memory, pids, script = EXPECTED[language]
    docker, executor = make()
    docker.run(language, HOSTILE)
    args = executor.started[0]
    name = after(args, "--name")
    assert args == ["docker", "run", "--rm", "-i", "--name", name, "--pull", "never", "--network", "none",
                    "--memory", memory, "--memory-swap", memory, "--cpus", "0.5", "--pids-limit", pids, "--read-only",
                    "--tmpfs", "/tmp:rw,exec,nosuid,size=64m", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "--user", "65534:65534", "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "PYTHONUNBUFFERED=1",
                    "-e", "TMPDIR=/tmp", "-e", "HOME=/tmp", "--ulimit", "nofile=64:64", image, "sh", "-c", script]
    assert not any(CODE_MARK in a or "touch /tmp" in a for a in args)  # the code is never in an argument
    for flag in ("-v", "--volume", "--mount", "-p", "--publish", "--env-file", "--privileged"):
        assert flag not in args


@pytest.mark.parametrize("language", ["c", "cpp", "java"])
def test_the_script_is_a_constant_and_the_code_goes_on_stdin_only(language):
    process = FakeProcess()
    docker, executor = make(lambda: process)
    docker.run(language, HOSTILE)
    docker.run(language, "int main(void) { return 0; }\n")
    first, second = executor.started
    assert first[-3:] == second[-3:] == ["sh", "-c", EXPECTED[language][3]]  # identical for any input
    assert first[-1] is LANGUAGES[language]["command"][2]
    assert process.stdin.decode().startswith(HOSTILE) and process.stdin_closed
    assert all(isinstance(a, str) for a in first)


def test_compiled_scripts_never_use_the_code_as_anything_but_a_file():
    for script in (runner.C_SCRIPT, runner.CPP_SCRIPT, runner.JAVA_SCRIPT):
        assert "eval" not in script and "$@" not in script and "$1" not in script
        assert script.count("exit 222") >= 2                      # every build step ends with the compile code
        assert 'if [ "$rc" -eq 222 ]; then rc=1; fi' in script    # a program can never pretend to be a compile failure
        assert "</dev/null" in script                             # the program's own stdin is empty
    assert "-x c " in runner.C_SCRIPT and "-x c++ -std=c++17" in runner.CPP_SCRIPT and "-lm" in runner.C_SCRIPT
    java = runner.JAVA_SCRIPT
    assert "[!A-Za-z0-9_]" in java and "-Xmx192m" in java and "-XX:+UseSerialGC" in java and "-d /tmp/out" in java
    assert 's/^[[:space:]]*package[[:space:]][^;]*;/ /' in java  # blanked, not deleted: the line numbers stay


def test_python_and_javascript_keep_exactly_their_flags():
    docker, executor = make()
    docker.run("python", "pass")
    docker.run("javascript", "pass")
    for args in executor.started:
        assert after(args, "--pids-limit") == "64" and after(args, "--tmpfs") == "/tmp:rw,size=16m"
        assert envs(args) == ["PYTHONDONTWRITEBYTECODE=1", "PYTHONUNBUFFERED=1"] and "exec" not in after(args, "--tmpfs")


def test_memory_is_the_larger_of_the_setting_and_the_table_minimum_never_above_1024(monkeypatch):
    sandbox_env(monkeypatch, SANDBOX_MEMORY_MB="512")
    docker, executor = make()
    for language in ("python", "c", "cpp", "java"):
        docker.run(language, "x")
    assert [after(a, "--memory") for a in executor.started] == ["512m", "512m", "512m", "512m"]
    sandbox_env(monkeypatch, SANDBOX_MEMORY_MB="64")
    docker, executor = make()
    for language in ("python", "c", "cpp", "java"):
        docker.run(language, "x")
    assert [after(a, "--memory") for a in executor.started] == ["64m", "256m", "384m", "512m"]
    monkeypatch.setitem(LANGUAGES, "java", {**LANGUAGES["java"], "min_memory_mb": 4000})
    docker, executor = make()
    docker.run("java", "x")
    assert after(executor.started[0], "--memory") == after(executor.started[0], "--memory-swap") == "1024m"


def test_the_compiler_images_follow_their_settings(monkeypatch):
    sandbox_env(monkeypatch, SANDBOX_IMAGE_GCC="gcc:13", SANDBOX_IMAGE_JAVA="my/jdk:17")
    docker, executor = make()
    for language in ("c", "cpp", "java"):
        docker.run(language, "x")
    assert [a[a.index("sh") - 1] for a in executor.started] == ["gcc:13", "gcc:13", "my/jdk:17"]


# --------------------------------------------------------------------------
# compile failure, run failure, the longer deadline
# --------------------------------------------------------------------------
def test_a_compile_failure_is_phase_compile_and_status_error():
    docker, _ = make(FakeProcess(err=b"src.c:1:1: error: expected ';'\n", code=COMPILE_FAILED_CODE))
    result = docker.run("c", "int main() {")
    assert (result.status, result.phase, result.exit_code) == ("error", "compile", None)
    assert result.stderr == "src.c:1:1: error: expected ';'\n"


def test_a_failing_run_of_a_compiled_program_is_phase_run():
    docker, _ = make(FakeProcess(out=b"x", err=b"Segmentation fault\n", code=139))
    result = docker.run("cpp", "int main() { return *(int*)0; }")
    assert (result.status, result.phase, result.exit_code) == ("error", "run", 139)
    docker, _ = make(FakeProcess(out=b"hi\n"))
    ok = docker.run("java", "class Main {}")
    assert (ok.status, ok.phase, ok.exit_code, ok.stdout) == ("ok", "run", 0, "hi\n")


def test_the_reserved_code_means_nothing_for_python_and_javascript():
    for language in ("python", "javascript"):
        docker, _ = make(FakeProcess(code=COMPILE_FAILED_CODE))
        result = docker.run(language, "import sys; sys.exit(222)")
        assert (result.status, result.phase, result.exit_code) == ("error", "run", 222)


def test_the_deadline_of_a_compiled_language_has_the_extra_seconds(monkeypatch):
    sandbox_env(monkeypatch, RUN_TIMEOUT_SECONDS="3", COMPILE_EXTRA_SECONDS="5")
    waited = []
    monkeypatch.setattr(runner, "_wait", lambda event, seconds: waited.append(seconds) or event.is_set())
    results = {}
    for language in ("python", "c", "java"):
        docker, executor = make(FakeProcess(hang=True))
        results[language] = docker.run(language, "x")
    assert waited == [3, 8, 8]
    assert results["python"].stderr == "The run took longer than 3 seconds and was stopped."
    for language in ("c", "java"):
        assert results[language].status == "timeout" and results[language].phase == "run"
        assert results[language].stderr == "The run took longer than 8 seconds and was stopped."


def test_a_timeout_in_a_compiled_run_kills_and_removes_the_container(monkeypatch):
    monkeypatch.setattr(runner, "_wait", lambda event, seconds: event.is_set())
    process = FakeProcess(hang=True)
    docker, executor = make(process)
    docker.run("java", "x")
    name = after(executor.started[0], "--name")
    assert process.killed.is_set()
    assert [c for c in executor.quick_calls if c[:2] in (["docker", "kill"], ["docker", "rm"])] == [
        ["docker", "kill", name], ["docker", "rm", "-f", name]]


def test_no_extra_seconds_when_the_setting_is_zero(monkeypatch):
    sandbox_env(monkeypatch, RUN_TIMEOUT_SECONDS="4", COMPILE_EXTRA_SECONDS="0")
    waited = []
    monkeypatch.setattr(runner, "_wait", lambda event, seconds: waited.append(seconds) or event.is_set())
    docker, _ = make(FakeProcess(hang=True))
    docker.run("cpp", "x")
    assert waited == [4]


def test_the_output_cap_counts_compiler_output_too(monkeypatch):
    sandbox_env(monkeypatch, RUN_MAX_OUTPUT_CHARS="1000")
    docker, _ = make(FakeProcess(err=endless(b"e" * 300), hang=True))
    result = docker.run("c", "x")
    assert result.truncated is True and result.status == "error" and result.stderr.startswith("e" * 1000)


# --------------------------------------------------------------------------
# detection and runnable checks
# --------------------------------------------------------------------------
@pytest.mark.parametrize("path,tag", [
    ("src/a.c", "c"), ("include/a.h", "c"), ("src/a.cpp", "cpp"), ("a.cc", "cpp"), ("a.cxx", "cpp"), ("a.hpp", "cpp"),
    ("a.hh", "cpp"), ("A.C", "c"), ("src/Main.java", "java"), ("a.py", "python"), ("a.rs", "other"),
])
def test_the_language_tag_follows_the_extension(path, tag):
    assert assessments.language_of({"why": {"path": path}}) == tag
    assert tag in assessments.LANGUAGES


@pytest.mark.parametrize("code,expected", [
    ("#include <stdio.h>\nint f(int a) { return a; }\n", True), ("", True), ("int x;", True),
    ('#include "util.h"\nint f();', False), ('  #  include  "x.h"\n', False), ("// #include \"x.h\"\nint a;", True),
    ("#include <vector>\nstd::vector<int> v;", True),
])
def test_c_and_cpp_are_not_runnable_with_a_local_include(code, expected):
    assert c_runnable(code) is expected and runner.runnable("c", code) is expected and runner.runnable("cpp", code) is expected


@pytest.mark.parametrize("code,expected", [
    ("import java.util.List;\nimport java.util.*;\nimport javax.swing.JFrame;\nclass A {}", True),
    ("package com.shop;\nimport java.util.List;\npublic class A {}", True), ("class A { int f() { return 1; } }", True),
    ("import static java.lang.Math.max;\nclass A {}", True), ("import org.springframework.stereotype.Service;", False),
    ("import android.os.Bundle;", False), ("import java.util.List;\nimport com.google.common.base.Joiner;", False),
    ("  import   lombok.Data ;", False), ("// import org.x.Y;\nclass A {}", True),
])
def test_java_is_runnable_only_with_jdk_imports(code, expected):
    assert java_runnable(code) is expected and runner.runnable("java", code) is expected


# --------------------------------------------------------------------------
# can_run per image, and the route
# --------------------------------------------------------------------------
STARTERS = [("a.c", "int add(int a, int b) { return a + b; }"), ("a.cpp", "int add(int a, int b) { return a + b; }"),
            ("A.java", "public class A { static int add(int a, int b) { return a + b; } }"),
            ("b.c", '#include "own.h"\nint x;'), ("B.java", "import org.apache.Foo;\nclass B {}")]


def test_can_run_follows_the_availability_of_each_image(make_env, clock, folder, monkeypatch):
    answers = {"docker image inspect --format {{.Id}} gcc:14": (1, ""), **GOOD_DOCKER}  # the specific answer first
    rig = custom(make_env, clock, folder, monkeypatch, STARTERS, DockerRunner(FakeExecutor(answers=answers)))
    assert can_run(rig) == [False, False, True, False, False]  # no gcc image: c and cpp off; java on; refusals stay off
    assert [q["language"] for q in rig.student("GET").json()["questions"]] == ["c", "cpp", "java", "c", "java"]
    rig = custom(make_env, clock, folder.parent / "two", monkeypatch, STARTERS, DockerRunner(FakeExecutor(
        answers={"docker image inspect --format {{.Id}} eclipse-temurin:21-jdk-alpine": (1, ""), **GOOD_DOCKER})))
    assert can_run(rig) == [True, True, False, False, False]
    rig = custom(make_env, clock, folder.parent / "three", monkeypatch, STARTERS, DockerRunner(FakeExecutor(
        answers=dict(GOOD_DOCKER))))
    assert can_run(rig) == [True, True, True, False, False]


def test_the_route_returns_the_phase_and_runs_the_compiled_language(make_env, clock, folder, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    fake = ScriptRunner([RunResult("error", "", f"error: {OUTPUT_MARK}", None, 0.4, False, "compile"),
                         RunResult("ok", "hi\n", "", 0, 0.3)])
    rig = custom(make_env, clock, folder, monkeypatch, STARTERS[:3], fake)
    first = run(rig, "q_0001", f"int main() {{ /* {CODE_MARK} */").json()
    assert first["status"] == "error" and first["phase"] == "compile" and first["exit_code"] is None
    second = run(rig, "q_0003", "public class A { }").json()
    assert second["phase"] == "run" and second["stdout"] == "hi\n"
    assert fake.calls[0][0] == "c" and fake.calls[1][0] == "java"
    assert rig.status().json()["answers_with_code"] == 0
    for line in (r.getMessage() for r in caplog.records):
        assert CODE_MARK not in line and OUTPUT_MARK not in line
    for path in folder.rglob("*"):
        if path.is_file():
            assert CODE_MARK.encode() not in path.read_bytes() and OUTPUT_MARK.encode() not in path.read_bytes()


def test_not_runnable_compiled_questions_run_nothing(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner()
    rig = custom(make_env, clock, folder, monkeypatch, STARTERS, fake)
    assert run(rig, "q_0004").json() == {"status": "not_runnable"}
    assert run(rig, "q_0005").json() == {"status": "not_runnable"}
    assert fake.calls == []
