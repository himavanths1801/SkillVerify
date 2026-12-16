"""Git evidence check and its wiring into the score. Offline: fake GitHub, fake models. Fictional data only."""
import copy
import json
import logging
import os

import pytest
from test_api_support import CV_ANSWER, FakeProvider, FakeScanner, FakeValidator, github_ok, make_env, scan_item  # noqa: F401

from api import gitevidence, jobs, pipeline
from api.gitevidence import CONFIRMED, MAX_REPOS_CHECKED, NOT_FOUND, UNAVAILABLE, check_git_evidence
from api.storage import Store
from skillverify.scoring import score_candidate

SECRET = "ghp_FAKE_TOKEN_VALUE_1234567890"


def repo(name, commits=0, source="pushed_at", fork=False, owner="octocat", counted=True, last="2024-01-01T00:00:00Z"):
    return {"name": name, "url": f"https://github.com/{owner}/{name}", "is_fork": fork, "counted": counted,
            "last_commit_date": last, "last_commit_source": source, "commits_in_window": commits if counted else None}


def github(*repos, username="octocat"):
    return {**github_ok(username), "username": username, "repos": list(repos)}


class Fetch:
    """A fake ``fetch_commit_page``: answers per repo name; an Exception value is raised."""

    def __init__(self, answers=None, default=None):
        self.answers, self.default, self.calls = answers or {}, default if default is not None else [], []

    def __call__(self, owner, name, login):
        self.calls.append((owner, name, login))
        answer = self.answers.get(name, self.default)
        if isinstance(answer, Exception):
            raise answer
        return answer


COMMIT = [{"commit": {"author": {"date": "2023-05-05T10:00:00Z"}}}]


# -- the check itself -----------------------------------------------------------------------------------------------
def test_free_confirmation_makes_no_request():
    fetch = Fetch()
    out = check_git_evidence(github(repo("a", 4, "user_commits")), fetch_commit_page=fetch)
    assert out.outcome == CONFIRMED and out.requests_used == 0 and fetch.calls == []
    assert out.repos_with_commits == ["a"] and out.commits_in_window == 4 and out.latest_commit_date == "2024-01-01T00:00:00Z"


def test_old_project_is_found_by_asking_github_newest_first():
    fetch = Fetch({"new": [], "old": COMMIT})
    data = github(repo("old", last="2022-01-01T00:00:00Z"), repo("new", last="2024-01-01T00:00:00Z"))
    out = check_git_evidence(data, fetch_commit_page=fetch)
    assert out.outcome == CONFIRMED and out.requests_used == 2
    assert fetch.calls == [("octocat", "new", "octocat"), ("octocat", "old", "octocat")]
    assert out.repos_checked == ["new", "old"] and out.repos_with_commits == ["old"]
    assert out.latest_commit_date == "2023-05-05T10:00:00Z"


def test_stops_at_the_first_repo_with_a_commit():
    fetch = Fetch({"a": COMMIT})
    out = check_git_evidence(github(repo("a", last="2024-02-01"), repo("b", last="2024-01-01")), fetch_commit_page=fetch)
    assert out.outcome == CONFIRMED and len(fetch.calls) == 1


def test_forks_other_owners_uncounted_and_failed_repos_are_not_in_the_pool():
    fetch = Fetch(default=COMMIT)
    data = github(repo("fork", fork=True), repo("theirs", owner="someoneelse"), repo("skipped", counted=False),
                  dict(repo("broken"), error="x"), {"name": "no-url", "counted": True}, "junk",
                  dict(repo("mismatch"), url="https://github.com/octocat/other"), dict(repo("bad"), url=None))
    out = check_git_evidence(data, fetch_commit_page=fetch)
    assert out.outcome == NOT_FOUND and out.pool_size == 0 and fetch.calls == []  # an empty pool: nothing to ask


def test_owner_match_ignores_case_and_a_commit_in_a_fork_in_window_is_not_free_proof():
    fetch = Fetch({"mine": COMMIT})
    data = github(repo("fork", 9, "user_commits", fork=True), repo("mine", owner="OctoCat"))
    out = check_git_evidence(data, fetch_commit_page=fetch)
    assert out.outcome == CONFIRMED and out.requests_used == 1


