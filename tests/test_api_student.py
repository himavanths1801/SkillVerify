"""The student routes: token, start, autosave, deadline, automatic submit, privacy, restart, storage. Fake clock only."""
import asyncio
import json
import logging
import subprocess

import pytest
from test_api_assessments_support import BASE, DENY, FakeDisk, Rig, saved_run  # noqa: F401
from test_api_assessments_support import build, clock, folder, make_env  # noqa: F401 (fixtures)

from api import assessments, storage
from api.assessments import GRACE_SECONDS, MAX_ANSWER_CHARS

ALLOWED_QUESTION_KEYS = {"id", "number", "kind", "language", "text", "starter_code", "code", "can_run"}
NOT_STARTED_KEYS = {"state", "first_name", "job_title", "question_count", "time_limit_minutes"}


@pytest.fixture
def rig(make_env, clock, folder, monkeypatch):
    rig = Rig(make_env, clock, folder, monkeypatch)
    rig.made(minutes=60)
    return rig


def code_of(response):
    return response.json()["error"]["code"]


# --------------------------------------------------------------------------
# the token and the state rules
# --------------------------------------------------------------------------
def test_an_unknown_and_a_malformed_token_give_the_same_404(rig):
    unknown = rig.student("GET", token="A" * 43)
    malformed = rig.student("GET", token="short")
    odd = rig.client.request("GET", "/api/student/has%20space%21")
    for response in (unknown, malformed, odd):
        assert response.status == 404 and code_of(response) == "link_invalid"
    assert unknown.json() == malformed.json() == odd.json()
    for method, suffix in (("POST", "/start"), ("POST", "/submit"), ("POST", "/run"), ("PUT", "/answers/q_0001")):
        assert rig.student(method, suffix, token="nope", body={"code": "x"} if method == "PUT" else None).status == 404


def test_an_expired_link_is_refused_only_before_the_start(rig):
    rig.time.advance(7 * 86400 + 1)
    for method, suffix in (("GET", ""), ("POST", "/start"), ("POST", "/submit"), ("POST", "/run")):
        response = rig.student(method, suffix)
        assert response.status == 410 and code_of(response) == "link_expired", suffix
    assert rig.student("PUT", "/answers/q_0001", body={"code": "x"}).status == 410


def test_a_started_session_survives_the_link_expiry_until_its_deadline(rig):
    rig.student("POST", "/start")
    rig.time.advance(3000)
    assert rig.student("GET").json()["state"] == "in_progress"


def test_before_the_start_only_the_header_is_returned_no_questions(rig):
    body = rig.student("GET").json()
    assert set(body) == NOT_STARTED_KEYS and body["state"] == "not_started"
    assert body["first_name"] == "Priya" and body["question_count"] == 4 and body["time_limit_minutes"] == 60
    assert "questions" not in body and "seconds_left" not in body
    for method, suffix in (("POST", "/submit"), ("POST", "/run")):
        response = rig.student(method, suffix)
        assert response.status == 409 and code_of(response) == "not_started"
    response = rig.save(1, "x")
    assert response.status == 409 and code_of(response) == "not_started"


def test_start_sets_the_deadline_once_and_is_idempotent(rig):
    first = rig.student("POST", "/start")
    assert first.status == 200 and first.json()["seconds_left"] == 3600
    rig.time.advance(900)
    second = rig.student("POST", "/start")
    assert second.json()["seconds_left"] == 2700  # the timer did not restart
    assert rig.status().json()["started_at"] == assessments.iso(BASE)


def test_in_progress_payload_has_exactly_the_allowed_fields(rig):
    body = rig.student("POST", "/start").json()
    assert set(body) == NOT_STARTED_KEYS | {"seconds_left", "questions"} and body["state"] == "in_progress"
    assert [q["number"] for q in body["questions"]] == [1, 2, 3, 4]
    for item in body["questions"]:
        assert set(item) == ALLOWED_QUESTION_KEYS and item["can_run"] is False
        assert item["code"] == item["starter_code"] and item["kind"] in ("fix_code", "write_code")
    assert rig.student("GET").json() == body  # the same payload after a reload


