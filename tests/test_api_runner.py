"""The code runner: the exact docker command, results, timeout, output cap, busy, availability, clean-up, settings.
A fake command executor stands in for the processes: no Docker is used here."""
import logging
import re
import sys
import threading
import time

import pytest
from test_api_run_support import CODE_MARK, GOOD_DOCKER, OUTPUT_MARK, FakeExecutor, FakeProcess, endless  # noqa: F401
from test_api_run_support import primed_sandbox, run_clock, sandbox_env  # noqa: F401 (fixtures)

from api import runner, settings
from api.runner import DockerRunner, LANGUAGES, NullRunner, RunResult

NAME = re.compile(r"sv-run-[0-9a-f]{16}")
ALL_TRUE = {name: True for name in LANGUAGES}
ALL_FALSE = {name: False for name in LANGUAGES}


def make(process=None, answers=None, **kwargs):
    executor = FakeExecutor(process=process, answers=answers if answers is not None else dict(GOOD_DOCKER), **kwargs)
    return DockerRunner(executor), executor


def value_after(args, flag):
    return args[args.index(flag) + 1]


# --------------------------------------------------------------------------
# the exact command
# --------------------------------------------------------------------------
def test_the_python_command_has_every_isolation_flag_and_nothing_extra():
    docker, executor = make()
    result = docker.run("python", f"print('{CODE_MARK}')")
    assert result.status == "ok" and len(executor.started) == 1
    args = executor.started[0]
    name = value_after(args, "--name")
    assert NAME.fullmatch(name)
    assert args == ["docker", "run", "--rm", "-i", "--name", name, "--pull", "never", "--network", "none",
                    "--memory", "256m", "--memory-swap", "256m", "--cpus", "0.5", "--pids-limit", "64", "--read-only",
                    "--tmpfs", "/tmp:rw,size=16m", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "--user", "65534:65534", "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "PYTHONUNBUFFERED=1",
                    "--ulimit", "nofile=64:64", "skillverify/python:1", "python", "-"]


def test_the_node_command_uses_the_node_image_and_reads_the_program_from_stdin():
    docker, executor = make()
    docker.run("javascript", "console.log(1)")
    args = executor.started[0]
    assert args[-5:] == ["-w", "/opt/sandbox", "skillverify/node:1", "node", "-"] and value_after(args, "--network") == "none"


def test_no_mounts_no_ports_no_host_environment_and_the_code_is_never_in_the_arguments():
    docker, executor = make()
    docker.run("python", f"print('{CODE_MARK}')")
    args = executor.started[0]
    for flag in ("-v", "--volume", "--mount", "-p", "--publish", "-P", "--env-file", "--privileged", "--network=host",
                 "-w", "--workdir"):
        assert flag not in args
    assert [a for a in args if a == "-e"] == ["-e", "-e"]  # only the two fixed variables
    assert not any(CODE_MARK in a for a in args)
    assert not any(CODE_MARK in a for call in executor.quick_calls for a in call)


def test_the_code_goes_to_stdin_only_and_stdin_is_closed():
    process = FakeProcess()
    docker, _ = make(process)
    docker.run("python", f"print('{CODE_MARK}')\né")
    assert process.stdin.decode("utf-8") == f"print('{CODE_MARK}')\né" and process.stdin_closed


def test_every_run_has_its_own_random_container_name():
    docker, executor = make()
    for _ in range(3):
        docker.run("python", "pass")
    names = {value_after(args, "--name") for args in executor.started}
    assert len(names) == 3 and all(NAME.fullmatch(n) for n in names)


def test_python_and_javascript_excerpts_are_dedented_before_they_are_sent():
    for language in ("python", "javascript"):
        process = FakeProcess()
        docker, _ = make(process)
        docker.run(language, "    @staticmethod\n    def f():\n        return 1\n")
        assert process.stdin.decode() == "@staticmethod\ndef f():\n    return 1\n"
    process = FakeProcess()
    docker, _ = make(process)
    docker.run("python", "def f():\n    return 1\n  x = 2\n")  # no common indent: sent as typed
    assert process.stdin.decode() == "def f():\n    return 1\n  x = 2\n"


