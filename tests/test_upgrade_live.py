"""Upgrade mode live: PostgreSQL against PostgreSQL, an older major version as the source and a newer one as the
target (16.16 against 18.7 in the tests' own runs). Skipped unless SQLVERIFY_TEST_PG_OLD and SQLVERIFY_TEST_PG_NEW name
the two servers (for example postgresql://postgres@127.0.0.1:25516/postgres), with the passwords in
SQLVERIFY_TEST_PG_OLD_PASSWORD and SQLVERIFY_TEST_PG_NEW_PASSWORD, as users that may create databases and
extensions (the fixture needs pgcrypto, dblink and postgres_fdw, which the official images ship): the database
sqlverify_upgrade (after SQLVERIFY_TEST_PG_DB_PREFIX) is dropped and created on each, loaded from
tests/fixtures/pg_upgrade.sql, and dropped at the end.

What is shown: the report's head names an upgrade comparison and both versions; objects that agree agree; two real
differences between the versions get their named cause (a third with the door); every reason of the default deny
leaves its routine or view out, never called; a write the reading of the text missed is refused by the source
server itself and listed as left out ("writes data"); nothing on the source changes without the door, and with it
only the sequences move; the guard stops the run at a COMMIT inside a procedure (PostgreSQL refuses it in the
transaction the tool opened, and nothing is committed); the limits hold on the source (call time limit and its stop
after 3, statement time limit of a view, 100,000 rows per call, a lost connection); and the sign-off workflows work
unchanged. Schema upg_r2 (second fix round): types of the database with other object identifiers on each server are
named and compared by name, an enum by its labels too; a name qualified with pg_catalog reads no catalog; an aggregate
and a window function are listed; functions that change data are compared by their effects and what they return.
Schema upg_ro: without the door nothing that may write is called on either side, and every statement of the tool on
both sides runs in a transaction declared READ ONLY and rolled back, read from both servers' logs (log_statement =
'all' for that run, set with ALTER SYSTEM; the servers must be started with logging_collector = on, and
SQLVERIFY_TEST_PG_SERVERS_ARE_MINE=yes must say that nobody else uses them, else that test is skipped). Schemas
upg_r3 and upg_r3b (last fix round, one run over both): routines named like statement words are not called by those
words, two schemas' routines of one name stay apart, a quote inside a dollar-quoted string hides nothing, a trigger
function no trigger uses, the reason that governs a void routine, VARIADIC, a partitioned table's rows counted once,
the tables a trigger entry's event can write, arrays and enum labels as values, a range type's constructors."""
from __future__ import annotations

import json
import os
import re
import threading
import time

import pytest

from live_names import pg_database
from sqlverify import capture, cli, effects, functions
from sqlverify.endpoint import parse
from sqlverify.engines import connect
from sqlverify.engines.base import Function, Param, TransactionEscaped

OLD = os.environ.get("SQLVERIFY_TEST_PG_OLD")
NEW = os.environ.get("SQLVERIFY_TEST_PG_NEW")
pytestmark = pytest.mark.skipif(not (OLD and NEW), reason="SQLVERIFY_TEST_PG_OLD and SQLVERIFY_TEST_PG_NEW not set")
FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "pg_upgrade.sql")
DB = pg_database("sqlverify_upgrade")
OPEN = ["--compare-effects"]


def _admin(url: str, env: str):  # noqa: ANN202
    ep = parse(url, env)
    return connect(ep)


def _db_url(url: str, schema: str = "upg") -> str:
    base = url.split("?")[0].rsplit("/", 1)[0]
    return "%s/%s?schema=%s" % (base, DB, schema)


