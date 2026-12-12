"""Opt-in walkthrough with the REAL DockerRunner and real containers. Skipped unless SKILLVERIFY_DOCKER_TESTS=1.

Needs Docker running and the sandbox images already built (docker/build-images.bat). Nothing
is pulled and no network service is called: the programs below that try the network are meant to fail, because the
container has no network at all. Run:   SKILLVERIFY_DOCKER_TESTS=1 python -m pytest tests/test_api_docker_real.py -s
"""
import os
import re
import subprocess

import pytest
from test_api_run_support import primed_sandbox, sandbox_env  # noqa: F401 (autouse fixture)

from api.runner import DockerRunner

pytestmark = pytest.mark.skipif(os.environ.get("SKILLVERIFY_DOCKER_TESTS") != "1",
                                reason="set SKILLVERIFY_DOCKER_TESTS=1 to run the real-Docker walkthrough")

RESULTS = []   # (what, expected, what happened, passed)


def leftovers():
    done = subprocess.run(["docker", "ps", "-aq", "--filter", "name=sv-run-"], capture_output=True, text=True, timeout=30)
    return done.stdout.split()


@pytest.fixture
def docker(monkeypatch):
    runner = DockerRunner()
    found = runner.availability()
    if not found.available or not all(found.languages.values()):
        pytest.skip(f"Docker is not ready here: {found.health()}")
    return runner


def record(what, expected, happened, passed):
    RESULTS.append((what, expected, happened, "PASS" if passed else "FAIL"))
    assert passed, (what, happened)


def test_python_print(docker):
    result = docker.run("python", "print(2 + 2)")
    record("Python print", "ok, 4", f"{result.status}, {result.stdout.strip()!r}, {result.seconds:.1f}s",
           result.status == "ok" and result.stdout.strip() == "4" and not leftovers())


def test_node_print(docker):
    result = docker.run("javascript", "console.log(6 * 7)")
    record("Node print", "ok, 42", f"{result.status}, {result.stdout.strip()!r}, {result.seconds:.1f}s",
           result.status == "ok" and result.stdout.strip() == "42" and not leftovers())


def test_a_runtime_error_is_an_error_with_its_message(docker):
    python = docker.run("python", "raise ValueError('boom here')")
    node = docker.run("javascript", "throw new Error('boom there')")
    record("Runtime error (Python and Node)", "error, message in stderr",
           f"{python.status}/{python.exit_code}, {node.status}/{node.exit_code}",
           python.status == "error" and "ValueError: boom here" in python.stderr and python.exit_code == 1
           and node.status == "error" and "boom there" in node.stderr and node.exit_code != 0)


def test_an_endless_loop_times_out_and_leaves_no_container(docker, monkeypatch):
    sandbox_env(monkeypatch, RUN_TIMEOUT_SECONDS="3")
    result = docker.run("python", "while True:\n    pass")
    node = docker.run("javascript", "while (true) {}")
    record("while True: pass (and Node)", "timeout after 3 s, no sv-run- container left",
           f"{result.status} {result.seconds:.1f}s, {node.status} {node.seconds:.1f}s, left={leftovers()}",
           result.status == "timeout" and node.status == "timeout" and 3 <= result.seconds < 9 and not leftovers()
           and "longer than 3 seconds" in result.stderr)


def test_endless_output_is_capped_and_the_container_removed(docker, monkeypatch):
    sandbox_env(monkeypatch, RUN_MAX_OUTPUT_CHARS="1000", RUN_TIMEOUT_SECONDS="8")
    result = docker.run("python", "while True:\n    print('x' * 80)")
    record("Endless printing", "truncated, 1000 chars, container removed",
           f"{result.status}, truncated={result.truncated}, chars={len(result.stdout)}, left={leftovers()}",
           result.truncated and len(result.stdout) == 1000 and result.status == "error" and not leftovers())


def test_the_network_is_not_reachable(docker, monkeypatch):
    sandbox_env(monkeypatch, RUN_TIMEOUT_SECONDS="10")
    result = docker.run("python", "import socket\nsocket.create_connection(('example.com', 80), timeout=4)\nprint('reached')")
    node = docker.run("javascript", "require('net').connect(80, '1.1.1.1').on('error', e => { console.log('failed', e.code); })")
    record("Network attempt", "fails (no network)", f"python={result.status} {result.stderr.strip().splitlines()[-1:]}, "
           f"node={node.stdout.strip()!r}",
           result.status == "error" and "reached" not in result.stdout and "failed" in node.stdout)


def test_writing_outside_tmp_fails_but_tmp_works(docker):
    code = ("import os\n"
            "for path in ('/etc/sv-test', '/usr/sv-test', '/sv-test', '/home/sv-test'):\n"
            "    try:\n        open(path, 'w').write('x'); print('WROTE', path)\n"
            "    except OSError as e:\n        print('blocked', type(e).__name__)\n"
            "open('/tmp/ok', 'w').write('fine'); print('tmp ok')\n")
    result = docker.run("python", code)
    lines = result.stdout.split("\n")
    record("Write outside /tmp", "blocked everywhere, /tmp works", f"{result.status}, {lines}",
           result.status == "ok" and "WROTE" not in result.stdout and sum(l.startswith("blocked") for l in lines) == 4 and "tmp ok" in lines)


