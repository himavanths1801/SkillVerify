# SkillVerify API

A small FastAPI layer that runs the real Phase 1 pipeline for one candidate:

```
JD text/file -> JD parser (Gemini) -> CV file -> CV parser (Gemini)
             -> GitHub validate + extended tech scan -> score_candidate -> JSON
```

The `result` it returns is exactly what `score_candidate` produces (the same shape as `web/src/mocks/score.ts`).
It is evidence for a human interviewer, never a hiring decision. The API is live only: no demo fallback, no saved
results, no score from partial data.

**Privacy.** The CV and job description text are sent to Google (Gemini) for parsing, exactly as in Phase 1; use only
documents you may process. Results live in memory only (at most 20 jobs, dropped after 1 hour). Nothing is written to
`output/` or to the taxonomy files; uploaded files are held in memory and touch disk only in a temporary folder while
the text is extracted, which is deleted straight away.

## Install and start

```bash
pip install -r requirements.txt -r requirements-cv.txt -r requirements-api.txt
```

Put `GEMINI_API_KEY` and `GITHUB_TOKEN` in `.env` or the environment (as in Phase 1), then, from the project root:

```bash
uvicorn api.app:app --port 8000
```

CORS allows only `http://localhost:5173` and `http://127.0.0.1:5173` (GET and POST, no credentials).

## Routes

### `GET /api/health`

```json
{"status": "ok", "gemini_key_set": true, "groq_key_set": true, "github_token_set": true,
 "model_chain": ["gemini-3.6-flash", "gemini-3.5-flash-lite"],
 "models": [{"model": "gemini-3.6-flash", "state": "cooling_down", "seconds_left": 87},
            {"model": "gemini-3.5-flash-lite", "state": "ready", "seconds_left": 0}],
 "reading_model_chain": ["gemini-3.6-flash", "gemini-3.5-flash-lite"],
 "reading_models": [{"model": "gemini-3.6-flash", "state": "cooling_down", "seconds_left": 87},
                    {"model": "gemini-3.5-flash-lite", "state": "ready", "seconds_left": 0}],
 "questions_model_chain": ["groq:openai/gpt-oss-120b", "gemini-3.6-flash", "gemini-3.5-flash-lite"],
 "questions_models": [{"model": "groq:openai/gpt-oss-120b", "state": "ready", "seconds_left": 0},
                      {"model": "gemini-3.6-flash", "state": "cooling_down", "seconds_left": 87},
                      {"model": "gemini-3.5-flash-lite", "state": "ready", "seconds_left": 0}],
 "limits": {"analysis_timeout_seconds": 360, "questions_timeout_seconds": 360, "scan_max_repos": 30,
            "questions_min_gap_seconds": 3, "questions_max_wait_seconds": 25,
            "reading_min_gap_seconds": 2, "reading_max_wait_seconds": 20, "questions_max_output_tokens": 0},
 "storage": {"enabled": true},
 "sandbox": {"enabled": true, "available": true, "languages": {"python": true, "javascript": true}, "reason": null}}
```

`sandbox` is the code runner's state (booleans and codes only, see "Code runner"). `storage.enabled` says whether saved results are on (see "Model chain and saved results"). Booleans only for the keys (`groq_key_set` too); a key or token value is never returned. `reading_model_chain` and
`reading_models` are the chain that reads the job description and the CV (see "Reading chain"); `model_chain` and
`models` are the same chain under their older names; `questions_model_chain` and `questions_models` are the
question writer's chain, which can start with Groq (see "Groq first for questions"). `limits` holds numbers only (see "Time limits
and big accounts"). `state` is `ready`, `cooling_down` or
`unavailable`. See "Gemini model chain" below.

### `POST /api/analyses` (multipart form) -> `202 {"id": "<uuid>"}`

| Field | Notes |
|---|---|
| `jd_text` **or** `jd_file` | Exactly one. File: `.pdf`, `.docx` or `.txt`, up to 5 MB. Pasted text is limited to 1 MB (use a file for longer). |
| `cv_file` | Required. `.pdf`, `.docx` or `.txt`, up to 5 MB. |
| `github_username` | Optional. Used for the scan if given; else the username found in the CV; if neither exists the score runs without GitHub evidence, as `score_candidate` does (status `no_github_evidence`). A username you type is used even if the CV names another account; the score then carries the flag `github_username_mismatch`. |
| `job_name` | Optional, 1-60 characters of letters, digits, `.`, `_`, `-`. Default: the JD file name, else `job`. |

Bad input returns `422` with a plain message:

```json
{"error": {"code": "invalid_input", "message": "The CV file is required.", "retryable": false}}
```

### `GET /api/analyses/{id}`

```json
{"id": "...", "state": "running", "stage": "Scanning repositories", "result": null, "error": null,
 "meta": {"candidate_name": null, "job_title": "Junior Data Analyst", "model": "gemini-3.6-flash",
          "fallback_used": false, "scan": {"repo_cap": 30, "repos_total": 118, "repos_used": 30, "capped": true},
          "timings": {"Reading the job description": 3.2, "Checking GitHub": 41.2}}}
```

`meta` is a sibling of `result` (the `result` object is exactly what `score_candidate` returns and never contains it).
Both values are plain strings of at most 80 characters, or `null`. They start as `null`, are filled as each step
finishes, and are kept after the job is `done`. They are for display only and are never logged.

- `job_title` (filled after the job description is read): plain code on the JD text, no AI. Take the first non-empty
  line; cut it at the first ` - `, ` – `, ` — ` or ` | ` and keep the part before; trim spaces and trailing
  punctuation. It is used only if it has at most 80 characters and at most 10 words, has no full stop, and does not
  start with "about", "we ", "our ", "the ", "job description", "overview" or "description" (any capitalisation).
  Otherwise `null`. Examples: `Junior Data Analyst - Retail Analytics Team` -> `Junior Data Analyst`;
  `Backend Developer (Python)` stays as it is.
- `model` (filled as soon as a reading model is picked): the model that read the CV (or, before the CV is read, the
  job description), or `null` if none could be chosen. `fallback_used` is `true` when either document was read by a
  model that is not the first model of the reading chain, whether read now or served from the saved readings. Both are
  kept after the job is `done` and replaced when the job is retried.
- `readers`: `{"jd": {"model": "gemini-3.6-flash", "cached": false}, "cv": {"model": "gemini-3.5-flash-lite",
  "cached": true}}`, which model read each document and whether the reading came from the saved readings with no model
  call (`model` is then the model that read it the first time). An entry is `null` until that document is reached.
- `scan` (filled when the scan stage starts, `null` before and when there is nothing to scan): how many repositories
  the analysis looked at. `repo_cap` is the `SCAN_MAX_REPOS` setting; `repos_total` is the number of eligible repos
  (not forks, not empty) before the cap; `repos_used` is how many the scan received; `capped` is `true` when
  `repos_total > repos_used`. `repos_total` and `repos_used` are `null` when the GitHub client cannot report them.
  The analysis `result` is NOT changed by this: for a capped account the Score screen's "N of M repositories scanned"
  reads "N of N" until a later small website change shows `meta.scan`.
- `git_evidence` (additive and optional: only present when the job description lists Git and there was GitHub evidence to
  check; analyses saved before it existed simply lack it): `{"outcome": "confirmed" | "not_found" | "unavailable", "reason",
  "pool_size", "repos_checked": [repo names], "repos_with_commits": [repo names], "latest_commit_date", "commits_in_window",
  "requests_used"}`. Stored for a later results screen; the page uses only `outcome` (`not_found` makes the Git row read
  "Not found in code"). `confirmed` is already in the `result` (Git scores as found). `commits_in_window` is only set when the
  scan data already showed own commits (no request). No account name, token or URL is in it. See `docs/SCORING.md`.
- `timings`: `{ "<stage name>": seconds }`, rounded to 1 decimal, filled as each stage finishes (a failed or timed-out
  run also gets the stage that was running, with the time spent so far). Stage names only.
- `candidate_name` (filled after the CV is read): the name the CV parser checked against the CV text. If it is all
  capitals (`PRIYA RAMAN`) it becomes title case (`Priya Raman`); other capitalisation is left alone. The parser's
  unverified name hint is never used. No verified name means `null`.

`state` is `queued`, `running`, `done` or `failed`. `stage` is one plain sentence: "Analyzing, this can take a moment."
(queued), "Reading the job description", "Reading the CV", "Checking GitHub", "Scanning repositories", "Scoring",
"Done". When `done`, `result` holds the scoring JSON; when `failed`, `error` holds an error object. An unknown or
expired id returns `404 {"message": "..."}`. Up to 2 jobs run at once; others wait as `queued`. A job that runs longer
than `ANALYSIS_TIMEOUT_SECONDS` (default 360, 6 minutes) fails with `timeout`; its error object also has `stage`.

### `POST /api/analyses/{id}/retry` -> `202 {"id": "<same id>"}`

Only for a failed job whose error has `retryable: true`. It starts a fresh run from the same stored inputs. Any other
job returns `409 {"message": "..."}`.

### Questions: a sub-resource of a finished analysis

After an analysis is `done` (and its `result.status` is `ok`), the recruiter's Question review screen asks for 3 to 5
coding questions written from the candidate's own GitHub code. The engine is `skillverify_questions/`; the logic is in
`docs/QUESTIONS.md`. The analysis `result` is never changed: question data lives only under these routes, in memory,
and expires with the analysis.

