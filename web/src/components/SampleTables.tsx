import { useId, useState } from "react";
import type { SampleTable } from "../api/types";

export const PREVIEW_NOTE = "Showing the first 5 rows.";

/** One cell as text: a database NULL is a dimmed "NULL". Everything is rendered as text, never as HTML. */
export function Cell({ value }: { value: unknown }) {
  if (value === null || value === undefined) return <span className="sample-null">NULL</span>;
  return <>{typeof value === "string" ? value : String(value)}</>;
}

function TableCard({ table }: { table: SampleTable }) {
  return (
    <section className="sample-card" aria-label={`Table ${table.name}`}>
      <h4 className="sample-card__name t-code">{table.name}</h4>
      <p className="sample-card__cols t-caption">
        {table.columns.map((column, i) => (
          <span key={i} className="sample-col">
            <span className="sample-col__name t-code">{column.name}</span>
            {column.type ? <span className="sample-col__type"> {column.type}</span> : null}
          </span>
        ))}
      </p>
      <div className="sample-scroll" tabIndex={0} role="region" aria-label={`First rows of ${table.name}`}>
        <table className="sample-grid t-code">
          <thead>
            <tr>{table.columns.map((column, i) => <th key={i} scope="col">{column.name}</th>)}</tr>
          </thead>
          <tbody>
            {table.preview_rows.map((row, r) => (
              <tr key={r}>{table.columns.map((_, c) => <td key={c}><Cell value={row[c]} /></td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="sample-card__note t-caption">{PREVIEW_NOTE}</p>
    </section>
  );
}

type Props = { title: string; tables: SampleTable[]; className?: string };

/** A collapsible group of table cards (open by default): what the student can query. Read-only. */
export function SampleTables({ title, tables, className = "" }: Props) {
  const [open, setOpen] = useState(true);
  const id = useId();
  return (
    <section className={`sample ${className}`.trim()} aria-label={title}>
      <button type="button" className="sample__toggle t-label" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
        <span className="sample__chevron" aria-hidden="true">{open ? "▾" : "▸"}</span>{title}
      </button>
      {open ? <div id={id} className="sample__body">{tables.map((table, i) => <TableCard key={i} table={table} />)}</div> : null}
    </section>
  );
}
