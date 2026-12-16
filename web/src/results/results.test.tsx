import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../app/App";
import type { GradedQuestion, GradingView, Verdict } from "../api/assessments";
import { GRADING_POLL_MS } from "../api/useGrading";
import { ThemeProvider } from "../ThemeProvider";
import { aboveCutoff, parseCutoff } from "./ResultsPage";

const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(0); });
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.localStorage.clear();
  window.sessionStorage.clear();
});

const CREDIT: Record<Verdict, number> = { pass: 1, partial: 0.5, fail: 0 };
const LONG = "Explain the bug in this function and fix it so that every case of the input works as the comment says. ".repeat(4);

function question(number: number, over: Partial<GradedQuestion> = {}): GradedQuestion {
  return {
    question_id: `q_000${number}`, number, kind: number % 2 ? "fix_code" : "write_code", language: "python",
    text: `Question text ${number}`, answer: `answer_${number} = ${number}`, skill: `Skill ${number}`,
    tier: number <= 2 ? "must_have" : "nice_to_have", weight: number <= 2 ? 3 : 1, status: "graded", verdict: "pass",
    reason: `AI reason ${number}`, basis: "read", provider: "gemini", model: "gemini-3.6-flash", failure: null,
    finished_at: "2026-12-01T11:30:00Z", override_verdict: null, override_note: null, override_at: null,
    effective_verdict: "pass", effective_source: "ai", history: [], regrading: false, regrade_failed: false, ...over,
  };
}

/** Recomputes the effective verdicts and the score the way the server does (the arithmetic of docs/GRADING.md). */
function rescore(view: GradingView): GradingView {
  const attempt = view.attempts[0];
  let earned = 0, total = 0, complete = true;
  const rows = attempt.questions.map((q) => {
    const verdict = q.override_verdict ?? (q.status === "graded" ? q.verdict : null);
    q.effective_verdict = verdict;
    q.effective_source = q.override_verdict ? "recruiter" : verdict ? "ai" : null;
    total += q.weight;
    if (verdict) earned += q.weight * CREDIT[verdict]; else complete = false;
    return { question_id: q.question_id, number: q.number, weight: q.weight, verdict, source: q.effective_source,
             credit: verdict ? CREDIT[verdict] : null, points: verdict ? q.weight * CREDIT[verdict] : null };
  });
  attempt.score = { questions: rows, total_points: earned, total_weight: total, complete,
                    score: complete ? Math.round((earned / total) * 1000) / 10 : null };
  return view;
}

function makeView(over: Partial<GradingView["attempts"][0]> = {}, questions?: GradedQuestion[], cutoff: number | null = null): GradingView {
  const list = questions ?? [question(1), question(2, { verdict: "partial" }), question(3, { verdict: "fail" }), question(4)];
  return rescore({
    assessment_id: "as_1", candidate_name: "Priya Raman", job_title: "Frontend Developer (React)", cutoff,
    attempts: [{ status: "graded", submitted_at: "2026-12-01T11:20:00Z", grading_started_at: null, grading_finished_at: null,
                overall_note: null, questions: list, score: { questions: [], total_points: 0, total_weight: 0, score: null, complete: false }, ...over }],
  });
}

type Server = { view: GradingView; calls: string[]; bodies: unknown[]; status: unknown };

