import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { gradeAgain } from "../api/assessments";
import type { AssessmentStatus, GradingStatus } from "../api/assessments";
import { useAssessment } from "../api/useAssessment";
import { STEPS } from "../app/steps";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { bannerText } from "../upload/errors";
import { plural } from "./format";
import { analysisOf } from "./storage";

const DAY_MS = 24 * 60 * 60 * 1000;

/** "10:42" in the viewer's local time. */
export function localTime(iso: string | null): string {
  if (!iso) return "";
  return new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(iso));
}

/** How many days the link works, from its expiry (7 right after creation). */
export function linkDays(expiresAt: string, now = Date.now()): number {
  return Math.max(1, Math.round((new Date(expiresAt).getTime() - now) / DAY_MS));
}

const PILL: Record<AssessmentStatus["status"], string> = { not_started: "Not started", in_progress: "In progress", submitted: "Submitted" };
/** The chip of a submitted attempt while its answers are graded. No grade, score or verdict appears on this page. */
const GRADING_PILL: Record<GradingStatus, string> = {
  submitted: "Submitted", grading: "Grading", graded: "Graded", grading_incomplete: "Grading incomplete",
};

export function pillOf(status: AssessmentStatus): { key: string; text: string } {
  if (status.status === "submitted" && status.grading_status) return { key: status.grading_status, text: GRADING_PILL[status.grading_status] };
  return { key: status.status, text: PILL[status.status] };
}

export function statusLine(status: AssessmentStatus): string {
  if (status.status === "not_started") return "Waiting for the student to open the link.";
  if (status.status === "in_progress") {
    const minutes = Math.max(1, Math.ceil((status.seconds_left ?? 0) / 60));
    return `Started at ${localTime(status.started_at)}. About ${plural(minutes, "minute", "minutes")} left.`;
  }
  return `Submitted at ${localTime(status.submitted_at)}.`;
}

function LinkCard({ status }: { status: AssessmentStatus }) {
  const url = `${window.location.origin}${status.student_path}`;
  const input = useRef<HTMLInputElement>(null);
  const [note, setNote] = useState<"copied" | "manual" | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);

  const copy = async () => {
    clearTimeout(timer.current);
    try {
      await navigator.clipboard.writeText(url);
      setNote("copied");
      timer.current = setTimeout(() => setNote(null), 2000);
    } catch {
      input.current?.focus();
      input.current?.select();
      setNote("manual");
    }
  };

  return (
    <Card className="assess-link">
      <h2 className="t-title">Student link</h2>
      <div className="assess-link__row">
        <input ref={input} className="sv-input assess-link__field t-code" readOnly value={url} aria-label="Student link"
               onFocus={(event) => event.currentTarget.select()} />
        <Button variant="secondary" onClick={() => void copy()}>{note === "copied" ? "Copied" : "Copy link"}</Button>
      </div>
      <p className="t-caption assess-quiet" role="status">
        {note === "manual" ? "Press Ctrl+C to copy." : `The link works for ${plural(linkDays(status.expires_at), "day", "days")} and opens one session.`}
      </p>
    </Card>
  );
}

/**
 * `/recruiter/assessment/:id`: right after creation "Assessment created" with the student link; on later visits (and once the
 * student has opened it) "Assessment status", polled every 20 seconds while the tab is visible. No scores, no verdicts.
 */
export function AssessmentPage() {
  const { id = "" } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const { status, error, reload } = useAssessment(id);
  const [again, setAgain] = useState(false);
  const justCreated = (location.state as { created?: boolean } | null)?.created === true;

  if (error && !status) {
    const text = error.code === "assessment_not_found"
      ? { title: "That assessment was not found.", message: "It may have been removed.", retry: false }
      : bannerText(error);
    return (
      <div className="assess">
        <Banner title={text.title} message={text.message} onRetry={text.retry ? () => navigate(0) : undefined} />
        <div><Link to={STEPS[0].path}>Go to Upload</Link></div>
      </div>
    );
  }
  if (!status) {
    return <div className="assess" role="status" aria-busy="true"><span className="spinner" aria-hidden="true" /></div>;
  }

  const created = justCreated && status.status === "not_started";
  const pill = pillOf(status);
  const gradeOnce = async () => {
    setAgain(true);
    await gradeAgain(id);
    setAgain(false);
    reload();
  };
  const analysis = analysisOf(id);
  const back = () => (analysis ? navigate(`/recruiter/questions/${analysis}`) : navigate(-1));
  const rows: [string, string][] = [
    ["Candidate", status.candidate_name ?? ""], ["Job", status.job_title ?? ""],
    ["Questions", String(status.question_count)], ["Time limit", `${status.time_limit_minutes} minutes`],
  ];

  return (
    <div className="assess">
      <Card className="assess-head">
        <div className="assess-head__top">
          <h1 className="t-heading" tabIndex={-1}>{created ? "Assessment created" : "Assessment status"}</h1>
          {!created ? <span className={`assess-pill assess-pill--${pill.key} t-caption`}>{pill.text}</span> : null}
        </div>
        <dl className="assess-rows t-body">
          {rows.map(([label, value]) => (
            <div key={label} className="assess-row"><dt>{label}</dt><dd>{value}</dd></div>
          ))}
        </dl>
      </Card>

      {!created ? (
        <Card className="assess-state">
          <p className="t-title assess-state__line" role="status">{statusLine(status)}</p>
          {status.status === "submitted" && status.submitted_automatically ? (
            <p className="t-body">The time ran out, so it was submitted automatically.</p>
          ) : null}
          {status.grading_status === "grading" || status.grading_status === "submitted" ? (
            <p className="t-body">The answers are being graded. This page updates by itself.</p>
          ) : null}
          {status.grading_status === "grading_incomplete" ? (
            <div className="assess-state__again">
              <p className="t-body">Some answers could not be graded.</p>
              <Button variant="secondary" disabled={again} onClick={() => void gradeOnce()}>Grade again</Button>
            </div>
          ) : null}
          {status.grading_status === "graded" || status.grading_status === "grading_incomplete" ? (
            <div><Link className="sv-btn sv-btn--secondary" to={`/recruiter/assessment/${id}/results`}>View results</Link></div>
          ) : (
            <p className="assess-state__later t-body">Results appear here in a later step.</p>
          )}
        </Card>
      ) : null}

      {status.status !== "submitted" ? <LinkCard status={status} /> : null}

      <div className="assess-actions">
        <a className="sv-btn sv-btn--secondary" href={`${window.location.origin}${status.student_path}`} target="_blank" rel="noopener noreferrer">Open student view</a>
        <button type="button" className="text-btn text-btn--link" onClick={back}>Back to review</button>
      </div>
    </div>
  );
}
