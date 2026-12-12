"""SQL in the runner: the exact command, the result table, and the in-container program itself.

The program is a constant string; here it is run with the host's own Python (a plain argument-list subprocess, no
Docker) to prove its behaviour. The real container is exercised by the opt-in module test_api_docker_real.py."""
import json
import os
import subprocess
import sys

import pytest
from test_api_run_support import CODE_MARK, GOOD_DOCKER, FakeExecutor, FakeProcess, primed_sandbox, sandbox_env  # noqa: F401

from api import runner
from api.runner import LANGUAGES, DockerRunner, RunResult

SETUP = ("CREATE TABLE t(id INTEGER, n TEXT, v REAL); "
         "INSERT INTO t VALUES (1,'a',1.5),(2,NULL,2.5),(3,'c',NULL);")


def make(process=None, **kwargs):
    executor = FakeExecutor(process=process, answers=dict(GOOD_DOCKER), **kwargs)
    return DockerRunner(executor), executor


def payload(query, setup=SETUP):
    return json.dumps({"setup": setup, "query": query})


def line(**changes):
    data = {"columns": ["a"], "rows": [[1]], "rows_total": 1, "truncated": False, "changes": None}
    return json.dumps({**data, **changes}).encode() + b"\n"


# --------------------------------------------------------------------------
# the command
# --------------------------------------------------------------------------
def test_the_sql_table_entry_uses_the_python_image_and_no_python_rules():
    spec = LANGUAGES["sql"]
    assert spec["image_setting"] == "SANDBOX_IMAGE_PYTHON" and spec["default_image"] == "skillverify/python:1"
    assert spec["compiled"] is False and spec["dedent"] is False and spec["table"] is True
    assert spec["command"] == ["python", "-c", runner.SQL_PROGRAM]
    assert runner.runnable("sql", "this is ( not python or sql at all") is True  # no Python heuristic is applied
    assert list(LANGUAGES)[-1] == "sql" and "SANDBOX_IMAGE_PYTHON" in runner.IMAGES


def test_the_command_is_the_python_flags_plus_two_fixed_settings():
    docker, executor = make()
    docker.run("python", "pass")
    docker.run("sql", payload("SELECT 1"))
    python, sql = executor.started
    name = python[python.index("--name") + 1], sql[sql.index("--name") + 1]
    expected = [a.replace(name[0], name[1]).replace("256m", "128m") for a in python[:-2]]
    assert sql == expected[:expected.index("--ulimit")] + ["-e", "SQL_MAX_ROWS=200", "-e", "SQL_MAX_CHARS=20000",
                                                           "--ulimit", "nofile=64:64", "skillverify/python:1",
                                                           "python", "-c", runner.SQL_PROGRAM]
    for flag, value in (("--network", "none"), ("--cap-drop", "ALL"), ("--user", "65534:65534"), ("--pids-limit", "64"),
                        ("--tmpfs", "/tmp:rw,size=16m"), ("--memory", "128m")):
        assert sql[sql.index(flag) + 1] == value
    assert "--read-only" in sql and "-v" not in sql and "--volume" not in sql
    assert all("SELECT 1" not in a and "CREATE TABLE" not in a for a in sql)  # input is on stdin only


def test_the_input_goes_on_stdin_unchanged_and_is_not_dedented():
    process = FakeProcess(out=line())
    docker, executor = make(lambda: process)
    text = payload("    SELECT 1;\n    SELECT 2")
    docker.run("sql", text)
    assert process.stdin.decode() == text and process.stdin_closed


def test_the_row_and_size_caps_follow_the_settings(monkeypatch):
    sandbox_env(monkeypatch, SANDBOX_MAX_SQL_ROWS="50", RUN_MAX_OUTPUT_CHARS="5000")
    docker, executor = make()
    docker.run("sql", payload("SELECT 1"))
    args = executor.started[0]
    assert args[args.index("-e", args.index("PYTHONUNBUFFERED=1") + 1) + 1:][:4] == [
        "SQL_MAX_ROWS=50", "-e", "SQL_MAX_CHARS=5000", "--ulimit"]


# --------------------------------------------------------------------------
# the result
# --------------------------------------------------------------------------
def test_a_result_with_rows_becomes_result_table():
    docker, _ = make(FakeProcess(out=line(columns=["id", "n"], rows=[[1, "a"], [2, None]], rows_total=2)))
    result = docker.run("sql", payload("SELECT id, n FROM t"))
    assert (result.status, result.phase, result.exit_code, result.stdout) == ("ok", "run", 0, "")
    assert result.result_table == {"columns": ["id", "n"], "rows": [[1, "a"], [2, None]], "rows_total": 2,
                                   "truncated": False, "changes": None}


def test_an_empty_select_keeps_its_columns_with_zero_rows():
    docker, _ = make(FakeProcess(out=line(rows=[], rows_total=0)))
    result = docker.run("sql", payload("SELECT 1 WHERE 0"))
    assert result.status == "ok" and result.result_table["rows"] == [] and result.result_table["columns"] == ["a"]


