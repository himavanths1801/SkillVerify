"""Assessments and student sessions: a locked snapshot of the approved questions, a student link, one overall timer.

The recruiter creates an assessment from the approved questions of a finished question run. The server keeps only what
the student needs (number, kind, language, question text, starter code) and never the "why" material, the reference
notes, the failing example, the repo, the file path, the skill or the tier. The student token is the only credential of
the student routes. The server clock is the only clock: a run is past its deadline when ``now >= started + limit``;
saves are still accepted for ``GRACE_SECONDS`` more, and an assessment found past ``deadline + grace`` is submitted
automatically (``submitted_at`` = the deadline) by whichever request finds it, and once at start-up. No thread.

Everything is kept in memory and written through to the saved-results store when it is on, so the whole flow also works
without storage. Logs carry assessment ids, counts and states only: never a token, a name, a question or answer code.
"""
import copy
import json
import logging
import math
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from api import runner as code_runner, sampledb, settings

log = logging.getLogger("skillverify.api")

_clock = time.time  # seconds since 1970; tests replace it with a fake clock

GRACE_SECONDS = 10                 # a save is still accepted this long after the deadline
MAX_ANSWER_CHARS = 100_000
MIN_QUESTIONS, MAX_QUESTIONS = 3, 5
MINUTES_PER_QUESTION = 15
TIME_LIMIT_RANGE = (5, 300)
MAX_TEXT_CHARS = 5000              # an edited question text
NO_SQL = "There is no SQL to run."
SECONDS_PER_DAY = 24 * 60 * 60
_TOKEN = re.compile(r"[A-Za-z0-9_-]{20,64}")

LANGUAGE_BY_EXTENSION = {
    ".py": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".ts": "typescript",
    ".jsx": "jsx", ".tsx": "tsx", ".java": "java", ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp",
    ".hpp": "cpp", ".hh": "cpp", ".sql": "sql", ".html": "html", ".htm": "html", ".css": "css",
    ".scss": "css", ".sass": "css", ".less": "css",
}
LANGUAGES = ("python", "javascript", "typescript", "jsx", "tsx", "java", "c", "cpp", "sql", "html", "css", "other")

# The closed set of codes of these routes: (message, HTTP status).
MESSAGES = {
    "bad_request": "The request could not be understood.",
    "too_few_questions": f"Choose at least {MIN_QUESTIONS} questions.",
    "too_many_questions": f"Choose at most {MAX_QUESTIONS} questions.",
    "unknown_question": "One of the chosen questions does not exist in the saved questions.",
    "duplicate_question": "The same question was chosen twice.",
    "bad_question_text": f"A question text must be 1 to {MAX_TEXT_CHARS} characters.",
    "bad_time_limit": f"The time limit must be {TIME_LIMIT_RANGE[0]} to {TIME_LIMIT_RANGE[1]} minutes.",
    "assessment_exists": "An assessment was already created for this analysis.",
    "assessment_not_found": "That assessment was not found. It may have been removed.",
    "analysis_not_found": "That analysis was not found. It may have expired.",
    "analysis_not_ready": "The questions of this analysis are not ready yet.",
    "link_invalid": "This link is not valid.",
    "link_expired": "This link has expired.",
    "already_submitted": "This assessment was already submitted.",
    "not_started": "The assessment has not been started.",
    "time_is_up": "Time is up. The answers were submitted.",
    "answer_too_large": f"An answer can be at most {MAX_ANSWER_CHARS} characters.",
    "question_not_found": "That question is not part of this assessment.",
}


class AssessmentError(Exception):
    """A request problem: an HTTP status and an error object (a code of the closed set, a fixed message)."""

    def __init__(self, status: int, code: str, **extra: Any) -> None:
        super().__init__(code)
        self.status = status
        self.error = {"code": code, "message": MESSAGES[code], "retryable": False, **extra}