/** A small stateful fake of the recruiter routes. */
function open(view: GradingView, path = "/recruiter/assessment/as_1/results", failOn: string[] = []) {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "Date"] });
  const server: Server = {
    view, calls: [], bodies: [],
    status: { assessment_id: "as_1", status: "submitted", student_path: "/student/tok-abcdefghijklmnopqrstuvwxyz0123456789",
              expires_at: "2027-01-01T00:00:00Z", time_limit_minutes: 75, question_count: 4, candidate_name: "Priya Raman",
              job_title: "Frontend Developer (React)", started_at: "2026-12-01T10:00:00Z", submitted_at: "2026-12-01T11:20:00Z",
              seconds_left: null, submitted_automatically: false, answers_with_code: 3, grading_status: view.attempts[0].status },
  };
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const route = `${init?.method ?? "GET"} ${new URL(url).pathname}`;
    server.calls.push(route);
    if (init?.body) server.bodies.push(JSON.parse(String(init.body)));
    if (failOn.includes(route)) return new Response(JSON.stringify({ error: { code: "internal_error", message: "x", retryable: true } }), { status: 500 });
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    const attempt = server.view.attempts[0];
    let match: RegExpMatchArray | null;
    if (route === "GET /api/assessments/as_1") return new Response(JSON.stringify(server.status), { status: 200 });
    if (route === "GET /api/assessments/as_1/grading") return new Response(JSON.stringify(server.view), { status: 200 });
    if ((match = route.match(/^PUT .*\/questions\/(q_\d+)\/override$/))) {
      const q = attempt.questions.find((item) => item.question_id === match![1])!;
      q.override_verdict = body.verdict;
      q.override_note = body.verdict === null ? null : body.note ?? null;
      rescore(server.view);
      return new Response(JSON.stringify(server.view), { status: 200 });
    }
    if (route === "PUT /api/assessments/as_1/cutoff") { server.view.cutoff = body.cutoff; return new Response(JSON.stringify(server.view), { status: 200 }); }
    if (route === "PUT /api/assessments/as_1/note") { attempt.overall_note = body.note; return new Response(JSON.stringify(server.view), { status: 200 }); }
    if (route.startsWith("POST ")) return new Response(JSON.stringify({ started: true, grading_status: "grading" }), { status: 202 });
    return new Response("{}", { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<ThemeProvider><MemoryRouter initialEntries={[path]}><App /></MemoryRouter></ThemeProvider>);
  return server;
}

const card = (n: number) => screen.getByRole("group", { name: new RegExp(`^Your verdict for question ${n}$`) }).closest("section, div.results-card") as HTMLElement;