def test_the_command_follows_the_settings(monkeypatch):
    sandbox_env(monkeypatch, SANDBOX_MEMORY_MB="256", SANDBOX_CPUS="1", SANDBOX_IMAGE_PYTHON="my.registry/py:3.13",
                SANDBOX_IMAGE_NODE="node:20")
    docker, executor = make()
    docker.run("python", "pass")
    docker.run("javascript", "pass")
    python, node = executor.started
    assert value_after(python, "--memory") == value_after(python, "--memory-swap") == "256m"
    assert value_after(python, "--cpus") == "1" and python[-3] == "my.registry/py:3.13" and node[-3] == "node:20"


def test_a_language_can_set_its_own_memory_in_the_table(monkeypatch):
    monkeypatch.setitem(LANGUAGES, "python", {**LANGUAGES["python"], "memory_mb": 300})
    docker, executor = make()
    docker.run("python", "pass")
    assert value_after(executor.started[0], "--memory") == "300m"


def test_the_language_table_has_the_fields_a_later_step_needs():
    for name, spec in LANGUAGES.items():
        assert set(spec) == {"name", "image_setting", "default_image", "command", "memory_mb", "min_memory_mb", "pids",
                             "tmpfs", "extra_env", "compiled", "dedent", "config_env", "table", "workdir", "dom_command", "check"}, name
        assert isinstance(spec["command"], list) and spec["compiled"] is (name in ("c", "cpp", "java"))
    assert set(LANGUAGES) == {"python", "javascript", "c", "cpp", "java", "sql"}
    assert runner.IMAGES == {"SANDBOX_IMAGE_PYTHON": "skillverify/python:1", "SANDBOX_IMAGE_NODE": "skillverify/node:1",
                             "SANDBOX_IMAGE_GCC": "skillverify/gcc:1", "SANDBOX_IMAGE_JAVA": "eclipse-temurin:21-jdk-alpine"}


# --------------------------------------------------------------------------
# results
# --------------------------------------------------------------------------
def test_a_successful_run(run_clock):
    docker, _ = make(FakeProcess(out=b"4\n"), on_start=lambda: run_clock.advance(1.25))
    result = docker.run("python", "print(2+2)")
    assert result == RunResult("ok", "4\n", "", 0, 1.25, False, "run", None)


def test_a_non_zero_exit_is_an_error_with_its_stderr():
    docker, _ = make(FakeProcess(out=b"before\n", err=b"Traceback...\nValueError: boom\n", code=1))
    result = docker.run("python", "raise ValueError('boom')")
    assert (result.status, result.exit_code, result.stdout) == ("error", 1, "before\n")
    assert result.stderr == "Traceback...\nValueError: boom\n" and result.truncated is False and result.phase == "run"


def test_being_killed_for_memory_gets_a_plain_line():
    docker, _ = make(FakeProcess(code=137))
    result = docker.run("python", "x = 'a' * 10**10")
    assert result.status == "error" and result.exit_code == 137
    assert result.stderr == "The run was stopped because it used too much memory."


def test_output_is_decoded_as_utf8_with_replacement_even_across_chunks():
    snowman = "☃".encode()
    docker, _ = make(FakeProcess(out=[b"ok \xff ", snowman[:1], snowman[1:], b"\n", snowman[:2]]))
    assert docker.run("python", "pass").stdout == "ok � ☃\n�"


def test_a_program_that_ends_without_reading_its_input_is_not_a_problem():
    process = FakeProcess(out=b"done\n", write_error=BrokenPipeError(), close_error=ValueError())
    docker, _ = make(process)
    assert docker.run("python", "print('done')").status == "ok"


def test_a_pipe_closed_under_a_reader_ends_the_read_quietly():
    class Broken(FakeProcess):
        def read_stdout(self, size):
            raise ValueError("I/O operation on closed file")

    docker, _ = make(Broken(code=0))
    assert docker.run("python", "pass").status == "ok"


