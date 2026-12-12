import type { StudentQuestion } from "../api/assessments";

/** The one map of language tags to the names the student sees (editor header and submit list use it too). */
export const LANGUAGE_NAMES: Record<string, string> = {
  python: "Python",
  javascript: "JavaScript",
  typescript: "TypeScript",
  jsx: "JavaScript (React)",
  tsx: "TypeScript (React)",
  java: "Java",
  c: "C",
  cpp: "C++",
  sql: "SQL",
  html: "HTML",
  css: "CSS",
  other: "Code",
};

export function languageName(tag: string): string {
  return LANGUAGE_NAMES[tag] ?? "Code";
}

export function kindName(kind: string): string {
  return kind === "fix_code" ? "Fix the bug" : "Write code";
}

/** "Has code": the code is not empty and differs from the starter code (the same rule for chip dots and the submit list). */
export function hasCode(question: Pick<StudentQuestion, "starter_code">, code: string): boolean {
  return code.trim() !== "" && code !== question.starter_code;
}

/** 2535 -> "42:15". Minutes are not padded; seconds always are. */
export function clock(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  return `${Math.floor(safe / 60)}:${String(safe % 60).padStart(2, "0")}`;
}

/** At or below this many seconds the timer shows its light-red state. */
export const LOW_SECONDS = 300;
/** Remaining minutes at which a polite announcement is made. */
export const ANNOUNCE_AT: { seconds: number; text: string }[] = [
  { seconds: 600, text: "10 minutes left." },
  { seconds: 300, text: "5 minutes left." },
  { seconds: 60, text: "1 minute left." },
];

/** Sentences of the link-problem screens (S5). */
export const PROBLEM_TEXT: Record<string, string> = {
  link_invalid: "This link isn't valid.",
  link_expired: "This link has expired.",
  already_submitted: "This assessment was already submitted.",
};
