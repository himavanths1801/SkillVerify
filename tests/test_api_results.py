"""The recruiter's results: Grade again for one question or all of them (history, a failed regrade keeping the old
grade), the cut-off marker, the overall note, and the proof that students see none of it. Fakes only."""
import json
import sqlite3
import threading

import pytest
from test_api_assessments_support import DENY, Rig, clock, folder, make_env  # noqa: F401 (fixtures)
from test_api_grading import (CHAIN, FAIL, LIMIT, PARTIAL, PASS, TIERS, Models, attempt, grading_status, make_rig,
                              override, rows, submit_all, view)

from api import grading
from api.models import ModelChain
from api.storage import FILE_NAME, Store

NOTE_MARK = "OVERALL-NOTE-MARK-91"
CUTOFF_MARK = 37.123


def path(rig, suffix):
    return f"/api/assessments/{rig.assessment['assessment_id']}{suffix}"


def post(rig, suffix):
    return rig.client.request("POST", path(rig, suffix))


def put(rig, suffix, body):
    return rig.client.request("PUT", path(rig, suffix), raw_body=json.dumps(body).encode(), content_type="application/json")


def regrade_one(rig, number):
    return post(rig, f"/questions/q_{number:04d}/regrade")


def finish(rig):
    rig.manager.wait_grading(rig.assessment["assessment_id"])


def graded_rig(make_env, clock, folder, monkeypatch, models=None, **kwargs):
    models = models or Models()
    rig = make_rig(make_env, clock, folder, monkeypatch, models, tiers=TIERS, **kwargs)
    submit_all(rig)
    return rig, models


# --------------------------------------------------------------------------
# what the recruiter's view carries now
# --------------------------------------------------------------------------
def test_the_view_carries_text_answer_history_cutoff_and_note_but_no_notes(make_env, clock, folder, monkeypatch):
    rig, _ = graded_rig(make_env, clock, folder, monkeypatch)
    body = view(rig)
    assert body["cutoff"] is None and body["candidate_name"] and body["job_title"]
    one = body["attempts"][0]
    assert one["overall_note"] is None
    first = one["questions"][0]
    assert first["text"] and first["answer"] == "answer_1 = 1 * 2" and first["history"] == []
    assert (first["regrading"], first["regrade_failed"]) == (False, False)
    text = json.dumps(body)
    assert DENY["notes"] not in text and DENY["repo"] not in text


def test_an_unanswered_question_shows_its_starter_code(make_env, clock, folder, monkeypatch):
    rig = make_rig(make_env, clock, folder, monkeypatch, Models(), tiers=TIERS)
    submit_all(rig, {1: "answer = 1"})
    assert rows(rig)[2]["answer"] == "# starter 2\nx = 2"


# --------------------------------------------------------------------------
# Grade again for one question
# --------------------------------------------------------------------------
def test_a_question_regrade_replaces_the_ai_grade_keeps_the_history_and_the_override(make_env, clock, folder, monkeypatch):
    rig, models = graded_rig(make_env, clock, folder, monkeypatch)
    assert attempt(rig)["score"]["score"] == 100.0
    override(rig, 2, {"verdict": "fail", "note": "my view"})
    assert attempt(rig)["score"]["score"] == 62.5            # (3 + 0 + 1 + 1) / 8
    models.scripts["*"] = [PARTIAL]
    response = regrade_one(rig, 1)
    assert response.status == 202 and response.json()["started"] is True
    finish(rig)
    first, second = rows(rig)[1], rows(rig)[2]
    assert (first["verdict"], first["status"], first["regrading"], first["regrade_failed"]) == ("partial", "graded", False, False)
    assert [entry["verdict"] for entry in first["history"]] == ["pass"] and first["history"][0]["reason"] == PASS["reason"]
    assert (second["verdict"], second["override_verdict"], second["effective_verdict"]) == ("pass", "fail", "fail")
    assert attempt(rig)["score"]["score"] == 43.8            # (1.5 + 0 + 1 + 1) / 8 = 43.75
    override(rig, 2, {"verdict": None})                       # clearing the override: the AI grade counts again
    assert attempt(rig)["score"]["score"] == 81.3             # (1.5 + 3 + 1 + 1) / 8 = 81.25


