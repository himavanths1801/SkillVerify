"""Git evidence: does the candidate really have their own commits in a repository they own?

The Phase 1 scan cannot see "Git" (no file or package shows it), and it only counts commits of the last 180 days, so
Git always read "not checked" at half credit. This module adds a small, separate check from the API side, without
touching Phase 1:

* only when the job description lists Git (otherwise nothing runs and no request is made);
* the pool is the candidate's own, non-fork repositories (owned by the account, not merely contributed to);
* free confirmation first: a pool repo that already has ``commits_in_window > 0`` from the candidate's own commits;
* otherwise one request per repo, newest first, at most ``MAX_REPOS_CHECKED``: ``GET /repos/{owner}/{repo}/commits?
  author={login}&per_page=1`` with no date limit, stopping at the first repo that has a commit.

The outcome is ``confirmed``, ``not_found`` (the check ran completely and found nothing) or ``unavailable`` (a request
failed, or the pool was bigger than the cap so the check was not exhaustive): never "not found" for something that
was not fully checked. ``check_git_evidence`` never raises. The token is never seen here: the caller supplies the
function that talks to GitHub, and nothing returned or logged holds a header or a URL with secrets.
"""
import copy
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

log = logging.getLogger("skillverify.api")

GIT_SKILL = "Git"
MAX_REPOS_CHECKED = 10        # one request per repo, at most this many (change here)
TIME_BUDGET_SECONDS = 25.0    # the whole check; the validator's own retries can be slow, so stop between requests
CONFIRMED, NOT_FOUND, UNAVAILABLE = "confirmed", "not_found", "unavailable"

_REPO_URL = re.compile(r"https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})/?")
_clock = time.monotonic  # tests replace it

# The shape of an existing "found" item of tech_stack["skills"] (see skillverify/tech_scanner.py _Findings.skills_output).
EVIDENCE_TYPE = "commit_history"


@dataclass
class GitEvidence:
    outcome: str
    reason: str
    repos_checked: list = field(default_factory=list)       # repos asked or confirmed from the existing data
    repos_with_commits: list = field(default_factory=list)  # repos that showed an own commit
    latest_commit_date: Optional[str] = None                # newest own commit date seen (no request is made for it)
    commits_in_window: Optional[int] = None                 # only for a free confirmation
    requests_used: int = 0
    pool_size: int = 0

    def to_dict(self) -> dict:
        """The additive record kept in the saved analysis (``meta.git_evidence``). Repo names are public; no login."""
        return {"outcome": self.outcome, "reason": self.reason, "pool_size": self.pool_size,
                "repos_checked": list(self.repos_checked), "repos_with_commits": list(self.repos_with_commits),
                "latest_commit_date": self.latest_commit_date, "commits_in_window": self.commits_in_window,
                "requests_used": self.requests_used}


def wanted(jd_result: Any) -> bool:
    """Is Git one of the job's skills (any tier)? Reads the parsed job description only."""
    skills = jd_result.get("skills") if isinstance(jd_result, dict) else None
    return isinstance(skills, list) and any(
        isinstance(s, dict) and isinstance(s.get("skill"), str) and s["skill"].strip() == GIT_SKILL for s in skills)


def _pool(github_result: dict, login: str) -> list[dict]:
    """The candidate's own, counted, non-fork repos (owner taken from the repo URL), newest first."""
    pool = []
    for record in github_result.get("repos") or []:
        if not isinstance(record, dict) or not record.get("counted") or record.get("is_fork") or "error" in record:
            continue
        match = _REPO_URL.fullmatch(str(record.get("url") or ""))
        name = record.get("name")
        if match is None or match.group(1).lower() != login.lower() or not isinstance(name, str) or match.group(2) != name:
            continue
        pool.append(record)
    pool.sort(key=lambda r: str(r.get("last_commit_date") or ""), reverse=True)
    return pool


def check_git_evidence(github_result: Any, *, fetch_commit_page: Callable[[str, str, str], list]) -> GitEvidence:
    """Run the check. ``fetch_commit_page(owner, repo, login)`` returns the newest commit objects (a list, possibly
    empty) of ``login`` in that repo and raises on any failure. Never raises."""
    try:
        return _check(github_result, fetch_commit_page)
    except Exception as exc:  # noqa: BLE001 - the analysis must finish exactly as before
        log.info("git evidence check failed: %s", type(exc).__name__)
        return GitEvidence(UNAVAILABLE, f"The check could not run ({type(exc).__name__}).")


