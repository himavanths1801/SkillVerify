import { useRef } from "react";
import type { StudentQuestion } from "../api/assessments";
import { Button } from "../components/Button";
import { Modal } from "../components/Modal";
import { hasCode, kindName, languageName } from "./format";

type Props = {
  questions: StudentQuestion[];
  codes: Record<string, string>;
  submitting: boolean;
  /** A plain sentence when the last submit did not go through. */
  error: string | null;
  onKeepWorking: () => void;
  onSubmit: () => void;
};

/** S3: the confirmation. Lists every question as "Code written" or "No code yet" (the same rule as the chip dots). */
export function SubmitDialog({ questions, codes, submitting, error, onKeepWorking, onSubmit }: Props) {
  const keep = useRef<HTMLButtonElement>(null);
  const written = questions.filter((q) => hasCode(q, codes[q.id] ?? q.code)).length;
  return (
    <Modal title="Submit all answers?" onClose={onKeepWorking} panelClass="theme-student" initialFocus={keep} busy={submitting}>
      <p className="t-body student-dialog__line">
        You have written code for {written} of {questions.length} questions. You can't change your answers after submitting.
      </p>
      <ul className="submit-list">
        {questions.map((q) => {
          const has = hasCode(q, codes[q.id] ?? q.code);
          return (
            <li key={q.id} className="submit-row">
              <span className={`submit-dot${has ? " submit-dot--on" : ""}`} aria-hidden="true" />
              <span className="submit-row__name">Question {q.number}</span>
              <span className="submit-row__what t-caption">{kindName(q.kind)} · {languageName(q.language)}</span>
              <span className="submit-row__state t-caption">{has ? "Code written" : "No code yet"}</span>
            </li>
          );
        })}
      </ul>
      {error ? <p className="t-caption student-error" role="alert">{error}</p> : null}
      <div className="modal-panel__foot modal-panel__foot--gap">
        <Button variant="secondary" ref={keep} disabled={submitting} onClick={onKeepWorking}>Keep working</Button>
        <Button disabled={submitting} aria-busy={submitting} onClick={onSubmit}>{submitting ? "Submitting…" : "Submit all answers"}</Button>
      </div>
    </Modal>
  );
}