describe("the results page", () => {
  it("lays out the header, the cards in order, then the note and the whole Grade again at the left", async () => {
    open(makeView());
    await flush();
    const headings = Array.from(document.querySelectorAll(".results h1, .results h2")).map((h) => h.textContent);
    expect(headings).toEqual(["Priya Raman", "Question 1", "Question 2", "Question 3", "Question 4"]);
    expect(screen.getByText("Frontend Developer (React)")).toBeInTheDocument();
    expect(screen.getByText("68.8%")).toBeInTheDocument();
    expect(screen.getByText("5.5 of 8 weighted points")).toBeInTheDocument();
    expect(screen.getByText("Above cut-off")).toBeInTheDocument();
    expect(screen.getByText("Suggested cut-off 35")).toBeInTheDocument();
    const order = [screen.getByText("68.8%"), card(1), card(4), screen.getByLabelText("Overall note"),
                   screen.getByRole("button", { name: "Grade all questions again" }), screen.getByRole("link", { name: "Back to status" })];
    order.slice(1).forEach((node, index) => expect(order[index].compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy());
    expect(screen.getByRole("button", { name: "Grade all questions again" }).closest(".results-regrade")).not.toBeNull();
  });

  it("shows each card's chip, reason, basis tag and model, with the must-have and nice-to-have chips", async () => {
    open(makeView({}, [question(1, { basis: "ran" }), question(3, { basis: "read" })]));
    await flush();
    const first = within(card(1));
    expect(first.getByText("Pass", { selector: ".results-chip" })).toBeInTheDocument();
    expect(first.getByText("AI reason 1")).toBeInTheDocument();
    expect(first.getByText(/^Ran · gemini-3.6-flash$/)).toBeInTheDocument();
    expect(first.getByText("Must-have")).toBeInTheDocument();
    expect(first.getByText("Fix the bug")).toBeInTheDocument();
    expect(within(card(3)).getByText(/^Reviewed by reading/)).toBeInTheDocument();
    expect(within(card(3)).getByText("Nice-to-have")).toBeInTheDocument();
  });

  it("collapses a long question text", async () => {
    open(makeView({}, [question(1, { text: LONG })]));
    await flush();
    const toggle = screen.getByRole("button", { name: "Show the full question" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(screen.getByRole("button", { name: "Show less" })).toHaveAttribute("aria-expanded", "true");
  });

  it("saving an override updates the chip, the AI line, the score and the indicator; clearing restores them", async () => {
    const server = open(makeView());
    await flush();
    fireEvent.click(within(card(1)).getByRole("radio", { name: "Fail" }));
    fireEvent.change(within(card(1)).getByLabelText("Your note on question 1"), { target: { value: "It misses the empty case." } });
    fireEvent.click(within(card(1)).getByRole("button", { name: "Save verdict" }));
    await flush();
    expect(server.bodies[0]).toEqual({ verdict: "fail", note: "It misses the empty case." });
    expect(within(card(1)).getByText("Fail", { selector: ".results-chip" })).toBeInTheDocument();
    expect(within(card(1)).getByText("AI graded: Pass")).toBeInTheDocument();
    expect(within(card(1)).getByText("AI reason 1")).toBeInTheDocument();
    expect(within(card(1)).getByText("Your note: It misses the empty case.")).toBeInTheDocument();
    expect(screen.getByText("31.3%")).toBeInTheDocument();
    expect(screen.getByText("Below cut-off")).toBeInTheDocument();
    fireEvent.click(within(card(1)).getByRole("button", { name: "Clear override" }));
    await flush();
    expect(server.bodies[1]).toEqual({ verdict: null });
    expect(screen.getByText("68.8%")).toBeInTheDocument();
    expect(screen.getByText("Above cut-off")).toBeInTheDocument();
    expect(within(card(1)).queryByText(/AI graded:/)).toBeNull();
    expect(within(card(1)).queryByRole("button", { name: "Clear override" })).toBeNull();
  });

  it("Save verdict needs a choice", async () => {
    open(makeView({}, [question(1, { status: "pending", verdict: null, reason: null, basis: null })]));
    await flush();
    expect(within(card(1)).getByRole("button", { name: "Save verdict" })).toBeDisabled();
    expect(within(card(1)).getByText("Pending")).toBeInTheDocument();
  });

  it("a question's Grade again calls its route and the page then shows Grading until polling says otherwise", async () => {
    const server = open(makeView());
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "Grade question 2 again" }));
    server.view.attempts[0].status = "grading";
    server.view.attempts[0].questions[1].regrading = true;
    await flush();
    expect(server.calls).toContain("POST /api/assessments/as_1/questions/q_0002/regrade");
    expect(within(card(2)).getByText("Grading…")).toBeInTheDocument();
    for (const button of screen.getAllByRole("button", { name: /Grade question \d again|Save verdict|Grade all questions again/ })) expect(button).toBeDisabled();
    const before = server.calls.filter((c) => c === "GET /api/assessments/as_1/grading").length;
    await advance(GRADING_POLL_MS);
    expect(server.calls.filter((c) => c === "GET /api/assessments/as_1/grading").length).toBe(before + 1);
    server.view.attempts[0].status = "graded";
    server.view.attempts[0].questions[1].regrading = false;
    await advance(GRADING_POLL_MS);
    expect(within(card(2)).queryByText("Grading…")).toBeNull();
    expect(screen.getByRole("button", { name: "Grade question 2 again" })).toBeEnabled();
    const after = server.calls.length;
    await advance(10 * GRADING_POLL_MS);
    expect(server.calls.length).toBe(after);  // idle: no more asking
  });

  it("a failed regrade keeps the earlier AI grade and says so", async () => {
    open(makeView({}, [question(1, { regrade_failed: true, history: [{ verdict: "partial", reason: "It had a gap.", basis: "read", provider: "gemini", model: "m", finished_at: null }] })]));
    await flush();
    expect(within(card(1)).getByText("Regrade failed; the earlier AI grade is kept.")).toBeInTheDocument();
    expect(within(card(1)).getByText("Pass", { selector: ".results-chip" })).toBeInTheDocument();
    expect(within(card(1)).getByText("AI reason 1")).toBeInTheDocument();
    expect(within(card(1)).getByText("Earlier AI grade: Partial, It had a gap.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Grade question 1 again" })).toBeEnabled();
  });

  it("a failed question shows a plain note and can be graded again", async () => {
    const server = open(makeView({ status: "grading_incomplete" }, [question(1, { status: "failed", verdict: null, reason: null, basis: null, failure: "Every grading model was busy or over its limit." })]));
    await flush();
    expect(within(card(1)).getByText("Failed", { selector: ".results-chip" })).toBeInTheDocument();
    expect(within(card(1)).getByText(/Not graded\. Every grading model was busy/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Grade question 1 again" }));
    await flush();
    expect(server.calls).toContain("POST /api/assessments/as_1/questions/q_0001/regrade");
  });

  it("Grade all asks first: Cancel does nothing, Regrade all calls the route", async () => {
    const server = open(makeView());
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "Grade all questions again" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("This regrades every question and uses AI calls. Continue?")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await flush();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(server.calls.some((c) => c.startsWith("POST "))).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Grade all questions again" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Regrade all" }));
    await flush();
    expect(server.calls).toContain("POST /api/assessments/as_1/grading/regrade");
  });

  it("a score that is not final shows Score pending, N of M graded and Grade again for the failed ones", async () => {
    const server = open(makeView({ status: "grading_incomplete" }, [
      question(1), question(2, { status: "failed", verdict: null, reason: null, basis: null, failure: "x" }), question(3, { status: "failed", verdict: null, reason: null, basis: null, failure: "x" }), question(4)]));
    await flush();
    expect(screen.getByText("Score pending")).toBeInTheDocument();
    expect(screen.getByText("2 of 4 questions graded")).toBeInTheDocument();
    expect(screen.queryByText(/%$/)).toBeNull();
    expect(screen.queryByText(/Above cut-off|Below cut-off/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Grade again" }));
    await flush();
    expect(server.calls).toContain("POST /api/assessments/as_1/grading/retry");
  });

  it("the cut-off: invalid text is refused, a number is saved with a confirmation and moves the bar", async () => {
    const server = open(makeView());
    await flush();
    const input = screen.getByLabelText("Cut-off (0 to 100)");
    fireEvent.change(input, { target: { value: "120" } });
    fireEvent.blur(input);
    await flush();
    expect(screen.getByText("Enter a number from 0 to 100.")).toBeInTheDocument();
    expect(server.calls.some((c) => c.startsWith("PUT") && c.endsWith("/cutoff"))).toBe(false);
    fireEvent.change(input, { target: { value: "-3" } });
    fireEvent.blur(input);
    expect(screen.getByText("Enter a number from 0 to 100.")).toBeInTheDocument();
    fireEvent.change(input, { target: { value: "50" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await flush();
    expect(server.bodies.at(-1)).toEqual({ cutoff: 50 });
    expect(screen.getByText("Saved")).toBeInTheDocument();
    expect(screen.getByTestId("cutoff-tick")).toHaveStyle({ left: "50%" });
    expect(screen.getByText("Cut-off 50")).toBeInTheDocument();
    expect(screen.getByText("Above cut-off")).toBeInTheDocument();
    fireEvent.change(input, { target: { value: "" } });
    fireEvent.blur(input);
    await flush();
    expect(server.bodies.at(-1)).toEqual({ cutoff: null });
    expect(screen.getByText("Suggested cut-off 35")).toBeInTheDocument();
  });

  it("the indicator flips at the boundary: equal counts as above", () => {
    expect(aboveCutoff(68.8, 68.8)).toBe(true);
    expect(aboveCutoff(68.8, 68.9)).toBe(false);
    expect(aboveCutoff(0, 0)).toBe(true);
    expect(parseCutoff("")).toBeNull();
    expect(parseCutoff("abc")).toBeNull();
    expect(parseCutoff("100")).toBe(100);
    expect(parseCutoff("100.1")).toBeNull();
    expect(parseCutoff("0")).toBe(0);
  });

  it("a saved cut-off equal to the score reads Above cut-off, one point higher reads Below cut-off", async () => {
    open(makeView({}, undefined, 68.8));
    await flush();
    expect(screen.getByText("Above cut-off")).toBeInTheDocument();
    cleanup();
    open(makeView({}, undefined, 68.9));
    await flush();
    expect(screen.getByText("Below cut-off")).toBeInTheDocument();
  });

  it("the overall note saves on blur and with the button, and a failure is shown plainly", async () => {
    const server = open(makeView({ overall_note: "First look." }), "/recruiter/assessment/as_1/results", ["PUT /api/assessments/as_1/note"]);
    await flush();
    const note = screen.getByLabelText("Overall note");
    expect(note).toHaveValue("First look.");
    fireEvent.change(note, { target: { value: "Second look." } });
    fireEvent.blur(note);
    await flush();
    expect(screen.getByText("The note could not be saved. Try again.")).toBeInTheDocument();
    expect(screen.queryByText("Saved")).toBeNull();
    cleanup();
    const ok = open(makeView({ overall_note: "First look." }));
    await flush();
    fireEvent.change(screen.getByLabelText("Overall note"), { target: { value: "  Second look.  " } });
    fireEvent.click(screen.getByRole("button", { name: "Save note" }));
    await flush();
    expect(ok.bodies.at(-1)).toEqual({ note: "  Second look.  " });
    expect(screen.getByText("Saved")).toBeInTheDocument();
    expect(server.calls.length).toBeGreaterThan(0);
  });

  it("the student's answer is collapsed and read-only until asked for; reference notes never appear", async () => {
    const view = makeView();
    (view.attempts[0].questions[0] as unknown as Record<string, unknown>).notes = "SECRET-REFERENCE-NOTES";
    open(view);
    await flush();
    expect(screen.queryByText("answer_1 = 1")).toBeNull();
    const toggle = within(card(1)).getByRole("button", { name: "Show student's answer" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    const code = screen.getByLabelText("Student's answer to question 1");
    expect(code).toHaveTextContent("answer_1 = 1");
    expect(code.tagName).toBe("PRE");
    fireEvent.click(within(card(1)).getByRole("button", { name: "Hide student's answer" }));
    expect(screen.queryByText("answer_1 = 1")).toBeNull();
    expect(document.body.textContent).not.toMatch(/SECRET-REFERENCE-NOTES|reference notes/i);
  });

  it("uses no hire, reject or selected words and no overall Pass or Fail anywhere outside the question cards", async () => {
    open(makeView());
    await flush();
    expect(document.body.textContent).not.toMatch(/hire|hiring|reject|selected|shortlist|eligible|recommend/i);
    const outside = Array.from(document.querySelectorAll(".results > :not(.results-card)")).map((node) => node.textContent).join(" ");
    expect(outside).not.toMatch(/\b(pass|passed|fail|failed)\b/i);
  });

  it("shows plain states: not submitted, not found, and a failed load", async () => {
    open(makeView({ status: null }));
    await flush();
    expect(screen.getByText(/The student has not submitted yet/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to status" })).toHaveAttribute("href", "/recruiter/assessment/as_1");
    cleanup();
    open(makeView(), "/recruiter/assessment/as_1/results", ["GET /api/assessments/as_1/grading"]);
    await flush();
    expect(screen.getByRole("alert")).toBeInTheDocument();
  });

  it("the controls have names and the inputs have labels", async () => {
    open(makeView());
    await flush();
    for (const name of ["Cut-off (0 to 100)", "Overall note", "Your note on question 1"]) expect(screen.getByLabelText(name)).toBeInTheDocument();
    expect(screen.getAllByRole("radio")).toHaveLength(12);
  });
});

describe("the status page and the results", () => {
  const statusPage = async (state: string | null) => {
    open(makeView({ status: state as never }), "/recruiter/assessment/as_1");
    await flush();
  };

  it.each(["graded", "grading_incomplete"])("offers View results when %s", async (state) => {
    await statusPage(state);
    const link = screen.getByRole("link", { name: "View results" });
    expect(link).toHaveAttribute("href", "/recruiter/assessment/as_1/results");
  });

  it.each(["submitted", "grading", null])("offers no View results while %s", async (state) => {
    await statusPage(state);
    expect(screen.queryByRole("link", { name: "View results" })).toBeNull();
  });

  it("shows no score, percentage or verdict on the status page", async () => {
    await statusPage("graded");
    const text = document.querySelector(".assess")?.textContent ?? "";
    expect(text).not.toMatch(/\d%|score|cut-off|weighted/i);
    expect(text).not.toMatch(/\b(Pass|Partial|Fail)\b/);
  });
});