def test_regrading_keeps_the_override_over_the_new_ai_grade(make_env, clock, folder, monkeypatch):
    rig, models = graded_rig(make_env, clock, folder, monkeypatch)
    override(rig, 1, {"verdict": "partial", "note": "n"})
    models.scripts["*"] = [FAIL]
    regrade_one(rig, 1)
    finish(rig)
    row = rows(rig)[1]
    assert (row["verdict"], row["override_verdict"], row["override_note"], row["effective_verdict"]) == (
        "fail", "partial", "n", "partial")
    assert attempt(rig)["score"]["score"] == 81.3             # (1.5 + 3 + 1 + 1) / 8 = 81.25


def test_the_history_is_capped(make_env, clock, folder, monkeypatch):
    rig, models = graded_rig(make_env, clock, folder, monkeypatch)
    for number in range(grading.MAX_HISTORY + 2):
        models.scripts["*"] = [{"verdict": "partial", "reason": f"round {number}"}]
        regrade_one(rig, 1)
        finish(rig)
    history = rows(rig)[1]["history"]
    assert len(history) == grading.MAX_HISTORY and history[0]["reason"] == f"round {grading.MAX_HISTORY}"


@pytest.mark.parametrize("failure", [[{"verdict": "x"}, {"verdict": "x"}], [LIMIT] * 2])
def test_a_failed_regrade_keeps_the_earlier_grade_and_leaves_the_others_alone(make_env, clock, folder, monkeypatch, failure):
    rig, models = graded_rig(make_env, clock, folder, monkeypatch)
    before = {n: dict(row) for n, row in rows(rig).items()}
    models.scripts["*"] = list(failure)
    models.scripts["model-a"] = list(failure) if failure[0] is LIMIT else []
    models.scripts["model-b"] = list(failure) if failure[0] is LIMIT else []
    regrade_one(rig, 1)
    finish(rig)
    row = rows(rig)[1]
    assert (row["verdict"], row["reason"], row["status"], row["effective_verdict"]) == ("pass", PASS["reason"], "graded", "pass")
    assert (row["regrade_failed"], row["regrading"], row["history"]) == (True, False, [])
    assert grading_status(rig) == "graded" and attempt(rig)["score"]["score"] == 100.0
    for number in (2, 3, 4):
        assert rows(rig)[number] == before[number]
    if failure[0] is not LIMIT:  # (after a rate limit the models rest for a while)
        models.scripts.clear()
        regrade_one(rig, 1)                                   # the button works again; success clears the note
        finish(rig)
        assert rows(rig)[1]["regrade_failed"] is False


def test_regrading_a_question_that_was_never_graded_fails_like_a_first_grading(make_env, clock, folder, monkeypatch):
    models = Models({"*": [{"verdict": "x"}, {"verdict": "x"}]})
    rig = make_rig(make_env, clock, folder, monkeypatch, models, tiers=TIERS)
    submit_all(rig)
    assert rows(rig)[1]["status"] == "failed"
    models.scripts["*"] = [{"verdict": "x"}, {"verdict": "x"}]
    regrade_one(rig, 1)
    finish(rig)
    assert (rows(rig)[1]["status"], rows(rig)[1]["regrade_failed"], rows(rig)[1]["failure"]) == (
        "failed", False, grading.FAILURES["unusable"])
    models.scripts.clear()
    regrade_one(rig, 1)
    finish(rig)
    assert rows(rig)[1]["status"] == "graded" and rows(rig)[1]["history"] == []


def test_regrade_shortcuts_make_no_model_calls(make_env, clock, folder, monkeypatch):
    models = Models()
    rig = make_rig(make_env, clock, folder, monkeypatch, models, tiers=TIERS)
    submit_all(rig, {1: "# starter 1\nx = 1", 2: "  ", 3: "# starter 3\nx = 3", 4: ""})
    assert models.calls == []
    assert post(rig, "/grading/regrade").status == 202
    finish(rig)
    assert models.calls == [] and {r["verdict"] for r in attempt(rig)["questions"]} == {"fail"}
    assert regrade_one(rig, 1).status == 202
    finish(rig)
    assert models.calls == [] and rows(rig)[1]["history"][0]["reason"] == grading.REASON_STARTER