def test_pushed_at_or_zero_or_odd_counts_are_not_free_proof():
    fetch = Fetch()
    data = github(repo("a", 5, "pushed_at"), repo("b", 0, "user_commits"), repo("c", True, "user_commits"),
                  dict(repo("d"), commits_in_window="7", last_commit_source="user_commits"))
    out = check_git_evidence(data, fetch_commit_page=fetch)
    assert out.outcome == NOT_FOUND and out.requests_used == 4 and out.reason.startswith("Every repository")


def test_not_found_when_every_repo_was_asked_and_none_has_a_commit():
    out = check_git_evidence(github(repo("a"), repo("b")), fetch_commit_page=Fetch())
    assert out.outcome == NOT_FOUND and out.requests_used == 2 and out.repos_with_commits == []


def test_a_bigger_pool_than_the_cap_is_unavailable_not_not_found():
    repos = [repo(f"r{i:02d}", last=f"2024-01-{i + 1:02d}") for i in range(MAX_REPOS_CHECKED + 1)]
    fetch = Fetch()
    out = check_git_evidence(github(*repos), fetch_commit_page=fetch)
    assert out.outcome == UNAVAILABLE and len(fetch.calls) == MAX_REPOS_CHECKED
    assert out.requests_used <= MAX_REPOS_CHECKED and "Only" in out.reason


def test_a_pool_exactly_at_the_cap_can_be_not_found():
    repos = [repo(f"r{i:02d}") for i in range(MAX_REPOS_CHECKED)]
    out = check_git_evidence(github(*repos), fetch_commit_page=Fetch())
    assert out.outcome == NOT_FOUND and out.requests_used == MAX_REPOS_CHECKED


def test_a_commit_found_inside_a_bigger_pool_still_confirms():
    repos = [repo(f"r{i:02d}", last=f"2024-01-{i + 1:02d}") for i in range(MAX_REPOS_CHECKED + 5)]
    out = check_git_evidence(github(*repos), fetch_commit_page=Fetch({"r14": COMMIT}))
    assert out.outcome == CONFIRMED


@pytest.mark.parametrize("problem", [RuntimeError("HTTP 403 rate limit"), OSError("network down"),
                                     TimeoutError("slow"), ValueError("missing token")])
def test_any_failure_is_unavailable_and_never_raises(problem):
    out = check_git_evidence(github(repo("a"), repo("b")), fetch_commit_page=Fetch(default=problem))
    assert out.outcome == UNAVAILABLE and out.requests_used == 1 and type(problem).__name__ in out.reason


def test_a_failure_after_a_clean_repo_is_still_unavailable():
    out = check_git_evidence(github(repo("a", last="2024-02-01"), repo("b", last="2024-01-01")),
                             fetch_commit_page=Fetch({"a": [], "b": RuntimeError("429")}))
    assert out.outcome == UNAVAILABLE and out.repos_checked == ["a"]


def test_an_odd_answer_from_github_is_unavailable():
    out = check_git_evidence(github(repo("a")), fetch_commit_page=Fetch(default={"message": "x"}))
    assert out.outcome == UNAVAILABLE and "unexpected" in out.reason


def test_no_account_name_or_a_broken_result_is_unavailable():
    assert check_git_evidence({"repos": []}, fetch_commit_page=Fetch()).outcome == UNAVAILABLE
    assert check_git_evidence(None, fetch_commit_page=Fetch()).outcome == UNAVAILABLE
    broken = {"username": "octocat", "repos": 5}  # iterating it raises: caught, never propagates
    out = check_git_evidence(broken, fetch_commit_page=Fetch())
    assert out.outcome == UNAVAILABLE and "TypeError" in out.reason


def test_a_check_that_runs_out_of_time_is_unavailable(monkeypatch):
    ticks = iter([0.0, 0.0, 100.0, 100.0])
    monkeypatch.setattr(gitevidence, "_clock", lambda: next(ticks))
    fetch = Fetch()
    out = check_git_evidence(github(repo("a", last="2"), repo("b", last="1")), fetch_commit_page=fetch)
    assert out.outcome == UNAVAILABLE and out.reason == "The check ran out of time." and len(fetch.calls) == 1


def test_commit_date_is_optional():
    for odd in ({}, {"commit": None}, {"commit": {"author": {"date": 5}}}):
        out = check_git_evidence(github(repo("a")), fetch_commit_page=Fetch({"a": [odd]}))
        assert out.outcome == CONFIRMED and out.latest_commit_date is None


