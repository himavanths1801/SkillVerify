"""The sample database of a SQL question: validation of the setup SQL, the derived tables, the starter check and the
model step that makes it. Pure SQLite in memory and a scripted fake model: no Docker, no network."""
import sqlite3

import pytest
from test_api_run_support import primed_sandbox, sandbox_env  # noqa: F401 (autouse fixture)

from api import runner, sampledb, settings
from skillverify.jd.provider import LLMCallError

GOOD = """
CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, city TEXT);
CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER, total REAL, placed TEXT);
INSERT INTO customers VALUES (1, 'Asha', 'Pune'), (2, 'Ben', NULL), (3, 'Chen', 'Lima');
INSERT INTO orders VALUES (1, 1, 25.5, '2026-01-02'), (2, 1, 10, '2026-01-03'), (3, 2, 99.99, '2026-02-01'),
  (4, 3, 5, '2026-02-02'), (5, 3, 7.25, '2026-02-03'), (6, 3, 8, '2026-02-04'), (7, 2, 1, '2026-03-01');
"""


def limits(monkeypatch, **changes):
    monkeypatch.setattr(settings, "_sandbox_cache", {**settings.load_sandbox({}, runner.IMAGES), **changes})


def made(sql=GOOD):
    built = sampledb.validate_setup_sql(sql)
    assert isinstance(built, sampledb.SampleDatabase), built
    return built


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------
def test_a_normal_setup_is_accepted_and_the_tables_are_derived_from_it():
    built = made()
    assert [t["name"] for t in built.tables] == ["customers", "orders"]
    customers, orders = built.tables
    assert customers["columns"] == [{"name": "id", "type": "INTEGER"}, {"name": "name", "type": "TEXT"},
                                    {"name": "city", "type": "TEXT"}]
    assert customers["preview_rows"] == [[1, "Asha", "Pune"], [2, "Ben", None], [3, "Chen", "Lima"]]
    assert len(orders["preview_rows"]) == 5 and orders["preview_rows"][0] == [1, 1, 25.5, "2026-01-02"]
    assert built.setup_sql == GOOD.strip() and built.as_dict() == {"tables": built.tables, "setup_sql": GOOD.strip()}


def test_views_and_indexes_are_allowed_and_a_view_is_listed_like_a_table():
    built = made(GOOD + "CREATE INDEX o_c ON orders(customer_id);\nCREATE VIEW big AS SELECT * FROM orders WHERE total > 20;")
    assert [t["name"] for t in built.tables] == ["customers", "orders", "big"]
    assert [row[0] for row in built.tables[2]["preview_rows"]] == [1, 3]


@pytest.mark.parametrize("sql,word", [
    (GOOD + "ATTACH DATABASE '/tmp/x.db' AS other;", "ATTACH"),
    (GOOD + "DROP TABLE orders;", "DROP"),
    (GOOD + "CREATE VIEW vv AS SELECT 1 AS x; DROP VIEW vv;", "DROP"),
    (GOOD + "UPDATE orders SET total = 0;", "UPDATE"),
    (GOOD + "DELETE FROM orders;", "DELETE"),
    (GOOD + "ALTER TABLE orders ADD COLUMN x INTEGER;", "ALTER"),
    (GOOD + "PRAGMA journal_mode = OFF;", "PRAGMA"),
    (GOOD + "PRAGMA writable_schema = 1;", "PRAGMA"),
    (GOOD + "CREATE TRIGGER t AFTER INSERT ON orders BEGIN SELECT 1; END;", "CREATE TRIGGER"),
    (GOOD + "CREATE VIRTUAL TABLE v USING fts5(a);", "CREATE VIRTUAL TABLE"),
    (GOOD + "CREATE TEMP TABLE z(a);", "CREATE TEMP TABLE"),
    (GOOD + "SAVEPOINT s;", "SAVEPOINT"),
    (GOOD + "ANALYZE;", "ANALYZE"),
    (GOOD + "SELECT load_extension('x');", "load_extension"),
])
def test_anything_but_create_insert_and_reads_is_refused_with_a_short_reason(sql, word):
    reason = sampledb.validate_setup_sql(sql)
    assert isinstance(reason, str) and "not allowed" in reason and word in reason and len(reason) < 200


