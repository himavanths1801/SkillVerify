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

export type AssessmentStatus = AssessmentCreated & {
  started_at: string | null;
  submitted_at: string | null;
  seconds_left: number | null;
  submitted_automatically: boolean;
  answers_with_code: number;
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
