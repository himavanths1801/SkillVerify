import { useCallback, useEffect, useRef, useState } from "react";
import { getStudent, runStudent, submitStudent } from "../api/assessments";
import type { StudentQuestion, StudentRunning } from "../api/assessments";
import { Button } from "../components/Button";
import { Modal } from "../components/Modal";
import { SampleTables } from "../components/SampleTables";
import { RichText } from "../questions/RichText";
import { Editor } from "./Editor";
import { ANNOUNCE_AT, LOW_SECONDS, clock, hasCode, kindName, languageName } from "./format";
import { BUSY, LIMIT, OutputPanel, UNREACHABLE, waitNote } from "./OutputPanel";
import type { RunState } from "./OutputPanel";
import { SubmitDialog } from "./SubmitDialog";
import { useAutosave } from "./useAutosave";
import type { SaveStatus } from "./useAutosave";
import { useServerTimer } from "./useServerTimer";

export const RESYNC_MS = 30_000;
const SAVE_NOTE: Record<SaveStatus, string> = { saved: "Saved", saving: "Saving…", failed: "Not saved yet. Trying again." };

type Props = { token: string; session: StudentRunning; onSubmitted: () => void };

function SessionTimer({ left }: { left: number }) {
  const low = left <= LOW_SECONDS;
  return (
    <span className={`session-timer t-timer${low ? " session-timer--low" : ""}`} role="timer" aria-label="Time remaining">
      {low ? <span className="session-timer__dot" data-testid="timer-dot" aria-hidden="true" /> : null}
      <span className="session-timer__time">{clock(left)} left</span>
    </span>
  );
}