def test_docker_not_installed_is_unavailable_not_a_crash():
    docker, _ = make(start_error=FileNotFoundError("docker"))
    result = docker.run("python", "pass")
    assert (result.status, result.reason) == ("unavailable", "docker_not_running")


def test_an_unknown_language_is_unavailable():
    docker, executor = make()
    assert docker.run("cobol", "x").status == "unavailable" and executor.started == []


# --------------------------------------------------------------------------
# the time limit
# --------------------------------------------------------------------------
def test_a_run_over_the_limit_is_killed_by_name_and_removed(monkeypatch):
    sandbox_env(monkeypatch, RUN_TIMEOUT_SECONDS="3")
    waited = []
    monkeypatch.setattr(runner, "_wait", lambda event, seconds: waited.append(seconds) or event.is_set())
    process = FakeProcess(out=b"partial", hang=True)
    docker, executor = make(process)
    result = docker.run("python", "while True: pass")
    name = value_after(executor.started[0], "--name")
    assert waited == [3]
    assert result.status == "timeout" and result.exit_code is None and result.truncated is False
    assert result.stdout == "partial"
    assert result.stderr == "The run took longer than 3 seconds and was stopped."
    assert process.killed.is_set()
    stops = [call for call in executor.quick_calls if call[:2] in (["docker", "kill"], ["docker", "rm"])]
    assert stops == [["docker", "kill", name], ["docker", "rm", "-f", name]]  # killed first, removed after


def test_the_timeout_line_goes_under_existing_stderr(monkeypatch):
    monkeypatch.setattr(runner, "_wait", lambda event, seconds: event.is_set())
    docker, _ = make(FakeProcess(err=b"warning\n", hang=True))
    assert docker.run("python", "pass").stderr == "warning\nThe run took longer than 10 seconds and was stopped."
    docker, _ = make(FakeProcess(err=b"warning", hang=True))
    assert docker.run("python", "pass").stderr == "warning\nThe run took longer than 10 seconds and was stopped."


# --------------------------------------------------------------------------
# the output cap
# --------------------------------------------------------------------------
def test_endless_output_is_capped_killed_and_never_held_in_memory(monkeypatch):
    sandbox_env(monkeypatch, RUN_MAX_OUTPUT_CHARS="1000")
    process = FakeProcess(out=endless(b"x" * 400), hang=True)
    docker, executor = make(process)
    result = docker.run("python", "while True: print('x' * 400)")
    name = value_after(executor.started[0], "--name")
    assert result.truncated is True and result.status == "error" and result.exit_code is None
    assert result.stdout == "x" * 1000
    assert result.stderr == "The run was stopped because it printed too much output."
    assert process.reads <= 6  # the reader stopped at the cap: it did not keep pulling output
    assert ["docker", "kill", name] in executor.quick_calls and ["docker", "rm", "-f", name] in executor.quick_calls


def test_stderr_has_its_own_cap(monkeypatch):
    sandbox_env(monkeypatch, RUN_MAX_OUTPUT_CHARS="1000")
    docker, _ = make(FakeProcess(out=b"fine\n", err=endless(b"e" * 300), hang=True))
    result = docker.run("python", "pass")
    assert result.truncated is True and result.stdout == "fine\n"
    assert result.stderr.startswith("e" * 1000) and len(result.stderr) < 1100


def test_output_of_exactly_the_cap_is_not_truncated(monkeypatch):
    sandbox_env(monkeypatch, RUN_MAX_OUTPUT_CHARS="1000")
    docker, _ = make(FakeProcess(out=b"y" * 1000))
    result = docker.run("python", "pass")
    assert result.status == "ok" and result.truncated is False and result.stdout == "y" * 1000


