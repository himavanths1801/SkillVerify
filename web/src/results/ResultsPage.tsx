import { useEffect, useId, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { gradeAgain, regradeAll, regradeQuestion, setCutoff, setOverallNote, setOverride } from "../api/assessments";
import type { GradedQuestion, GradingAttempt, GradingView, Verdict } from "../api/assessments";
import type { ApiResult } from "../api/client";
import { isGrading, useGrading } from "../api/useGrading";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { Modal } from "../components/Modal";
import { kindLabel } from "../questions/format";
import { ScoreBar } from "../score/ScoreView";
import { DEFAULT_SUGGESTED_CUTOFF, formatPoints, formatScore, tierLabel } from "../score/format";
import { bannerText } from "../upload/errors";

/** The longest overall note the server keeps (docs/API.md). */
export const MAX_OVERALL_NOTE = 2000;
/** The longest note on one question's override. */
export const MAX_OVERRIDE_NOTE = 2000;
const LONG_QUESTION = 240;

export const VERDICT_LABEL: Record<Verdict, string> = { pass: "Pass", partial: "Partial", fail: "Fail" };
const VERDICTS: Verdict[] = ["pass", "partial", "fail"];

/** "Above cut-off" when the score reaches the cut-off (equal counts as above); never a word about the candidate. */
export const aboveCutoff = (score: number, cutoff: number): boolean => score >= cutoff;

/** A number from 0 to 100 from the typed text, or null when it is not one. */
export function parseCutoff(text: string): number | null {
  if (text.trim() === "") return null;
  const value = Number(text);
  return Number.isFinite(value) && value >= 0 && value <= 100 ? value : null;
}

function useSaved() {
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    if (!saved) return;
    const timer = setTimeout(() => setSaved(false), 2500);
    return () => clearTimeout(timer);
  }, [saved]);
  return [saved, setSaved] as const;
}

type Act = <T>(work: Promise<ApiResult<T>>) => Promise<ApiResult<T>>;

function Header({ view, attempt, busy, act, reload, apply }: {
  view: GradingView; attempt: GradingAttempt; busy: boolean; act: Act; reload: () => void; apply: (view: GradingView) => void;
}) {
  const { id = "" } = useParams();
  const inputId = useId();
  const { score } = attempt;
  const set = view.cutoff !== null;
  const cutoff = view.cutoff ?? DEFAULT_SUGGESTED_CUTOFF;
  const [text, setText] = useState(set ? String(view.cutoff) : "");
  const [bad, setBad] = useState(false);
  const [saved, setSaved] = useSaved();
  useEffect(() => setText(view.cutoff === null ? "" : String(view.cutoff)), [view.cutoff]);

  const graded = score.questions.filter((row) => row.verdict !== null).length;
  const failed = attempt.questions.some((q) => q.status === "failed" && q.effective_verdict === null);

  const save = async () => {
    const value = parseCutoff(text);
    if (text.trim() !== "" && value === null) { setBad(true); return; }
    setBad(false);
    if (value === view.cutoff) return;
    const answer = await act(setCutoff(id, value));
    if (answer.ok) { apply(answer.value); setSaved(true); }
  };

  return (
    <Card className="results-head">
      <div>
        <h1 className="t-heading" tabIndex={-1}>{view.candidate_name ?? "Results"}</h1>
        {view.job_title ? <p className="t-body results-quiet">{view.job_title}</p> : null}
      </div>
      {score.complete && score.score !== null ? (
        <div className="results-score">
          <p className="results-score__value" aria-label={`Score ${formatScore(score.score)} out of 100`}>{formatScore(score.score)}%</p>
          <p className="t-caption results-quiet">{formatPoints(score.total_points)} of {formatPoints(score.total_weight)} weighted points</p>
          <p className="results-indicator t-body" role="status">{aboveCutoff(score.score, cutoff) ? "Above cut-off" : "Below cut-off"}</p>
        </div>
      ) : (
        <div className="results-score">
          <p className="results-score__pending">Score pending</p>
          <p className="t-caption results-quiet" role="status">{graded} of {score.questions.length} questions graded</p>
          {failed ? <Button variant="secondary" disabled={busy} onClick={() => void act(gradeAgain(id)).then(reload)}>Grade again</Button> : null}
        </div>
      )}
      <ScoreBar value={score.complete ? score.score : null} cutoff={cutoff} label={set ? "Cut-off" : "Suggested cut-off"} />
      <div className="results-cutoff">
        <div className="sv-field">
          <label className="sv-field__label" htmlFor={inputId}>Cut-off (0 to 100)</label>
          <input id={inputId} className="sv-input results-cutoff__input" inputMode="decimal" value={text} placeholder={String(DEFAULT_SUGGESTED_CUTOFF)}
                 aria-invalid={bad} aria-describedby={`${inputId}-note`}
                 onChange={(event) => { setText(event.target.value); setBad(false); setSaved(false); }}
                 onBlur={() => void save()} onKeyDown={(event) => { if (event.key === "Enter") void save(); }} />
        </div>
        <p id={`${inputId}-note`} className={`t-caption ${bad ? "results-error" : "results-quiet"}`} role="status">
          {bad ? "Enter a number from 0 to 100." : saved ? "Saved" : set ? "Only a marker: it changes no grade." : `Suggested cut-off ${DEFAULT_SUGGESTED_CUTOFF}. Only a marker: it changes no grade.`}
        </p>
      </div>
    </Card>
  );
}