def test_a_memory_bomb_is_killed_and_the_host_is_fine(docker):
    result = docker.run("python", "hold = []\nwhile True:\n    hold.append(bytearray(20_000_000))")
    record("Memory bomb (128 MB cap)", "error, killed (exit 137), memory line",
           f"{result.status}, exit={result.exit_code}, {result.seconds:.1f}s, left={leftovers()}",
           result.status == "error" and result.exit_code == 137 and "too much memory" in result.stderr
           and not leftovers())
    after = docker.run("python", "print('still fine')")
    assert after.status == "ok" and after.stdout.strip() == "still fine"


def test_a_process_bomb_is_stopped_by_the_process_limit(docker):
    code = ("import subprocess\nprocs = []\n"
            "try:\n    for i in range(500):\n        procs.append(subprocess.Popen(['sleep', '30']))\n"
            "    print('no limit')\n"
            "except OSError as e:\n    print('limited at', len(procs))\n"
            "for p in procs:\n    p.kill()\n")
    result = docker.run("python", code)
    found = re.search(r"limited at (\d+)", result.stdout)  # the JVM may print warning lines around it
    count = int(found.group(1)) if found else -1
    record("Process bomb (pids limit 64)", "OSError before 64 processes", f"{result.status}, {result.stdout.strip()!r}",
           result.status == "ok" and 0 < count <= 64 and not leftovers())


# --------------------------------------------------------------------------------------------------------------------
# Python indented excerpt, and C, C++ and Java
# --------------------------------------------------------------------------------------------------------------------
TIMES = {}   # language -> (first run, second run) of hello world, in seconds
LANGS = ["c", "cpp", "java"]
SRC = {}     # (scenario, language) -> source code

_C_COMMON = {  # the C subset that is also valid C++ (casts on malloc)
    "hello": '#include <stdio.h>\nint main(void) { puts("hello c-family"); return 0; }\n',
    "compile_error": "#include <stdio.h>\nint main( { puts(\"x\"); }\n",
    "crash": "int main(void) { int *p = 0; return *p; }\n",
    "loop": "int main(void) { for (;;) { } }\n",
    "endless": '#include <stdio.h>\nint main(void) { for (;;) puts("xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"); }\n',
    "network": ('#include <stdio.h>\n#include <sys/socket.h>\n#include <netinet/in.h>\n#include <arpa/inet.h>\n'
                'int main(void) { int s = socket(AF_INET, SOCK_STREAM, 0); struct sockaddr_in a = {0};\n'
                '  a.sin_family = AF_INET; a.sin_port = htons(80); inet_pton(AF_INET, "1.1.1.1", &a.sin_addr);\n'
                '  if (connect(s, (struct sockaddr *)&a, sizeof a) == 0) puts("reached"); else puts("connect failed"); return 0; }\n'),
    "write": ('#include <stdio.h>\nint main(void) {\n  const char *paths[] = {"/etc/sv-test", "/usr/sv-test", "/sv-test", "/home/sv-test"};\n'
              '  for (int i = 0; i < 4; i++) { FILE *f = fopen(paths[i], "w"); if (f) puts("WROTE"); else puts("blocked"); }\n'
              '  FILE *t = fopen("/tmp/ok", "w"); puts(t ? "tmp ok" : "tmp blocked"); return 0; }\n'),
    "memory": '#include <stdlib.h>\n#include <string.h>\nint main(void) { for (;;) { char *p = (char *)malloc(20000000); if (p) memset(p, 1, 20000000); } }\n',
    "procs": ('#include <stdio.h>\n#include <unistd.h>\nint main(void) { int n = 0;\n'
              '  for (int i = 0; i < 1000; i++) { pid_t c = fork(); if (c < 0) break; if (c == 0) { pause(); _exit(0); } n++; }\n'
              '  printf("limited at %d\\n", n); fflush(stdout); return 0; }\n'),
    "hostile": ('#include <stdio.h>\n#include <string.h>\n/* $(touch /tmp/x) `touch /tmp/x` \' " ; & | > \n'
                'EOF\n*/\nint main(void) {\n  const char *s = "$(touch /tmp/x) `touch /tmp/x` \'single\' \\"double\\" ; EOF";\n'
                '  puts(s); FILE *f = fopen("/tmp/x", "r"); puts(f ? "SPOOFED" : "plain text"); return 0; }\n'),
    "exit222": "int main(void) { return 222; }\n",
}
for _scenario, _code in _C_COMMON.items():
    SRC[(_scenario, "c")] = SRC[(_scenario, "cpp")] = _code
SRC[("hello", "cpp")] = '#include <iostream>\nint main() { std::cout << "hello c-family" << std::endl; return 0; }\n'
SRC[("crash", "cpp")] = "int main() { int *p = nullptr; return *p; }\n"

