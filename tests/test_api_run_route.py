"""POST /api/student/{token}/run, can_run, the health sandbox block and the start-up clean-up. Fake runner or fake
command executor and a fake clock: no Docker is used and nothing is stored about a run."""
import asyncio
import json
import logging
import threading
import time

import pytest
from test_api_assessments_support import BASE, DENY, Rig, question, saved_run  # noqa: F401
from test_api_assessments_support import build, clock, folder, make_env  # noqa: F401 (fixtures)
from test_api_run_support import CODE_MARK, GOOD_DOCKER, OUTPUT_MARK, FakeExecutor, FakeProcess, sandbox_env  # noqa: F401
from test_api_run_support import primed_sandbox  # noqa: F401 (autouse fixture)

from api import assessments, runner
from api.assessments import GRACE_SECONDS, MAX_ANSWER_CHARS
from api.runner import LANGUAGES, Availability, DockerRunner, RunResult

ALL_TRUE = {name: True for name in LANGUAGES}
ALL_FALSE = {name: False for name in LANGUAGES}

OK_KEYS = {"status", "stdout", "stderr", "exit_code", "seconds", "truncated", "phase"}
Q_PY, Q_JS, Q_JSX, Q_TSX = "q_0001", "q_0002", "q_0003", "q_0004"   # the default rig: .py .js .jsx .tsx


class ScriptRunner(runner.Runner):
    """A fake Runner: answers from a list, records every call."""

    def __init__(self, results=None, enabled=True, docker=True, languages=None):
        self.results, self.calls, self.cleaned = list(results or []), [], 0
        self.enabled, self.docker = enabled, docker
        self.languages = languages if languages is not None else dict(ALL_TRUE)

    def run(self, language, code):
        self.calls.append((language, code))
        return self.results.pop(0) if self.results else RunResult("ok", "hi\n", "", 0, 0.04)

    def availability(self):
        return Availability(self.enabled, self.docker, dict(self.languages))

    def cleanup(self):
        self.cleaned += 1
        return 0


def started(make_env, clock, folder, monkeypatch, fake=None, minutes=60, **env):
    sandbox_env(monkeypatch, RUN_MIN_GAP_SECONDS="0", **env)
    rig = Rig(make_env, clock, folder, monkeypatch, runner=fake if fake is not None else ScriptRunner())
    rig.made(minutes=minutes)
    rig.student("POST", "/start")
    return rig


@pytest.fixture
def rig(make_env, clock, folder, monkeypatch):
    return started(make_env, clock, folder, monkeypatch)


def run(rig, question_id=Q_PY, code="print(1)", token=None):
    return rig.student("POST", "/run", token=token, body={"question_id": question_id, "code": code})


def code_of(response):
    return response.json()["error"]["code"]


# --------------------------------------------------------------------------
# can_run and health
# --------------------------------------------------------------------------
def can_run(rig):
    return [q["can_run"] for q in rig.student("GET").json()["questions"]]


def test_can_run_is_true_for_runnable_python_and_javascript_questions_when_the_sandbox_is_ready(rig):
    assert can_run(rig) == [True, True, False, False]  # .py .js .jsx .tsx
    assert [q["can_run"] for q in rig.student("POST", "/start").json()["questions"]] == [True, True, False, False]


@pytest.mark.parametrize("fake,expected", [
    (ScriptRunner(languages={**ALL_TRUE, "python": False}), [False, True, False, False]),
    (ScriptRunner(languages={**ALL_TRUE, "javascript": False}), [True, False, False, False]),
    (ScriptRunner(docker=False, languages=ALL_FALSE), [False] * 4),
    (ScriptRunner(enabled=False, languages=ALL_FALSE), [False] * 4),
])
def test_can_run_follows_the_availability_of_each_language(make_env, clock, folder, monkeypatch, fake, expected):
    assert can_run(started(make_env, clock, folder, monkeypatch, fake)) == expected


def test_without_a_runner_nothing_can_run(make_env, clock, folder, monkeypatch):
    rig = Rig(make_env, clock, folder, monkeypatch)
    rig.made(minutes=60)
    assert rig.student("POST", "/start").status == 200 and can_run(rig) == [False] * 4


