import { useCallback, useEffect, useRef, useState } from "react";
import { getGrading } from "./assessments";
import type { GradingAttempt, GradingView } from "./assessments";
import type { ApiError } from "./types";

/** While something is being graded the results page asks this often; when nothing runs it does not ask at all. */
export const GRADING_POLL_MS = 5_000;

/** True while a run is queued or running, or a question is being graded again. */
export function isGrading(attempt: GradingAttempt | undefined): boolean {
  return !!attempt && (attempt.status === "grading" || attempt.status === "submitted" || attempt.questions.some((q) => q.regrading));
}

export type UseGrading = {
  view: GradingView | null;
  error: ApiError | null;
  /** Ask now (after a click that starts grading). */
  reload: () => void;
  /** Take a view the server has just answered with (override, cut-off, note). */
  apply: (view: GradingView) => void;
};

export function useGrading(id: string): UseGrading {
  const [view, setView] = useState<GradingView | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [tick, setTick] = useState(0);
  const latest = useRef<GradingView | null>(null);

  const apply = useCallback((next: GradingView) => {
    latest.current = next;
    setView(next);
    setError(null);
  }, []);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const stop = () => { if (timer !== undefined) clearTimeout(timer); timer = undefined; };
    const poll = async () => {
      stop();
      const answer = await getGrading(id);
      if (cancelled) return;
      if (answer.ok) apply(answer.value);
      else if (latest.current === null) { setError(answer.error); return; }
      if (isGrading(latest.current?.attempts[0]) && document.visibilityState === "visible") timer = setTimeout(poll, GRADING_POLL_MS);
    };
    const visibility = () => {
      if (document.visibilityState === "hidden") stop();
      else if (timer === undefined && isGrading(latest.current?.attempts[0])) void poll();
    };
    void poll();
    document.addEventListener("visibilitychange", visibility);
    return () => { cancelled = true; stop(); document.removeEventListener("visibilitychange", visibility); };
  }, [id, tick, apply]);

  return { view, error, reload: () => setTick((n) => n + 1), apply };
}