_JAVA = {
    "hello": 'public class Main { public static void main(String[] a) { System.out.println("hello java"); } }\n',
    "compile_error": 'public class Main { public static void main(String[] a) { System.out.println("x") } }\n',
    "crash": 'public class Main { public static void main(String[] a) { String s = null; System.out.println(s.length()); } }\n',
    "loop": 'public class Main { public static void main(String[] a) { while (true) { } } }\n',
    "endless": ('public class Main { public static void main(String[] a) { while (true) '
                'System.out.println("xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"); } }\n'),
    "network": ('public class Main { public static void main(String[] a) { try { new java.net.Socket("1.1.1.1", 80); '
                'System.out.println("reached"); } catch (Exception e) { System.out.println("connect failed"); } } }\n'),
    "write": ('import java.io.*;\npublic class Main { public static void main(String[] a) throws Exception {\n'
              '  for (String p : new String[] {"/etc/sv-test", "/usr/sv-test", "/sv-test", "/home/sv-test"}) {\n'
              '    try { new FileWriter(p).close(); System.out.println("WROTE"); } catch (IOException e) { System.out.println("blocked"); } }\n'
              '  new FileWriter("/tmp/ok").close(); System.out.println("tmp ok"); } }\n'),
    "memory": ('import java.util.*;\npublic class Main { public static void main(String[] a) { List<byte[]> hold = new ArrayList<>();\n'
              '  while (true) hold.add(new byte[20000000]); } }\n'),
    "procs": ('public class Main { public static void main(String[] a) { int n = 0;\n'
              '  try { while (n < 5000) { Thread t = new Thread(() -> { try { Thread.sleep(100000); } catch (Exception e) { } });\n'
              '    t.setDaemon(true); t.start(); n++; } System.out.println("no limit"); }\n'
              '  catch (Throwable e) { System.out.println("limited at " + n); System.exit(0); } } }\n'),
    "hostile": ('public class Main {\n  /* $(touch /tmp/x) `touch /tmp/x` \' " ; & | >\nEOF\n  */\n'
                '  public static void main(String[] a) {\n'
                '    String s = "$(touch /tmp/x) `touch /tmp/x` \'single\' \\"double\\" ; EOF";\n'
                '    System.out.println(s); System.out.println(new java.io.File("/tmp/x").exists() ? "SPOOFED" : "plain text"); } }\n'),
    "exit222": "public class Main { public static void main(String[] a) { System.exit(222); } }\n",
}
for _scenario, _code in _JAVA.items():
    SRC[(_scenario, "java")] = _code


def go(docker, scenario, language):
    return docker.run(language, SRC[(scenario, language)])


def test_a_python_indented_method_excerpt_runs(docker):
    code = "    @staticmethod\n    def add(a, b):\n        return a + b\n\n    print(add(2, 3))\n"
    result = docker.run("python", code)
    record("Python indented excerpt", "ok, 5 (dedented before running)", f"{result.status}, {result.stdout.strip()!r}",
           result.status == "ok" and result.stdout.strip() == "5")
    broken = docker.run("python", "    def f():\n        return missing_name\n\n    print(f())\n")
    assert broken.status == "error" and "NameError" in broken.stderr and "line 2" in broken.stderr  # line numbers kept


@pytest.mark.parametrize("language", LANGS)
def test_compiled_hello_world_with_cold_and_warm_times(docker, language):
    first = go(docker, "hello", language)
    second = go(docker, "hello", language)
    TIMES[language] = (first.seconds, second.seconds)
    record(f"{language}: hello world", "ok, phase run, prints hello", f"{first.status}/{first.phase} {first.seconds:.1f}s then "
           f"{second.seconds:.1f}s, {first.stdout.strip()!r}",
           first.status == "ok" and second.status == "ok" and first.phase == "run" and first.stdout.startswith("hello")
           and not leftovers())


@pytest.mark.parametrize("language", LANGS)
def test_compiled_compile_error_is_phase_compile(docker, language):
    result = go(docker, "compile_error", language)
    record(f"{language}: compile error", "error, phase compile, compiler message",
           f"{result.status}/{result.phase}, {result.stderr.strip().splitlines()[:1]}",
           result.status == "error" and result.phase == "compile" and "error" in result.stderr.lower()
           and result.exit_code is None and result.stdout == "")


@pytest.mark.parametrize("language", LANGS)
def test_compiled_runtime_crash_is_phase_run(docker, language):
    result = go(docker, "crash", language)
    record(f"{language}: runtime crash", "error, phase run", f"{result.status}/{result.phase}, exit={result.exit_code}, "
           f"{result.stderr.strip().splitlines()[:1]}",
           result.status == "error" and result.phase == "run" and result.exit_code not in (None, 0, 222)
           and ("NullPointerException" in result.stderr or "signal" in result.stderr))


