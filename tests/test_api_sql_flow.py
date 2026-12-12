"""SQL questions end to end with fakes: the sample-database step of a question run, what the recruiter and the student
may see, and the run route. A scripted model and a fake runner: no Docker, no network."""
import json
import logging

import pytest
from test_api_assessments_support import Rig, build, clock, folder, make_env, question, saved_run  # noqa: F401
from test_api_questions import CHAIN, Fleet, QuestionProvider, World, shop_files, scan, validation  # noqa: F401
from test_api_run_route import ALL_TRUE, OK_KEYS, ScriptRunner, run
from test_api_run_support import primed_sandbox, sandbox_env  # noqa: F401 (autouse fixture)
from test_api_sampledb import GOOD
from test_api_support import FakeScanner, FakeValidator
from test_api_run_support import FakeExecutor, GOOD_DOCKER

from api import errors, pacing, sampledb
from api import questions as api_questions
from api.models import ModelChain
from api.runner import DockerRunner, RunResult
from skillverify.jd.provider import LLMCallError
from skillverify_questions import service

SETUP_MARK = "-- SETUP-MARK-9c1"
SETUP = SETUP_MARK + "\n" + GOOD
RATE = LLMCallError("Gemini rate limit reached (HTTP 429). Wait a while and try again.")


def database(setup=SETUP):
    built = sampledb.validate_setup_sql(setup)
    assert isinstance(built, sampledb.SampleDatabase), built
    return built.as_dict()


# --------------------------------------------------------------------------
# the question run: the extra step after the questions are written
# --------------------------------------------------------------------------
class Script:
    """The sample-database answers, shared by every model of the fleet; every prompt is kept."""

    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def next(self, user):
        self.prompts.append(user)
        answer = self.answers.pop(0) if self.answers else {"setup_sql": SETUP}
        if isinstance(answer, BaseException):
            raise answer
        return answer


class SqlProvider(QuestionProvider):
    script = None

    def generate_json(self, system_prompt, user_prompt):
        if "sample database" in system_prompt:
            return self.script.next(user_prompt)
        return super().generate_json(system_prompt, user_prompt)


def sql_world(make_env, clock, *answers):
    script = Script(*answers)
    fleet, files = Fleet(), shop_files()
    for provider in fleet.providers.values():
        provider.__class__ = type("Bound", (SqlProvider,), {"script": script})
    chain = ModelChain(CHAIN, clock=clock)
    env = make_env(provider_factory=fleet.make, chain=chain, files_factory=lambda: files,
                   validator=FakeValidator(validation()), scanner=FakeScanner(scan()))
    world = World(env, fleet, files, clock, chain)
    world.script = script
    return world


def sql_of(status):
    return next(q for q in status["result"]["questions"] if q["language"] == "sql")


def test_an_accepted_sql_question_gets_a_sample_database_and_the_recruiter_sees_the_tables_only(make_env, clock):
    world = sql_world(make_env, clock)
    job_id = world.analysis()
    first = world.ask(job_id)
    shown = sql_of(first)
    assert set(shown["sample_database"]) == {"tables"} and [t["name"] for t in shown["sample_database"]["tables"]] == [
        "customers", "orders"]
    assert len(first["result"]["questions"]) == 3 and first["result"]["counts"]["dropped"] == 0
    assert [q["language"] for q in first["result"]["questions"]] == ["python", "sql", "python"]
    again = world.call("GET", job_id, "/questions")
    for text in (json.dumps(first), again.text):
        assert "setup_sql" not in text and "SETUP-MARK" not in text and "CREATE TABLE" not in text
    assert all("sample_database" not in q for q in first["result"]["questions"] if q["language"] != "sql")
    assert "sample" not in shown["why"]["reason"].lower() and "sample" not in json.dumps(shown["why"]).lower()
    # the server keeps the full thing: the assessment pool and the saved run
    pool = world.env.app.state.questions.pool(job_id)
    assert next(q for q in pool if q["language"] == "sql")["sample_database"]["setup_sql"] == SETUP.strip()
    saved = world.env.store.load_run(job_id) if getattr(world.env, "store", None) else None
    if saved is not None:
        assert "SETUP-MARK-9c1" in json.dumps(saved["result"])
    prompt = world.script.prompts[0]
    assert shown["question"] in prompt and "Monthly revenue per customer segment" not in prompt  # no repo file text


