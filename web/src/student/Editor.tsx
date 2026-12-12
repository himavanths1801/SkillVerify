import { useLayoutEffect, useRef, useState } from "react";
import type { ChangeEvent, KeyboardEvent } from "react";

const INDENT = "    ";
const LINE_HEIGHT = 26; // px, the same as --t-code-lh of the student theme

type Props = {
  value: string;
  onChange: (value: string) => void;
  /** The accessible name: "Code for question 2". */
  label: string;
  /** Ctrl+Enter (Cmd+Enter on a Mac) runs the code; the caller decides whether a run is possible right now. */
  onRun?: () => void;
};

/** The 1-based line the caret is on. */
export function caretLine(value: string, caret: number): number {
  return value.slice(0, caret).split("\n").length;
}

/**
 * A plain text area with a line-number gutter that scrolls with it (no library). Tab inserts four spaces; Escape then Tab
 * leaves the editor, so a keyboard user is never trapped. Long lines scroll sideways, they never wrap.
 */
export function Editor({ value, onChange, label, onRun }: Props) {
  const area = useRef<HTMLTextAreaElement>(null);
  const [scroll, setScroll] = useState({ top: 0, left: 0 });
  const [line, setLine] = useState(1);
  const leave = useRef(false); // Escape was pressed: the next Tab moves focus on
  const caret = useRef<number | null>(null);
  const count = value.split("\n").length;

  useLayoutEffect(() => {
    if (caret.current !== null && area.current) {
      area.current.selectionStart = area.current.selectionEnd = caret.current;
      caret.current = null;
    }
  });

  const track = () => {
    if (area.current) setLine(caretLine(area.current.value, area.current.selectionStart));
  };

  const keys = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Escape") {
      leave.current = true;
      return;
    }
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey) {
      event.preventDefault();
      onRun?.();
      return;
    }
    if (event.key === "Tab" && !event.shiftKey && !event.ctrlKey && !event.altKey && !event.metaKey) {
      if (leave.current) {
        leave.current = false;
        return; // let the browser move focus
      }
      event.preventDefault();
      const target = event.currentTarget;
      const { selectionStart: from, selectionEnd: to } = target;
      caret.current = from + INDENT.length;
      onChange(value.slice(0, from) + INDENT + value.slice(to));
      return;
    }
    leave.current = false;
  };

  const change = (event: ChangeEvent<HTMLTextAreaElement>) => {
    onChange(event.target.value);
    setLine(caretLine(event.target.value, event.target.selectionStart));
  };

  return (
    <div className="editor">
      <div className="editor__gutter" aria-hidden="true">
        <div className="editor__numbers" style={{ transform: `translateY(${-scroll.top}px)` }}>
          {Array.from({ length: count }, (_, i) => <div key={i} className="editor__no">{i + 1}</div>)}
        </div>
      </div>
      <div className="editor__body">
        <div className="editor__line" data-testid="editor-line" aria-hidden="true"
             style={{ transform: `translateY(${(line - 1) * LINE_HEIGHT - scroll.top}px)` }} />
        <textarea
          ref={area}
          className="editor__area t-code"
          value={value}
          aria-label={label}
          wrap="off"
          spellCheck={false}
          autoCorrect="off"
          autoCapitalize="off"
          autoComplete="off"
          onChange={change}
          onKeyDown={keys}
          onKeyUp={track}
          onClick={track}
          onSelect={track}
          onScroll={(event) => setScroll({ top: event.currentTarget.scrollTop, left: event.currentTarget.scrollLeft })}
        />
      </div>
    </div>
  );
}