@pytest.mark.parametrize("language", LANGS)
def test_compiled_infinite_loop_times_out_and_leaves_no_container(docker, monkeypatch, language):
    sandbox_env(monkeypatch, RUN_TIMEOUT_SECONDS="3", COMPILE_EXTRA_SECONDS="10")
    result = go(docker, "loop", language)
    record(f"{language}: infinite loop", "timeout, no container left", f"{result.status} {result.seconds:.1f}s, left={leftovers()}",
           result.status == "timeout" and "longer than 13 seconds" in result.stderr and not leftovers())


@pytest.mark.parametrize("language", LANGS)
def test_compiled_endless_output_is_capped(docker, monkeypatch, language):
    sandbox_env(monkeypatch, RUN_MAX_OUTPUT_CHARS="1000")
    result = go(docker, "endless", language)
    record(f"{language}: endless output", "truncated, 1000 chars, container removed",
           f"{result.status}, truncated={result.truncated}, chars={len(result.stdout)}, left={leftovers()}",
           result.truncated and len(result.stdout) == 1000 and not leftovers())


@pytest.mark.parametrize("language", LANGS)
def test_compiled_network_attempt_fails(docker, language):
    result = go(docker, "network", language)
    record(f"{language}: network attempt", "connect fails", f"{result.status}, {result.stdout.strip()!r}",
           "connect failed" in result.stdout and "reached" not in result.stdout)


@pytest.mark.parametrize("language", LANGS)
def test_compiled_write_outside_tmp_fails(docker, language):
    result = go(docker, "write", language)
    lines = result.stdout.split()
    record(f"{language}: write outside /tmp", "4 blocked, /tmp works", f"{result.status}, {lines}",
           result.status == "ok" and lines.count("blocked") == 4 and "WROTE" not in lines and lines[-2:] == ["tmp", "ok"])


@pytest.mark.parametrize("language", LANGS)
def test_compiled_memory_bomb_is_stopped_and_the_next_run_is_fine(docker, language):
    result = go(docker, "memory", language)
    record(f"{language}: memory bomb", "stopped (killed or out-of-memory error)",
           f"{result.status}, exit={result.exit_code}, {result.seconds:.1f}s, left={leftovers()}",
           result.status == "error" and (result.exit_code == 137 or "OutOfMemoryError" in result.stderr) and not leftovers())
    after = go(docker, "hello", language)
    assert after.status == "ok"


@pytest.mark.parametrize("language", LANGS)
def test_compiled_process_bomb_is_stopped_by_the_pids_limit(docker, language):
    result = go(docker, "procs", language)
    found = re.search(r"limited at (\d+)", result.stdout)  # the JVM may print warning lines around it
    count = int(found.group(1)) if found else -1
    limit = 256 if language == "java" else 128
    record(f"{language}: process/thread bomb", f"stopped before {limit}", f"{result.status}, {result.stdout.strip()!r}",
           result.status == "ok" and 0 < count < limit and not leftovers())


@pytest.mark.parametrize("language", LANGS)
def test_hostile_text_in_the_code_is_plain_text(docker, language):
    result = go(docker, "hostile", language)
    record(f"{language}: $(...), backticks, quotes, EOF", "compiles and runs as plain text",
           f"{result.status}/{result.phase}, {result.stdout.strip().splitlines()[-1:]}",
           result.status == "ok" and "SPOOFED" not in result.stdout and "plain text" in result.stdout
           and "$(touch /tmp/x)" in result.stdout)


@pytest.mark.parametrize("language", LANGS)
def test_a_program_exiting_with_the_compile_code_is_not_a_compile_failure(docker, language):
    result = go(docker, "exit222", language)
    record(f"{language}: exit code 222 in the program", "error, phase run, exit 1 (remapped)",
           f"{result.status}/{result.phase}, exit={result.exit_code}",
           result.status == "error" and result.phase == "run" and result.exit_code == 1)


def test_java_class_name_handling(docker):
    cases = {
        "package + public class not Main": ('package demo.shop;\npublic class Greeter {\n  public static void main(String[] a) { System.out.println("greeter"); }\n}\n', "greeter"),
        "no public class": ('class Solo {\n  public static void main(String[] a) { System.out.println("solo"); }\n}\n', "solo"),
        "main in a second class": ('public class Helper { static int one() { return 1; } }\nclass Runner {\n  public static void main(String[] a) { System.out.println("runner " + Helper.one()); }\n}\n', "runner 1"),
        "final public class": ('public final class Fin {\n  public static void main(String[] a) { System.out.println("fin"); }\n}\n', "fin"),
    }
    seen = {name: docker.run("java", code) for name, (code, _) in cases.items()}
    record("Java class-name handling", "all four run", ", ".join(f"{k}: {v.stdout.strip() or v.stderr.strip()[:40]}" for k, v in seen.items()),
           all(seen[k].status == "ok" and seen[k].stdout.strip() == want for k, (_, want) in cases.items()))
    nomain = docker.run("java", "public class Lib { }\n")
    assert nomain.status == "error" and nomain.phase == "run"  # no main: an ordinary error, shown as such


