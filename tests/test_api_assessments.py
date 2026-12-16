"""Create an assessment and the recruiter's status. Fake clock, fake data, offline."""
import json
import logging

import pytest
from test_api_assessments_support import BASE, DENY, PATHS, Rig, question, saved_run  # noqa: F401
from test_api_assessments_support import clock, folder, make_env  # noqa: F401 (fixtures)

from api import assessments, settings
from api.assessments import AssessmentError, language_of

CREATE_KEYS = {"assessment_id", "status", "student_path", "expires_at", "time_limit_minutes", "question_count",
               "candidate_name", "job_title"}
STATUS_KEYS = CREATE_KEYS | {"started_at", "submitted_at", "seconds_left", "submitted_automatically",
                             "answers_with_code", "grading_status"}


@pytest.fixture
def rig(make_env, clock, folder, monkeypatch):
    return Rig(make_env, clock, folder, monkeypatch)


def code_of(response):
    return response.json()["error"]["code"]


# --------------------------------------------------------------------------
# create
# --------------------------------------------------------------------------
@pytest.mark.parametrize("count", [3, 4, 5])
def test_a_valid_request_creates_an_assessment_with_the_default_time(rig, count):
    response = rig.create(ids=[f"q_{n:04d}" for n in range(1, count + 1)])
    assert response.status == 201
    body = response.json()
    assert set(body) == CREATE_KEYS and body["status"] == "not_started"
    assert body["time_limit_minutes"] == 15 * count and body["question_count"] == count
    assert body["student_path"].startswith("/student/") and len(body["student_path"]) >= len("/student/") + 43
    assert body["assessment_id"].startswith("as_") and body["expires_at"] == assessments.iso(BASE + 7 * 86400)
    assert body["candidate_name"] == "Priya Sample" and body["job_title"]


def test_a_custom_time_limit_is_used(rig):
    assert rig.made(minutes=60)["time_limit_minutes"] == 60


@pytest.mark.parametrize("minutes", [5, 300])
def test_the_edges_of_the_time_limit_are_accepted(make_env, clock, folder, monkeypatch, minutes):
    rig = Rig(make_env, clock, folder, monkeypatch)
    assert rig.made(minutes=minutes)["time_limit_minutes"] == minutes


@pytest.mark.parametrize("minutes", [4, 0, -1, 301, "60", 75.5, True, [75]])
def test_a_bad_time_limit_is_refused(rig, minutes):
    response = rig.create(minutes=minutes)
    assert response.status == 400 and code_of(response) == "bad_time_limit"
    assert response.json()["error"]["retryable"] is False


def test_too_few_and_too_many_questions_are_refused(rig):
    assert code_of(rig.create(ids=["q_0001", "q_0002"])) == "too_few_questions"
    assert rig.create(ids=[]).status == 400
    response = rig.create(ids=[f"q_{n:04d}" for n in range(1, 7)])
    assert response.status == 400 and code_of(response) == "too_many_questions"


def test_unknown_and_duplicate_questions_are_refused(rig):
    assert code_of(rig.create(ids=["q_0001", "q_0002", "q_9999"])) == "unknown_question"
    response = rig.create(ids=["q_0001", "q_0002", "q_0001"])
    assert response.status == 400 and code_of(response) == "duplicate_question"
    assert code_of(rig.create(ids=["q_0001", "q_0002", "q_0001", "q_9999"])) == "duplicate_question"


@pytest.mark.parametrize("body", [
    [1, 2, 3], {"nothing": 1}, {"questions": "q_0001"}, {"questions": [1, 2, 3]}, {"questions": [{"id": 1}] * 3},
    {"questions": [{"text": "x"}] * 3}, b"not json at all", b"",
])
def test_a_malformed_body_is_a_plain_400(rig, body):
    response = rig.create(body=body)
    assert response.status == 400 and code_of(response) == "bad_request"


@pytest.mark.parametrize("text", ["", "   ", 5, "x" * 5001])
def test_a_bad_edited_text_is_refused(rig, text):
    response = rig.create(body={"questions": [{"id": "q_0001", "text": text}, {"id": "q_0002"}, {"id": "q_0003"}]})
    assert response.status == 400 and code_of(response) == "bad_question_text"