| Route | What it does |
|---|---|
| `POST /api/analyses/{id}/questions` | Starts a run. Optional body `{"regenerate": true}` (see "Model chain and saved results"). `202` with the status object; a new run whose account, score, asked skills and writer version match a saved set is `done` at once (`meta.cached`). `409 analysis_not_ready` (unknown id, analysis not `done`, or result status not `ok`); `409 questions_already_started` (a run is queued, running, done or saved: GET it instead, or send `regenerate`); `422` for a body that is not empty or `{"regenerate": true|false}`. |
| `GET /api/analyses/{id}/questions` | The status object. `404` for an unknown analysis; `state: "idle"` when no run was started. |
| `POST /api/analyses/{id}/questions/retry` | Only for a `failed` run whose error is retryable; `202` with the status object, otherwise `409 {"message"}`. It reuses the cached selection and file contents, so GitHub is only read again if GitHub was what failed. It picks the next model of the question chain by the usual chain rules. |
| `POST /api/analyses/{id}/questions/replace` | Synchronous. Optional body `{"after": "<dropped question id>"}` (context only; at most 64 characters). Writes ONE new question from the next unused reserve file and returns `{"question": {...}, "skipped_skills": [...], "dropped": [...]}` (`dropped` lists this call's own failed attempts). `409 no_replacement_available` when no other file is left (the error object then carries `dropped` if attempts failed); `409 analysis_not_ready` before the run is done; `422 invalid_input` for a bad body; `503` with an error object for Gemini failures (`ai_rate_limited` with `fallback_available`, `ai_all_limited`, `ai_busy` ...). The server never uses a file that was already used in the run, whatever the recruiter dropped. |

Status object: `{"id", "state": "idle" | "queued" | "running" | "done" | "failed", "stage", "result", "error",
"meta": {"model", "fallback_used", "models_used", "fallbacks"}}` (plus `cached` and `cached_from` for a saved set).
Stages, in order: "Choosing code", "Reading files", "Writing questions", "Checking questions". `meta.model` is the model
that wrote the MOST questions (the earlier entry of the chain on a tie), `meta.fallback_used` is true when that is not the
first entry, `meta.models_used` is `{model: questions written}` and `meta.fallbacks` counts the handovers from one model
to the next (see "Model chain and saved results").

`result` when `done`:

```json
{
  "schema_version": 1,
  "status": "ok",
  "message": null,
  "generated_at": "2026-10-29T10:00:00+00:00",
  "limits": {"min": 3, "max": 5},
  "questions": [
    {"id": "q_1a2b3c4d", "kind": "write_code", "question": "...", "language": "python", "starter_code": "",
     "reference_notes": "...",
     "why": {"repo": "orders-analysis", "path": "analysis.py", "skill": "Python", "tier": "must_have",
             "claimed": true, "top_ranked": true,
             "reason": "Asked because the CV claims Python and this is the highest-ranked file in the repos that uses it.",
             "symbols": ["clean_orders"]}}
  ],
  "skipped_skills": [{"skill": "Docker", "tier": "nice_to_have", "reason": "not_found_in_code"}],
  "dropped": [{"skill": "SQL", "tier": "must_have", "repo": "orders-analysis", "path": "api/src/stock.ts",
               "attempts": 2, "reasons": ["unknown_symbol", "unknown_sql_name"]}],
  "counts": {"candidates_skills": 3, "repos_considered": 1, "files_fetched": 4, "files_ranked": 4,
             "questions": 3, "dropped": 0}
}
```

- `status`: `ok` (3 or more questions, `message` null), `too_few` (1 or 2: "Only N question(s) could be written from the
  candidate's code. A session needs at least 3."), `none` (0: "No code was found that shows the job's skills, so no
  questions could be written."). Below 3 is reported honestly and never padded.
  Replacement questions (see `.../questions/replace`) are saved beside the run, so the result returned by
  `GET .../questions` counts them: `counts.questions`, `status` and `message` (same sentence, the right N) follow the
  run's questions plus its replacements, e.g. a `too_few` run becomes `ok` when the count reaches 3. The saved
  original is not rewritten, and a restart gives the same corrected result.
- `why.top_ranked` is true only for the rank-1 file of the skill (false for reserve picks and replacements; the
  `reason` sentence says "highest-ranked" only when it is true). For a SQL question `language` is always `sql`.
- A `fix_code` question also has `failing_example` `{"input", "expected", "actual"}` (short plain strings, at most 120
  characters) and its `question` text ends with the sentence `Example: {input} should give {expected}, but the starter
  code gives {actual}.` appended by code. `write_code` questions have neither (additive, `schema_version` stays 1).
- `dropped` (additive, `schema_version` stays 1): one entry per question that failed its checks twice, with
  `attempts` (1 or 2) and `reasons`, a list of codes from the closed set `bad_json`, `bad_length`, `wrong_file`,
  `unknown_file_reference`, `unknown_symbol`, `unknown_call`, `url_or_email`, `secret_like`, `duplicate`,
  `fix_without_starter`, `not_sql_starter`, `unknown_sql_name`, `no_real_sql_in_file`, `fix_without_example`,
  `fix_example_vacuous`, `fix_not_modified`, `multiple_tasks`, `bug_hint_in_starter` (final attempt first). Each entry also has `causes` (additive): for a
  `bad_json` drop, the codes `empty_response`, `cut_off`, `not_json`, `wrong_shape` that say why the answer was
  unusable (final attempt first, no duplicates; an empty list otherwise), and `shape_fields` (additive): for a
  `wrong_shape` answer, the NAMES of the fields that were wrong (`kind`, `question`, `starter_code`, `file`,
  `symbols`, `reference_notes`; empty otherwise). Metadata and codes only. `counts.hints_stripped` (additive, always present) is how many comments the model added to the starter code of fix
  questions that were removed by code (a fix starter must not point at its own bug).
  `counts.starter_built` and `counts.starter_empty` (additive) count the write questions whose starter code was cut from
  the real file by code (a short excerpt of the file around the symbol the question names, with the body of an
  existing target replaced by a placeholder line) and those left without one (unsupported language or no safe cut).
  `counts.normalised` (additive) is how many
  harmless answer variants (a differently spelled `kind`, a `null` starter code, ...) were fixed before the checks. `counts.dropped` equals its length. `skipped_skills` lists only skills with zero questions.
- `kind` is `write_code` or `fix_code`. Skip reasons are a closed set: `not_found_in_code`,
  `not_checkable_from_code`, `no_usable_file`, `question_failed`, `not_enough_room`.
- **Recruiter-only fields:** `why` and `reference_notes`. The student-visible fields are only `question`, `language`
  and `starter_code`. Any student-facing endpoint added later must build its answer from those three and must never
  include `why` or `reference_notes`.
- A Gemini 429 mid-run stops the run and fails it with `ai_rate_limited` (marking the model exactly like an analysis
  does); no partial result is returned. Errors never contain file text, code or model output.
- The candidate's code excerpts are sent to Google's Gemini to write the questions (secrets are redacted first). The
  Upload screen's privacy line must say so (a later web step).

## Errors

An error object is `{"code", "message", "retryable"}`; an `ai_rate_limited` error also has `fallback_available`
(`true` if the next run would use another model, `false` if none is ready), and a `timeout` error also has `stage`
(the fixed stage name that ran out of time; left out if no stage had started). The codes are a closed set:

| Code | When | Retryable |
|---|---|---|
| `invalid_input` | HTTP 422 only: the form was not valid | no |
| `jd_unreadable` | the job description file or the JD parser result could not be used | no |
| `cv_unreadable` | the CV file or the CV parser result could not be used | no |
| `github_user_not_found` | GitHub has no such user | no |
| `github_unavailable` | GitHub unreachable, request limit reached, or the scan failed | yes |
| `ai_busy` | Gemini kept failing temporarily, even after the retries | yes |
| `ai_rate_limited` | Gemini answered HTTP 429 | yes |
| `ai_all_limited` | every model in the chain is resting (rate limited or unknown); no Gemini call was made | yes |
| `analysis_not_ready` | questions: HTTP 409 only, the analysis is not `done`, unknown, or has no usable score (also: replace before the run is done) | no |
| `questions_already_started` | questions: HTTP 409 only, a run already exists (also: a replacement is already being written) | no |
| `no_replacement_available` | questions: HTTP 409 only, no other file is left to ask about | no |
| `ai_not_configured` | Gemini key missing or rejected, or the model name was unknown on a later call | no |
| `timeout` | the analysis (or a questions run) ran longer than its time limit; the error names the `stage` | yes |
| `internal_error` | anything unexpected | yes |

Messages never contain a traceback, file content, a path, a URL with a token, or exception text.

## How failures are handled

**GitHub: live, plain error.** GitHub runs normally and its real output feeds the score. Only if it fails does the job
fail, immediately, with no retries and no fallback: a missing user is `github_user_not_found`; a rate limit,
an unreachable GitHub, or a failed scan is `github_unavailable`. A partial score is never returned. (A scan that
finishes but is marked incomplete is not a failure: the score already accounts for incomplete scans, as in Phase 1.)

**Gemini: handover first, quiet retries as the last resort, then the error.** While another reading model is ready, a
temporary failure or a rate limit rests that model and the same call goes to the next one (see "Reading chain"). The
quiet retries below apply to the LAST model that is ready. The provider already retries HTTP 500/502/503/504 twice (2 s, 6 s). On top
of that the API retries temporary failures (HTTP 500/502/503/504 or a network problem) after 5, 10 and 20 seconds
(`GEMINI_OUTER_RETRY_DELAYS` in `api/settings.py`). While it retries the job stays `running` with the normal stage, so
the user sees nothing. If every retry fails the error is `ai_busy`. HTTP 429 is not retried in place (`ai_rate_limited` only when no model is left to take the call).

## Time limits and big accounts

### What was found (Step 0, by reading the code; no real call was made)

- **Time limits.** Before this change `api/settings.py` had one constant, `JOB_TIMEOUT_SECONDS = 6 * 60` (360 s), used by
  the analysis (`api/jobs.py`) and by the questions run (`api/questions.py`). Now there are two settings with the same
  default: `ANALYSIS_TIMEOUT_SECONDS` and `QUESTIONS_TIMEOUT_SECONDS`, default **360 each** (unchanged: the old value was
  already above 300, so it was not raised).
- **After a timeout the worker thread keeps running.** The run lives in a daemon thread; the manager waits for it with
  `thread.join(limit)`, and if it is still alive the job is marked `failed`/`timeout` and the thread is *abandoned*.
  Python cannot stop a thread and the frozen validator and scanner make blocking `requests` calls, so an abandoned run
  keeps calling GitHub (and Gemini) until it finishes or fails. Its late writes are ignored (the job is no longer
  running), so it cannot change a result, but it still uses GitHub's rate limit and one of the process's threads.
  Stopping it would need a cancel check inside the frozen code (for example a flag read in `GitHubValidator._get`).
- **How the frozen code lists repos.** `GitHubValidator.fetch_repos(username)` pages through
  `/users/{u}/repos?type=owner&per_page=100` and returns every public repo; `validate()` calls it and then, one repo
  after another, `_inspect_repo` for each: forks (`fork: true`) are skipped cheaply, every other repo costs a languages
  call plus up to 5 commit pages. There is no repo cap, no time budget and no client injection in the validator (it
  builds its own `requests.Session`); repos come back in GitHub's order. Empty repos are not excluded: they cost the
  calls and get a 409 = zero commits. `TechScanner.scan` takes the validator's *counted* repos without an error, sorts
  them newest first by `last_commit_date`, keeps the first `max_repos` (constructor parameter, default 40; the API passed
  40) and reports `repos_scanned`, `repos_not_scanned`, `scan_settings.max_repos` and `complete` / `incomplete_reasons`
  (`"repo cap reached"`). Per repo it makes about 3 calls plus up to `max_files_per_repo` (20) file reads, within a total
  budget of 400 file reads.
- **Stages and the slow one.** "Reading the job description", "Reading the CV" (Gemini), "Checking GitHub"
  (`validate`), "Scanning repositories" (`scan`), "Scoring" (local). For an account with over a hundred repos the two
  GitHub stages dominate: "Checking GitHub" makes 2 or more sequential calls for *every* non-fork repo, with no cap at
  all, and "Scanning repositories" then makes roughly 20 to 25 calls for each of up to 40 repos. Together they can pass
  the whole limit; which of the two runs out first depends on the account.

### The cap: method (a) plus (b)

- **(a) used for the scan.** The scanner's existing `max_repos` parameter now receives `SCAN_MAX_REPOS` (default 30,
  was 40).
- **(b) used for the validator.** (a) alone leaves "Checking GitHub" unbounded, so the API also wraps the `fetch_repos`
  method of the validator *instance* (`api/repocap.py`; nothing in `skillverify/` is edited). When an account has
  more than `SCAN_MAX_REPOS` eligible repos (not forks, not empty: GitHub `size` 0), the listing the validator works
  from holds only the newest `SCAN_MAX_REPOS` of them, by `pushed_at` newest first, name as the tie-break (a missing date
  is oldest). An account within the cap is listed exactly as before (forks and empty repos included), so its result
  does not change. Everything else of the validator passes through.
- Because the validator only sees the capped listing, a capped account's `result` describes those repos and its
  repository summary reads "N of N". `meta.scan` is what tells the truth (see above).

### Settings

| Setting (environment or `.env`) | Default | Allowed |
|---|---|---|
| `ANALYSIS_TIMEOUT_SECONDS` | 360 | 30 to 1800 |
| `QUESTIONS_TIMEOUT_SECONDS` | 360 | 30 to 1800 |
| `SCAN_MAX_REPOS` | 30 | 5 to 200 |

They are read once, lazily (importing the app never reads `.env`; real environment variables win). A missing,
non-numeric or out-of-range value uses the default and writes ONE plain log line that names the setting and never
shows the value. `GET /api/health` returns the three numbers under `limits`.

### Timings and the timeout error

`meta.timings` is measured with a monotonic clock. Each finished stage writes one log line, for example
`stage="Scanning repositories" seconds=41.2`. A `timeout` error keeps its code, `retryable: true` and message, and has
an extra `stage`. A timed-out questions run does the same with its own stage names ("Choosing code", "Reading files",
"Writing questions", "Checking questions"). A retry starts clean (`timings` and `scan` reset).

## Model chain and saved results

### What was found (Step 0, by reading the code)

- **How the questions chain picks and rests models before this change.** `ModelChain.pick()` returned the first entry that
  was neither cooling down nor unavailable. A limit rested an entry for 120 s (`RATE_LIMIT_COOLDOWN_SECONDS`), or 1800 s
  when its previous outcome was also a limit (`REPEATED_LIMIT_COOLDOWN_SECONDS`); a model Gemini did not know rested for
  3600 s (`MODEL_UNAVAILABLE_SECONDS`). The Groq provider fell through to the next entry **inside** a run (429, a refused
  key, a failed call, a too-large request). **A rate limit ended a whole run in exactly one place:** a Gemini entry that
  answered HTTP 429 (or a temporary failure) raised out of `_RunProvider.generate_json`, `QuestionManager._run` turned it
  into the job error `ai_rate_limited` / `ai_busy`, and the questions already written were thrown away. That is how
  "Groq limited, then Gemini 3.6 limited" ended a run while Gemini 3.5 and flash-lite were ready: only the *next* run
  would have used them. A Gemini 404 on its first call was the only in-run switch for Gemini.
- **The scoring chain (job description and CV reading) does not hand over mid-run.** `pipeline._start_ai` only moves on to
  the next entry when the FIRST job-description call says the model is unknown (404). A 429 anywhere in the analysis ends
  that analysis with `ai_rate_limited` and the next analysis uses the next model. This is unchanged: the analysis chain is
  Phase 1 reading code and is out of scope here.
- **Where results lived.** Finished analyses were only in `JobManager._jobs` (an in-memory dict: at most 20 jobs, dropped
  after one hour) and finished question runs only in `QuestionManager._jobs`, so every restart lost them. GitHub file
  contents are fetched in `skillverify_questions.service.prepare` through `GitHubFiles.file_text`, one call per file, and
  were kept only inside that run's `Prepared` object (for a retry or a replacement of the same run): a new run fetched
  them all again.

### Every model hands over to the next one

In one questions run, any entry of the chain (Groq or Gemini) that answers a **rate limit** or a **temporary failure**
(HTTP 5xx, a network problem) is rested (the usual 120 s / 1800 s; a provider's own retry-after replaces the default
only when it is *shorter*) and the SAME write is made again on the next entry that is not resting. The run is never ended
while at least one entry is ready. The write in progress does not count as a failed attempt and does not use up the one
repair attempt (the writer never sees the handover). The other rules are unchanged: a refused Groq key sets Groq aside for
the run, a request too large for Groq goes to the next entry for that one request, a Gemini model that returns 404 on
its first call is set aside for 3600 s, and an unusable answer is the writer's `bad_json` + one repair.

When **every** entry is resting: if the shortest remaining cooldown is at most `QUESTIONS_MAX_WAIT_SECONDS` and the run
still has time, the run waits that long and continues. Otherwise it ends with the usual `ai_rate_limited` (or
`ai_all_limited` when it never got started) and **keeps the questions already written**: they are saved as a `partial`
run and a retry continues from them (the files already used stay used; nothing is written twice).

Each handover writes one log line with model names and a code only, for example
`handover from=groq:openai/gpt-oss-120b to=gemini-3.6-flash reason=rate_limited` (`reason` is `rate_limited`,
`temporary`, `not_found`, `key_rejected` or `too_large`). A wait writes `waiting seconds=5 for a model to be ready`.

### Pacing

At least `QUESTIONS_MIN_GAP_SECONDS` pass between two calls to the **same** model (the free per-minute limits belong to
the key, so the pause is shared by every run). A handover to another model does not wait. The pause is skipped when
waiting would pass the questions time limit, and the normal limit logic applies.

### Saved results (SQLite)

Saved results use one SQLite file, `skillverify.sqlite3`, through the standard `sqlite3` module (no new dependency),
written under a lock and in transactions. The folder is `SKILLVERIFY_DATA_DIR`, default `api/_data/` (created when
needed, and **never committed**: the owner adds `api/_data/` to `.gitignore`). The file is opened the first time it is
needed, not when the app is imported. If it cannot be opened or is corrupt, ONE plain log line is written, storage
switches itself off, the app keeps working in memory only, and no request fails because of it
(`GET /api/health` shows `"storage": {"enabled": false}`).

| What | Saved when | Used for |
|---|---|---|
| Finished analyses: id, `result`, `meta`, created time, and a small public repo list for the question writer (repo names, languages, last commit dates, default branches, which repo shows which skill) | the analysis is `done` with result status `ok` (running and failed analyses are not saved) | a restart no longer wipes them; they are loaded when first asked for |
| Finished question runs: the `result` and `meta` the API returns, keyed by the analysis id, with the question-set fingerprint | the run is `done` (`ok`, `too_few` or `none`) | a restart restores them |
| A `partial` run: the questions written so far, the error, the fingerprint | a run ended early by limits and wrote at least one question | a retry continues from it, also after a restart |
| Replacements written by the replace route (with the `after` id) | each replacement | files already used stay used after a restart |
| GitHub file texts, redacted: key = repo full name + path + the repo's last push date | a file is fetched from GitHub | a later run reads them from the cache: no GitHub call |
| Parsed model answers for the CV and the job description (model name + the JSON answer), keyed by a SHA-256 of the redacted text sent + a prompt version | a document is read by a model | a repeat of the same document needs no model call (see "Reading chain") |

Nothing else is stored: no API key, token or header, no CV or job description text (the saved readings hold only the parsed answer under a hash), no prompt. The
only data beyond what the API returns is the **file texts of the candidate's public repositories** (after the secret
redaction the question writer already applies) and the small public repo list above. Delete the folder to remove all of it.