def test_nothing_secret_is_in_any_student_or_recruiter_response(rig, caplog):
    caplog.set_level(logging.DEBUG)
    responses = [rig.student("GET"), rig.student("POST", "/start"), rig.student("GET"), rig.save(1, "mine = 1"),
                 rig.student("PUT", "/answers/q_0001", body={"code": 5}), rig.student("POST", "/run"),
                 rig.save(99, "x"), rig.status(), rig.create(), rig.student("POST", "/submit"),
                 rig.student("GET"), rig.student("POST", "/submit"), rig.student("GET", token="X" * 43)]
    deny = list(DENY.values()) + ["Sample", "@", "libs/dates.py", "web/app.js", "tier", "claimed", "failing_example",
                                  "reference_notes", "why", "must_have", "edited", "score", "email"]
    recruiter = [responses[7], responses[8]]  # the recruiter may see the candidate's name; never the rest
    for response in responses:
        for marker in deny:
            if response in recruiter and marker in ("Sample",):
                continue
            assert marker not in response.text, (response.status, marker)
    names = {"Sample", "Priya Sample"}
    for line in (r.getMessage() for r in caplog.records):
        assert rig.token not in line and "mine = 1" not in line and "Question text number" not in line
        assert not any(name in line for name in names) and "starter" not in line


# --------------------------------------------------------------------------
# autosave
# --------------------------------------------------------------------------
def test_saves_overwrite_and_come_back_in_the_payload(rig):
    rig.student("POST", "/start")
    rig.time.advance(120)
    saved = rig.save(2, "first version")
    assert saved.status == 200 and set(saved.json()) == {"saved_at", "seconds_left"}
    assert saved.json()["seconds_left"] == 3480 and saved.json()["saved_at"] == assessments.iso(BASE + 120)
    rig.save(2, "  exactly as typed \n\n")
    answers = {q["id"]: q["code"] for q in rig.student("GET").json()["questions"]}
    assert answers["q_0002"] == "  exactly as typed \n\n" and answers["q_0001"] == "# starter 1\nx = 1"


def test_the_size_limit_an_unknown_question_and_a_bad_body(rig):
    rig.student("POST", "/start")
    assert rig.save(1, "x" * MAX_ANSWER_CHARS).status == 200
    big = rig.save(1, "x" * (MAX_ANSWER_CHARS + 1))
    assert big.status == 413 and code_of(big) == "answer_too_large"
    assert rig.save(1, "x" * 10).status == 200 and rig.student("GET").json()["questions"][0]["code"] == "x" * 10
    missing = rig.save(9, "x")
    assert missing.status == 404 and code_of(missing) == "question_not_found"
    for body in ({"code": 5}, {"nope": "x"}, [1], b"not json", b""):
        response = rig.student("PUT", "/answers/q_0001", body=body)
        assert response.status == 400 and code_of(response) == "bad_request"


# --------------------------------------------------------------------------
# the deadline, the grace and the automatic submit
# --------------------------------------------------------------------------
def test_saving_within_the_grace_after_the_deadline_works_and_after_it_does_not(rig):
    rig.student("POST", "/start")
    rig.time.advance(3600)  # exactly at the deadline
    assert rig.student("GET").json()["seconds_left"] == 0
    rig.time.advance(GRACE_SECONDS - 1)
    late = rig.save(1, "just in time")
    assert late.status == 200 and late.json()["seconds_left"] == 0
    rig.time.advance(1)  # the grace is over
    refused = rig.save(1, "too late")
    assert refused.status == 409 and code_of(refused) == "time_is_up"
    status = rig.status().json()
    assert status["status"] == "submitted" and status["submitted_automatically"] is True
    assert status["submitted_at"] == assessments.iso(BASE + 3600)  # the deadline, not the moment it was noticed
    again = rig.save(1, "still too late")
    assert again.status == 409 and code_of(again) == "time_is_up"  # a save after an automatic submit says why
    assert status["answers_with_code"] == 1  # the late save was not kept, the earlier one was