def iso(seconds: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds") if seconds is not None else None


def language_of(question: dict) -> str:
    """The language tag: ``sql`` for a SQL question, else from the extension of the question's file."""
    if question.get("language") == "sql":
        return "sql"
    path = (question.get("why") or {}).get("path") if isinstance(question.get("why"), dict) else None
    name = path.rsplit("/", 1)[-1] if isinstance(path, str) else ""
    return LANGUAGE_BY_EXTENSION.get(name[name.rfind("."):].lower() if "." in name else "", "other")


@dataclass
class Assessment:
    id: str
    analysis_id: str
    token: str
    created: float
    expires: float
    time_limit_minutes: int
    candidate_name: Optional[str]
    job_title: Optional[str]
    questions: list[dict]                       # the student-facing snapshot: id, number, kind, language, text, starter_code
    started: Optional[float] = None
    submitted: Optional[float] = None
    auto: bool = False
    last_activity: float = 0.0
    answers: dict[str, dict] = field(default_factory=dict)   # question id -> {"code", "saved"}

    @property
    def deadline(self) -> Optional[float]:
        return self.started + self.time_limit_minutes * 60 if self.started is not None else None

    @property
    def status(self) -> str:
        return "submitted" if self.submitted is not None else "in_progress" if self.started is not None else "not_started"

    def seconds_left(self, now: float) -> int:
        return max(0, math.ceil(self.deadline - now)) if self.deadline is not None else 0

    def with_code(self) -> int:
        """How many questions have saved code that is not empty and not just the starter code."""
        starters = {q["id"]: q["starter_code"] for q in self.questions}
        return sum(1 for qid, item in self.answers.items()
                   if item["code"].strip() and item["code"] != starters.get(qid))

    def record(self) -> dict:
        return {"id": self.id, "analysis_id": self.analysis_id, "token": self.token, "created": self.created,
                "expires": self.expires, "time_limit": self.time_limit_minutes, "candidate_name": self.candidate_name,
                "job_title": self.job_title, "questions": self.questions, "started": self.started,
                "submitted": self.submitted, "auto": self.auto, "last_activity": self.last_activity}

    @classmethod
    def from_record(cls, row: dict, answers: dict) -> "Assessment":
        return cls(row["id"], row["analysis_id"], row["token"], row["created"], row["expires"], row["time_limit"],
                   row["candidate_name"], row["job_title"], row["questions"], row["started"], row["submitted"],
                   bool(row["auto"]), row["last_activity"], answers)


class AssessmentManager:
    def __init__(self, jobs: Any, questions: Any, store: Any = None, runner: Any = None) -> None:
        self._jobs, self._questions, self._store = jobs, questions, store
        self._runner = runner if runner is not None else code_runner.NullRunner()
        self._runs: dict[str, tuple[float, int]] = {}  # assessment id -> (when the last run began, runs so far); memory only
        self._lock = threading.RLock()
        self._items: dict[str, Assessment] = {}

    # -- finding and keeping ------------------------------------------------------------------------------
    def _enabled(self) -> bool:
        return self._store is not None and self._store.enabled

    def _remember(self, item: Assessment) -> Assessment:
        return self._items.setdefault(item.id, item)

    def _find(self, by: str, value: str) -> Optional[Assessment]:
        attribute = {"id": "id", "token": "token", "analysis": "analysis_id"}[by]
        for item in self._items.values():
            if getattr(item, attribute) == value:
                return item
        if not self._enabled():
            return None
        row = self._store.load_assessment(by, value)
        if row is None:
            return None
        return self._remember(Assessment.from_record(row, self._store.load_answers(row["id"])))

    def _save(self, item: Assessment) -> None:
        if self._enabled():
            self._store.save_assessment(item.record())

    def _expire(self, item: Assessment) -> bool:
        """Submit an in-progress assessment that is past its deadline plus the grace. True when it did so now."""
        now = _clock()
        if item.started is None or item.submitted is not None or now < item.deadline + GRACE_SECONDS:  # type: ignore[operator]
            return False
        item.submitted, item.auto, item.last_activity = item.deadline, True, now
        self._save(item)
        log.info("assessment %s submitted automatically", item.id)
        return True

    def recover(self) -> int:
        """At start-up: submit every in-progress assessment that is already past its deadline. Returns how many."""
        if not self._enabled():
            return 0
        done = 0
        with self._lock:
            for assessment_id in self._store.in_progress_ids():
                item = self._find("id", assessment_id)
                done += bool(item is not None and self._expire(item))
        return done

    def purge(self, days: int) -> int:
        """Delete assessments (and their answers) with no activity for ``days``; one in progress is never deleted."""
        removed = self._store.purge_assessments(days) if self._enabled() else 0
        if removed:
            log.info("Old assessments removed: %d", removed)
        return removed

    # -- the recruiter: create and look -------------------------------------------------------------------
    def create(self, analysis_id: str, body: Any) -> dict:
        analysis = self._jobs.snapshot(analysis_id)
        if analysis is None:
            raise AssessmentError(404, "analysis_not_found")
        pool = self._questions.pool(analysis_id)
        if pool is None:
            raise AssessmentError(409, "analysis_not_ready")
        meta = analysis.get("meta") if isinstance(analysis.get("meta"), dict) else {}
        with self._lock:
            existing = self._find("analysis", analysis_id)
            if existing is not None:
                raise AssessmentError(409, "assessment_exists", assessment_id=existing.id)
            chosen = self._validate(body, {q["id"]: q for q in pool if isinstance(q, dict) and isinstance(q.get("id"), str)})
            limit = body.get("time_limit_minutes")
            limit = MINUTES_PER_QUESTION * len(chosen) if limit is None else limit
            now = _clock()
            snapshot = [{"id": q["id"], "number": number, "kind": q["kind"], "language": language_of(q),
                         "text": text if text is not None else q["question"], "starter_code": q.get("starter_code") or "",
                         **({"sample_database": copy.deepcopy(q["sample_database"])}  # copied: the issued link keeps working
                            if sampledb.usable(q.get("sample_database")) else {})}
                        for number, (q, text) in enumerate(chosen, start=1)]
            item = Assessment("as_" + secrets.token_hex(6), analysis_id, secrets.token_urlsafe(32), now,
                              now + settings.assessment_link_days() * SECONDS_PER_DAY, limit,
                              meta.get("candidate_name"), meta.get("job_title"), snapshot, last_activity=now)
            self._remember(item)
            self._save(item)
            log.info("assessment %s created questions=%d minutes=%d", item.id, len(snapshot), limit)
            return {**self._summary(item), "status": "not_started"}

    @staticmethod
    def _validate(body: Any, pool: dict[str, dict]) -> list[tuple[dict, Optional[str]]]:
        if not isinstance(body, dict) or not isinstance(body.get("questions"), list):
            raise AssessmentError(400, "bad_request")
        limit = body.get("time_limit_minutes")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int)
                                  or not TIME_LIMIT_RANGE[0] <= limit <= TIME_LIMIT_RANGE[1]):
            raise AssessmentError(400, "bad_time_limit")
        entries = body["questions"]
        if len(entries) < MIN_QUESTIONS:
            raise AssessmentError(400, "too_few_questions")
        if len(entries) > MAX_QUESTIONS:
            raise AssessmentError(400, "too_many_questions")
        chosen, seen = [], set()
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                raise AssessmentError(400, "bad_request")
            if entry["id"] in seen:
                raise AssessmentError(400, "duplicate_question")
            if entry["id"] not in pool:
                raise AssessmentError(400, "unknown_question")
            seen.add(entry["id"])
            text = entry.get("text")
            if text is not None and (not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS):
                raise AssessmentError(400, "bad_question_text")
            chosen.append((pool[entry["id"]], text.strip() if text is not None else None))
        return chosen

    @staticmethod
    def _summary(item: Assessment) -> dict:
        return {"assessment_id": item.id, "student_path": f"/student/{item.token}", "expires_at": iso(item.expires),
                "time_limit_minutes": item.time_limit_minutes, "question_count": len(item.questions),
                "candidate_name": item.candidate_name, "job_title": item.job_title}

    def status(self, assessment_id: str) -> dict:
        """The recruiter's view: the summary and the status block. Never question text or answer code."""
        with self._lock:
            item = self._find("id", assessment_id)
            if item is None:
                raise AssessmentError(404, "assessment_not_found")
            self._expire(item)
            now = _clock()
            return {**self._summary(item), "status": item.status, "started_at": iso(item.started),
                    "submitted_at": iso(item.submitted),
                    "seconds_left": item.seconds_left(now) if item.status == "in_progress" else None,
                    "submitted_automatically": item.auto, "answers_with_code": item.with_code()}

    # -- the student --------------------------------------------------------------------------------------
    def _student(self, token: str) -> tuple[Assessment, bool]:
        """The assessment of a token and whether it was just submitted for running out of time."""
        item = self._find("token", token) if isinstance(token, str) and _TOKEN.fullmatch(token) else None
        if item is None:
            raise AssessmentError(404, "link_invalid")
        return item, self._expire(item)

    def _open(self, item: Assessment, started_required: bool = True) -> None:
        """The state rules shared by every student route except the plain GET."""
        if item.submitted is not None:
            raise AssessmentError(409, "already_submitted")
        if item.started is None:
            if _clock() >= item.expires:
                raise AssessmentError(410, "link_expired")
            if started_required:
                raise AssessmentError(409, "not_started")

    def _head(self, item: Assessment) -> dict:
        first = item.candidate_name.split()[0] if item.candidate_name and item.candidate_name.split() else None
        return {"state": item.status, "first_name": first, "job_title": item.job_title,
                "question_count": len(item.questions), "time_limit_minutes": item.time_limit_minutes}

    @staticmethod
    def _runnable(question: dict) -> bool:
        """Can this question be run as it stands? A SQL question needs its sample database; the others a starter that
        the language's heuristic accepts (no Python rule is applied to SQL)."""
        if question["language"] == "sql":
            return sampledb.usable(question.get("sample_database"))
        return code_runner.runnable(question["language"], question["starter_code"])

    def _running(self, item: Assessment) -> dict:
        ready = self._runner.availability().languages
        questions = [{"id": q["id"], "number": q["number"], "kind": q["kind"], "language": q["language"],
                      "text": q["text"], "starter_code": q["starter_code"],
                      "code": item.answers.get(q["id"], {}).get("code", q["starter_code"]),
                      "can_run": bool(ready.get(q["language"])) and self._runnable(q),
                      # the tables only: the setup SQL never leaves the server
                      **({"sample_tables": q["sample_database"]["tables"]} if sampledb.usable(q.get("sample_database")) else {})}
                     for q in item.questions]
        return {**self._head(item), "state": "in_progress", "seconds_left": item.seconds_left(_clock()),
                "questions": questions}

    def get(self, token: str) -> dict:
        with self._lock:
            item, _ = self._student(token)
            if item.submitted is not None:
                return {"state": "submitted"}
            self._open(item, started_required=False)
            return self._running(item) if item.started is not None else self._head(item)

    def start(self, token: str) -> dict:
        with self._lock:
            item, _ = self._student(token)
            self._open(item, started_required=False)
            if item.started is None:  # a second call does not restart the timer
                item.started = item.last_activity = _clock()
                self._save(item)
                log.info("assessment %s started", item.id)
            return self._running(item)

    def save_answer(self, token: str, question_id: str, body: Any) -> dict:
        with self._lock:
            item, _ = self._student(token)
            if item.submitted is not None and item.auto:
                raise AssessmentError(409, "time_is_up")
            self._open(item)
            code = body.get("code") if isinstance(body, dict) else None
            if not isinstance(code, str):
                raise AssessmentError(400, "bad_request")
            if len(code) > MAX_ANSWER_CHARS:
                raise AssessmentError(413, "answer_too_large")
            if question_id not in {q["id"] for q in item.questions}:
                raise AssessmentError(404, "question_not_found")
            now = _clock()
            item.answers[question_id] = {"code": code, "saved": now}
            item.last_activity = now
            if self._enabled():
                self._store.save_answer(item.id, question_id, code, now)
            return {"saved_at": iso(now), "seconds_left": item.seconds_left(now)}

    def submit(self, token: str) -> dict:
        with self._lock:
            item, _ = self._student(token)
            self._open(item)
            item.submitted = item.last_activity = _clock()
            item.auto = False
            self._save(item)
            log.info("assessment %s submitted answers=%d", item.id, len(item.answers))
            return {"state": "submitted"}

    def run(self, token: str, body: Any) -> dict:
        """Run the student's current code once in the sandbox. Nothing about the run is stored (no code, no output):
        only the in-memory counters that pace it. The run itself happens outside the lock, so saves are never held up."""
        with self._lock:
            item, _ = self._student(token)
            if item.submitted is not None and item.auto:
                raise AssessmentError(409, "time_is_up")
            self._open(item)
            now = _clock()
            if now >= item.deadline:  # type: ignore[operator]  # a started assessment has a deadline
                raise AssessmentError(409, "time_is_up")
            question_id = body.get("question_id") if isinstance(body, dict) else None
            code = body.get("code") if isinstance(body, dict) else None
            if not isinstance(question_id, str) or not isinstance(code, str):
                raise AssessmentError(400, "bad_request")
            if len(code) > MAX_ANSWER_CHARS:
                raise AssessmentError(413, "answer_too_large")
            question = next((q for q in item.questions if q["id"] == question_id), None)
            if question is None:
                raise AssessmentError(404, "question_not_found")
            language = question["language"]
            if not self._runnable(question):
                return {"status": "not_runnable"}
            if language == "sql" and not sampledb.has_sql(code):  # nothing to run: no container, no run counted
                return {"status": "error", "stdout": "", "stderr": NO_SQL, "exit_code": None, "seconds": 0.0,
                        "truncated": False, "phase": "run", "result_table": None}
            ready = self._runner.availability()
            if not ready.languages.get(language):
                return {"status": "unavailable", "reason": ready.reason_for(language)}
            config = settings.sandbox(code_runner.IMAGES)
            last, count = self._runs.get(item.id, (0.0, 0))
            if count >= config["max_per_assessment"]:
                return {"status": "limit"}
            if count and now - last < config["min_gap_seconds"]:
                return {"status": "wait", "retry_after_seconds": max(1, math.ceil(config["min_gap_seconds"] - (now - last)))}
            before = self._runs.get(item.id)
            self._runs[item.id] = (now, count + 1)
        if language == "sql":  # the setup comes from the stored question, never from the browser
            code = json.dumps({"setup": question["sample_database"]["setup_sql"], "query": code})
        result = self._runner.run(language, code)
        if result.status in ("busy", "unavailable"):  # it never ran: it does not count
            with self._lock:
                if before is None:
                    self._runs.pop(item.id, None)
                else:
                    self._runs[item.id] = before
            if result.status == "busy":
                return {"status": "busy"}
            return {"status": "unavailable", "reason": result.reason}
        log.info("assessment %s ran %s status=%s seconds=%.1f", item.id, language, result.status, result.seconds)
        answer = {"status": result.status, "stdout": result.stdout, "stderr": result.stderr,
                  "exit_code": result.exit_code, "seconds": round(result.seconds, 1), "truncated": result.truncated,
                  "phase": result.phase}
        if language == "sql":
            answer["result_table"] = result.result_table
        return answer