def test_a_second_assessment_for_the_same_analysis_is_a_409_with_the_id(rig):
    first = rig.made()
    again = rig.create()
    assert again.status == 409 and code_of(again) == "assessment_exists"
    assert again.json()["error"]["assessment_id"] == first["assessment_id"]
    assert rig.create(body=b"garbage").status == 409  # the existing assessment is reported before the body is read


def test_an_unknown_analysis_and_one_without_finished_questions(rig):
    missing = rig.create(job_id="no-such-analysis")
    assert missing.status == 404 and code_of(missing) == "analysis_not_found"
    second = rig.world.analysis()  # a finished analysis whose questions were never written
    response = rig.create(job_id=second)
    assert response.status == 409 and code_of(response) == "analysis_not_ready"


def test_edited_text_is_stored_and_the_original_question_is_untouched(rig):
    rig.made(texts={"q_0002": "  An edited question text.  "})
    started = rig.student("POST", "/start").json()
    texts = {q["id"]: q["text"] for q in started["questions"]}
    assert texts["q_0002"] == "An edited question text." and texts["q_0001"] == "Question text number 1."
    saved = rig.world.store.load_run(rig.job_id)["result"]["questions"]
    assert saved[1]["question"] == "Question text number 2."  # the saved run keeps the recruiter's original


def test_numbers_follow_the_order_of_the_request_and_replacements_are_usable(rig):
    rig.made(ids=["q_0100", "q_0003", "q_0001"])
    questions = rig.student("POST", "/start").json()["questions"]
    assert [(q["number"], q["id"]) for q in questions] == [(1, "q_0100"), (2, "q_0003"), (3, "q_0001")]
    assert questions[0]["text"] == "Question text number 100."  # a saved replacement


def test_the_assessment_is_a_snapshot_later_changes_to_the_saved_run_do_not_reach_it(rig):
    rig.made(ids=["q_0001", "q_0002", "q_0003"])
    changed, extra = saved_run()
    for item in changed["questions"]:
        item["question"], item["starter_code"] = "CHANGED TEXT", "CHANGED STARTER"
    rig.world.store.save_run(rig.job_id, "ok", changed, {}, None, replacements=extra)
    rig.restart()
    questions = rig.student("POST", "/start").json()["questions"]
    assert all("CHANGED" not in q["text"] and "CHANGED" not in q["starter_code"] for q in questions)


def test_the_language_tag_follows_the_file_extension_and_sql_questions_are_sql():
    cases = {"a.py": "python", "a.js": "javascript", "a.mjs": "javascript", "a.cjs": "javascript",
             "a.ts": "typescript", "a.jsx": "jsx", "a.tsx": "tsx", "a.java": "java", "a.sql": "sql", "a.html": "html",
             "a.htm": "html", "a.css": "css", "a.scss": "css", "a.ipynb": "other", "Makefile": "other",
             "dir.d/script": "other", "A.PY": "python"}
    for path, tag in cases.items():
        assert language_of({"language": "python", "why": {"path": path}}) == tag, path
    assert language_of({"language": "sql", "why": {"path": "web/app.js"}}) == "sql"  # SQL embedded in another file
    assert language_of({"language": "python"}) == "other" and language_of({"why": "x"}) == "other"
    assert set(cases.values()) <= set(assessments.LANGUAGES)


def test_every_language_tag_is_in_the_snapshot(make_env, clock, folder, monkeypatch):
    rig = Rig(make_env, clock, folder, monkeypatch, count=5)
    ids = [f"q_{n:04d}" for n in range(1, 6)]
    rig.made(ids=ids)
    tags = [q["language"] for q in rig.student("POST", "/start").json()["questions"]]
    assert tags == ["python", "javascript", "jsx", "tsx", "sql"]  # the fifth path is a .sql file


