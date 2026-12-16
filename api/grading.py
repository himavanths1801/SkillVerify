"""Grading of submitted assessments: the engine (one model call per question), the score arithmetic, the statuses.

The student sees nothing of this. The recruiter side reads it through ``AssessmentManager``; this module has no HTTP
and no storage. For each question the engine either takes a fixed shortcut (an empty answer, or the starter code
unchanged: a Fail with a fixed reason and no model call) or asks one model. If the question can run, the server first
runs the student's final code once through the runner and gives the model the real output (basis ``ran``); otherwise
the model reads the code and predicts the output (basis ``read``). A failed run caused by the student's code is still
real evidence; a run that failed because the sandbox is broken is not (it falls back to ``read``).

Score: Pass 1.0, Partial 0.5, Fail 0.0; must-have weight 3, nice-to-have 1; score = sum(weight x credit) / sum(weight)
x 100, from the effective verdict (the recruiter's override, else the model's). No pass/fail label for the candidate.
"""
import json
import logging
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional

from skillverify.jd.provider import LLMCallError, LLMConfigError
from skillverify_questions.groq_provider import GroqKeyRejected, GroqRateLimited, GroqTooLarge

from api import errors, grader_prompt, pipeline, runner as code_runner, sampledb
from api.grader_prompt import VERDICTS
from api.retry import is_temporary

log = logging.getLogger("skillverify.api")

PENDING, GRADED, FAILED = "pending", "graded", "failed"      # per question
SUBMITTED, GRADING, GRADED_ALL, INCOMPLETE = "submitted", "grading", "graded", "grading_incomplete"  # per attempt
QUEUED, RUNNING, DONE = "queued", "running", "done"          # the stored state of a grading run

CREDIT = {"pass": 1.0, "partial": 0.5, "fail": 0.0}
MUST_HAVE_WEIGHT, NICE_TO_HAVE_WEIGHT = 3, 1                  # the same 3:1 as the CV / GitHub score
WEIGHTS = {"must_have": MUST_HAVE_WEIGHT, "nice_to_have": NICE_TO_HAVE_WEIGHT}
DEFAULT_WEIGHT = NICE_TO_HAVE_WEIGHT                          # a question whose tier was not kept
MODEL_TRIES = 2                                               # one call, and one more when the answer is unusable
INFRA_EXIT_CODES = (125,)                                     # `docker run` itself failed: not the student's program
INFRA_STDERR = "could not be finished and was stopped"

REASON_EMPTY = "No answer was submitted."
REASON_STARTER = "The starter code was submitted unchanged."
FAILURES = {
    "limited": "Every grading model was busy or over its limit.",
    "not_configured": "No grading model is set up.",
    "unusable": "The grading model did not give a usable answer.",
    "unexpected": "Grading hit an unexpected problem.",
    "interrupted": "Grading was interrupted when the server restarted.",
}


MAX_HISTORY = 5   # earlier AI results kept per question when a regrade replaces them


def blank_grade() -> dict:
    return {"status": PENDING, "verdict": None, "reason": None, "basis": None, "provider": None, "model": None,
            "failure": None, "started": None, "finished": None,
            "override_verdict": None, "override_note": None, "override_at": None,
            "history": [], "regrading": False, "regrade_failed": False}


def regraded(old: Optional[dict], fields: dict) -> dict:
    """The fields to store when a question is graded AGAIN (``fields`` is what the engine returned).

    A good result replaces the AI grade and the one it replaces goes to the history (newest first, at most
    ``MAX_HISTORY``). A failed regrade never wipes a good grade: the earlier AI grade stays and is flagged. The override
    fields are never part of this."""
    old = {**blank_grade(), **(old or {})}
    if fields.get("status") == GRADED:
        history = list(old["history"])
        if old["status"] == GRADED and old["verdict"] in VERDICTS:
            before = {key: old[key] for key in ("verdict", "reason", "basis", "provider", "model", "finished")}
            history = [before] + history
        return {**fields, "history": history[:MAX_HISTORY], "regrading": False, "regrade_failed": False}
    if old["status"] == GRADED:
        return {"regrading": False, "regrade_failed": True}
    return {**fields, "regrading": False, "regrade_failed": False}


