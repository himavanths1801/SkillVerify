"""The sample database of a SQL question: a few invented tables, built from one block of SQLite setup SQL.

``setup_sql`` is the single source of truth and stays on the server. ``tables`` (names, columns with types, up to five
preview rows) is DERIVED from it here, by building an in-memory SQLite database in the API process under an
authorizer that allows only CREATE TABLE / INDEX / VIEW, INSERT and reads. Nothing the model says about the tables is
trusted. Limits (tables, rows, columns, characters) come from ``settings`` and a progress handler stops anything slow.

``create`` asks the model (through the question writer's own provider chain, so the usual handover on rate limits
applies) for the setup SQL, validates it, checks that the question's own starter SQL runs against it, retries once with
the reason, and otherwise gives up quietly: a question without a sample database is simply not runnable.

Logs carry only ids, counts and short fixed reasons, never SQL text or row values.
"""
import math
import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Optional, Union

from skillverify.jd.provider import LLMCallError
from skillverify_questions.writer import _ANSWER_SHAPE

from api import runner, settings

PREVIEW_ROWS = 5
CELL_CHARS = 200
VALIDATION_SECONDS = 3.0            # wall clock for building the sample database in the API process
PROGRESS_EVERY = 1000               # virtual machine steps between two progress checks
PROGRESS_MAX_CALLS = 20000          # ... so about 20 million steps at most
MAX_PAGES = 1000                    # about 4 MB of in-memory database
HEAP_LIMIT_BYTES = 32 * 1024 * 1024
LENGTH_LIMIT = 200_000              # the longest string or blob a value may have while validating
MAX_REASON_CHARS = 200

_SETUP_ALLOWED = {sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_CREATE_VIEW,
                  sqlite3.SQLITE_INSERT, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
                  sqlite3.SQLITE_RECURSIVE, sqlite3.SQLITE_TRANSACTION,
                  sqlite3.SQLITE_REINDEX}  # SQLite itself reindexes while it creates an index
# What a refusal is called in the reason text.
_ACTION_NAMES = {sqlite3.SQLITE_ATTACH: "ATTACH", sqlite3.SQLITE_DETACH: "DETACH", sqlite3.SQLITE_DELETE: "DELETE",
                 sqlite3.SQLITE_UPDATE: "UPDATE", sqlite3.SQLITE_PRAGMA: "PRAGMA", sqlite3.SQLITE_ALTER_TABLE: "ALTER",
                 sqlite3.SQLITE_DROP_TABLE: "DROP TABLE", sqlite3.SQLITE_DROP_INDEX: "DROP INDEX",
                 sqlite3.SQLITE_DROP_VIEW: "DROP VIEW", sqlite3.SQLITE_CREATE_TRIGGER: "CREATE TRIGGER",
                 sqlite3.SQLITE_CREATE_VTABLE: "CREATE VIRTUAL TABLE", sqlite3.SQLITE_CREATE_TEMP_TABLE: "CREATE TEMP TABLE",
                 sqlite3.SQLITE_CREATE_TEMP_VIEW: "CREATE TEMP VIEW", sqlite3.SQLITE_CREATE_TEMP_INDEX: "CREATE TEMP INDEX",
                 sqlite3.SQLITE_CREATE_TEMP_TRIGGER: "CREATE TRIGGER", sqlite3.SQLITE_SAVEPOINT: "SAVEPOINT",
                 sqlite3.SQLITE_ANALYZE: "ANALYZE"}
_READ_ONLY_PRAGMAS = frozenset({"table_info", "table_xinfo", "table_list", "index_list", "index_info", "index_xinfo",
                                "foreign_key_list"})
_COMMENTS = re.compile(r"--[^\n]*|/\*.*?(?:\*/|$)", re.S)


@dataclass
class SampleDatabase:
    tables: list          # [{"name", "columns": [{"name", "type"}], "preview_rows": [[...]]}], derived
    setup_sql: str        # server side only

    def as_dict(self) -> dict:
        return {"tables": self.tables, "setup_sql": self.setup_sql}


# -- statements ---------------------------------------------------------------------------------------------------
def has_sql(text: str) -> bool:
    """True when the text holds anything but comments, blanks and semicolons."""
    return bool(_COMMENTS.sub(" ", text).replace(";", " ").strip())


def split_statements(text: str) -> list[str]:
    """The complete statements of ``text`` (``sqlite3.complete_statement`` decides, so a ``;`` inside a string, a
    comment or a trigger body does not end one). A last statement without its semicolon is kept."""
    statements, buffer = [], ""
    parts = text.split(";")
    for number, part in enumerate(parts):
        buffer += part
        if number < len(parts) - 1:
            buffer += ";"
            if sqlite3.complete_statement(buffer):
                statements.append(buffer)
                buffer = ""
    statements.append(buffer)  # the last one, with or without its semicolon
    return [s for s in statements if has_sql(s)]


