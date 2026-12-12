import { useCallback, useEffect, useRef, useState } from "react";

const TICK_MS = 1000;

/**
 * The student's countdown. It starts from the seconds the server sent and counts down against a MONOTONIC clock
 * (`performance.now()`), so a changed system clock or a throttled timer cannot make it drift: every tick re-reads the
 * clock instead of subtracting one second. `sync` re-anchors it to a newer value from the server.
 */
export function useServerTimer(initialSeconds: number) {
  const deadline = useRef(performance.now() + initialSeconds * 1000);
  const [left, setLeft] = useState(Math.max(0, Math.ceil(initialSeconds)));

  useEffect(() => {
    const id = setInterval(() => {
      setLeft(Math.max(0, Math.ceil((deadline.current - performance.now()) / 1000)));
    }, TICK_MS);
    return () => clearInterval(id);
  }, []);

  const sync = useCallback((seconds: number) => {
    deadline.current = performance.now() + seconds * 1000;
    setLeft(Math.max(0, Math.ceil(seconds)));
  }, []);

  return { left, sync };
}