function Chip({ question }: { question: GradedQuestion }) {
  if (question.effective_verdict) {
    return <span className={`results-chip results-chip--${question.effective_verdict} t-caption`}>{VERDICT_LABEL[question.effective_verdict]}</span>;
  }
  return <span className="results-chip results-chip--none t-caption">{question.status === "failed" ? "Failed" : "Pending"}</span>;
}

function QuestionCardView({ question, busy, act, apply, reload }: {
  question: GradedQuestion; busy: boolean; act: Act; apply: (view: GradingView) => void; reload: () => void;
}) {
  const { id = "" } = useParams();
  const uid = useId();
  const [open, setOpen] = useState(false);
  const [longText, setLongText] = useState(false);
  const [draft, setDraft] = useState<Verdict | null>(question.override_verdict ?? question.effective_verdict);
  const [note, setNote] = useState(question.override_note ?? "");
  const [saved, setSaved] = useSaved();
  useEffect(() => {
    setDraft(question.override_verdict ?? question.effective_verdict);
    setNote(question.override_note ?? "");
  }, [question.override_verdict, question.override_note, question.effective_verdict]);

  const overridden = question.override_verdict !== null;
  const long = question.text.length > LONG_QUESTION;
  const earlier = question.history[0];
  const working = question.regrading;
  const aiLine = question.verdict ? `AI graded: ${VERDICT_LABEL[question.verdict]}` : null;

  const saveOverride = async () => {
    if (draft === null) return;
    const answer = await act(setOverride(id, question.question_id, draft, note.trim() === "" ? undefined : note));
    if (answer.ok) { apply(answer.value); setSaved(true); }
  };
  const clearOverride = async () => {
    const answer = await act(setOverride(id, question.question_id, null));
    if (answer.ok) apply(answer.value);
  };

  return (
    <Card className="results-card" aria-label={`Question ${question.number}`}>
      <div className="results-card__head">
        <h2 className="t-title">Question {question.number}</h2>
        <span className="kind-pill t-caption">{kindLabel(question.kind)}</span>
        {question.skill ? <span className="t-caption results-quiet">{question.skill}</span> : null}
        {question.tier ? <span className="pill t-label">{tierLabel(question.tier)}</span> : null}
      </div>
      <p className={`t-body results-text${long && !longText ? " results-text--clamped" : ""}`}>{question.text}</p>
      {long ? (
        <button type="button" className="text-btn text-btn--link" aria-expanded={longText} onClick={() => setLongText(!longText)}>
          {longText ? "Show less" : "Show the full question"}
        </button>
      ) : null}

      <div className="results-verdict">
        <div className="results-verdict__main">
          <Chip question={question} />
          {overridden ? <span className="t-caption results-quiet">Set by you</span> : null}
          {working ? <span className="t-caption results-working" role="status">Grading…</span> : null}
        </div>
        {overridden && aiLine ? <p className="t-body results-ai">{aiLine}</p> : null}
        {question.status === "graded" ? (
          <>
            <p className="t-body">{question.reason}</p>
            <p className="t-caption results-quiet">
              {question.basis === "ran" ? "Ran" : "Reviewed by reading"}{question.model ? ` · ${question.model}` : ""}
            </p>
          </>
        ) : null}
        {question.status !== "graded" && !working ? (
          <p className="t-body results-quiet">{question.status === "failed" ? `Not graded. ${question.failure ?? ""}` : "Not graded yet."}</p>
        ) : null}
        {question.regrade_failed ? <p className="t-caption results-error" role="status">Regrade failed; the earlier AI grade is kept.</p> : null}
        {earlier && earlier.verdict ? (
          <p className="t-caption results-quiet">Earlier AI grade: {VERDICT_LABEL[earlier.verdict]}{earlier.reason ? `, ${earlier.reason}` : ""}</p>
        ) : null}
        {overridden && question.override_note ? <p className="t-body">Your note: {question.override_note}</p> : null}
      </div>

      <fieldset className="results-override">
        <legend className="t-label">Your verdict for question {question.number}</legend>
        <div className="results-override__choices">
          {VERDICTS.map((verdict) => (
            <label key={verdict} className="results-choice t-body">
              <input type="radio" name={`${uid}-verdict`} checked={draft === verdict} onChange={() => { setDraft(verdict); setSaved(false); }} />
              {VERDICT_LABEL[verdict]}
            </label>
          ))}
        </div>
        <div className="sv-field">
          <label className="sv-field__label" htmlFor={`${uid}-note`}>Your note on question {question.number}</label>
          <textarea id={`${uid}-note`} className="sv-input results-note" rows={2} maxLength={MAX_OVERRIDE_NOTE} value={note}
                    onChange={(event) => { setNote(event.target.value); setSaved(false); }} />
        </div>
        <div className="results-actions">
          <Button variant="secondary" disabled={draft === null || busy} onClick={() => void saveOverride()}>Save verdict</Button>
          {overridden ? <Button variant="secondary" disabled={busy} onClick={() => void clearOverride()}>Clear override</Button> : null}
          <Button variant="secondary" disabled={busy} aria-label={`Grade question ${question.number} again`}
                  onClick={() => void act(regradeQuestion(id, question.question_id)).then(reload)}>Grade again</Button>
          <span className="t-caption results-quiet" role="status">{saved ? "Saved" : ""}</span>
        </div>
      </fieldset>

      <div>
        <button type="button" className="text-btn text-btn--link" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Hide student's answer" : "Show student's answer"}
        </button>
        {open ? <pre className="results-code t-code" aria-label={`Student's answer to question ${question.number}`}>{question.answer}</pre> : null}
      </div>
    </Card>
  );
}

