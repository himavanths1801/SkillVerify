import type { Question, SkippedSkill } from "../api/types";

export type ItemStatus = "pending" | "approved" | "dropped";
export type ReviewItem = { question: Question; status: ItemStatus; text: string };
export type StoredReview = { runIds: string[]; items: ReviewItem[]; skipped: SkippedSkill[] };

const reviewKey = (id: string) => `skillverify.review.${id}`;

function isStored(value: unknown): value is StoredReview {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Record<string, unknown>;
  return Array.isArray(v.runIds) && Array.isArray(v.items) && Array.isArray(v.skipped);
}

/** The saved review of this tab, or null (nothing saved, unreadable, or storage blocked). */
export function loadReview(id: string): StoredReview | null {
  try {
    const raw = window.sessionStorage.getItem(reviewKey(id));
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    return isStored(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

export function saveReview(id: string, review: StoredReview): void {
  try {
    window.sessionStorage.setItem(reviewKey(id), JSON.stringify(review));
  } catch {
    // storage blocked or full: the screen still works, it just will not survive a refresh
  }
}

const analysisOfKey = (assessmentId: string) => `skillverify.assessment-analysis.${assessmentId}`;

/** The API does not give an assessment's analysis id, so the review that created it is remembered here (this browser only). */
export function rememberAnalysis(assessmentId: string, analysisId: string): void {
  try {
    window.localStorage.setItem(analysisOfKey(assessmentId), analysisId);
  } catch {
    // storage blocked: "Back to review" then goes back in the browser history instead
  }
}

export function analysisOf(assessmentId: string): string | null {
  try {
    return window.localStorage.getItem(analysisOfKey(assessmentId));
  } catch {
    return null;
  }
}

/** A stored review only counts when it belongs to this very run (same question ids in the same order). */
export function matchesRun(stored: StoredReview, runIds: string[]): boolean {
  return stored.runIds.length === runIds.length && stored.runIds.every((id, i) => id === runIds[i]);
}