# --------------------------------------------------------------------------------------------------------------------
# SQL: the sample database and the student's query, in the same container
# --------------------------------------------------------------------------------------------------------------------
SQL_SETUP = ("CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT, city TEXT);"
             "CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER, total REAL);"
             "INSERT INTO customers VALUES (1,'Asha','Pune'),(2,'Ben',NULL),(3,'Chen','Lima');"
             "INSERT INTO orders VALUES (1,1,25.5),(2,1,10),(3,2,99.99),(4,3,5),(5,3,7.25);")


def sql(docker, query, setup=SQL_SETUP):
    import json
    return docker.run("sql", json.dumps({"setup": setup, "query": query}))


def test_sql_select_join_and_aggregate(docker):
    plain = sql(docker, "SELECT id, name, city FROM customers ORDER BY id")
    joined = sql(docker, "SELECT c.name, o.total FROM customers c JOIN orders o ON o.customer_id = c.id ORDER BY o.id")
    summed = sql(docker, "SELECT c.name, COUNT(*) AS n, ROUND(SUM(o.total), 2) AS t FROM customers c "
                         "JOIN orders o ON o.customer_id = c.id GROUP BY c.name ORDER BY c.name")
    record("SQL select, join, aggregate", "rows as a table, NULL kept",
           f"{plain.status}/{len(plain.result_table['rows'])} rows, {joined.result_table['rows'][:2]}, "
           f"{summed.result_table['rows']}, {plain.seconds:.1f}s",
           plain.result_table["rows"][1] == [2, "Ben", None] and joined.result_table["rows"][0] == ["Asha", 25.5]
           and summed.result_table["rows"] == [["Asha", 2, 35.5], ["Ben", 1, 99.99], ["Chen", 2, 12.25]]
           and plain.result_table["columns"] == ["id", "name", "city"] and not leftovers())


def test_sql_syntax_error_empty_result_and_insert_then_select(docker):
    broken = sql(docker, "SELEC name FROM customers")
    empty = sql(docker, "SELECT * FROM customers WHERE id = 99")
    both = sql(docker, "INSERT INTO customers VALUES (4,'Dev','Oslo'); SELECT COUNT(*) AS n FROM customers;")
    only = sql(docker, "DELETE FROM orders WHERE total < 8")
    record("SQL error, empty result, insert then select", "exit 1 + message; 0 rows; 4; OK. 2 rows changed.",
           f"{broken.status}/{broken.exit_code} {broken.stderr.strip()!r}, {empty.result_table['rows']}, "
           f"{both.result_table['rows']}, {only.stdout!r}",
           broken.status == "error" and broken.exit_code == 1 and "syntax error" in broken.stderr
           and broken.result_table is None and empty.status == "ok" and empty.result_table["rows"] == []
           and empty.result_table["columns"] == ["id", "name", "city"] and both.result_table["rows"] == [[4]]
           and only.stdout == "OK. 2 rows changed." and only.result_table is None)


def test_sql_500_rows_are_cut_to_200_with_the_total_kept(docker):
    result = sql(docker, "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 500) SELECT x FROM c")
    table = result.result_table
    record("SQL 500 rows", "200 rows shown, rows_total 500, truncated",
           f"{result.status}, shown={len(table['rows'])}, total={table['rows_total']}, truncated={table['truncated']}",
           len(table["rows"]) == 200 and table["rows_total"] == 500 and table["truncated"] is True)


def test_sql_infinite_recursive_query_times_out_and_leaves_no_container(docker, monkeypatch):
    sandbox_env(monkeypatch, RUN_TIMEOUT_SECONDS="3")
    result = sql(docker, "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c")
    record("SQL infinite recursive CTE", "timeout after 3 s, no container left",
           f"{result.status} {result.seconds:.1f}s, left={leftovers()}",
           result.status == "timeout" and 3 <= result.seconds < 9 and not leftovers())


def test_sql_files_and_extensions_are_denied_and_nothing_survives_a_run(docker):
    attach = sql(docker, "ATTACH DATABASE '/tmp/x.db' AS x")
    extension = sql(docker, "SELECT load_extension('/lib/x.so')")
    pragma = sql(docker, "PRAGMA writable_schema = 1")
    vacuum = sql(docker, "VACUUM INTO '/tmp/y.db'")
    drop = sql(docker, "DROP TABLE orders; SELECT 1 AS ok")
    again = sql(docker, "SELECT COUNT(*) FROM orders")
    command = docker.command("sql", "sv-run-0123456789abcdef")
    record("SQL ATTACH / load_extension / PRAGMA / VACUUM denied", "all errors; a fresh database every run; no network",
           f"{attach.stderr.strip()!r}, {extension.stderr.strip()!r}, {pragma.status}, {vacuum.status}, again={again.result_table['rows']}",
           all(r.status == "error" and r.exit_code == 1 for r in (attach, extension, pragma, vacuum))
           and "not authorized" in attach.stderr and "load_extension" in extension.stderr
           and drop.status == "ok" and again.result_table["rows"] == [[5]]
           and command[command.index("--network") + 1] == "none" and not leftovers())


