"""Shared helpers for the assessment and student tests (no tests here). A saved question run with unique marker strings
in every field the student must never see, a fake wall clock for the assessment timer, and a rig with a data folder."""
import json

from test_api_questions import clock, scan, shop_files, validation  # noqa: F401
from test_api_saved import FakeDisk, build, folder  # noqa: F401 (folder is a fixture)
from test_api_support import make_env  # noqa: F401 (make_env is a fixture)

from api import assessments

BASE = 1_800_000_000.0

# Marker strings that must never reach a student response (every one is unique).
DENY = {"repo": "REPO-MARK-7a1", "skill": "SKILL-MARK-7a2", "tier": "TIER-MARK-7a3", "reason": "REASON-MARK-7a4",
        "symbol": "SYMBOL-MARK-7a5", "notes": "NOTES-MARK-7a6", "example_in": "EXIN-MARK-7a7",
        "example_out": "EXOUT-MARK-7a8", "example_bad": "EXBAD-MARK-7a9", "reasonless": "TOP-MARK-7b0"}
PATHS = ["libs/dates.py", "web/app.js", "ui/Chat.jsx", "ui/Panel.tsx", "sql/report.sql", "pages/index.html",
         "styles/site.css", "src/Main.java", "notebooks/explore.ipynb", "src/mod.ts"]


class FakeTime:
    """The assessment clock (seconds since 1970): tests move it by hand."""

    def __init__(self, now=BASE):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def question(number, path=None, kind=None, language="python", tier=None, **extra):
    kind = kind or ("fix_code" if number % 2 else "write_code")
    base = {"id": f"q_{number:04d}", "kind": kind, "question": f"Question text number {number}.", "language": language,
            "starter_code": f"# starter {number}\nx = {number}", "reference_notes": DENY["notes"],
            "why": {"repo": DENY["repo"], "path": path or PATHS[(number - 1) % len(PATHS)], "skill": DENY["skill"],
                    "tier": tier or DENY["tier"], "claimed": True, "top_ranked": True, "reason": DENY["reason"],
                    "symbols": [DENY["symbol"]]}}
    if kind == "fix_code":
        base["failing_example"] = {"input": DENY["example_in"], "expected": DENY["example_out"],
                                   "actual": DENY["example_bad"]}
    base.update(extra)
    return base


def saved_run(count=5, replacements=1, tiers=None, custom=None):
    """(result, replacement entries): ``count`` questions in the run and ``replacements`` saved beside it. ``tiers``
    maps a question number to its tier and ``custom`` to extra arguments of ``question``."""
    items = [question(n, tier=(tiers or {}).get(n), **(custom or {}).get(n, {})) for n in range(1, count + 1)]
    result = {"schema_version": 1, "status": "ok", "message": None, "generated_at": "2026-11-27T10:00:00+00:00",
              "limits": {"min": 3, "max": 5}, "questions": items, "skipped_skills": [], "dropped": [],
              "counts": {"questions": count, "dropped": 0, "normalised": 0, "starter_built": 0, "starter_empty": 0,
                         "hints_stripped": 0}}
    extra = [{"after": None, "question": question(100 + n)} for n in range(replacements)]
    return result, extra


class Rig:
    """A world with a finished analysis whose saved question run is the crafted one above (no model is called)."""

    def __init__(self, make_env, clock, folder, monkeypatch, count=5, replacements=1, disk=None, runner=None,
                 tiers=None, custom=None, **env_kwargs):
        self.make_env, self.clock, self.folder, self.disk, self.runner = make_env, clock, folder, disk, runner
        self.env_kwargs = env_kwargs
        self.time = FakeTime()
        monkeypatch.setattr(assessments, "_clock", self.time)
        self.world = build(make_env, clock, folder, disk=disk, runner=runner, **env_kwargs)
        self.job_id = self.world.analysis()
        result, extra = saved_run(count, replacements, tiers, custom)
        self.result, self.replacements = result, extra
        self.world.store.save_run(self.job_id, "ok", result, {"model": "model-a", "models_used": {}, "fallbacks": 0},
                                  None, replacements=extra)
        self.attach(self.world)

    def attach(self, world):
        self.world, self.client = world, world.client
        self.manager = world.env.app.state.assessments

    def restart(self):
        """A new server process on the same data folder."""
        self.attach(build(self.make_env, self.clock, self.folder, disk=self.disk, runner=self.runner, **self.env_kwargs))
        return self

    # -- requests -----------------------------------------------------------------------------------------
    def create(self, ids=None, minutes=None, texts=None, job_id=None, body=None):
        ids = ids if ids is not None else [f"q_{n:04d}" for n in (1, 2, 3, 4)]
        entries = [{"id": i, **({"text": texts[i]} if texts and i in texts else {})} for i in ids]
        payload = body if body is not None else {"questions": entries,
                                                 **({"time_limit_minutes": minutes} if minutes is not None else {})}
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return self.client.request("POST", f"/api/analyses/{job_id or self.job_id}/assessments", raw_body=raw,
                                   content_type="application/json")

    def made(self, **kwargs):
        response = self.create(**kwargs)
        assert response.status == 201, response.text
        self.assessment = response.json()
        self.token = self.assessment["student_path"].rsplit("/", 1)[1]
        return self.assessment

    def status(self, assessment_id=None):
        return self.client.request("GET", f"/api/assessments/{assessment_id or self.assessment['assessment_id']}")

    def student(self, method, suffix="", token=None, body=None):
        raw = json.dumps(body).encode() if body is not None and not isinstance(body, bytes) else body
        return self.client.request(method, f"/api/student/{token or self.token}{suffix}", raw_body=raw,
                                   content_type="application/json" if raw is not None else None)

    def save(self, number, code, token=None):
        return self.student("PUT", f"/answers/q_{number:04d}", token=token, body={"code": code})