@pytest.mark.parametrize("changes,text", [(3, "OK. 3 rows changed."), (1, "OK. 1 row changed."), (0, "OK."), (None, "OK.")])
def test_a_statement_without_rows_is_ok_with_a_one_line_message(changes, text):
    docker, _ = make(FakeProcess(out=line(columns=None, rows=[], rows_total=0, changes=changes)))
    result = docker.run("sql", payload("INSERT INTO t VALUES (1,'x',1)"))
    assert (result.status, result.stdout, result.result_table) == ("ok", text, None)


@pytest.mark.parametrize("out", [b"", b"not json\n", b"[1, 2]\n", b'{"columns": null}\n',
                                 line(rows="no"), line(columns="x")])
def test_a_line_that_cannot_be_read_is_an_error_not_a_crash(out):
    docker, _ = make(FakeProcess(out=out))
    result = docker.run("sql", payload("SELECT 1"))
    assert (result.status, result.stderr, result.result_table) == ("error", "The result could not be read.", None)


def test_an_sql_error_is_a_normal_error_with_the_message():
    docker, _ = make(FakeProcess(err=b'near "SELEC": syntax error\n', code=1))
    result = docker.run("sql", payload("SELEC 1"))
    assert (result.status, result.exit_code, result.stderr, result.result_table) == ("error", 1, 'near "SELEC": syntax error\n', None)


def test_a_runaway_query_is_a_timeout_by_the_usual_deadline(monkeypatch):
    monkeypatch.setattr(runner, "_wait", lambda event, seconds: event.is_set())
    process = FakeProcess(hang=True)
    docker, executor = make(process)
    result = docker.run("sql", payload("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x FROM c) SELECT * FROM c"))
    assert result.status == "timeout" and result.stderr == "The run took longer than 10 seconds and was stopped."
    name = executor.started[0][executor.started[0].index("--name") + 1]
    assert ["docker", "kill", name] in executor.quick_calls and ["docker", "rm", "-f", name] in executor.quick_calls


def test_the_health_block_lists_sql_with_the_python_image():
    answers = {"docker image inspect --format {{.Id}} skillverify/python:1": (1, ""), **GOOD_DOCKER}  # specific first
    docker = DockerRunner(FakeExecutor(answers=answers))
    found = docker.availability().languages
    assert found["sql"] is False and found["python"] is False and found["javascript"] is True and "sql" in found
    assert DockerRunner(FakeExecutor(answers=dict(GOOD_DOCKER))).availability().languages["sql"] is True


# --------------------------------------------------------------------------
# the in-container program, run with the host's Python
# --------------------------------------------------------------------------
def program(query, setup=SETUP, env=None, raw=None, timeout=60):
    done = subprocess.run([sys.executable, "-c", runner.SQL_PROGRAM], input=raw if raw is not None else payload(query, setup),
                          capture_output=True, text=True, timeout=timeout, env={**os.environ, **(env or {})})
    return done.returncode, done.stdout.strip(), done.stderr.strip()


def table(query, **kwargs):
    code, out, err = program(query, **kwargs)
    assert code == 0 and err == "", (code, err)
    return json.loads(out)


def test_program_select_join_and_aggregate():
    setup = SETUP + "CREATE TABLE u(tid INTEGER, w TEXT); INSERT INTO u VALUES (1,'x'),(1,'y'),(3,'z');"
    assert table("SELECT * FROM t") == {"columns": ["id", "n", "v"], "rows": [[1, "a", 1.5], [2, None, 2.5], [3, "c", None]],
                                        "rows_total": 3, "truncated": False, "changes": None}
    joined = table("SELECT t.id, u.w FROM t JOIN u ON u.tid = t.id ORDER BY u.w", setup=setup)
    assert joined["rows"] == [[1, "x"], [1, "y"], [3, "z"]]
    assert table("SELECT n, COUNT(*) AS c, SUM(v) s FROM t GROUP BY n ORDER BY n")["rows"] == [[None, 1, 2.5], ["a", 1, 1.5], ["c", 1, None]]


def test_program_empty_select_and_statements_without_rows():
    assert table("SELECT * FROM t WHERE 0")["rows"] == [] and table("SELECT * FROM t WHERE 0")["columns"] == ["id", "n", "v"]
    assert table("INSERT INTO t VALUES (9,'z',0)") == {"columns": None, "rows": [], "rows_total": 0, "truncated": False, "changes": 1}
    assert table("CREATE TABLE z(a)")["changes"] == 0 and table("UPDATE t SET v = 0")["changes"] == 3