@pytest.fixture(scope="module")
def servers() -> tuple[str, str]:
    with open(FIXTURE, encoding="utf-8") as f:
        sql = f.read()
    for url, env in ((OLD, "SQLVERIFY_TEST_PG_OLD_PASSWORD"), (NEW, "SQLVERIFY_TEST_PG_NEW_PASSWORD")):
        eng = _admin(url, env)
        eng.run('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % DB)
        r = eng.run('CREATE DATABASE "%s"' % DB)
        assert r.ok, r.error
        eng.close()
        eng = _admin(_db_url(url), env)
        eng.conn.execute(sql)
        eng.close()
    yield _db_url(OLD), _db_url(NEW)
    for url, env in ((OLD, "SQLVERIFY_TEST_PG_OLD_PASSWORD"), (NEW, "SQLVERIFY_TEST_PG_NEW_PASSWORD")):
        eng = _admin(url, env)
        eng.run('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % DB)
        eng.close()


def _run(src: str, tgt: str, out: str, extra: list, monkeypatch: pytest.MonkeyPatch) -> tuple[int, dict]:
    monkeypatch.setenv("SQLVERIFY_SOURCE_PASSWORD", os.environ.get("SQLVERIFY_TEST_PG_OLD_PASSWORD", ""))
    monkeypatch.setenv("SQLVERIFY_TARGET_PASSWORD", os.environ.get("SQLVERIFY_TEST_PG_NEW_PASSWORD", ""))
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", src, "--target", tgt, "--out", out] + extra)
    path = os.path.join(out, "report.json")
    return code, (json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {})


def _source(url: str, read_only: bool = True):  # noqa: ANN202
    ep = parse(url, "SQLVERIFY_TEST_PG_OLD_PASSWORD")
    eng = connect(ep)
    if read_only:
        eng.make_read_only()
    return eng


def _state(url: str, env: str = "SQLVERIFY_TEST_PG_OLD_PASSWORD") -> dict:
    """Every table's rows of schemas upg and upg_new and every sequence's last value."""
    eng = connect(parse(url, env))
    try:
        out = {}
        for t in ("orders", "parent", "child", "audit", "marker"):
            r = eng.run("SELECT * FROM upg.%s ORDER BY 1" % t)
            out[t] = json.dumps(r.rows, default=str)
        for t in ("items", "parent", "child"):
            r = eng.run("SELECT * FROM upg_new.%s ORDER BY 1" % t)
            out["upg_new." + t] = json.dumps(r.rows, default=str)
        r = eng.run("SELECT last_value::text FROM pg_sequences WHERE schemaname = 'upg'")
        out["seq"] = r.rows
        return out
    finally:
        eng.close()


def _majors(res: dict) -> tuple[int, int]:
    return res["upgrade"]["source_major"], res["upgrade"]["target_major"]


def _causes(res: dict, name: str) -> list[str]:
    return [c["id"] for o in res["objects"] if o["name"] == name for c in o.get("causes", [])]


DENIED = {  # routine or view -> what its reason of being left out says
    "f_next_id": "a sequence",
    "f_notify": "sends a notification (pg_notify)",
    "f_notify_stmt": "sends a notification (NOTIFY)",
    "f_lock": "a session-level advisory lock",
    "f_kill": "an action on other sessions or on the server",
    "f_nap": "sleeps (pg_sleep) for more than 1 second",
    "f_set_session": "sets a setting for the whole session (set_config",
    "f_set_stmt": "sets the session's configuration (SET without LOCAL",
    "f_read_file": "reads the files of the server (pg_read_file)",
    "f_large_object": "a large object (lo_get)",
    "f_copy": "COPY (to or from a file or a program of the server)",
    "f_unlisted": "calls pg_column_size, a PostgreSQL-supplied routine that is not on the list",
    "f_extension": "calls digest of the extension pgcrypto, whose code is not read",
    "f_other_schema": "calls upg_other.helper, code of a schema that is not read",
    "f_dblink": "a call to another database (dblink)",
    "f_remote": "reads or writes the foreign table upg.remote_rates",
    "f_dynamic": "dynamic SQL",
    "f_calls_notify": "calls f_notify (sends a notification (pg_notify)",
    "f_bump": "INSERT",
    "f_try_remove": "DELETE",
    "v_next": "a sequence",
    "v_notifies": "calls f_notify (",
    "v_bumped": "calls f_bump (INSERT)",
}


def test_an_upgrade_run_without_the_door(servers: tuple[str, str], tmp_path: os.PathLike,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    src, tgt = servers
    before = _state(src)
    out = os.path.join(str(tmp_path), "closed")
    code, res = _run(src, tgt, out, [], monkeypatch)
    assert code == 1
    assert _state(src) == before, "the source changed without the door"
    s_major, t_major = _majors(res)
    assert s_major < t_major and res["source"]["engine"] == res["target"]["engine"] == "postgres"
    md = open(os.path.join(out, "report.md"), encoding="utf-8").read()
    assert ("**Upgrade comparison: PostgreSQL %d (source) against PostgreSQL %d (target); source and target are the "
            "same engine" % (s_major, t_major)) in md
    assert "every call and read in a transaction declared READ ONLY" in res["source"]["read_only"]
    v = {o["name"]: o["verdict_text"] for o in res["objects"]}
    for name in ("v_totals", "v_notes"):
        assert v[name].startswith("SAME ON"), (name, v[name])
    for name in ("f_amount", "f_label", "f_fmt(integer)", "f_fmt(text)", "f_short_nap", "f_orders_from"):
        assert v[name].startswith("NO DIFFERENCE"), (name, v.get(name))
    assert v["f_span"] == "ERROR ON ONE SIDE" and v["f_local"] == "DIFFERENT"
    if s_major < 17 <= t_major:
        assert _causes(res, "f_span") == ["pg17-interval-ago-at-end-only"]
    if s_major < 18 <= t_major:
        assert _causes(res, "f_local") == ["pg18-zone-abbreviation-session-first"]
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    for name, why in DENIED.items():
        assert why in left.get(name, ""), (name, left.get(name))
    assert left["f_unlisted"].startswith("not called on a PostgreSQL source (default deny)")
    assert left["v_next"].startswith("not read on a PostgreSQL source (default deny)")
    assert left["t_audit"].startswith("a trigger function")
    assert left["f_lock_row"].startswith("writes data: the source refused a write in the call's read-only transaction"), left["f_lock_row"]
    assert "cannot execute SELECT FOR UPDATE in a read-only transaction" in left["f_lock_row"]
    # a view that calls a function which writes: seen in the text, so the function that reads it is not called
    assert "reads the view v_bumped, which runs code that must not run: calls f_bump: writes data" in left["f_through_view"], left["f_through_view"]
    assert not [o for o in res["objects"] if o["name"] in DENIED or o["name"] in ("f_through_view", "f_lock_row")]
    # without the door every procedure and every table's triggers are listed, by the names a door run gives them
    for name in ("p_add_order", "p_remove_parent", "p_commits"):
        assert left.get(name, "").startswith("a procedure: compared only with --compare-effects, "
                                             "--source-is-a-copy and --target-is-a-copy"), (name, left.get(name))
    for name in ("orders:insert", "orders:update"):
        assert "--compare-effects, --source-is-a-copy and --target-is-a-copy" in left.get(name, ""), (name, left.get(name))


def test_the_source_refuses_writes_in_its_read_only_transactions(servers: tuple[str, str]) -> None:
    src, _ = servers
    eng = _source(src)
    try:
        r = eng.run_rolled_back("SELECT upg.f_bump(1)", 10)
        assert not r.ok and r.error.startswith("ReadOnlySqlTransaction")
        r = eng.run("INSERT INTO upg.marker VALUES (1)")
        assert not r.ok and r.error.startswith("ReadOnlySqlTransaction")
        r = eng.run("SELECT current_setting('transaction_read_only')")
        assert r.rows == [["on"]]
        rows = list(eng.stream("SELECT current_setting('transaction_read_only'), count(*) FROM upg.orders"))
        assert rows[0][0] == "on"
        assert len(eng.refusals) == 2
    finally:
        eng.close()
    assert _state(src)["marker"] == "[]"


def test_an_upgrade_run_with_the_door(servers: tuple[str, str], tmp_path: os.PathLike,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    src, tgt = servers
    before = _state(src)
    code, res = _run(src, tgt, os.path.join(str(tmp_path), "open"), OPEN, monkeypatch)
    assert code == 1
    after = _state(src)
    assert {k: x for k, x in after.items() if k != "seq"} == {k: x for k, x in before.items() if k != "seq"}
    v = {o["name"]: o["verdict_text"] for o in res["objects"]}
    for name in ("p_add_order", "f_bump", "orders:insert", "orders:update"):
        assert v[name].startswith("NO DIFFERENCE"), (name, v.get(name))
    assert v["f_try_remove"] == "DIFFERENT EFFECTS"
    s_major, t_major = _majors(res)
    if s_major < 18 <= t_major:
        assert _causes(res, "f_try_remove") == ["pg18-restrict-violation-sqlstate"]
        # deleting the referenced parent fails on both sides, with 23503 on the older and 23001 on the newer: the
        # same engine on both sides, so the SQLSTATEs are compared (the messages are not)
        assert v["p_remove_parent"] == "DIFFERENT EFFECTS"
        assert _causes(res, "p_remove_parent") == ["pg18-restrict-violation-sqlstate"]
    else:
        assert v["p_remove_parent"].startswith("NO DIFFERENCE")
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    assert "COMMIT" in left["p_commits"]
    for name in ("f_notify", "f_set_session", "f_extension", "f_remote", "f_unlisted"):
        assert name in left and name not in v, name
    moved = res["effects"]["sequences_moved"]
    assert {(m["side"], m["sequence"]) for m in moved} == {("source", "upg.order_seq"), ("target", "upg.order_seq")}


def test_the_guard_on_a_postgresql_source(servers: tuple[str, str], tmp_path: os.PathLike,
                                          monkeypatch: pytest.MonkeyPatch,
                                          capsys: pytest.CaptureFixture) -> None:
    """PostgreSQL refuses a COMMIT inside a procedure called in the transaction the tool opened (SQLSTATE 2D000):
    nothing is committed, and the run stops as for an escape. Shown on one call, then in a whole run where the
    reading of the text is bypassed."""
    src, tgt = servers
    eng = _source(src)
    try:
        fn = Function("upg", "p_commits", [Param("p_n", "integer")], "void", kind="procedure")
        fn.all_params = [Param("p_n", "integer")]  # type: ignore[attr-defined]
        cap = capture.Capturer(eng, "source", 30)
        with pytest.raises(TransactionEscaped) as e:
            cap.run("procedure p_commits(7)", lambda: eng.call_effects(fn, fn.all_params, [7]), [])
        assert "procedure p_commits(7) on the source tried to end the transaction" in str(e.value)
        assert "invalid transaction termination" in str(e.value)
    finally:
        eng.close()
    real = effects.writes.forbidden
    monkeypatch.setattr(effects.writes, "forbidden", lambda t, e: [] if "upg.marker" in t.lower() and "commit" in
                        t.lower() else real(t, e))
    code, res = _run(src, tgt, os.path.join(str(tmp_path), "forced"), OPEN + ["--only", "^p_commits$"],
                     monkeypatch)
    err = capsys.readouterr().err
    assert code == 2 and res == {}
    assert "the guard stopped the run" in err and "p_commits" in err and "on the source" in err
    assert _state(src)["marker"] == "[]"  # PostgreSQL refused the COMMIT: nothing was committed


def test_the_limits_on_a_postgresql_source(servers: tuple[str, str], tmp_path: os.PathLike,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    src, tgt = servers
    s_lim, t_lim = src.replace("schema=upg", "schema=upg_lim"), tgt.replace("schema=upg", "schema=upg_lim")
    code, res = _run(s_lim, t_lim, os.path.join(str(tmp_path), "limits"),
                     ["--call-timeout", "2", "--statement-timeout", "2", "--only", "^(f_slow|f_many|v_slow)$"],
                     monkeypatch)
    assert code in (0, 1), res
    o = {x["name"]: x for x in res["objects"]}
    slow = o["f_slow"]  # its call with NULL returns at once; the others run out of time, and after 3 none is made
    assert slow["outcomes"].get("limit", 0) >= 2 and slow["outcomes"].get("not_made_time_limit", 0) > 0
    assert "3 calls ran out of time (--call-timeout 2 s)" in slow["reason"]
    many = o["f_many"]
    assert many["outcomes"].get("too_many_rows", 0) > 0 and "more than 100000 rows" in many["reason"]
    assert o["v_slow"]["verdict_text"] == "CANNOT TELL" and "time limit" in json.dumps(o["v_slow"]).lower()


def test_a_lost_connection_on_the_source(servers: tuple[str, str]) -> None:
    src, _ = servers
    eng = _source(src)
    killer = _source(src, read_only=False)
    try:
        pid = eng.run("SELECT pg_backend_pid()").rows[0][0]

        def kill() -> None:
            time.sleep(1.0)
            killer.run("SELECT pg_terminate_backend(%s)" % pid)
        t = threading.Thread(target=kill)
        t.start()
        r = eng.run_rolled_back("SELECT count(*) FROM generate_series(1, 2000000000)", 30)
        t.join()
        assert r.limit.startswith("connection lost"), r
        again = eng.run_rolled_back("SELECT upg.f_bump(2)", 10)  # reconnected, and still read only
        assert again.error.startswith("ReadOnlySqlTransaction")
    finally:
        eng.close()
        killer.close()


def test_the_sign_off_workflows_unchanged(servers: tuple[str, str], tmp_path: os.PathLike,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    src, tgt = servers
    base = str(tmp_path)
    code, res = _run(src, tgt, os.path.join(base, "plan"), ["--plan-only"], monkeypatch)
    assert code == 0 and res["plan_only"] and res["upgrade"]
    acc = os.path.join(base, "accept.toml")
    code, res1 = _run(src, tgt, os.path.join(base, "run1"), ["--write-acceptance", acc], monkeypatch)
    assert code == 1 and os.path.exists(acc)
    text = open(acc, encoding="utf-8").read()
    assert "f_span" in text and "f_local" in text
    text = text.replace('reason = ""', 'reason = "a documented change between the major versions"').replace(
        'by = ""', 'by = "the tests"')
    with open(acc, "w", encoding="utf-8") as f:
        f.write(text)
    code, res2 = _run(src, tgt, os.path.join(base, "run2"),
                      ["--accept", acc, "--previous", os.path.join(base, "run1", "report.json")], monkeypatch)
    assert code == 0, res2.get("summary")
    assert res2["summary"]["accepted"] >= 2 and res2["summary"]["differ_not_accepted"] == 0
    assert res2["since_last_run"]["counts"]["NEW"] == 0


# ---------------------------------------------------------------- fix round (schema upg_new)

NEW_ERRORS = {  # function or view -> (the cause, the version it changed in)
    "f_bin": ("pg17-to-bin-to-oct", 17), "v_bin": ("pg17-to-bin-to-oct", 17),
    "f_at_local": ("pg17-at-local", 17), "f_timeout": ("pg17-transaction-timeout", 17),
    "f_sorted": ("pg18-array-sort", 18), "f_roman": ("pg18-to-number-roman", 18),
}


def test_the_fix_round_without_the_door(servers: tuple[str, str], tmp_path: os.PathLike,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    src, tgt = (u.replace("schema=upg", "schema=upg_new") for u in servers)
    before = _state(src)
    out = os.path.join(str(tmp_path), "fix")
    code, res = _run(src, tgt, out, [], monkeypatch)
    assert code == 1 and _state(src) == before
    s, t = _majors(res)
    v = {o["name"]: o for o in res["objects"]}
    assert v["v_amounts"]["verdict_text"].startswith("SAME ON")
    for name, (cause, n) in NEW_ERRORS.items():  # new in the newer version: an error on the source only
        if s < n <= t:
            assert v[name]["verdict_text"] == "ERROR ON ONE SIDE", (name, v[name]["verdict_text"])
            assert _causes(res, name) == [cause], (name, _causes(res, name))
    if s < 18 <= t:
        # both sides fail, with different SQLSTATEs (XX000 and 10608): a difference, with the XML cause
        assert v["f_xpath"]["verdict_text"] == "DIFFERENT"
        assert "with different SQLSTATEs (SQLSTATE XX000 on the source, 10608 on the target)" in v["f_xpath"]["reason"]
        assert _causes(res, "f_xpath") == ["pg18-xml-error-codes"]
        # the function's own SET TimeZone = 'Asia/Kolkata'
        assert v["f_zone"]["verdict_text"] == "DIFFERENT"
        assert _causes(res, "f_zone") == ["pg18-zone-abbreviation-session-first"]
        assert v["v_grouping"]["verdict_text"] in ("SHAPE", "DIFFERENT")
        assert _causes(res, "v_grouping") == ["pg18-grouping-sets-results"]
        # the unusual values: a negative interval, the RN pattern, a character of Unicode 16.0
        for name, cause, why in (("f_quarter", "pg18-extract-quarter-negative", "negative interval"),
                                 ("f_parse", "pg18-to-number-roman", "roman numerals (RN)"),
                                 ("f_norm", "pg18-unicode-16", "assigned in Unicode 16.0")):
            assert v[name]["verdict"] in ("DIFFERENT", "ERROR ON ONE SIDE"), (name, v[name]["verdict_text"])
            assert _causes(res, name) == [cause], (name, _causes(res, name))
            notes = [c.get("note", "") for c in v[name]["calls"] if c["outcome"] in ("differs", "error_source")]
            assert any(why in n for n in notes), (name, notes)
            assert any(c.get("values_from") == "an unusual value for what the text does with it"
                       for c in v[name]["calls"])
    md = open(os.path.join(out, "report.md"), encoding="utf-8").read()
    if s < 17 <= t:
        assert 'Release note (PostgreSQL 17, E.13.3.5. Functions, https://www.postgresql.org/docs/release/17.0/): ' \
               '"Add functions to convert integers to binary and octal strings"' in md
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    assert left["f_free"].startswith("changes data")
    for name in ("p_set_amount", "p_xpath"):
        assert left[name] == "a procedure: compared only with --compare-effects, --source-is-a-copy and " \
                             "--target-is-a-copy, which were not all given", (name, left.get(name))
    assert res["summary"]["differ"] == res["summary"]["differ_with_cause"]


def test_the_fix_round_with_the_door(servers: tuple[str, str], tmp_path: os.PathLike,
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    src, tgt = (u.replace("schema=upg", "schema=upg_new") for u in servers)
    before = _state(src)
    code, res = _run(src, tgt, os.path.join(str(tmp_path), "fix_open"), OPEN, monkeypatch)
    assert code == 1
    after = _state(src)
    assert after == before
    s, t = _majors(res)
    v = {o["name"]: o for o in res["objects"]}
    # a procedure that writes through an automatically updatable view: compared by its effects on the view's table
    p = v["p_set_amount"]
    assert p["compared_by"] == "effects" and p["verdict_text"].startswith("NO DIFFERENCE")
    assert p["tables_written"]["source"] == ["upg_new.items"]
    assert any("an automatically updatable view of the table upg_new.items" in n for n in p["notes"])
    assert not [x for x in res["left_out"] if x["name"] == "p_set_amount"]
    if s < 18 <= t:
        # both sides fail with different SQLSTATEs inside a procedure: DIFFERENT EFFECTS, the XML cause
        assert v["p_xpath"]["verdict_text"] == "DIFFERENT EFFECTS"
        assert "a different SQLSTATE" in v["p_xpath"]["reason"]
        assert _causes(res, "p_xpath") == ["pg18-xml-error-codes"]
        # 23001 on the newer side inside a routine that catches foreign_key_violation (23503) on the older
        assert v["f_free"]["verdict_text"] == "ERROR ON ONE SIDE"
        assert _causes(res, "f_free") == ["pg18-restrict-violation-sqlstate"]


def test_the_reads_at_connecting_are_read_only_on_both_sides(servers: tuple[str, str],
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlverify.engines.postgres import PostgresEngine
    src, _ = servers
    wrapped: list[str] = []
    real = PostgresEngine._read_only

    def spy(self: PostgresEngine, sql: str):  # noqa: ANN202
        wrapped.append(sql)
        return real(self, sql)
    monkeypatch.setattr(PostgresEngine, "_read_only", spy)
    ep = parse(src, "SQLVERIFY_TEST_PG_OLD_PASSWORD")
    ep.read_only_source = True
    eng = connect(ep)
    try:
        assert any("current_setting('TimeZone')" in x for x in wrapped)
        assert any("server_version_num" in x for x in wrapped)
        assert eng.major >= 10 and eng.session.get("session_time_zone")
    finally:
        eng.close()
    asked = list(wrapped)
    wrapped.clear()
    eng = connect(parse(src, "SQLVERIFY_TEST_PG_OLD_PASSWORD"))  # a target, or another engine's run
    eng.close()
    assert wrapped == asked


def test_the_statement_timeout_reaches_a_postgresql_target(servers: tuple[str, str]) -> None:
    from sqlverify import runner
    _, tgt = servers

    class Oracle:  # the source of an Oracle, SQL Server or Db2 run: no session limit of its own to set
        engine = "oracle"
    eng = connect(parse(tgt, "SQLVERIFY_TEST_PG_NEW_PASSWORD"))
    try:
        assert eng.run("SHOW statement_timeout").rows == [["2min"]]
        eng.statement_timeout_s = 7
        runner.apply_statement_timeouts(Oracle(), eng)  # type: ignore[arg-type]
        assert eng.run("SHOW statement_timeout").rows == [["7s"]]
    finally:
        eng.close()


# ---------------------------------------------------------------- second fix round (schema upg_r2)

R2_CHANGERS = ("f_add_log", "f_add_logs", "f_add_log_t", "f_add_log_out", "f_promote")


def _r2(servers: tuple[str, str]) -> tuple[str, str]:
    return tuple(u.replace("schema=upg", "schema=upg_r2") for u in servers)  # type: ignore[return-value]


def _r2_state(url: str) -> str:
    eng = connect(parse(url, "SQLVERIFY_TEST_PG_OLD_PASSWORD"))
    try:
        return json.dumps([eng.run("SELECT * FROM upg_r2.%s ORDER BY 1" % t).rows for t in ("items", "grades",
                                                                                             "log")], default=str)
    finally:
        eng.close()


def _type_oids(url: str, env: str) -> dict:
    eng = connect(parse(url, env))
    try:
        r = eng.run("SELECT t.typname, t.oid::int FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
                    "WHERE n.nspname = 'upg_r2' AND t.typname IN ('rating', '_rating', 'addr', 'floatrange')")
        return dict(r.rows)
    finally:
        eng.close()


def test_the_second_fix_round_without_the_door(servers: tuple[str, str], tmp_path: os.PathLike,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    src, tgt = _r2(servers)
    s_oids, t_oids = _type_oids(src, "SQLVERIFY_TEST_PG_OLD_PASSWORD"), _type_oids(tgt, "SQLVERIFY_TEST_PG_NEW_PASSWORD")
    assert all(s_oids[k] != t_oids[k] for k in s_oids), (s_oids, t_oids)  # the types' identifiers differ
    before = _r2_state(src)
    out = os.path.join(str(tmp_path), "r2")
    code, res = _run(src, tgt, out, [], monkeypatch)
    assert code in (0, 1) and _r2_state(src) == before
    s, t = _majors(res)
    v = {o["name"]: o for o in res["objects"]}
    # 1. a type of the database is named and compared by its name: equal types and values agree
    assert v["v_typed"]["verdict_text"].startswith("SAME ON"), v["v_typed"]
    for name in ("f_rating_of", "f_addr_of"):
        assert v[name]["verdict_text"].startswith("NO DIFFERENCE"), (name, v[name]["verdict_text"])
    md = open(os.path.join(out, "report.md"), encoding="utf-8").read()
    js = open(os.path.join(out, "report.json"), encoding="utf-8").read()
    for oid in list(s_oids.values()) + list(t_oids.values()):
        assert not re.search(r"(?<![\w.])%d(?![\w.])" % oid, md + js), oid
    if s < 17 <= t:  # the enum grade has the label 'c' from PostgreSQL 17 on: a difference, said as such
        assert v["v_grade"]["verdict"] == "SHAPE"
        assert "enum types whose labels differ: g (the enum type upg_r2.grade has other labels: source 'a', 'b'; " \
               "target 'a', 'b', 'c')" in v["v_grade"]["reason"]
    # 2. a name qualified with pg_catalog reads no catalog; a reader of the catalog stays left out
    for name in ("f_label", "f_upper"):
        assert v[name]["verdict_text"].startswith("NO DIFFERENCE"), (name, v[name]["verdict_text"])
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    assert left["f_columns"].startswith("not comparable: reads PostgreSQL's own catalog, which two servers do not "
                                        "hold alike"), left["f_columns"]
    assert "source: pg_attribute, pg_class" in left["f_columns"] and "pg_catalog;" not in left["f_columns"]
    # 3. an aggregate and a window function are accounted for
    assert left["group_concat"].startswith("an aggregate (CREATE AGGREGATE)")
    assert left["f_row_number"].startswith("a window function")
    # 4. without the door a function that changes data names the two options, whatever it returns
    for name in R2_CHANGERS + ("f_regrade",):
        assert left.get(name, "").startswith("changes data: source: "), (name, left.get(name))
        assert left[name].endswith("compared by its effects only with --compare-effects, --source-is-a-copy and "
                                   "--target-is-a-copy, which were not all given"), (name, left[name])
    # another reason governs, with and without the door (last fix round, point 4)
    assert left["f_dyn_log"].startswith("dynamic SQL: "), left["f_dyn_log"]
    assert left["f_notify_log"].startswith("not called on a PostgreSQL source (default deny): source: sends a "
                                           "notification (pg_notify)"), left["f_notify_log"]


def test_the_second_fix_round_with_the_door(servers: tuple[str, str], tmp_path: os.PathLike,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    src, tgt = _r2(servers)
    before = _r2_state(src)
    code, res = _run(src, tgt, os.path.join(str(tmp_path), "r2_open"), OPEN, monkeypatch)
    assert code in (0, 1) and _r2_state(src) == before
    v = {o["name"]: o for o in res["objects"]}
    for name in R2_CHANGERS:  # by its effects, and by what it returns
        assert v[name]["compared_by"] == "effects", (name, v.get(name))
        assert v[name]["verdict_text"].startswith("NO DIFFERENCE"), (name, v[name]["verdict_text"])
    for name in ("f_add_logs", "f_add_log_t"):
        assert v[name]["outputs_compared"] == [["return", "return", "return"]]
        assert any(c["source"].get("return (rows)") for c in v[name]["calls"]), name
    assert {x[0] for x in v["f_add_log_out"]["outputs_compared"]} >= {"o_id", "o_msg"}
    assert v["f_promote"]["tables_written"]["source"] == ["upg_r2.items"]
    s, t = _majors(res)
    if s < 17 <= t:  # the rows it changes hold an enum whose labels differ: a difference of the call, said as such
        assert v["f_regrade"]["verdict_text"] == "DIFFERENT EFFECTS"
        diffs = [d for c in v["f_regrade"]["calls"] for d in c.get("differences", [])]
        assert any("enum types whose labels differ: g (the enum type upg_r2.grade has other labels" in
                   d.get("shape", "") for d in diffs), diffs[:2]
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    assert left["f_dyn_log"].startswith("dynamic SQL: ")
    assert left["f_notify_log"].startswith("not called on a PostgreSQL source (default deny): source: sends a "
                                           "notification (pg_notify)")
    assert not [n for n in R2_CHANGERS + ("f_dyn_log", "f_notify_log")
                if left.get(n, "").startswith("does not return a single value")]


# ---------------------------------------------------------------- read only without the door (schema upg_ro)

RO_WRITERS = ("f_send", "f_read", "f_drop_table", "f_drop_queue", "f_touch", "f_send_one")
RO_READERS = ("f_messages", "f_count")
ENVS = ("SQLVERIFY_TEST_PG_OLD_PASSWORD", "SQLVERIFY_TEST_PG_NEW_PASSWORD")
_LOG_ENTRY = re.compile(r"^\d{4}-\d\d-\d\d [\d:.]+ \S+ \[(\d+)\] ([A-Z]+):  (.*)$")


def _ro(servers: tuple[str, str]) -> tuple[str, str]:
    return tuple(u.replace("schema=upg", "schema=upg_ro") for u in servers)  # type: ignore[return-value]


def _ro_state(url: str, env: str) -> dict:
    """Every table of schema upg_ro by a hash of its rows (a table dropped is missing), and every sequence's last
    value."""
    eng = connect(parse(url, env))
    try:
        out = {}
        for (t,) in eng.run("SELECT tablename FROM pg_tables WHERE schemaname = 'upg_ro' ORDER BY 1").rows:
            r = eng.run("SELECT count(*), md5(coalesce(string_agg(x::text, '|' ORDER BY x::text), '')) "
                        "FROM upg_ro.%s x" % t)
            out["table " + t] = r.rows[0]
        for n, v in eng.run("SELECT sequencename, last_value::text FROM pg_sequences WHERE schemaname = 'upg_ro' "
                            "ORDER BY 1").rows:
            out["sequence " + n] = v
        return out
    finally:
        eng.close()


OWN_SERVERS = "SQLVERIFY_TEST_PG_SERVERS_ARE_MINE"


class _StatementLog:
    """log_statement = 'all' on one server for the length of a run (ALTER SYSTEM and a reload; reset after), then the
    statements the server logged meanwhile, by server process, the test's own sessions left out. The server must
    write its log to a file (logging_collector = on), read back with pg_read_file."""

    def __init__(self, url: str, env: str) -> None:
        self.url, self.env, self.mine = url, env, set()

    def _eng(self):  # noqa: ANN202
        return connect(parse(self.url, self.env))

    def start(self) -> None:
        if os.environ.get(OWN_SERVERS) != "yes":  # before the first statement: ALTER SYSTEM is for everybody on the server
            pytest.skip("changes the server's settings (ALTER SYSTEM): set %s=yes when both servers are your own, used by "
                        "nobody else" % OWN_SERVERS)
        eng = self._eng()
        try:
            if not eng.run("SELECT pg_current_logfile()").rows[0][0]:
                pytest.skip("the server writes no log file (start it with -c logging_collector=on)")
            for st in ("ALTER SYSTEM SET log_statement = 'all'", "ALTER SYSTEM SET log_line_prefix = '%m [%p] '",
                       "SELECT pg_reload_conf()"):
                r = eng.run(st)
                assert r.ok, r.error
        finally:
            eng.close()
        time.sleep(1.0)  # the reload reaches the server's processes
        eng = self._eng()
        try:
            self.mine.add(eng.run("SELECT pg_backend_pid()").rows[0][0])
            self.file = eng.run("SELECT pg_current_logfile()").rows[0][0]
            self.mark = eng.run("SELECT size FROM pg_stat_file(%s)" % eng.string_literal(self.file)).rows[0][0]
        finally:
            eng.close()

    def stop(self) -> dict[int, list[str]]:
        time.sleep(1.0)  # the log collector has written what the run's sessions sent
        eng = self._eng()
        try:
            self.mine.add(eng.run("SELECT pg_backend_pid()").rows[0][0])
            for st in ("ALTER SYSTEM RESET log_statement", "ALTER SYSTEM RESET log_line_prefix",
                       "SELECT pg_reload_conf()"):
                eng.run(st)
            text = eng.run("SELECT pg_read_file(%s, %d, 500000000)" % (eng.string_literal(self.file),
                                                                         self.mark)).rows[0][0]
        finally:
            eng.close()
        entries: list[list] = []
        for ln in text.splitlines():
            m = _LOG_ENTRY.match(ln)
            if m:
                entries.append([int(m.group(1)), m.group(2), m.group(3)])
            elif entries:
                entries[-1][2] += "\n" + ln
        out: dict[int, list[str]] = {}
        for pid, level, msg in entries:
            if level == "LOG" and pid not in self.mine:
                m = re.match(r"(?s)(?:statement|execute [^:]*): (.*)$", msg)
                if m:
                    out.setdefault(pid, []).append(m.group(1).strip())
        return out


def _outside_read_only(stmts: list[str]) -> list[str]:
    """The statements of one session that ran outside a transaction declared READ ONLY (its first statement) and
    rolled back; the session's own SET and RESET excepted."""
    bad, state = [], "idle"
    for s in stmts:
        u = " ".join(s.split()).upper().rstrip(";")
        if state == "idle":
            if u.startswith("BEGIN") or u.startswith("START TRANSACTION"):
                state = "begun"
            elif not (re.match(r"(SET|RESET) ", u) and not re.match(r"SET (TRANSACTION|LOCAL) ", u)):
                bad.append("outside a transaction: " + s)
            continue
        if state == "begun":
            if u != "SET TRANSACTION READ ONLY":
                bad.append("a transaction not declared READ ONLY first: " + s)
            state = "open"
            continue
        if u == "ROLLBACK":
            state = "idle"
        elif u in ("COMMIT", "END") or u.startswith("COMMIT ") or u.startswith("PREPARE TRANSACTION"):
            bad.append("committed: " + s)
            state = "idle"
    if state != "idle":
        bad.append("a transaction left open")
    return bad


def _named(stmts: list[str], names: tuple) -> list[str]:
    return [s for s in stmts if re.search(r'(?<![\w$])"?(?:%s)"?\s*\(' % "|".join(names), s)]


def test_without_the_door_nothing_that_may_write_is_called_on_either_side(servers: tuple[str, str],
                                                                          tmp_path: os.PathLike,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """Both servers log every statement of the run: none calls a function that may write, on either side; every
    statement of the tool (its SET and RESET excepted) runs in a transaction declared READ ONLY and rolled back, on
    both sides; every table and sequence of the schema is the same after the run, on both sides; the functions that
    only read are compared."""
    urls = _ro(servers)
    before = [_ro_state(u, e) for u, e in zip(urls, ENVS)]
    assert before[0]["table q_spare"][0] == 1 and before[0]["sequence q_jobs_msg_id_seq"] == "3"
    logs = [_StatementLog(u, e) for u, e in zip(urls, ENVS)]
    for lg in logs:
        lg.start()
    try:
        code, res = _run(urls[0], urls[1], os.path.join(str(tmp_path), "ro"), [], monkeypatch)
    finally:
        seen = [lg.stop() for lg in logs]
    assert code in (0, 1), res.get("summary")
    after = [_ro_state(u, e) for u, e in zip(urls, ENVS)]
    assert after[0] == before[0], "the source changed"
    assert after[1] == before[1], "the target changed"
    for side, sessions in zip(("source", "target"), seen):
        stmts = [s for ss in sessions.values() for s in ss]
        assert len(stmts) > 100, (side, len(stmts))
        assert _named(stmts, RO_WRITERS) == [], (side, _named(stmts, RO_WRITERS)[:3])
        for name in RO_READERS:
            assert _named(stmts, (name,)), (side, name)
        for pid, ss in sessions.items():
            assert _outside_read_only(ss) == [], (side, pid, _outside_read_only(ss)[:3])
        assert not [s for s in stmts if re.search(r"(?i)\bnextval\s*\(|\bsetval\s*\(", s)], side
    for side in ("source", "target"):
        assert "every call and read in a transaction declared READ ONLY" in res[side]["read_only"], side
    v = {o["name"]: o for o in res["objects"]}
    assert v["f_messages"]["compared_by"] == "rows" and v["f_messages"]["verdict_text"].startswith("NO DIFFERENCE")
    assert v["f_count"]["verdict_text"].startswith("NO DIFFERENCE")
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    writers = ("f_send(text, text)", "f_send(text, text, integer)", "f_read", "f_drop_table", "f_drop_queue",
               "f_touch", "f_send_one")
    for name in writers:
        assert name in left and name not in v, (name, left.get(name))
        assert not left[name].startswith("writes data: the"), (name, left[name])  # left out before any call
    assert left["f_touch"] == "changes data: source: UPDATE; target: UPDATE; compared by its effects only with " \
                              "--compare-effects, --source-is-a-copy and --target-is-a-copy, which were not all given"
    for name in ("f_drop_queue", "f_send_one"):  # DDL and dynamic SQL reached: the two options are not named
        assert "--compare-effects" not in left[name], (name, left[name])


def test_without_the_door_the_target_refuses_a_write_too(servers: tuple[str, str]) -> None:
    """The target's session of a run without the door, as the runner makes it: a write is refused by the server
    (SQLSTATE 25006), recorded, and a sequence does not move."""
    _, tgt = _ro(servers)
    ep = parse(tgt, "SQLVERIFY_TEST_PG_NEW_PASSWORD")
    ep.read_only_target = True
    eng = connect(ep)
    before = _ro_state(tgt, "SQLVERIFY_TEST_PG_NEW_PASSWORD")
    try:
        eng.make_read_only("target")
        r = eng.run_rolled_back("SELECT * FROM upg_ro.f_send('jobs', 'x')", 10)
        assert not r.ok and r.error.startswith("ReadOnlySqlTransaction"), r
        r = eng.run("SELECT nextval('upg_ro.q_jobs_msg_id_seq')")
        assert not r.ok and r.error.startswith("ReadOnlySqlTransaction"), r
        assert len(eng.refusals) == 2
        assert eng.run("SELECT current_setting('transaction_read_only')").rows == [["on"]]
    finally:
        eng.close()
    assert _ro_state(tgt, "SQLVERIFY_TEST_PG_NEW_PASSWORD") == before


def test_with_the_door_the_read_only_schema_as_before(servers: tuple[str, str], tmp_path: os.PathLike,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    urls = _ro(servers)
    before = [_ro_state(u, e) for u, e in zip(urls, ENVS)]
    code, res = _run(urls[0], urls[1], os.path.join(str(tmp_path), "ro_open"), OPEN, monkeypatch)
    assert code in (0, 1), res.get("summary")
    assert [_ro_state(u, e) for u, e in zip(urls, ENVS)] == before
    assert "read_only" not in res["target"]
    v = {o["name"]: o for o in res["objects"]}
    assert v["f_touch"]["compared_by"] == "effects" and v["f_touch"]["verdict_text"].startswith("NO DIFFERENCE")
    assert v["f_messages"]["compared_by"] == "rows" and v["f_count"]["verdict_text"].startswith("NO DIFFERENCE")
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    # dynamic SQL governs, as for a function of one value (last fix round: the INSERT and UPDATE inside $QUERY$ ...
    # $QUERY$ are a literal, and the reason that governs is given whatever the function returns)
    for name in ("f_send(text, text)", "f_send(text, text, integer)", "f_drop_table", "f_drop_queue", "f_send_one"):
        assert left.get(name, "").startswith("dynamic SQL: "), (name, left.get(name))
    assert left["f_read"].startswith("dynamic SQL: ")


# ---------------------------------------------------------------- last fix round (schemas upg_r3 and upg_r3b)

def _r3(servers: tuple[str, str]) -> tuple[str, str]:
    return tuple(u.replace("schema=upg", "schema=upg_r3,upg_r3b") for u in servers)  # type: ignore[return-value]


def _r3_state(url: str, env: str) -> dict:
    eng = connect(parse(url, env))
    try:
        out = {}
        for (s, t) in eng.run("SELECT schemaname, tablename FROM pg_tables WHERE schemaname IN ('upg_r3', 'upg_r3b') "
                              "ORDER BY 1, 2").rows:
            out["%s.%s" % (s, t)] = eng.run("SELECT count(*), md5(coalesce(string_agg(x::text, '|' ORDER BY "
                                            "x::text), '')) FROM %s.%s x" % (s, t)).rows[0]
        return out
    finally:
        eng.close()


WORD_CALLS = ("unit DELETE", "unit CREATE", "calls create", "calls delete", "calls send", "calls read", "calls archive",
              "hashtext")


def _r3_common(res: dict) -> tuple[dict, dict]:
    """What a run over upg_r3 and upg_r3b shows with and without the door: (objects by name, left out by name)."""
    v = {o["name"]: o for o in res["objects"]}
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    every = " ".join(left.values()) + " ".join(o.get("reason", "") for o in v.values())
    # 1. a statement word is no call of a routine of that name; two schemas' routines of one name stay apart
    assert not [w for w in WORD_CALLS if w in every], [w for w in WORD_CALLS if w in every]
    for name in ("upg_r3.f_count", "upg_r3.f_trigger_text", "upg_r3b.f_b", "upg_r3b.helper"):
        assert v[name]["verdict_text"].startswith("NO DIFFERENCE"), (name, v.get(name), left.get(name))
    assert left["upg_r3.f_a"] == "dynamic SQL: source: calls upg_r3.helper (dynamic SQL); target: calls " \
                                 "upg_r3.helper (dynamic SQL)"
    assert "DDL" in left["upg_r3b.f_tmp_count"] and "unit" not in left["upg_r3b.f_tmp_count"].replace("(its own", "")
    # 2. what follows a quote inside a dollar-quoted string is read
    assert left["upg_r3.f_fmt_count"] == "dynamic SQL: source: dynamic SQL; target: dynamic SQL"
    # 3. a trigger function no trigger uses
    assert left["upg_r3.t_unused"].startswith("a trigger function that no trigger of the compared schemas uses")
    assert left["upg_r3.t_used"] == "a trigger function: never called alone; compared through its triggers (with " \
                                    "the door)"
    # 4. the reason that governs, not the shape of what it returns
    assert not [n for n, r in left.items() if r.startswith("does not return a single value")], left
    assert left["upg_r3.f_ddl_void"].startswith("never called: it could end or leave the transaction") and \
        "DDL (its own text)" in left["upg_r3.f_ddl_void"]
    assert left["upg_r3.f_lock_session"].startswith("not called on a PostgreSQL source (default deny): source: a "
                                                    "session-level advisory lock")
    assert left["upg_r3.f_dyn_void"].startswith("dynamic SQL: ")
    assert v["upg_r3.f_lock_xact"]["compared_by"] == "outputs" and \
        functions.XACT_LOCK_NOTE in v["upg_r3.f_lock_xact"]["notes"]
    assert v["upg_r3.f_join"]["verdict_text"].startswith("NO DIFFERENCE")
    assert any(c["source_sql"].startswith('SELECT "upg_r3"."f_join"(VARIADIC CAST(\'{"Y",""}\'')
               for c in v["upg_r3.f_join"]["calls"])
    # 5. each row once: the partitions' rows are in their parent's count
    tables = {t["table"]: t["rows"][0] for t in res["rows"]["tables"]}
    assert res["rows"]["rows_held_identically"] == sum(tables.values()) - tables["upg_r3.events_2024"] - \
        tables["upg_r3.events_2025"] == 13
    # 7. arrays of one, two and three elements; an enum's labels; no call passed a routine's own validation
    calls = v["upg_r3.f_jobs_in"]["calls"]
    assert [c["source"] for c in calls if c["values"] == ['{"1","2","3"}']] == [3]  # keys of the data
    assert {c["values_from"] for c in calls} >= {functions.ORIGIN_ARRAY}
    assert any(c["source"] == 1 for c in v["upg_r3.f_with_a"]["calls"])  # a JSON array the routine reads
    moods = v["upg_r3.f_mood_text"]["calls"]
    assert sorted(str(c["values"][0]) for c in moods) == ["None", "happy", "ok", "sad"]
    assert {c["values_from"] for c in moods if c["values"][0]} == {functions.ORIGIN_ENUM}
    assert v["upg_r3.f_check_name"]["verdict_text"] == "CANNOT TELL"
    assert "no call passed the routine's own validation" in v["upg_r3.f_check_name"]["reason"]
    # 8. the constructors the server made for the range type
    for name in ("upg_r3.floatrange(double precision, double precision)", "upg_r3.floatmultirange()",
                 "upg_r3.floatmultirange(floatrange[])"):
        assert left[name].startswith("made by the server for the "), (name, left.get(name))
    return v, left


def test_the_last_fix_round_without_the_door(servers: tuple[str, str], tmp_path: os.PathLike,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    urls = _r3(servers)
    before = [_r3_state(u, e) for u, e in zip(urls, ENVS)]
    code, res = _run(urls[0], urls[1], os.path.join(str(tmp_path), "r3"), [], monkeypatch)
    assert code in (0, 1), res.get("summary")
    assert [_r3_state(u, e) for u, e in zip(urls, ENVS)] == before
    v, left = _r3_common(res)
    for name in ("upg_r3.f_purge", "upg_r3.f_quote"):  # a static DELETE, read after a quote inside dollars too
        assert left[name] == "changes data: source: DELETE; target: DELETE; " + functions.NO_DOOR_TAIL, left[name]


def test_the_last_fix_round_with_the_door(servers: tuple[str, str], tmp_path: os.PathLike,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    urls = _r3(servers)
    before = _r3_state(urls[0], ENVS[0])
    code, res = _run(urls[0], urls[1], os.path.join(str(tmp_path), "r3_open"), OPEN, monkeypatch)
    assert code in (0, 1), res.get("summary")
    assert _r3_state(urls[0], ENVS[0]) == before
    v, left = _r3_common(res)
    for name in ("upg_r3.f_purge", "upg_r3.f_quote", "upg_r3.send"):  # its static writes: by its effects
        assert v[name]["compared_by"] == "effects" and v[name]["verdict_text"].startswith("NO DIFFERENCE"), \
            (name, v.get(name), left.get(name))
    # 6. a trigger entry lists only what its event can write
    assert v["upg_r3.orders:insert"]["tables_written"]["source"] == ["upg_r3.orders", "upg_r3.audit"]
    assert sorted(v["upg_r3.orders:delete"]["tables_written"]["source"]) == ["upg_r3.audit", "upg_r3.order_lines",
                                                                             "upg_r3.orders"]