**Question-set cache.** A new questions run for ANOTHER analysis is served at once, without GitHub or model calls, when a
saved set has the same fingerprint: the GitHub username (lower case), the score's `repo_fingerprint`, the list of
(skill, tier) pairs asked about, and `WRITER_SETTINGS_VERSION` (a constant in `skillverify_questions/config.py`, bumped
when the prompt or the checks change). The status shows `meta.cached: true` and `meta.cached_from` (the analysis id the
set was written for); `schema_version` stays 1. A changed fingerprint or writer version is a miss.

**Regenerate.** `POST /api/analyses/{id}/questions` with `{"regenerate": true}` skips the question-set cache for that run
(the file cache is still used) and overwrites the saved run when it finishes; a failed regeneration never wipes a good
saved run. Without it, a run that already exists (also one loaded from disk) is returned by GET, and a second POST is
`409 questions_already_started`. A run that is queued or running cannot be regenerated. The replace route keeps working
and records the replacement in the saved run; the saved `result` itself is not rewritten (the recruiter's screen keeps its
own copy of replacements, see the web step).

**File cache.** Keyed by repo full name, path and the repo's last push date (the validator's `last_commit_date`): a changed
date is a miss. Files over the existing size limit (`MAX_FILE_BYTES`) are not cached; at most 2000 files are kept and the
oldest are dropped first. Hits and misses are logged as counts only (`file cache hits=12 misses=0`).

**Retention.** When the server starts, saved analyses and question runs older than `SAVED_RESULTS_DAYS` days are deleted.

### New settings

| Setting (environment or `.env`) | Default | Allowed | What it does |
|---|---|---|---|
| `QUESTIONS_MIN_GAP_SECONDS` | 3 | 0 to 30 | minimum time between two calls to the same model |
| `QUESTIONS_MAX_WAIT_SECONDS` | 25 | 0 to 120 | the longest wait when every model is resting (0 switches waiting off) |
| `QUESTIONS_MAX_OUTPUT_TOKENS` | empty (`0`: no cap sent) | 500 to 8000 | the most tokens Groq may answer a question with (`max_completion_tokens`); empty sends nothing, as before. Shown as `questions_max_output_tokens` under `limits` in health |
| `SKILLVERIFY_DATA_DIR` | `api/_data/` | a folder | where the saved results live |
| `SAVED_RESULTS_DAYS` | 14 | 1 to 90 | retention of saved analyses and question runs |

The three numbers are read like the other limits (lazily; a missing, non-numeric or out-of-range value uses the default
with one log line that names the setting and never shows the value). `GET /api/health` shows `questions_min_gap_seconds`
and `questions_max_wait_seconds` under `limits`.

## Groq first for questions

The **question writer** (the questions run and the replacement route) has its own model chain that can mix two providers.
Groq is the primary; the Gemini chain is the fallback behind it. Job description and CV reading stay on Gemini only (see
`docs/QUESTIONS.md`, "Which calls use which provider").

**Configuration** (environment or `.env`, read once, lazily):

- `GROQ_API_KEY`: when empty or missing, every Groq entry is skipped silently and the app behaves exactly as with Gemini
  only.
- `QUESTIONS_MODEL_CHAIN`: comma-separated entries, same parsing rules as `GEMINI_MODEL_CHAIN`. A plain name is a Gemini
  model; a `groq:` prefix is a Groq model, for example `groq:openai/gpt-oss-120b,gemini-3.6-flash`. Invalid names are
  dropped with one log line that counts them (the text is not logged); duplicates are removed; at most 8 entries. A
  custom chain that ends up empty (for example only `groq:` entries and no key) falls back to the Gemini chain.
- Unset: `groq:openai/gpt-oss-120b` first, then the Gemini chain exactly as it is for the analysis (so
  `GEMINI_MODEL_CHAIN` still decides the Gemini entries).

**Rules** (in memory; one state per entry, `ready` or `cooling_down` with seconds left, shown by `GET /api/health`):

| Groq answers | What happens |
|---|---|
| HTTP 429 | That entry rests for the `Retry-After` seconds Groq sent when that is **shorter** than the usual cooldown (at least 1 s); otherwise the usual 120 s (1800 s when repeated). The run continues **in the same run** with the next entry. |
| 5xx, timeout, network problem | One quiet retry after 2 s. If it fails again, that entry is rested (120 s) and the next entry answers. |
| HTTP 401 or 403 | Groq is unusable: all Groq entries are skipped for the rest of the run and the next entry answers. The run never fails because of the Groq key. With no other entry the error is `ai_not_configured`. Groq is not rested, so a fixed key works on the next run. |
| HTTP 413, or a "request too large" reply | This one request is too big for Groq's per-minute token limit. The next entry answers **this request only**; Groq is not rested and is tried first again for the next request. |
| Empty reply, or a reply that is not a JSON object | The reply is read tolerantly first (code fences and text around the object are removed). If it is still unusable it counts as `bad_json` like Gemini replies, with a cause (`empty_response`, `cut_off`, `not_json`, `wrong_shape`) in `dropped[].causes`. The writer's one repair attempt goes to a **different ready entry** (the same one only when no other is ready), then a drop with reason `bad_json`. No provider change is counted. |

Gemini entries hand over the same way (see "Model chain and saved results"): a Gemini 429 or temporary failure rests that
entry and the next one answers, and a model Gemini does not know (404 on its first call) is set aside. When no entry is
left and the shortest cooldown is above `QUESTIONS_MAX_WAIT_SECONDS`, the run fails with `ai_rate_limited`
(`fallback_available: false`) and keeps what it wrote; when every entry is resting at the start of a run, it fails with
`ai_all_limited`, as before.

`meta.model` of a questions run is the provider-qualified entry that produced the result (`groq:openai/gpt-oss-120b`, or
a plain Gemini name), and `meta.fallback_used` is `true` when that is not the first entry of the chain. The key is never
returned, logged or put into an error.

## Reading chain

Reading the job description and the CV now has the same protection as the question writer: model handover, pacing, saved
results and a privacy guard. Nothing in `skillverify/*` changed; the parsers take any object with `generate_json`, so
`api/reading.py` wraps the models and is handed to them as their provider.

### What was found (Step 0, by reading the code; no real call was made)