def test_sql_that_sqlite_cannot_run_gives_its_message_shortened():
    reason = sampledb.validate_setup_sql("CREATE TABLE t(a); INSERT INTO nowhere VALUES (1);")
    assert reason.startswith("SQLite could not run the setup SQL:") and "nowhere" in reason
    long = sampledb.validate_setup_sql("CREATE TABLE t(a); INSERT INTO " + "x" * 400 + " VALUES (1);")
    assert len(long) <= sampledb.MAX_REASON_CHARS + 3 and long.endswith("...")


@pytest.mark.parametrize("sql", [None, 5, "", "   \n"])
def test_an_empty_or_missing_setup_is_refused(sql):
    assert sampledb.validate_setup_sql(sql) == "The setup SQL is empty."


def test_the_limits_are_enforced_and_come_from_the_settings(monkeypatch):
    limits(monkeypatch, sample_max_tables=2)
    assert "more than 2 tables" in sampledb.validate_setup_sql(GOOD + "CREATE TABLE c(a); INSERT INTO c VALUES (1);")
    limits(monkeypatch, sample_max_rows=5)
    assert "more than 5 rows" in sampledb.validate_setup_sql(GOOD)
    limits(monkeypatch, sample_max_columns=3)
    assert "more than 3 columns" in sampledb.validate_setup_sql(GOOD)
    limits(monkeypatch, sample_max_chars=1000)
    assert "longer than 1000 characters" in sampledb.validate_setup_sql(GOOD + "-- " + "x" * 1000)
    limits(monkeypatch)
    assert isinstance(sampledb.validate_setup_sql(GOOD), sampledb.SampleDatabase)


def test_the_documented_default_limits():
    config = settings.load_sandbox({}, runner.IMAGES)
    assert (config["sample_max_tables"], config["sample_max_rows"], config["sample_max_chars"],
            config["sample_max_columns"]) == (6, 200, 60000, 40)
    columns = ", ".join(f"c{n} INTEGER" for n in range(41))
    assert "more than 40 columns" in sampledb.validate_setup_sql(f"CREATE TABLE w({columns}); INSERT INTO w(c0) VALUES (1);")
    rows = ",".join(f"({n})" for n in range(201))
    assert "more than 200 rows" in sampledb.validate_setup_sql(f"CREATE TABLE r(a); INSERT INTO r VALUES {rows};")
    tables = "".join(f"CREATE TABLE t{n}(a); INSERT INTO t{n} VALUES (1);" for n in range(7))
    assert "more than 6 tables" in sampledb.validate_setup_sql(tables)


def test_no_tables_or_no_rows_is_refused():
    assert sampledb.validate_setup_sql("SELECT 1;") == "The setup SQL creates no table."
    assert sampledb.validate_setup_sql("CREATE TABLE t(a);") == "The tables have no rows."


def test_a_pathological_setup_ends_quickly(monkeypatch):
    endless = GOOD + "SELECT count(*) FROM (WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT x FROM c);"
    monkeypatch.setattr(sampledb, "VALIDATION_SECONDS", 0.5)
    assert sampledb.validate_setup_sql(endless) == "The setup SQL took too long to run."
    monkeypatch.setattr(sampledb, "VALIDATION_SECONDS", 30)
    monkeypatch.setattr(sampledb, "PROGRESS_MAX_CALLS", 10)  # the step budget is the second guard
    assert sampledb.validate_setup_sql(endless) == "The setup SQL took too long to run."


def test_data_that_grows_without_end_hits_the_size_limit():
    filling = ("CREATE TABLE t(a); INSERT INTO t WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) "
               "SELECT printf('%.*c', 2000, 'z') FROM c;")
    assert sampledb.validate_setup_sql(filling) == "The sample data is too large."


def test_a_huge_value_is_refused_by_the_length_limit():
    reason = sampledb.validate_setup_sql("CREATE TABLE t(a); INSERT INTO t VALUES (zeroblob(100000000));")
    assert isinstance(reason, str) and reason.startswith("SQLite could not run")


def test_a_table_or_view_that_cannot_be_read_is_refused():
    reason = sampledb.validate_setup_sql(GOOD + "CREATE VIEW broken AS SELECT * FROM nowhere;")
    assert isinstance(reason, str)
    reason = sampledb.validate_setup_sql("CREATE TABLE t(a); INSERT INTO t VALUES (1); "
                                         "CREATE VIEW v AS SELECT a FROM t WHERE load_extension('x');")
    assert reason.startswith("The tables could not be read")  # the extension function is refused by SQLite itself


