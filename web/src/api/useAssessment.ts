import { useEffect, useState } from "react";
import { getAssessment } from "./assessments";
import type { AssessmentStatus } from "./assessments";
import type { ApiError } from "./types";

export const ASSESSMENT_POLL_MS = 20_000;

export type UseAssessment = {
  status: AssessmentStatus | null;
  /** Ask again now (for example right after Grade again). */
  reload: () => void;
  /** The first answer was an error (not found, or the server could not be reached). */
  error: ApiError | null;
};

/**
 * Loads an assessment's status and asks again every ASSESSMENT_POLL_MS while the tab is visible and the assessment is not
 * submitted, or is submitted but still being graded. A hidden tab stops asking; coming back asks at once. A failed poll
 * keeps the last known status.
 */
const settled = (status: AssessmentStatus | null) =>
  status?.status === "submitted" && status.grading_status !== "submitted" && status.grading_status !== "grading";

export function useAssessment(id: string): UseAssessment {
  const [status, setStatus] = useState<AssessmentStatus | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let last: AssessmentStatus | null = null;
    const stop = () => { if (timer !== undefined) clearTimeout(timer); timer = undefined; };

    const poll = async () => {
      stop();
      const answer = await getAssessment(id);
      if (cancelled) return;
      if (answer.ok) {
        last = answer.value;
        setStatus(answer.value);
        setError(null);
      } else if (last === null) {
        setError(answer.error);
        return; // nothing to keep up to date
      }
      if (!settled(last) && document.visibilityState === "visible") timer = setTimeout(poll, ASSESSMENT_POLL_MS);
    };
    const visibility = () => {
      if (document.visibilityState === "hidden") stop();
      else if (timer === undefined && !settled(last)) void poll();
    };

    void poll();
    document.addEventListener("visibilitychange", visibility);
    return () => {
      cancelled = true;
      stop();
      document.removeEventListener("visibilitychange", visibility);
    };
  }, [id, tick]);

  return { status, error, reload: () => setTick((n) => n + 1) };
}
