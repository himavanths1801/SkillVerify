import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../app/App";
import { ASSESSMENT_POLL_MS } from "../api/useAssessment";
import { ThemeProvider } from "../ThemeProvider";
import { CreateAssessmentDialog, MAX_MINUTES, MIN_MINUTES, parseMinutes, TIME_ERROR } from "./CreateAssessmentDialog";
import * as F from "./fixtures";
import { PreviewModal } from "./PreviewModal";
import type { ReviewItem } from "./storage";
import { linkDays, localTime, statusLine } from "./AssessmentPage";
import type { AssessmentStatus } from "../api/assessments";

type Reply = { status?: number; body: unknown } | Error;

const item = (question: typeof F.qFix, over: Partial<ReviewItem> = {}): ReviewItem => ({ question, status: "approved", text: question.question, ...over });
const three = [item(F.qFix), item(F.qWrite), item(F.qSql)];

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

// =============================================================================================================
describe("Preview as student", () => {
  const show = (items: ReviewItem[] = three) => {
    const onClose = vi.fn();
    render(<PreviewModal items={items} onClose={onClose} />);
    return { dialog: screen.getByRole("dialog", { name: "What the student will see" }), onClose };
  };

  it("uses the student theme on the panel only and the new top line", () => {
    const { dialog } = show();
    expect(dialog).toHaveClass("theme-student");
    expect(within(dialog).getByText("This is what the student reads. The editor and timer open when they start.")).toBeInTheDocument();
    expect(within(dialog).queryByText(/comes in a later step|next frames/)).toBeNull();
  });

  it("lists the questions in order with a kind pill, the text and the starter code, and nothing for the recruiter", () => {
    const { dialog } = show([item(F.qSql, { text: "Reworded SQL question." }), item(F.qFix), item(F.qWrite)]);
    const labels = within(dialog).getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
    expect(labels).toEqual(["Question 1", "Question 2", "Question 3"]);
    expect(within(dialog).getAllByText(/^(Fix the bug|Write code)$/).map((p) => p.textContent)).toEqual(["Write code", "Fix the bug", "Write code"]);
    expect(dialog.textContent).toContain("Reworded SQL question.");
    expect(dialog.querySelectorAll(".code__box")).toHaveLength(3);
    expect(dialog.querySelector(".code__box")!.textContent).toContain("-- Write your SQL query here");
    for (const hidden of [/Why this question/, /Only you see this/, /Edited/, /Approve/, /Drop/, /Edit/]) {
      expect(within(dialog).queryByText(hidden)).toBeNull();
    }
    expect(dialog.textContent).not.toContain(F.qFix.why.reason);
    expect(dialog.textContent).not.toContain("SECRET-NOTES");
    expect(within(dialog).getAllByRole("button")).toHaveLength(1);
  });

  it.each([3, 4, 5])("works with %i questions", (n) => {
    const pool = [item(F.qFix), item(F.qWrite), item(F.qSql), item(F.qRedis), item(F.qReplacement)];
    const { dialog } = show(pool.slice(0, n));
    expect(within(dialog).getAllByRole("heading", { level: 3 })).toHaveLength(n);
  });

  it("one very long question scrolls inside the panel and the Close button stays", () => {
    const long = item(F.qFix, { text: `${"A long sentence about the code. ".repeat(200)}` });
    const { dialog, onClose } = show([long, item(F.qWrite), item(F.qSql)]);
    expect(dialog.querySelector(".preview-list")).not.toBeNull();
    expect(dialog).toHaveClass("modal-panel--preview");
    const close = within(dialog).getByRole("button", { name: "Close" });
    expect(dialog.lastElementChild).toBe(close.parentElement); // the foot is outside the scrolling list
    expect(dialog.querySelector(".preview-list")!.contains(close)).toBe(false);
    fireEvent.click(close);
    expect(onClose).toHaveBeenCalled();
  });

  it("shows a question without starter code without a code box", () => {
    const { dialog } = show([item({ ...F.qFix, starter_code: "  \n" }), item(F.qWrite), item(F.qSql)]);
    expect(dialog.querySelectorAll(".code__box")).toHaveLength(2);
  });
});