def test_names_and_values_are_plain_data_whatever_they_look_like():
    sql = ('CREATE TABLE "x""><b>" ("<i>a</i>" TEXT, "b c" INTEGER); '
           'INSERT INTO "x""><b>" VALUES (\'<script>alert(1)</script>\', 1);')
    built = made(sql)
    table = built.tables[0]
    assert table["name"] == 'x"><b>' and table["columns"][0] == {"name": "<i>a</i>", "type": "TEXT"}
    assert table["preview_rows"] == [["<script>alert(1)</script>", 1]]


def test_cells_are_made_safe_for_json():
    sql = ("CREATE TABLE t(a, b, c, d, e, f); INSERT INTO t VALUES (zeroblob(4), 9007199254740993, 1e999, "
           "printf('%.*c', 300, 'z'), 2.5, NULL);")
    row = made(sql).tables[0]["preview_rows"][0]
    assert row[0] == "<4 bytes>" and row[1] == "9007199254740993" and row[2] == "inf"
    assert row[3] == "z" * 200 + "…" and row[4] == 2.5 and row[5] is None
    assert sampledb._cell(True) is True


def test_a_table_without_declared_types_has_empty_type_text():
    assert made("CREATE TABLE t(a, b); INSERT INTO t VALUES (1, 2);").tables[0]["columns"] == [
        {"name": "a", "type": ""}, {"name": "b", "type": ""}]


# --------------------------------------------------------------------------
# statements
# --------------------------------------------------------------------------
def test_statements_are_split_by_sqlite_not_by_semicolons():
    text = "SELECT 'a;b'; -- x; y\nSELECT 2 /* ; */ ;\nCREATE TRIGGER t AFTER INSERT ON x BEGIN SELECT 1; SELECT 2; END; SELECT 3"
    parts = sampledb.split_statements(text)
    assert len(parts) == 4 and parts[0] == "SELECT 'a;b';" and parts[3] == " SELECT 3"
    assert sampledb.split_statements("SELECT 1;") == ["SELECT 1;"] and sampledb.split_statements("SELECT 1") == ["SELECT 1"]
    assert sampledb.split_statements("  ") == [] and sampledb.split_statements("-- nothing\n;") == []


@pytest.mark.parametrize("text,expected", [("SELECT 1", True), ("-- c\n/* d */", False), (";;", False), ("", False),
                                           ("/* open", False), ("SELECT '--'", True), ("-- c\nSELECT 1", True)])
def test_has_sql_ignores_comments_and_semicolons(text, expected):
    assert sampledb.has_sql(text) is expected


# --------------------------------------------------------------------------
# the starter check
# --------------------------------------------------------------------------
def test_the_starter_sql_must_run_against_the_sample_database():
    built = made()
    assert sampledb.check_starter(built, "") is None
    assert sampledb.check_starter(built, "-- Write your query here") is None
    assert sampledb.check_starter(built, "SELECT name FROM customers; SELECT COUNT(*) FROM orders;") is None
    assert sampledb.check_starter(built, "UPDATE orders SET total = 1; SELECT * FROM orders") is None  # a fix starter may change data
    failed = sampledb.check_starter(built, "SELECT nope FROM customers")
    assert failed.startswith("The starter SQL failed:") and "nope" in failed
    assert sampledb.check_starter(built, "ATTACH DATABASE '/tmp/x' AS z").startswith("The starter SQL failed")


def test_the_starter_check_follows_the_student_rules_for_pragmas_and_extensions():
    built = made()
    assert sampledb.check_starter(built, "PRAGMA table_info(customers)") is None
    for starter in ("PRAGMA journal_mode = OFF", "SELECT load_extension('x')", "CREATE TRIGGER x AFTER INSERT ON orders BEGIN SELECT 1; END"):
        assert sampledb.check_starter(built, starter).startswith("The starter SQL failed"), starter


def test_a_view_that_fails_when_it_is_read_is_refused():
    reason = sampledb.validate_setup_sql(GOOD + "CREATE VIEW boom AS SELECT abs(-9223372036854775807 - 1) AS x;")
    assert reason.startswith("A table or view cannot be read")


