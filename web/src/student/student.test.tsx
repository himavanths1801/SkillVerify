import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../app/App";
import { contrastRatio } from "../lib/contrast";
import studentCss from "../styles/student.css?raw";
import { ThemeProvider } from "../ThemeProvider";
import { ANNOUNCE_AT, LANGUAGE_NAMES, clock, hasCode, kindName, languageName } from "./format";
import { BUSY, CANNOT_RUN, COMPILE_FAILED, CUT, MAX_OUTPUT_CHARS, NOT_RUN, RUN_FAILED, UNREACHABLE } from "./OutputPanel";

// ---- a fake student server behind a mocked fetch ------------------------------------------------------------------
const TOKEN = "tok_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345";
type Reply = { status?: number; body: unknown } | Error;
type Req = { qid?: string; body?: { code?: string; question_id?: string } };
type Routes = Partial<Record<"get" | "start" | "save" | "submit" | "run", (req: Req) => Reply | Promise<Reply>>>;
const ok = (body: unknown): Reply => ({ status: 200, body });
const fail = (status: number, code: string): Reply => ({ status, body: { error: { code, message: "x", retryable: false } } });

const q = (n: number, over: Record<string, unknown> = {}) => ({
  id: `q_${n}`, number: n, kind: n === 1 ? "fix_code" : "write_code", language: ["python", "sql", "jsx"][n - 1], text: `Question text ${n}.`,
  starter_code: ["x = 1\nprint(x)", "-- Write your SQL query here", "// TODO"][n - 1], code: ["x = 1\nprint(x)", "-- Write your SQL query here", "// TODO"][n - 1],
  can_run: false, ...over,
});
const running = (over: Record<string, unknown> = {}, questions = [q(1), q(2), q(3)]) => ({
  state: "in_progress", first_name: "Priya", job_title: "Data Analyst", question_count: questions.length, time_limit_minutes: 45,
  seconds_left: 2535, questions, ...over,
});
const head = { state: "not_started", first_name: "Priya", job_title: "Frontend Developer (React)", question_count: 5, time_limit_minutes: 75 };

function install(routes: Routes = {}) {
  const calls: { method: string; path: string; body?: Req["body"] }[] = [];
  const handlers: Required<Routes> = {
    get: () => ok(running()), start: () => ok(running()), save: () => ok({ saved_at: "x", seconds_left: 2500 }),
    submit: () => ok({ state: "submitted" }), run: () => ok({ status: "unavailable", reason: "disabled" }), ...routes,
  };
  const fake = vi.fn(async (url: string, init?: RequestInit) => {
    const path = new URL(url).pathname;
    const method = (init?.method ?? "GET").toUpperCase();
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    calls.push({ method, path, body });
    const base = `/api/student/${TOKEN}`;
    let reply: Reply | Promise<Reply>;
    const answer = /\/answers\/([^/]+)$/.exec(path);
    if (path === base && method === "GET") reply = handlers.get({});
    else if (path === `${base}/start`) reply = handlers.start({});
    else if (answer && method === "PUT") reply = handlers.save({ qid: decodeURIComponent(answer[1]), body });
    else if (path === `${base}/submit`) reply = handlers.submit({});
    else if (path === `${base}/run`) reply = handlers.run({ body });
    else reply = fail(404, "link_invalid");
    reply = await reply;
    if (reply instanceof Error) throw reply;
    return new Response(JSON.stringify(reply.body), { status: reply.status ?? 200, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fake);
  return { calls, fake, count: (method: string, suffix: string) => calls.filter((c) => c.method === method && c.path.endsWith(suffix)).length };
}

const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(0); });
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

async function open(routes: Routes = {}, url = `/student/${TOKEN}`) {
  const api = install(routes);
  const view = render(
    <ThemeProvider><MemoryRouter initialEntries={[url]}><App /></MemoryRouter></ThemeProvider>,
  );
  await flush();
  return { ...api, view };
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "performance", "Date"] });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const area = (n = 1) => screen.getByRole("textbox", { name: `Code for question ${n}` }) as HTMLTextAreaElement;
const chip = (n: number) => screen.getByRole("button", { name: new RegExp(`^Question ${n}`) });
const typeIn = (value: string, n = 1) => fireEvent.change(area(n), { target: { value } });
const note = () => screen.getAllByRole("status").find((el) => /Saved|Saving|Not saved/.test(el.textContent ?? ""))!.textContent;

