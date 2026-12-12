import { useCallback, useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { getStudent } from "../api/assessments";
import type { StudentNotStarted, StudentRunning } from "../api/assessments";
import { Loading, Problem, Start, Submitted, Unreachable } from "./Screens";
import { Workspace } from "./Workspace";

type View =
  | { kind: "loading" }
  | { kind: "network" }
  | { kind: "problem"; code: string }
  | { kind: "start"; head: StudentNotStarted }
  | { kind: "work"; session: StudentRunning }
  | { kind: "submitted" };

const PROBLEMS = new Set(["link_invalid", "link_expired", "already_submitted"]);

/** `/student/:token`: the whole student flow. It calls the student API and renders by the server's `state`. */
export function StudentApp() {
  const { token = "" } = useParams();
  const [view, setView] = useState<View>({ kind: "loading" });
  const [round, setRound] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setView({ kind: "loading" });
    void getStudent(token).then((answer) => {
      if (cancelled) return;
      if (!answer.ok) {
        setView(PROBLEMS.has(answer.error.code) ? { kind: "problem", code: answer.error.code }
          : answer.error.code === "network" ? { kind: "network" } : { kind: "problem", code: "link_invalid" });
      } else if (answer.value.state === "submitted") setView({ kind: "problem", code: "already_submitted" });
      else if (answer.value.state === "in_progress") setView({ kind: "work", session: answer.value });
      else setView({ kind: "start", head: answer.value });
    });
    return () => { cancelled = true; };
  }, [token, round]);

  const submitted = useCallback(() => setView({ kind: "submitted" }), []);

  return (
    <div className="theme-student student-root" data-testid="student-root">
      {view.kind === "loading" ? <Loading /> : null}
      {view.kind === "network" ? <Unreachable onRetry={() => setRound((n) => n + 1)} /> : null}
      {view.kind === "problem" ? <Problem code={view.code} /> : null}
      {view.kind === "start" ? (
        <Start token={token} head={view.head} onStarted={(session) => setView({ kind: "work", session })}
               onProblem={(code) => setView({ kind: "problem", code })} />
      ) : null}
      {view.kind === "work" ? <Workspace key={token} token={token} session={view.session} onSubmitted={submitted} /> : null}
      {view.kind === "submitted" ? <Submitted /> : null}
    </div>
  );
}