def test_a_failed_first_answer_is_retried_once_then_the_question_is_still_kept(make_env, clock):
    world = sql_world(make_env, clock, {"setup_sql": "SELECT 1;"}, {"setup_sql": "DROP TABLE x;"})
    status = world.ask(world.analysis())
    assert status["state"] == "done" and status["result"]["status"] == "ok" and len(status["result"]["questions"]) == 3
    assert "sample_database" not in sql_of(status) and len(world.script.prompts) == 2
    assert "Reason: The setup SQL creates no table." in world.script.prompts[1]
    retried = sql_world(make_env, clock, {"setup_sql": "SELECT 1;"})
    assert "sample_database" in sql_of(retried.ask(retried.analysis())) and len(retried.script.prompts) == 2


def test_both_providers_rate_limited_leaves_the_question_without_sample_data_and_the_run_done(make_env, clock):
    world = sql_world(make_env, clock, RATE, RATE, RATE, RATE)
    status = world.ask(world.analysis())
    assert status["state"] == "done" and status["result"]["status"] == "ok" and status["error"] is None
    assert len(status["result"]["questions"]) == 3 and "sample_database" not in sql_of(status)
    assert status["meta"]["model"] == "model-a" or status["meta"]["models_used"]  # the questions were credited as before


def test_a_model_that_is_not_set_up_or_a_surprise_failure_never_fails_the_run(make_env, clock, caplog):
    caplog.set_level(logging.INFO)
    world = sql_world(make_env, clock, errors.PipelineError(errors.AI_NOT_CONFIGURED))
    status = world.ask(world.analysis())
    assert status["state"] == "done" and "sample_database" not in sql_of(status)
    surprise = sql_world(make_env, clock, RuntimeError("SECRET-SQL-TEXT boom"))
    status = surprise.ask(surprise.analysis())
    assert status["state"] == "done" and "sample_database" not in sql_of(status)
    assert "SECRET-SQL-TEXT" not in caplog.text and "failed unexpectedly" in caplog.text


def test_no_sample_step_starts_when_the_run_is_out_of_time(make_env, clock, monkeypatch):
    monkeypatch.setattr(api_questions, "SAMPLE_RESERVE_SECONDS", 10 ** 9)
    world = sql_world(make_env, clock)
    status = world.ask(world.analysis())
    assert status["state"] == "done" and "sample_database" not in sql_of(status) and world.script.prompts == []


def test_logs_and_the_status_object_never_hold_the_setup_sql(make_env, clock, caplog):
    caplog.set_level(logging.DEBUG)
    world = sql_world(make_env, clock)
    world.ask(world.analysis())
    assert "SETUP-MARK" not in caplog.text and "Asha" not in caplog.text and "customers" not in caplog.text
    assert "sample database question=" in caplog.text


def test_a_replacement_sql_question_gets_one_too_and_is_shown_without_the_setup(make_env, clock, monkeypatch):
    world = sql_world(make_env, clock)
    job_id = world.analysis()
    first = world.ask(job_id)
    extra = {**sql_of(first), "id": "q_replace1"}
    extra.pop("sample_database")
    monkeypatch.setattr(service, "replace_one", lambda prepared, state, provider: (dict(extra), []))
    response = world.call("POST", job_id, "/questions/replace", raw_body=b"{}", content_type="application/json")
    assert response.status == 200, response.text
    shown = response.json()["question"]
    assert set(shown["sample_database"]) == {"tables"} and "SETUP-MARK" not in response.text
    kept = world.env.app.state.questions.pool(job_id)[-1]
    assert kept["id"] == "q_replace1" and kept["sample_database"]["setup_sql"] == SETUP.strip()
    rate = sql_world(make_env, clock, {"setup_sql": SETUP}, RATE, RATE, RATE, RATE)  # limited only at replacement time
    done = rate.ask(rate.analysis())
    monkeypatch.setattr(service, "replace_one", lambda prepared, state, provider: (dict(extra), []))
    left = rate.call("POST", done["id"], "/questions/replace", raw_body=b"{}", content_type="application/json")
    assert left.status == 200 and "sample_database" not in left.json()["question"]