// =============================================================================================================
describe("the student theme", () => {
  it("is applied on the student page and only there; the page does not switch to the old student mode", async () => {
    await open();
    expect(screen.getByTestId("student-root")).toHaveClass("theme-student");
    expect(document.body.getAttribute("data-mode")).not.toBe("student");
    cleanup();
    render(<ThemeProvider><MemoryRouter initialEntries={["/recruiter/upload"]}><App /></MemoryRouter></ThemeProvider>);
    expect(document.querySelector(".theme-student")).toBeNull();
  });

  it("is scoped: every rule of student.css is under .theme-student or a class that only the student screens use", () => {
    const css = studentCss.replace(/\/\*[\s\S]*?\*\//g, "");
    const selectors = [...css.matchAll(/(^|\})\s*([^{}@]+)\{/g)].map((m) => m[2].trim()).filter(Boolean);
    const global = selectors.flatMap((list) => list.split(",").map((s) => s.trim()))
      .filter((s) => !s.startsWith(".theme-student") && !/^(0%|50%|100%|from|to)/.test(s));
    const allowed = /^\.(student-|session-|chip|work-|kind-pill|editor|output|submit-|visually-hidden|preview-item__head|modal-panel__foot--gap)/;
    expect(global.filter((s) => !allowed.test(s))).toEqual([]);
    expect(selectors.join(",")).not.toMatch(/(^|,)\s*(html|body|\*)\b|data-mode/);
  });

  it("uses the written colours, and no cream, beige, amber or green", () => {
    for (const hex of ["#E8F2F1", "#FFFFFF", "#D5E4E3", "#E4EEED", "#1B2530", "#566271", "#0F6B6B", "#0B5656", "#E1F0EF", "#8A96A3",
      "#FBE6E3", "#C8564B", "#8F2F28"]) expect(studentCss).toContain(hex);
    for (const hex of ["#FAF6EE", "#FFFDF8", "#E6DFD0", "#F3EEE2", "#DDF0E3", "#2E7D4F", "#F7E4DC", "#C98B7B"]) {
      expect(studentCss.toUpperCase()).not.toContain(hex);
    }
  });

  it("meets WCAG AA for every text and background pair it uses", () => {
    const pairs: [string, string][] = [
      ["#1B2530", "#E8F2F1"], ["#566271", "#E8F2F1"], ["#1B2530", "#FFFFFF"], ["#566271", "#FFFFFF"], ["#0F6B6B", "#FFFFFF"],
      ["#0F6B6B", "#E8F2F1"], ["#FFFFFF", "#0F6B6B"], ["#FFFFFF", "#0B5656"], ["#1B2530", "#E4EEED"], ["#566271", "#E4EEED"],
      ["#0B4B4B", "#E1F0EF"], ["#566271", "#E1F0EF"], ["#1B2530", "#E1F0EF"], ["#8F2F28", "#FBE6E3"], ["#8F2F28", "#FFFFFF"],
      ["#0F6B6B", "#E1F0EF"], ["#566271", "#D5E4E3"],
    ];
    for (const [fg, bg] of pairs) expect(contrastRatio(fg, bg), `${fg} on ${bg}`).toBeGreaterThanOrEqual(4.5);
  });

  it("has visible teal focus rings, no ligatures in code, and a steady timer dot under reduced motion", () => {
    expect(studentCss).toMatch(/\.theme-student button:focus-visible[\s\S]*outline: 2px solid var\(--accent\)/);
    expect(studentCss).toMatch(/font-variant-ligatures: none/);
    expect(studentCss).toMatch(/@media \(prefers-reduced-motion: no-preference\) \{ \.session-timer__dot \{ animation/);
    const outside = studentCss.replace(/@media[^{]*\{[^{}]*\{[^}]*\}\s*\}/g, ""); // without the media queries
    expect(outside).not.toMatch(/animation:/); // so no animation exists outside the no-preference query
    expect(studentCss).toMatch(/\.chip:hover/);
    expect(studentCss).toMatch(/--t-code-size: 15px/);
  });
});

// =============================================================================================================
describe("S5 link problems", () => {
  it.each([
    ["link_invalid", 404, "This link isn't valid."],
    ["link_expired", 410, "This link has expired."],
    ["already_submitted", 409, "This assessment was already submitted."],
  ])("%s shows its sentence and the quiet line", async (code, status, sentence) => {
    await open({ get: () => fail(status, code) });
    expect(screen.getByRole("heading", { level: 1, name: sentence })).toBeInTheDocument();
    expect(screen.getByText("Please contact the person who sent it.")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("a submitted state shows the already-submitted sentence", async () => {
    await open({ get: () => ok({ state: "submitted" }) });
    expect(screen.getByRole("heading", { name: "This assessment was already submitted." })).toBeInTheDocument();
  });

  it("an unknown error code reads like an invalid link", async () => {
    await open({ get: () => fail(500, "something_else") });
    expect(screen.getByRole("heading", { name: "This link isn't valid." })).toBeInTheDocument();
  });

  it("a network failure says so and Try again asks again", async () => {
    let n = 0;
    const api = await open({ get: () => (n++ === 0 ? new Error("offline") : ok(head)) });
    expect(screen.getByRole("heading", { name: "We couldn't reach the server." })).toBeInTheDocument();
    expect(screen.queryByText("Please contact the person who sent it.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await flush();
    expect(screen.getByRole("heading", { name: "Hello Priya" })).toBeInTheDocument();
    expect(api.count("GET", TOKEN)).toBe(2);
  });
});

// =============================================================================================================
describe("S1 start", () => {
  const start = () => screen.getByRole("button", { name: /^Start assessment$|^Starting…$/ });

  it("shows the greeting, the job, the facts and the four lines, and nothing else", async () => {
    await open({ get: () => ok(head) });
    expect(screen.getByRole("heading", { level: 1, name: "Hello Priya" })).toBeInTheDocument();
    expect(screen.getByText("Frontend Developer (React)")).toBeInTheDocument();
    expect(screen.getByText("5 questions")).toBeInTheDocument();
    expect(screen.getByText("75 minutes")).toBeInTheDocument();
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "There is one timer for the whole session. It starts when you press Start.",
      "You can move between questions in any order.",
      "Your code is saved as you type.",
      "You can run Python, JavaScript, C, C++, Java and SQL. Other questions are reviewed from your code.",
    ]);
    expect(screen.getByText("SkillVerify")).toBeInTheDocument();
    expect(screen.queryByRole("banner")).toBeNull();
    expect(screen.getAllByRole("button")).toHaveLength(1);
    expect(screen.queryByText(/seconds|timer started/i)).toBeNull();
  });

  it("greets without a name when there is none, and omits a missing job title", async () => {
    await open({ get: () => ok({ ...head, first_name: null, job_title: null }) });
    expect(screen.getByRole("heading", { level: 1, name: "Hello" })).toBeInTheDocument();
  });

  it("Start calls the server once, shows Starting… disabled, and opens the answering screen", async () => {
    let release: (reply: Reply) => void = () => {};
    const pending = new Promise<Reply>((resolve) => { release = resolve; });
    const api = await open({ get: () => ok(head), start: () => pending });
    fireEvent.click(start());
    fireEvent.click(start()); // a double click
    await flush();
    expect(start()).toBeDisabled();
    expect(start()).toHaveTextContent("Starting…");
    expect(api.count("POST", "/start")).toBe(1);
    release(ok(running()));
    await flush();
    expect(area(1)).toBeInTheDocument();
    expect(api.count("POST", "/start")).toBe(1);
  });

  it.each([["link_expired", 410, "This link has expired."], ["already_submitted", 409, "This assessment was already submitted."]])(
    "a %s answer to Start shows that sentence", async (code, status, sentence) => {
      await open({ get: () => ok(head), start: () => fail(status, code) });
      fireEvent.click(start());
      await flush();
      expect(screen.getByRole("heading", { name: sentence })).toBeInTheDocument();
    });

  it("a network failure on Start says so and lets the student try again", async () => {
    let n = 0;
    await open({ get: () => ok(head), start: () => (n++ === 0 ? new Error("offline") : ok(running())) });
    fireEvent.click(start());
    await flush();
    expect(screen.getByRole("alert")).toHaveTextContent("We couldn't reach the server");
    expect(start()).toBeEnabled();
    fireEvent.click(start());
    await flush();
    expect(area(1)).toBeInTheDocument();
  });
});

// =============================================================================================================
describe("S2 answering: layout, chips and questions", () => {
  it("shows the bar, the chips, the question card, the editor header and the bottom row", async () => {
    await open();
    expect(screen.getByText("SkillVerify")).toBeInTheDocument();
    expect(screen.getByRole("timer")).toHaveTextContent("42:15 left");
    expect(note()).toBe("Saved");
    expect(within(screen.getByRole("navigation", { name: "Questions" })).getAllByRole("button")).toHaveLength(3);
    expect(screen.getByText("Question 1")).toBeInTheDocument();
    expect(screen.getByText("Fix the bug")).toBeInTheDocument();
    expect(screen.getByText("Question text 1.")).toBeInTheDocument();
    expect(screen.getByText("Python")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reset to starter code" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Submit all answers" })).toBeInTheDocument();
    expect(chip(1)).toHaveAttribute("aria-current", "step");
    expect(chip(2)).not.toHaveAttribute("aria-current");
    expect(area(1).value).toBe("x = 1\nprint(x)");
  });

  it("uses the kind labels and the one language map", () => {
    expect(kindName("fix_code")).toBe("Fix the bug");
    expect(kindName("write_code")).toBe("Write code");
    expect(LANGUAGE_NAMES).toEqual({
      python: "Python", javascript: "JavaScript", typescript: "TypeScript", jsx: "JavaScript (React)", tsx: "TypeScript (React)",
      java: "Java", c: "C", cpp: "C++", sql: "SQL", html: "HTML", css: "CSS", other: "Code",
    });
    expect(languageName("cobol")).toBe("Code");
  });

  it("the editor header uses the language map for every tag", async () => {
    for (const [tag, name] of Object.entries(LANGUAGE_NAMES)) {
      await open({ get: () => ok(running({}, [q(1, { language: tag }), q(2), q(3)])) });
      expect(document.querySelector(".work-editor__lang")!.textContent).toBe(name);
      cleanup();
    }
  });

  it("Previous and Next and the chips switch questions and nothing is lost", async () => {
    await open();
    typeIn("typed in one");
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByText("Question text 2.")).toBeInTheDocument();
    expect(screen.getByText("SQL")).toBeInTheDocument();
    expect(screen.getByText("Write code")).toBeInTheDocument();
    expect(area(2).value).toBe("-- Write your SQL query here");
    typeIn("select 1", 2);
    fireEvent.click(chip(3));
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    expect(screen.getByText("JavaScript (React)")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    expect(area(2).value).toBe("select 1");
    fireEvent.click(chip(1));
    expect(area(1).value).toBe("typed in one");
  });

  it("a chip shows a dot only when the code differs from the starter, a white dot on the current one", async () => {
    await open();
    expect(screen.queryAllByTestId("chip-dot")).toHaveLength(0);
    typeIn("x = 2");
    expect(within(chip(1)).getByTestId("chip-dot")).toBeInTheDocument();
    expect(chip(1)).toHaveClass("chip--current");
    expect(studentCss).toMatch(/\.chip--current \.chip__dot \{ background: #FFFFFF/);
    expect(within(chip(2)).queryByTestId("chip-dot")).toBeNull();
    typeIn("x = 1\nprint(x)"); // back to the starter: no dot
    expect(screen.queryAllByTestId("chip-dot")).toHaveLength(0);
    typeIn("   ");
    expect(screen.queryAllByTestId("chip-dot")).toHaveLength(0); // blank is not code
  });

  it("hasCode is true only for non-blank code that differs from the starter", () => {
    expect(hasCode({ starter_code: "a" }, "a")).toBe(false);
    expect(hasCode({ starter_code: "a" }, "")).toBe(false);
    expect(hasCode({ starter_code: "a" }, "b")).toBe(true);
  });

  it("shows the question text safely: paragraphs, inline code, lists, and a script tag stays text", async () => {
    const text = "Fix `_dim` here.\n\n1. First\n2. Second\n\n<script>window.hacked = 1</script> and <b>bold</b>";
    await open({ get: () => ok(running({}, [q(1, { text }), q(2), q(3)])) });
    expect(document.querySelector(".work-question code")!.textContent).toBe("_dim");
    expect(document.querySelectorAll(".work-question ol li")).toHaveLength(2);
    expect(screen.getByText(/<script>window.hacked = 1<\/script> and <b>bold<\/b>/)).toBeInTheDocument();
    expect(document.querySelector(".work-question script")).toBeNull();
    expect(document.querySelector(".work-question b")).toBeNull();
    expect((window as unknown as { hacked?: number }).hacked).toBeUndefined();
  });

  it("a refresh loads the saved code from the server payload", async () => {
    await open({ get: () => ok(running({}, [q(1, { code: "saved earlier" }), q(2), q(3)])) });
    expect(area(1).value).toBe("saved earlier");
    expect(within(chip(1)).getByTestId("chip-dot")).toBeInTheDocument();
  });
});

// =============================================================================================================
describe("S2 the editor", () => {
  it("has a line-number gutter that follows the text, a label, and no browser help", async () => {
    await open();
    expect(document.querySelectorAll(".editor__no")).toHaveLength(2);
    typeIn("a\nb\nc\nd");
    expect(document.querySelectorAll(".editor__no")).toHaveLength(4);
    expect(area()).toHaveAttribute("spellcheck", "false");
    expect(area()).toHaveAttribute("autocorrect", "off");
    expect(area()).toHaveAttribute("autocapitalize", "off");
    expect(area()).toHaveAttribute("wrap", "off");
    expect(document.querySelector(".editor__gutter")).toHaveAttribute("aria-hidden", "true");
  });

  it("highlights the line the caret is on", async () => {
    await open();
    typeIn("a\nb\nc");
    area().setSelectionRange(4, 4);
    fireEvent.keyUp(area(), { key: "ArrowDown" });
    expect(screen.getByTestId("editor-line").style.transform).toBe("translateY(52px)");
    fireEvent.scroll(area());
  });

  it("Tab inserts four spaces at the caret and keeps focus", async () => {
    await open();
    typeIn("ab");
    area().focus();
    area().setSelectionRange(1, 1);
    const prevented = !fireEvent.keyDown(area(), { key: "Tab" });
    expect(prevented).toBe(true);
    expect(area().value).toBe("a    b");
    expect(area().selectionStart).toBe(5);
    expect(area()).toHaveFocus();
  });

  it("Tab replaces a selection with four spaces", async () => {
    await open();
    typeIn("hello");
    area().setSelectionRange(1, 4);
    fireEvent.keyDown(area(), { key: "Tab" });
    expect(area().value).toBe("h    o");
  });

  it("Escape then Tab leaves the editor (not prevented); the next Tab indents again", async () => {
    await open();
    typeIn("ab");
    fireEvent.keyDown(area(), { key: "Escape" });
    expect(fireEvent.keyDown(area(), { key: "Tab" })).toBe(true); // not default-prevented: focus moves on
    expect(area().value).toBe("ab");
    expect(fireEvent.keyDown(area(), { key: "Tab" })).toBe(false);
    expect(area().value).toContain("    ");
  });

  it("another key after Escape cancels the way out; Shift+Tab and Ctrl+Tab are left to the browser", async () => {
    await open();
    typeIn("ab");
    fireEvent.keyDown(area(), { key: "Escape" });
    fireEvent.keyDown(area(), { key: "a" });
    expect(fireEvent.keyDown(area(), { key: "Tab" })).toBe(false);
    expect(fireEvent.keyDown(area(), { key: "Tab", shiftKey: true })).toBe(true);
    expect(fireEvent.keyDown(area(), { key: "Tab", ctrlKey: true })).toBe(true);
  });
});

// =============================================================================================================
describe("S2 reset to starter code", () => {
  it("asks first; Cancel keeps the code, Reset restores the starter code and saves it", async () => {
    const api = await open();
    typeIn("my own work");
    await advance(800); // saved: the server now has the student's code
    fireEvent.click(screen.getByRole("button", { name: "Reset to starter code" }));
    const dialog = screen.getByRole("dialog", { name: "Reset to the starter code?" });
    expect(dialog).toHaveTextContent("Your changes to this question will be lost.");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(area().value).toBe("my own work");
    fireEvent.click(screen.getByRole("button", { name: "Reset to starter code" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Reset" }));
    expect(area().value).toBe("x = 1\nprint(x)");
    await advance(800);
    expect(api.calls.filter((c) => c.method === "PUT").pop()!.body).toEqual({ code: "x = 1\nprint(x)" });
  });
});

// =============================================================================================================
describe("S2 output panel", () => {
  const runnable = (over: Record<string, unknown> = {}) => ({ get: () => ok(running({}, [q(1, { can_run: true }), q(2), q(3)])), ...over });
  const run = () => screen.getByRole("button", { name: "Run" });
  const press = async () => { fireEvent.click(run()); await flush(); };
  const result = (over: Record<string, unknown> = {}) =>
    ok({ status: "ok", stdout: "", stderr: "", exit_code: 0, seconds: 0.2, truncated: false, ...over });
  const panel = () => document.querySelector(".output")!;
  const shown = () => document.querySelector(".output__text")!.textContent;
  const red = () => panel().classList.contains("output--error");

  it("(e) a question that cannot run disables Run and says so; the label is OUTPUT", async () => {
    await open();
    expect(run()).toBeDisabled();
    expect(screen.getByText(CANNOT_RUN)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Output" })).toHaveClass("t-label");
    expect(screen.queryByText(NOT_RUN)).toBeNull();
  });

  it("(a) not run yet", async () => {
    await open(runnable());
    expect(run()).toBeEnabled();
    expect(screen.getByText(NOT_RUN)).toBeInTheDocument();
  });

  it("(b) running (Run disabled, only one request), then (c) the output and the time", async () => {
    let release: (reply: Reply) => void = () => {};
    const api = await open(runnable({ run: () => new Promise<Reply>((resolve) => { release = resolve; }) }));
    fireEvent.click(run());
    await flush();
    expect(screen.getByText(/Running\.\.\./)).toBeInTheDocument();
    expect(run()).toBeDisabled();
    fireEvent.click(run());
    fireEvent.keyDown(area(), { key: "Enter", ctrlKey: true });
    await flush();
    expect(api.count("POST", "/run")).toBe(1);
    release(result({ stdout: "1\n2" }));
    await flush();
    expect(shown()).toBe("1\n2");
    expect(screen.getByText("Ran in 0.2 s")).toBeInTheDocument();
    expect(panel()).toHaveClass("output--ran");
    expect(run()).toBeEnabled();
    expect(api.calls.find((c) => c.path.endsWith("/run"))!.body).toEqual({ question_id: "q_1", code: "x = 1\nprint(x)" });
  });

  it("the request carries the text in the editor now, not the saved text", async () => {
    const api = await open(runnable({ run: () => result() }));
    typeIn("print('typed just now')");
    await press();
    expect(api.calls.find((c) => c.path.endsWith("/run"))!.body).toEqual({ question_id: "q_1", code: "print('typed just now')" });
  });

  it("ok with stderr: the output first, then the stderr muted, then the time", async () => {
    await open(runnable({ run: () => result({ stdout: "out", stderr: "a warning" }) }));
    await press();
    const texts = [...document.querySelectorAll(".output__text")];
    expect(texts.map((t) => t.textContent)).toEqual(["out", "a warning"]);
    expect(texts[1]).toHaveClass("output__quiet");
    expect(texts[0]).not.toHaveClass("output__quiet");
    expect(screen.getByText("Ran in 0.2 s")).toBeInTheDocument();
    expect(red()).toBe(false);
  });

  it("ok with nothing printed says so", async () => {
    await open(runnable({ run: () => result() }));
    await press();
    expect(screen.getByText("The code ran and printed nothing.")).toBeInTheDocument();
    expect(document.querySelector(".output__text")).toBeNull();
    expect(screen.getByText("Ran in 0.2 s")).toBeInTheDocument();
  });

  it("(d) an error is light red with the stdout above the stderr and the fixed sentence", async () => {
    await open(runnable({ run: () => result({ status: "error", stdout: "before", stderr: "SyntaxError: Unexpected token ')'", exit_code: 1 }) }));
    await press();
    expect(red()).toBe(true);
    expect([...document.querySelectorAll(".output__text")].map((t) => t.textContent)).toEqual(["before", "SyntaxError: Unexpected token ')'"]);
    expect(screen.getByText(RUN_FAILED)).toBeInTheDocument();
    expect(screen.queryByText(/Ran in/)).toBeNull();
  });

  it("a compile failure is light red with the compiler text and its own sentence", async () => {
    const message = "/tmp/src.c:2:11: error: expected ';' before '}' token";
    await open(runnable({ run: () => result({ status: "error", stderr: message, exit_code: null, phase: "compile" }) }));
    await press();
    expect(red()).toBe(true);
    expect(shown()).toBe(message);
    expect(screen.getByText("The code could not be compiled. See the message above.")).toBeInTheDocument();
    expect(COMPILE_FAILED).toBe("The code could not be compiled. See the message above.");
    expect(screen.queryByText(RUN_FAILED)).toBeNull();
    expect(screen.queryByText(/Ran in/)).toBeNull();
  });

  it("an error in the run phase keeps the old sentence, with or without a phase field", async () => {
    let reply = result({ status: "error", stderr: "Segmentation fault", exit_code: 139, phase: "run" });
    await open(runnable({ run: () => reply }));
    await press();
    expect(screen.getByText(RUN_FAILED)).toBeInTheDocument();
    expect(screen.queryByText(COMPILE_FAILED)).toBeNull();
    reply = result({ status: "error", stderr: "boom", exit_code: 1 });
    await press();
    expect(screen.getByText(RUN_FAILED)).toBeInTheDocument();
    reply = result({ status: "timeout", stderr: "The run took longer than 13 seconds and was stopped.", phase: "run" });
    await press();
    expect(screen.getByText(RUN_FAILED)).toBeInTheDocument();
    reply = result({ stdout: "fine", phase: "run" });
    await press();
    expect(screen.queryByText(RUN_FAILED)).toBeNull();
  });

  it("C, C++ and Java questions get their labels and can be run like the others", async () => {
    const api = await open({ get: () => ok(running({}, [q(1, { language: "c", can_run: true }), q(2, { language: "cpp", can_run: true }), q(3, { language: "java", can_run: true })])),
                             run: () => result({ stdout: "hello" }) });
    const labels: string[] = [];
    for (const n of [1, 2, 3]) {
      fireEvent.click(chip(n));
      labels.push(document.querySelector(".work-editor__lang")!.textContent!);
      await press();
      expect(shown()).toBe("hello");
    }
    expect(labels).toEqual(["C", "C++", "Java"]);
    expect(api.count("POST", "/run")).toBe(3);
  });

  // ---- SQL: the tables next to the question and the result grid ---------------------------------------------------
  const TABLES = [
    { name: "customers", columns: [{ name: "id", type: "INTEGER" }, { name: "name", type: "TEXT" }, { name: "city", type: "" }],
      preview_rows: [[1, "Asha", "Pune"], [2, "Ben", null], [3, "Chen", "Lima"]] },
    { name: "orders", columns: [{ name: "id", type: "INTEGER" }, { name: "total", type: "REAL" }], preview_rows: [[1, 25.5], [2, 10]] },
  ];
  const sqlQuestions = (over: Record<string, unknown> = {}) => [
    q(1), q(2, { can_run: true, sample_tables: TABLES, ...over }), q(3),
  ];
  const sqlOpen = (reply: Reply = result({ result_table: { columns: ["id"], rows: [[1]], rows_total: 1, truncated: false, changes: null } })) =>
    open({ get: () => ok(running({}, sqlQuestions())), run: () => reply });
  const grid = () => document.querySelector(".output__grid")!;
  const cellsOf = (row: number) => [...grid().querySelectorAll("tbody tr")[row].querySelectorAll("td")].map((td) => td.textContent);

  it("the tables section sits under the question text, open by default, one card per table with columns, rows and the note", async () => {
    await sqlOpen();
    fireEvent.click(chip(2));
    const section = screen.getByRole("region", { name: "Tables you can query" });
    expect(section.closest(".work-question")).not.toBeNull();
    expect(within(section).getByRole("button", { name: /Tables you can query/ })).toHaveAttribute("aria-expanded", "true");
    const cards = within(section).getAllByRole("region", { name: /^Table / });
    expect(cards.map((c) => c.querySelector(".sample-card__name")!.textContent)).toEqual(["customers", "orders"]);
    expect(cards[0].querySelector(".sample-card__cols")!.textContent).toBe("id INTEGERname TEXTcity");
    expect([...cards[0].querySelectorAll("thead th")].map((th) => th.textContent)).toEqual(["id", "name", "city"]);
    expect([...cards[0].querySelectorAll("tbody tr")[1].querySelectorAll("td")].map((td) => td.textContent)).toEqual(["2", "Ben", "NULL"]);
    expect(cards[0].querySelector(".sample-null")!.textContent).toBe("NULL");
    expect(within(cards[1]).getByText("Showing the first 5 rows.")).toBeInTheDocument();
    expect(within(cards[1]).getByText("25.5")).toBeInTheDocument();
  });

  it("the tables section collapses and opens again, and a question without tables has none", async () => {
    await sqlOpen();
    expect(screen.queryByRole("region", { name: "Tables you can query" })).toBeNull(); // question 1 has none
    fireEvent.click(chip(2));
    const toggle = screen.getByRole("button", { name: /Tables you can query/ });
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("customers")).toBeNull();
    fireEvent.click(toggle);
    expect(screen.getByText("customers")).toBeInTheDocument();
    fireEvent.click(chip(3));
    expect(screen.queryByRole("region", { name: "Tables you can query" })).toBeNull();
  });

  it("table and column names and cells that look like HTML are shown as text", async () => {
    const tables = [{ name: 'x"><b>bold</b>', columns: [{ name: "<i>a</i>", type: "TEXT" }], preview_rows: [["<img src=x onerror=alert(1)>"]] }];
    await open({ get: () => ok(running({}, sqlQuestions({ sample_tables: tables }))) });
    fireEvent.click(chip(2));
    const section = screen.getByRole("region", { name: "Tables you can query" });
    expect(section.querySelector("b, i, img")).toBeNull();
    expect(section.textContent).toContain('x"><b>bold</b>');
    expect(section.textContent).toContain("<img src=x onerror=alert(1)>");
  });

  it("a SQL result is a grid with headers, rows, dimmed NULL, the row count and the time", async () => {
    await sqlOpen(result({ result_table: { columns: ["id", "name"], rows: [[1, "Asha"], [2, null]], rows_total: 2, truncated: false, changes: null } }));
    fireEvent.click(chip(2));
    await press();
    expect([...grid().querySelectorAll("th")].map((th) => th.textContent)).toEqual(["id", "name"]);
    expect(cellsOf(0)).toEqual(["1", "Asha"]);
    expect(cellsOf(1)).toEqual(["2", "NULL"]);
    expect(grid().querySelector(".sample-null")!.textContent).toBe("NULL");
    expect(screen.getByText("2 rows")).toBeInTheDocument();
    expect(screen.getByText(/^Ran in /)).toBeInTheDocument();
    expect(screen.queryByText("The code ran and printed nothing.")).toBeNull();
    expect(red()).toBe(false);
    expect(screen.getByRole("region", { name: "Query result" })).toHaveAttribute("tabindex", "0");
  });

  it("one row says 1 row, an empty result says 0 rows, and a cut result says how many were shown", async () => {
    const one = { columns: ["n"], rows: [[7]], rows_total: 1, truncated: false, changes: null };
    await sqlOpen(result({ result_table: one }));
    fireEvent.click(chip(2));
    await press();
    expect(screen.getByText("1 row")).toBeInTheDocument();
    cleanup();
    await sqlOpen(result({ result_table: { ...one, rows: [], rows_total: 0 } }));
    fireEvent.click(chip(2));
    await press();
    expect(screen.getByText("0 rows")).toBeInTheDocument();
    expect([...grid().querySelectorAll("th")].map((th) => th.textContent)).toEqual(["n"]);
    expect(grid().querySelectorAll("tbody tr")).toHaveLength(0);
    cleanup();
    await sqlOpen(result({ result_table: { ...one, rows: [[1], [2]], rows_total: 500, truncated: true } }));
    fireEvent.click(chip(2));
    await press();
    expect(screen.getByText("Showing the first 2 of 500 rows.")).toBeInTheDocument();
    expect(screen.queryByText("500 rows")).toBeNull();
  });

  it("HTML-looking cells and headers in a result are text", async () => {
    await sqlOpen(result({ result_table: { columns: ["<b>h</b>"], rows: [["<script>alert(1)</script>"], ["<u>x</u>"]], rows_total: 2, truncated: false, changes: null } }));
    fireEvent.click(chip(2));
    await press();
    expect(grid().querySelector("script, u, b")).toBeNull();
    expect(grid().textContent).toContain("<script>alert(1)</script>");
    expect(grid().querySelector("th")!.textContent).toBe("<b>h</b>");
  });

  it("a statement without rows shows its one-line message and no grid", async () => {
    await sqlOpen(result({ stdout: "OK. 3 rows changed.", result_table: null }));
    fireEvent.click(chip(2));
    await press();
    expect(shown()).toBe("OK. 3 rows changed.");
    expect(document.querySelector(".output__grid")).toBeNull();
    expect(red()).toBe(false);
  });

  it("a SQL error uses the light red error state with the SQLite message; a timeout and a busy runner use the usual notes", async () => {
    await sqlOpen(result({ status: "error", stderr: 'near "SELEC": syntax error\n', exit_code: 1, result_table: null }));
    fireEvent.click(chip(2));
    await press();
    expect(red()).toBe(true);
    expect(shown()).toBe('near "SELEC": syntax error\n');
    expect(screen.getByText(RUN_FAILED)).toBeInTheDocument();
    expect(document.querySelector(".output__grid")).toBeNull();
    cleanup();
    await sqlOpen(result({ status: "timeout", stderr: "The run took longer than 10 seconds and was stopped.", exit_code: null, result_table: null }));
    fireEvent.click(chip(2));
    await press();
    expect(red()).toBe(true);
    cleanup();
    await sqlOpen(ok({ status: "busy" }));
    fireEvent.click(chip(2));
    await press();
    expect(screen.getByText(BUSY)).toBeInTheDocument();
  });

  it("an empty SQL submission answers with the short error", async () => {
    await sqlOpen(result({ status: "error", stderr: "There is no SQL to run.", exit_code: null, result_table: null }));
    fireEvent.click(chip(2));
    await press();
    expect(shown()).toBe("There is no SQL to run.");
    expect(red()).toBe(true);
  });

  it("Run works for the SQL question like for the others, and the editor stays a plain textarea", async () => {
    const api = await sqlOpen();
    fireEvent.click(chip(2));
    expect(run()).toBeEnabled();
    expect(document.querySelector(".work-editor__lang")!.textContent).toBe("SQL");
    expect(area(2).tagName).toBe("TEXTAREA");
    typeIn("SELECT 1", 2);
    fireEvent.keyDown(area(2), { key: "Enter", ctrlKey: true });
    await flush();
    expect(api.count("POST", "/run")).toBe(1);
    expect(api.calls.find((c) => c.path.endsWith("/run"))!.body).toEqual({ question_id: "q_2", code: "SELECT 1" });
  });

  it("a non-SQL run is unchanged: no grid, the same sentences", async () => {
    await open(runnable({ run: () => result({ stdout: "hi\n" }) }));
    await press();
    expect(shown()).toBe("hi\n");
    expect(document.querySelector(".output__grid")).toBeNull();
  });

  it("a timeout is shown like an error, with the message from the server", async () => {
    const stderr = "The run took longer than 10 seconds and was stopped.";
    await open(runnable({ run: () => result({ status: "timeout", stderr, exit_code: null, seconds: 10.1 }) }));
    await press();
    expect(red()).toBe(true);
    expect(shown()).toBe(stderr);
    expect(screen.getByText(RUN_FAILED)).toBeInTheDocument();
    expect(screen.queryByText(/Ran in/)).toBeNull();
  });

  it("a cut output adds the muted line, for a run that ended and for one that failed", async () => {
    let reply = result({ stdout: "lots", truncated: true });
    await open(runnable({ run: () => reply }));
    await press();
    expect(screen.getByText(CUT)).toHaveClass("output__quiet");
    reply = result({ status: "error", stdout: "lots", stderr: "stopped", truncated: true, exit_code: null });
    await press();
    expect(screen.getByText(CUT)).toBeInTheDocument();
    expect(red()).toBe(true);
    reply = result({ stdout: "short" });
    await press();
    expect(screen.queryByText(CUT)).toBeNull();
  });

  it("keeps the 20000-character cap in the page too", async () => {
    await open(runnable({ run: () => result({ stdout: "x".repeat(25_000), stderr: "e".repeat(30_000) }) }));
    await press();
    const texts = [...document.querySelectorAll(".output__text")].map((t) => t.textContent!.length);
    expect(texts).toEqual([MAX_OUTPUT_CHARS, MAX_OUTPUT_CHARS]);
    expect(MAX_OUTPUT_CHARS).toBe(20_000);
    expect(screen.getByText(CUT)).toBeInTheDocument();
  });

  it("output is plain text: markup in it is never turned into elements", async () => {
    const evil = "<script>window.__pwned = 1</script><b>bold</b><img src=x onerror=alert(1)>";
    await open(runnable({ run: () => result({ stdout: evil, stderr: "<i>err</i>" }) }));
    await press();
    expect(shown()).toBe(evil);
    expect(panel().querySelector("script, b, img, i")).toBeNull();
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
  });

  it("busy, wait and limit are quiet notes, never red, and the next real result replaces them", async () => {
    let reply = result({ stdout: "first run" });
    await open(runnable({ run: () => reply }));
    await press();
    reply = ok({ status: "busy" });
    await press();
    expect(screen.getByText("The runner is busy. Try again in a moment.")).toHaveClass("output__note");
    expect(red()).toBe(false);
    expect(screen.queryByText("first run")).toBeNull();
    reply = ok({ status: "wait", retry_after_seconds: 2 });
    await press();
    expect(screen.getByText("Please wait 2 seconds before running again.")).toBeInTheDocument();
    expect(screen.queryByText("The runner is busy. Try again in a moment.")).toBeNull();
    reply = ok({ status: "wait", retry_after_seconds: 1 });
    await press();
    expect(screen.getByText("Please wait 1 second before running again.")).toBeInTheDocument();
    reply = ok({ status: "limit" });
    await press();
    expect(screen.getByText("You have used all runs for this session.")).toBeInTheDocument();
    expect(red()).toBe(false);
    expect(run()).toBeEnabled();
    reply = result({ stdout: "later" });
    await press();
    expect(shown()).toBe("later");
    expect(screen.queryByText("You have used all runs for this session.")).toBeNull();
  });

  it("a note after an error is not red, and a note replaces the hint", async () => {
    await open(runnable({ run: () => ok({ status: "busy" }) }));
    await press();
    expect(screen.getByText(BUSY)).toBeInTheDocument();
    expect(screen.queryByText(NOT_RUN)).toBeNull();
    expect(document.querySelector(".output__text")).toBeNull();
  });

  it("only error and timeout use the light red look", async () => {
    let reply: Reply = result();
    await open(runnable({ run: () => reply }));
    const looks: Record<string, boolean> = {};
    for (const [name, answer] of [
      ["ok", result()], ["error", result({ status: "error", stderr: "x" })], ["timeout", result({ status: "timeout", stderr: "x" })],
      ["busy", ok({ status: "busy" })], ["wait", ok({ status: "wait", retry_after_seconds: 3 })], ["limit", ok({ status: "limit" })],
      ["offline", new Error("offline")],
    ] as [string, Reply][]) {
      reply = answer;
      await press();
      looks[name] = red();
    }
    expect(looks).toEqual({ ok: false, error: true, timeout: true, busy: false, wait: false, limit: false, offline: false });
  });

  it("`unavailable` and `not_runnable` show the cannot-run note and disable Run", async () => {
    for (const status of ["unavailable", "not_runnable"]) {
      const { view } = await open(runnable({ run: () => ok({ status, reason: "docker_not_running" }) }));
      await press();
      expect(screen.getByText(CANNOT_RUN)).toBeInTheDocument();
      expect(run()).toBeDisabled();
      expect(red()).toBe(false);
      view.unmount();
    }
  });

  it("a network failure is a quiet note, and the other questions are unaffected", async () => {
    await open(runnable({ run: () => new Error("offline") }));
    await press();
    expect(screen.getByText("We couldn't reach the server. Try again.")).toBeInTheDocument();
    expect(red()).toBe(false);
    expect(run()).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByText(CANNOT_RUN)).toBeInTheDocument();
  });

  it("any other failure of the run call gets the same quiet note", async () => {
    await open(runnable({ run: () => fail(413, "answer_too_large") }));
    await press();
    expect(screen.getByText(UNREACHABLE)).toBeInTheDocument();
    expect(red()).toBe(false);
  });

  it("each question keeps its own output, and editing the code does not clear it", async () => {
    await open({ get: () => ok(running({}, [q(1, { can_run: true }), q(2, { can_run: true }), q(3)])), run: () => result({ stdout: "one" }) });
    await press();
    fireEvent.click(chip(2));
    expect(screen.getByText(NOT_RUN)).toBeInTheDocument();
    fireEvent.click(chip(1));
    expect(shown()).toBe("one");
    typeIn("print('changed')");
    expect(shown()).toBe("one");
    expect(screen.getByText("Ran in 0.2 s")).toBeInTheDocument();
  });

  it("a run that is still going when the student moves on lands on its own question", async () => {
    let release: (reply: Reply) => void = () => {};
    await open({ get: () => ok(running({}, [q(1, { can_run: true }), q(2, { can_run: true }), q(3)])),
                 run: () => new Promise<Reply>((resolve) => { release = resolve; }) });
    fireEvent.click(run());
    await flush();
    fireEvent.click(chip(2));
    expect(screen.getByText(NOT_RUN)).toBeInTheDocument();
    expect(run()).toBeEnabled(); // question 2 is not running
    release(result({ stdout: "for question one" }));
    await flush();
    expect(screen.getByText(NOT_RUN)).toBeInTheDocument();
    fireEvent.click(chip(1));
    expect(shown()).toBe("for question one");
  });

  it("a 'time is up' answer to a run uses the usual time-up flow", async () => {
    const api = await open(runnable({ run: () => fail(409, "time_is_up") }));
    await press();
    await flush();
    expect(api.count("POST", "/submit")).toBe(1);
    expect(screen.getByRole("heading", { name: "Your answers have been submitted." })).toBeInTheDocument();
  });

  it("an 'already submitted' answer to a run goes to the last screen", async () => {
    await open(runnable({ run: () => fail(409, "already_submitted") }));
    await press();
    expect(screen.getByRole("heading", { name: "Your answers have been submitted." })).toBeInTheDocument();
  });

  it("Run is disabled, and Ctrl+Enter does nothing, while the submit dialog is open", async () => {
    const api = await open(runnable({ run: () => result() }));
    fireEvent.click(screen.getByRole("button", { name: "Submit all answers" }));
    expect(run()).toBeDisabled();
    fireEvent.keyDown(area(), { key: "Enter", ctrlKey: true });
    await flush();
    expect(api.count("POST", "/run")).toBe(0);
    fireEvent.click(screen.getByRole("button", { name: "Keep working" }));
    expect(run()).toBeEnabled();
  });

  it("Ctrl+Enter and Cmd+Enter run the code when Run is enabled, and add no new line", async () => {
    const api = await open(runnable({ run: () => result() }));
    expect(fireEvent.keyDown(area(), { key: "Enter", ctrlKey: true })).toBe(false); // preventDefault was called
    await flush();
    expect(api.count("POST", "/run")).toBe(1);
    fireEvent.keyDown(area(), { key: "Enter", metaKey: true });
    await flush();
    expect(api.count("POST", "/run")).toBe(2);
    expect(fireEvent.keyDown(area(), { key: "Enter" })).toBe(true); // a plain Enter is left alone
    await flush();
    expect(api.count("POST", "/run")).toBe(2);
    expect(run()).toHaveAttribute("aria-keyshortcuts", "Control+Enter Meta+Enter");
  });

  it("Ctrl+Enter does nothing when the question cannot be run, and Tab and Escape still behave", async () => {
    const api = await open();
    fireEvent.keyDown(area(), { key: "Enter", ctrlKey: true });
    await flush();
    expect(api.count("POST", "/run")).toBe(0);
    expect(fireEvent.keyDown(area(), { key: "Tab" })).toBe(false); // Tab still inserts spaces
    fireEvent.keyDown(area(), { key: "Escape" });
    expect(fireEvent.keyDown(area(), { key: "Tab" })).toBe(true); // Escape then Tab leaves the editor
  });
});

// =============================================================================================================
describe("S2 autosave", () => {
  const puts = (api: { calls: { method: string }[] }) => api.calls.filter((c) => c.method === "PUT");

  it("saves about 800 ms after typing stops, once, and shows Saving… then Saved", async () => {
    const api = await open();
    typeIn("a");
    expect(note()).toBe("Saving…");
    await advance(500);
    typeIn("ab");
    await advance(500);
    expect(puts(api)).toHaveLength(0); // the pause restarted
    await advance(300);
    expect(puts(api)).toHaveLength(1);
    expect((puts(api)[0] as unknown as { body: unknown }).body).toEqual({ code: "ab" });
    expect(puts(api)[0]).toMatchObject({ path: `/api/student/${TOKEN}/answers/q_1` });
    expect(note()).toBe("Saved");
  });

  it("keeps one request in flight per question and sends the latest code when it ends", async () => {
    const release: ((r: Reply) => void)[] = [];
    const api = await open({ save: () => new Promise<Reply>((resolve) => { release.push(resolve); }) });
    typeIn("first");
    await advance(800);
    expect(puts(api)).toHaveLength(1);
    typeIn("second");
    await advance(800);
    expect(puts(api)).toHaveLength(1); // still waiting for the first
    release[0](ok({ saved_at: "x", seconds_left: 2000 }));
    await flush();
    expect(puts(api)).toHaveLength(2);
    expect((puts(api)[1] as unknown as { body: unknown }).body).toEqual({ code: "second" });
    release[1](ok({ saved_at: "x", seconds_left: 2000 }));
    await flush();
    expect(note()).toBe("Saved");
  });

  it("retries a failed save with a growing delay and says so until it works", async () => {
    let n = 0;
    const api = await open({ save: () => (n++ < 2 ? new Error("offline") : ok({ saved_at: "x", seconds_left: 2400 })) });
    typeIn("work");
    await advance(800);
    expect(puts(api)).toHaveLength(1);
    expect(note()).toBe("Not saved yet. Trying again.");
    await advance(999);
    expect(puts(api)).toHaveLength(1);
    await advance(1);
    expect(puts(api)).toHaveLength(2); // after 1 s
    await advance(1999);
    expect(puts(api)).toHaveLength(2);
    await advance(1);
    expect(puts(api)).toHaveLength(3); // after 2 more seconds
    expect(note()).toBe("Saved");
  });

  it("switching question saves the one you leave at once", async () => {
    const api = await open();
    typeIn("left behind");
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await flush();
    expect(puts(api)).toHaveLength(1);
    expect((puts(api)[0] as unknown as { body: unknown }).body).toEqual({ code: "left behind" });
  });

  it("saves when the page is hidden", async () => {
    const api = await open();
    typeIn("before hiding");
    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
    await flush();
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    expect(puts(api)).toHaveLength(1);
    expect(api.fake.mock.calls.find((c) => (c[1] as RequestInit | undefined)?.method === "PUT")![1]).toMatchObject({ keepalive: true });
  });

  it("warns before the page closes only while something is not saved", async () => {
    await open();
    const event = () => { const e = new Event("beforeunload", { cancelable: true }); window.dispatchEvent(e); return e.defaultPrevented; };
    expect(event()).toBe(false);
    typeIn("unsaved");
    expect(event()).toBe(true);
    await advance(800);
    expect(event()).toBe(false);
  });

  it("a 'time is up' answer to a save is fine: saving stops quietly", async () => {
    const api = await open({ save: () => fail(409, "time_is_up") });
    typeIn("late");
    await advance(800);
    await flush();
    expect(puts(api)).toHaveLength(1);
    expect(screen.getByRole("heading", { name: "Your answers have been submitted." })).toBeInTheDocument(); // it ends quietly
    expect(api.count("POST", "/submit")).toBe(1);
  });
});

// =============================================================================================================
describe("the timer", () => {
  it("starts from the server's seconds, ticks against the monotonic clock and shows 'left'", async () => {
    await open();
    expect(screen.getByRole("timer")).toHaveTextContent("42:15 left");
    await advance(1000);
    expect(screen.getByRole("timer")).toHaveTextContent("42:14 left");
    await advance(19_000);
    expect(screen.getByRole("timer")).toHaveTextContent("41:55 left");
    expect(clock(2535)).toBe("42:15");
    expect(clock(-3)).toBe("0:00");
  });

  it("does not trust the wall clock: changing Date does not move it", async () => {
    await open();
    vi.setSystemTime(new Date(Date.now() + 3_600_000));
    await advance(1000);
    expect(screen.getByRole("timer")).toHaveTextContent("42:14 left");
  });

  it("re-syncs from a save response", async () => {
    await open({ save: () => ok({ saved_at: "x", seconds_left: 1200 }) });
    typeIn("x");
    await advance(800);
    expect(screen.getByRole("timer")).toHaveTextContent("20:00 left");
  });

  it("re-syncs from the server every 30 seconds", async () => {
    let seconds = 2535;
    const api = await open({ get: () => ok(running({ seconds_left: seconds })) });
    seconds = 2000;
    await advance(30_000);
    expect(api.count("GET", TOKEN)).toBe(2);
    expect(screen.getByRole("timer")).toHaveTextContent("33:20 left");
  });

  it("is normal above 5 minutes and light red with a dot at 5 minutes or less", async () => {
    await open({ get: () => ok(running({ seconds_left: 305 })) });
    expect(screen.queryByTestId("timer-dot")).toBeNull();
    expect(screen.getByRole("timer")).not.toHaveClass("session-timer--low");
    await advance(5000);
    expect(screen.getByRole("timer")).toHaveClass("session-timer--low");
    expect(screen.getByTestId("timer-dot")).toBeInTheDocument();
    expect(screen.getByRole("timer")).toHaveTextContent("5:00 left");
  });

  it("is a timer role that does not announce every second", async () => {
    await open();
    const timer = screen.getByRole("timer");
    expect(timer.getAttribute("aria-live")).toBeNull();
    expect(timer.closest("[aria-live]")).toBeNull();
  });

  it("announces politely at 10, 5 and 1 minutes and at no other time", async () => {
    const t0 = performance.now();
    await open({ get: () => ok(running({ seconds_left: Math.max(0, Math.ceil(603 - (performance.now() - t0) / 1000)) })) });
    const said = () => screen.getByTestId("announcement").textContent;
    expect(said()).toBe("");
    const heard: string[] = [];
    for (let i = 0; i < 600; i += 1) {
      await advance(1000);
      const now = said()!;
      if (now && heard[heard.length - 1] !== now) heard.push(now);
    }
    expect(heard).toEqual(["10 minutes left.", "5 minutes left.", "1 minute left."]);
    expect(ANNOUNCE_AT.map((a) => a.seconds)).toEqual([600, 300, 60]);
    expect(screen.getByTestId("announcement")).toHaveAttribute("aria-live", "polite");
  }, 20000);

  it("at zero: a quiet banner, one last save (a 'time is up' answer is fine), submit, then the last screen", async () => {
    const order: string[] = [];
    const api = await open({
      get: () => ok(running({ seconds_left: 2 })),
      save: () => { order.push("save"); return fail(409, "time_is_up"); },
      submit: () => { order.push("submit"); return ok({ state: "submitted" }); },
    });
    typeIn("last words");
    expect(screen.queryByText("Time is up. Your answers are being submitted.")).toBeNull();
    await advance(2000);
    await flush();
    expect(order).toEqual(["save", "submit"]);
    expect(api.count("POST", "/submit")).toBe(1);
    expect(screen.getByRole("heading", { name: "Your answers have been submitted." })).toBeInTheDocument();
  });

  it("shows the banner while it ends", async () => {
    await open({ get: () => ok(running({ seconds_left: 1 })), submit: () => new Promise<Reply>(() => {}) });
    await advance(1000);
    expect(screen.getByText("Time is up. Your answers are being submitted.")).toBeInTheDocument();
  });

  it("keeps trying to submit when the server cannot be reached, then finishes", async () => {
    let n = 0;
    const api = await open({ get: () => ok(running({ seconds_left: 1 })), submit: () => (n++ < 2 ? new Error("offline") : ok({ state: "submitted" })) });
    await advance(1000);
    await advance(4100);
    expect(api.count("POST", "/submit")).toBe(3);
    expect(screen.getByRole("heading", { name: "Your answers have been submitted." })).toBeInTheDocument();
  });

  it("goes to the last screen when the server already submitted (a re-sync says so)", async () => {
    let state: unknown = running();
    await open({ get: () => ok(state) });
    state = { state: "submitted" };
    await advance(30_000);
    expect(screen.getByRole("heading", { name: "Your answers have been submitted." })).toBeInTheDocument();
  });
});

// =============================================================================================================
describe("S3 submit confirmation", () => {
  const openDialog = async (routes: Routes = {}) => {
    const api = await open(routes);
    const button = screen.getByRole("button", { name: "Submit all answers" });
    button.focus();
    fireEvent.click(button);
    return { api, dialog: screen.getByRole("dialog", { name: "Submit all answers?" }) };
  };

  it("counts the questions with code and lists every question with its kind and language", async () => {
    await open();
    typeIn("x = 2");
    fireEvent.click(chip(3));
    typeIn("// my component", 3);
    const button = screen.getByRole("button", { name: "Submit all answers" });
    button.focus();
    fireEvent.click(button);
    const dialog = screen.getByRole("dialog", { name: "Submit all answers?" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(within(dialog).getByText("You have written code for 2 of 3 questions. You can't change your answers after submitting.")).toBeInTheDocument();
    const rows = within(dialog).getAllByRole("listitem").map((li) => li.textContent);
    expect(rows).toEqual([
      "Question 1Fix the bug · PythonCode written",
      "Question 2Write code · SQLNo code yet", // an untouched SQL starter
      "Question 3Write code · JavaScript (React)Code written",
    ]);
    expect(dialog.querySelectorAll(".submit-dot--on")).toHaveLength(2);
    expect(within(dialog).getByRole("button", { name: "Keep working" })).toHaveFocus();
  });

  it("traps focus, closes with Escape as 'Keep working' and returns focus to the Submit button", async () => {
    const { dialog } = await openDialog();
    const keep = within(dialog).getByRole("button", { name: "Keep working" });
    const submit = within(dialog).getByRole("button", { name: "Submit all answers" });
    keep.focus();
    expect(fireEvent.keyDown(keep, { key: "Tab", shiftKey: true })).toBe(false);
    expect(submit).toHaveFocus();
    expect(fireEvent.keyDown(submit, { key: "Tab" })).toBe(false);
    expect(keep).toHaveFocus();
    fireEvent.keyDown(keep, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("button", { name: "Submit all answers" })).toHaveFocus();
  });

  it("Keep working and a click on the dimmed area close it without submitting", async () => {
    const { api } = await openDialog();
    fireEvent.click(screen.getByRole("button", { name: "Keep working" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Submit all answers" }));
    fireEvent.click(screen.getByTestId("modal-dim"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(api.count("POST", "/submit")).toBe(0);
  });

  it("saves unsaved code first, then submits, and shows Submitting… while waiting", async () => {
    const order: string[] = [];
    let release: (reply: Reply) => void = () => {};
    const { api } = await openDialog({
      save: ({ body }) => { order.push(`save:${body?.code}`); return ok({ saved_at: "x", seconds_left: 2000 }); },
      submit: () => { order.push("submit"); return new Promise<Reply>((resolve) => { release = resolve; }); },
    });
    // type, then confirm before the debounce has fired: the dialog is already open, so go through the page behind it
    cleanup();
    install({
      save: ({ body }) => { order.push(`save:${body?.code}`); return ok({ saved_at: "x", seconds_left: 2000 }); },
      submit: () => { order.push("submit"); return new Promise<Reply>((resolve) => { release = resolve; }); },
    });
    order.length = 0;
    render(<ThemeProvider><MemoryRouter initialEntries={[`/student/${TOKEN}`]}><App /></MemoryRouter></ThemeProvider>);
    await flush();
    typeIn("typed just now");
    fireEvent.click(screen.getByRole("button", { name: "Submit all answers" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Submit all answers" }));
    await flush();
    expect(order).toEqual(["save:typed just now", "submit"]);
    const confirm = within(screen.getByRole("dialog")).getByRole("button", { name: "Submitting…" });
    expect(confirm).toBeDisabled();
    expect(within(screen.getByRole("dialog")).getByRole("button", { name: "Keep working" })).toBeDisabled();
    fireEvent.keyDown(confirm, { key: "Escape" });
    expect(screen.getByRole("dialog")).toBeInTheDocument(); // busy: Escape does nothing
    release(ok({ state: "submitted" }));
    await flush();
    expect(screen.getByRole("heading", { name: "Your answers have been submitted." })).toBeInTheDocument();
    void api;
  });

  it("an already-submitted answer counts as done", async () => {
    await openDialog({ submit: () => fail(409, "already_submitted") });
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Submit all answers" }));
    await flush();
    expect(screen.getByRole("heading", { name: "Your answers have been submitted." })).toBeInTheDocument();
  });

  it("a failed submit says so and lets the student try again", async () => {
    let n = 0;
    await openDialog({ submit: () => (n++ === 0 ? new Error("offline") : ok({ state: "submitted" })) });
    const confirm = () => within(screen.getByRole("dialog")).getByRole("button", { name: /^Submit all answers$|^Submitting…$/ });
    fireEvent.click(confirm());
    await flush();
    expect(screen.getByRole("alert")).toHaveTextContent("We couldn't submit your answers. Please try again.");
    expect(confirm()).toBeEnabled();
    fireEvent.click(confirm());
    await flush();
    expect(screen.getByRole("heading", { name: "Your answers have been submitted." })).toBeInTheDocument();
  });
});

// =============================================================================================================
describe("S4 submitted", () => {
  it("shows two quiet lines and no numbers, no score and no verdict", async () => {
    await open();
    fireEvent.click(screen.getByRole("button", { name: "Submit all answers" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Submit all answers" }));
    await flush();
    expect(screen.getByRole("heading", { level: 1, name: "Your answers have been submitted." })).toBeInTheDocument();
    expect(screen.getByText("The reviewer will look at them next. You can close this page.")).toBeInTheDocument();
    const text = screen.getByRole("main").textContent!;
    expect(text).not.toMatch(/\d/);
    expect(text).not.toMatch(/score|correct|wrong|pass|fail|well done/i);
    expect(screen.queryByRole("button")).toBeNull();
  });
});

// =============================================================================================================
describe("words and numbers on the student screens", () => {
  it("never uses a verdict word on the answering screen", async () => {
    await open();
    const text = document.body.textContent!;
    expect(text).not.toMatch(/\b(correct|wrong|pass|fail|well done|score)\b/i);
  });
});