# -- building ---------------------------------------------------------------------------------------------------
def _short(text: str) -> str:
    one = " ".join(str(text).split())
    return one if len(one) <= MAX_REASON_CHARS else one[:MAX_REASON_CHARS] + "..."


def _connect() -> tuple[sqlite3.Connection, list]:
    """An empty in-memory database with its size, string length and run time limited."""
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute(f"PRAGMA max_page_count={MAX_PAGES}")
    conn.execute(f"PRAGMA hard_heap_limit={HEAP_LIMIT_BYTES}")
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, LENGTH_LIMIT)
    ends = [time.monotonic() + VALIDATION_SECONDS, 0]  # the wall-clock end, and the number of checks so far

    def progress() -> int:
        ends[1] += 1
        return 1 if ends[1] > PROGRESS_MAX_CALLS or time.monotonic() > ends[0] else 0
    conn.set_progress_handler(progress, PROGRESS_EVERY)
    return conn, ends


def _setup_authorizer(denied: list):
    def authorize(action: int, first: Optional[str], second: Optional[str], *_: Any) -> int:
        if action == sqlite3.SQLITE_UPDATE and (first or "").lower().startswith("sqlite_"):
            return sqlite3.SQLITE_OK  # SQLite writes its own schema table while it creates something
        if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() == "load_extension":
            denied.append("load_extension")
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_DELETE and (first or "").lower().startswith("sqlite_"):
            denied.append("DROP")  # SQLite deletes from its schema table first when something is dropped
            return sqlite3.SQLITE_DENY
        if action in _SETUP_ALLOWED:
            return sqlite3.SQLITE_OK
        denied.append(_ACTION_NAMES.get(action, "that statement"))
        return sqlite3.SQLITE_DENY
    return authorize


def _student_authorizer(action: int, first: Optional[str], second: Optional[str], *_: Any) -> int:
    """The rules of a student's query (the same as the sandbox program's): everything but files and extensions."""
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH, sqlite3.SQLITE_CREATE_VTABLE, sqlite3.SQLITE_DROP_VTABLE,
                  sqlite3.SQLITE_CREATE_TRIGGER, sqlite3.SQLITE_CREATE_TEMP_TRIGGER):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA:
        return sqlite3.SQLITE_OK if (first or "").lower() in _READ_ONLY_PRAGMAS else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() == "load_extension":
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _build(setup_sql: str) -> Union[tuple[sqlite3.Connection, list], str]:
    """The database the setup SQL makes (under the setup authorizer), or the reason it could not be made."""
    conn, ends = _connect()
    denied: list = []
    conn.set_authorizer(_setup_authorizer(denied))
    try:
        conn.executescript(setup_sql)
    except sqlite3.Error as exc:
        conn.close()
        if denied:
            return f"The setup SQL uses something that is not allowed: {denied[0]}."
        if "interrupted" in str(exc):
            return "The setup SQL took too long to run."
        if "full" in str(exc):
            return "The sample data is too large."
        return _short(f"SQLite could not run the setup SQL: {exc}")
    conn.set_authorizer(None)
    return conn, ends


