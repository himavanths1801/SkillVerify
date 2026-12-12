import { useId, useRef, useState } from "react";
import { createAssessment } from "../api/assessments";
import { Button } from "../components/Button";
import { Modal } from "../components/Modal";
import { bannerText } from "../upload/errors";
import { normalise, plural } from "./format";
import type { ReviewItem } from "./storage";

export const MIN_MINUTES = 5;
export const MAX_MINUTES = 300;
export const MINUTES_PER_QUESTION = 15;
export const TIME_ERROR = `Choose a whole number of minutes from ${MIN_MINUTES} to ${MAX_MINUTES}.`;

/** The time limit as a whole number of minutes in range, or null. */
export function parseMinutes(text: string): number | null {
  if (!/^\d{1,3}$/.test(text.trim())) return null;
  const minutes = Number(text.trim());
  return minutes >= MIN_MINUTES && minutes <= MAX_MINUTES ? minutes : null;
}

type Props = {
  analysisId: string;
  name: string;
  jobTitle: string;
  items: ReviewItem[];
  onClose: () => void;
  /** Called with the new (or already existing) assessment's id and whether it was just created. */
  onDone: (assessmentId: string, created: boolean) => void;
};

/** "Create assessment": the time limit, then the approved ids (and any edited text) go to the server. */
export function CreateAssessmentDialog({ analysisId, name, jobTitle, items, onClose, onDone }: Props) {
  const [minutes, setMinutes] = useState(String(MINUTES_PER_QUESTION * items.length));
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const hintId = useId();
  const errorId = useId();
  const valid = parseMinutes(minutes);

  const step = (delta: number) => {
    const current = parseMinutes(minutes) ?? MINUTES_PER_QUESTION * items.length;
    setMinutes(String(Math.min(MAX_MINUTES, Math.max(MIN_MINUTES, current + delta))));
  };

  const create = async () => {
    if (valid === null || busy) return;
    setBusy(true);
    setProblem(null);
    const answer = await createAssessment(analysisId, {
      time_limit_minutes: valid,
      questions: items.map((item) => ({
        id: item.question.id,
        ...(normalise(item.text) !== normalise(item.question.question) ? { text: item.text } : {}),
      })),
    });
    if (answer.ok) {
      onDone(answer.value.assessment_id, true);
      return;
    }
    if (answer.error.code === "assessment_exists" && answer.error.assessment_id) {
      onDone(answer.error.assessment_id, false);
      return;
    }
    setBusy(false);
    setProblem(answer.error.message || bannerText(answer.error).title);
  };

  return (
    <Modal title="Create assessment" onClose={onClose} panelClass="theme-student modal-panel--small" initialFocus={inputRef} busy={busy}>
      <p className="t-body student-dialog__line">{name}, {jobTitle}, {plural(items.length, "question", "questions")}</p>
      <div className="sv-field">
        <label className="sv-field__label" htmlFor="time-limit">Time limit (minutes)</label>
        <div className="stepper">
          <Button variant="secondary" aria-label="Decrease time limit" disabled={busy} onClick={() => step(-5)}>−</Button>
          <input
            id="time-limit"
            ref={inputRef}
            className={`sv-input stepper__input${valid === null ? " sv-input--error" : ""}`}
            type="number"
            inputMode="numeric"
            min={MIN_MINUTES}
            max={MAX_MINUTES}
            value={minutes}
            disabled={busy}
            aria-invalid={valid === null}
            aria-describedby={valid === null ? `${hintId} ${errorId}` : hintId}
            onChange={(event) => setMinutes(event.target.value)}
          />
          <Button variant="secondary" aria-label="Increase time limit" disabled={busy} onClick={() => step(5)}>+</Button>
        </div>
        <p id={hintId} className="sv-field__helper">15 minutes per question. The timer starts when the student presses Start.</p>
        {valid === null ? <p id={errorId} className="field-error t-caption" role="alert">{TIME_ERROR}</p> : null}
      </div>
      {problem ? <p className="field-error t-caption" role="alert">{problem}</p> : null}
      <div className="modal-panel__foot modal-panel__foot--gap">
        <Button variant="secondary" disabled={busy} onClick={onClose}>Cancel</Button>
        <Button disabled={valid === null || busy} aria-busy={busy} onClick={() => void create()}>{busy ? "Creating…" : "Create assessment"}</Button>
      </div>
    </Modal>
  );
}