def test_sql_the_text_of_the_query_is_data_not_commands(docker):
    hostile = "SELECT '$(touch /tmp/x) `id` \"q\" ; EOF' AS s /* ' $(id) \nEOF\n */"
    result = sql(docker, hostile)
    record("SQL hostile text", "plain text back",
           f"{result.status}, {result.result_table['rows'] if result.result_table else result.stderr!r}",
           result.status == "ok" and result.result_table["rows"] == [["$(touch /tmp/x) `id` \"q\" ; EOF"]])


# -- sandbox images with packages (skillverify/python:1, skillverify/node:1, skillverify/gcc:1) ------------------------
PY_IMPORTS = ["requests", "yaml", "flask", "flask_cors", "flask_socketio", "socketio", "fastapi", "pydantic", "httpx",
              "sqlalchemy", "pymongo", "mongomock", "numpy", "pandas", "sklearn", "scipy", "matplotlib", "pytest", "bs4",
              "dateutil", "jinja2", "click", "tqdm"]


def test_python_every_listed_package_imports_and_prints_a_version(docker):
    code = ("import importlib, warnings\nwarnings.simplefilter('ignore')\n" + f"for name in {PY_IMPORTS!r}:\n"
            "    module = importlib.import_module(name)\n    print(name, getattr(module, '__version__', 'ok'))\n")
    result = docker.run("python", code)
    seen = [line.split()[0] for line in result.stdout.splitlines()]
    record("Python: import all 23 packages", "all imported, versions printed",
           f"{result.status}, {len(seen)} lines, {result.seconds:.1f}s, {result.stderr.strip()[-80:]!r}",
           result.status == "ok" and seen == PY_IMPORTS and not leftovers())


def test_python_numpy_pandas_sklearn_fit_and_predict(docker):
    code = ("import numpy as np, pandas as pd\nfrom sklearn.linear_model import LinearRegression\n"
            "df = pd.DataFrame({'x': [1, 2, 3, 4], 'y': [2, 4, 6, 8]})\n"
            "model = LinearRegression().fit(df[['x']], df['y'])\nprint(round(float(model.predict(np.array([[5]]))[0]), 3))\n"
            "print(df.describe().loc['mean', 'x'])\n")
    result = docker.run("python", code)
    record("Python: numpy + pandas + sklearn", "10.0 and 2.5", f"{result.status}, {result.stdout.split()}, {result.seconds:.1f}s",
           result.status == "ok" and result.stdout.split() == ["10.0", "2.5"])


def test_python_matplotlib_saves_in_tmp_only(docker):
    good = docker.run("python", "import matplotlib.pyplot as plt\nplt.plot([1, 2])\nplt.savefig('/tmp/x.png')\n"
                                "import os\nprint(os.path.getsize('/tmp/x.png') > 100)")
    bad = docker.run("python", "import matplotlib.pyplot as plt\nplt.plot([1, 2])\nplt.savefig('/opt/x.png')")
    record("Python: matplotlib savefig", "/tmp works, /opt fails",
           f"{good.status} {good.stdout.strip()!r}, {bad.status} {bad.stderr.strip().splitlines()[-1][:60]!r}",
           good.status == "ok" and good.stdout.strip() == "True" and bad.status == "error"
           and ("Read-only" in bad.stderr or "denied" in bad.stderr))


def test_python_flask_test_client_and_yaml(docker):
    flask = docker.run("python", "from flask import Flask\napp = Flask(__name__)\n@app.route('/')\ndef index():\n"
                                 "    return 'hi'\nresponse = app.test_client().get('/')\nprint(response.status_code, response.data)")
    yaml = docker.run("python", "import yaml\nprint(yaml.safe_load('a: [1, 2]\\nb: x'))")
    record("Python: Flask test client, yaml.safe_load", "200 b'hi'; dict",
           f"{flask.stdout.strip()!r} / {yaml.stdout.strip()!r}",
           flask.stdout.strip() == "200 b'hi'" and yaml.stdout.strip() == "{'a': [1, 2], 'b': 'x'}")


def test_python_requests_fails_fast_with_a_connection_error(docker):
    code = ("import requests\ntry:\n    requests.get('http://example.com', timeout=5)\n"
            "except requests.exceptions.ConnectionError as error:\n    print('ConnectionError')\n")
    result = docker.run("python", code)
    record("Python: requests.get without network", "ConnectionError printed, run ends normally, fast",
           f"{result.status}, {result.stdout.strip()!r}, {result.seconds:.1f}s",
           result.status == "ok" and result.stdout.strip() == "ConnectionError" and result.seconds < 8 and not leftovers())


def test_python_numpy_threads_do_not_exhaust_the_process_limit(docker):
    result = docker.run("python", "import numpy as np\na = np.random.rand(200, 200)\nprint((a @ a).shape)")
    record("Python: numpy matrix product (pids limit 64)", "(200, 200)", f"{result.status}, {result.stdout.strip()!r}",
           result.status == "ok" and result.stdout.strip() == "(200, 200)")