/** S2: the answering screen. */
export function Workspace({ token, session, onSubmitted }: Props) {
  const questions = session.questions;
  const [index, setIndex] = useState(0);
  const [codes, setCodes] = useState<Record<string, string>>(() => Object.fromEntries(questions.map((q) => [q.id, q.code])));
  const [runs, setRuns] = useState<Record<string, RunState>>({});
  const [blocked, setBlocked] = useState<Record<string, boolean>>({}); // the server said "unavailable" for this question
  const [confirmReset, setConfirmReset] = useState(false);
  const [confirmSubmit, setConfirmSubmit] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [timeUp, setTimeUp] = useState(false);
  const [announcement, setAnnouncement] = useState("");
  const submitRef = useRef<HTMLButtonElement>(null);
  const ending = useRef(false);
  const running = useRef(new Set<string>()); // questions with a run in flight

  const { left, sync } = useServerTimer(session.seconds_left);
  const saver = useAutosave({
    token,
    initial: Object.fromEntries(questions.map((q) => [q.id, q.code])),
    onSeconds: sync,
    onClosed: () => sync(0),
  });

  const question: StudentQuestion = questions[index];
  const code = codes[question.id] ?? question.code;
  const run = runs[question.id] ?? { phase: "idle" as const };
  const canRun = question.can_run && !blocked[question.id];

  const change = (value: string) => {
    setCodes((current) => ({ ...current, [question.id]: value }));
    saver.type(question.id, value);
  };

  const go = (next: number) => {
    if (next < 0 || next >= questions.length || next === index) return;
    void saver.flush();
    setIndex(next);
  };

  const finish = useCallback(async (): Promise<boolean> => {
    await saver.flush();
    const answer = await submitStudent(token);
    return answer.ok || answer.error.code === "already_submitted" || answer.error.code === "time_is_up";
  }, [saver, token]);

  const submit = async () => {
    setSubmitting(true);
    setSubmitError(null);
    if (await finish()) {
      onSubmitted();
      return;
    }
    setSubmitting(false);
    setSubmitError("We couldn't submit your answers. Please try again.");
  };

  // The time ran out: say so, save what is left once (a "time is up" answer is fine), submit, and go to the last screen.
  useEffect(() => {
    if (left > 0 || ending.current) return;
    ending.current = true;
    setTimeUp(true);
    setConfirmSubmit(false);
    void (async () => {
      for (let tryNo = 0; tryNo < 5; tryNo += 1) {
        if (await finish()) break;
        await new Promise((resolve) => setTimeout(resolve, 2000));
      }
      onSubmitted();
    })();
  }, [left, finish, onSubmitted]);

  // Polite announcements when the time crosses 10, 5 and 1 minutes (never every second).
  const previous = useRef(left);
  useEffect(() => {
    const before = previous.current;
    previous.current = left;
    const crossed = ANNOUNCE_AT.find((mark) => before > mark.seconds && left <= mark.seconds && left > 0);
    if (crossed) setAnnouncement(crossed.text);
  }, [left]);

  // Re-sync the timer with the server every 30 seconds (the save route also returns the seconds left).
  useEffect(() => {
    const id = setInterval(async () => {
      const answer = await getStudent(token);
      if (!answer.ok) return;
      if (answer.value.state === "in_progress") sync(answer.value.seconds_left);
      else if (answer.value.state === "submitted" && !ending.current) { ending.current = true; onSubmitted(); }
    }, RESYNC_MS);
    return () => clearInterval(id);
  }, [token, sync, onSubmitted]);

  // Save when the page is hidden; warn before closing only while something is not saved.
  useEffect(() => {
    const hide = () => { if (document.visibilityState === "hidden") void saver.flush(true); };
    const before = (event: BeforeUnloadEvent) => {
      if (saver.unsaved()) { event.preventDefault(); event.returnValue = ""; }
    };
    document.addEventListener("visibilitychange", hide);
    window.addEventListener("pagehide", hide);
    window.addEventListener("beforeunload", before);
    return () => {
      document.removeEventListener("visibilitychange", hide);
      window.removeEventListener("pagehide", hide);
      window.removeEventListener("beforeunload", before);
    };
  }, [saver]);

  const runOpen = !confirmSubmit && !submitting && !timeUp; // no run while the submit dialog is open or time is up

  const runCode = async () => {
    const id = question.id;
    if (!canRun || !runOpen || running.current.has(id)) return;
    running.current.add(id);
    setRuns((current) => ({ ...current, [id]: { phase: "running" } }));
    const answer = await runStudent(token, id, code);
    running.current.delete(id);
    const set = (state: RunState) => setRuns((current) => ({ ...current, [id]: state }));
    const note = (text: string) => set({ phase: "note", note: text });
    if (!answer.ok) {
      if (answer.error.code === "time_is_up") { set({ phase: "idle" }); sync(0); }  // the usual time-up flow
      else if (answer.error.code === "already_submitted") {
        set({ phase: "idle" });
        if (!ending.current) { ending.current = true; onSubmitted(); }
      } else note(UNREACHABLE);
      return;
    }
    const result = answer.value;
    if (result.status === "ok" || result.status === "error" || result.status === "timeout") {
      set({ phase: "ran", ran: {
        kind: result.status === "ok" ? "ok" : "error", stdout: result.stdout, stderr: result.stderr,
        seconds: result.seconds, truncated: result.truncated, compile: result.phase === "compile",
        table: result.result_table?.columns ? result.result_table : null } });
    } else if (result.status === "busy") note(BUSY);
    else if (result.status === "wait") note(waitNote(result.retry_after_seconds));
    else if (result.status === "limit") note(LIMIT);
    else if (result.status === "unavailable" || result.status === "not_runnable") {
      setBlocked((current) => ({ ...current, [id]: true })); // the server cannot run it: show "can't be run"
      set({ phase: "idle" });
    } else note(UNREACHABLE);
  };

  return (
    <div className="student-page student-page--work">
      <header className="student-bar">
        <span className="student-brand student-brand--bar">SkillVerify</span>
        <div className="student-bar__right">
          <span className="student-save t-caption" role="status">{SAVE_NOTE[saver.status]}</span>
          <SessionTimer left={left} />
        </div>
      </header>
      {timeUp ? <p className="student-banner t-body" role="status">Time is up. Your answers are being submitted.</p> : null}
      <div className="visually-hidden" role="status" aria-live="polite" data-testid="announcement">{announcement}</div>

      <main id="main" className="student-work">
        <nav aria-label="Questions" className="chips">
          {questions.map((q, i) => {
            const has = hasCode(q, codes[q.id] ?? q.code);
            return (
              <button key={q.id} type="button" className={`chip${i === index ? " chip--current" : ""}`}
                      aria-current={i === index ? "step" : undefined}
                      aria-label={`Question ${q.number}${has ? ", has code" : ""}`} onClick={() => go(i)}>
                {q.number}
                {has ? <span className="chip__dot" data-testid="chip-dot" aria-hidden="true" /> : null}
              </button>
            );
          })}
        </nav>

        <div className="work-grid">
          <section className="student-card work-question" aria-labelledby="qlabel">
            <div className="work-question__head">
              <h2 id="qlabel" className="t-label work-question__no">Question {question.number}</h2>
              <span className="kind-pill t-caption">{kindName(question.kind)}</span>
            </div>
            <RichText text={question.text} className="t-question" />
            {question.sample_tables?.length ? (
              <SampleTables key={question.id} title="Tables you can query" tables={question.sample_tables} className="work-tables" />
            ) : null}
          </section>

          <div className="work-right">
            <section className="student-card work-editor">
              <div className="work-editor__head">
                <span className="work-editor__lang t-code">{languageName(question.language)}</span>
                <div className="work-editor__actions">
                  <button type="button" className="text-btn t-caption" onClick={() => setConfirmReset(true)}>Reset to starter code</button>
                  <Button variant="secondary" disabled={!canRun || !runOpen || run.phase === "running"} onClick={() => void runCode()}
                          title="Run (Ctrl+Enter)" aria-keyshortcuts="Control+Enter Meta+Enter">Run</Button>
                </div>
              </div>
              <Editor key={question.id} value={code} onChange={change} label={`Code for question ${question.number}`}
                      onRun={() => void runCode()} />
            </section>
            <OutputPanel canRun={canRun} state={run} />
          </div>
        </div>

        <div className="work-foot">
          <div className="work-foot__nav">
            <button type="button" className="text-btn" disabled={index === 0} onClick={() => go(index - 1)}>Previous</button>
            <button type="button" className="text-btn" disabled={index === questions.length - 1} onClick={() => go(index + 1)}>Next</button>
          </div>
          <Button ref={submitRef} onClick={() => setConfirmSubmit(true)}>Submit all answers</Button>
        </div>
      </main>

      {confirmReset ? (
        <Modal title="Reset to the starter code?" onClose={() => setConfirmReset(false)} panelClass="theme-student modal-panel--small">
          <p className="t-body student-dialog__line">Your changes to this question will be lost.</p>
          <div className="modal-panel__foot modal-panel__foot--gap">
            <Button variant="secondary" onClick={() => setConfirmReset(false)}>Cancel</Button>
            <Button onClick={() => { change(question.starter_code); setConfirmReset(false); }}>Reset</Button>
          </div>
        </Modal>
      ) : null}
      {confirmSubmit ? (
        <SubmitDialog questions={questions} codes={codes} submitting={submitting} error={submitError}
                      onKeepWorking={() => { setConfirmSubmit(false); setSubmitError(null); }} onSubmit={() => void submit()} />
      ) : null}
    </div>
  );
}