def test_a_partial_character_at_the_end_does_not_break_the_cap(monkeypatch):
    sandbox_env(monkeypatch, RUN_MAX_OUTPUT_CHARS="1000")
    docker, _ = make(FakeProcess(out=[b"y" * 999, "☃".encode()[:2]]))
    result = docker.run("python", "pass")
    assert result.stdout == "y" * 999 + "�" and result.truncated is False


def test_a_program_that_ended_but_printed_more_than_the_cap_keeps_its_own_result(monkeypatch):
    sandbox_env(monkeypatch, RUN_MAX_OUTPUT_CHARS="1000")
    docker, executor = make(FakeProcess(out=[b"z" * 3000], code=0, exit_first=True))
    result = docker.run("python", "print('z' * 3000)")
    assert (result.status, result.exit_code, result.truncated) == ("ok", 0, True) and result.stdout == "z" * 1000
    assert not any(call[:2] == ["docker", "kill"] for call in executor.quick_calls)


def test_a_reader_that_never_finishes_after_the_exit_is_stopped(monkeypatch):
    monkeypatch.setattr(runner, "JOIN_SECONDS", 0.05)
    release = threading.Event()

    class Stuck(FakeProcess):
        def read_stdout(self, size):
            release.wait(2)
            return b""

    process = Stuck(code=0)
    docker, executor = make(process)
    result = docker.run("python", "pass")
    release.set()
    assert result.status == "error" and result.exit_code is None and process.killed.is_set()
    assert result.stderr == "The run could not be finished and was stopped."


# --------------------------------------------------------------------------
# at most N at once
# --------------------------------------------------------------------------
def test_when_every_slot_is_taken_the_next_run_is_busy_and_does_not_queue(monkeypatch):
    sandbox_env(monkeypatch, SANDBOX_MAX_CONCURRENT="1")
    gate = threading.Event()
    docker, executor = make(lambda: FakeProcess(out=b"1\n", gate=gate))
    first = []
    thread = threading.Thread(target=lambda: first.append(docker.run("python", "pass")))
    thread.start()
    for _ in range(200):
        if executor.started:
            break
        time.sleep(0.01)
    busy = docker.run("javascript", "pass")
    gate.set()
    thread.join(5)
    assert busy.status == "busy" and len(executor.started) == 1 and first[0].status == "ok"
    assert docker.run("python", "pass").status == "ok"  # the slot came back


def test_two_slots_allow_two_runs_at_once(monkeypatch):
    sandbox_env(monkeypatch, SANDBOX_MAX_CONCURRENT="2")
    gate = threading.Event()
    docker, executor = make(lambda: FakeProcess(gate=gate))
    results = []
    threads = [threading.Thread(target=lambda: results.append(docker.run("python", "pass"))) for _ in range(2)]
    for thread in threads:
        thread.start()
    for _ in range(200):
        if len(executor.started) == 2:
            break
        time.sleep(0.01)
    third = docker.run("python", "pass")
    gate.set()
    for thread in threads:
        thread.join(5)
    assert third.status == "busy" and [r.status for r in results] == ["ok", "ok"]


# --------------------------------------------------------------------------
# availability, cached for 30 seconds
# --------------------------------------------------------------------------
def test_everything_present_is_available_and_reported_per_language(run_clock):
    docker, executor = make()
    found = docker.availability()
    assert found.available and found.reason is None and found.languages == ALL_TRUE
    assert found.health() == {"enabled": True, "available": True, "languages": ALL_TRUE, "reason": None}
    assert ["docker", "image", "inspect", "--format", "{{.Id}}", "skillverify/python:1"] in executor.quick_calls
    assert ["docker", "image", "inspect", "--format", "{{.Id}}", "skillverify/node:1"] in executor.quick_calls
    inspected = [call[-1] for call in executor.quick_calls if call[:3] == ["docker", "image", "inspect"]]
    assert sorted(inspected) == ["eclipse-temurin:21-jdk-alpine", "skillverify/gcc:1", "skillverify/node:1", "skillverify/python:1"]  # gcc once


