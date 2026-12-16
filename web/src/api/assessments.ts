// The assessment and student-session API (docs/API.md, "Assessments and student sessions").
import { call } from "./client";
import type { ApiResult } from "./client";
import type { SampleTable } from "./types";

export type AssessmentCreated = {
  assessment_id: string;
  status: "not_started" | "in_progress" | "submitted";
  student_path: string;
  expires_at: string;
  time_limit_minutes: number;
  question_count: number;
  candidate_name: string | null;
  job_title: string | null;
};

/** What the recruiter's status page shows for a submitted attempt (`null`/absent before it is submitted). */
export type GradingStatus = "submitted" | "grading" | "graded" | "grading_incomplete";

export type AssessmentStatus = AssessmentCreated & {
  started_at: string | null;
  submitted_at: string | null;
  seconds_left: number | null;
  submitted_automatically: boolean;
  answers_with_code: number;
  /** Only the state of the grading. The grades, reasons and scores come from `.../grading` in a later screen. */
  grading_status?: GradingStatus | null;
};

export type StudentQuestion = {
  id: string;
  number: number;
  kind: "fix_code" | "write_code";
  language: string;
  text: string;
  starter_code: string;
  /** The student's latest saved code (the starter code until the first save). */
  code: string;
  can_run: boolean;
  /** SQL questions with a sample database: the tables to show (names, columns, up to 5 rows each). */
  sample_tables?: SampleTable[];
};

/** The rows of a SQL run. `columns` is null when no statement returned rows. */
export type ResultTable = { columns: string[] | null; rows: unknown[][]; rows_total: number; truncated: boolean; changes: number | null };

type Head = { first_name: string | null; job_title: string | null; question_count: number; time_limit_minutes: number };
export type StudentNotStarted = Head & { state: "not_started" };
export type StudentRunning = Head & { state: "in_progress"; seconds_left: number; questions: StudentQuestion[] };
export type StudentSubmitted = { state: "submitted" };
export type StudentView = StudentNotStarted | StudentRunning | StudentSubmitted;

/** What `POST .../run` answers (docs/API.md, "Code runner"). Nothing about a run is stored on the server. */
export type RunResponse =
  | { status: "ok" | "error" | "timeout"; stdout: string; stderr: string; exit_code: number | null; seconds: number; truncated: boolean; phase?: "compile" | "run"; result_table?: ResultTable | null }
  | { status: "busy" }
  | { status: "wait"; retry_after_seconds: number }
  | { status: "limit" }
  | { status: "unavailable"; reason?: "docker_not_running" | "image_missing" | "disabled" }
  | { status: "not_runnable" };

const JSON_HEADERS = { "Content-Type": "application/json" };
const enc = encodeURIComponent;

export type CreateBody = { time_limit_minutes: number; questions: { id: string; text?: string }[] };

export function createAssessment(analysisId: string, body: CreateBody): Promise<ApiResult<AssessmentCreated>> {
  return call(`/api/analyses/${enc(analysisId)}/assessments`, { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(body) });
}

export function getAssessment(id: string): Promise<ApiResult<AssessmentStatus>> {
  return call(`/api/assessments/${enc(id)}`);
}

/** Grade again: only the questions whose grading failed or never finished. `started` is false when nothing was started. */
export function gradeAgain(id: string): Promise<ApiResult<{ started: boolean; grading_status: GradingStatus | null }>> {
  return call(`/api/assessments/${enc(id)}/grading/retry`, { method: "POST" });
}

// ---- The recruiter's results (docs/API.md, "Grading"). Students never get any of this. -------------------------------

export type Verdict = "pass" | "partial" | "fail";
export type QuestionStatus = "pending" | "graded" | "failed";

export type EarlierGrade = { verdict: Verdict | null; reason: string | null; basis: "ran" | "read" | null; provider: string | null; model: string | null; finished_at: string | null };