def test_the_record_for_the_saved_data_holds_no_token_or_login():
    out = check_git_evidence(github(repo("a", 2, "user_commits")), fetch_commit_page=Fetch())
    record = out.to_dict()
    assert set(record) == {"outcome", "reason", "pool_size", "repos_checked", "repos_with_commits", "latest_commit_date",
                           "commits_in_window", "requests_used"}
    assert "octocat" not in json.dumps(record)


def test_wanted_only_for_a_job_that_lists_git():
    assert gitevidence.wanted({"skills": [{"skill": "Python"}, {"skill": "Git", "tier": "nice_to_have"}]})
    assert not gitevidence.wanted({"skills": [{"skill": "GitHub"}, {"skill": "Python"}, "x", {"skill": 3}]})
    assert not gitevidence.wanted(None) and not gitevidence.wanted({"skills": "no"})


def test_the_item_added_for_scoring_is_a_copy_shaped_like_the_scanners():
    raw = github(repo("a"), username="octocat")
    raw["tech_stack"] = {"status": "ok", "complete": True, "skills": [scan_item("Python")]}
    kept = copy.deepcopy(raw)
    evidence = check_git_evidence(raw, fetch_commit_page=Fetch({"a": COMMIT}))
    scored = gitevidence.with_git_item(raw, evidence)
    assert raw == kept and scored is not raw  # the raw evidence is never touched
    item = scored["tech_stack"]["skills"][-1]
    assert item == {"skill": "Git", "label": "Git", "in_taxonomy": True, "category": "tools",
                    "evidence_types": ["commit_history"], "repos": ["a"], "examples": [], "confidence": "medium"}
    assert gitevidence.with_git_item({"username": "x"}, evidence)["tech_stack"]["skills"][0]["skill"] == "Git"


def test_the_real_fetcher_uses_the_validators_session_and_reads_one_commit():
    class Response:
        def __init__(self, status):
            self.status_code = status

    class Validator:
        def __init__(self, status=200, body=None):
            self.seen, self.status, self.body = [], status, COMMIT if body is None else body

        def _get(self, path, params=None, allowed_statuses=()):
            self.seen.append((path, params, allowed_statuses))
            return Response(self.status)

        def _json(self, response):
            return self.body

    validator = Validator()
    assert gitevidence.validator_fetcher(validator)("octocat", "a", "octocat") == COMMIT
    assert validator.seen == [("/repos/octocat/a/commits", {"author": "octocat", "per_page": 1}, (409,))]
    assert gitevidence.validator_fetcher(Validator(409))("octocat", "a", "octocat") == []  # an empty repository


# -- through the whole pipeline -------------------------------------------------------------------------------------
def jd_answer(git_signal):
    return {"skills": [
        {"as_written": "Python", "name": "Python", "signal": "required", "evidence": "Python"},
        {"as_written": "Tableau", "name": "Tableau", "signal": "required", "evidence": "Tableau"},
        {"as_written": "Git", "name": "Git", "signal": git_signal, "evidence": "Git"}]}


def cv_answer(*names):
    return dict(CV_ANSWER, skills=[{"as_written": n, "name": n, "context": "skills_section", "project": None,
                                    "evidence": n} for n in names])


TECH = {"status": "ok", "complete": True, "repos_scanned": 3, "skills": [scan_item("Python")]}
JD_TEXT = "Analytics role. Required: Python and Tableau. Git.\n"
CV_FILE = ("cv_priya.txt", b"Priya Sample\nGitHub: github.com/octocat\nSkills: Python, Tableau, Git\n")
CV_NO_LINK = ("cv_priya.txt", b"Priya Sample\nSkills: Python, Tableau, Git\n")


def run(make_env, repos, fetch, git_signal="preferred", cv=("Python", "Tableau", "Git"), jd=None, store=None):
    validator = FakeValidator(result={**github_ok(), "repos": repos})
    env = make_env(provider=FakeProvider(jd=jd or jd_answer(git_signal), cv=cv_answer(*cv)), validator=validator,
                   scanner=FakeScanner(tech=TECH), store=store)
    env.manager._deps.git_fetch_factory = lambda v: fetch
    job = env.run(jd_text=JD_TEXT, cv_file=CV_FILE)
    return env, job


def rows(job):
    return {r["skill"]: r for r in job["result"]["skills"]}