- `api/pipeline.py` built ONE Gemini provider per run (`RetryingProvider(GeminiProvider(model))`) and passed the same
  object to `JDParser` and then to `CVParser`. Each parser makes ONE model call per document (`auto_add=False`, so no
  proposal call).
- The scoring chain moved on only when the FIRST job description call said the model is unknown (HTTP 404). A 429 ended
  the analysis with `ai_rate_limited` and rested the model for the NEXT run; a 503 was retried quietly 3 times (5, 10,
  20 s) on the same model and then ended as `ai_busy`. So in a live run a slow first attempt, then two limits, then a
  third attempt on the smallest model needed three user presses, and a different model could read each attempt.
- The question writer already had everything needed: `ModelChain` (per-entry cooldowns 120 s / 1800 s repeated / 3600 s
  unknown, a provider's Retry-After used only when shorter), `GroqProvider`, `RetryingProvider`, and the process-wide
  `Pacer` (a minimum gap per model name). The reading step reuses `ModelChain`, `RetryingProvider`, the Groq classes and
  the very same `Pacer` instance (so reading and question calls to one model queue behind each other).
- Nothing needed frozen code. One thing is deliberately NOT done: `ModelChain` instances are separate for reading
  (`deps.chain`) and for questions (`deps.questions_chain`), so a Gemini model rested by the question writer is not
  known to the reading chain and the other way round. Sharing them would change the question writer's order and cooldown
  behaviour, which this step must not do. The pacing gap IS shared.

### Handover

`ReadingProvider` (one per document) makes each call like this:

1. **Saved reading?** The exact text is looked up (see "Same input, same reading"). A hit answers with no model call
   and no pick, so even a server with every model resting can finish a repeated analysis.
2. Otherwise it takes the first reading-chain entry that is ready, spaced from the previous call to that model by
   `READING_MIN_GAP_SECONDS`, and calls it.
3. A **rate limit (HTTP 429)** or a **temporary failure (HTTP 500/502/503/504 or a network problem)** rests that entry
   (120 s, or 1800 s if its previous outcome was also a limit; a Retry-After is used only when SHORTER than that) and
   the SAME call, with the same text, goes to the next ready entry. A handover logs one line with codes and model names
   only: `reading handover doc=cv from=gemini-3.6-flash to=gemini-3.5-flash-lite reason=rate_limited`. The reasons are
   `rate_limited`, `temporary`, `not_found`, `key_rejected` and `too_large` (the last two only for a `groq:` entry,
   except `not_found`, which is for Gemini).
4. A model Gemini does not know (HTTP 404 on its first answer of the analysis) is set aside for an hour and the call
   goes to the next entry; a 404 after that model already answered stays `ai_not_configured`. A rejected Groq key sets
   Groq aside for that document; a request too large for Groq goes to the next entry without resting Groq.
5. **Every entry resting:** if the shortest rest is at most `READING_MAX_WAIT_SECONDS` AND the wait ends before the
   analysis limit, the reading waits (`reading waiting doc=jd seconds=5 for a model to be ready`) and continues, at
   most 3 times in a row. Otherwise the call ends with the usual code: `ai_rate_limited` (with `fallback_available`
   false, since nothing is ready), `ai_busy`, or `ai_all_limited` when nothing was even tried because every entry was
   already resting when the analysis started.
6. **Unusable output is not a handover.** A model that answers with JSON the parser cannot use (no `skills` list) goes to
   the parser, whose own rules apply (`jd_unreadable` / `cv_unreadable`); nothing is rested and nothing is saved, so a
   try again reads the document again.
7. **Quiet retries** of a temporary failure (5, 10, 20 s for Gemini; one 2 s retry for Groq) are kept only when no other
   entry is ready: while a neighbour is ready the failure hands over instead of waiting.

Each document is read by the first ready entry, so a handover on the job description usually carries the CV with it, but
the two documents can be read by different models. `meta.model` is the model that read the CV and `meta.fallback_used`
is true when either document was read by a model other than the first entry; the Score screen's note about a backup
model keeps using those two fields. `meta.readers` (see the route above) says who read what.

### Pacing and the time limit

`READING_MIN_GAP_SECONDS` (default 2) is the least time between two calls to the same model name; calls to different
models never wait for each other. A pause that would pass the analysis limit (`ANALYSIS_TIMEOUT_SECONDS`, 360 s unless
you changed it) is skipped, and so is a handover wait (point 5). The clock and the sleep are the injectable ones of
`api/pacing.py`, so tests run on a fake clock. `timings` still records every stage, a failed stage included, and the
job still ends with one of the existing error codes. (A single model call can take as long as its own request timeout;
the job-level limit that already existed still ends the analysis with `timeout` in that case.)

### Which models read: `READING_MODEL_CHAIN`

Same format as `QUESTIONS_MODEL_CHAIN`: comma-separated, a plain name is a Gemini model, a `groq:` prefix is a Groq model
(dropped without a `GROQ_API_KEY`); invalid names are dropped with one log line that counts them. **Unset, the reading
chain is the current Gemini chain (`GEMINI_MODEL_CHAIN`, else `GEMINI_MODEL` + the default) and Groq is NOT in it.** Groq
reads only if the owner adds a `groq:` entry. This step makes NO claim that Groq reads a CV or a job description as well
as Gemini: the owner must first compare the two live, on real documents (for example by running the same CV and job
description once with each and comparing the skills found and the score), before putting Groq in this setting.

### Same input, same reading

Each model answer that the parsers can use (a JSON object with a `skills` list) is saved in the existing SQLite store
(table `reading_cache`) under a key: the SHA-256 of the system prompt, the exact text that was sent (after the removal
below) and `READING_PROMPT_VERSION` (`api/reading.py`; bump it when reading changes in a way the prompts do not show).
A repeat of the same document, even from another analysis or after a restart, is answered from the store with no model
call. The saved value is the model name and the model's JSON answer, never the text that was sent. The parsers' own
deterministic steps (finding the contacts and the GitHub username, checking every quote against the text, mapping to the
taxonomy, tiering) run again every time on the real text, so the same input always gives the same parsed result and the
same score. A changed text, a changed prompt or a new `READING_PROMPT_VERSION` is a miss. At most 500 readings are kept
(oldest dropped first) and they are deleted with the other saved results after `SAVED_RESULTS_DAYS`. With saved results
off (`storage.enabled` false) every run reads again, as before.

### Privacy: e-mail addresses and phone numbers

Before any CV text goes to any model, `api/reading.py` removes every e-mail address and phone number from it (the CV
parser's own detectors; fixed placeholders `[EMAIL]` and `[PHONE]`). The name, the links and the skills stay. The key of
a saved reading is computed AFTER this, so the cache never sees the raw text and two CVs that differ only in their
contact lines are the same reading. Job descriptions are not changed.

**What the frozen parser still does, and why it is kept.** The CV parser finds the e-mail addresses, phone numbers and
the GitHub username itself, in memory, from the real text (`candidate.emails`, `candidate.phones`, the
`no_email_found` / `no_phone_found` warnings that reach the score as `cv_warnings`, and `github.username`). Removing the
contacts before the parser would change those fields and so the score's flags, which this step must not do, and the
GitHub username may be found next to the contact lines. So the real text stays inside the process (as it did), the
parser's own redaction already replaced the contacts in the prompt (as it did), and the API layer now guarantees it a
second time at the point where text leaves, and in the cache key. The parsed contacts live only in the kept
intermediates (memory); they are not returned, not logged and not saved (a saved analysis holds the result, the meta
and a small public repo list, as before).

**For the Upload screen (a website change for later, not done here):** "Your CV is sent to an AI service to read your
skills, but your phone number and e-mail address are removed first; the readings are kept on this server for up to 14
days so the same CV gives the same result." (If Groq is added to the reading chain, name Groq there as well.)

### New settings

| Setting (environment or `.env`) | Default | Allowed | What it does |
|---|---|---|---|
| `READING_MODEL_CHAIN` | the Gemini chain | model names, `groq:` prefix allowed | models that read the CV and the job description |
| `READING_MIN_GAP_SECONDS` | 2 | 0 to 30 | minimum time between two calls to the same model |
| `READING_MAX_WAIT_SECONDS` | 20 | 0 to 60 | the longest wait when every reading model is resting (0 switches waiting off) |

The two numbers are read like the other limits (lazily; a missing, non-numeric or out-of-range value uses the default
with one log line that names the setting and never shows the value) and are shown under `limits` in the health route.

## Gemini model chain

Different Gemini models have separate quotas, so the API keeps an ordered **chain** of models. The first is the main
model. *(Superseded for reading: since the "Reading chain" step each document is read by the first ready model and a limit
hands the same call over inside the run. The rules below describe the cooldown bookkeeping, which is unchanged.)*

**Configuration**, read at start-up (the `.env` file is read too):

- `GEMINI_MODEL_CHAIN`: comma-separated model names in priority order, for example
  `gemini-3.6-flash,gemini-3.5-flash,gemini-3.5-flash-lite`.
- Otherwise `GEMINI_MODEL` (if set) goes first, followed by the default chain.
- Otherwise the default chain, `DEFAULT_MODEL_CHAIN` in `api/settings.py` (model names change).
- Names must match the provider's pattern (letters, digits, `.`, `_`, `-`, up to 100 characters); invalid entries are
  dropped with one log line that counts them (the text is not logged). Duplicates are removed, the order is kept, and
  the chain is capped at 8 models.

**Rules** (in memory only; they reset when the server restarts):

- A run that ends with a Gemini 429 rests that model for 120 s (`RATE_LIMIT_COOLDOWN_SECONDS`). If that model's
  previous outcome was also a 429 with no successful run in between, it rests for 1800 s
  (`REPEATED_LIMIT_COOLDOWN_SECONDS`): it is probably out of daily quota. The job fails with `ai_rate_limited` and
  `fallback_available`.
- Every run (new or retried) picks the first model that is not resting. When a rest ends, that model is eligible
  again and, being earlier in the chain, wins over the backups.
- A successful run clears the model's "limited in a row" count. Other errors (503 after the quiet retries, key errors,
  parser errors, GitHub errors) change nothing.
- If the **first** Gemini call of a run says the model does not exist (HTTP 404), that model is set aside for 3600 s
  (`MODEL_UNAVAILABLE_SECONDS`) and the run continues with the next model, without user action, trying each model at
  most once.
- If every model is resting, the job fails at once with `ai_all_limited` and no Gemini call is made.

**Choose your fallback models.** Run this by hand (it calls Gemini once with your key and prints only model names):

```
python -m api.tools.list_models
```

It prints one model name per line for the models that support `generateContent`. Put the ones you want in
`GEMINI_MODEL_CHAIN`, best first. It never prints your key or the raw answer.

## Manual live test

This calls the real Gemini and GitHub APIs (your keys, your limits). From the project root, with the server running:

```bash
curl -s -X POST http://localhost:8000/api/analyses \
  -F "jd_file=@examples/sample_jds/data_analyst.txt" \
  -F "cv_file=@sample_cvs_v2/cv1_priya_data_analyst.pdf" \
  -F "github_username=octocat"
```

It prints `{"id": "..."}`. Then poll (repeat until `state` is `done` or `failed`):

```bash
curl -s http://localhost:8000/api/analyses/<id>
```

Leave out `github_username` to use the one found in the CV. If the job failed with `"retryable": true`:

```bash
curl -s -X POST http://localhost:8000/api/analyses/<id>/retry
```


## Assessments and student sessions

After the recruiter approves questions, "Create Assessment" saves them as a **locked snapshot** and returns a student
link. The student opens it, presses Start (one overall timer begins), writes code per question (autosaved) and submits.
The recruiter sees the status. Running code and grading are NOT part of this step (`POST .../run` exists but answers
`{"status": "unavailable"}`).

### What was found (Step 0)

- **The saved question run.** A finished run is `{status, message, questions[], skipped_skills, dropped, counts, ...}`.
  A question has `id` (`q_xxxxxxxx`), `kind` (`write_code` or `fix_code`), `question` (the text), `language`,
  `starter_code`, `reference_notes`, an optional `failing_example` and a `why` object (`repo`, `path`, `skill`, `tier`,
  `claimed`, `top_ranked`, `reason`, `symbols`). Replacement questions are saved BESIDE the run (`question_runs.replacements`,
  each `{"after", "question"}`); the run itself is never rewritten. The website holds "approved" and "edited text" only in
  its own state: nothing about them reached the server before this step.
- **Storage.** One SQLite file (`api/_data/skillverify.sqlite3`), opened lazily behind one lock, every method in one
  transaction; any storage error switches the store off with ONE plain log line and every method then does nothing and
  returns "nothing found" (so a request never fails because of storage). Retention follows `SAVED_RESULTS_DAYS`, applied
  at server start. The new tables follow the same pattern, and the manager keeps everything in memory too, writing
  through to the store when it is on, so the whole flow also works without storage.
- **Decision: how the server learns what was approved.** The create request carries the approved question ids and any
  edited text per id; the server takes everything else from the saved run (and its saved replacements). Nothing from the
  website is trusted for kind, starter code or language.

### Recruiter routes

`POST /api/analyses/{analysis_id}/assessments` (201) with
`{"time_limit_minutes": 75, "questions": [{"id": "q_1a2b3c4d", "text": "<edited text, optional>"}, ...]}`:

- 3 to 5 questions, no duplicates, every id in the saved run or its saved replacements. `time_limit_minutes` is
  optional (default 15 per question; 5 to 300). The order of the list is the question number.
- One assessment per analysis: a second create is `409 assessment_exists` with `error.assessment_id`.
- Response: `{assessment_id, status: "not_started", student_path: "/student/<token>", expires_at, time_limit_minutes,
  question_count, candidate_name, job_title}`.
- The snapshot holds, per question, only: `number`, `id`, `kind`, `language` (tag), `text` (the edited text if sent, else
  the original), `starter_code`. Candidate name and job title come from the analysis. The "why" material, reference
  notes, failing example, repo, file path, skill and tier are NOT copied into any student table. Later changes to the saved
  run never change an existing assessment.
- **Language tag**, from the question's file extension: `python`, `javascript` (`.js .mjs .cjs`), `typescript` (`.ts`),
  `jsx`, `tsx`, `java`, `sql`, `html` (`.html .htm`), `css` (`.css .scss .sass .less`), else `other` (for example a
  notebook). A SQL question (its own `language` is `sql`) is `sql` whatever file it was cut from.

`GET /api/assessments/{assessment_id}`: the same fields plus `status` (`not_started`, `in_progress`, `submitted`),
`started_at`, `submitted_at` (ISO or null), `seconds_left` (only in progress, from the server clock, rounded up; else
null), `submitted_automatically` (true when the time ran out) and `answers_with_code` (how many questions have saved
code that is not empty and not just the starter code) and `grading_status` (`null` before the attempt is submitted, then
`submitted`, `grading`, `graded` or `grading_incomplete`, see "Grading"). It never returns question text, answer code or a
grade. It also carries
`student_path` again, so the recruiter can copy the link. Unknown id: `404 assessment_not_found`.

### Student routes (`/api/student/{token}`; the token is the only credential)

| Route | Result |
|---|---|
| `GET` | Before start `{state: "not_started", first_name, job_title, question_count, time_limit_minutes}` (no questions). After start the same with `state: "in_progress"`, `seconds_left` and `questions`. After submit `{state: "submitted"}`. |
| `POST .../start` | Sets `started_at` once (a second call changes nothing and does not restart the timer); `deadline = started_at + time_limit`. Returns the in-progress payload. The 7-day expiry applies only before the start. |
| `PUT .../answers/{question_id}` | Body `{"code": "..."}`; saves (overwrites) exactly as typed. Returns `{saved_at, seconds_left}`. At most 100 000 characters. |
| `POST .../submit` | `{state: "submitted"}`; `submitted_automatically` false. |
| `POST .../run` | Body `{"question_id", "code"}`: runs the editor's current code once in the sandbox (Python, JavaScript, C, C++, Java and SQL). See "Code runner". |

An in-progress question is exactly `{id, number, kind, language, text, starter_code, code, can_run}` (plus `sample_tables`
for a SQL question with a sample database, see below); `code` is the
latest saved code (the starter code until the first save) and `can_run` is `true` only when the sandbox can run that
language right now AND the question is runnable (see "Code runner"). `first_name` is the first
word of the candidate's name (null when there is no name); the last name and e-mail are never sent.

**Time.** The server clock is the only clock. A session is past its deadline at `started_at + time_limit`; a save is still
accepted for **10 more seconds** (the constant `assessments.GRACE_SECONDS`). Any student or recruiter request that finds an
in-progress assessment at or past `deadline + grace` submits it automatically with `submitted_automatically: true` and
`submitted_at` = the deadline; the same check runs once for every in-progress assessment when the server starts. The
timer itself has no thread; only grading (see "Grading") uses one background worker. After an automatic submit a save
answers `409 time_is_up`.

### Error codes (a closed set; `{"error": {"code", "message", "retryable": false}}`)

| Status | Code | When |
|---|---|---|
| 400 | `too_few_questions`, `too_many_questions`, `unknown_question`, `duplicate_question`, `bad_time_limit` | the create request, as named |
| 400 | `bad_question_text` | an edited text that is not a string of 1 to 5000 characters |
| 400 | `bad_request` | a body that is not the expected JSON (create, save or run; run needs a string `question_id` and a string `code`) |
| 404 | `analysis_not_found`, `assessment_not_found` | unknown id |
| 409 | `analysis_not_ready` | the analysis has no finished questions |
| 409 | `assessment_exists` | an assessment already exists for this analysis (`error.assessment_id`) |
| 404 | `link_invalid` | an unknown OR malformed token (the same answer) |
| 410 | `link_expired` | past `expires_at` and not started |
| 409 | `already_submitted` | any student route except a plain `GET`, after a submit |
| 409 | `not_started` | save, submit or run before start |
| 409 | `time_is_up` | a save after the grace, or after an automatic submit; a run from the deadline on |
| 413 | `answer_too_large` | more than 100 000 characters |
| 404 | `question_not_found` | a question id that is not in this assessment |
| 409 | `not_submitted` | Grade again or an override before the student submitted |
| 400 | `bad_verdict`, `bad_note` | an override whose verdict is not `pass`, `partial`, `fail` or `null`, or whose note is over 2000 characters |

### What is stored, privacy and retention

- **Tables** (same SQLite file): `assessments` (id, analysis id, the student token, created, expires, time limit,
  candidate name, job title, the student-facing question snapshot as JSON, started, submitted, automatic flag, last
  activity) and `assessment_answers` (assessment id, question id, the code exactly as typed, saved time).
- The student token is returned only by the create response and `GET /api/assessments/{id}` (`student_path`). It is never
  written to a log. Logs carry assessment ids, counts and states only: never a token, a name, a question or answer code.
  Answer code is never returned by any recruiter route in this step.
- **Retention.** Assessments and answers follow `SAVED_RESULTS_DAYS` (default 14), counted from the last activity, applied
  at server start. An assessment that is `in_progress` is never deleted. An assessment that was **submitted** (with its
  answers, grades, overrides and private notes) follows `SUBMITTED_RESULTS_DAYS` instead (default 90, 1 to 365; never
  shorter than `SAVED_RESULTS_DAYS`), through the same start-up cleanup.
- **New setting:** `ASSESSMENT_LINK_DAYS` (default 7, 1 to 30; same loader rules as the other numbers: a bad value uses
  the default with one log line that never shows the value). It is how long a link can be used to START an assessment.
- CORS now also allows `PUT` (the autosave).

### Grading

Rules, prompt and score are in `docs/GRADING.md`. Grading is for the recruiter only: no student route says anything about
it, not even whether it is running.

- **When.** Right after an attempt is finalised: the student's `POST .../submit`, or the timer ending (found by any request,
  or at server start). It runs in one background worker, one question at a time; the student's response never waits for it.
  It starts once per attempt. The first time, every question is graded; **Grade again** only the questions that failed or
  never finished.