def test_docker_not_running(run_clock):
    docker, executor = make(answers={"docker version": (1, "")})
    found = docker.availability()
    assert not found.available and found.reason == "docker_not_running" and found.reason_for("python") == "docker_not_running"
    assert found.languages == ALL_FALSE
    assert not any(call[:3] == ["docker", "image", "inspect"] for call in executor.quick_calls)


def test_docker_missing_entirely_looks_the_same(run_clock):
    class Missing(FakeExecutor):
        def quick(self, args, timeout):
            return None, ""

    found = DockerRunner(Missing()).availability()
    assert found.reason == "docker_not_running" and not found.available


def test_one_missing_image_is_reported_for_that_language_only(run_clock):
    docker, _ = make(answers={"docker version": (0, "27"), "docker image inspect --format {{.Id}} skillverify/node:1": (1, "")})
    found = docker.availability()
    assert found.available and found.reason == "image_missing"
    assert found.languages == {**ALL_TRUE, "javascript": False}
    assert found.reason_for("python") is None and found.reason_for("javascript") == "image_missing"


def test_both_images_missing(run_clock):
    docker, _ = make(answers={"docker version": (0, "27"), "docker image inspect": (1, "")})
    found = docker.availability()
    assert not found.available and found.reason == "image_missing"
    assert found.reason_for("python") == found.reason_for("javascript") == "image_missing"


def test_a_disabled_sandbox_never_asks_docker(monkeypatch, run_clock):
    sandbox_env(monkeypatch, SANDBOX_ENABLED="false")
    docker, executor = make()
    found = docker.availability()
    assert not found.available and found.reason == "disabled" and found.reason_for("python") == "disabled"
    assert found.health()["enabled"] is False and executor.quick_calls == []
    assert docker.cleanup() == 0 and executor.quick_calls == []


def test_the_answer_is_cached_for_thirty_seconds(run_clock):
    docker, executor = make()
    docker.availability()
    calls = len(executor.quick_calls)
    run_clock.advance(29)
    docker.availability()
    assert len(executor.quick_calls) == calls
    run_clock.advance(2)
    docker.availability()
    assert len(executor.quick_calls) == 2 * calls


def test_a_change_is_seen_after_the_cache_expires(run_clock):
    docker, executor = make(answers={"docker version": (1, "")})
    assert docker.availability().reason == "docker_not_running"
    executor.answers = dict(GOOD_DOCKER)
    assert docker.availability().reason == "docker_not_running"  # still cached
    run_clock.advance(31)
    assert docker.availability().available


def test_the_null_runner_is_unavailable_for_its_reason():
    for reason in ("disabled", "docker_not_running"):
        null = NullRunner(reason)
        found = null.availability()
        assert not found.available and found.reason == reason and found.languages == ALL_FALSE
        assert null.run("python", "x") == RunResult("unavailable", reason=reason) and null.cleanup() == 0
    assert NullRunner().availability().reason == "disabled"


def test_runner_is_an_interface_that_can_be_replaced():
    class Cloud(runner.Runner):
        def run(self, language, code):
            return RunResult("ok", "hi")

        def availability(self):
            return runner.Availability(True, True, {"python": True})

        def cleanup(self):
            return 0

    assert Cloud().run("python", "x").stdout == "hi"
    with pytest.raises(TypeError):
        runner.Runner()  # the abstract interface cannot be used directly


# --------------------------------------------------------------------------
# start-up clean-up
# --------------------------------------------------------------------------
def test_startup_cleanup_removes_only_listed_sv_run_containers(caplog, run_clock):
    caplog.set_level(logging.INFO)
    answers = {**GOOD_DOCKER, "docker ps": (0, "0123456789ab\nfedcba987654321\n\nnot-an-id; rm -rf /\n")}
    docker, executor = make(answers=answers)
    assert docker.cleanup() == 2
    assert ["docker", "ps", "-aq", "--filter", "name=sv-run-"] in executor.quick_calls
    assert ["docker", "rm", "-f", "0123456789ab", "fedcba987654321"] in executor.quick_calls
    assert "Old sandbox containers removed: 2" in caplog.text