def test_a_saved_question_set_that_has_the_data_keeps_it_when_it_is_read_again(make_env, clock):
    world = sql_world(make_env, clock)
    job_id = world.analysis()
    world.ask(job_id)
    again = world.call("GET", job_id, "/questions").json()
    assert set(sql_of(again)["sample_database"]) == {"tables"}
    manager = world.env.app.state.questions
    assert api_questions._public_question({"id": 1}) == {"id": 1}
    assert api_questions._public_question({"id": 1, "sample_database": "damaged"}) == {"id": 1}
    assert api_questions._public_result(None) is None and manager is not None


# --------------------------------------------------------------------------
# assessments: the snapshot, the student's view, the run route
# --------------------------------------------------------------------------
Q_SQL, Q_NODATA, Q_PY, Q_ODD = "q_0001", "q_0002", "q_0003", "q_0004"


def sql_rig(make_env, clock, folder, monkeypatch, fake=None, sample=True):
    sandbox_env(monkeypatch, RUN_MIN_GAP_SECONDS="0")
    rig = Rig(make_env, clock, folder, monkeypatch, runner=fake or ScriptRunner(), count=4, replacements=0)
    result, extra = saved_run(4, 0)
    items = result["questions"]
    items[0].update(language="sql", starter_code="-- Write your query here", **({"sample_database": database()} if sample else {}))
    items[0]["why"]["path"] = "sql/report.sql"
    items[1].update(language="sql", starter_code="SELECT 1;")
    items[1]["why"]["path"] = "sql/other.sql"
    items[2]["why"]["path"] = "libs/dates.py"
    items[3].update(language="sql", starter_code="def not_sql(:", **({"sample_database": database()} if sample else {}))
    items[3]["why"]["path"] = "sql/odd.sql"
    rig.world.store.save_run(rig.job_id, "ok", result, {"model": "model-a", "models_used": {}, "fallbacks": 0}, None,
                             replacements=extra)
    rig.made(ids=[f"q_{n:04d}" for n in range(1, 5)], minutes=60)
    rig.student("POST", "/start")
    return rig


def test_the_student_sees_the_tables_and_never_the_setup(make_env, clock, folder, monkeypatch):
    rig = sql_rig(make_env, clock, folder, monkeypatch)
    response = rig.student("GET")
    items = response.json()["questions"]
    assert items[0]["sample_tables"] == database()["tables"]
    assert all("sample_tables" not in items[n] for n in (1, 2))
    assert [q["can_run"] for q in items] == [True, False, True, True]  # no data: not runnable; the heuristics of Python are not used
    for text in (response.text, rig.student("POST", "/start").text, rig.status().text):
        assert "setup_sql" not in text and "SETUP-MARK" not in text and "CREATE TABLE" not in text
    assert set(items[0]) == {"id", "number", "kind", "language", "text", "starter_code", "code", "can_run", "sample_tables"}