def test_nice_to_have_git_confirmed_by_an_old_commit(make_env):
    # Python must 3 x 1.0 + Tableau must 3 x 0.5 + Git nice 1 x 1.0 = 5.5 of 7 -> 78.6
    env, job = run(make_env, [repo("old")], Fetch({"old": COMMIT}))
    git = rows(job)["Git"]
    assert (git["credit"], git["points"], git["reason"], git["github_status"]) == (1.0, 1.0, "confirmed", "found")
    assert job["result"]["score"]["repo_fingerprint"] == 78.6
    assert job["meta"]["git_evidence"]["outcome"] == "confirmed" and job["meta"]["git_evidence"]["requests_used"] == 1


def test_must_have_git_confirmed_by_an_old_commit(make_env):
    # Python 3 + Tableau 1.5 + Git 3 = 7.5 of 9 -> 83.3 (checked against 6.0 of 9 = 66.7 without the check)
    env, job = run(make_env, [repo("old")], Fetch({"old": COMMIT}), git_signal="required")
    assert rows(job)["Git"]["points"] == 3.0 and job["result"]["score"]["repo_fingerprint"] == 83.3
    _, plain = run(make_env, [repo("old")], Fetch(default=RuntimeError("x")), git_signal="required")
    assert plain["result"]["score"]["repo_fingerprint"] == 66.7 and rows(plain)["Git"]["points"] == 1.5


def test_free_confirmation_in_the_pipeline_makes_no_request(make_env):
    fetch = Fetch()
    env, job = run(make_env, [repo("a", 6, "user_commits")], fetch)
    assert fetch.calls == [] and rows(job)["Git"]["credit"] == 1.0
    assert job["meta"]["git_evidence"]["requests_used"] == 0


def test_unavailable_changes_nothing(make_env):
    env, job = run(make_env, [repo("a")], Fetch(default=RuntimeError("HTTP 429")))
    git = rows(job)["Git"]
    assert (git["credit"], git["points"], git["reason"], git["github_status"]) == (0.5, 0.5, "not_detectable", "not_detectable_from_github")
    assert job["state"] == "done" and job["result"]["score"]["repo_fingerprint"] == 71.4  # 3 + 1.5 + 0.5 of 7
    assert job["meta"]["git_evidence"]["outcome"] == "unavailable"


def test_not_found_keeps_half_credit_and_leaves_the_marker_in_meta_only(make_env):
    env, job = run(make_env, [repo("a")], Fetch(default=[]))
    git = rows(job)["Git"]
    assert (git["credit"], git["points"]) == (0.5, 0.5)
    assert job["result"]["score"]["repo_fingerprint"] == 71.4  # the same number as "unavailable"
    assert job["meta"]["git_evidence"]["outcome"] == "not_found"
    assert "git_evidence" not in job["result"]


def test_no_repo_of_its_own_is_not_found(make_env):
    env, job = run(make_env, [repo("a", fork=True)], Fetch())
    assert job["meta"]["git_evidence"]["outcome"] == "not_found" and job["meta"]["git_evidence"]["pool_size"] == 0


def test_a_job_without_git_is_byte_for_byte_unchanged_and_makes_no_request(make_env):
    no_git = {"skills": jd_answer("preferred")["skills"][:2]}
    fetch = Fetch(default=COMMIT)
    env, job = run(make_env, [repo("old")], fetch, jd=no_git)
    assert fetch.calls == [] and "git_evidence" not in job["meta"]
    kept = env.manager.intermediates(job["id"])
    from test_api_support import rescored
    assert json.dumps(job["result"], sort_keys=True) == json.dumps(rescored(job["result"], kept), sort_keys=True)
    assert "Git" not in rows(job)


def test_the_raw_github_evidence_is_never_changed_and_is_what_the_question_writer_gets(make_env):
    env, job = run(make_env, [repo("old")], Fetch({"old": COMMIT}))
    kept = env.manager.intermediates(job["id"])["github"]
    assert [s["skill"] for s in kept["tech_stack"]["skills"]] == ["Python"]  # no Git item in the stored copy
    assert rows(job)["Git"]["credit"] == 1.0


def test_no_github_account_means_no_check(make_env):
    fetch = Fetch(default=COMMIT)
    env = make_env(provider=FakeProvider(jd=jd_answer("preferred"), cv=cv_answer("Python", "Git")))
    env.manager._deps.git_fetch_factory = lambda v: fetch
    job = env.run(jd_text=JD_TEXT, cv_file=CV_NO_LINK)
    assert fetch.calls == [] and "git_evidence" not in job["meta"]