- `GET /api/assessments/{assessment_id}/grading` (200; unknown id `404 assessment_not_found`):

```json
{"assessment_id": "as_1a2b3c4d5e6f",
 "attempts": [{
   "status": "graded", "submitted_at": "2026-12-01T11:20:00+00:00",
   "grading_started_at": "...", "grading_finished_at": "...",
   "questions": [{"question_id": "q_0001", "number": 1, "kind": "fix_code", "language": "python",
     "skill": "Python", "tier": "must_have", "weight": 3,
     "status": "graded", "verdict": "pass", "reason": "It does what was asked.", "basis": "ran",
     "provider": "gemini", "model": "gemini-3.6-flash", "failure": null, "finished_at": "...",
     "override_verdict": null, "override_note": null, "override_at": null,
     "effective_verdict": "pass", "effective_source": "ai"}],
   "score": {"questions": [{"question_id": "q_0001", "number": 1, "weight": 3, "verdict": "pass",
                            "source": "ai", "credit": 1.0, "points": 3.0}],
             "total_points": 3.0, "total_weight": 3, "score": 100.0, "complete": true}}]}
```

  `status` of the attempt: `null` (not submitted), `submitted` (finalised, grading not started or queued), `grading`,
  `graded` (every question has a verdict, from the model or from the recruiter) or `grading_incomplete` (finished with
  at least one question without a verdict: Grade again). A question's `status` is `pending`, `graded` or `failed`
  (`failure` is a short fixed sentence, never a provider message). `verdict` and `reason` are the model's and are never
  overwritten. `basis` is `ran` (graded on the real output of running the student's code) or `read` (the model read the
  code and predicted the output). `effective_verdict` is the override when there is one, else the model's. `score.score`
  is `null` and `complete` is `false` until every question has an effective verdict.
- `POST /api/assessments/{assessment_id}/grading/retry` (202): `{"started": true|false, "grading_status"}`. It grades only
  the questions that failed or never finished; a graded or overridden question is not touched; nothing starts while a run
  is queued or running (`started` false). `409 not_submitted` before the student submitted.
- `PUT /api/assessments/{assessment_id}/questions/{question_id}/override` with `{"verdict": "pass"|"partial"|"fail"|null,
  "note": "<optional, up to 2000 characters>"}`: sets the recruiter's own verdict (also for a question the model could not
  grade). `{"verdict": null}` removes it and the AI verdict counts again. Returns the same view as `GET .../grading`.
  Errors: `400 bad_request`, `400 bad_verdict`, `400 bad_note`, `404 question_not_found`, `409 not_submitted`.
- **Added for the results screen** (all recruiter-only; a student token is not an assessment id: `404 assessment_not_found`):
  - `GET .../grading` now also carries `candidate_name`, `job_title`, `cutoff` (number 0 to 100 or `null`), and per
    attempt `overall_note` (string or `null`). Per question it adds `text`, `answer` (the student's final code, the
    starter code when nothing was saved), `history` (earlier AI grades, newest first, at most 5, each
    `{verdict, reason, basis, provider, model, finished_at}`), `regrading` (true while it is being graded again) and
    `regrade_failed` (the last regrade failed and the earlier AI grade was kept). Reference notes are never in the response.
  - `POST /api/assessments/{assessment_id}/questions/{question_id}/regrade` (202, `{"started", "grading_status"}`): grade
    that one question again, also if it is graded. Overrides stay; the replaced AI grade goes to the history; a failed
    regrade keeps the earlier grade. `404 question_not_found`, `409 not_submitted`, `409 grading_running` (a run is queued
    or running).
  - `POST /api/assessments/{assessment_id}/grading/regrade` (202): the same for every question. Same errors.
  - `PUT /api/assessments/{assessment_id}/cutoff` with `{"cutoff": 0..100 | null}`: saves the marker and answers with the
    grading view. `400 bad_cutoff` (not a number, a boolean, out of range, not finite), `400 bad_request` (any other
    body), `409 not_submitted`. It changes no grade or score.
  - `PUT /api/assessments/{assessment_id}/note` with `{"note": "<text>" | null}`: the overall note (trimmed; empty or null
    removes it; at most 2000 characters). `400 bad_overall_note`, `400 bad_request`, `409 not_submitted`.
  - New error codes: `409 grading_running`, `400 bad_cutoff`, `400 bad_overall_note`.
  - **Stored:** one more additive table, `assessment_review (assessment_id, cutoff, note)`, created on open when missing and
    purged with its assessment. Grades gain `history`, `regrading` and `regrade_failed` inside their JSON; older rows load
    with those at their defaults.