function Bottom({ attempt, busy, act, apply, reload }: {
  attempt: GradingAttempt; busy: boolean; act: Act; apply: (view: GradingView) => void; reload: () => void;
}) {
  const { id = "" } = useParams();
  const noteId = useId();
  const [text, setText] = useState(attempt.overall_note ?? "");
  const [saved, setSaved] = useSaved();
  const [failed, setFailed] = useState(false);
  const [confirm, setConfirm] = useState(false);
  useEffect(() => setText(attempt.overall_note ?? ""), [attempt.overall_note]);

  const save = async () => {
    if (text.trim() === (attempt.overall_note ?? "")) return;
    const answer = await act(setOverallNote(id, text.trim() === "" ? null : text));
    setFailed(!answer.ok);
    if (answer.ok) { apply(answer.value); setSaved(true); }
  };

  return (
    <Card className="results-bottom">
      <div className="sv-field">
        <label className="sv-field__label" htmlFor={noteId}>Overall note</label>
        <textarea id={noteId} className="sv-input results-note" rows={4} maxLength={MAX_OVERALL_NOTE} value={text}
                  onChange={(event) => { setText(event.target.value); setSaved(false); }} onBlur={() => void save()} />
      </div>
      <div className="results-actions">
        <Button variant="secondary" onClick={() => void save()}>Save note</Button>
        <span className={`t-caption ${failed ? "results-error" : "results-quiet"}`} role="status">
          {failed ? "The note could not be saved. Try again." : saved ? "Saved" : ""}
        </span>
      </div>
      <div className="results-regrade">
        <Button variant="secondary" disabled={busy} onClick={() => setConfirm(true)}>Grade all questions again</Button>
      </div>
      {confirm ? (
        <Modal title="Grade every question again?" onClose={() => setConfirm(false)}>
          <p className="t-body">This regrades every question and uses AI calls. Continue?</p>
          <div className="results-actions">
            <Button variant="secondary" onClick={() => setConfirm(false)}>Cancel</Button>
            <Button onClick={() => { setConfirm(false); void act(regradeAll(id)).then(reload); }}>Regrade all</Button>
          </div>
        </Modal>
      ) : null}
    </Card>
  );
}

/** `/recruiter/assessment/:id/results`: the AI grading of one submitted assessment, with the recruiter's controls. */
export function ResultsPage() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const { view, error, reload, apply } = useGrading(id);
  const [problem, setProblem] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  const act: Act = async (work) => {
    setSending(true);
    const answer = await work;
    setSending(false);
    setProblem(answer.ok ? null : bannerText(answer.error).title);
    return answer;
  };

  if (error && !view) {
    const text = error.code === "assessment_not_found"
      ? { title: "That assessment was not found.", message: "It may have been removed.", retry: false }
      : bannerText(error);
    return (
      <div className="results">
        <Banner title={text.title} message={text.message} onRetry={text.retry ? () => navigate(0) : undefined} />
        <Link to={`/recruiter/assessment/${id}`}>Back to status</Link>
      </div>
    );
  }
  if (!view) return <div className="results" role="status" aria-busy="true"><span className="spinner" aria-hidden="true" /></div>;

  const attempt = view.attempts[0];
  const back = <Link className="results-back" to={`/recruiter/assessment/${id}`}>Back to status</Link>;
  if (!attempt || attempt.status === null) {
    return (
      <div className="results">
        <Card><h1 className="t-heading" tabIndex={-1}>Results</h1><p className="t-body">The student has not submitted yet. Results appear here once they do.</p></Card>
        {back}
      </div>
    );
  }
  const busy = isGrading(attempt) || sending;

  return (
    <div className="results">
      <Header view={view} attempt={attempt} busy={busy} act={act} reload={reload} apply={apply} />
      {problem ? <Banner title={problem} /> : null}
      {isGrading(attempt) ? <p className="t-body results-working" role="status">Grading… This page updates by itself.</p> : null}
      {attempt.questions.map((question) => (
        <QuestionCardView key={question.question_id} question={question} busy={busy} act={act} apply={apply} reload={reload} />
      ))}
      <Bottom attempt={attempt} busy={busy} act={act} apply={apply} reload={reload} />
      {back}
    </div>
  );
}