def test_javascript_require_and_import_of_image_packages(docker):
    cjs = docker.run("javascript", "const _ = require('lodash');\nconst dayjs = require('dayjs');\n"
                                   "const { v4 } = require('uuid');\nconst express = require('express');\n"
                                   "console.log(_.chunk([1, 2, 3], 2).length, dayjs('2020-05-17').format('YYYY'), v4().length, typeof express);")
    esm = docker.run("javascript", "import _ from 'lodash';\nimport dayjs from 'dayjs';\nimport { v4 } from 'uuid';\n"
                                   "import express from 'express';\n"
                                   "console.log(_.chunk([1, 2, 3], 2).length, dayjs('2020-05-17').format('YYYY'), v4().length, typeof express);")
    record("JavaScript: require and import of lodash/express/dayjs/uuid", "2 2020 36 function, both ways",
           f"{cjs.stdout.strip()!r} / {esm.stdout.strip()!r} {esm.stderr.strip()[-60:]!r}",
           cjs.stdout.strip() == "2 2020 36 function" and esm.stdout.strip() == "2 2020 36 function")


def test_javascript_dom_example_with_jsdom(docker):
    code = ("function makeCard() {\n  const card = document.createElement('article');\n"
            "  const title = document.createElement('h2');\n  title.textContent = 'Price unavailable';\n"
            "  card.appendChild(title);\n  return card;\n}\nconst card = makeCard();\n"
            "console.log(card.children[0].textContent);\nlocalStorage.setItem('k', 'v');\nconsole.log(localStorage.getItem('k'),"
            " typeof window, typeof HTMLElement, typeof CustomEvent, card instanceof Node);\n")
    from api.runnable import javascript_runnable, uses_dom
    result = docker.run("javascript", code)
    plain = docker.run("javascript", "console.log(typeof globalThis['doc' + 'ument'])")
    record("JavaScript: DOM through jsdom", "Price unavailable / v object function function true; plain code has no document",
           f"{result.stdout.split(chr(10))[:2]}, plain={plain.stdout.strip()!r}, {result.seconds:.1f}s",
           result.status == "ok" and result.stdout.splitlines() == ["Price unavailable", "v object function function true"]
           and plain.stdout.strip() == "undefined" and uses_dom(code) and javascript_runnable(code))


def test_javascript_a_package_that_is_not_installed_gives_module_not_found(docker):
    esm = docker.run("javascript", "import x from 'left-pad';\nconsole.log(1);")
    cjs = docker.run("javascript", "require('left-pad');")
    record("JavaScript: package not installed", "error, module-not-found",
           f"{esm.status} {cjs.status}", esm.status == "error" and cjs.status == "error"
           and "ERR_MODULE_NOT_FOUND" in esm.stderr and "MODULE_NOT_FOUND" in cjs.stderr)


C_SQLITE = """#include <stdio.h>
#include <sqlite3.h>
int main(void) {
    sqlite3 *db; sqlite3_stmt *st;
    sqlite3_open(":memory:", &db);
    sqlite3_exec(db, "CREATE TABLE t(a INT); INSERT INTO t VALUES (3),(4);", 0, 0, 0);
    sqlite3_prepare_v2(db, "SELECT SUM(a) FROM t", -1, &st, 0);
    sqlite3_step(st);
    printf("%d\\n", sqlite3_column_int(st, 0));
    sqlite3_finalize(st); sqlite3_close(db);
    return 0;
}
"""
CPP_LIBS = """#include <iostream>
#include <nlohmann/json.hpp>
#include <boost/algorithm/string.hpp>
#include <zlib.h>
#include <openssl/sha.h>
#include <cstdio>
int main() {
    auto j = nlohmann::json::parse(R"({"name":"x","list":[1,2,3]})");
    std::string s = "  Hello  "; boost::trim(s); boost::to_upper(s);
    std::cout << j["name"].get<std::string>() << " " << j["list"].size() << " " << s << "\\n";
    std::cout << std::hex << crc32(0L, (const Bytef*)"hello", 5) << "\\n";
    unsigned char d[SHA256_DIGEST_LENGTH]; SHA256((const unsigned char*)"abc", 3, d);
    for (int i = 0; i < 4; i++) std::printf("%02x", d[i]);
    std::printf("\\n");
}
"""


def test_c_sqlite_in_memory(docker):
    result = docker.run("c", C_SQLITE)
    record("C: sqlite3 in memory", "7", f"{result.status}/{result.phase}, {result.stdout.strip()!r}, {result.seconds:.1f}s",
           result.status == "ok" and result.stdout.strip() == "7" and not leftovers())