def custom(make_env, clock, folder, monkeypatch, starters, fake=None):
    """An assessment whose first questions have the given (path, starter code); a saved question is rewritten."""
    sandbox_env(monkeypatch, RUN_MIN_GAP_SECONDS="0")
    rig = Rig(make_env, clock, folder, monkeypatch, runner=fake or ScriptRunner(), count=len(starters), replacements=0)
    result, extra = saved_run(len(starters), 0)
    for item, (path, starter) in zip(result["questions"], starters):
        item["why"]["path"], item["starter_code"] = path, starter
    rig.world.store.save_run(rig.job_id, "ok", result, {"model": "model-a", "models_used": {}, "fallbacks": 0}, None,
                             replacements=extra)
    rig.made(ids=[f"q_{n:04d}" for n in range(1, len(starters) + 1)], minutes=60)
    rig.student("POST", "/start")
    return rig


STARTERS = [("a.py", "import os\nprint(os.getcwd())"), ("a.py", "import tensorflow as tf\ntf.constant(1)"),
            ("a.py", "def f(:\n pass"), ("a.js", "console.log(1);"), ("a.js", "import React from 'react';"),
            ("a.jsx", "const A = () => <div/>;"), ("q.sql", "SELECT 1;"), ("notes.md", "print(1)")]


def test_runnable_questions_are_decided_from_the_starter_code(make_env, clock, folder, monkeypatch):
    rig = custom(make_env, clock, folder, monkeypatch, STARTERS[:5])
    assert can_run(rig) == [True, False, False, True, False]
    shapes = custom(make_env, clock, folder.parent / "two", monkeypatch, STARTERS[5:])
    assert can_run(shapes) == [False, False, False]  # jsx, sql, other