def weight_of(private: dict) -> int:
    """The weight of a question from its recruiter-only material (``tier``); a missing tier weighs 1."""
    return WEIGHTS.get(private.get("tier"), DEFAULT_WEIGHT)


def effective(grade: Optional[dict]) -> tuple[Optional[str], Optional[str]]:
    """(verdict, source): the recruiter's override when there is one, else the model's verdict, else (None, None)."""
    if grade is None:
        return None, None
    if grade.get("override_verdict") in VERDICTS:
        return grade["override_verdict"], "recruiter"
    if grade.get("status") == GRADED and grade.get("verdict") in VERDICTS:
        return grade["verdict"], "ai"
    return None, None


def _percent(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def breakdown(questions: list[dict], grades: dict, private: dict) -> dict:
    """The arithmetic, per question and in total. ``score`` is None until every question has an effective verdict
    (``complete`` false): a missing question is never counted as zero."""
    rows, earned, possible, complete = [], Decimal(0), Decimal(0), True
    for question in questions:
        weight = weight_of(private.get(question["id"], {}))
        verdict, source = effective(grades.get(question["id"]))
        credit = CREDIT.get(verdict) if verdict else None
        points = _number(Decimal(weight) * Decimal(str(credit))) if credit is not None else None
        rows.append({"question_id": question["id"], "number": question["number"], "weight": weight,
                     "verdict": verdict, "source": source, "credit": credit, "points": points})
        possible += weight
        if points is None:
            complete = False
        else:
            earned += Decimal(str(points))
    score = _percent(earned / possible * 100) if complete and possible else None
    return {"questions": rows, "total_points": _number(earned), "total_weight": int(possible), "score": score,
            "complete": complete and bool(rows)}


def _number(value: Decimal) -> float:
    return float(value)


def settled(grade: Optional[dict]) -> bool:
    """A question that needs no more grading: graded by the model, or decided by the recruiter."""
    return effective(grade)[0] is not None


def attempt_status(submitted: bool, state: Optional[str], questions: list[dict], grades: dict) -> Optional[str]:
    """What the recruiter's status page shows for an attempt: None before submitting, else submitted, grading, graded
    or grading_incomplete."""
    if not submitted:
        return None
    if state == RUNNING:
        return GRADING
    if state != DONE:
        return SUBMITTED  # not started or queued
    return GRADED_ALL if all(settled(grades.get(q["id"])) for q in questions) else INCOMPLETE


def runnable_question(question: dict) -> bool:
    """Can this question be run as it stands (a SQL question needs its sample database)?"""
    if question["language"] == "sql":
        return sampledb.usable(question.get("sample_database"))
    return code_runner.runnable(question["language"], question["starter_code"])


def same_code(code: str, starter: str) -> bool:
    return "".join(code.split()) == "".join(starter.split())


class _Failed(Exception):
    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


class Session:
    """The model of one grading run: one ``_RunProvider`` (with its own hand-over between models) shared by the
    questions of the run, built the first time a question needs a model."""

    def __init__(self, deps: pipeline.Dependencies) -> None:
        self._deps = deps
        self._provider: Any = None
        self._failure: Optional[_Failed] = None

    def ask(self, system: str, user: str) -> tuple[Any, str]:
        """(the model's answer, the chain entry that gave it). Raises ``_Failed`` when no model can answer right now,
        or ``LLMCallError`` when a model answered badly (the caller may try once more)."""
        from api import questions  # here: api.questions is only needed once a model is called
        if self._failure is not None:
            raise self._failure
        try:
            if self._provider is None:
                self._provider = questions._RunProvider(self._deps, lambda model, fallback: None,
                                                        chain=self._deps.grading_chain)
            answer = self._provider.generate_json(system, user)
        except errors.PipelineError as exc:
            raise self._stopped("not_configured" if exc.error.get("code") == errors.AI_NOT_CONFIGURED else "limited") from None
        except LLMConfigError:
            raise self._stopped("not_configured") from None
        except LLMCallError as exc:
            text = str(exc)
            if (isinstance(exc, (GroqRateLimited, GroqTooLarge)) or "HTTP 429" in text or is_temporary(text)):
                raise self._stopped("limited") from None  # every model was limited: the hand-over has nothing left
            if isinstance(exc, GroqKeyRejected):
                raise self._stopped("not_configured") from None
            raise
        return answer, str(self._provider.model)

    def _stopped(self, key: str) -> _Failed:
        """No model can answer. A missing setup is final for the run; limits may pass, so the next question tries again."""
        failure = _Failed(key)
        if key == "not_configured":
            self._failure = failure
        else:
            self._provider = None
        return failure


def _split(entry: str) -> tuple[str, str]:
    prefix = "groq:"
    return ("groq", entry[len(prefix):]) if entry.startswith(prefix) else ("gemini", entry)


class Grader:
    def __init__(self, deps: pipeline.Dependencies, runner: Any = None) -> None:
        self._deps = deps
        self._runner = runner if runner is not None else code_runner.NullRunner()

    def session(self) -> Session:
        return Session(self._deps)

    def grade(self, session: Session, question: dict, private: dict, code: str, now: Any) -> dict:
        """The fields of one question's grade after grading it (status graded or failed). Never raises."""
        done = {"started": now()}
        try:
            result = self._grade(session, question, private, code)
        except _Failed as failure:
            result = {"status": FAILED, "failure": FAILURES[failure.key]}
        except Exception as exc:  # noqa: BLE001 - one question's problem never stops the others
            log.info("grading a question failed: %s", type(exc).__name__)
            result = {"status": FAILED, "failure": FAILURES["unexpected"]}
        return {**done, **result, "finished": now()}

    def _grade(self, session: Session, question: dict, private: dict, code: str) -> dict:
        if not code.strip():
            return self._fixed(REASON_EMPTY)
        if same_code(code, question["starter_code"]):
            return self._fixed(REASON_STARTER)
        evidence = self._run(question, code)
        system = grader_prompt.SYSTEM_PROMPT
        user = grader_prompt.user_prompt(question, private, code, evidence)
        for _ in range(MODEL_TRIES):
            try:
                answer, entry = session.ask(system, user)
            except LLMCallError:
                continue  # an answer problem (not valid JSON ...): one more try
            read = grader_prompt.read_answer(answer)
            if read is None:
                continue
            provider, model = _split(entry)
            return {"status": GRADED, "failure": None, **read, "basis": "ran" if evidence is not None else "read",
                    "provider": provider, "model": model}
        raise _Failed("unusable")

    @staticmethod
    def _fixed(reason: str) -> dict:
        return {"status": GRADED, "failure": None, "verdict": "fail", "reason": reason, "basis": "read",
                "provider": None, "model": None}

    # -- the real run -------------------------------------------------------------------------------------------
    def _run(self, question: dict, code: str) -> Optional[dict]:
        """The real output of the student's code, or None when it cannot be run here (then the model reads it)."""
        language = question["language"]
        if not runnable_question(question):
            return None
        try:
            if not self._runner.availability().languages.get(language):
                return None
            if language == "sql":
                if not sampledb.has_sql(code):  # nothing to run: the student's own gap, which is real evidence
                    return {"status": "error", "stdout": "", "stderr": "There is no SQL to run.", "exit_code": None,
                            "phase": "run", "result_table": None}
                code = json.dumps({"setup": question["sample_database"]["setup_sql"], "query": code})
            result = self._runner.run(language, code)
        except Exception:  # noqa: BLE001 - a broken sandbox is not the student's problem
            return None
        if result.status in ("busy", "unavailable"):
            return None
        if result.status == "error" and (result.exit_code in INFRA_EXIT_CODES or (
                result.exit_code is None and result.phase != "compile" and INFRA_STDERR in (result.stderr or "")
                and not result.truncated)):
            return None
        return {"status": result.status, "stdout": result.stdout, "stderr": result.stderr, "exit_code": result.exit_code,
                "phase": result.phase, "result_table": result.result_table}