def test_cpp_nlohmann_boost_zlib_openssl_and_the_compile_time(docker):
    result = docker.run("cpp", CPP_LIBS)
    record("C++: nlohmann + Boost + zlib + OpenSSL", "x 3 HELLO / 3610a686 / ba7816bf",
           f"{result.status}/{result.phase}, {result.stdout.split()}, {result.seconds:.1f}s, {result.stderr.strip()[-80:]!r}",
           result.status == "ok" and result.stdout.split() == ["x", "3", "HELLO", "3610a686", "ba7816bf"] and not leftovers())


def test_cpp_a_missing_header_is_a_compile_error(docker):
    result = docker.run("cpp", "#include <nonexistent/thing.h>\nint main() { return 0; }\n")
    record("C++: missing header", "error, phase compile", f"{result.status}/{result.phase}",
           result.status == "error" and result.phase == "compile" and "nonexistent" in result.stderr)


STUB = "def split_tags(tags):\n    # TODO: implement"


def test_python_an_empty_stub_runs_as_submitted_and_a_filled_in_one_works(docker):
    from api.runnable import python_runnable
    stub = docker.run("python", STUB)
    done = docker.run("python", "def split_tags(tags):\n    return [t.strip() for t in tags.split(',')]\n"
                                "print(split_tags('a, b'))")
    record("Python: empty stub as submitted, then filled in", "error IndentationError; ['a', 'b']; starter counts as runnable",
           f"{stub.status}, {stub.stderr.strip().splitlines()[-1][:60]!r}, {done.stdout.strip()!r}",
           stub.status == "error" and "IndentationError" in stub.stderr and done.stdout.strip() == "['a', 'b']"
           and python_runnable(STUB))


IMPORT_SAMPLE = ["urllib3", "certifi", "idna", "werkzeug", "jinja2", "starlette", "typing_extensions", "soupsieve"]
IMPORT_SKIP = set()   # names that need something extra at import: none so far (all 71 import in the image)


def test_python_dependency_modules_import(docker):
    code = "".join(f"import {name}\n" for name in IMPORT_SAMPLE) + "print('imported', %d)" % len(IMPORT_SAMPLE)
    result = docker.run("python", code)
    record("Python: import urllib3 certifi idna werkzeug jinja2 starlette typing_extensions soupsieve", "all import",
           f"{result.status}, {result.stdout.strip()!r}, {result.stderr.strip()[-60:]!r}",
           result.status == "ok" and result.stdout.strip() == f"imported {len(IMPORT_SAMPLE)}")


def test_python_every_name_in_the_generated_list_imports_or_is_on_the_skip_list(docker, monkeypatch):
    from pathlib import Path
    sandbox_env(monkeypatch, RUN_TIMEOUT_SECONDS="30", SANDBOX_MEMORY_MB="512")
    names = [line for line in (Path(__file__).parent.parent / "docker" / "python-import-names.txt").read_text(encoding="utf-8").splitlines()
             if line and not line.startswith("#")]
    code = ("import importlib, warnings\nwarnings.simplefilter('ignore')\nbad = []\n"
            f"for name in {names!r}:\n    try:\n        importlib.import_module(name)\n"
            "    except Exception as error:\n        bad.append(name + ': ' + type(error).__name__)\n"
            "print('BAD', bad)\nprint('COUNT', %d)" % len(names))
    result = docker.run("python", code)
    failed = [item.split(":")[0] for item in re.findall(r"'([^']+)'", result.stdout.split("BAD", 1)[-1].splitlines()[0])]
    record(f"Python: all {len(names)} names of the generated list import", f"none fail (skip list {sorted(IMPORT_SKIP)})",
           f"{result.status}, failed={failed}, {result.seconds:.1f}s",
           result.status == "ok" and f"COUNT {len(names)}" in result.stdout and set(failed) <= IMPORT_SKIP)


def test_javascript_dependency_packages_load(docker):
    result = docker.run("javascript", "const qs = require('qs');\nimport('accepts').then(() => 0);\n"
                                      "const debug = require('debug');\nconsole.log(qs.stringify({ a: 1 }), typeof debug);")
    esm = docker.run("javascript", "import qs from 'qs';\nimport debug from 'debug';\nconsole.log(qs.parse('a=1').a, typeof debug);")
    record("JavaScript: qs and debug (express dependencies)", "a=1 function; 1 function",
           f"{result.stdout.strip()!r} / {esm.stdout.strip()!r}",
           result.stdout.strip() == "a=1 function" and esm.stdout.strip() == "1 function")


def test_zz_timings(capsys):
    with capsys.disabled():
        print("\n  Hello-world time per language (first run, second run), seconds")
        for language, (cold, warm) in TIMES.items():
            print(f"    {language:<6}{cold:5.1f}  {warm:5.1f}")


def test_zz_print_the_table(capsys):
    with capsys.disabled():
        print("\n\n  Real Docker walkthrough")
        print("  " + "-" * 150)
        for what, expected, happened, verdict in RESULTS:
            print(f"  {verdict:<5}{what:<40}{expected:<50}{happened}")
        print("  " + "-" * 150)
    assert RESULTS and all(row[3] == "PASS" for row in RESULTS)