def test_git_wanted_but_the_scan_has_nothing_to_check(make_env):
    fetch = Fetch(default=COMMIT)
    validator = FakeValidator(result={"status": "no_public_repos", "username": "octocat"})
    env = make_env(provider=FakeProvider(jd=jd_answer("preferred"), cv=cv_answer("Python", "Git")), validator=validator)
    env.manager._deps.git_fetch_factory = lambda v: fetch
    job = env.run(jd_text=JD_TEXT, cv_file=CV_FILE)
    assert fetch.calls == [] and job["state"] == "done" and "git_evidence" not in job["meta"]


def test_the_token_never_reaches_the_logs_or_the_response(make_env, caplog):
    caplog.set_level(logging.DEBUG)
    env, job = run(make_env, [repo("a"), repo("b")], Fetch(default=RuntimeError(f"Bearer {SECRET}")))
    assert SECRET not in caplog.text and SECRET not in json.dumps(job)


def test_a_saved_result_keeps_the_record_and_an_old_one_without_it_still_loads(make_env, tmp_path):
    store = Store(tmp_path)
    env, job = run(make_env, [repo("old")], Fetch({"old": COMMIT}), store=store)
    saved = store.load_analysis(job["id"])
    assert saved["meta"]["git_evidence"]["outcome"] == "confirmed"
    old_meta = {k: v for k, v in saved["meta"].items() if k != "git_evidence"}
    store.save_analysis("old-one", 1.0, saved["result"], old_meta, None)
    again = env.manager.snapshot("old-one")
    assert again["state"] == "done" and "git_evidence" not in again["meta"] and again["result"] == saved["result"]
    store.close() if hasattr(store, "close") else None


def test_the_default_dependencies_use_the_validators_session():
    assert pipeline.default_dependencies().git_fetch_factory is gitevidence.validator_fetcher
    assert jobs.blank_meta().get("git_evidence") is None  # the key is only added when the check ran


# -- the new "not found in code" row: the score is not changed by it ------------------------------------------------
def test_a_complete_scan_with_nothing_found_scores_half_and_says_so_in_the_row():
    from skillverify.jd.growth import load_jd_taxonomy
    jd = {"schema_version": 1, "status": "ok", "job_name": "j",
          "skills": [{"skill": "Python", "tier": "must_have", "category": ""}, {"skill": "SQL", "tier": "nice_to_have", "category": ""}]}
    cv = {"schema_version": 1, "status": "ok", "label": "c", "skills": [{"skill": "Python"}, {"skill": "SQL"}],
          "github": {"username": "octocat", "candidates": ["octocat"]}}
    gh = {**github_ok(), "summary": {"counted_repos": 3, "languages_combined": {}}, "tech_stack": {"status": "ok", "complete": True, "repos_scanned": 3, "skills": []}}
    rows_ = {r["skill"]: r for r in score_candidate(jd, cv, gh, taxonomy=load_jd_taxonomy())["skills"]}
    for name, points in (("Python", 1.5), ("SQL", 0.5)):
        row = rows_[name]
        assert (row["github_status"], row["basis"], row["reason"], row["credit"], row["points"]) == (
            "not_found", "full_scan", "not_found_on_github", 0.5, points)
    incomplete = copy.deepcopy(gh)
    incomplete["tech_stack"]["complete"] = False
    row = {r["skill"]: r for r in score_candidate(jd, cv, incomplete, taxonomy=load_jd_taxonomy())["skills"]}["Python"]
    assert row["reason"] in ("scan_incomplete", "not_found_on_github") and row["basis"] != "full_scan" and row["credit"] == 0.5


# -- opt-in: the real GitHub endpoint (never run by default) ---------------------------------------------------------
@pytest.mark.skipif(os.environ.get("SKILLVERIFY_GITHUB_TESTS") != "1",
                    reason="set SKILLVERIFY_GITHUB_TESTS=1 (and GITHUB_TOKEN) to call the real GitHub API")
def test_real_github_outcome_type_only():
    from skillverify import GitHubValidator
    login = os.environ.get("SKILLVERIFY_GITHUB_TEST_USER", "octocat")
    validator = GitHubValidator()
    data = validator.validate(login)
    out = check_git_evidence(data, fetch_commit_page=gitevidence.validator_fetcher(validator))
    assert out.outcome in (CONFIRMED, NOT_FOUND, UNAVAILABLE)  # the outcome type only: no claim about the account
