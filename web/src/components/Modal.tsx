import { useEffect, useId, useRef } from "react";
import type { KeyboardEvent, ReactNode, RefObject } from "react";

const FOCUSABLE = 'a[href], button:not([disabled]), textarea, input, select, [tabindex]:not([tabindex="-1"])';

type Props = {
  title: string;
  /** Escape and a click on the dimmed area call this ("Keep working", "Cancel", "Close"). */
  onClose: () => void;
  children: ReactNode;
  /** Extra class names on the panel, for example `theme-student`. */
  panelClass?: string;
  /** The element that gets focus first; by default the first focusable element in the panel. */
  initialFocus?: RefObject<HTMLElement | null>;
  /** A dialog that is busy ignores Escape and the dimmed area. */
  busy?: boolean;
};

/**
 * A modal dialog over a dimmed page: focus moves in and is trapped, Escape and the dimmed area close it, and focus returns
 * to the element that had it before. The panel carries `role="dialog"`, `aria-modal` and its title as the accessible name.
 */
export function Modal({ title, onClose, children, panelClass = "", initialFocus, busy = false }: Props) {
  const titleId = useId();
  const panelRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    const first = initialFocus?.current ?? panelRef.current?.querySelector<HTMLElement>(FOCUSABLE);
    first?.focus();
    return () => before?.focus?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const keys = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      if (!busy) onClose();
      return;
    }
    if (event.key !== "Tab") return;
    const nodes = Array.from(panelRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? []);
    if (nodes.length === 0) return;
    const first = nodes[0];
    const last = nodes[nodes.length - 1];
    const active = document.activeElement;
    const outside = !panelRef.current?.contains(active);
    if (event.shiftKey && (active === first || outside)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && (active === last || outside)) {
      event.preventDefault();
      first.focus();
    }
  };

  return (
    <div className="modal-dim" data-testid="modal-dim" onKeyDown={keys}
         onClick={(event) => { if (event.target === event.currentTarget && !busy) onClose(); }}>
      <div ref={panelRef} className={`modal-panel ${panelClass}`.trim()} role="dialog" aria-modal="true" aria-labelledby={titleId}>
        <h2 id={titleId} className="modal-panel__title">{title}</h2>
        {children}
      </div>
    </div>
  );
}