def _name(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _cell(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value if abs(value) <= 2 ** 53 else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    text = str(value)
    return text if len(text) <= CELL_CHARS else text[:CELL_CHARS] + "…"


def _read_tables(conn: sqlite3.Connection, limits: dict) -> Union[list, str]:
    found = conn.execute("SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') "
                         "AND name NOT LIKE 'sqlite_%' ORDER BY rowid").fetchall()
    if not found:
        return "The setup SQL creates no table."
    if len(found) > limits["sample_max_tables"]:
        return f"The setup SQL has more than {limits['sample_max_tables']} tables."
    tables, total = [], 0
    for name, kind in found:
        info = conn.execute(f"PRAGMA table_info({_name(name)})").fetchall()
        if len(info) > limits["sample_max_columns"]:
            return f"A table has more than {limits['sample_max_columns']} columns."
        try:
            if kind == "table":
                count = conn.execute(f"SELECT COUNT(*) FROM {_name(name)}").fetchone()[0]
                if count > limits["sample_max_rows"]:
                    return f"A table has more than {limits['sample_max_rows']} rows."
                total += count
            rows = conn.execute(f"SELECT * FROM {_name(name)} LIMIT {PREVIEW_ROWS}").fetchall()
        except sqlite3.Error as exc:
            return _short(f"A table or view cannot be read: {exc}")
        tables.append({"name": name, "columns": [{"name": row[1], "type": row[2] or ""} for row in info],
                       "preview_rows": [[_cell(value) for value in row] for row in rows]})
    return tables if total else "The tables have no rows."


def validate_setup_sql(sql: Any) -> Union[SampleDatabase, str]:
    """A ``SampleDatabase`` (with its derived ``tables``) or a short reason string."""
    limits = settings.sandbox(runner.IMAGES)
    if not isinstance(sql, str) or not sql.strip():
        return "The setup SQL is empty."
    if len(sql) > limits["sample_max_chars"]:
        return f"The setup SQL is longer than {limits['sample_max_chars']} characters."
    built = _build(sql)
    if isinstance(built, str):
        return built
    conn, _ = built
    try:
        tables = _read_tables(conn, limits)
    except sqlite3.Error as exc:
        return _short(f"The tables could not be read: {exc}")
    finally:
        conn.close()
    return tables if isinstance(tables, str) else SampleDatabase(tables, sql.strip())


def check_starter(database: SampleDatabase, starter: str) -> Optional[str]:
    """None when the question's own starter SQL (if it has any) runs against the sample database, else the reason."""
    if not has_sql(starter):
        return None
    built = _build(database.setup_sql)
    if isinstance(built, str):  # cannot happen for a validated database, but never trust that
        return built
    conn, _ = built
    conn.set_authorizer(_student_authorizer)
    try:
        for statement in split_statements(starter):
            conn.execute(statement).fetchall()
    except sqlite3.Error as exc:
        return _short(f"The starter SQL failed: {exc}")
    finally:
        conn.close()
    return None


def usable(value: Any) -> bool:
    """Is this stored value a sample database the runner can use (the shape only; it was validated when it was made)?"""
    return (isinstance(value, dict) and isinstance(value.get("setup_sql"), str) and bool(value["setup_sql"].strip())
            and isinstance(value.get("tables"), list) and bool(value["tables"]))


def public(value: Any) -> Optional[dict]:
    """What a person may see of a stored sample database: the derived tables, never the setup SQL."""
    return {"tables": value["tables"]} if usable(value) else None


# -- asking the model ---------------------------------------------------------------------------------------------
SYSTEM_PROMPT = (
    "You write the sample database for one SQL interview question. Answer with JSON only: "
    '{{"setup_sql": "..."}}. setup_sql is SQLite SQL made only of CREATE TABLE and INSERT statements (CREATE INDEX and '
    "CREATE VIEW are allowed but rarely needed). Rules: create only the tables the question's query needs; invent "
    "plausible rows (no real people, no data copied from anywhere); use roughly 8 to 30 rows per table so the "
    "expected query returns something non-trivial and the rows differ enough that a wrong query gives a different "
    "answer; use plain SQLite syntax with no PRAGMA, ATTACH, DROP, UPDATE, DELETE, triggers or dialect-specific "
    "features (no AUTO_INCREMENT, SERIAL, ENUM, ILIKE, NOW()); use the exact table and column names the question and "
    "its starter SQL use; at most {tables} tables, {columns} columns per table and {rows} rows per table.")


def _user_prompt(question: dict, reason: Optional[str]) -> str:
    parts = [f"Question for the candidate:\n{question.get('question', '')}"]
    if str(question.get("starter_code") or "").strip():
        parts.append(f"Starter SQL the candidate sees:\n{question['starter_code']}")
    if str(question.get("reference_notes") or "").strip():
        parts.append(f"Notes about the expected answer (never shown to the candidate):\n{question['reference_notes']}")
    if reason:
        parts.append(f"Your previous setup_sql was not usable. Reason: {reason}\nWrite a corrected setup_sql.")
    return "\n\n".join(parts)


def create(provider: Any, question: dict) -> Optional[dict]:
    """The sample database (``{"tables", "setup_sql"}``) for a SQL question, or None after two unusable answers.

    A model that cannot be reached (rate limit, outage, no key) raises, exactly as for the question writer: the caller
    decides what that means. A badly shaped or invalid answer only uses up an attempt.
    """
    limits = settings.sandbox(runner.IMAGES)
    system = SYSTEM_PROMPT.format(tables=limits["sample_max_tables"], columns=limits["sample_max_columns"],
                                  rows=limits["sample_max_rows"])
    reason: Optional[str] = None
    for _ in range(2):
        try:
            answer = provider.generate_json(system, _user_prompt(question, reason))
        except LLMCallError as exc:
            if not _ANSWER_SHAPE.search(str(exc)):
                raise
            reason = "The answer was not valid JSON with a setup_sql text."
            continue
        built = validate_setup_sql(answer.get("setup_sql") if isinstance(answer, dict) else None)
        if isinstance(built, str):
            reason = built
            continue
        problem = check_starter(built, str(question.get("starter_code") or ""))
        if problem is None:
            return built.as_dict()
        reason = problem
    return None