def test_cleanup_with_nothing_to_remove_and_without_docker(run_clock):
    docker, executor = make(answers={**GOOD_DOCKER, "docker ps": (0, "\n")})
    assert docker.cleanup() == 0 and not any(call[:2] == ["docker", "rm"] for call in executor.quick_calls)
    docker, executor = make(answers={"docker version": (1, "")})
    assert docker.cleanup() == 0 and not any(call[:2] == ["docker", "ps"] for call in executor.quick_calls)


def test_cleanup_failures_are_one_plain_log_line_and_never_raise(caplog, run_clock):
    caplog.set_level(logging.INFO)
    docker, _ = make(answers={**GOOD_DOCKER, "docker ps": (1, "0123456789ab\n")})
    assert docker.cleanup() == 0 and "Could not list old sandbox containers." in caplog.text
    caplog.clear()
    docker, _ = make(answers={**GOOD_DOCKER, "docker ps": (0, "0123456789ab\n"), "docker rm": (1, "")})
    assert docker.cleanup() == 0 and "Could not remove old sandbox containers." in caplog.text


# --------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------
DEFAULTS = {"enabled": True, "memory_mb": 128, "cpus": 0.5, "timeout_seconds": 10, "max_output_chars": 20000,
            "max_concurrent": 2, "min_gap_seconds": 2, "max_per_assessment": 60, "compile_extra_seconds": 10,
            "max_sql_rows": 200, "sample_max_tables": 6, "sample_max_rows": 200, "sample_max_chars": 60000,
            "sample_max_columns": 40,
            "images": {"SANDBOX_IMAGE_PYTHON": "skillverify/python:1", "SANDBOX_IMAGE_NODE": "skillverify/node:1",
                       "SANDBOX_IMAGE_GCC": "skillverify/gcc:1", "SANDBOX_IMAGE_JAVA": "eclipse-temurin:21-jdk-alpine"}}


def test_the_sandbox_settings_have_the_documented_defaults():
    assert settings.load_sandbox({}, runner.IMAGES) == DEFAULTS
    assert settings.load_sandbox({"RUN_TIMEOUT_SECONDS": "  "}, runner.IMAGES) == DEFAULTS


def test_valid_values_are_used():
    loaded = settings.load_sandbox({"SANDBOX_ENABLED": "FALSE", "SANDBOX_MEMORY_MB": "512", "SANDBOX_CPUS": "0.25",
                                    "RUN_TIMEOUT_SECONDS": "30", "RUN_MAX_OUTPUT_CHARS": "1000",
                                    "SANDBOX_MAX_CONCURRENT": "8", "RUN_MIN_GAP_SECONDS": "0",
                                    "RUN_MAX_PER_ASSESSMENT": "500", "COMPILE_EXTRA_SECONDS": "0",
                                    "SANDBOX_MAX_SQL_ROWS": "1000", "SAMPLE_MAX_TABLES": "12", "SAMPLE_MAX_ROWS": "1000",
                                    "SAMPLE_MAX_CHARS": "200000", "SAMPLE_MAX_COLUMNS": "100",
                                    "SANDBOX_IMAGE_PYTHON": "reg.io/team/py:1.2_x-y", "SANDBOX_IMAGE_NODE": "node",
                                    "SANDBOX_IMAGE_GCC": "gcc:13", "SANDBOX_IMAGE_JAVA": "temurin"}, runner.IMAGES)
    assert loaded == {"enabled": False, "memory_mb": 512, "cpus": 0.25, "timeout_seconds": 30, "max_output_chars": 1000,
                      "max_concurrent": 8, "min_gap_seconds": 0, "max_per_assessment": 500, "compile_extra_seconds": 0,
                      "max_sql_rows": 1000, "sample_max_tables": 12, "sample_max_rows": 1000, "sample_max_chars": 200000,
                      "sample_max_columns": 100,
                      "images": {"SANDBOX_IMAGE_PYTHON": "reg.io/team/py:1.2_x-y", "SANDBOX_IMAGE_NODE": "node",
                                 "SANDBOX_IMAGE_GCC": "gcc:13", "SANDBOX_IMAGE_JAVA": "temurin"}}