def test_a_sql_question_is_not_runnable_when_the_python_image_is_missing(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner(languages={**ALL_TRUE, "sql": False})
    rig = sql_rig(make_env, clock, folder, monkeypatch, fake)
    assert [q["can_run"] for q in rig.student("GET").json()["questions"]] == [False, False, True, False]
    assert run(rig, Q_SQL, "SELECT 1").json() == {"status": "unavailable", "reason": "image_missing"} and fake.calls == []


def test_the_server_builds_the_run_input_and_ignores_what_the_browser_sends(make_env, clock, folder, monkeypatch):
    table = {"columns": ["a"], "rows": [[1]], "rows_total": 1, "truncated": False, "changes": None}
    fake = ScriptRunner([RunResult("ok", "", "", 0, 0.1, False, "run", None, table)])
    rig = sql_rig(make_env, clock, folder, monkeypatch, fake)
    sent = {"question_id": Q_SQL, "code": "SELECT 1", "setup": "DROP TABLE everything;", "sample_database": {"setup_sql": "x"},
            "query": "SELECT 'other'"}
    body = rig.student("POST", "/run", body=sent).json()
    assert set(body) == OK_KEYS | {"result_table"} and body["result_table"] == table and body["status"] == "ok"
    (language, stdin), = fake.calls
    assert language == "sql" and json.loads(stdin) == {"setup": SETUP.strip(), "query": "SELECT 1"}
    assert "DROP TABLE everything" not in stdin and "other" not in stdin


def test_other_languages_do_not_get_a_result_table_key(make_env, clock, folder, monkeypatch):
    rig = sql_rig(make_env, clock, folder, monkeypatch)
    assert set(run(rig, Q_PY, "print(1)").json()) == OK_KEYS


def test_a_sql_error_and_a_message_only_result_are_passed_on(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner([RunResult("error", "", 'near "SELEC": syntax error\n', 1, 0.1),
                         RunResult("ok", "OK. 3 rows changed.", "", 0, 0.1)])
    rig = sql_rig(make_env, clock, folder, monkeypatch, fake)
    first = run(rig, Q_SQL, "SELEC 1").json()
    assert (first["status"], first["stderr"], first["result_table"]) == ("error", 'near "SELEC": syntax error\n', None)
    second = run(rig, Q_SQL, "UPDATE orders SET total = 0").json()
    assert (second["stdout"], second["result_table"]) == ("OK. 3 rows changed.", None)


def test_an_empty_or_comment_only_submission_is_a_short_error_without_a_container(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner()
    rig = sql_rig(make_env, clock, folder, monkeypatch, fake)
    for code in ("", "   \n", "-- just a note", "/* a */ ;"):
        body = run(rig, Q_SQL, code).json()
        assert body == {"status": "error", "stdout": "", "stderr": "There is no SQL to run.", "exit_code": None,
                        "seconds": 0.0, "truncated": False, "phase": "run", "result_table": None}
    assert fake.calls == [] and rig.manager._runs == {}  # nothing started and nothing counted


def test_a_sql_question_without_sample_data_is_not_runnable_and_runs_nothing(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner()
    rig = sql_rig(make_env, clock, folder, monkeypatch, fake)
    assert run(rig, Q_NODATA, "SELECT 1").json() == {"status": "not_runnable"} and fake.calls == []
    assert [q["can_run"] for q in rig.student("GET").json()["questions"]][1] is False


def test_no_python_rule_is_applied_to_the_starter_of_a_sql_question(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner()
    rig = sql_rig(make_env, clock, folder, monkeypatch, fake)
    assert run(rig, Q_ODD, "SELECT 2").json()["status"] == "ok" and fake.calls[0][0] == "sql"


def test_the_issued_link_keeps_its_data_when_the_analysis_changes_or_the_server_restarts(make_env, clock, folder, monkeypatch):
    fake = ScriptRunner()
    rig = sql_rig(make_env, clock, folder, monkeypatch, fake)
    result, extra = saved_run(4, 0)  # the saved questions are replaced by ones without any sample data
    rig.world.store.save_run(rig.job_id, "ok", result, {"model": "model-a", "models_used": {}, "fallbacks": 0}, None,
                             replacements=extra)
    assert rig.student("GET").json()["questions"][0]["sample_tables"] == database()["tables"]
    rig.restart()
    assert rig.student("GET").json()["questions"][0]["sample_tables"] == database()["tables"]
    run(rig, Q_SQL, "SELECT 1")
    assert json.loads(fake.calls[-1][1])["setup"] == SETUP.strip()


def test_running_leaves_no_code_or_data_in_the_logs(make_env, clock, folder, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    rig = sql_rig(make_env, clock, folder, monkeypatch)
    run(rig, Q_SQL, "SELECT 'QUERY-MARK-3d4'")
    assert "QUERY-MARK" not in caplog.text and "SETUP-MARK" not in caplog.text and "Asha" not in caplog.text


def test_the_real_runner_gets_the_json_on_stdin_only(make_env, clock, folder, monkeypatch):
    from test_api_run_support import FakeProcess
    process = FakeProcess(out=b'{"columns":["a"],"rows":[[1]],"rows_total":1,"truncated":false,"changes":null}\n')
    executor = FakeExecutor(process=process, answers=dict(GOOD_DOCKER))
    rig = sql_rig(make_env, clock, folder, monkeypatch, DockerRunner(executor))
    assert [q["can_run"] for q in rig.student("GET").json()["questions"]] == [True, False, True, True]
    body = run(rig, Q_SQL, "SELECT 1").json()
    assert body["result_table"]["rows"] == [[1]]
    assert json.loads(process.stdin.decode()) == {"setup": SETUP.strip(), "query": "SELECT 1"}
    assert all("Asha" not in arg and "SELECT 1" not in arg for arg in executor.started[0])