def test_a_starter_check_of_a_broken_database_returns_its_reason():
    broken = sampledb.SampleDatabase([], "CREATE TABLE t(a); DROP TABLE t;")
    assert "not allowed" in sampledb.check_starter(broken, "SELECT 1")


def test_what_may_be_shown_never_contains_the_setup():
    stored = made().as_dict()
    assert sampledb.usable(stored) and sampledb.public(stored) == {"tables": stored["tables"]}
    for bad in (None, {}, {"setup_sql": "x", "tables": []}, {"setup_sql": " ", "tables": [1]}, {"tables": [1]}, "x"):
        assert not sampledb.usable(bad) and sampledb.public(bad) is None


# --------------------------------------------------------------------------
# the model step
# --------------------------------------------------------------------------
class ScriptedModel:
    """A fake provider chain: returns (or raises) the scripted answers in order, and keeps every prompt."""

    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def generate_json(self, system, user):
        self.prompts.append((system, user))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


QUESTION = {"id": "q_1", "question": "Which customers placed more than one order?", "starter_code": "-- your query",
            "reference_notes": "Join customers to orders and group by customer.", "language": "sql"}


def test_create_returns_the_validated_database_on_the_first_good_answer():
    model = ScriptedModel({"setup_sql": GOOD})
    created = sampledb.create(model, QUESTION)
    assert created["setup_sql"] == GOOD.strip() and [t["name"] for t in created["tables"]] == ["customers", "orders"]
    system, user = model.prompts[0]
    assert "SQLite" in system and "no real people" in system and "at most 6 tables, 40 columns per table and 200 rows" in system
    assert QUESTION["question"] in user and "-- your query" in user and QUESTION["reference_notes"] in user
    assert "previous" not in user and len(model.prompts) == 1


def test_a_bad_answer_is_retried_once_with_the_reason():
    model = ScriptedModel({"setup_sql": GOOD + "DROP TABLE orders;"}, {"setup_sql": GOOD})
    assert sampledb.create(model, QUESTION)["setup_sql"] == GOOD.strip()
    assert "Reason: The setup SQL uses something that is not allowed: DROP." in model.prompts[1][1]


def test_two_bad_answers_give_no_database_and_stop_calling_the_model():
    model = ScriptedModel({"setup_sql": "SELECT 1;"}, {"setup_sql": 5}, {"setup_sql": GOOD})
    assert sampledb.create(model, QUESTION) is None and len(model.prompts) == 2


def test_a_starter_that_fails_against_the_data_counts_as_a_failure():
    question = {**QUESTION, "starter_code": "SELECT missing_column FROM customers"}
    model = ScriptedModel({"setup_sql": GOOD}, {"setup_sql": GOOD})
    assert sampledb.create(model, question) is None
    assert "The starter SQL failed" in model.prompts[1][1]
    wider = (GOOD.replace("city TEXT)", "city TEXT, missing_column TEXT)")
             .replace("INSERT INTO customers VALUES", "INSERT INTO customers(id, name, city) VALUES"))
    fixed = ScriptedModel({"setup_sql": GOOD}, {"setup_sql": wider})
    assert sampledb.create(fixed, question)["tables"][0]["columns"][-1]["name"] == "missing_column"


def test_a_question_without_a_starter_or_notes_still_makes_a_prompt():
    model = ScriptedModel({"setup_sql": GOOD})
    assert sampledb.create(model, {"question": "Q?"}) is not None
    assert "Starter SQL" not in model.prompts[0][1] and "Notes about" not in model.prompts[0][1]


def test_an_answer_that_is_not_an_object_or_has_no_setup_is_a_failed_attempt():
    model = ScriptedModel(["not", "a", "dict"], {"other": 1})
    assert sampledb.create(model, QUESTION) is None


def test_a_badly_shaped_answer_uses_up_an_attempt_but_an_outage_is_raised():
    shape = LLMCallError("The answer was not valid JSON.")
    model = ScriptedModel(shape, {"setup_sql": GOOD})
    assert sampledb.create(model, QUESTION) is not None and "not valid JSON" in model.prompts[1][1]
    assert sampledb.create(ScriptedModel(shape, shape), QUESTION) is None
    with pytest.raises(LLMCallError):
        sampledb.create(ScriptedModel(LLMCallError("HTTP 429 rate limited")), QUESTION)