@pytest.mark.parametrize("variable,key,bad", [
    ("SANDBOX_MEMORY_MB", "memory_mb", ["63", "513", "abc", "1e3", "12.5"]),
    ("SANDBOX_CPUS", "cpus", ["0.1", "2.5", "x", "nan", "inf"]),
    ("RUN_TIMEOUT_SECONDS", "timeout_seconds", ["1", "31", "ten"]),
    ("RUN_MAX_OUTPUT_CHARS", "max_output_chars", ["999", "100001", "lots"]),
    ("SANDBOX_MAX_CONCURRENT", "max_concurrent", ["0", "9", "two"]),
    ("RUN_MIN_GAP_SECONDS", "min_gap_seconds", ["-1", "31", "soon"]),
    ("RUN_MAX_PER_ASSESSMENT", "max_per_assessment", ["4", "501", "many"]),
    ("COMPILE_EXTRA_SECONDS", "compile_extra_seconds", ["-1", "31", "lots"]),
    ("SANDBOX_MAX_SQL_ROWS", "max_sql_rows", ["9", "1001", "many"]),
    ("SAMPLE_MAX_TABLES", "sample_max_tables", ["0", "13", "x"]),
    ("SAMPLE_MAX_ROWS", "sample_max_rows", ["-1", "1001", "x"]),
    ("SAMPLE_MAX_CHARS", "sample_max_chars", ["999", "200001", "x"]),
    ("SAMPLE_MAX_COLUMNS", "sample_max_columns", ["-1", "101", "x"]),
])
def test_a_bad_value_is_the_default_with_one_log_line_that_never_shows_the_value(variable, key, bad, caplog):
    for text in bad:
        caplog.clear()
        loaded = settings.load_sandbox({variable: text}, runner.IMAGES)
        assert loaded[key] == DEFAULTS[key]
        lines = [r.getMessage() for r in caplog.records]
        assert len(lines) == 1 and variable in lines[0] and text not in lines[0].replace(variable, "")


@pytest.mark.parametrize("variable", ["SANDBOX_IMAGE_GCC", "SANDBOX_IMAGE_JAVA"])
def test_a_bad_compiler_image_name_falls_back_to_its_default(variable, caplog):
    loaded = settings.load_sandbox({variable: "GCC:14; rm -rf /"}, runner.IMAGES)
    assert loaded["images"][variable] == runner.IMAGES[variable] and len(caplog.records) == 1
    assert "rm -rf" not in caplog.text


@pytest.mark.parametrize("name", ["Python:3.12", "py thon", "img;rm", "$(x)", "a\\b", "img@sha256:abc", "ünï"])
def test_a_bad_image_name_falls_back_to_the_default(name, caplog):
    loaded = settings.load_sandbox({"SANDBOX_IMAGE_PYTHON": name}, runner.IMAGES)
    assert loaded["images"]["SANDBOX_IMAGE_PYTHON"] == "skillverify/python:1"
    assert len(caplog.records) == 1 and name not in caplog.text


def test_a_garbage_enabled_value_leaves_the_sandbox_on_with_one_line(caplog):
    assert settings.load_sandbox({"SANDBOX_ENABLED": "maybe"}, runner.IMAGES)["enabled"] is True
    assert len(caplog.records) == 1 and "maybe" not in caplog.text
    for off in ("0", "no", "off", "False"):
        assert settings.load_sandbox({"SANDBOX_ENABLED": off}, runner.IMAGES)["enabled"] is False
    for on in ("1", "yes", "ON", "true", ""):
        assert settings.load_sandbox({"SANDBOX_ENABLED": on}, runner.IMAGES)["enabled"] is True