def test_automatic_submit_by_a_student_request_by_the_recruiter_status_and_at_startup(make_env, clock, folder, monkeypatch):
    rig = Rig(make_env, clock, folder, monkeypatch)
    rig.made(minutes=10)
    rig.student("POST", "/start")
    rig.save(1, "kept")
    rig.time.advance(10 * 60 + GRACE_SECONDS)
    assert rig.student("GET").json() == {"state": "submitted"}  # found by a student request
    assert rig.status().json()["submitted_automatically"] is True

    other = Rig(make_env, clock, folder.parent / "other", monkeypatch)
    other.made(minutes=10)
    other.student("POST", "/start")
    other.time.advance(10 * 60 + GRACE_SECONDS)
    status = other.status().json()  # found by the recruiter's status
    assert status["status"] == "submitted" and status["submitted_automatically"] is True
    assert other.student("POST", "/submit").status == 409


def test_startup_submits_every_assessment_that_ran_out_while_the_server_was_down(make_env, clock, folder, monkeypatch):
    rig = Rig(make_env, clock, folder, monkeypatch)
    rig.made(minutes=10)
    rig.student("POST", "/start")
    rig.save(2, "typed before the crash")
    rig.time.advance(3 * 3600)
    rig.restart()
    app = rig.world.env.app

    async def start_and_stop():
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(start_and_stop())  # the start-up work: no request needed
    status = rig.status().json()
    assert status["status"] == "submitted" and status["submitted_automatically"] is True
    assert status["submitted_at"] == assessments.iso(BASE + 600) and status["answers_with_code"] == 1
    assert rig.manager.recover() == 0  # nothing left to do


def test_a_running_assessment_is_left_running_by_startup(rig):
    rig.student("POST", "/start")
    rig.time.advance(100)
    rig.restart()
    assert rig.manager.recover() == 0
    assert rig.student("GET").json()["seconds_left"] == 3500


def test_manual_submit_and_everything_after_it(rig):
    rig.student("POST", "/start")
    rig.save(1, "mine")
    done = rig.student("POST", "/submit")
    assert done.status == 200 and done.json() == {"state": "submitted"}
    again = rig.student("POST", "/submit")
    assert again.status == 409 and code_of(again) == "already_submitted"
    assert rig.student("GET").json() == {"state": "submitted"}
    for method, suffix in (("POST", "/start"), ("POST", "/run")):
        response = rig.student(method, suffix)
        assert response.status == 409 and code_of(response) == "already_submitted"
    response = rig.save(1, "after")
    assert response.status == 409 and code_of(response) == "already_submitted"
    assert rig.status().json()["submitted_automatically"] is False


def test_without_a_runner_run_is_unavailable_and_executes_nothing(rig, monkeypatch):
    """The Run route now needs a question and the code; with no runner configured it answers "disabled"."""
    rig.student("POST", "/start")

    def forbidden(*args, **kwargs):
        raise AssertionError("code was executed")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr("builtins.exec", forbidden)
    monkeypatch.setattr("builtins.eval", forbidden)
    rig.save(1, "import os; os.system('echo hi')")
    response = rig.student("POST", "/run", body={"question_id": "q_0001", "code": "print(1)"})
    assert response.status == 200 and response.json() == {"status": "unavailable", "reason": "disabled"}


def test_seconds_left_follows_the_fake_clock(rig):
    assert rig.student("POST", "/start").json()["seconds_left"] == 3600
    for passed, left in ((1, 3599), (59.5, 3541), (1800, 1800), (3599.2, 1)):
        rig.time.now = BASE + passed
        assert rig.student("GET").json()["seconds_left"] == left
        assert rig.status().json()["seconds_left"] == left


# --------------------------------------------------------------------------
# restart and storage
# --------------------------------------------------------------------------
def test_a_restart_restores_the_assessment_the_answers_and_the_running_deadline(rig):
    rig.student("POST", "/start")
    rig.time.advance(1000)
    rig.save(3, "code that must survive")
    link = rig.status().json()["student_path"]
    rig.restart()
    again = rig.student("GET").json()
    assert again["state"] == "in_progress" and again["seconds_left"] == 2600
    assert {q["id"]: q["code"] for q in again["questions"]}["q_0003"] == "code that must survive"
    assert rig.status().json()["student_path"] == link and rig.status().json()["answers_with_code"] == 1
    assert rig.create().status == 409  # still one assessment per analysis
    rig.time.advance(3000)
    assert rig.student("GET").json() == {"state": "submitted"}