def test_a_question_regrade_needs_a_known_question_a_submitted_attempt_and_no_run_in_progress(make_env, clock, folder, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def slow(system, user):
        entered.set()
        release.wait(5)
        return PASS

    models = Models()
    rig = make_rig(make_env, clock, folder, monkeypatch, models, tiers=TIERS)
    rig.made()
    assert regrade_one(rig, 1).json()["error"]["code"] == "not_submitted"
    assert post(rig, "/grading/regrade").json()["error"]["code"] == "not_submitted"
    rig.student("POST", "/start")
    rig.save(1, "answer = 1 * 2")
    rig.save(2, "answer = 2 * 2")
    rig.student("POST", "/submit")
    finish(rig)
    assert post(rig, "/questions/q_9999/regrade").json()["error"]["code"] == "question_not_found"
    assert rig.client.request("POST", "/api/assessments/as_nope/grading/regrade").status == 404
    models.default = slow
    assert regrade_one(rig, 1).status == 202
    assert entered.wait(5)
    for response in (regrade_one(rig, 2), post(rig, "/grading/regrade")):
        assert response.status == 409 and response.json()["error"]["code"] == "grading_running"
    assert rows(rig)[1]["regrading"] is True and grading_status(rig) == "grading"
    release.set()
    finish(rig)
    assert grading_status(rig) == "graded"


def test_with_grading_switched_off_a_regrade_starts_nothing(make_env, clock, folder, monkeypatch):
    rig = Rig(make_env, clock, folder, monkeypatch)
    rig.made()
    rig.student("POST", "/start")
    rig.student("POST", "/submit")
    assert regrade_one(rig, 1).json() == {"started": False, "grading_status": "submitted"}
    assert post(rig, "/grading/regrade").json()["started"] is False


# --------------------------------------------------------------------------
# Grade again for the whole attempt
# --------------------------------------------------------------------------
def test_a_whole_regrade_regrades_every_question_keeps_overrides_and_history(make_env, clock, folder, monkeypatch):
    rig, models = graded_rig(make_env, clock, folder, monkeypatch)
    override(rig, 3, {"verdict": "fail", "note": "mine"})
    calls = len(models.calls)
    models.scripts["*"] = [PARTIAL] * 4
    assert post(rig, "/grading/regrade").status == 202
    finish(rig)
    assert len(models.calls) == calls + 4
    for number in (1, 2, 3, 4):
        row = rows(rig)[number]
        assert (row["verdict"], [h["verdict"] for h in row["history"]]) == ("partial", ["pass"])
    assert (rows(rig)[3]["override_verdict"], rows(rig)[3]["override_note"], rows(rig)[3]["effective_verdict"]) == ("fail", "mine", "fail")
    assert attempt(rig)["score"]["score"] == 43.8             # (1.5 + 1.5 + 0 + 0.5) / 8 = 43.75


def test_the_failed_or_pending_only_grade_again_is_unchanged(make_env, clock, folder, monkeypatch):
    models = Models({"*": [{"verdict": "x"}, {"verdict": "x"}]})
    rig = make_rig(make_env, clock, folder, monkeypatch, models, tiers=TIERS)
    submit_all(rig)
    calls = len(models.calls)
    assert rig.client.request("POST", path(rig, "/grading/retry")).json()["started"] is True
    finish(rig)
    assert len(models.calls) == calls + 1 and rows(rig)[1]["history"] == []   # only the failed one, no history
    assert rig.client.request("POST", path(rig, "/grading/retry")).json()["started"] is False


# --------------------------------------------------------------------------
# the cut-off marker
# --------------------------------------------------------------------------
@pytest.mark.parametrize("value", [0, 100, 35, 50.5, 0.0])
def test_a_cutoff_is_saved_and_changes_no_grade_or_score(make_env, clock, folder, monkeypatch, value):
    rig, _ = graded_rig(make_env, clock, folder, monkeypatch)
    before = json.dumps(attempt(rig)["questions"]), json.dumps(attempt(rig)["score"])
    response = put(rig, "/cutoff", {"cutoff": value})
    assert response.status == 200 and response.json()["cutoff"] == float(value)
    assert view(rig)["cutoff"] == float(value)
    assert (json.dumps(attempt(rig)["questions"]), json.dumps(attempt(rig)["score"])) == before
    assert put(rig, "/cutoff", {"cutoff": None}).json()["cutoff"] is None


@pytest.mark.parametrize("body", [{"cutoff": -1}, {"cutoff": 100.5}, {"cutoff": "50"}, {"cutoff": True}, {"cutoff": [1]},
                                  {"cutoff": float("nan")}, {"cutoff": float("inf")}])
def test_a_bad_cutoff_is_refused(make_env, clock, folder, monkeypatch, body):
    rig, _ = graded_rig(make_env, clock, folder, monkeypatch)
    put(rig, "/cutoff", {"cutoff": 40})
    response = put(rig, "/cutoff", body)
    assert response.status == 400 and response.json()["error"]["code"] == "bad_cutoff"
    assert view(rig)["cutoff"] == 40.0


@pytest.mark.parametrize("body", [{}, {"cutoff": 1, "x": 2}, {"value": 1}, [1]])
def test_a_cutoff_body_of_the_wrong_shape_is_refused(make_env, clock, folder, monkeypatch, body):
    rig, _ = graded_rig(make_env, clock, folder, monkeypatch)
    assert put(rig, "/cutoff", body).json()["error"]["code"] == "bad_request"


def test_the_cutoff_and_the_note_are_kept_by_the_database(make_env, clock, folder, monkeypatch):
    rig, _ = graded_rig(make_env, clock, folder, monkeypatch)
    put(rig, "/cutoff", {"cutoff": 61.5})
    put(rig, "/note", {"note": "Looked at it twice."})
    rig.restart()
    assert view(rig)["cutoff"] == 61.5 and attempt(rig)["overall_note"] == "Looked at it twice."


def test_a_cutoff_and_a_note_need_a_submitted_attempt(make_env, clock, folder, monkeypatch):
    rig = make_rig(make_env, clock, folder, monkeypatch, Models())
    rig.made()
    assert put(rig, "/cutoff", {"cutoff": 5}).json()["error"]["code"] == "not_submitted"
    assert put(rig, "/note", {"note": "x"}).json()["error"]["code"] == "not_submitted"


# --------------------------------------------------------------------------
# the overall note
# --------------------------------------------------------------------------
def test_the_overall_note_is_trimmed_capped_and_removable(make_env, clock, folder, monkeypatch):
    rig, _ = graded_rig(make_env, clock, folder, monkeypatch)
    assert put(rig, "/note", {"note": "  Good thinking.\nSecond line.  "}).json()["attempts"][0]["overall_note"] == "Good thinking.\nSecond line."
    assert attempt(rig)["overall_note"] == "Good thinking.\nSecond line."
    assert put(rig, "/note", {"note": "x" * 2000}).status == 200
    for body, code in (({"note": "x" * 2001}, "bad_overall_note"), ({"note": 5}, "bad_overall_note"),
                       ({}, "bad_request"), ({"note": "a", "b": 1}, "bad_request")):
        response = put(rig, "/note", body)
        assert response.status == 400 and response.json()["error"]["code"] == code
    assert put(rig, "/note", {"note": "   "}).json()["attempts"][0]["overall_note"] is None
    put(rig, "/note", {"note": "again"})
    assert put(rig, "/note", {"note": None}).json()["attempts"][0]["overall_note"] is None


# --------------------------------------------------------------------------
# restart safety and unexpected problems of a regrade
# --------------------------------------------------------------------------
def test_a_regrade_cut_short_by_a_restart_keeps_the_old_grade(make_env, clock, folder, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def stuck(system, user):
        entered.set()
        release.wait(5)
        return FAIL

    rig, models = graded_rig(make_env, clock, folder, monkeypatch)
    models.default = stuck
    regrade_one(rig, 1)
    assert entered.wait(5) and grading_status(rig) == "grading"
    second = Models()
    rig.env_kwargs.update(question_provider_factory=second.make, grader_chain=ModelChain(CHAIN, clock=clock),
                          groq_factory=lambda name: second.make("groq:" + name))
    rig.restart()
    rig.manager.recover()
    row = rows(rig)[1]
    assert (row["verdict"], row["regrading"], row["regrade_failed"], row["effective_verdict"]) == ("pass", False, True, "pass")
    assert grading_status(rig) == "graded"
    release.set()


def test_a_regrade_that_crashes_keeps_the_old_grade(make_env, clock, folder, monkeypatch):
    rig, _ = graded_rig(make_env, clock, folder, monkeypatch)
    monkeypatch.setattr(rig.manager._grader, "session", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    post(rig, "/grading/regrade")
    finish(rig)
    assert {(r["verdict"], r["regrade_failed"], r["regrading"]) for r in attempt(rig)["questions"]} == {("pass", True, False)}
    assert grading_status(rig) == "graded"


# --------------------------------------------------------------------------
# old databases, retention
# --------------------------------------------------------------------------
def test_grades_saved_before_this_step_still_load(make_env, clock, folder, monkeypatch):
    rig, _ = graded_rig(make_env, clock, folder, monkeypatch)
    old_shape = {"status": "graded", "verdict": "partial", "reason": "r", "basis": "read", "provider": "gemini",
                 "model": "m", "failure": None, "started": 1.0, "finished": 2.0, "override_verdict": None,
                 "override_note": None, "override_at": None}
    rig.world.store.save_grade(rig.assessment["assessment_id"], "q_0001", old_shape)
    with sqlite3.connect(str(folder / FILE_NAME)) as raw:
        raw.execute("DROP TABLE assessment_review")
    rig.restart()
    row = rows(rig)[1]
    assert (row["verdict"], row["history"], row["regrading"], row["regrade_failed"]) == ("partial", [], False, False)
    assert view(rig)["cutoff"] is None and attempt(rig)["overall_note"] is None


def test_the_review_table_is_created_on_open_and_purged_with_its_assessment(tmp_path):
    store = Store(tmp_path)
    assert store.load_review("as_x") == {"cutoff": None, "note": None}
    assert store.save_review("as_x", 12.5, "n") and store.load_review("as_x") == {"cutoff": 12.5, "note": "n"}
    now = store._clock()
    store.save_assessment({"id": "as_x", "analysis_id": "an", "token": "t" * 30, "created": now - 999 * 86400,
                           "expires": now, "time_limit": 30, "candidate_name": None, "job_title": None, "questions": [],
                           "started": 1.0, "submitted": 2.0, "auto": False, "last_activity": now - 999 * 86400})
    assert store.purge_assessments(14, 90) == 1
    assert store.load_review("as_x") == {"cutoff": None, "note": None}


# --------------------------------------------------------------------------
# students see none of it
# --------------------------------------------------------------------------
FORBIDDEN = ("cutoff", "cut-off", "threshold", "history", "regrade", "regrading", "overall", "verdict", "grading", "graded",
             "score", "override", NOTE_MARK.lower(), str(CUTOFF_MARK), "earlier")


def test_no_student_route_carries_anything_new(make_env, clock, folder, monkeypatch):
    models = Models({"*": [PASS, FAIL, PARTIAL, PASS]})
    rig = make_rig(make_env, clock, folder, monkeypatch, models, tiers=TIERS)
    seen = []

    def step(method, suffix="", **kwargs):
        response = rig.student(method, suffix, **kwargs)
        seen.append(response.text)
        return response

    rig.made()
    step("GET")
    step("POST", "/start")
    step("GET")
    step("PUT", "/answers/q_0001", body={"code": "answer = 1"})
    step("POST", "/run", body={"question_id": "q_0001", "code": "answer = 1"})
    step("POST", "/submit")
    finish(rig)
    put(rig, "/cutoff", {"cutoff": CUTOFF_MARK})
    put(rig, "/note", {"note": NOTE_MARK})
    override(rig, 1, {"verdict": "fail", "note": "n"})
    regrade_one(rig, 1)
    finish(rig)
    for method, suffix in (("GET", ""), ("POST", "/start"), ("POST", "/submit"), ("POST", "/run"),
                           ("PUT", "/answers/q_0001"), ("GET", "/grading"), ("POST", "/grading/regrade"),
                           ("POST", "/questions/q_0001/regrade"), ("PUT", "/cutoff"), ("PUT", "/note")):
        step(method, suffix, body={"code": "x", "question_id": "q_0001", "cutoff": 1, "note": "x"} if method != "GET" else None)
    for text in seen:
        lowered = text.lower()
        assert not any(word in lowered for word in FORBIDDEN), text


def test_a_student_token_opens_none_of_the_new_recruiter_routes(make_env, clock, folder, monkeypatch):
    rig, _ = graded_rig(make_env, clock, folder, monkeypatch)
    token = rig.token
    for method, suffix, body in (("POST", "/grading/regrade", None), ("POST", "/questions/q_0001/regrade", None),
                                 ("PUT", "/cutoff", {"cutoff": 5}), ("PUT", "/note", {"note": "x"})):
        response = rig.client.request(method, f"/api/assessments/{token}{suffix}",
                                      raw_body=json.dumps(body).encode() if body else None,
                                      content_type="application/json" if body else None)
        assert response.status == 404 and response.json()["error"]["code"] == "assessment_not_found"
    assert view(rig)["cutoff"] is None and attempt(rig)["overall_note"] is None