- None of these routes accepts a student token (it is not an assessment id: `404 assessment_not_found`).
- **Stored** (additive, created on open when missing, so an older database opens unchanged): `assessment_grading` (state
  per attempt), `assessment_grades` (one JSON grade per question) and `assessment_private` (reference notes, skill and tier
  per question, kept apart from the student-facing snapshot). At start-up an attempt left `queued` or `running` by a
  stopped server is closed: its open questions are failed ("Grading was interrupted ...") so it reads `grading_incomplete`.
- **New settings:** `GRADER_PROVIDER_ORDER` (comma list, same format as `QUESTIONS_MODEL_CHAIN`; unset: the Gemini chain,
  strongest first, then Groq as the backup when a `GROQ_API_KEY` is set) and `SUBMITTED_RESULTS_DAYS` (default 90).

## Code runner

The student's Run button runs Python, plain JavaScript, C, C++ and Java in a short-lived Docker container. It is plain Docker (not
Judge0, which needs cgroup v1). SQL runs too, against a sample database that ships with the question (see "SQL questions and the sample database").
React, TypeScript and every other language stay "reviewed from your code". A run
result is only shown to the student: it is **not stored**, and grading never uses it (grading runs the final code itself,
see "Grading").

### What was found (Step 0, by reading the code before the change)

- The route `POST /api/student/{token}/run` was `AssessmentManager.run` in `api/assessments.py`: it checked the token and
  the state rules and answered `{"status": "unavailable"}`; nothing ran. It is wired in `api/app.py` (`student_run`).
- `can_run` was built in `AssessmentManager._running` and was always `false`.
- `GET /api/health` is in `api/app.py`; numbers come from `api/settings.py` (a lazy loader, `load_dotenv()` only at the
  first read, a bad value is the default plus one log line that never shows the value).
- Everything that talks to the outside world is injected through `pipeline.Dependencies`; the runner is one more field
  (`runner`, `None` = no runner, the Run button stays off).

### `POST /api/student/{token}/run`

Body `{"question_id": "...", "code": "..."}` (the current editor text, at most 100 000 characters). State rules as for a
save: `404 link_invalid`, `410 link_expired`, `409 already_submitted`, `409 not_started`, `409 time_is_up` (from the
deadline on: a save is still welcome during the 10-second grace, a run is not; automatic submit is unchanged),
`404 question_not_found`, `400 bad_request`, `413 answer_too_large`. Then, always `200`:

| Answer | When |
|---|---|
| `{"status": "not_runnable"}` | the question is in a language the runner does not run, its starter code fails the check below, or it is a SQL question without a sample database |
| `{"status": "unavailable", "reason": "docker_not_running" \| "image_missing" \| "disabled"}` | the sandbox is off or cannot run this language right now |
| `{"status": "limit"}` | `RUN_MAX_PER_ASSESSMENT` runs were used |
| `{"status": "wait", "retry_after_seconds": n}` | less than `RUN_MIN_GAP_SECONDS` since this assessment's last run |
| `{"status": "busy"}` | `SANDBOX_MAX_CONCURRENT` runs are going; the request is not queued, and a busy answer does not count |
| `{"status": "ok" \| "error" \| "timeout", "stdout", "stderr", "exit_code", "seconds", "truncated", "phase"}` | it ran. `ok` = exit code 0; `error` = non-zero (or stopped for printing too much, or killed for memory: `stderr` says so in a plain line); `timeout` carries "The run took longer than N seconds and was stopped." in `stderr`. `seconds` has one decimal; `exit_code` is null when the run was stopped. `phase` is `"compile"` when a compiled language failed to compile (`status: "error"`, the compiler's messages in `stderr`, `exit_code` null) and `"run"` otherwise. For a **SQL** question the answer also has `result_table` (below). A SQL submission with no SQL in it (empty, or only comments and semicolons) is answered `status: "error"`, `stderr: "There is no SQL to run."`, `result_table: null`, without starting a container and without counting as a run. |

The counters (last run time and number of runs per assessment) are **in memory only**: a server restart resets them.
Nothing else about a run is kept: not the code, not the output. Logs hold the assessment id, the language, the status
and the seconds, never code or output. The run is done outside the assessment lock and in a worker thread, so autosave
and every other request are never held up by a run. A run does not save the answer; autosave is unchanged.

### Indented excerpts (Python and JavaScript)

A question's code is often a method or a class body cut out of a class, so every line is indented. Before the runnable check
AND before running, the common leading indentation is removed (`textwrap.dedent`, table field `dedent`): only the columns
change, every line keeps its line number, so tracebacks point to the right line. Code whose lines share no common indent is
left as it is. Names defined elsewhere in the original file (`List` without `from typing import List`, `self`, a helper
function) are not checked: they give a normal `NameError`, shown as an ordinary error. Known limit: students add their own
imports and a test call.

### `can_run` and the runnable check (a heuristic that errs toward "not runnable")

`can_run` is true only when the sandbox can run the question's language right now AND the question is runnable. It is
computed whenever the student payload is built (never stored). Runnable means the language is `python` or `javascript`
and a text check of the STARTER code passes (`api/runnable.py`):

- **Python:** the code parses with `ast`, and every imported top-level module is in `sys.stdlib_module_names` (a relative
  import is not runnable).
- **JavaScript:** only imports and `require("...")` of Node built-ins (also `node:` and sub-paths such as `fs/promises`);
  no dynamic `import()`; no `require(name)` with a non-literal; none of `document`, `window`, `navigator`,
  `localStorage`, `sessionStorage` (`fetch` is not listed: it fails naturally with no network); no JSX (a tag after
  `return (`, `=>` or `(`, or a closing tag `</x`).

- **C and C++:** not runnable when the starter has a local quoted include (`#include "x.h"`); `<...>` includes are fine.
- **Java:** not runnable when it imports anything outside `java.` and `javax.` (Spring, Android, ...). A `package ...;` line
  is fine: the in-container script blanks it before compiling. A `main` method is not required in the starter: students add
  their own `main` and test call.
- The language tag comes from the question's file: `.c`, `.h` are `c`; `.cpp`, `.cc`, `.cxx`, `.hpp`, `.hh` are `cpp`;
  `.java` is `java`. Stored assessments are not changed.

It is a heuristic and it refuses on doubt (for example a key named `window` in an object, or `</div>` inside a string):
a question wrongly refused is simply reviewed from the code, while one wrongly allowed shows the student a confusing
import error. Known limit: a Python function that uses a name defined elsewhere in the original file passes the check
and fails when run with a normal `NameError`, shown to the student as an ordinary error.

### The runner (`api/runner.py`)

`Runner` is the interface (`run(language, code) -> RunResult`, `availability()`, `cleanup()`); `DockerRunner` implements
it. It is built to be replaced: a cloud runner, or Judge0, can implement the same three methods. `RunResult` has
`status` (`ok`, `error`, `timeout`, `busy`, `unavailable`), `stdout`, `stderr`, `exit_code`, `seconds`, `truncated`,
`phase` (`"run"` now; `"compile"` is for a later step) and `reason`. Tests inject a fake command executor, so the normal
suite never starts Docker.

### Compiled languages (C, C++, Java)

Compile and run happen in ONE container. The container command is a fixed argument list ending in `sh -c '<script>'`;
the script is a constant string in `api/runner.py` (`C_SCRIPT`, `CPP_SCRIPT`, `JAVA_SCRIPT`). The student's code is never part
of it: it arrives on stdin only, the script writes it to a file under `/tmp`, compiles it and runs the result with an empty
stdin. Quotes, `$(...)`, backticks, `;` and a line `EOF` in the code are plain text (proven with real containers).

- C: `gcc -x c -O0 -o /tmp/prog /tmp/src.c -lm`. C++: `g++ -x c++ -std=c++17 -O0 -o /tmp/prog /tmp/src.cpp`.
- Java: the file name must match the public class, so the script reads it from the code INSIDE the container with a fixed
  `sed` expression that can only produce `[A-Za-z0-9_]` (`Main` when there is no public class). A `package` line is blanked
  (same line numbers). `javac -d /tmp/out`, then `java -Xmx192m -XX:+UseSerialGC -XX:TieredStopAtLevel=1` on the class that
  holds `public static void main` (the last class declared before it); if that class file does not exist, the file's class,
  then `Main`. No `main` at all gives Java's own "Main method not found" error.
- **Compile failure vs run failure.** A failed compile ends the script with the reserved exit code **222**; the runner then
  answers `phase: "compile"`. A program that itself exits with 222 is changed to 1 by the script before it exits, so a
  program can never pretend to be a compile failure. A program stopped by a signal (for example a crash) gets one plain
  stderr line "The program was stopped by signal N." (not for 137, which has the memory line).
- **Deadline.** `RUN_TIMEOUT_SECONDS` plus `COMPILE_EXTRA_SECONDS` (compiled languages only) is the one deadline for compile
  and run together; a timeout answers `timeout` with "The run took longer than N seconds and was stopped." (N is the total).
  Kill, `docker rm -f`, the output cap (compiler output counts), concurrency and the gap and total caps are unchanged.
- **Resources** (table fields): memory is `max(SANDBOX_MEMORY_MB, minimum)` and at most 1024 MB, minimums Python 256, C 256, C++ 512,
  Java 512 (SQL has none: it keeps `SANDBOX_MEMORY_MB`, 128 MB by default); process limit C and C++ 128, Java 256 (the JVM and compilers start many threads); `/tmp` is
  `rw,exec,nosuid,size=64m` (Docker mounts tmpfs `noexec`, and the compiled program lives in `/tmp`); plus
  `-e TMPDIR=/tmp -e HOME=/tmp`. Python and JavaScript keep exactly their earlier flags (64 processes, `rw,size=16m`).
- Images: C and C++ share `SANDBOX_IMAGE_GCC` (`skillverify/gcc:1`, see "Sandbox images and packages"), Java uses
  `SANDBOX_IMAGE_JAVA` (`eclipse-temurin:21-jdk-alpine`, `docker pull eclipse-temurin:21-jdk-alpine`). Availability is checked once per image.
- Known limits: the first run of a compiled language is slower (a hello world takes about 1 s for C, 1 to 1.5 s for C++, 2 s
  for Java; compile is included); only the one file is sent, so local headers and project dependencies are not available;
  Java needs a class with a `main` method; programs cannot read input (stdin is empty).

Everything per language is ONE table, `LANGUAGES` in `api/runner.py` (display name, image setting name and default
image, the fixed in-container command, memory, `min_memory_mb`, `pids`, tmpfs options, extra env, `compiled`, `dedent` and the
starter-code check). The runner,
the health `languages` map, `can_run`, the availability check and the start-up clean-up are all driven by it. There are five
entries (`python`, `javascript`, `c`, `cpp`, `java`); a further language is one more entry.

On the host there is never a shell (never `shell=True`). One Python or JavaScript run is exactly this argument list; a
compiled run differs only in the memory, `--pids-limit`, `--tmpfs`, the two extra `-e` values and the command (above):

```
docker run --rm -i --name sv-run-<16 random hex> --pull never --network none --memory <M>m --memory-swap <M>m
  --cpus <C> --pids-limit 64 --read-only --tmpfs /tmp:rw,size=16m --cap-drop ALL --security-opt no-new-privileges
  --user 65534:65534 -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONUNBUFFERED=1 --ulimit nofile=64:64 <image> <python|node> -
```

No volumes, no ports, no host environment. The student's code goes on **stdin only** (never on the command line, never in
a host file, never mounted). `--pull never` is an addition to the specified list: it guarantees a missing image is never
pulled in the middle of a student's run (the availability check normally prevents the run first).