def test_program_runs_several_statements_and_keeps_the_last_one_with_rows():
    result = table("INSERT INTO t VALUES (7,'q',1); SELECT count(*) AS c FROM t; -- trailing comment\n")
    assert result["rows"] == [[4]] and result["changes"] == 1
    assert table("SELECT 1 AS a; INSERT INTO t VALUES (8,'r',2);")["rows"] == [[1]]
    assert table("SELECT 'a;b' AS s; SELECT 2 AS b")["columns"] == ["b"]
    assert table("CREATE TEMP TABLE z AS SELECT id FROM t; SELECT COUNT(*) FROM z")["rows"] == [[3]]
    assert table("WITH x(a) AS (SELECT 5) SELECT a FROM x")["rows"] == [[5]]
    assert table("DROP TABLE t; CREATE TABLE t(a); INSERT INTO t VALUES (1); SELECT * FROM t")["rows"] == [[1]]  # own copy only


def test_program_values_and_the_pragma_listing():
    cells = table("SELECT zeroblob(3), 9007199254740993, 1e999, printf('%.*c', 300, 'z'), NULL, 2.5")["rows"][0]
    assert cells == ["<3 bytes>", "9007199254740993", "inf", "z" * 200 + "...", None, 2.5]
    assert table("PRAGMA table_info(t)")["rows"][1][1] == "n"


def test_program_syntax_and_name_errors_exit_one_with_sqlites_message():
    assert program("SELEC 1") == (1, "", 'near "SELEC": syntax error')
    assert program("SELECT * FROM nope")[2] == "no such table: nope" and program("SELECT nope FROM t")[0] == 1


@pytest.mark.parametrize("query", ["-- nothing here", "", "  ;  ; ", "/* c */"])
def test_program_empty_or_comment_only_input_is_a_short_error(query):
    assert program(query) == (1, "", "There is no SQL to run.")


@pytest.mark.parametrize("query", [
    "ATTACH DATABASE '/tmp/x.db' AS x", "DETACH DATABASE main", "SELECT load_extension('x')", "PRAGMA writable_schema = 1",
    "PRAGMA journal_mode = WAL", "PRAGMA query_only = 0", "CREATE VIRTUAL TABLE v USING fts5(a)",
    "CREATE TRIGGER x AFTER INSERT ON t BEGIN SELECT 1; END", "VACUUM INTO '/tmp/y.db'", "  -- c\n vacuum",
])
def test_program_refuses_files_extensions_triggers_and_writing_pragmas(query):
    code, out, err = program(query)
    assert code == 1 and out == "" and err


def test_program_rows_are_capped_and_the_total_is_kept():
    big = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 500) SELECT x FROM c"
    result = table(big)
    assert len(result["rows"]) == 200 and result["rows_total"] == 500 and result["truncated"] is True
    small = table(big, env={"SQL_MAX_ROWS": "20"})
    assert len(small["rows"]) == 20 and small["rows_total"] == 500


def test_program_the_whole_line_obeys_the_character_cap():
    wide = "SELECT printf('%.*c', 200, 'q') AS a, printf('%.*c', 200, 'q') AS b FROM (WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x<100) SELECT x FROM c)"
    result = table(wide, env={"SQL_MAX_CHARS": "3000"})
    assert result["truncated"] is True and result["rows_total"] == 100 and 0 < len(result["rows"]) < 100
    code, out, _ = program(wide, env={"SQL_MAX_CHARS": "3000"})
    assert len(out) <= 3000


def test_program_a_runaway_query_stops_itself_at_the_step_budget(monkeypatch):
    source = runner.SQL_PROGRAM.replace("steps[0] > 200000", "steps[0] > 20")
    done = subprocess.run([sys.executable, "-c", source], input=payload(
        "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c"),
        capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and done.stderr.strip() == "The query used too many steps and was stopped."


def test_program_bad_input_and_bad_setup():
    assert program("", raw="not json")[0] == 2 and program("", raw=json.dumps({"setup": 1, "query": "x"}))[0] == 2
    assert program("", raw=json.dumps([1]))[0] == 2 and program("", raw=json.dumps({"setup": "x"}))[0] == 2
    assert program("SELECT 1", setup="THIS IS NOT SQL") == (3, "", "The sample data could not be loaded.")
    assert program("SELECT 1", setup="ATTACH DATABASE '/tmp/s.db' AS s;")[0] == 3


def test_program_the_text_is_data_never_commands():
    hostile = "SELECT '$(touch /tmp/x) `id` \"q\" ; EOF' AS s"
    assert table(hostile)["rows"] == [["$(touch /tmp/x) `id` \"q\" ; EOF"]]
    assert program("SELECT 1 /* \\n EOF ' */")[0] == 0 and not os.path.exists("/tmp/x")


def test_program_other_sqlite_errors_and_odd_failures():
    assert program("CREATE TABLE t(a)")[0] == 1          # the name already exists
    assert program("SELECT 1; SELECT 2 FROM")[0] == 1
    assert program("SELECT CAST(1 AS blob) || zeroblob(2000000)")[0] == 1  # longer than the 1 MB value limit