def test_not_runnable_questions_answer_not_runnable_and_run_nothing(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner()
    rig = custom(make_env, clock, folder, monkeypatch, [STARTERS[i] for i in (0, 1, 2, 4, 5)], fake)
    for number in (2, 3, 4, 5):  # package not in the image, unparsable, a React import, jsx
        response = run(rig, f"q_{number:04d}")
        assert response.status == 200 and response.json() == {"status": "not_runnable"}, number
    shapes = custom(make_env, clock, folder.parent / "two", monkeypatch, STARTERS[5:], fake)
    for number in (1, 2, 3):  # jsx, sql, other
        assert run(shapes, f"q_{number:04d}").json() == {"status": "not_runnable"}, number
    assert fake.calls == []


def test_health_has_a_sandbox_block_of_booleans_and_codes(make_env, monkeypatch):
    sandbox_env(monkeypatch)
    seen = {}
    for label, fake in (("ready", ScriptRunner()), ("down", ScriptRunner(docker=False, languages=ALL_FALSE)),
                        ("image", ScriptRunner(languages={**ALL_TRUE, "javascript": False})),
                        ("off", ScriptRunner(enabled=False, languages=ALL_FALSE)),
                        ("none", None)):
        seen[label] = make_env(runner=fake).client.request("GET", "/api/health").json()["sandbox"]
    assert seen["ready"] == {"enabled": True, "available": True, "languages": ALL_TRUE, "reason": None}
    assert list(seen["ready"]["languages"]) == ["python", "javascript", "c", "cpp", "java", "sql"]
    assert seen["down"] == {"enabled": True, "available": False, "languages": ALL_FALSE, "reason": "docker_not_running"}
    assert seen["image"] == {"enabled": True, "available": True, "languages": {**ALL_TRUE, "javascript": False},
                             "reason": "image_missing", "hint": runner.BUILD_HINT}
    assert seen["off"]["reason"] == "disabled" and seen["off"]["enabled"] is False
    assert seen["none"] == {"enabled": False, "available": False, "languages": ALL_FALSE, "reason": "disabled"}


def test_health_follows_the_language_table(make_env, monkeypatch):
    monkeypatch.setitem(runner.LANGUAGES, "go", {**runner.LANGUAGES["python"], "name": "Go"})
    health = make_env(runner=None).client.request("GET", "/api/health").json()["sandbox"]
    assert set(health["languages"]) == {"python", "javascript", "c", "cpp", "java", "sql", "go"}


# --------------------------------------------------------------------------
# the state rules and the request
# --------------------------------------------------------------------------
def test_an_unknown_token_gives_link_invalid(rig):
    for token in ("A" * 43, "short"):
        response = run(rig, token=token)
        assert response.status == 404 and code_of(response) == "link_invalid"


def test_before_the_start_it_is_not_started_and_after_the_link_expired_it_is_gone(make_env, clock, folder, monkeypatch):
    sandbox_env(monkeypatch)
    rig = Rig(make_env, clock, folder, monkeypatch, runner=ScriptRunner())
    rig.made(minutes=60)
    response = run(rig)
    assert response.status == 409 and code_of(response) == "not_started"
    rig.time.advance(7 * 86400 + 1)
    response = run(rig)
    assert response.status == 410 and code_of(response) == "link_expired"


def test_after_the_submit_it_is_already_submitted(rig):
    rig.student("POST", "/submit")
    response = run(rig)
    assert response.status == 409 and code_of(response) == "already_submitted"


def test_from_the_deadline_on_it_is_time_is_up_and_autosubmit_is_unchanged(rig):
    rig.time.advance(3600 - 1)
    assert run(rig).status == 200
    rig.time.advance(1)  # the deadline itself: a save is still welcome (grace) but a run is not
    response = run(rig)
    assert response.status == 409 and code_of(response) == "time_is_up"
    assert rig.save(1, "typed in the grace").status == 200
    assert rig.status().json()["status"] == "in_progress"
    rig.time.advance(GRACE_SECONDS)
    response = run(rig)
    assert response.status == 409 and code_of(response) == "time_is_up"
    assert rig.status().json()["submitted_automatically"] is True and rig.student("GET").json() == {"state": "submitted"}


def test_an_unknown_question_and_bad_bodies(rig):
    response = run(rig, "q_9999")
    assert response.status == 404 and code_of(response) == "question_not_found"
    for body in ({"code": "x"}, {"question_id": Q_PY}, {"question_id": 1, "code": "x"}, {"question_id": Q_PY, "code": 5},
                 [], "text", None, {"question_id": None, "code": None}):
        response = rig.student("POST", "/run", body=body)
        assert response.status == 400 and code_of(response) == "bad_request", body
    assert rig.student("POST", "/run", body=b"{not json").status == 400
    assert rig.student("POST", "/run").status == 400


def test_the_code_size_limit_is_the_answer_limit(rig):
    assert run(rig, code="x" * MAX_ANSWER_CHARS).status == 200
    big = run(rig, code="x" * (MAX_ANSWER_CHARS + 1))
    assert big.status == 413 and code_of(big) == "answer_too_large"


# --------------------------------------------------------------------------
# unavailable, the pacing limits and busy
# --------------------------------------------------------------------------
@pytest.mark.parametrize("fake,reason", [
    (ScriptRunner(docker=False, languages=ALL_FALSE), "docker_not_running"),
    (ScriptRunner(languages={**ALL_TRUE, "python": False}), "image_missing"),
    (ScriptRunner(enabled=False, languages=ALL_FALSE), "disabled"),
])
def test_an_unavailable_sandbox_says_why_and_runs_nothing(make_env, clock, folder, monkeypatch, fake, reason):
    rig = started(make_env, clock, folder, monkeypatch, fake)
    response = run(rig)
    assert response.status == 200 and response.json() == {"status": "unavailable", "reason": reason}
    assert fake.calls == []


def test_the_minimum_gap_between_runs_is_per_assessment(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner()
    rig = started(make_env, clock, folder, monkeypatch, fake)
    sandbox_env(monkeypatch, RUN_MIN_GAP_SECONDS="5")
    assert run(rig).json()["status"] == "ok"
    waiting = run(rig)
    assert waiting.status == 200 and waiting.json() == {"status": "wait", "retry_after_seconds": 5}
    rig.time.advance(1.5)
    assert run(rig).json() == {"status": "wait", "retry_after_seconds": 4}
    rig.time.advance(3.25)
    assert run(rig).json() == {"status": "wait", "retry_after_seconds": 1}
    rig.time.advance(0.25)
    assert run(rig).json()["status"] == "ok" and len(fake.calls) == 2
    assert run(rig).json()["status"] == "wait"  # the wait starts again from the last run


def test_the_total_cap_per_assessment_then_a_restart_resets_it(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner()
    rig = started(make_env, clock, folder, monkeypatch, fake, RUN_MAX_PER_ASSESSMENT="5")
    assert [run(rig).json()["status"] for _ in range(5)] == ["ok"] * 5
    assert run(rig).json() == {"status": "limit"} and run(rig, Q_JS).json() == {"status": "limit"}
    assert len(fake.calls) == 5
    rig.restart()  # the counters are in memory only
    assert run(rig).json()["status"] == "ok"


def test_a_busy_runner_says_busy_and_the_run_does_not_count(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner([RunResult("ok", "1\n", "", 0, 0.1), RunResult("busy"), RunResult("ok", "2\n", "", 0, 0.1)])
    rig = started(make_env, clock, folder, monkeypatch, fake, RUN_MAX_PER_ASSESSMENT="5")
    sandbox_env(monkeypatch, RUN_MIN_GAP_SECONDS="2", RUN_MAX_PER_ASSESSMENT="5")
    assert run(rig).json()["status"] == "ok"
    rig.time.advance(3)
    assert run(rig).json() == {"status": "busy"}
    assert run(rig).json()["stdout"] == "2\n"  # no wait: the busy attempt left no mark


def test_a_first_busy_attempt_leaves_no_count_at_all(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner([RunResult("busy")] + [RunResult("ok", "x", "", 0, 0.1)] * 5)
    rig = started(make_env, clock, folder, monkeypatch, fake, RUN_MAX_PER_ASSESSMENT="5")
    assert run(rig).json() == {"status": "busy"}
    assert [run(rig).json()["status"] for _ in range(5)] == ["ok"] * 5  # all five runs of the cap are still there
    assert run(rig).json() == {"status": "limit"}


def test_a_runner_that_lost_docker_in_between_is_unavailable_and_does_not_count(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner([RunResult("unavailable", reason="docker_not_running")])
    rig = started(make_env, clock, folder, monkeypatch, fake)
    assert run(rig).json() == {"status": "unavailable", "reason": "docker_not_running"}
    assert run(rig).json()["status"] == "ok"


# --------------------------------------------------------------------------
# results
# --------------------------------------------------------------------------
def test_ok_error_and_timeout_are_returned_with_exactly_the_documented_fields(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner([RunResult("ok", "4\n", "", 0, 0.2449, False),
                         RunResult("error", "", "Traceback\nValueError: boom\n", 1, 1.25, False),
                         RunResult("timeout", "", "The run took longer than 10 seconds and was stopped.", None, 10.04, False),
                         RunResult("error", "xxx", "The run was stopped because it printed too much output.", None, 3.0,
                                   True)])
    rig = started(make_env, clock, folder, monkeypatch, fake)
    bodies = [run(rig).json() for _ in range(4)]
    assert all(set(b) == OK_KEYS for b in bodies)
    assert bodies[0] == {"status": "ok", "stdout": "4\n", "stderr": "", "exit_code": 0, "seconds": 0.2, "truncated": False,
                         "phase": "run"}
    assert bodies[1]["status"] == "error" and bodies[1]["exit_code"] == 1 and bodies[1]["seconds"] == 1.2
    assert bodies[2] == {"status": "timeout", "stdout": "", "exit_code": None, "seconds": 10.0, "truncated": False, "phase": "run",
                         "stderr": "The run took longer than 10 seconds and was stopped."}
    assert bodies[3]["truncated"] is True


def test_the_javascript_question_runs_as_javascript_with_the_editor_text(rig):
    fake = rig.runner
    run(rig, Q_PY, "print('py')")
    run(rig, Q_JS, "console.log('js')")
    assert fake.calls == [("python", "print('py')"), ("javascript", "console.log('js')")]


# --------------------------------------------------------------------------
# nothing is stored, nothing is logged, a run never blocks a save
# --------------------------------------------------------------------------
def test_a_run_stores_nothing_and_logs_no_code_or_output(make_env, clock, folder, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    fake = ScriptRunner([RunResult("error", f"{OUTPUT_MARK}\n", f"{OUTPUT_MARK} err", 1, 0.3)])
    rig = started(make_env, clock, folder, monkeypatch, fake)
    response = run(rig, code=f"print('{CODE_MARK}')")
    assert response.json()["stdout"] == f"{OUTPUT_MARK}\n"
    assert rig.status().json()["answers_with_code"] == 0  # the run did not save the answer
    assert rig.world.store.load_answers(rig.assessment["assessment_id"]) == {}
    body = rig.student("GET").json()["questions"][0]
    assert body["code"] == body["starter_code"]
    for line in (r.getMessage() for r in caplog.records):
        assert CODE_MARK not in line and OUTPUT_MARK not in line and rig.token not in line
    assert any("ran python status=error" in r.getMessage() for r in caplog.records)
    for path in folder.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert CODE_MARK.encode() not in data and OUTPUT_MARK.encode() not in data, path
    assert rig.manager._runs and CODE_MARK not in repr(rig.manager._runs)  # only counters are kept


def test_run_responses_carry_nothing_from_the_deny_list(rig):
    texts = [run(rig).text, run(rig, Q_JS).text, run(rig, Q_JSX).text, rig.student("GET").text]
    for text in texts:
        for marker in DENY.values():
            assert marker not in text


def test_a_save_is_not_held_up_while_a_run_is_in_progress(make_env, clock, folder, monkeypatch):
    gate, inside = threading.Event(), threading.Event()

    class Slow(ScriptRunner):
        def run(self, language, code):
            inside.set()
            gate.wait(5)
            return super().run(language, code)

    rig = started(make_env, clock, folder, monkeypatch, Slow())
    done = []
    thread = threading.Thread(target=lambda: done.append(run(rig)))
    thread.start()
    assert inside.wait(5)
    began = time.monotonic()
    assert rig.save(1, "typed while the run is going").status == 200
    assert rig.student("GET").status == 200 and time.monotonic() - began < 3
    gate.set()
    thread.join(5)
    assert done[0].json()["status"] == "ok"


# --------------------------------------------------------------------------
# the real DockerRunner behind the route (fake command executor)
# --------------------------------------------------------------------------
def test_the_route_works_with_the_docker_runner_and_a_fake_executor(make_env, clock, folder, monkeypatch):
    executor = FakeExecutor(process=lambda: FakeProcess(out=b"42\n"), answers=dict(GOOD_DOCKER))
    rig = started(make_env, clock, folder, monkeypatch, DockerRunner(executor))
    assert can_run(rig) == [True, True, False, False]
    response = run(rig, code="print(6 * 7)")
    assert response.json()["stdout"] == "42\n" and response.json()["status"] == "ok"
    assert executor.processes[0].stdin == b"print(6 * 7)" and "--network" in executor.started[0]
    health = rig.world.client.request("GET", "/api/health").json()["sandbox"]
    assert health["available"] and health["languages"] == ALL_TRUE


def test_with_docker_down_the_whole_flow_is_a_polite_unavailable(make_env, clock, folder, monkeypatch):
    executor = FakeExecutor(answers={"docker version": (None, "")})
    rig = started(make_env, clock, folder, monkeypatch, DockerRunner(executor))
    assert can_run(rig) == [False] * 4
    assert run(rig).json() == {"status": "unavailable", "reason": "docker_not_running"}
    assert not executor.started


# --------------------------------------------------------------------------
# start-up clean-up
# --------------------------------------------------------------------------
def test_the_app_cleans_up_old_containers_when_it_starts(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner()
    rig = Rig(make_env, clock, folder, monkeypatch, runner=fake)
    app = rig.world.env.app

    async def start_and_stop():
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(start_and_stop())
    assert fake.cleaned == 1
