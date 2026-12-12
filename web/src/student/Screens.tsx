import { useEffect, useRef, useState } from "react";
import { startStudent } from "../api/assessments";
import type { StudentNotStarted, StudentRunning } from "../api/assessments";
import { Button } from "../components/Button";
import { PROBLEM_TEXT } from "./format";

/** The small "SkillVerify" name at the top left of a centred-card page. */
export function Brand() {
  return <div className="student-brand">SkillVerify</div>;
}

/** A page with one centred card (start, problem and submitted screens). */
export function CardPage({ children }: { children: React.ReactNode }) {
  return (
    <div className="student-page">
      <Brand />
      <main id="main" className="student-center">{children}</main>
    </div>
  );
}

/** S5: a link problem. One quiet line under the sentence. */
export function Problem({ code }: { code: string }) {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => ref.current?.focus(), []);
  return (
    <CardPage>
      <section className="student-card student-card--small">
        <h1 ref={ref} tabIndex={-1} className="student-title">{PROBLEM_TEXT[code] ?? PROBLEM_TEXT.link_invalid}</h1>
        <p className="t-body student-quiet">Please contact the person who sent it.</p>
      </section>
    </CardPage>
  );
}

/** S5: the server could not be reached. */
export function Unreachable({ onRetry, busy }: { onRetry: () => void; busy?: boolean }) {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => ref.current?.focus(), []);
  return (
    <CardPage>
      <section className="student-card student-card--small">
        <h1 ref={ref} tabIndex={-1} className="student-title">We couldn't reach the server.</h1>
        <div><Button disabled={busy} onClick={onRetry}>Try again</Button></div>
      </section>
    </CardPage>
  );
}

/** A quiet "loading" card while the link is being checked. */
export function Loading() {
  return (
    <CardPage>
      <section className="student-card student-card--small" role="status" aria-busy="true">
        <p className="t-body student-quiet"><span className="spinner spinner--small" aria-hidden="true" /> Loading...</p>
      </section>
    </CardPage>
  );
}

const RULES = [
  "There is one timer for the whole session. It starts when you press Start.",
  "You can move between questions in any order.",
  "Your code is saved as you type.",
  "You can run Python, JavaScript, C, C++, Java and SQL. Other questions are reviewed from your code.",
];

type StartProps = {
  token: string;
  head: StudentNotStarted;
  onStarted: (running: StudentRunning) => void;
  /** A link problem (expired, invalid, already submitted) found while starting. */
  onProblem: (code: string) => void;
};

/** S1: the start screen. */
export function Start({ token, head, onStarted, onProblem }: StartProps) {
  const [starting, setStarting] = useState(false);
  const [failed, setFailed] = useState(false);
  const ref = useRef<HTMLHeadingElement>(null);
  const busy = useRef(false); // a double click must not start twice
  useEffect(() => ref.current?.focus(), []);

  const start = async () => {
    if (busy.current) return;
    busy.current = true;
    setStarting(true);
    setFailed(false);
    const answer = await startStudent(token);
    if (answer.ok) {
      onStarted(answer.value);
      return;
    }
    busy.current = false;
    setStarting(false);
    if (answer.error.code in { link_invalid: 1, link_expired: 1, already_submitted: 1 }) onProblem(answer.error.code);
    else setFailed(true);
  };

  return (
    <CardPage>
      <section className="student-card">
        <h1 ref={ref} tabIndex={-1} className="student-title student-title--big">{head.first_name ? `Hello ${head.first_name}` : "Hello"}</h1>
        {head.job_title ? <p className="t-body student-quiet student-job">{head.job_title}</p> : null}
        <p className="student-facts t-body">
          <span className="student-fact">{head.question_count} questions</span>
          <span className="student-fact">{head.time_limit_minutes} minutes</span>
        </p>
        <ul className="student-rules t-body">
          {RULES.map((line) => <li key={line}>{line}</li>)}
        </ul>
        <div>
          <Button disabled={starting} aria-busy={starting} onClick={() => void start()}>
            {starting ? "Starting…" : "Start assessment"}
          </Button>
        </div>
        {failed ? <p className="t-caption student-error" role="alert">We couldn't reach the server. Please try again.</p> : null}
      </section>
    </CardPage>
  );
}

/** S4: after submitting. No score, no numbers. */
export function Submitted() {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => ref.current?.focus(), []);
  return (
    <CardPage>
      <section className="student-card student-card--small student-card--centre">
        <h1 ref={ref} tabIndex={-1} className="student-title">Your answers have been submitted.</h1>
        <p className="t-body student-quiet">The reviewer will look at them next. You can close this page.</p>
      </section>
    </CardPage>
  );
}