def test_the_settings_are_loaded_once_lazily_and_can_be_reset(monkeypatch):
    monkeypatch.setattr(settings, "_sandbox_cache", None)
    monkeypatch.setattr(settings, "_limits_cache", settings.load_limits({}))  # restored afterwards
    monkeypatch.setattr(settings, "load_dotenv", lambda: None)  # the .env file is never read here
    monkeypatch.setenv("RUN_TIMEOUT_SECONDS", "7")
    assert settings.sandbox(runner.IMAGES)["timeout_seconds"] == 7
    monkeypatch.setenv("RUN_TIMEOUT_SECONDS", "9")
    assert settings.sandbox(runner.IMAGES)["timeout_seconds"] == 7  # cached
    settings.reset_limits()  # also forgets the sandbox values
    assert settings.sandbox(runner.IMAGES)["timeout_seconds"] == 9
    settings.reset_sandbox()
    assert settings._sandbox_cache is None


# --------------------------------------------------------------------------
# logs never hold code or output
# --------------------------------------------------------------------------
def test_logs_never_hold_the_code_or_the_output(caplog, run_clock):
    caplog.set_level(logging.DEBUG)
    docker, _ = make(FakeProcess(out=f"{OUTPUT_MARK}\n".encode(), err=f"{OUTPUT_MARK}\n".encode(), code=1))
    docker.run("python", f"print('{CODE_MARK}')")
    docker.cleanup()
    assert CODE_MARK not in caplog.text and OUTPUT_MARK not in caplog.text


# --------------------------------------------------------------------------
# the real process starter (a harmless local program stands in for docker: no Docker is used)
# --------------------------------------------------------------------------
def test_the_subprocess_executor_runs_an_argument_list_without_a_shell():
    executor = runner.SubprocessExecutor()
    code, out = executor.quick([sys.executable, "-I", "-c", "print('a && echo b')"], 20)
    assert code == 0 and out.strip() == "a && echo b"
    assert executor.quick([sys.executable, "-I", "-c", "import sys; sys.exit(3)"], 20)[0] == 3
    assert executor.quick(["definitely-not-a-program-sv"], 5) == (None, "")
    assert executor.quick([sys.executable, "-I", "-c", "import time; time.sleep(30)"], 0.3) == (None, "")


def test_a_started_process_has_working_pipes_and_can_be_killed():
    executor = runner.SubprocessExecutor()
    process = executor.start([sys.executable, "-I", "-c",
                              "import sys; d = sys.stdin.read(); sys.stdout.write(d.upper()); sys.stderr.write('e')"])
    process.write_stdin(b"hello")
    process.close_stdin()
    assert process.read_stdout(100) == b"HELLO" and process.read_stderr(100) == b"e"
    assert process.wait() == 0
    sleeper = executor.start([sys.executable, "-I", "-c", "import time; time.sleep(30)"])
    sleeper.kill()
    assert sleeper.wait() != 0
    with pytest.raises(OSError):
        executor.start(["definitely-not-a-program-sv"])


def test_the_runner_works_end_to_end_over_real_pipes_with_a_local_stand_in(monkeypatch):
    """The whole chain (threads, pipes, caps) with a plain local program in place of docker."""
    class Local(runner.SubprocessExecutor):
        def start(self, args):
            return super().start([sys.executable, "-I", "-c", "import sys; exec(sys.stdin.read())"])

        def quick(self, args, timeout):
            return 0, ""  # the docker kill / rm calls are not made for real

    docker = DockerRunner(Local())
    result = docker.run("python", "import sys; print('hi'); print('oops', file=sys.stderr); sys.exit(2)")
    assert (result.status, result.stdout.strip(), result.stderr.strip(), result.exit_code) == ("error", "hi", "oops", 2)
    sandbox_env(monkeypatch, RUN_MAX_OUTPUT_CHARS="1000")
    capped = DockerRunner(Local()).run("python", "while True: print('x' * 100, flush=True)")
    assert capped.truncated is True and len(capped.stdout) == 1000 and set(capped.stdout) <= {"x", "\n", "\r"}