def test_the_link_lifetime_setting(make_env, clock, folder, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    assert settings.load_limits({})["assessment_link_days"] == settings.DEFAULT_ASSESSMENT_LINK_DAYS == 7
    for value, expected in (("1", 1), ("30", 30), (" 12 ", 12)):
        assert settings.load_limits({"ASSESSMENT_LINK_DAYS": value})["assessment_link_days"] == expected
    for value in ("0", "31", "lots", "2.5", "-3"):
        assert settings.load_limits({"ASSESSMENT_LINK_DAYS": value})["assessment_link_days"] == 7
    lines = [r.getMessage() for r in caplog.records if r.name == "skillverify.api"]
    assert lines and all("ASSESSMENT_LINK_DAYS" in line and "lots" not in line for line in lines)
    monkeypatch.setattr(settings, "_limits_cache", settings.load_limits({"ASSESSMENT_LINK_DAYS": "3"}))
    rig = Rig(make_env, clock, folder, monkeypatch)
    rig.made()
    assert rig.status().json()["expires_at"] == assessments.iso(BASE + 3 * 86400)


def test_the_default_expiry_is_seven_days_after_creation(rig):
    body = rig.made()
    assert body["expires_at"] == assessments.iso(BASE + 7 * 86400)


def test_the_student_token_is_random_and_only_in_the_two_allowed_responses(rig):
    body = rig.made()
    token = rig.token
    assert len(token) >= 43 and token not in json.dumps({k: v for k, v in body.items() if k != "student_path"})
    again = rig.status().json()
    assert again["student_path"] == f"/student/{token}"
    assert token != assessments.secrets.token_urlsafe(32)  # not derived from anything predictable


# --------------------------------------------------------------------------
# the recruiter's status
# --------------------------------------------------------------------------
def test_status_before_start_during_and_after(rig):
    rig.made(minutes=60)
    first = rig.status().json()
    assert set(first) == STATUS_KEYS and first["status"] == "not_started"
    assert first["started_at"] is None and first["seconds_left"] is None and first["answers_with_code"] == 0
    rig.student("POST", "/start")
    rig.time.advance(600)
    running = rig.status().json()
    assert running["status"] == "in_progress" and running["seconds_left"] == 3000
    assert running["started_at"] == assessments.iso(BASE) and running["submitted_automatically"] is False
    rig.save(1, "print('done')")
    rig.save(2, "# starter 2\nx = 2")  # only the starter: no code written
    rig.save(3, "   \n")
    assert rig.status().json()["answers_with_code"] == 1
    rig.student("POST", "/submit")
    done = rig.status().json()
    assert done["status"] == "submitted" and done["seconds_left"] is None and done["submitted_at"]
    assert done["submitted_automatically"] is False


def test_unknown_assessment_and_no_text_or_code_in_any_recruiter_response(rig):
    missing = rig.status("as_000000000000")
    assert missing.status == 404 and code_of(missing) == "assessment_not_found"
    rig.made()
    rig.student("POST", "/start")
    rig.save(1, "SECRET-STUDENT-CODE-xyz")
    texts = [rig.create().text, rig.status().text]
    for text in texts:
        assert "SECRET-STUDENT-CODE-xyz" not in text and "Question text number" not in text
        assert "starter" not in text.replace("starter_code", "") and DENY["notes"] not in text


def test_the_manager_reports_codes_from_a_closed_set():
    for code, text in assessments.MESSAGES.items():
        error = AssessmentError(400, code).error
        assert error == {"code": code, "message": text, "retryable": False}
    assert AssessmentError(409, "assessment_exists", assessment_id="as_x").error["assessment_id"] == "as_x"


def test_the_question_pool_is_none_for_an_unknown_analysis_and_replacements_are_kept_in_memory(rig):
    assert rig.world.env.questions.pool("no-such-analysis") is None
    pool = rig.world.env.questions.pool(rig.job_id)
    assert [q["id"] for q in pool][-1] == "q_0100" and len(pool) == 6
    pool[0]["question"] = "changed in the copy"
    assert rig.world.env.questions.pool(rig.job_id)[0]["question"] == "Question text number 1."