export type GradedQuestion = {
  question_id: string;
  number: number;
  kind: "fix_code" | "write_code";
  language: string;
  text: string;
  /** The student's final code (the starter code when nothing was saved). */
  answer: string;
  skill: string | null;
  tier: "must_have" | "nice_to_have" | null;
  weight: number;
  status: QuestionStatus;
  verdict: Verdict | null;
  reason: string | null;
  basis: "ran" | "read" | null;
  provider: string | null;
  model: string | null;
  failure: string | null;
  finished_at: string | null;
  override_verdict: Verdict | null;
  override_note: string | null;
  override_at: string | null;
  effective_verdict: Verdict | null;
  effective_source: "ai" | "recruiter" | null;
  /** Earlier AI grades, newest first. */
  history: EarlierGrade[];
  regrading: boolean;
  regrade_failed: boolean;
};

export type ScoreRow = { question_id: string; number: number; weight: number; verdict: Verdict | null; source: "ai" | "recruiter" | null; credit: number | null; points: number | null };
export type ScoreBreakdown = { questions: ScoreRow[]; total_points: number; total_weight: number; score: number | null; complete: boolean };

export type GradingAttempt = {
  status: GradingStatus | null;
  submitted_at: string | null;
  grading_started_at: string | null;
  grading_finished_at: string | null;
  overall_note: string | null;
  questions: GradedQuestion[];
  score: ScoreBreakdown;
};

export type GradingView = {
  assessment_id: string;
  candidate_name: string | null;
  job_title: string | null;
  /** The recruiter's cut-off marker, 0 to 100; null until set. */
  cutoff: number | null;
  attempts: GradingAttempt[];
};

export function getGrading(id: string): Promise<ApiResult<GradingView>> {
  return call(`/api/assessments/${enc(id)}/grading`);
}

type Started = { started: boolean; grading_status: GradingStatus | null };

/** Grade one question again with the model (also one that is already graded). */
export function regradeQuestion(id: string, questionId: string): Promise<ApiResult<Started>> {
  return call(`/api/assessments/${enc(id)}/questions/${enc(questionId)}/regrade`, { method: "POST" });
}

/** Grade every question again. Overrides stay. */
export function regradeAll(id: string): Promise<ApiResult<Started>> {
  return call(`/api/assessments/${enc(id)}/grading/regrade`, { method: "POST" });
}

/** The recruiter's own verdict for a question; `verdict: null` removes it. Answers with the whole view. */
export function setOverride(id: string, questionId: string, verdict: Verdict | null, note?: string): Promise<ApiResult<GradingView>> {
  return call(`/api/assessments/${enc(id)}/questions/${enc(questionId)}/override`, {
    method: "PUT", headers: JSON_HEADERS, body: JSON.stringify(verdict === null ? { verdict } : { verdict, note }),
  });
}

export function setCutoff(id: string, cutoff: number | null): Promise<ApiResult<GradingView>> {
  return call(`/api/assessments/${enc(id)}/cutoff`, { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify({ cutoff }) });
}

export function setOverallNote(id: string, note: string | null): Promise<ApiResult<GradingView>> {
  return call(`/api/assessments/${enc(id)}/note`, { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify({ note }) });
}

export function getStudent(token: string): Promise<ApiResult<StudentView>> {
  return call(`/api/student/${enc(token)}`);
}

export function startStudent(token: string): Promise<ApiResult<StudentRunning>> {
  return call(`/api/student/${enc(token)}/start`, { method: "POST" });
}

/** `keepalive` lets the request finish while the page is being hidden or closed. */
export function saveAnswer(token: string, questionId: string, code: string, keepalive = false): Promise<ApiResult<{ saved_at: string; seconds_left: number }>> {
  return call(`/api/student/${enc(token)}/answers/${enc(questionId)}`, {
    method: "PUT", headers: JSON_HEADERS, body: JSON.stringify({ code }), keepalive,
  });
}

export function submitStudent(token: string): Promise<ApiResult<{ state: "submitted" }>> {
  return call(`/api/student/${enc(token)}/submit`, { method: "POST" });
}

export function runStudent(token: string, questionId: string, code: string): Promise<ApiResult<RunResponse>> {
  return call(`/api/student/${enc(token)}/run`, { method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ question_id: questionId, code }) });
}