// =============================================================================================================
describe("Create assessment dialog", () => {
  const CREATED = { assessment_id: "as_9", status: "not_started", student_path: "/student/x", expires_at: "2027-01-01T00:00:00Z",
    time_limit_minutes: 45, question_count: 3, candidate_name: "Priya Raman", job_title: "Data Analyst" };

  function setup(items = three, reply: Reply = { status: 201, body: CREATED }) {
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      void init;
      if (reply instanceof Error) throw reply;
      return new Response(JSON.stringify(reply.body), { status: reply.status ?? 200, headers: { "Content-Type": "application/json" } });
    });
    vi.stubGlobal("fetch", fetchMock);
    const onClose = vi.fn();
    const onDone = vi.fn();
    render(<CreateAssessmentDialog analysisId="j1" name="Priya Raman" jobTitle="Data Analyst" items={items} onClose={onClose} onDone={onDone} />);
    const dialog = screen.getByRole("dialog", { name: "Create assessment" });
    return { fetchMock, onClose, onDone, dialog, time: within(dialog).getByLabelText("Time limit (minutes)") as HTMLInputElement,
      send: () => within(dialog).getByRole("button", { name: /^Create assessment$|^Creating…$/ }) };
  }

  it("shows the summary, the hint, and the default of 15 minutes per question", () => {
    const { dialog, time } = setup();
    expect(within(dialog).getByText("Priya Raman, Data Analyst, 3 questions")).toBeInTheDocument();
    expect(within(dialog).getByText("15 minutes per question. The timer starts when the student presses Start.")).toBeInTheDocument();
    expect(time.value).toBe("45");
    expect(dialog).toHaveClass("theme-student");
    expect(time).toHaveFocus();
  });

  it.each([[4, "60"], [5, "75"]])("the default is 15 x %i = %s", (n, expected) => {
    const pool = [item(F.qFix), item(F.qWrite), item(F.qSql), item(F.qRedis), item(F.qReplacement)];
    expect(setup(pool.slice(0, n)).time.value).toBe(expected);
  });

  it("the steppers move by 5 minutes and stop at the bounds", () => {
    const { dialog, time } = setup();
    fireEvent.click(within(dialog).getByRole("button", { name: "Increase time limit" }));
    expect(time.value).toBe("50");
    fireEvent.click(within(dialog).getByRole("button", { name: "Decrease time limit" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Decrease time limit" }));
    expect(time.value).toBe("40");
    fireEvent.change(time, { target: { value: "7" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Decrease time limit" }));
    expect(time.value).toBe(String(MIN_MINUTES));
    fireEvent.change(time, { target: { value: "298" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Increase time limit" }));
    expect(time.value).toBe(String(MAX_MINUTES));
    fireEvent.change(time, { target: { value: "" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Increase time limit" }));
    expect(time.value).toBe("50"); // from the default when the field was not a number
  });

  it.each(["4", "301", "", "abc", "12.5", "-5", "0"])("%j is refused with a plain message and no request", (value) => {
    const { dialog, time, send, fetchMock } = setup();
    fireEvent.change(time, { target: { value } });
    expect(within(dialog).getByRole("alert")).toHaveTextContent(TIME_ERROR);
    expect(time).toHaveAttribute("aria-invalid", "true");
    expect(send()).toBeDisabled();
    fireEvent.click(send());
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("accepts the bounds", () => {
    expect(parseMinutes("5")).toBe(5);
    expect(parseMinutes(" 300 ")).toBe(300);
    expect(parseMinutes("4")).toBeNull();
    expect(parseMinutes("301")).toBeNull();
  });

  it("sends the approved ids and only the edited text, shows Creating…, and reports the new assessment", async () => {
    const edited = item(F.qWrite, { text: "My edited wording." });
    const reflowed = item(F.qSql, { text: `  ${F.qSql.question.replace(/ /g, "  ")}  ` }); // only whitespace differs: not an edit
    const { fetchMock, time, send, onDone, dialog } = setup([item(F.qFix), edited, reflowed]);
    fireEvent.change(time, { target: { value: "30" } });
    fireEvent.click(send());
    expect(send()).toHaveTextContent("Creating…");
    expect(send()).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeDisabled();
    await act(async () => { await Promise.resolve(); });
    const [url, init] = fetchMock.mock.calls[0];
    expect(new URL(url).pathname).toBe("/api/analyses/j1/assessments");
    expect((init as RequestInit).method).toBe("POST");
    expect(JSON.parse((init as RequestInit).body as string)).toEqual({
      time_limit_minutes: 30,
      questions: [{ id: F.qFix.id }, { id: F.qWrite.id, text: "My edited wording." }, { id: F.qSql.id }],
    });
    await vi.waitFor(() => expect(onDone).toHaveBeenCalledWith("as_9", true));
  });

  it("a 409 assessment_exists goes straight to that assessment", async () => {
    const { send, onDone } = setup(three, { status: 409, body: { error: { code: "assessment_exists", message: "x", retryable: false, assessment_id: "as_old" } } });
    fireEvent.click(send());
    await vi.waitFor(() => expect(onDone).toHaveBeenCalledWith("as_old", false));
  });

  it.each([
    ["too_few_questions", 400, "Choose at least 3 questions."],
    ["bad_time_limit", 400, "The time limit must be 5 to 300 minutes."],
  ])("a %s error is shown in plain words and the dialog stays open", async (code, status, message) => {
    const { send, dialog, onDone } = setup(three, { status, body: { error: { code, message, retryable: false } } });
    fireEvent.click(send());
    await vi.waitFor(() => expect(within(dialog).getByRole("alert")).toHaveTextContent(message));
    expect(onDone).not.toHaveBeenCalled();
    expect(send()).toBeEnabled();
  });

  it("a network failure is shown with the standard title", async () => {
    const { send, dialog } = setup(three, new Error("offline"));
    fireEvent.click(send());
    await vi.waitFor(() => expect(within(dialog).getByRole("alert")).toBeInTheDocument());
    expect(dialog.textContent).toMatch(/server/i);
  });

  it("Cancel and Escape close it; while creating they do nothing", async () => {
    const { dialog, onClose } = setup();
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(onClose).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(2);
    cleanup();
    const busy = setup();
    fireEvent.click(busy.send());
    fireEvent.keyDown(busy.dialog, { key: "Escape" });
    fireEvent.click(screen.getByTestId("modal-dim"));
    expect(busy.onClose).not.toHaveBeenCalled();
  });

  it("keeps Tab inside the dialog", () => {
    const { dialog } = setup();
    const buttons = within(dialog).getAllByRole("button");
    const last = buttons[buttons.length - 1];
    last.focus();
    expect(fireEvent.keyDown(last, { key: "Tab" })).toBe(false);
    expect(document.activeElement).not.toBe(last);
    expect(dialog.contains(document.activeElement)).toBe(true);
  });
});

// =============================================================================================================
describe("the assessment page (created and status)", () => {
  const BASE: AssessmentStatus = {
    assessment_id: "as_1", status: "not_started", student_path: "/student/tok-abcdefghijklmnopqrstuvwxyz0123456789",
    expires_at: new Date(Date.now() + 7 * 86400000).toISOString(), time_limit_minutes: 75, question_count: 5,
    candidate_name: "Priya Raman", job_title: "Frontend Developer (React)", started_at: null, submitted_at: null,
    seconds_left: null, submitted_automatically: false, answers_with_code: 0,
  };

  function open(sequence: (Partial<AssessmentStatus> | Error | { status: number; body: unknown })[], state?: unknown) {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "Date"] });
    let n = 0;
    const fetchMock = vi.fn(async () => {
      const step = sequence[Math.min(n++, sequence.length - 1)];
      if (step instanceof Error) throw step;
      if ("status" in step && "body" in step) return new Response(JSON.stringify(step.body), { status: step.status as number });
      return new Response(JSON.stringify({ ...BASE, ...step }), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(
      <ThemeProvider><MemoryRouter initialEntries={[{ pathname: "/recruiter/assessment/as_1", state }]}><App /></MemoryRouter></ThemeProvider>,
    );
    return fetchMock;
  }
  const setVisibility = (value: "visible" | "hidden") => {
    Object.defineProperty(document, "visibilityState", { value, configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
  };
  afterEach(() => setVisibility("visible"));

  it("right after creation: 'Assessment created', the four rows, the link card, and the two buttons, no status line", async () => {
    open([{}], { created: true });
    await flush();
    expect(screen.getByRole("heading", { level: 1, name: "Assessment created" })).toBeInTheDocument();
    const rows = document.querySelectorAll(".assess-row");
    expect([...rows].map((r) => r.textContent)).toEqual([
      "CandidatePriya Raman", "JobFrontend Developer (React)", "Questions5", "Time limit75 minutes",
    ]);
    expect(screen.queryByText("Results appear here in a later step.")).toBeNull();
    expect(screen.queryByText(/Not started/)).toBeNull();
    expect(screen.getByText("The link works for 7 days and opens one session.")).toBeInTheDocument();
    const open_ = screen.getByRole("link", { name: "Open student view" });
    expect(open_).toHaveAttribute("href", `${window.location.origin}${BASE.student_path}`);
    expect(open_).toHaveAttribute("target", "_blank");
    expect(open_).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.getByRole("button", { name: "Back to review" })).toBeInTheDocument();
  });

  it("the link field is read-only, mono, and holds the full URL", async () => {
    open([{}], { created: true });
    await flush();
    const field = screen.getByRole("textbox", { name: "Student link" }) as HTMLInputElement;
    expect(field).toHaveAttribute("readonly");
    expect(field.value).toBe(`${window.location.origin}/student/tok-abcdefghijklmnopqrstuvwxyz0123456789`);
    expect(field).toHaveClass("t-code");
    expect(document.body.textContent).not.toContain("undefined");
  });

  it("Copy link copies the URL, says Copied for about two seconds, then Copy link again", async () => {
    open([{}], { created: true });
    await flush();
    const write = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", { value: { writeText: write }, configurable: true });
    fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
    await flush();
    expect(write).toHaveBeenCalledWith(`${window.location.origin}${BASE.student_path}`);
    expect(screen.getByRole("button", { name: "Copied" })).toBeInTheDocument();
    await advance(1900);
    expect(screen.getByRole("button", { name: "Copied" })).toBeInTheDocument();
    await advance(200);
    expect(screen.getByRole("button", { name: "Copy link" })).toBeInTheDocument();
  });

  it("when the clipboard fails the text is selected and a quiet line says to press Ctrl+C", async () => {
    open([{}], { created: true });
    await flush();
    Object.defineProperty(navigator, "clipboard", { value: { writeText: vi.fn(async () => { throw new Error("denied"); }) }, configurable: true });
    fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
    await flush();
    expect(screen.getByText("Press Ctrl+C to copy.")).toBeInTheDocument();
    const field = screen.getByRole("textbox", { name: "Student link" }) as HTMLInputElement;
    expect(field).toHaveFocus();
    expect(field.selectionEnd! - field.selectionStart!).toBe(field.value.length);
    expect(screen.getByRole("button", { name: "Copy link" })).toBeInTheDocument();
  });

  it("with no clipboard at all it falls back the same way", async () => {
    open([{}], { created: true });
    await flush();
    Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
    fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
    await flush();
    expect(screen.getByText("Press Ctrl+C to copy.")).toBeInTheDocument();
  });

  it("uses the real number of days from expires_at", () => {
    const now = Date.parse("2026-12-01T10:00:00Z");
    expect(linkDays("2026-12-08T10:00:00Z", now)).toBe(7);
    expect(linkDays("2026-12-04T10:05:00Z", now)).toBe(3);
    expect(linkDays("2026-12-02T09:00:00Z", now)).toBe(1);
    expect(linkDays("2026-11-30T09:00:00Z", now)).toBe(1);
  });

  it("not started (a later visit): the status pill, the waiting line, the later-step line and the link card", async () => {
    open([{}]);
    await flush();
    expect(screen.getByRole("heading", { level: 1, name: "Assessment status" })).toBeInTheDocument();
    expect(screen.getByText("Not started")).toBeInTheDocument();
    expect(screen.getByText("Waiting for the student to open the link.")).toBeInTheDocument();
    expect(screen.getByText("Results appear here in a later step.")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Student link" })).toBeInTheDocument();
    expect(screen.getByRole("main").textContent).not.toMatch(/\bscore\b|correct|wrong|well done/i);
  });

  it("in progress: when it started and about how many minutes are left, in local time", async () => {
    const started = "2026-12-01T10:42:00Z";
    open([{ status: "in_progress", started_at: started, seconds_left: 1810 }]);
    await flush();
    expect(screen.getByText("In progress")).toBeInTheDocument();
    expect(screen.getByText(`Started at ${localTime(started)}. About 31 minutes left.`)).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Student link" })).toBeInTheDocument(); // the link stays until submitted
  });

  it("submitted: the time, no link card, and the automatic line only when the time ran out", async () => {
    const submitted = "2026-12-01T11:20:00Z";
    open([{ status: "submitted", started_at: "2026-12-01T10:00:00Z", submitted_at: submitted, submitted_automatically: false }]);
    await flush();
    expect(screen.getByText("Submitted")).toBeInTheDocument();
    expect(screen.getByText(`Submitted at ${localTime(submitted)}.`)).toBeInTheDocument();
    expect(screen.queryByText(/ran out/)).toBeNull();
    expect(screen.queryByRole("textbox", { name: "Student link" })).toBeNull();
    expect(screen.getByText("Results appear here in a later step.")).toBeInTheDocument();
    cleanup();
    open([{ status: "submitted", started_at: "2026-12-01T10:00:00Z", submitted_at: submitted, submitted_automatically: true }]);
    await flush();
    expect(screen.getByText("The time ran out, so it was submitted automatically.")).toBeInTheDocument();
  });

  it("the status line functions", () => {
    expect(statusLine({ ...BASE, status: "in_progress", started_at: "2026-12-01T10:42:00Z", seconds_left: 30 })).toMatch(/About 1 minute left\.$/);
    expect(statusLine({ ...BASE, status: "not_started" })).toBe("Waiting for the student to open the link.");
    expect(localTime(null)).toBe("");
  });

  it("polls every 20 seconds while visible and stops once submitted", async () => {
    const fetchMock = open([{}, { status: "in_progress", started_at: "2026-12-01T10:42:00Z", seconds_left: 1800 },
      { status: "submitted", submitted_at: "2026-12-01T11:00:00Z" }]);
    await flush();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await advance(ASSESSMENT_POLL_MS - 1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(screen.getByText("In progress")).toBeInTheDocument();
    await advance(ASSESSMENT_POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(screen.getByText("Submitted")).toBeInTheDocument();
    await advance(5 * ASSESSMENT_POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(3); // submitted: no more
  });

  it("stops while the tab is hidden and asks at once when it comes back", async () => {
    const fetchMock = open([{}]);
    await flush();
    setVisibility("hidden");
    await advance(3 * ASSESSMENT_POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    setVisibility("visible");
    await flush();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await advance(ASSESSMENT_POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("a failed poll keeps the last status on screen", async () => {
    open([{}, new Error("offline")]);
    await flush();
    await advance(ASSESSMENT_POLL_MS);
    expect(screen.getByText("Waiting for the student to open the link.")).toBeInTheDocument();
  });

  it("an unknown assessment says so, and a network failure offers a retry", async () => {
    open([{ status: 404, body: { error: { code: "assessment_not_found", message: "x", retryable: false } } }]);
    await flush();
    expect(screen.getByRole("alert")).toHaveTextContent("That assessment was not found.");
    cleanup();
    open([new Error("offline")]);
    await flush();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("Back to review goes to the review that created it, or back in history when that is unknown", async () => {
    window.localStorage.setItem("skillverify.assessment-analysis.as_1", "j1");
    open([{}], { created: true });
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "Back to review" }));
    await flush();
    expect(screen.queryByRole("heading", { name: "Assessment created" })).toBeNull();
  });
});

// =============================================================================================================
describe("the assessment page: grading states", () => {
  const SUBMITTED: AssessmentStatus = {
    assessment_id: "as_1", status: "submitted", student_path: "/student/tok-abcdefghijklmnopqrstuvwxyz0123456789",
    expires_at: new Date(Date.now() + 7 * 86400000).toISOString(), time_limit_minutes: 75, question_count: 5,
    candidate_name: "Priya Raman", job_title: "Frontend Developer (React)", started_at: "2026-12-01T10:00:00Z",
    submitted_at: "2026-12-01T11:20:00Z", seconds_left: null, submitted_automatically: false, answers_with_code: 3,
  };

  /** GET answers walk through ``states``; a POST to grading/retry is recorded and answers ``{started: true}``. */
  function open(states: (string | null | undefined)[], retry: unknown = { started: true, grading_status: "grading" }) {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "Date"] });
    let n = 0;
    const retries: string[] = [];
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        retries.push(url);
        return new Response(JSON.stringify(retry), { status: 202 });
      }
      const state = states[Math.min(n++, states.length - 1)];
      return new Response(JSON.stringify({ ...SUBMITTED, ...(state === undefined ? {} : { grading_status: state }) }), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(
      <ThemeProvider><MemoryRouter initialEntries={["/recruiter/assessment/as_1"]}><App /></MemoryRouter></ThemeProvider>,
    );
    return { fetchMock, retries };
  }

  it.each([
    ["submitted", "Submitted"], ["grading", "Grading"], ["graded", "Graded"], ["grading_incomplete", "Grading incomplete"],
  ])("shows the %s chip", async (state, text) => {
    open([state]);
    await flush();
    expect(document.querySelector(".assess-pill")).toHaveTextContent(new RegExp(`^${text}$`));
    expect(document.querySelector(".assess-pill")).toHaveClass(`assess-pill--${state}`);
  });

  it("an older server without a grading state still shows Submitted", async () => {
    open([undefined]);
    await flush();
    expect(document.querySelector(".assess-pill")).toHaveTextContent(/^Submitted$/);
    expect(screen.queryByRole("button", { name: "Grade again" })).toBeNull();
  });

  it("the Grade again button is only there for Grading incomplete", async () => {
    for (const state of ["submitted", "grading", "graded", null]) {
      open([state]);
      await flush();
      expect(screen.queryByRole("button", { name: "Grade again" })).toBeNull();
      cleanup();
    }
    open(["grading_incomplete"]);
    await flush();
    expect(screen.getByRole("button", { name: "Grade again" })).toBeInTheDocument();
  });

  it("clicking Grade again calls the API and then shows Grading until polling says otherwise", async () => {
    const { fetchMock, retries } = open(["grading_incomplete", "grading", "grading", "graded"]);
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "Grade again" }));
    await flush();
    expect(retries).toEqual(["http://localhost:8000/api/assessments/as_1/grading/retry"]);
    expect(document.querySelector(".assess-pill")).toHaveTextContent(/^Grading$/);
    expect(screen.queryByRole("button", { name: "Grade again" })).toBeNull();
    const calls = fetchMock.mock.calls.length;
    await advance(ASSESSMENT_POLL_MS);
    expect(fetchMock.mock.calls.length).toBe(calls + 1);  // still grading: the page keeps asking every 20 seconds
    await advance(ASSESSMENT_POLL_MS);
    expect(document.querySelector(".assess-pill")).toHaveTextContent(/^Graded$/);
    const after = fetchMock.mock.calls.length;
    await advance(5 * ASSESSMENT_POLL_MS);
    expect(fetchMock.mock.calls.length).toBe(after);  // graded: no more asking
  });

  it("keeps polling while submitted or grading and stops once graded or incomplete", async () => {
    const { fetchMock } = open(["submitted", "grading", "grading_incomplete"]);
    await flush();
    await advance(ASSESSMENT_POLL_MS);
    await advance(ASSESSMENT_POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    await advance(5 * ASSESSMENT_POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("shows no grade, score, verdict or reason", async () => {
    open(["graded"]);
    await flush();
    const text = document.querySelector(".assess")?.textContent ?? "";
    for (const word of [/\bpass\b/i, /\bpartial\b/i, /\bfail/i, /score/i, /verdict/i, /selected/i, /reject/i]) expect(text).not.toMatch(word);
  });
});