def test_an_assessment_that_was_never_started_is_restored_too(rig):
    rig.restart()
    assert rig.student("GET").json()["state"] == "not_started" and rig.status().json()["status"] == "not_started"


def test_without_storage_the_whole_flow_works_in_memory(make_env, clock, monkeypatch):
    from test_api_questions import World  # noqa: F401
    from test_api_assessments_support import FakeTime
    from test_api_questions import Fleet, shop_files, scan, validation  # noqa: F401
    from test_api_support import FakeScanner, FakeValidator, CHAIN
    from api.models import ModelChain

    time = FakeTime()
    monkeypatch.setattr(assessments, "_clock", time)
    fleet, files = Fleet(), shop_files()
    env = make_env(provider_factory=fleet.make, chain=ModelChain(CHAIN, clock=clock), files_factory=lambda: files,
                   validator=FakeValidator(validation()), scanner=FakeScanner(scan()))
    world = World(env, fleet, files, clock, env.manager)
    job_id = world.analysis()
    asked = world.ask(job_id)["result"]["questions"]
    ids = [q["id"] for q in asked[:3]]
    body = json.dumps({"questions": [{"id": i} for i in ids], "time_limit_minutes": 30}).encode()
    created = env.client.request("POST", f"/api/analyses/{job_id}/assessments", raw_body=body,
                                 content_type="application/json")
    assert created.status == 201
    token = created.json()["student_path"].rsplit("/", 1)[1]
    started = env.client.request("POST", f"/api/student/{token}/start")
    assert started.status == 200 and len(started.json()["questions"]) == 3
    saved = env.client.request("PUT", f"/api/student/{token}/answers/{ids[0]}", raw_body=b'{"code": "in memory"}',
                               content_type="application/json")
    assert saved.status == 200
    assert env.client.request("GET", f"/api/assessments/{created.json()['assessment_id']}").json()[
        "answers_with_code"] == 1
    assert env.app.state.assessments.recover() == 0 and env.app.state.assessments.purge(14) == 0
    assert env.client.request("POST", f"/api/student/{token}/submit").json() == {"state": "submitted"}


def test_a_broken_data_file_switches_storage_off_and_the_flow_still_works(make_env, clock, folder, monkeypatch, tmp_path):
    rig = Rig(make_env, clock, folder, monkeypatch)
    rig.world.env.app.state.assessments._store = storage.Store(tmp_path / "plain-file-not-a-folder")
    (tmp_path / "plain-file-not-a-folder").write_text("x")  # a file where the folder should be
    rig.made()
    assert rig.student("POST", "/start").status == 200
    assert rig.save(1, "still saved in memory").status == 200
    assert rig.status().json()["answers_with_code"] == 1
    assert rig.student("POST", "/submit").status == 200


# --------------------------------------------------------------------------
# what is stored, and retention
# --------------------------------------------------------------------------
def test_the_store_keeps_only_the_student_facing_snapshot(rig):
    rig.student("POST", "/start")
    rig.save(1, "mine")
    row = rig.world.store.load_assessment("id", rig.assessment["assessment_id"])
    assert set(row) == {"id", "analysis_id", "token", "created", "expires", "time_limit", "candidate_name", "job_title",
                        "questions", "started", "submitted", "auto", "last_activity"}
    assert all(set(q) == {"id", "number", "kind", "language", "text", "starter_code"} for q in row["questions"])
    assert DENY["notes"] not in json.dumps(row) and DENY["repo"] not in json.dumps(row)
    assert rig.world.store.load_assessment("token", rig.token)["id"] == row["id"]
    assert rig.world.store.load_assessment("analysis", rig.job_id)["id"] == row["id"]
    assert rig.world.store.load_assessment("id", "missing") is None
    assert rig.world.store.load_answers(row["id"]) == {"q_0001": {"code": "mine", "saved": BASE}}
    assert rig.world.store.in_progress_ids() == [row["id"]]