- **Time:** `RUN_TIMEOUT_SECONDS`. On timeout the runner runs `docker kill <name>` (killing the docker command alone does
  not stop the container on Windows), stops the process, then `docker rm -f <name>` as a safety net.
- **Output:** each stream is read in 4 KB chunks and decoded as UTF-8 with replacement; at `RUN_MAX_OUTPUT_CHARS` per
  stream reading stops, the container is killed and `truncated` is true. Output is never held unbounded.
- **Concurrency:** a semaphore of `SANDBOX_MAX_CONCURRENT`; none free means `busy` at once.
- **Availability** (cached 30 seconds): `docker version`, then `docker image inspect <image>` per language. Docker not
  reachable: `reason: "docker_not_running"`; an image missing: `"image_missing"` for that language. Nothing is pulled
  for the student. Build the three images once: `docker\build-images.bat` (see "Sandbox images and packages").
- **Start-up clean-up:** if Docker is available, containers named `sv-run-*` (`docker ps -aq --filter name=sv-run-`) are
  removed with `docker rm -f`; a failure is one plain log line and never stops the app.
- **Health:** `sandbox: {enabled, available, languages: {<language>: bool}, reason}`. `reason` is `null`, `"disabled"`,
  `"docker_not_running"` or `"image_missing"` (some image missing). With `"image_missing"` there is also a `hint` that
  tells the owner to run the build script. There is no silent fallback to a plain image.

### New settings (environment or `.env`; a bad value is the default with one plain log line that never shows it)

| Setting | Default | Allowed |
|---|---|---|
| `SANDBOX_ENABLED` | `true` | `true` / `false` |
| `SANDBOX_MEMORY_MB` | 128 | 64 to 512 |
| `SANDBOX_CPUS` | 0.5 | 0.25 to 2 |
| `RUN_TIMEOUT_SECONDS` | 10 | 2 to 30 |
| `RUN_MAX_OUTPUT_CHARS` | 20000 | 1000 to 100000 (per stream) |
| `SANDBOX_MAX_CONCURRENT` | 2 | 1 to 8 |
| `RUN_MIN_GAP_SECONDS` | 2 | 0 to 30 (per assessment) |
| `RUN_MAX_PER_ASSESSMENT` | 60 | 5 to 500 |
| `SANDBOX_IMAGE_PYTHON` | `skillverify/python:1` | `[a-z0-9._/:-]+`, else the default |
| `SANDBOX_IMAGE_NODE` | `skillverify/node:1` | `[a-z0-9._/:-]+`, else the default |
| `SANDBOX_IMAGE_GCC` | `skillverify/gcc:1` | `[a-z0-9._/:-]+`, else the default (C and C++) |
| `SANDBOX_IMAGE_JAVA` | `eclipse-temurin:21-jdk-alpine` | `[a-z0-9._/:-]+`, else the default |
| `COMPILE_EXTRA_SECONDS` | 10 | 0 to 30 (added to the time limit of compiled languages only) |
| `SANDBOX_MAX_SQL_ROWS` | 200 | 10 to 1000 (rows of a SQL result sent to the student) |
| `SAMPLE_MAX_TABLES` | 6 | 1 to 12 (tables and views in one sample database) |
| `SAMPLE_MAX_ROWS` | 200 | 1 to 1000 (rows per table) |
| `SAMPLE_MAX_CHARS` | 60000 | 1000 to 200000 (characters of setup SQL) |
| `SAMPLE_MAX_COLUMNS` | 40 | 1 to 100 (columns per table) |

### Sandbox images and packages

Student code runs in our own images with a fixed, reviewed set of common packages **baked in at build time**. Runs
stay `--network none`, and nothing is ever installed at run time. A starter that imports a package which is not on the
lists below keeps its question "reviewed from your code" (not runnable): there is no "install whatever the repo needs".

| Image | Tag | Built from | Used by | On disk |
|---|---|---|---|---|
| Python | `skillverify/python:1` | `python:3.12-slim` (Debian, so the numeric wheels install without compiling) | Python and SQL | 920 MB |
| Node | `skillverify/node:1` | `node:22-alpine` | JavaScript | 297 MB |
| GCC | `skillverify/gcc:1` | `gcc:14` | C and C++ | 2.38 GB (the `gcc:14` base is 2.18 GB) |

Java is not part of this: it keeps `eclipse-temurin:21-jdk-alpine` and has no extra libraries.

**Building.** `docker\build-images.bat` (Windows) or `sh docker/build-images.sh` builds all three and prints their tags and
sizes; see `docker/README.md` (also how to rebuild after editing a list). The first build downloads packages and base
images (about two minutes with a warm cache). One source of truth per language lives in `docker/`:
`python-requirements.txt` (pinned, with `python-constraints.txt` for the dependencies of those packages),
`node-packages.json` (pinned) and `gcc.Dockerfile`. `api/runnable.py` holds the matching allowlists (`PYTHON_PACKAGES`,
`NODE_PACKAGES`, the header lists) and tests keep them in step without Docker: every installed package has an entry and
every entry is installed. The image settings (`SANDBOX_IMAGE_PYTHON`, `SANDBOX_IMAGE_NODE`, `SANDBOX_IMAGE_GCC`) default
to these tags. A missing image is reported as `image_missing` for its languages (health carries a `hint` naming the
build script); the old plain images are never used instead.

**Isolation is unchanged:** `--network none`, `--read-only`, `--cap-drop ALL`, `--user 65534:65534`, `no-new-privileges`,
pids, memory, CPU and open-file limits, the code on stdin only, nothing stored. The Python image sets `HOME=/tmp`,
`MPLCONFIGDIR=/tmp/mpl`, `MPLBACKEND=Agg`, `PYTHONDONTWRITEBYTECODE=1` and `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`,
`MKL_NUM_THREADS` = 1 (otherwise numpy can use up the process limit), so a read-only root filesystem works.

**No network at run time.** Code that tries the network fails with the normal error. For example
`requests.get("http://example.com")` raises `requests.exceptions.ConnectionError` (it fails in under a second, it does not
hang) and the run ends normally. This is expected: the packages are there so imports work, not so code can fetch things.

**What counts as installed: everything in the image, dependencies included.** The "can this run?" check does not use
the chosen lists below on their own: real code also imports packages that are only there because something else needs them
(`urllib3`, `certifi`, `idna`, `charset_normalizer`, `werkzeug`, `jinja2`, `markupsafe`, `itsdangerous`, `blinker`,
`starlette`, `anyio`, `typing_extensions`, `soupsieve`, and for Node `qs`, `debug`, `accepts`...). The truth comes from the
image, in two generated files that are committed in `docker/`:

* `python-import-names.txt` (71 names) is made by `docker/list-python-modules.py`, run inside `skillverify/python:1`
  (`importlib.metadata.packages_distributions()`). `api/runnable.py` allows the standard library plus these names; if the file is
  missing it falls back to the import names of `PYTHON_PACKAGES`. Excluded by the script: `__pycache__` and `_yaml` (private helpers;
  `_pytest` is kept, it is pytest's real import name), standard library names (allowed anyway) and the project-like names
  `test`, `tests`, `testing`, `util`, `utils`, `main`, `app`, `config`, `models`, `solution`, `src`, `lib`, `common`, `core`,
  `helpers`, `settings`, `setup`, `docs`, `examples`, `scripts`, `benchmarks`. None of those was installed in the image, so the
  rule is a guard for future rebuilds. `six` is not installed, so it is not allowed either.
* `node-package-names.txt` (110 names) is made by `docker/list-node-packages.js`, run inside `skillverify/node:1` (the folders of
  `/opt/sandbox/node_modules`, scoped packages as `@x/y`; hidden folders, `.bin` and folders without a `package.json` are
  left out). `NODE_PACKAGES` is that list (fallback: the nine chosen packages, `NODE_CHOSEN_PACKAGES`); a sub-path such as `lodash/fp` or
  `@x/y/z` counts as its package. `react` is not in it, so React stays unsupported.

**Regenerate both files after every image rebuild** (commands in `docker/README.md`; the build scripts carry them as an optional step). **Project-local module names
are never allowed:** `util`, `utils`, `app`, `config`, `tests`..., relative imports, `./helpers` and anything else that is not in
the image keep the question not runnable, whatever the repo has in its folders. Tests check that none of those names is in
a list, that each list has no duplicates or garbage lines, and (opt-in, real Docker) that every Python name imports.

**Python packages** (pinned versions built and verified together; Python 3.12):

| pip name | Version | Import names allowed |
|---|---|---|
| `requests` | 2.34.2 | `requests` |
| `PyYAML` | 6.0.4 | `yaml` |
| `Flask` | 3.1.3 | `flask` |
| `Flask-Cors` | 6.0.5 | `flask_cors` |
| `Flask-SocketIO` | 5.7.2 | `flask_socketio` |
| `python-socketio` | 5.19.0 | `socketio` |
| `FastAPI` | 0.168.0 | `fastapi` |
| `pydantic` | 2.14.4 | `pydantic` |
| `httpx` | 0.29.0 | `httpx` |
| `SQLAlchemy` | 2.1.10 | `sqlalchemy` |
| `pymongo` | 4.20.3 | `pymongo`, `bson`, `gridfs` |
| `mongomock` | 4.3.0 | `mongomock` |
| `numpy` | 2.5.5 | `numpy` |
| `pandas` | 3.1.2 | `pandas` |
| `scikit-learn` | 1.10.0 | `sklearn` |
| `scipy` | 1.18.1 | `scipy` |
| `matplotlib` | 3.11.2 | `matplotlib`, `mpl_toolkits`, `pylab` |
| `pytest` | 9.2.0 | `pytest`, `_pytest` |
| `beautifulsoup4` | 4.15.0 | `bs4` |
| `python-dateutil` | 4.0.0 | `dateutil` |
| `Jinja2` | 3.1.6 | `jinja2` |
| `click` | 8.5.1 | `click` |
| `tqdm` | 4.70.1 | `tqdm` |

A Python import is allowed when its top-level module is in the standard library (`sys.stdlib_module_names`) or one of the
import names above. Relative imports, project-local modules and every other package keep the question not runnable.

A starter whose only problem is an empty function or method body (comment only, such as `# TODO: implement`) counts as
runnable: for the check alone a copy gets a `pass` in each empty block (at most 5), and the imports rule is applied as
above (`from util import *` still makes it not runnable). The runner still runs exactly what the student submits, so the
untouched stub gives Python's normal `IndentationError`. No other language gets this repair.

**Memory (measured in a real container, `--memory-swap` equal to `--memory`).** Importing `numpy`, `pandas`, `sklearn`,
`matplotlib` and `scipy` together and fitting a small `LinearRegression` peaks at about 145 MB (it ran at 160 MB and was
killed at 128 MB); building a small `DataFrame` peaks at about 44 MB. So the Python language has a 256 MB minimum
(`max(SANDBOX_MEMORY_MB, 256)`). SQL uses the same image but keeps `SANDBOX_MEMORY_MB` (128 MB by default): it only needs
`sqlite3`.

**JavaScript packages** (CommonJS and ES modules both work):

| npm package | Version |
|---|---|
| `lodash` | 4.18.1 |
| `express` | 5.3.0 |
| `axios` | 1.22.0 |
| `uuid` | 14.0.3 |
| `dayjs` | 1.11.23 |
| `moment` | 2.31.0 |
| `validator` | 13.15.35 |
| `cors` | 2.8.6 |
| `jsdom` | 31.2.0 |

Packages sit in `/opt/sandbox/node_modules`. Node's ES module loader ignores `NODE_PATH`, so the container working directory
is set to `/opt/sandbox` (`-w /opt/sandbox`); that makes `require("lodash")` and `import _ from "lodash"` (and sub-paths such
as `lodash/fp`) both resolve (checked in a real container). The code still arrives on stdin only. A package import is
allowed when its name (the part before the first `/`) is in `NODE_PACKAGES` or it is a Node built-in. Dynamic `import()`,
relative imports, JSX, TypeScript syntax (type annotations, `interface`, `type`, `enum`, `as`) and everything else stay not
runnable. React is not supported.

**Browser code (jsdom).** Code that uses `document`, `window`, `navigator`, `localStorage`, `sessionStorage`,
`HTMLElement`, `CustomEvent`, `new Event(...)` or `instanceof Node/Event` is now runnable. The API decides from the code
text which of two CONSTANT commands to use: `node -` or `node -r /opt/sandbox/dom-prelude.cjs -` (never text built from
student input). The prelude (`docker/dom-prelude.cjs`, baked into the image) creates one JSDOM instance and exposes `window`,
`document`, `navigator`, `localStorage`, `sessionStorage`, `HTMLElement`, `Node`, `Event` and `CustomEvent` as globals. A
function that does `document.createElement("article")`, sets `textContent` and appends children can be printed with
`card.children[0].textContent`. `fetch`, XHR and the network do not work (no network). A class named `Node` (a linked
list) does not switch the DOM on.

**C and C++.** Both use `skillverify/gcc:1`, which adds `libsqlite3-dev`, `nlohmann-json3-dev`, `libboost-dev` (headers only),
`zlib1g-dev` and `libssl-dev`. The compile step links `-lsqlite3 -lz -lssl -lcrypto -lm -lpthread` (harmless when unused);
`nlohmann/json.hpp` and Boost headers need no flag. A local `#include "..."` still makes a question not runnable. An
`#include <...>` is allowed when it is a standard C header, a POSIX header (a constant list in `api/runnable.py`), one
of `sqlite3.h`, `zlib.h`, `zconf.h`, `openssl/...`, `nlohmann/...`, `boost/...`; for C++ also the standard C++ headers and
`<bits/stdc++.h>`. Any other angle-bracket header (`curl/curl.h`, `gtest/gtest.h`, `SDL2/...`) and `<iostream>` in C
make the question not runnable. Measured: a program that includes a few Boost headers and `nlohmann/json.hpp` compiles and
runs in about 4.5 to 7 s in a fresh container and needs more than 320 MB (it failed at 256 and 320 MB, ran at 384 MB), so C++ has
a 512 MB minimum; the same program with only Boost headers needs about 2.3 s. C keeps 256 MB. The compile deadline is still
`RUN_TIMEOUT_SECONDS + COMPILE_EXTRA_SECONDS` (20 s by default).

**Still not runnable:** React/JSX, TypeScript, local project modules and files, any package or header not listed above,
Java libraries (only the JDK), and anything that needs the network or a database server.

**Hosted runners.** A future hosted runner (Judge0, E2B) will need equivalent templates, built from the same
Dockerfiles and lists in `docker/`. Nothing is built for them now.

### SQL questions and the sample database

A SQL question only makes sense against tables that have data in them, so every runnable SQL question ships with its own
small invented **sample database**. When the student presses Run the sandbox builds a throwaway SQLite database inside the
container, loads the sample tables, runs the student's query and the browser shows the result rows as a table. Nothing
about a run is stored.

**Decisions (made, not open):**
1. **SQLite only**, for every SQL question, even when the candidate's repo used MySQL or Postgres. A question whose SQL
   needs something SQLite lacks simply gets no sample database and stays "reviewed from your code": it is never dropped for
   that reason.
2. The sample database is made by its own step in `api/` (`api/sampledb.py`, called from `api/questions.py`) after a
   question is accepted. The locked question writer (`skillverify_questions/`) is not edited. The hook sits after
   `service.write_all` (and after `service.replace_one` for a replacement), because the writer's per-question function is
   frozen.
3. The student sees the tables (names, columns with types, up to 5 rows each) next to the question.
4. **The sample data is server-side only.** The setup SQL is stored with the question and copied into the assessment
   snapshot; no route ever returns it. The browser never sends setup SQL: the API builds the run input itself.
5. The Python image (`SANDBOX_IMAGE_PYTHON`, which has `sqlite3`) is used, with its own 128 MB memory limit: no new image, no new dependency.

**The question field.** `sample_database: {"tables": [{"name", "columns": [{"name", "type"}], "preview_rows": [[...]]}],
"setup_sql": "..."}`. `setup_sql` is the single source of truth; `tables` is DERIVED from it when it is validated
(`PRAGMA table_info` and the first 5 rows of every table of an in-memory database), never trusted from the model. The
recruiter routes (`GET .../questions`, `POST .../questions/replace`) return `sample_database: {"tables": [...]}` only;
`setup_sql` is stored and sent to the sandbox, nothing else. An edit of the question text does not regenerate it.

**Validation (`sampledb.validate_setup_sql`, in the API process).** The setup runs on an in-memory SQLite database under an
authorizer that allows only `CREATE TABLE`, `CREATE INDEX`, `CREATE VIEW`, `INSERT` and reads (`SELECT`, functions,
`WITH`, transactions) and refuses everything else: `ATTACH`, `DETACH`, any `PRAGMA`, `DROP`, `DELETE`, `UPDATE`, `ALTER`,
`load_extension`, triggers, virtual tables, temp objects. A progress handler (a wall-clock limit of 3 s and a step budget)
stops anything slow, the database is limited to about 4 MB, and a string or blob to 200 000 bytes. Limits, all settings
above: at most 6 tables (views count), 200 rows per table, 60 000 characters of setup SQL, 40 columns per table; at least one
table with at least one row. A failure is a short reason string. Table and column names are plain text (the web
escapes them; a table named `x"><b>` is shown as that text).

**Making it (`sampledb.create`).** After a SQL question is accepted the question run asks the model for `setup_sql`
through the same provider chain as the question writer (Groq first, then the Gemini chain, with the same handover on rate
limits; one more call per SQL question). The prompt carries the question, its starter SQL and the reference notes, never
file text from the repo; it asks for only the tables the query needs, roughly 8 to 30 invented rows per table and plain
SQLite. The answer is validated; the question's own starter SQL (when it has any) must also run against the data.
On failure the model is asked once more with the reason; after that the question simply has no `sample_database` and is not
runnable. If the model cannot be reached (rate limited in every provider, no key) or the run is nearly out of time, the step
stops and the remaining SQL questions stay without one; the analysis is never failed and a question is never dropped for it.
A saved question set that already has the data is served as it is (cached sets included).

**Student routes.** `GET /api/student/{token}` adds `sample_tables` (the derived `tables`, never `setup_sql`) to a question
that has a sample database; other questions have no such key. `can_run` for a SQL question is true when the sandbox can run
the Python image AND the question has a sample database (no Python rule is applied to the starter, which may be empty or
only a comment). Creating an assessment copies `sample_database` into the snapshot, so later changes to the analysis cannot
break an issued link. The run route loads the setup from the stored question; anything the browser sends besides
`question_id` and `code` is ignored.

**The run input and the program.** `Runner.run("sql", text)` receives ONE JSON object on stdin,
`{"setup": "<setup_sql>", "query": "<the student's SQL>"}`, built by the API. **A future hosted runner must receive exactly
the same `{setup, query}` input.** The container command is a constant `python -c <program>` (`runner.SQL_PROGRAM`; the
student's text is never part of it), run with the Python flags (`--network none`, read-only, all capabilities dropped,
64 processes, user 65534, the same memory, CPU and deadline) plus `-e SQL_MAX_ROWS` and `-e SQL_MAX_CHARS` from the settings.
The program:
1. creates `sqlite3.connect(":memory:")` and installs an authorizer that refuses `ATTACH`, `DETACH`, `load_extension`,
   virtual tables, triggers and every `PRAGMA` except the read-only table listings (`table_info`, `table_xinfo`,
   `table_list`, `index_list`, `index_info`, `index_xinfo`, `foreign_key_list`); `VACUUM` is refused too;
2. runs `setup` with `executescript`, then splits the student's text into statements with `sqlite3.complete_statement`
   (never a naive split on `;`), runs them in order and keeps the **last statement that returns rows** as the result;
3. prints one JSON line `{"columns", "rows", "rows_total", "truncated", "changes"}` (`columns` is `null` when no statement
   returned rows; `changes` counts the rows an `INSERT`/`UPDATE`/`DELETE` changed) or, on an SQL error, the SQLite message
   on stderr with exit code 1;
4. caps rows at `SANDBOX_MAX_SQL_ROWS`, each cell at 200 characters (a BLOB becomes `<N bytes>`, a NaN or an integer
   beyond 2^53 becomes text), and shortens the rows until the whole line fits `RUN_MAX_OUTPUT_CHARS`.

**`query_only` is not used.** `PRAGMA query_only` also forbids `CREATE TEMP TABLE`, which a student may want, so it is left
off: the database is a throwaway that lives for one run only, so changing the sample tables hurts nobody. A runaway query
(an infinite recursive CTE) ends at the usual deadline kill (`status: "timeout"`); a SQLite progress handler is the second
guard (about 2 billion steps, far beyond the deadline) and a heap limit of 64 MB, a page limit and a 1 MB value limit
bound memory.

**The response.** The usual `status`, `stdout`, `stderr`, `exit_code`, `seconds`, `truncated` and `phase`, plus
`result_table`: the parsed JSON line above when the last row-returning statement had columns, else `null`. A statement
that returns no rows answers `status: "ok"`, `result_table: null` and a one-line `stdout` (`OK. 3 rows changed.`, `OK. 1 row
changed.` or `OK.`). An empty `SELECT` answers `ok` with the columns and zero rows. A SQL error is `status: "error"`
with the SQLite message in `stderr` and `exit_code` 1. Runs share the per-assessment gap and total caps, the concurrency
limit and the `docker kill` + `docker rm -f` clean-up with every other language. `GET /api/health` lists `sql` under
`sandbox.languages` (true when the Python image is present).

**Known limits.** SQLite syntax only (no `ILIKE`, no `NOW()`, no window frames beyond SQLite's). Only the tables in the
sample database exist. The sample data is invented by a model: the recruiter can read the tables on the review screen but
cannot edit them in this step. A question whose starter SQL does not run against its sample data (for example a fix question
whose starter has a syntax error) ends without a sample database and stays "reviewed from your code".

### Security note

The API process must be allowed to start Docker containers, which is a powerful permission on the host. The runner
therefore only ever executes a fixed argument list (never a shell), passes the student's code on stdin only, mounts
nothing, gives the container no network, and limits memory, CPU, processes, open files, time and output. This is
suitable for a supervised demo on one machine. **Before any public deployment the runner should move to a separate
machine or a managed sandbox behind the same `Runner` interface.**

### Real-Docker walkthrough (opt-in, local only)

`SKILLVERIFY_DOCKER_TESTS=1 python -m pytest tests/test_api_docker_real.py -s` runs the real `DockerRunner` against real
containers (for SQL: a select, a join, an aggregate, an error, an empty result, an insert then a select, 500 rows cut to 200,
an infinite recursive query, `ATTACH`, `load_extension`, hostile text; for Python, Node, C, C++ and Java: hello world, runtime error or crash, compile error, an endless loop, endless
output, a network attempt, a write outside `/tmp`, a memory bomb, a process or thread bomb, hostile text in the code, an
indented Python excerpt, Java class-name cases) and prints a result table with first and second hello-world times. It is skipped by default, pulls nothing and calls no
network service.
