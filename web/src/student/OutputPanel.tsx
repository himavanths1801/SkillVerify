import { Cell } from "../components/SampleTables";
import type { ResultTable } from "../api/assessments";

/** What one run printed. `error` also covers a run that was stopped for taking too long. `table`: the rows of a SQL query. */
export type Ran = { kind: "ok" | "error"; stdout: string; stderr: string; seconds: number; truncated: boolean; compile?: boolean;
                    table?: ResultTable | null };

export type RunState =
  | { phase: "idle" }
  | { phase: "running" }
  | { phase: "ran"; ran: Ran }          // the last output of the question
  | { phase: "note"; note: string };    // a quiet note such as "The runner is busy." (it replaces the output; never red)

export const NOT_RUN = "Press Run to see the output.";
export const CANNOT_RUN = "This question can't be run in the browser. It is reviewed from your code.";
export const RUN_FAILED = "The code could not run. See the message above.";
export const COMPILE_FAILED = "The code could not be compiled. See the message above.";
export const NOTHING_PRINTED = "The code ran and printed nothing.";
export const CUT = "The output was cut because it was too long.";
export const BUSY = "The runner is busy. Try again in a moment.";
export const LIMIT = "You have used all runs for this session.";
export const UNREACHABLE = "We couldn't reach the server. Try again.";
export const MAX_OUTPUT_CHARS = 20000; // per stream; the server cuts at the same size

/** "Ran in 0.2 s". */
export function ranIn(seconds: number): string {
  return `Ran in ${seconds.toFixed(1)} s`;
}

/** "Please wait 2 seconds before running again." */
export function waitNote(seconds: number): string {
  return `Please wait ${seconds} ${seconds === 1 ? "second" : "seconds"} before running again.`;
}

type Props = { canRun: boolean; state: RunState };

function capped(text: string): { text: string; cut: boolean } {
  return text.length > MAX_OUTPUT_CHARS ? { text: text.slice(0, MAX_OUTPUT_CHARS), cut: true } : { text, cut: false };
}

/** "0 rows", "1 row", "12 rows", or "Showing the first 200 of 500 rows." */
export function rowsNote(table: ResultTable): string {
  if (table.truncated) return `Showing the first ${table.rows.length} of ${table.rows_total} rows.`;
  return `${table.rows_total} ${table.rows_total === 1 ? "row" : "rows"}`;
}

function Grid({ table }: { table: ResultTable }) {
  const columns = table.columns ?? [];
  return (
    <>
      <div className="output__scroll" tabIndex={0} role="region" aria-label="Query result">
        <table className="output__grid t-code">
          <thead><tr>{columns.map((name, i) => <th key={i} scope="col">{name}</th>)}</tr></thead>
          <tbody>
            {table.rows.map((row, r) => <tr key={r}>{columns.map((_, c) => <td key={c}><Cell value={row[c]} /></td>)}</tr>)}
          </tbody>
        </table>
      </div>
      <p className="t-caption output__quiet output__rows">{rowsNote(table)}</p>
    </>
  );
}

function Result({ ran }: { ran: Ran }) {
  const out = capped(ran.stdout);
  const err = capped(ran.stderr);
  const cut = ran.truncated || out.cut || err.cut;
  return (
    <>
      {ran.table ? <Grid table={ran.table} /> : null}
      {out.text ? <pre className="output__text t-code">{out.text}</pre> : null}
      {err.text ? <pre className={`output__text output__stderr t-code${ran.kind === "ok" ? " output__quiet" : ""}`}>{err.text}</pre> : null}
      {ran.kind === "ok" ? (
        <>
          {!out.text && !err.text && !ran.table ? <p className="t-body output__note">{NOTHING_PRINTED}</p> : null}
          <p className="t-caption output__quiet">{ranIn(ran.seconds)}</p>
        </>
      ) : <p className="t-body output__note">{ran.compile ? COMPILE_FAILED : RUN_FAILED}</p>}
      {cut ? <p className="t-caption output__quiet">{CUT}</p> : null}
    </>
  );
}

/**
 * The output panel under the editor: not run, running, the output, or "cannot run". Output is always shown as text
 * (never as HTML). Only a run that failed or timed out uses the light red style; notes such as "busy" are quiet.
 */
export function OutputPanel({ canRun, state }: Props) {
  const ran = state.phase === "ran" ? state.ran : null;
  const failed = canRun && ran?.kind === "error";
  return (
    <section className={`output${failed ? " output--error" : canRun && ran?.kind === "ok" ? " output--ran" : ""}`} aria-label="Output">
      <h3 className="output__label t-label">Output</h3>
      <div className="output__body" role="status" aria-live="polite">
        {!canRun ? (
          <p className="t-body output__note">{CANNOT_RUN}</p>
        ) : state.phase === "running" ? (
          <p className="t-body output__note"><span className="spinner spinner--small" aria-hidden="true" /> Running...</p>
        ) : (
          <>
            {state.phase === "note" ? <p className="t-body output__note">{state.note}</p> : null}
            {state.phase === "ran" ? <Result ran={state.ran} /> : null}
            {state.phase === "idle" ? <p className="t-body output__note">{NOT_RUN}</p> : null}
          </>
        )}
      </div>
    </section>
  );
}