def test_retention_follows_the_last_activity_and_never_deletes_a_running_assessment(make_env, clock, folder, monkeypatch):
    disk = FakeDisk()
    rig = Rig(make_env, clock, folder, monkeypatch, disk=disk)
    store = rig.world.store
    base = {"analysis_id": "a", "token": "t", "created": 1.0, "expires": 2.0, "time_limit": 60, "candidate_name": None,
            "job_title": None, "questions": [], "started": None, "submitted": None, "auto": False,
            "last_activity": disk.now - 20 * 86400}
    store.save_assessment({**base, "id": "as_old_waiting", "analysis_id": "a1", "token": "t1"})
    store.save_assessment({**base, "id": "as_old_submitted", "analysis_id": "a2", "token": "t2", "started": 1.0,
                           "submitted": 2.0})
    store.save_assessment({**base, "id": "as_old_running", "analysis_id": "a3", "token": "t3", "started": 1.0})
    store.save_assessment({**base, "id": "as_fresh", "analysis_id": "a4", "token": "t4", "last_activity": disk.now})
    store.save_answer("as_old_submitted", "q", "code", disk.now - 20 * 86400)
    store.save_answer("as_fresh", "q", "code", disk.now)
    assert store.purge_assessments(14) == 2
    assert store.load_assessment("id", "as_old_running") is not None and store.load_assessment("id", "as_fresh")
    assert store.load_assessment("id", "as_old_waiting") is None and store.load_assessment("id", "as_old_submitted") is None
    assert store.load_answers("as_old_submitted") == {} and store.load_answers("as_fresh")
    assert rig.manager.purge(14) == 0


def test_the_manager_purge_logs_a_count(make_env, clock, folder, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    disk = FakeDisk()
    disk.now = BASE
    rig = Rig(make_env, clock, folder, monkeypatch, disk=disk)
    rig.made()
    disk.now = BASE + 30 * 86400  # the store's own clock: no activity for 30 days
    assert rig.manager.purge(14) == 1
    assert any(r.getMessage() == "Old assessments removed: 1" for r in caplog.records)


def test_the_disabled_store_methods_do_nothing(tmp_path):
    (tmp_path / "file").write_text("x")
    off = storage.Store(tmp_path / "file")
    assert off.save_assessment({"id": "x"}) is False and off.load_assessment("id", "x") is None
    assert off.save_answer("a", "q", "c", 1.0) is False and off.load_answers("a") == {}
    assert off.in_progress_ids() == [] and off.purge_assessments(1) == 0


# --------------------------------------------------------------------------
# edge cases of the manager itself
# --------------------------------------------------------------------------
class Stub:
    def __init__(self, meta, pool):
        self.meta, self.found = meta, pool

    def snapshot(self, _):
        return {"meta": self.meta}

    def pool(self, _):
        return self.found


def test_a_candidate_without_a_name_has_no_first_name_and_a_blank_name_too(monkeypatch):
    monkeypatch.setattr(assessments, "_clock", lambda: BASE)
    pool = saved_run(3, 0)[0]["questions"]
    body = {"questions": [{"id": q["id"]} for q in pool]}
    for meta in ({}, {"candidate_name": "   "}, {"candidate_name": None, "job_title": None}):
        manager = assessments.AssessmentManager(Stub(meta, pool), Stub({}, pool))
        created = manager.create("a", body)
        token = created["student_path"].rsplit("/", 1)[1]
        assert manager.get(token)["first_name"] is None
    assert manager.status(created["assessment_id"])["candidate_name"] is None
    odd = assessments.AssessmentManager(Stub("not a dict", pool), Stub({}, pool))
    assert odd.create("a", body)["job_title"] is None


def test_a_pool_with_odd_entries_only_offers_the_real_questions(monkeypatch):
    monkeypatch.setattr(assessments, "_clock", lambda: BASE)
    pool = [None, "x", {"no": "id"}, *saved_run(3, 0)[0]["questions"]]
    manager = assessments.AssessmentManager(Stub({}, pool), Stub({}, pool))
    body = {"questions": [{"id": f"q_{n:04d}"} for n in (1, 2, 3)]}
    assert manager.create("a", body)["question_count"] == 3
