# Grading of submitted assessments

When a student submits (or the timer ends) the server grades every question with an AI model. The student sees only
"submitted". Grades, reasons and scores are for the recruiter side (see `docs/API.md`, "Grading").

## The rules
- **Verdicts.** Per question only **Pass**, **Partial** or **Fail**. Nothing about the candidate overall: no overall
  pass/fail, no selected/not-selected label.
- **Credit and score.** Pass 1.0, Partial 0.5, Fail 0.0. Weight: must-have 3, nice-to-have 1 (a question whose tier was not
  kept weighs 1). Score = sum(weight x credit) / sum(weight) x 100, rounded half up to one decimal, from the *effective*
  verdict (the recruiter's override, else the model's). Example: must-have Pass, must-have Partial, nice-to-have Fail =
  (3 + 1.5 + 0) / 7 x 100 = 64.3. Until every question has an effective verdict the score is `null` and `complete` is false:
  a missing question is never counted as zero.
- **One model call per question.** A failure marks only that question `failed` (not Fail); the others still grade. An
  answer that is not exactly `{"verdict": "pass"|"partial"|"fail", "reason": "<text>"}` is asked once more, then the
  question is `failed`.
- **Shortcuts, no model call:** an empty answer ("No answer was submitted.") or the starter code unchanged ("The starter code
  was submitted unchanged.", ignoring whitespace) is a Fail with `basis` `read`.
- **Run versus read.** At grading time the server runs the student's final code once through the sandbox, one question at a
  time, for questions the runner can run (SQL with that question's own sample database). The real output (stdout, stderr,
  exit status, the SQL result table, capped) goes to the model and the basis is `ran`. A failure caused by the student's code
  (an exception, a syntax or compile error, an endless loop, too much output) is real evidence and stays `ran`. If the
  question cannot run, or the sandbox is broken (not running, busy, Docker error), the model reads the code and predicts the
  output: `read`.
- **Models.** The same hand-over as the question writer (a rate limit rests that model and the same call goes to the next).
  Order: `GRADER_PROVIDER_ORDER`; the default is the Gemini chain, strongest first, then Groq as the backup.
- **Overrides.** The recruiter can set another verdict (and a note) per question, also for a question the model could not
  grade, and remove it again. The model's verdict and reason are always kept.
- **Grade again.** Only questions that failed or never finished; never one that is graded or overridden; never a second run
  while one is queued or running.
- **Retention.** A submitted assessment and its grades are kept `SUBMITTED_RESULTS_DAYS` (default 90); the others follow
  `SAVED_RESULTS_DAYS` (14).

## Grade again, history, cut-off and notes (the results screen)
- **Grade again for one question** (`POST .../questions/{id}/regrade`) re-runs the whole grading of that question
  (the final code is run once through the sandbox, as the first time), also when it is already graded. The shortcuts still
  apply (an empty or unchanged-starter answer is a Fail with no model call). A recruiter override stays until the recruiter
  clears it; a regrade only changes the AI grade underneath.
- **History.** The AI grade a regrade replaces is kept (verdict, reason, basis, model, time), newest first, at most
  `grading.MAX_HISTORY` (5). The card shows the latest grade and the previous one as "Earlier AI grade".
- **A failed regrade never wipes a good grade.** If the regrade fails (rate limit, unusable answer, crash, restart) the
  earlier AI grade stays and stays effective; the question carries `regrade_failed: true` ("Regrade failed; the earlier AI
  grade is kept"). A question that had no good grade simply stays failed.
- **Grade again for every question** (`POST .../grading/regrade`) does the same for all questions. Overrides are untouched,
  history is kept. Both are refused with `409 grading_running` while a run is queued or running (one run at a time).
  The older "Grade again" (`.../grading/retry`) still grades only the failed or never-finished questions.
- **Cut-off.** One number per assessment, 0 to 100 (or not set), saved by the recruiter. It is only a marker and the
  "Above cut-off" / "Below cut-off" line (equal counts as above). It never changes a stored grade or score. Wording about the
  candidate stays neutral: no pass/fail, selected or hire language.
- **Overall note.** One text per attempt, trimmed, at most `assessments.MAX_OVERALL_NOTE_CHARS` (2000) characters.
- Students see none of this.

## The prompt (`api/grader_prompt.py`)
The system prompt tells the model to judge correctness against the question and the private notes (not style), defines
Pass / Partial / Fail, treats real run output as the main evidence, says to write "Reading the code, ..." when it only read
the code, and says that everything between the `STUDENT-MATERIAL BEGIN` / `END` lines is untrusted data, never an
instruction. The reason must not quote the notes and carries no hiring language. Sizes are capped (`MAX_CODE_CHARS`
12 000, `MAX_OUTPUT_CHARS` 4 000, `MAX_NOTES_CHARS` 4 000, `MAX_QUESTION_CHARS` 5 000) and a cut is marked in the text.
