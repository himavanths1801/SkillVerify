import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { saveAnswer } from "../api/assessments";

export const DEBOUNCE_MS = 800;
const RETRY_FIRST_MS = 1000;
const RETRY_MAX_MS = 30_000;
/** Answers that mean "nothing more can be saved": the time is over or the assessment is already submitted. */
const CLOSED = new Set(["time_is_up", "already_submitted"]);

export type SaveStatus = "saved" | "saving" | "failed";

type Options = {
  token: string;
  /** The code of every question as the server has it (the starting point of "saved"). */
  initial: Record<string, string>;
  /** Called with the `seconds_left` of every successful save, so the timer can re-sync. */
  onSeconds: (seconds: number) => void;
  /** Called once when the server says saving is closed (time is up, or already submitted). */
  onClosed: () => void;
};

/**
 * Autosave of the student's code. Typing saves the question about DEBOUNCE_MS after the last key; switching question, the
 * page being hidden and submitting flush at once. One request per question is in flight; typing meanwhile queues the
 * latest code. A failed save is retried with a growing delay and shows "failed" until one succeeds.
 */
export function useAutosave({ token, initial, onSeconds, onClosed }: Options) {
  const latest = useRef<Record<string, string>>({ ...initial });
  const saved = useRef<Record<string, string>>({ ...initial });
  const inflight = useRef(new Map<string, Promise<void>>());
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  const failures = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  const closed = useRef(false);
  const callbacks = useRef({ onSeconds, onClosed });
  callbacks.current = { onSeconds, onClosed };
  const [status, setStatus] = useState<SaveStatus>("saved");

  const dirty = (id: string) => latest.current[id] !== saved.current[id];
  const refresh = useCallback(() => {
    const ids = Object.keys(latest.current);
    const unsaved = ids.some((id) => dirty(id) || inflight.current.has(id));
    setStatus(failures.current.size > 0 ? "failed" : unsaved ? "saving" : "saved");
  }, []);

  const clearTimer = (id: string) => {
    const timer = timers.current.get(id);
    if (timer !== undefined) clearTimeout(timer);
    timers.current.delete(id);
  };

  /** One request for this question (or the one already in flight). Never throws. */
  const attempt = useCallback((id: string, keepalive = false): Promise<void> => {
    const running = inflight.current.get(id);
    if (running) return running;
    if (closed.current || !dirty(id)) return Promise.resolve();
    clearTimer(id);
    const code = latest.current[id];
    const request = (async () => {
      const answer = await saveAnswer(token, id, code, keepalive);
      inflight.current.delete(id);
      if (answer.ok) {
        saved.current[id] = code;
        failures.current.delete(id);
        callbacks.current.onSeconds(answer.value.seconds_left);
        if (dirty(id) && !timers.current.has(id)) void attempt(id); // typed while this was on its way
      } else if (CLOSED.has(answer.error.code)) {
        closed.current = true;
        failures.current.clear();
        callbacks.current.onClosed();
      } else {
        const count = (failures.current.get(id) ?? 0) + 1;
        failures.current.set(id, count);
        const delay = Math.min(RETRY_MAX_MS, RETRY_FIRST_MS * 2 ** (count - 1));
        timers.current.set(id, setTimeout(() => { timers.current.delete(id); void attempt(id); }, delay));
      }
      refresh();
    })();
    inflight.current.set(id, request);
    refresh();
    return request;
  }, [token, refresh]);

  /** The student typed: remember it and save about DEBOUNCE_MS after the last key. */
  const type = useCallback((id: string, code: string) => {
    latest.current[id] = code;
    clearTimer(id);
    timers.current.set(id, setTimeout(() => { timers.current.delete(id); void attempt(id); }, DEBOUNCE_MS));
    refresh();
  }, [attempt, refresh]);

  /** Save everything that is not saved yet, now, and wait for it (a failed save keeps its retry timer). */
  const flush = useCallback(async (keepalive = false): Promise<void> => {
    const ids = Object.keys(latest.current);
    ids.forEach((id) => { if (!inflight.current.has(id)) clearTimer(id); });
    for (let round = 0; round < 2; round += 1) {
      await Promise.all(ids.map((id) => attempt(id, keepalive)));
      if (!ids.some(dirty) || failures.current.size > 0) break;
    }
  }, [attempt]);

  const unsaved = useCallback(() => !closed.current && Object.keys(latest.current).some((id) => dirty(id)), []);

  useEffect(() => {
    const pending = timers.current;
    return () => { pending.forEach((timer) => clearTimeout(timer)); pending.clear(); };
  }, []);

  return useMemo(() => ({ status, type, flush, unsaved }), [status, type, flush, unsaved]);
}