def _check(github_result: Any, fetch: Callable[[str, str, str], list]) -> GitEvidence:
    login = github_result.get("username") if isinstance(github_result, dict) else None
    if not isinstance(login, str) or not login:
        return GitEvidence(UNAVAILABLE, "There is no GitHub account name.")
    pool = _pool(github_result, login)
    names = [r["name"] for r in pool]
    for record in pool:  # free confirmation: the existing data already shows the candidate's own commits
        if (record.get("last_commit_source") == "user_commits" and isinstance(record.get("commits_in_window"), int)
                and not isinstance(record.get("commits_in_window"), bool) and record["commits_in_window"] > 0):
            return GitEvidence(CONFIRMED, "Own commits are already in the scan data.", [record["name"]],
                               [record["name"]], record.get("last_commit_date"), record["commits_in_window"], 0,
                               len(pool))
    if not pool:
        return GitEvidence(NOT_FOUND, "The account has no non-fork repositories of its own.")
    started = _clock()
    result = GitEvidence(NOT_FOUND, "", [], [], None, None, 0, len(pool))
    for record in pool[:MAX_REPOS_CHECKED]:
        if _clock() - started > TIME_BUDGET_SECONDS:
            return _unavailable(result, "The check ran out of time.")
        result.requests_used += 1
        try:
            commits = fetch(login, record["name"], login)
        except Exception as exc:  # noqa: BLE001 - rate limit, network, 403/429, missing token...
            return _unavailable(result, f"A GitHub request failed ({type(exc).__name__}).")
        if not isinstance(commits, list):
            return _unavailable(result, "GitHub returned something unexpected.")
        result.repos_checked.append(record["name"])
        if commits:
            result.outcome, result.reason = CONFIRMED, "An own commit was found."
            result.repos_with_commits.append(record["name"])
            result.latest_commit_date = _date_of(commits[0])
            return result
    if len(pool) > MAX_REPOS_CHECKED:
        return _unavailable(result, f"Only {MAX_REPOS_CHECKED} of {len(pool)} repositories could be checked.")
    result.reason = "Every repository was checked and none has an own commit."
    return result


def _unavailable(result: GitEvidence, reason: str) -> GitEvidence:
    result.outcome, result.reason = UNAVAILABLE, reason
    return result


def _date_of(commit: Any) -> Optional[str]:
    try:
        value = commit["commit"]["author"]["date"]
    except (KeyError, TypeError):
        return None
    return value if isinstance(value, str) else None


# -- scoring --------------------------------------------------------------------------------------------------------
def with_git_item(github_result: dict, evidence: GitEvidence) -> dict:
    """A deep COPY of the GitHub evidence with a "found" Git item added to ``tech_stack["skills"]``, shaped like the
    scanner's own items, so ``compare_claimed_skills`` judges Git found (strong or medium: credit 1.0). The raw result
    (kept for storage and for the question writer) is never touched."""
    copied = copy.deepcopy(github_result)
    tech = copied.get("tech_stack")
    if not isinstance(tech, dict):
        tech = copied["tech_stack"] = {"status": "ok", "complete": False, "skills": []}
    skills = tech.setdefault("skills", [])
    skills.append({"skill": GIT_SKILL, "label": GIT_SKILL, "in_taxonomy": True, "category": "tools",
                   "evidence_types": [EVIDENCE_TYPE], "repos": list(evidence.repos_with_commits), "examples": [],
                   "confidence": "medium"})
    return copied


def validator_fetcher(validator: Any) -> Callable[[str, str, str], list]:
    """The real ``fetch_commit_page``: one request through the validator's own authenticated session (its token never
    leaves it). ``per_page=1`` and ``author=<login>``: only the candidate's own commits count. 409 is an empty repo."""
    def fetch(owner: str, repo: str, login: str) -> list:
        response = validator._get(f"/repos/{owner}/{repo}/commits", params={"author": login, "per_page": 1},
                                  allowed_statuses=(409,))
        if response.status_code == 409:
            return []
        return validator._json(response)
    return fetch
