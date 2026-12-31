"""Upgrade mode (PostgreSQL to PostgreSQL), offline: the default deny on the source (`pg_builtins`), the pairing by
argument types, the reasons of being left out, the guard on a refused COMMIT, the report's head, and the causes of
changes between major versions (`causes.upgrade_causes`, docs/UPGRADE_CAUSES.md)."""
from __future__ import annotations

import importlib.util
import json
import os
import re

import pytest

from sqlverify import capture, causes, functions, pg_builtins, report, runner
from sqlverify.engines.base import Catalog, Function, Param, Result, TransactionEscaped
from sqlverify.engines.postgres import _SESSION_STATEMENT
from sqlverify.sources import closure

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _cat(units: dict[str, str] | None = None) -> Catalog:
    cat = Catalog(schemas=["app"])
    for name, src in (units or {}).items():
        cat.functions.append(Function("app", name, [Param("p", "integer")], "integer", src))
        cat.units[name] = src
    cat.outside_routines = {  # type: ignore[attr-defined]
        "upper": [("pg_catalog", "")], "pg_notify": [("pg_catalog", "")], "pg_sleep": [("pg_catalog", "")],
        "set_config": [("pg_catalog", "")], "pg_column_size": [("pg_catalog", "")],
        "pg_read_file": [("pg_catalog", "")], "lo_get": [("pg_catalog", "")], "digest": [("ext", "pgcrypto")],
        "helper": [("other", "")], "numeric": [("pg_catalog", "")], "setseed": [("pg_catalog", "")]}
    cat.foreign_tables = {"rates": "app.rates (server s)", "app.rates": "app.rates (server s)"}  # type: ignore
    return cat


def _reasons(text: str) -> list[str]:
    return pg_builtins.Resolver(_cat()).reasons(text)


# ---------------------------------------------------------------- default deny on the source

@pytest.mark.parametrize("text, expect", [
    ("BEGIN PERFORM pg_notify('c', 'x'); END", "sends a notification (pg_notify)"),
    ("BEGIN NOTIFY orders; END", "sends a notification (NOTIFY)"),
    ("BEGIN PERFORM pg_sleep(5); END", "sleeps (pg_sleep) for more than 1 second"),
    ("BEGIN PERFORM pg_sleep(p); END", "sleeps (pg_sleep) for more than 1 second"),
    ("BEGIN PERFORM set_config('a.b', 'c', false); END", "sets a setting for the whole session"),
    ("BEGIN SET work_mem = '8MB'; RETURN 1; END", "sets the session's configuration"),
    ("BEGIN RESET ALL; END", "sets the session's configuration"),
    ("BEGIN COPY t TO PROGRAM 'cat'; END", "COPY (to or from a file or a program of the server)"),
    ("SELECT pg_read_file('x')", "reads the files of the server (pg_read_file)"),
    ("SELECT lo_get(p)", "a large object (lo_get)"),
    ("SELECT setseed(0.5)", "sets the session's random seed"),
    ("SELECT pg_column_size(p)", "calls pg_column_size, a PostgreSQL-supplied routine that is not on the list"),
    ("SELECT ext.digest(p::text, 'sha256')", "calls digest of the extension pgcrypto, whose code is not read"),
    ("SELECT other.helper(p)", "calls other.helper, code of a schema that is not read"),
    ("SELECT rate FROM rates WHERE code = p", "reads or writes the foreign table app.rates (server s)"),
])
def test_each_reason_of_the_default_deny(text: str, expect: str) -> None:
    got = _reasons(text)
    assert any(expect in r for r in got), got


@pytest.mark.parametrize("text", [
    "SELECT upper(note) FROM t WHERE id = p",
    "BEGIN PERFORM pg_sleep(0.5); RETURN p; END",
    "BEGIN PERFORM set_config('TimeZone', 'UTC', true); END",
    "BEGIN SET LOCAL work_mem = '8MB'; END",
    "UPDATE t SET a = 1",  # a data change: `sources.direct_reasons` names it, not this list
    "SELECT x::numeric(10, 2) FROM generate_series(1, 3) AS g(x)",
    "SELECT f(p) FROM t",  # the application's own routine: followed by sources.closure
    "SELECT nextval('s')",  # a sequence: named by sources.direct_reasons
])
def test_what_the_default_deny_lets_through(text: str) -> None:
    res = pg_builtins.Resolver(_cat({"f": "SELECT 1"}))
    assert res.reasons(text) == []


def test_the_lists_are_disjoint_and_counted() -> None:
    assert pg_builtins.count_allowed() == len(pg_builtins.PURE_NAMES) > 300
    assert not (pg_builtins.PURE_NAMES & set(pg_builtins.NAMED))
    assert not (pg_builtins.PURE_NAMES & set(pg_builtins.CONDITIONAL))
    for bad in ("pg_notify", "pg_sleep", "set_config", "setseed", "nextval", "setval", "pg_terminate_backend",
                "pg_cancel_backend", "dblink", "lo_import", "pg_advisory_lock", "query_to_xml", "txid_current"):
        assert bad not in pg_builtins.PURE_NAMES, bad


def test_a_reason_reaches_the_callers_to_any_depth() -> None:
    cat = _cat({"f_notify": "BEGIN PERFORM pg_notify('c', 'x'); RETURN 1; END", "f_mid": "SELECT f_notify(p)",
                "f_top": "SELECT f_mid(p)", "f_ok": "SELECT upper('x')"})
    cl = closure(cat.units, "postgres", pg_builtins.unit_reasons(cat))
    assert "pg_notify" in json.dumps(cl["f_top"]) and cl["f_ok"] == []
    why = pg_builtins.view_reasons("SELECT id, f_mid(id) FROM t", cat, cl)
    assert why and why[0].startswith("calls f_mid (")
    assert pg_builtins.view_reasons("SELECT nextval('s') AS n", cat, cl) == ["a sequence"]
    assert pg_builtins.view_reasons("SELECT upper(note) FROM t", cat, cl) == []


def test_the_reason_of_a_function_left_out_by_the_default_deny() -> None:
    r = functions.change_reason(["sends a notification (pg_notify), which acts outside the call"], [], True)
    assert r.startswith("not called on a PostgreSQL source (default deny): source: sends a notification")
    assert functions.change_reason(["INSERT"], ["INSERT"], True).startswith("changes data: ")
    assert functions.change_reason(["sends x"], [], False).startswith("changes data: ")  # other pairs: as before


def test_the_tools_own_session_settings_are_not_wrapped() -> None:
    assert _SESSION_STATEMENT.match("SET enable_hashjoin = off") and _SESSION_STATEMENT.match("RESET work_mem")
    assert not _SESSION_STATEMENT.match("SELECT * FROM t") and not _SESSION_STATEMENT.match("SETTINGS")


def test_a_refusal_is_reported_once() -> None:
    class Src:
        refusals = ["ReadOnlySqlTransaction: cannot execute INSERT in a read-only transaction"]
    src = Src()
    got = runner._refused(src)  # type: ignore[arg-type]
    assert got.startswith("writes data: the source refused a write in the call's read-only transaction") and \
        "cannot execute INSERT" in got
    assert runner._refused(src) == "" and runner._refused(object()) == ""  # type: ignore[arg-type]


# ---------------------------------------------------------------- pairing by argument types

class Eng:
    engine = "postgres"


def _fn(name: str, types: list[str], ret: str = "integer") -> Function:
    return Function("app", name, [Param("p%d" % i, t) for i, t in enumerate(types)], ret, "SELECT 1")


def test_functions_pair_by_argument_types_each_overload_alone() -> None:
    scat, tcat = Catalog(schemas=["app"]), Catalog(schemas=["app"])
    scat.functions = [_fn("f", ["integer"]), _fn("f", ["text"]), _fn("g", ["integer"]), _fn("h", ["integer"]),
                      _fn("t", [], "trigger")]
    tcat.functions = [_fn("f", ["integer"]), _fn("f", ["text"]), _fn("g", ["bigint"]), _fn("h", ["integer"]),
                      _fn("t", [], "trigger")]
    for c in (scat, tcat):
        c.units = {f.name: "SELECT 1" for f in c.functions}
    eligible, left, _ = functions.select(Eng(), Eng(), scat, tcat)  # type: ignore[arg-type]
    assert sorted(fp.name for fp in eligible) == ["f(integer)", "f(text)", "h"]
    assert left["g"].startswith("no function of the same argument types on the target (source (integer); target "
                                "(bigint))")
    assert left["t"].startswith("a trigger function")


# ---------------------------------------------------------------- the guard

class FakePgSource:
    """A read-only PostgreSQL source that runs nothing: a call may come back refused with SQLSTATE 2D000."""
    engine, read_only = "postgres", True

    def __init__(self) -> None:
        self.rolled_back = 0

    def effects_begin(self, timeout_s: int, write: bool = True) -> str:
        return "100"

    def effects_txid(self) -> str | None:
        return "100"

    def effects_rollback(self) -> None:
        self.rolled_back += 1

    def run(self, sql: str) -> Result:
        return Result()


def test_the_guard_stops_at_a_commit_postgresql_refused_on_the_source() -> None:
    eng = FakePgSource()
    cap = capture.Capturer(eng, "source", 10)  # type: ignore[arg-type]
    err = "InvalidTransactionTermination: invalid transaction termination CONTEXT: PL/pgSQL function p_commits"
    with pytest.raises(TransactionEscaped) as e:
        cap.run("procedure p_commits(1)", lambda: ("CALL p_commits(1)", {"kind": "error", "error": err}), [])
    assert "procedure p_commits(1) on the source tried to end the transaction" in str(e.value)
    assert eng.rolled_back == 1
    eng.read_only = False  # not a PostgreSQL source: the error is the call's result, as before
    got = cap.run("procedure p_commits(2)", lambda: ("CALL p_commits(2)", {"kind": "error", "error": err}), [])
    assert got.outcome["kind"] == "error"


# ---------------------------------------------------------------- the report's head

def test_the_head_names_an_upgrade_comparison() -> None:
    res = {"upgrade": {"source_major": 16, "target_major": 18}}
    t = report.upgrade_text(res)
    assert t.startswith("Upgrade comparison: PostgreSQL 16 (source) against PostgreSQL 18 (target)")
    assert "same engine" in t and report.upgrade_text({}) == ""


# ---------------------------------------------------------------- causes of changes between major versions

def test_upgrade_causes_apply_only_across_their_version() -> None:
    ids = lambda s, t: sorted(c["id"] for c in causes.upgrade_causes(s, t))  # noqa: E731
    of = {v: sorted(c["id"] for c in causes.load_upgrade() if c["versions"]["changed_in"] == v) for v in (17, 18)}
    assert len(of[17]) >= 12 and len(of[18]) >= 12
    assert "pg17-interval-ago-at-end-only" in of[17] and "pg18-restrict-violation-sqlstate" in of[18]
    assert ids(16, 18) == sorted(of[17] + of[18])
    assert ids(16, 17) == of[17]
    assert ids(17, 18) == of[18]
    assert ids(18, 18) == [] and ids(18, 16) == [] and ids(0, 18) == []
    for c in causes.load_upgrade():
        assert c["rule"] in causes.RULES and c["versions"]["release_note"].startswith("https://www.postgresql.org/")


def _name(rec: dict, ctx: dict, s: int = 16, t: int = 18, zone: str = "UTC") -> list[dict]:
    return causes.name_causes(rec, ctx, "postgres>postgres", causes.upgrade_causes(s, t, zone))


def test_the_interval_ago_cause() -> None:
    rec = {"kind": "function", "verdict": "ERROR_ONE_SIDE", "evidence": {"differing_calls": [], "one_sided_errors": [
        {"tid": "d4", "source": "I:0mon -93600000000us", "target": {
            "error": 'InvalidDatetimeFormat: invalid input syntax for type interval: "1 day ago 2 hours"'}}]}}
    got = _name(rec, {"source_text": "SELECT span::interval", "target_text": "SELECT span::interval"})
    assert [c["id"] for c in got] == ["pg17-interval-ago-at-end-only"]
    assert "source PostgreSQL 16, target 18: the behaviour changed in 17" in got[0]["matched_because"]
    assert _name(rec, {}, 17, 18) == []  # not across version 17
    rec["evidence"]["one_sided_errors"][0]["target"]["error"] = \
        'InvalidDatetimeFormat: invalid input syntax for type interval: "3 days ago"'
    assert _name(rec, {}) == []  # "ago" at the end reads alike


def test_the_zone_abbreviation_cause() -> None:
    rec = {"kind": "function", "verdict": "DIFFERENT", "evidence": {"differing_calls": [
        {"tid": "d0", "source": "TSZ:2024-06-01 15:30:00+05:30", "target": "TSZ:2024-06-01 12:00:00+05:30"}]}}
    sets = {"source_text": "PERFORM set_config('TimeZone', 'Asia/Kolkata', true); RETURN x::timestamptz;"}
    got = _name(rec, sets)
    assert [c["id"] for c in got] == ["pg18-zone-abbreviation-session-first"] and "3.5 h" in got[0]["matched_because"]
    plain = {"source_text": "RETURN x::timestamptz;"}
    assert _name(rec, plain) == []  # UTC and no zone set: not shown
    assert [c["id"] for c in _name(rec, plain, zone="Asia/Kolkata")] == ["pg18-zone-abbreviation-session-first"]
    rec["evidence"]["differing_calls"][0]["target"] = "TSZ:2024-06-01 12:00:07+05:30"
    assert _name(rec, sets) == []  # not a whole number of quarter hours


def test_the_restrict_sqlstate_cause() -> None:
    rec = {"kind": "function", "verdict": "DIFFERENT_EFFECTS", "compared_by": "effects", "evidence": {
        "differing_calls": [{"tid": "d1", "source": {"return": "23503"}, "target": {"return": "23001"}}],
        "one_sided_errors": []}}
    got = _name(rec, {})
    assert [c["id"] for c in got] == ["pg18-restrict-violation-sqlstate"]
    rec["evidence"]["differing_calls"][0]["target"] = {"return": "23505"}
    assert _name(rec, {}) == []
    err = {"kind": "procedure", "verdict": "DIFFERENT_EFFECTS", "compared_by": "effects", "evidence": {
        "differing_calls": [{"tid": "d2", "source": {"error": "ForeignKeyViolation: update or delete on table"},
                             "target": {"error": "RestrictViolation: ... violates RESTRICT setting of foreign key "
                                                 "constraint"}}]}}
    assert [c["id"] for c in _name(err, {})] == ["pg18-restrict-violation-sqlstate"]


def test_the_upgrade_causes_page_is_current() -> None:
    spec = importlib.util.spec_from_file_location("gen_causes_doc", os.path.join(ROOT, "scripts",
                                                                                   "gen_causes_doc.py"))
    gen = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(gen)  # type: ignore[union-attr]
    with open(gen.UP_SRC, encoding="utf-8") as f:
        text = gen.render_upgrade(json.load(f))
    with open(gen.UP_OUT, encoding="utf-8") as f:
        assert f.read() == text, "run scripts/gen_causes_doc.py"


# ---------------------------------------------------------------- fix round: the causes of the whole release notes

UPGRADE = causes.load_upgrade()
NOTES_URL = {17: "https://www.postgresql.org/docs/release/17.0/", 18: "https://www.postgresql.org/docs/release/18.0/"}


def _is_error(side: object) -> bool:
    return isinstance(side, dict) and "error" in side


def _function_rec(ex: dict) -> dict:
    """A function compared by its values, from a cause's example: an error on one side, or two differing values."""
    call = {"tid": "t1", "values": ex.get("values", ["x"]), "source": ex["source"], "target": ex["target"],
            "source_sql": "SELECT app.f('x')", "target_sql": "SELECT app.f('x')"}
    one = _is_error(ex["source"]) != _is_error(ex["target"])
    return {"kind": "function", "verdict": "ERROR ON ONE SIDE" if one else "DIFFERENT",
            "evidence": {"differing_calls": [] if one else [call], "one_sided_errors": [call] if one else []}}


def _effects_rec(ex: dict, kind: str) -> dict:
    """The same example as a routine compared by its effects (or a trigger's statement): the sides as the calls'
    summaries, a differing value as a difference of the returned value."""
    def side(v: object) -> object:
        return v if _is_error(v) else {"return": v, "digest": "d"}
    call = {"tid": "t1", "values": ex.get("values", ["x"]), "source": side(ex["source"]),
            "target": side(ex["target"]), "outcome": "differs"}
    one = _is_error(ex["source"]) != _is_error(ex["target"])
    if not one and not _is_error(ex["source"]):
        call["differences"] = [{"what": "the returned value", "name": "return", "source": ex["source"],
                                "target": ex["target"]}]
    rec = {"kind": kind, "verdict": "ERROR ON ONE SIDE" if one else "DIFFERENT EFFECTS", "evidence": {
        "differing_calls": [] if one else [call], "one_sided_errors": [call] if one else []}}
    if kind != "trigger":
        rec["compared_by"] = "effects"
    return rec


def _view_rec(ex: dict) -> dict:
    """The same example as a view: an error of its read on one side (or both), or a differing column."""
    if _is_error(ex["source"]) or _is_error(ex["target"]):
        return {"kind": "view", "verdict": "ERROR ON ONE SIDE",
                "errors": {"source": ex["source"]["error"] if _is_error(ex["source"]) else None,
                           "target": ex["target"]["error"] if _is_error(ex["target"]) else None}}
    return {"kind": "view", "verdict": "DIFFERENT", "evidence": {
        "columns": [["c", "text"]], "differing_columns": ["c"],
        "pairs": [{"source": [ex["source"]], "target": [ex["target"]]}]}}


def _versions(c: dict) -> list[tuple[int, int]]:
    return [(16, 17), (16, 18)] if c["versions"]["changed_in"] == 17 else [(17, 18), (16, 18)]


def _ids(rec: dict, text: str, s: int, t: int) -> list[str]:
    return [x["id"] for x in causes.name_causes(rec, {"source_text": text, "target_text": text},
                                                "postgres>postgres", causes.upgrade_causes(s, t))]


def test_the_upgrade_causes_cite_the_release_notes() -> None:
    assert len(UPGRADE) >= 25
    assert {c["versions"]["changed_in"] for c in UPGRADE} == {17, 18}
    for c in UPGRADE:
        v = c["versions"]
        assert v["release_note"] == NOTES_URL[v["changed_in"]], c["id"]
        assert re.match(r"^E\.(13|7)\.\d(\.\d+)*\. ", v["section"]), (c["id"], v["section"])
        assert v["item"] and not v["item"].endswith((" ", ".")) and "§" not in v["item"], c["id"]
        assert c["reproduced"] and c["rule"] in causes.RULES and c["rule"] in causes.EVERY_KIND, c["id"]
        assert c["example"]["text"], c["id"]


@pytest.mark.parametrize("cause", UPGRADE, ids=[c["id"] for c in UPGRADE])
def test_each_upgrade_cause_names_its_shape_and_no_other(cause: dict) -> None:
    ex = cause["example"]
    for s, t in _versions(cause):
        assert _ids(_function_rec(ex), ex["text"], s, t) == [cause["id"]], (s, t)
    # outside its versions it is never named
    other = (17, 18) if cause["versions"]["changed_in"] == 17 else (16, 17)
    assert cause["id"] not in _ids(_function_rec(ex), ex["text"], *other)
    # a near shape: the sides exchanged (or the cause's own near example) names nothing of it
    near = ex.get("near") or dict(ex, source=ex["target"], target=ex["source"])
    assert cause["id"] not in _ids(_function_rec(near), near["text"], 16, 18)


@pytest.mark.parametrize("cause", UPGRADE, ids=[c["id"] for c in UPGRADE])
def test_each_upgrade_cause_attaches_to_every_kind_of_entry(cause: dict) -> None:
    ex = cause["example"]
    for kind in ("procedure", "function", "trigger"):
        assert cause["id"] in _ids(_effects_rec(ex, kind), ex["text"], 16, 18), kind
    if cause["rule"] != "pg_unicode16":  # a view's values hold no argument: its own test below
        assert cause["id"] in _ids(_view_rec(ex), ex["text"], 16, 18)


def test_the_unicode_cause_on_a_view_reads_its_values() -> None:
    rec = _view_rec({"source": "x\U00010d70", "target": "X\U00010d50"})
    assert _ids(rec, "SELECT upper(name COLLATE pg_c_utf8) FROM t", 17, 18) == ["pg18-unicode-16"]
    rec = _view_rec({"source": "xé", "target": "XÉ"})
    assert _ids(rec, "SELECT upper(name COLLATE pg_c_utf8) FROM t", 17, 18) == []
    assert causes.unicode16_char("ab\U000105c9") == "\U000105c9" and causes.unicode16_char("é一") == ""


def test_the_zone_cause_reads_a_functions_own_time_zone() -> None:
    f = Function("app", "f_zone", [Param("p", "integer")], "timestamptz", "SELECT zone_text::timestamptz FROM t")
    f.config = ["TimeZone=Asia/Kolkata"]
    rec = {"kind": "function", "verdict": "DIFFERENT", "evidence": {"differing_calls": [
        {"tid": "d0", "source": "TSZ:2024-06-01 10:00:00+00", "target": "TSZ:2024-06-01 06:30:00+00"}]}}
    text = runner._with_config(f.source, f)
    assert text.endswith("\nSET TimeZone=Asia/Kolkata")
    assert [c["id"] for c in _name(rec, {"source_text": text, "target_text": text})] == \
        ["pg18-zone-abbreviation-session-first"]
    assert _name(rec, {"source_text": f.source, "target_text": f.source}) == []  # UTC, no zone of its own
    eff = _effects_rec({"source": "TSZ:2024-06-01 10:00:00+00", "target": "TSZ:2024-06-01 06:30:00+00"}, "procedure")
    assert [c["id"] for c in _name(eff, {"source_text": text})] == ["pg18-zone-abbreviation-session-first"]


def test_the_restrict_cause_when_the_routine_catches_foreign_key_violation() -> None:
    target = {"error": 'RestrictViolation: update or delete on table "parent" violates RESTRICT setting of foreign '
                       'key constraint "child_parent_id_fkey" on table "child"'}
    rec = {"kind": "function", "verdict": "ERROR ON ONE SIDE", "compared_by": "effects", "evidence": {
        "differing_calls": [], "one_sided_errors": [{"tid": "t1", "source": {"return": "in use"}, "target": target}]}}
    caught = "BEGIN DELETE FROM parent WHERE id = p; RETURN 'removed'; EXCEPTION WHEN foreign_key_violation THEN " \
             "RETURN 'in use'; END"
    got = _name(rec, {"source_text": caught, "target_text": caught})
    assert [c["id"] for c in got] == ["pg18-restrict-violation-sqlstate"]
    assert "catch foreign_key_violation" in got[0]["matched_because"]
    plain = "BEGIN DELETE FROM parent WHERE id = p; RETURN 'removed'; END"
    assert _name(rec, {"source_text": plain, "target_text": plain}) == []  # nothing caught: not told apart
    assert _name(rec, {"source_text": caught}, 16, 17) == []


def test_a_cause_carries_its_release_note_into_the_report() -> None:
    ex = next(c for c in UPGRADE if c["id"] == "pg17-to-bin-to-oct")["example"]
    got = _name(_function_rec(ex), {"source_text": ex["text"], "target_text": ex["text"]})
    rn = got[0]["release_note"]
    assert rn == {"changed_in": 17, "url": NOTES_URL[17], "section": "E.13.3.5. Functions",
                  "item": "Add functions to convert integers to binary and octal strings"}
    # the report prints it under the cause (tests/test_upgrade_live.py reads it in report.md)


# ---------------------------------------------------------------- fix round: SQLSTATEs, timeouts, views, values

class _Eng:
    def __init__(self, engine: str) -> None:
        self.engine = engine
        self.applied = 0

    def apply_statement_timeout(self) -> None:
        self.applied += 1


def test_the_sqlstate_of_an_error_and_when_two_differ() -> None:
    assert functions.sqlstate_of("UndefinedFunction: function to_bin(integer) does not exist") == "42883"
    assert functions.sqlstate_of("InternalError_: invalid XPath expression") == "XX000"
    assert functions.sqlstate_of("InvalidArgumentForXquery: invalid XPath expression") == "10608"
    assert functions.sqlstate_of("time limit (30 s)") == "" and functions.sqlstate_of("") == ""
    pg = _Eng("postgres")
    a, b = "InternalError_: invalid XPath expression", "InvalidArgumentForXquery: invalid XPath expression"
    assert functions.sqlstates_differ(pg, pg, a, b) == "SQLSTATE XX000 on the source, 10608 on the target"
    assert functions.sqlstates_differ(pg, pg, a, "InternalError_: another message") == ""  # the text is not compared
    assert functions.sqlstates_differ(_Eng("oracle"), pg, a, b) == ""  # only with the same engine on both sides
    assert functions.sqlstates_differ(None, pg, a, b) == ""


def test_the_statement_timeout_reaches_every_postgresql_side() -> None:
    class Other:  # an Oracle, SQL Server or Db2 adapter: no session limit to set after connecting
        def __init__(self, engine: str) -> None:
            self.engine = engine
    for src in (Other("oracle"), Other("mssql"), Other("db2"), _Eng("postgres")):
        tgt = _Eng("postgres")
        runner.apply_statement_timeouts(src, tgt)  # type: ignore[arg-type]
        assert tgt.applied == 1, src.engine
    from sqlverify.engines.postgres import PostgresEngine
    eng = PostgresEngine.__new__(PostgresEngine)
    sent: list[str] = []
    eng.run = lambda sql: sent.append(sql) or Result()  # type: ignore[method-assign]
    eng.statement_timeout_s = 7
    runner.apply_statement_timeouts(Other("oracle"), eng)  # type: ignore[arg-type]
    assert sent == ["SET statement_timeout = '7s'"]


def test_a_write_through_an_updatable_view_lands_in_its_table() -> None:
    from sqlverify import effects
    from sqlverify.engines.base import Table, Trigger, View
    cat = Catalog(schemas=["app"])
    cat.tables[("app", "items")] = Table("app", "items")
    cat.views[("app", "v_items")] = View("app", "v_items", "SELECT id, amount FROM app.items")
    cat.views[("app", "v_join")] = View("app", "v_join", "SELECT i.id FROM app.items i JOIN app.other o USING (id)")
    cat.views[("app", "v_top")] = View("app", "v_top", "SELECT id, amount FROM app.v_items")
    cat.updatable_views = {("app", "v_items"): ("app", "items"), ("app", "v_top"): ("app", "v_items")}
    eng = _Eng("postgres")
    r = effects.Reacher(eng, cat)  # type: ignore[arg-type]
    for view in ("v_items", "v_top"):  # a view of a view resolves too
        info = r.read("BEGIN UPDATE app.%s SET amount = p WHERE id = 1; END" % view, "app")
        assert info["tables"] == [("app", "items")] and not info["unknown"], view
        assert "an automatically updatable view of the table app.items" in info["via_views"][0]
    info = r.read("BEGIN UPDATE app.v_join SET id = 2; END", "app")  # not resolved: left out as before
    assert not info["tables"] and "has no INSTEAD OF trigger" in info["unknown"][0]
    cat.triggers.append(Trigger("app", "t_io", ("app", "v_items"), "INSTEAD OF", "UPDATE", "ROW", True,
                                "BEGIN RETURN NEW; END", "t_io"))
    r = effects.Reacher(eng, cat)  # type: ignore[arg-type]
    info = r.read("BEGIN UPDATE app.v_top SET amount = 1; END", "app")  # an INSTEAD OF trigger on the way
    assert not info["tables"] and info["unknown"]
    ora = effects.Reacher(_Eng("oracle"), cat)  # type: ignore[arg-type]
    assert ora.base_of_view(("app", "v_items")) is None  # PostgreSQL only


def test_the_unusual_values_and_when_a_parameter_gets_them() -> None:
    from sqlverify import unusual
    assert unusual.MAX_UNUSUAL == 12
    assert unusual.values_for("p_span", "interval", "other", "postgres", ["SELECT extract(quarter FROM p_span)"]) == \
        unusual.INTERVALS
    assert all(v.startswith("-") or " -" in v for v, _ in unusual.INTERVALS)
    assert unusual.values_for("p_span", "INTERVAL DAY TO SECOND", "other", "oracle", ["x"]) == []
    fmt = ["BEGIN RETURN to_number(p_txt, p_fmt); END"]
    assert unusual.values_for("p_fmt", "text", "text", "postgres", fmt) == unusual.FORMATS
    assert unusual.values_for("p_txt", "text", "text", "postgres", fmt) == []  # the value, not the format
    assert ("RN", "roman numerals (RN)") in unusual.FORMATS
    assert unusual.values_for("P_FMT", "VARCHAR2", "text", "oracle", ["RETURN TO_CHAR(SYSDATE, P_FMT);"]) == \
        unusual.FORMATS
    norm = ["SELECT length(normalize(p_txt, NFKD))"]
    assert unusual.values_for("p_txt", "text", "text", "postgres", norm) == unusual.UNICODE_TEXTS
    assert unusual.values_for("p_txt", "text", "text", "postgres", ["SELECT p_txt ~ '[[:alpha:]]'"]) == \
        unusual.UNICODE_TEXTS
    assert unusual.values_for("p_txt", "text", "text", "postgres", ["SELECT length(p_txt)"]) == []
    assert all(causes.unicode16_char(v) or "2EBF0" in label for v, label in unusual.UNICODE_TEXTS)
    # a source of its own, after the others: not among the derived sources, whose bounds and order are unchanged
    assert functions.SOURCE_UNUSUAL not in functions.DERIVED_SOURCES and functions.MAX_DERIVED == 60
    assert functions.TURNS[-1] == functions.ORIGIN_UNUSUAL and functions.ORIGINS[0] == functions.ORIGIN_LENGTH


def test_the_source_reads_at_connecting_are_marked_read_only() -> None:
    from sqlverify.endpoint import parse
    ep = parse("postgresql://u@h:5432/d", "NO_SUCH_ENV")
    assert ep.read_only_source is False
    src = open(os.path.join(ROOT, "src", "sqlverify", "engines", "postgres.py"), encoding="utf-8").read()
    assert "read = self._read_only\n" in src
    run_src = open(os.path.join(ROOT, "src", "sqlverify", "runner.py"), encoding="utf-8").read()
    assert "src_ep.read_only_source = True" in run_src


# ---------------------------------------------------------------- audit of the causes: rules narrowed, none ambiguous

def _value_rec(s: object, t: object) -> dict:
    return {"kind": "function", "verdict": "DIFFERENT", "evidence": {"differing_calls": [
        {"tid": "t1", "source": s, "target": t}]}}


def test_every_cause_example_names_only_its_cause_at_every_version_pair() -> None:
    for c in UPGRADE:
        ex = c["example"]
        for s, t in ((16, 17), (17, 18), (16, 18)):
            got = _ids(_function_rec(ex), ex["text"], s, t)
            assert got == ([c["id"]] if s < c["versions"]["changed_in"] <= t else []), (c["id"], s, t, got)


def test_the_wal_file_cause_needs_one_file_apart_and_no_current_position() -> None:
    text = "BEGIN RETURN pg_walfile_name(p); END"
    one = _value_rec("000000010000000000000001", "000000010000000000000002")
    assert [c["id"] for c in _name(one, {"source_text": text}, 16, 17)] == ["pg17-walfile-name-boundary"]
    far = _value_rec("000000010000000000000001", "00000001000000000000000A")
    assert _name(far, {"source_text": text}, 16, 17) == []
    now = "SELECT pg_walfile_name(pg_current_wal_lsn())"
    assert _name(one, {"source_text": now}, 16, 17) == []


def test_the_memory_context_level_cause_needs_the_level_column() -> None:
    rec = _value_rec(0, 1)
    assert [c["id"] for c in _name(rec, {"source_text": "SELECT level FROM pg_backend_memory_contexts"}, 17, 18)] \
        == ["pg18-memory-contexts-level"]
    assert _name(rec, {"source_text": "SELECT count(*) FROM pg_backend_memory_contexts"}, 17, 18) == []


def test_the_not_null_constraint_cause_needs_a_count() -> None:
    rec = _value_rec(2, 3)
    assert [c["id"] for c in _name(rec, {"source_text": "SELECT count(*) FROM pg_constraint"}, 17, 18)] == \
        ["pg18-not-null-in-pg-constraint"]
    assert _name(rec, {"source_text": "SELECT max(oid) FROM pg_constraint"}, 17, 18) == []


def test_the_grouping_sets_cause_needs_a_null_and_no_other_changed_value() -> None:
    text = "SELECT a, b FROM t GROUP BY ROLLUP (a, b)"
    rows = _value_rec([[1, 1]], [[1, 1], [1, None]])
    assert [c["id"] for c in _name(rows, {"source_text": text}, 17, 18)] == ["pg18-grouping-sets-results"]
    plain = _value_rec([[1, 1]], [[1, 2]])
    assert _name(plain, {"source_text": text}, 17, 18) == []
    view = {"kind": "view", "verdict": "DIFFERENT", "evidence": {
        "columns": [["a", "int"], ["q", "numeric"]], "differing_columns": ["q"],
        "pairs": [{"source": [1, {"dec": "1"}], "target": [1, {"dec": "-1"}]}]}}
    assert "pg18-grouping-sets-results" not in [c["id"] for c in _name(view, {"source_text": text}, 17, 18)]


def test_two_causes_on_the_same_evidence_are_neither_named() -> None:
    rec = _value_rec(None, "worker")
    one = "BEGIN RETURN current_setting('io_method', true); END"
    assert [c["id"] for c in _name(rec, {"source_text": one}, 17, 18)] == ["pg18-aio-settings"]
    two = "BEGIN RETURN coalesce(current_setting('io_method', true), current_setting('vacuum_truncate', true)); END"
    assert _name(rec, {"source_text": two}, 17, 18) == []  # which setting gave 'worker' cannot be told


def test_a_time_limit_or_a_lost_connection_is_no_sqlstate_difference() -> None:
    pg = _Eng("postgres")
    canceled = "QueryCanceled: canceling statement due to statement timeout"
    assert functions.sqlstate_of(canceled) == "57014"
    assert functions.sqlstates_differ(pg, pg, canceled, "InternalError_: invalid XPath expression") == ""
    assert functions.sqlstates_differ(pg, pg, "OperationalError: x", "InternalError_: y") == ""  # no SQLSTATE


# ---------------------------------------------------------------- second fix round

class _Col:  # a psycopg result column, as the engine reads it
    def __init__(self, oid: int, display: str):
        self.type_code, self.type_display = oid, display


class _Types:
    def __init__(self, known: set):
        self.known = known

    def get(self, oid: int):  # noqa: ANN201
        return "known" if oid in self.known else None


class _Conn:
    def __init__(self, rows: dict):
        self.rows, self.asked = rows, []
        self.adapters = type("A", (), {"types": _Types({23, 25})})()

    def transaction(self):  # noqa: ANN201
        import contextlib
        return contextlib.nullcontext()

    def execute(self, sql: str):  # noqa: ANN201
        oid = int(re.search(r"t\.oid = (\d+)", sql).group(1))
        self.asked.append(oid)
        row = self.rows.get(oid)
        return type("C", (), {"fetchone": lambda self_: row})()


def test_a_type_of_the_database_is_named_never_by_its_identifier() -> None:
    from sqlverify.engines.postgres import PostgresEngine
    eng = PostgresEngine.__new__(PostgresEngine)
    eng.conn = _Conn({18540: ("upg.rating", "e", ["low", "it's", "high"]), 18600: ("upg.addr", "c", []),
                      18601: ("upg.rating[]", "e", ["low", "it's", "high"]), 18602: ("public.citext", "b", [])})
    assert eng._type_of(_Col(23, "integer")) == "integer"  # a type psycopg knows: its own name
    assert eng._type_of(_Col(18540, "18540")) == "upg.rating (enum: 'low', 'it''s', 'high')"
    assert eng._type_of(_Col(18540, "18540")) == "upg.rating (enum: 'low', 'it''s', 'high')"
    assert eng.conn.asked == [18540]  # read once per type
    assert eng._type_of(_Col(18600, "18600")) == "upg.addr"
    assert eng._type_of(_Col(18601, "18601")) == "upg.rating[] (enum: 'low', 'it''s', 'high')"
    assert eng._type_of(_Col(18602, "18602")) == "public.citext"
    assert eng._type_of(_Col(99999, "99999")) == "a type whose name could not be read"


def test_equal_types_of_the_database_compare_and_enum_labels_are_a_difference() -> None:
    from sqlverify import compare, views
    a = "upg.rating (enum: 'low', 'mid', 'high')"
    b = "upg.rating (enum: 'low', 'high', 'mid')"  # the same labels in another order: another type
    assert compare.type_family(a) == compare.type_family(a.replace("upg.rating", "UPG.RATING"))
    assert compare.type_family(a) != compare.type_family(b)
    assert compare.type_family("upg.addr") == "other:upg.addr" != compare.type_family("upg.other")
    assert compare.type_family("public.citext") == "other:public.citext"  # never mistaken for a text by its name
    assert compare.type_family("pg_catalog.int4") == "exact"
    same = compare.compare_results([("r", a), ("x", "upg.addr")], [["low", "(a,1)"]],
                                   [("r", a), ("x", "upg.addr")], [["low", "(a,1)"]])
    assert same.shape_equal and same.values_equal
    other = compare.compare_results([("r", a)], [["low"]], [("r", b)], [["low"]])
    assert not other.shape_equal
    detail = views._ways(other)[0]["detail"]
    assert detail == "enum types whose labels differ: r (the enum type upg.rating has other labels: source 'low', " \
                     "'mid', 'high'; target 'low', 'high', 'mid')"
    assert not re.search(r"\d{4,}", detail)
    assert compare.not_comparable_text("q", "integer", "text") == "q (integer / text)"
    assert not compare.enum_labels_differ(a, a) and not compare.enum_labels_differ("upg.addr", "upg.addr")


@pytest.mark.parametrize("text, found", [
    ("SELECT name OPERATOR(pg_catalog.||) '#' FROM t", []),
    ("SELECT pg_catalog.upper(name)::pg_catalog.text FROM t", []),
    ("SELECT 1::information_schema.cardinal_number", []),
    ("SELECT count(*) FROM pg_catalog.pg_attribute a JOIN pg_class c ON c.oid = a.attrelid",
     ["pg_attribute", "pg_class"]),
    ('SELECT count(*) FROM "information_schema"."tables"', ["information_schema.tables"]),
    ("SELECT pg_get_viewdef(p::regclass)", ["pg_get_viewdef"]),
])
def test_a_name_qualified_with_pg_catalog_reads_no_catalog(text: str, found: list) -> None:
    from sqlverify.sources import catalogs_named
    assert catalogs_named(text, "postgres") == found


def test_a_function_that_reads_the_catalog_in_upgrade_mode() -> None:
    scat, tcat = Catalog(schemas=["app"]), Catalog(schemas=["app"])
    texts = {"f_label": "SELECT name OPERATOR(pg_catalog.||) '#' FROM app.items WHERE id = p0",
             "f_cols": "SELECT count(*) FROM pg_catalog.pg_attribute WHERE attrelid = p0"}
    for c in (scat, tcat):
        c.functions = [Function("app", n, [Param("p0", "integer")], "integer", t) for n, t in texts.items()]
        c.units = dict(texts)
    eligible, left, _ = functions.select(Eng(), Eng(), scat, tcat)  # type: ignore[arg-type]
    assert [fp.name for fp in eligible] == ["f_label"]
    assert left["f_cols"] == functions.UPGRADE_CATALOG + "source: pg_attribute; target: pg_attribute"
    assert functions.catalog_reason("source: X", False).startswith("not comparable: reads the engine's own catalog")


def test_every_aggregate_and_window_function_is_accounted_for() -> None:
    scat, tcat = Catalog(schemas=["app"]), Catalog(schemas=["app"])

    def routine(name: str, kind: str, types: list[str]) -> Function:
        return Function("app", name, [Param("p%d" % i, t) for i, t in enumerate(types)], "text", "", "sql", True,
                        False, "", kind)
    scat.functions = [routine("group_concat", "aggregate", ["text"]), routine("group_concat", "aggregate",
                                                                              ["text", "text"]),
                      routine("rank_of", "window", []), routine("only_here", "aggregate", ["integer"]),
                      routine("twice", "function", ["integer"]), routine("twice", "aggregate", ["text"])]
    tcat.functions = [f for f in scat.functions if f.name != "only_here"]
    for c in (scat, tcat):
        c.units = {f.name: "SELECT 1" for f in c.functions}
    eligible, left, _ = functions.select(Eng(), Eng(), scat, tcat)  # type: ignore[arg-type]
    assert [fp.name for fp in eligible] == ["twice"]
    agg, win = functions.AGGREGATE_REASON["aggregate"], functions.AGGREGATE_REASON["window"]
    assert left["group_concat(text)"] == left["group_concat(text, text)"] == agg
    assert left["rank_of"] == win and left["twice(text)"] == agg
    assert left["only_here"] == agg + "; not on the target"
    assert "group_concat" not in left and "twice" not in left


def _pg_routines() -> tuple[Catalog, Catalog]:
    from sqlverify.engines.base import Table
    texts = {  # name -> (returns, set-returning, OUT or TABLE columns, text)
        "f_void": ("void", False, [], "BEGIN INSERT INTO app.log(msg) VALUES (p0); END"),
        "f_setof": ("log", True, [], "BEGIN RETURN QUERY INSERT INTO app.log(msg) VALUES (p0) RETURNING *; END"),
        "f_table": ("record", True, [("log_msg", "TABLE")],
                    "BEGIN RETURN QUERY INSERT INTO app.log(msg) VALUES (p0) RETURNING msg; END"),
        "f_out": ("record", False, [("o_n", "OUT")], "BEGIN INSERT INTO app.log(msg) VALUES (p0); o_n := 1; END"),
        "f_dyn": ("void", False, [], "BEGIN EXECUTE 'INSERT INTO app.log(msg) VALUES ($1)' USING p0; END"),
        "f_note": ("void", False, [], "BEGIN PERFORM pg_notify('c', p0); END"),
        "f_rows": ("text", True, [], "BEGIN RETURN QUERY SELECT msg FROM app.log WHERE msg = p0; END"),
    }
    cats = []
    for _ in range(2):
        c = Catalog(schemas=["app"])
        t = Table("app", "log")
        t.columns = []
        c.tables[("app", "log")] = t
        for name, (ret, setof, outs, text) in texts.items():
            f = Function("app", name, [Param("p0", "text", "IN", "pg_catalog.text")], ret, text, "plpgsql", True,
                         setof, "", "function")
            f.all_params = [Param("p0", "text", "IN")] + [Param(n, "text", m) for n, m in outs]  # type: ignore
            f.modes = ["i"] + [{"OUT": "o", "TABLE": "t"}[m] for _, m in outs] if outs else []  # type: ignore
            c.functions.append(f)
            c.units[name] = text
        c.outside_routines = {"pg_notify": [("pg_catalog", "")]}  # type: ignore[attr-defined]
        c.foreign_tables = {}  # type: ignore[attr-defined]
        cats.append(c)
    return cats[0], cats[1]


@pytest.mark.parametrize("door", [False, True])
def test_functions_that_change_data_are_not_left_out_for_what_they_return(door: bool) -> None:
    from types import SimpleNamespace
    from sqlverify import effects
    scat, tcat = _pg_routines()
    src = SimpleNamespace(engine="postgres", supports_effects=True, read_only=True)
    tgt = SimpleNamespace(engine="postgres", supports_effects=True)
    out: dict = {}
    eligible, left, _ = functions.select(src, tgt, scat, tcat, None, None, out)  # type: ignore[arg-type]
    assert left["f_void"].startswith("does not return a single value")  # phase 1, before phase 3 reads it
    sel = SimpleNamespace(paired=[], claimed=set(), reach=None)
    plan = effects.select(src, tgt, scat, tcat, tcat, left, out["pairing"], sel, door, {}, None)  # type: ignore
    lo = {x["name"]: x["reason"] for x in plan.left_out}
    modes = {rp.name: rp.mode for rp in plan.pairs}
    changers = ("f_void", "f_setof", "f_table", "f_out")
    if door:
        assert {n: modes.get(n) for n in changers} == {n: effects.EFFECTS for n in changers}, (modes, lo)
        outputs = {rp.name: rp.outputs for rp in plan.pairs}
        assert outputs["f_setof"] == outputs["f_table"] == [("return", "return", "return")]
        assert ("o_n", "o_n", "o_n") in outputs["f_out"]
        assert lo["f_dyn"] == "dynamic SQL: source: dynamic SQL; target: dynamic SQL"
        assert lo["f_note"].startswith("not called on a PostgreSQL source (default deny): source: sends a "
                                       "notification (pg_notify)")
    else:
        assert not modes.get("f_void") and not modes.get("f_setof")
        for n in changers:
            assert lo[n] == "changes data: source: INSERT; target: INSERT; compared by its effects only with " \
                            "--compare-effects, --source-is-a-copy and --target-is-a-copy, which were not all given", (n, lo.get(n))
        # without the door the reason that governs too, not the shape of what they return (last fix round, point 4)
        assert lo["f_dyn"] == "dynamic SQL: source: dynamic SQL; target: dynamic SQL"
        assert lo["f_note"].startswith("not called on a PostgreSQL source (default deny): source: sends a "
                                       "notification (pg_notify)")
    assert modes["f_rows"] == effects.ROWS  # a set-returning function that changes no data: by its rows, as before
    assert not [r for r in lo.values() if r.startswith("does not return a single value")]


def test_the_rows_of_a_function_compared_by_its_effects_are_bounded_and_returned() -> None:
    from sqlverify.engines.base import MAX_CALL_ROWS
    from sqlverify.engines.postgres import PostgresEngine
    eng = PostgresEngine.__new__(PostgresEngine)
    asked: list = []
    eng.effects_exec = lambda sql, max_rows=None: (asked.append(max_rows),  # type: ignore[method-assign]
                                                   Result([("id", "integer")], [[1], [2]]))[1]
    fn = Function("app", "f_setof", [Param("p0", "text", "IN", "pg_catalog.text")], "log", "", "plpgsql", True, True,
                  "", "function")
    sql, got = eng.call_effects(fn, fn.params, ["a"])
    assert sql == 'SELECT * FROM "app"."f_setof"(CAST(\'a\' AS pg_catalog.text))' and asked == [MAX_CALL_ROWS]
    rows = {"columns": [("id", "integer")], "rows": [[1], [2]]}
    assert got == {"kind": "value", "outputs": {"rows": rows, "return": rows}}
    many = eng._outputs(fn, fn.params, Result([("id", "integer")], [], too_many=MAX_CALL_ROWS))
    assert many["return"]["too_many"] == many["rows"]["too_many"] == MAX_CALL_ROWS
    one = Function("app", "f_one", [], "integer", "", "plpgsql", True, False, "", "function")
    eng.call_effects(one, [], [])
    assert asked[-1] is None  # one value: as before


# ---------------------------------------------------------------- without the door nothing that may write is called

SHAPES = {  # what a function returns -> (returns, set-returning, OUT or TABLE columns)
    "one value": ("integer", False, []),
    "void": ("void", False, []),
    "SETOF bigint": ("bigint", True, []),
    "SETOF a composite": ("log", True, []),
    "TABLE": ("record", True, [("c", "TABLE")]),
    "OUT parameters": ("record", False, [("o_n", "OUT")]),
}
WRITERS = {  # what its text does -> (the text, whether the door compares it by its effects)
    "changes data": ("BEGIN INSERT INTO app.log(msg) VALUES (p0); END", True),
    "dynamic SQL": ("BEGIN RETURN QUERY EXECUTE format($q$ INSERT INTO app.%I (msg) VALUES ($1) RETURNING id $q$, "
                    "'log') USING p0; END", False),
    "DDL by dynamic SQL": ("BEGIN EXECUTE format('DROP TABLE IF EXISTS app.%I', p0); END", False),
    "calls one that runs DDL by dynamic SQL": ("BEGIN PERFORM app.w_drop(p0); END", False),
    "calls an overload that runs dynamic SQL": ("BEGIN RETURN QUERY SELECT * FROM app.f(p0, 1); END", False),
    "default deny": ("BEGIN PERFORM pg_notify('c', p0); END", False),
}
READER = "BEGIN RETURN QUERY SELECT msg FROM app.log WHERE msg = p0; END"
DYN_OVERLOAD = "BEGIN RETURN QUERY EXECUTE format('INSERT INTO app.%I (msg) VALUES ($1) RETURNING id', 'log') " \
               "USING p0; END"


def _one_function(shape: str, text: str) -> tuple[Catalog, Catalog]:
    """Both sides: the table app.log, the helper w_drop (DDL by dynamic SQL), and the function f of the given shape
    and text; when the text calls an overload, f(text, integer) too, whose text runs dynamic SQL. A PostgreSQL unit
    holds every routine of its name (`PostgresEngine.catalog`)."""
    from sqlverify.engines.base import Table
    ret, setof, outs = SHAPES[shape]
    cats = []
    for _ in range(2):
        c = Catalog(schemas=["app"])
        t = Table("app", "log")
        t.columns = []
        c.tables[("app", "log")] = t
        routines = [("w_drop", "void", False, [], [], "BEGIN EXECUTE format('DROP TABLE IF EXISTS app.%I', p0); "
                     "END"), ("f", ret, setof, outs, [], text)]
        if "app.f(" in text:
            routines.append(("f", ret, setof, outs, [Param("p1", "integer", "IN", "pg_catalog.int4")], DYN_OVERLOAD))
        for name, r, s, o, more, body in routines:
            f = Function("app", name, [Param("p0", "text", "IN", "pg_catalog.text")] + more, r, body, "plpgsql",
                         True, s, "", "function")
            f.all_params = list(f.params) + [Param(n, "text", m) for n, m in o]  # type: ignore[attr-defined]
            f.modes = ["i"] * len(f.params) + [{"OUT": "o", "TABLE": "t"}[m] for _, m in o]  # type: ignore
            c.functions.append(f)
            c.units[name] = c.units.get(name, "") + "\n" + body
        c.outside_routines = {"pg_notify": [("pg_catalog", "")], "format": [("pg_catalog", "")]}  # type: ignore
        c.foreign_tables = {}  # type: ignore[attr-defined]
        cats.append(c)
    return cats[0], cats[1]


def _selected(shape: str, text: str, door: bool) -> tuple[set, dict, dict]:
    """(the names phase 1 or phase 3 would call, their modes, every reason of being left out by name) for the
    function f of an upgrade run."""
    from types import SimpleNamespace
    from sqlverify import effects
    scat, tcat = _one_function(shape, text)
    src = SimpleNamespace(engine="postgres", supports_effects=True, read_only=True)
    tgt = SimpleNamespace(engine="postgres", supports_effects=True, read_only=not door, read_only_target=not door)
    out: dict = {}
    eligible, left, _ = functions.select(src, tgt, scat, tcat, None, None, out)  # type: ignore[arg-type]
    sel = SimpleNamespace(paired=[], claimed=set(), reach=None)
    plan = effects.select(src, tgt, scat, tcat, tcat, left, out["pairing"], sel, door, {}, None)  # type: ignore
    left = dict(left, **{x["name"]: x["reason"] for x in plan.left_out})
    modes = {fp.name: "phase 1" for fp in eligible}
    modes.update({rp.name: rp.mode for rp in plan.pairs})
    return set(modes), modes, left


@pytest.mark.parametrize("shape", sorted(SHAPES))
@pytest.mark.parametrize("does", sorted(WRITERS))
def test_without_the_door_a_function_that_may_write_is_called_on_neither_side(shape: str, does: str) -> None:
    text, by_effects = WRITERS[does]
    called, _, left = _selected(shape, text, door=False)
    f = "f(text)" if "app.f(" in text else "f"
    assert f not in called and not [n for n in called if n.startswith("f")], (called, left.get(f))
    assert f in left, sorted(left)
    tail = left[f].endswith(functions.NO_DOOR_TAIL)
    if does == "changes data":  # the only obstacle: the reason names the two options
        assert left[f].startswith("changes data") and tail, left[f]
    else:  # dynamic SQL, DDL and the default deny are never called, so the options are not named
        assert not tail, left[f]


@pytest.mark.parametrize("shape", sorted(SHAPES))
@pytest.mark.parametrize("does", sorted(WRITERS))
def test_with_the_door_dynamic_sql_ddl_and_the_default_deny_stay_never_called(shape: str, does: str) -> None:
    from sqlverify import effects
    text, by_effects = WRITERS[does]
    called, modes, left = _selected(shape, text, door=True)
    f = "f(text)" if "app.f(" in text else "f"
    if by_effects:
        assert modes.get(f) == effects.EFFECTS, (modes, left.get(f))
    else:
        assert f not in called and f in left, (modes, left.get(f))


@pytest.mark.parametrize("shape, mode", [("one value", "phase 1"), ("SETOF bigint", "rows"),
                                         ("SETOF a composite", "rows"), ("TABLE", "rows"),
                                         ("OUT parameters", "outputs")])
def test_without_the_door_a_function_that_only_reads_is_still_compared(shape: str, mode: str) -> None:
    from sqlverify import effects
    text = READER if SHAPES[shape][2] or SHAPES[shape][1] else "BEGIN RETURN (SELECT count(*) FROM app.log " \
                                                                 "WHERE msg = p0); END"
    if shape == "OUT parameters":
        text = "BEGIN SELECT count(*) INTO o_n FROM app.log WHERE msg = p0; END"
    _, modes, left = _selected(shape, text, door=False)
    want = {"phase 1": "phase 1", "rows": effects.ROWS, "outputs": effects.OUTPUTS}[mode]
    assert modes.get("f") == want, (modes, left.get("f"))


def test_without_the_door_the_reading_of_phase_1_decides_even_when_this_phase_reads_nothing(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """By construction: should phase 3's own reading of the texts miss everything (a Reacher that sees no write, no
    DDL, no dynamic SQL), the reading of phase 1 by name (every overload, every unit named, to any depth) still keeps
    every function that may write from being called without the door."""
    from sqlverify import effects
    blind = {"texts": [], "tables": [], "forbidden": [], "unknown": [], "changes": False, "nature": {},
             "catalogs": [], "via_views": []}
    monkeypatch.setattr(effects.Reacher, "read", lambda self, *a, **k: dict(blind))
    for shape in SHAPES:
        for does, (text, _) in WRITERS.items():
            called, _, left = _selected(shape, text, door=False)
            assert not [n for n in called if n.startswith("f")], (shape, does, called)


def test_a_refusal_on_either_side_leaves_the_object_out_and_names_the_side() -> None:
    from types import SimpleNamespace
    src, tgt = SimpleNamespace(refusals=[]), SimpleNamespace(refusals=["ReadOnlySqlTransaction: cannot execute "
                                                                       "INSERT in a read-only transaction"])
    why = runner._refused(src, tgt)  # type: ignore[arg-type]
    assert why.startswith("writes data: the target refused a write in the call's read-only transaction "
                          "(ReadOnlySqlTransaction: cannot execute INSERT")
    assert tgt.refusals == [] and runner._refused(src, tgt) == ""  # type: ignore[arg-type]
    src.refusals.append("ReadOnlySqlTransaction: x")
    tgt.refusals.append("ReadOnlySqlTransaction: y")
    assert runner._refused(src, tgt).startswith("writes data: the source refused")  # type: ignore[arg-type]
    assert not functions.refused(src, tgt, SimpleNamespace())  # type: ignore[arg-type]


class _RefusingSide:
    """A read-only PostgreSQL side whose every call of a function is refused as a write (SQLSTATE 25006), or not."""
    engine = "postgres"

    def __init__(self, refuse: bool) -> None:
        self.refuse, self.sent, self.refusals = refuse, [], []

    def call_sql(self, fn: Function, values: list) -> str:
        return "SELECT f(%s)" % values

    def run_rolled_back(self, sql: str, timeout_s: int, max_rows: int | None = None) -> Result:
        self.sent.append(sql)
        if self.refuse:
            self.refusals.append("ReadOnlySqlTransaction: cannot execute INSERT in a read-only transaction")
            return Result(error="ReadOnlySqlTransaction: cannot execute INSERT in a read-only transaction")
        return Result([("f", "integer")], [[1]])


@pytest.mark.parametrize("refusing", ["source", "target"])
def test_after_a_refusal_no_further_call_is_made_on_either_side(refusing: str) -> None:
    src, tgt = _RefusingSide(refusing == "source"), _RefusingSide(refusing == "target")
    fn = Function("app", "f", [Param("p0", "integer", "IN", "pg_catalog.int4")], "integer")
    fp = functions.FnPair("f", fn, fn)
    tuples = [{"tid": "d%d" % i, "origin": "data", "values": [{"dec": str(i)}]} for i in range(5)]
    functions.run_calls(src, tgt, fp, tuples, 5)  # type: ignore[arg-type]
    assert len(src.sent) == 1, src.sent  # the first call of the source, and nothing after the refusal
    assert len(tgt.sent) == (0 if refusing == "source" else 1), tgt.sent


# ---------------------------------------------------------------- last fix round: the reading of PostgreSQL texts

QUOTE_IN_DOLLARS = [  # (a text with a quote inside a dollar-quoted string, then what must be seen after it)
    ("BEGIN v := $q$it's$q$; DELETE FROM app.log WHERE msg = p0; END", "DELETE"),
    ("BEGIN v := $$don't$$; INSERT INTO app.log(msg) VALUES (p0); END", "INSERT"),
    ("BEGIN v := $a$ $b$ ' $b$ $a$; UPDATE app.log SET msg = p0; END", "UPDATE"),
    ("BEGIN v := $q$it's$q$; EXECUTE format($f$ DELETE FROM app.%I $f$, p0); END", "dynamic SQL"),
]


@pytest.mark.parametrize("text, seen", QUOTE_IN_DOLLARS)
def test_a_quote_inside_a_dollar_quoted_string_hides_nothing_after_it(text: str, seen: str) -> None:
    from sqlverify import writes
    from sqlverify.sources import clean, direct_reasons
    assert seen in direct_reasons(text, "postgres"), clean(text, "postgres")
    assert "'s" not in clean(text, "postgres") and "don't" not in clean(text, "postgres")
    if seen == "dynamic SQL":
        assert any(r.startswith("dynamic SQL") for r in writes.forbidden(text, "postgres"))


def test_execute_of_a_dollar_quoted_format_is_dynamic_sql() -> None:
    from sqlverify import writes
    from sqlverify.sources import direct_reasons
    text = "BEGIN EXECUTE format($f$ SELECT count(*) FROM app.%I $f$, p0) INTO n; RETURN n; END"
    assert direct_reasons(text, "postgres") == ["dynamic SQL"]
    assert writes.forbidden(text, "postgres") == ["dynamic SQL (what it runs is built at run time and cannot be read)"]


def test_a_denied_call_after_a_quote_inside_dollars_is_seen() -> None:
    assert any("sends a notification (pg_notify)" in r for r in _reasons(
        "BEGIN v := $msg$it's$msg$; PERFORM pg_notify('c', v); END"))


def test_a_routine_body_in_dollars_is_code_and_a_string_inside_it_a_literal() -> None:
    from sqlverify.sources import clean, direct_reasons
    text = "CREATE FUNCTION app.g() RETURNS void LANGUAGE plpgsql AS $body$ BEGIN v := $fmt$a'b$fmt$; " \
           "INSERT INTO app.log(msg) VALUES ('x'); END $body$"
    assert direct_reasons(text, "postgres") == ["INSERT"]
    assert "a'b" not in clean(text, "postgres") and "insert into app.log" in clean(text, "postgres")
    assert direct_reasons("DO $$ BEGIN DELETE FROM app.log; END $$", "postgres") == ["DELETE"]
    assert clean("SELECT $1, v$session, a$b$c FROM x", "postgres") == "select $1, v$session, a$b$c from x"  # none


def test_a_write_after_a_quote_in_dollars_is_never_called_without_the_door() -> None:
    called, _, left = _selected("void", QUOTE_IN_DOLLARS[0][0], door=False)
    assert "f" not in called and left["f"].startswith("changes data: source: DELETE"), left.get("f")


# ---------------------------------------------------------------- last fix round: a call is a name in call position

KEYWORD_NAMED = {  # (schema, name) -> (returns, text): routines named like statement words, and their neighbours
    ("app", "delete"): ("void", "BEGIN EXECUTE format('DELETE FROM app.%I', p0); END"),
    ("app", "create"): ("void", "BEGIN CREATE TABLE app.create_non_partitioned (a int); END"),
    ("app", "send"): ("bigint", "BEGIN EXECUTE format('INSERT INTO app.%I (msg) VALUES (1)', p0); RETURN 1; END"),
    ("app", "read"): ("bigint", "BEGIN EXECUTE 'SELECT 1'; RETURN 1; END"),
    ("app", "archive"): ("bigint", "BEGIN EXECUTE 'SELECT 1'; RETURN 1; END"),
    ("app", "f_purge"): ("void", "BEGIN DELETE FROM app.log WHERE msg = p0; END"),
    ("app", "f_count"): ("bigint", "BEGIN RETURN (SELECT count(*) FROM app.log WHERE msg IN (p0) AND EXISTS "
                                   "(SELECT 1 FROM app.log) AND coalesce(p0, '') <> ''); END"),
    ("oth", "f_tmp"): ("integer", "BEGIN CREATE TEMPORARY TABLE tmp_x (a int); INSERT INTO tmp_x VALUES (1); "
                                  "RETURN 1; END"),
    ("app", "f_trig_text"): ("integer", "BEGIN v := $q$CREATE TRIGGER t AFTER INSERT ON app.log FOR EACH ROW EXECUTE "
                                        "FUNCTION app.send()$q$; RETURN 1; END"),
}


def _keyword_cats(routines: dict) -> tuple[Catalog, Catalog]:
    from sqlverify.engines.base import Table
    cats = []
    for _ in range(2):
        c = Catalog(schemas=sorted({s for s, _ in routines}))
        t = Table("app", "log")
        t.columns = []
        c.tables[("app", "log")] = t
        for (s, n), (ret, text) in routines.items():
            f = Function(s, n, [Param("p0", "text", "IN", "pg_catalog.text")], ret, text, "plpgsql", True, False, "",
                         "function")
            f.all_params = list(f.params)  # type: ignore[attr-defined]
            f.modes = []  # type: ignore[attr-defined]
            c.functions.append(f)
            c.units[n] = c.units.get(n, "") + "\n" + text
        c.outside_routines = {"format": [("pg_catalog", "")], "count": [("pg_catalog", "")]}  # type: ignore
        c.foreign_tables = {}  # type: ignore[attr-defined]
        cats.append(c)
    return cats[0], cats[1]


def _keyword_run(routines: dict, door: bool) -> tuple[dict, dict]:
    """(the modes of what phase 1 or phase 3 compare, every reason of being left out by name, as the runner keeps
    them: a reason of phase 1 that phase 3 replaced is gone)."""
    from types import SimpleNamespace
    from sqlverify import effects
    scat, tcat = _keyword_cats(routines)
    src = SimpleNamespace(engine="postgres", supports_effects=True, read_only=True)
    tgt = SimpleNamespace(engine="postgres", supports_effects=True, read_only=not door, read_only_target=not door)
    out: dict = {}
    eligible, left, _ = functions.select(src, tgt, scat, tcat, None, None, out)  # type: ignore[arg-type]
    sel = SimpleNamespace(paired=[], claimed=set(), reach=None)
    plan = effects.select(src, tgt, scat, tcat, tcat, left, out["pairing"], sel, door, {}, None)  # type: ignore
    left = {k: v for k, v in left.items() if k not in plan.replaced}
    left.update({x["name"]: x["reason"] for x in plan.left_out})
    modes = {fp.name: "phase 1" for fp in eligible}
    modes.update({rp.name: rp.mode for rp in plan.pairs})
    return modes, left


@pytest.mark.parametrize("door", [False, True])
def test_a_statement_word_is_no_call_of_a_routine_of_that_name(door: bool) -> None:
    from sqlverify import effects
    modes, left = _keyword_run(KEYWORD_NAMED, door)
    every = " ".join(left.values())
    assert "unit DELETE" not in every and "unit CREATE" not in every and "calls create" not in every, left
    assert "calls delete" not in every and "calls send" not in every, left
    if door:  # its only write is a static DELETE: compared by its effects
        assert modes.get("app.f_purge") == effects.EFFECTS, (modes, left.get("app.f_purge"))
    else:
        assert left["app.f_purge"] == "changes data: source: DELETE; target: DELETE; " + functions.NO_DOOR_TAIL
    assert modes.get("app.f_count") == "phase 1", left.get("app.f_count")  # IN (, EXISTS (, coalesce(: no calls
    assert "DDL" in left["oth.f_tmp"] and "calls" not in left["oth.f_tmp"] and "unit" not in left["oth.f_tmp"]
    assert modes.get("app.f_trig_text") == "phase 1", left.get("app.f_trig_text")  # a name inside a string


@pytest.mark.parametrize("text, calls", [
    ("BEGIN PERFORM send(p0); END", ["send"]),
    ('BEGIN PERFORM "create"(p0); END', ["create"]),
    ("BEGIN RETURN (SELECT x FROM app.read(p0) x); END", ["read"]),
    ("BEGIN RETURN QUERY SELECT * FROM archive(p0) AS a(n); END", ["archive"]),
    ("BEGIN DELETE FROM app.log WHERE msg = p0; UPDATE app.log SET msg = 'x'; END", []),
    ("BEGIN CREATE TABLE app.t (a int); CREATE TRIGGER g AFTER INSERT ON app.t FOR EACH ROW EXECUTE FUNCTION "
     "app.send(); INSERT INTO app.log (msg) VALUES (p0); END", ["send"]),  # a name before "(" counts, whatever it is
    ("BEGIN DROP FUNCTION IF EXISTS app.read(text); CREATE INDEX ON app.log (send); END", ["read"]),
    ("SELECT p0::numeric(10, 2), count(*) FILTER (WHERE send IS NULL) FROM app.log", ["filter"]),
])
def test_what_a_postgresql_text_calls(text: str, calls: list) -> None:
    from sqlverify.sources import Units
    scat, _ = _keyword_cats(KEYWORD_NAMED)
    scat.functions.append(Function("app", "filter", [Param("p0", "text")], "text", "SELECT 1"))
    assert sorted(Units(scat, "postgres").calls(text)) == calls


def test_a_call_in_attribute_notation_counts() -> None:
    from sqlverify.sources import Units
    cat = Catalog(schemas=["app"])
    cat.functions = [Function("app", "full_name", [Param("p", "app.person", "IN", "app.person")], "text", "x"),
                     Function("app", "label", [Param("p", "text", "IN", "pg_catalog.text")], "text", "y")]
    u = Units(cat, "postgres")
    assert u.calls("SELECT p.full_name, p.label FROM app.person p") == ["full_name"]


def test_two_schemas_with_routines_of_one_name_are_not_confused() -> None:
    routines = {("a", "helper"): ("integer", "BEGIN EXECUTE 'SELECT 1'; RETURN 1; END"),
                ("b", "helper"): ("integer", "BEGIN RETURN p0::integer; END"),
                ("a", "f_a"): ("integer", "BEGIN RETURN a.helper(p0); END"),
                ("b", "f_b"): ("integer", "BEGIN RETURN b.helper(p0); END"),
                ("b", "f_either"): ("integer", "BEGIN RETURN helper(p0); END")}
    from sqlverify.sources import Units, closure
    scat, _ = _keyword_cats(routines)
    u = Units(scat, "postgres")
    assert sorted(u.texts) == ["a.helper", "b.helper", "f_a", "f_b", "f_either"]
    cl = closure(scat, "postgres")
    assert cl["f_b"] == [] and cl["f_a"] == ["calls a.helper (dynamic SQL)"]
    assert cl["f_either"] == ["calls a.helper (dynamic SQL)"]  # unqualified, both on the path: either may be called
    for f in scat.functions:
        if f.name == "f_either":
            f.config = ["search_path=b"]  # type: ignore[attr-defined]
    assert closure(scat, "postgres")["f_either"] == []  # its own search path names b only
    modes, left = _keyword_run(routines, door=False)
    assert modes.get("b.f_b") == "phase 1" and left["a.f_a"].startswith("dynamic SQL"), (modes, left)


def test_two_routines_of_one_name_or_of_one_text_are_read_each_for_itself() -> None:
    from sqlverify import pg_builtins
    from sqlverify.engines.base import Hidden, View
    same = "BEGIN RETURN helper(1); END"
    routines = {("a", "helper"): ("integer", "BEGIN EXECUTE p0; RETURN 1; END"),
                ("b", "helper"): ("integer", "BEGIN RETURN 1; END"), ("a", "f_a"): ("integer", same), ("b", "f_b"): ("integer", same)}
    cat, _ = _keyword_cats(routines)
    for f in cat.functions:  # one text, two paths
        if f.name in ("f_a", "f_b"):
            f.config = ["search_path=" + f.schema]  # type: ignore[attr-defined]
    for n, called in (("v_a", "a.helper(1)"), ("v_b", "b.helper(1)"), ("w_a", "a.f_a()"), ("w_b", "b.f_b()"), ("both", "b.f_b() + a.f_a()")):
        cat.views[("a", n)] = View("a", n, "SELECT %s AS x" % called)
    cat.hidden = [Hidden("the default of a.t", "select (b.f_b()); ", tables={("a", "t")}, when="write"),
                  Hidden("the default of a.u", "select (a.f_a()); ", tables={("a", "u")}, when="write")]
    cat.runs_when_read = None
    views, places, _ = pg_builtins._runs(cat)
    assert sorted(views) == ["both", "v_a", "w_a"] and all("a.helper" in why for why in views.values()), views
    assert [h.what for h, _ in places] == ["the default of a.u"], places


def test_on_other_engines_a_statement_word_is_no_call_either() -> None:
    from sqlverify.sources import Units, closure
    units = {"delete": "BEGIN EXECUTE IMMEDIATE 'x'; END", "f": "BEGIN DELETE FROM t WHERE id = 1; END",
             "g": 'BEGIN "DELETE"(1); END', "h": "BEGIN send; x := read_it(1); END", "send": "BEGIN COMMIT; END",
             "read_it": "BEGIN RETURN 1; END"}
    for engine in ("oracle", "mssql", "db2"):
        u = Units(units, engine)
        assert u.calls(units["f"], "f") == [] and u.calls(units["g"], "g") == ["delete"]
        assert u.calls(units["h"], "h") == ["send", "read_it"]  # a call without parentheses still counts
        cl = closure(units, engine)
        assert cl["f"] == ["DELETE"] and cl["h"] == ["calls send (COMMIT)"], cl


# ---------------------------------------------------------------- last fix round: a trigger function no trigger uses

def test_a_trigger_function_no_trigger_uses_is_said_to_be_compared_nowhere() -> None:
    routines = {("app", "t_used"): ("trigger", "BEGIN NEW.msg := upper(NEW.msg); RETURN NEW; END"),
                ("app", "t_unused"): ("trigger", "BEGIN RETURN NEW; END"),
                ("app", "t_ddl"): ("event_trigger", "BEGIN RETURN; END")}
    scat, tcat = _keyword_cats(routines)
    for c in (scat, tcat):
        c.trigger_functions = {("app", "t_used")}  # type: ignore[attr-defined]
        c.event_trigger_functions = set()  # type: ignore[attr-defined]
    from types import SimpleNamespace
    src = SimpleNamespace(engine="postgres", supports_effects=True, read_only=True)
    _, left, _ = functions.select(src, src, scat, tcat)  # type: ignore[arg-type]
    assert left["t_used"] == functions.TRIGGER_FUNCTION
    assert left["t_unused"] == "a trigger function that no trigger of the compared schemas uses: never called " \
                                   "alone and compared through no trigger, so it is not compared"
    assert left["t_ddl"].startswith("an event trigger function that no event trigger of the database uses")
    for c in (scat, tcat):  # a catalog that does not say which are used keeps the first reason
        del c.trigger_functions
    assert functions.select(src, src, scat, tcat)[1]["t_unused"] == functions.TRIGGER_FUNCTION  # type: ignore


# ---------------------------------------------------------------- last fix round: the reason that governs

VOID = {  # name -> (returns, text, the reason's start, with and without the door; None: compared)
    "f_ddl": ("void", "BEGIN CREATE TABLE IF NOT EXISTS app.t2 (a int); END",
              "never called: it could end or leave the transaction, run dynamic SQL, or act outside the database: "
              "source: DDL (its own text)"),
    "f_session_lock": ("void", "BEGIN PERFORM pg_advisory_lock(hashtext(p0)); END",
                       "not called on a PostgreSQL source (default deny): source: a session-level advisory lock"),
    "f_xact_lock": ("void", "BEGIN PERFORM pg_advisory_xact_lock(hashtextextended(p0, 0)); END", None),
    "f_dyn_void": ("void", "BEGIN EXECUTE format('TRUNCATE app.%I', p0); END", "dynamic SQL: "),
    "f_catalog_void": ("void", "BEGIN PERFORM count(*) FROM pg_class; END",
                       "not comparable: reads PostgreSQL's own catalog"),
}


@pytest.mark.parametrize("door", [False, True])
def test_the_reason_that_governs_not_the_shape_of_what_it_returns(door: bool) -> None:
    from sqlverify import effects
    routines = {("app", n): (r, t) for n, (r, t, _) in VOID.items()}
    routines[("app", "f_lock_one")] = ("integer", "BEGIN PERFORM pg_advisory_xact_lock(hashtext(p0)); RETURN 1; END")
    modes, left = _keyword_run(routines, door)
    for name, (_, _, want) in VOID.items():
        if want is None:
            assert name not in left and modes.get(name) == effects.OUTPUTS, (name, left.get(name))
        else:
            assert left.get(name, "").startswith(want), (name, left.get(name))
    assert "f_lock_one" not in left and modes.get("f_lock_one") == "phase 1", left.get("f_lock_one")
    assert not [r for r in left.values() if r.startswith(effects.SHAPE_REASON) or "hashtext" in r], left


def test_a_routine_that_takes_a_transaction_level_lock_says_so() -> None:
    from types import SimpleNamespace
    from sqlverify import effects
    routines = {("app", "f_xact_lock"): ("void", VOID["f_xact_lock"][1]),
                ("app", "f_lock_one"): ("integer", "BEGIN PERFORM app.f_xact_lock(p0); RETURN 1; END")}
    scat, tcat = _keyword_cats(routines)
    src = SimpleNamespace(engine="postgres", supports_effects=True, read_only=True)
    out: dict = {}
    eligible, left, _ = functions.select(src, src, scat, tcat, None, None, out)  # type: ignore[arg-type]
    assert [fp.notes for fp in eligible if fp.name == "f_lock_one"] == [[functions.XACT_LOCK_NOTE]]
    sel = SimpleNamespace(paired=[], claimed=set(), reach=None)
    plan = effects.select(src, src, scat, tcat, tcat, left, out["pairing"], sel, False, {}, None)  # type: ignore
    assert [functions.XACT_LOCK_NOTE in rp.notes for rp in plan.pairs if rp.name == "f_xact_lock"] == [True]


def test_a_variadic_parameter_is_an_input_passed_as_variadic() -> None:
    from sqlverify.engines.postgres import PostgresEngine
    p = Param("p_items", "text[]", "IN", "pg_catalog._text")
    p.variadic = True  # type: ignore[attr-defined]
    fn = Function("app", "f_join", [p], "text", "", "plpgsql", True, False, "", "function")
    fn.modes = ["v"]  # type: ignore[attr-defined]
    assert functions._single_value(fn, "postgres") == ""  # was "has OUT parameters"
    eng = PostgresEngine.__new__(PostgresEngine)
    assert eng.call_sql(fn, ["{a,b}"]) == 'SELECT "app"."f_join"(VARIADIC CAST(\'{a,b}\' AS pg_catalog._text))'
    assert eng.effects_sql(fn, [p], [None]) == \
        'SELECT "app"."f_join"(VARIADIC CAST(NULL AS pg_catalog._text)) AS "return"'


# ---------------------------------------------------------------- last fix round: rows held identically, each once

def test_the_rows_held_identically_count_a_partitioned_table_once() -> None:
    from types import SimpleNamespace
    from sqlverify import rows
    from sqlverify.match import Pairing
    tp = Pairing(True)
    for m, k in (("app.events", ("app", "events")), ("app.events_2024", ("app", "events_2024")),
                 ("app.events_2025", ("app", "events_2025")), ("app.events_2025_q1", ("app", "events_2025_q1")),
                 ("app.other", ("app", "other"))):
        tp.pairs[m] = (k, k)
        tp.index_s[k] = m
    states = {"app.events": SimpleNamespace(status=rows.IDENTICAL, rows=[30, 30]),
              "app.events_2024": SimpleNamespace(status=rows.IDENTICAL, rows=[10, 10]),
              "app.events_2025": SimpleNamespace(status=rows.IDENTICAL, rows=[20, 20]),
              "app.events_2025_q1": SimpleNamespace(status=rows.IDENTICAL, rows=[5, 5]),
              "app.other": SimpleNamespace(status=rows.IDENTICAL, rows=[7, 7])}
    cat = Catalog(schemas=["app"])
    assert runner.rows_held_identically(states, tp, cat) == 72  # a catalog that knows no parents: as before
    cat.parents = {("app", "events_2024"): ("app", "events"), ("app", "events_2025"): ("app", "events"),  # type: ignore
                   ("app", "events_2025_q1"): ("app", "events_2025")}
    assert runner.rows_held_identically(states, tp, cat) == 37  # each row once: the parent's 30 and the other's 7
    states["app.events"].status = "different"
    assert runner.rows_held_identically(states, tp, cat) == 37  # the parent not held: its partitions are counted


# ---------------------------------------------------------------- last fix round: the tables an event can write

def test_a_trigger_entry_lists_only_the_tables_its_event_can_write() -> None:
    from types import SimpleNamespace
    from sqlverify import effects, triggers
    from sqlverify.engines.base import Table, TableFacts, Trigger
    cat = Catalog(schemas=["app"])
    for n in ("parent", "child", "grandchild", "nulled", "log", "upd_log"):
        cat.tables[("app", n)] = Table("app", n)
    cat.facts[("app", "parent")] = TableFacts(referred_by=[(("app", "child"), "CASCADE", "NO ACTION"),
                                                           (("app", "nulled"), "SET NULL", "CASCADE")])
    cat.facts[("app", "child")] = TableFacts(referred_by=[(("app", "grandchild"), "CASCADE", "NO ACTION")])
    cat.triggers = [Trigger("app", "t_ins", ("app", "parent"), "AFTER", "INSERT", "ROW", True,
                            "BEGIN INSERT INTO app.log (msg) VALUES ('i'); RETURN NEW; END"),
                    Trigger("app", "t_upd", ("app", "nulled"), "AFTER", "UPDATE", "ROW", True,
                            "BEGIN INSERT INTO app.upd_log (msg) VALUES ('u'); RETURN NEW; END")]
    eng = SimpleNamespace(engine="postgres")
    r = effects.Reacher(eng, cat)  # type: ignore[arg-type]
    got = {}
    for ev in ("INSERT", "UPDATE", "DELETE"):
        fire = [t for t in cat.triggers if t.table == ("app", "parent") and triggers.fires_on(t, ev)]
        info = r.read(triggers._statement_text(cat, ("app", "parent"), ev), "app", fires={("app", "parent"): fire})
        got[ev] = sorted("%s.%s" % k for k in info["tables"])
    assert got["INSERT"] == ["app.log", "app.parent"]  # no cascade: an insert changes no referring row
    assert got["UPDATE"] == ["app.nulled", "app.parent", "app.upd_log"]  # ON UPDATE CASCADE, and its update trigger
    assert got["DELETE"] == ["app.child", "app.grandchild", "app.nulled", "app.parent", "app.upd_log"]


# ---------------------------------------------------------------- last fix round: arrays and enum labels as values

class _TypeReader:
    """A Reader of a PostgreSQL source: the enum app.rating, and the keys 1, 2, 3 of app.q.msg_id."""
    def __init__(self) -> None:
        from sqlverify.engines.postgres import PostgresEngine
        self.eng = PostgresEngine.__new__(PostgresEngine)
        self.asked: list = []

    def rows(self, sql: str) -> tuple[list, str]:
        self.asked.append(sql)
        if "pg_enum" in sql:
            return ([["low"], ["mid"], ["high"]] if "rating" in sql else []), ""
        if '"msg_id"' in sql:
            return [[1], [2], [3]], ""
        return [], ""


def test_array_and_enum_parameters_get_values_of_their_own() -> None:
    from sqlverify.engines.base import Column, Table
    cat = Catalog(schemas=["app"])
    t = Table("app", "q")
    t.columns = [Column("msg_id", "bigint"), Column("message", "jsonb")]
    cat.tables[("app", "q")] = t
    params = [Param("p_msgs", "jsonb[]", "IN", "pg_catalog._jsonb"), Param("p_msg_ids", "bigint[]", "IN",
                                                                         "pg_catalog._int8"),
              Param("p_names", "text[]", "IN", "pg_catalog._text"), Param("p_r", "rating", "IN", "app.rating"),
              Param("p_rs", "rating[]", "IN", "app._rating"), Param("p_n", "integer", "IN", "pg_catalog.int4")]
    fn = Function("app", "f", params, "integer", "", "plpgsql", True, False, "", "function")
    fp = functions.FnPair("f", fn, fn)
    k_of = [functions.kind(p.type, "postgres") for p in params]
    base = [None, None, None, None, None, {"dec": "1"}]
    got = functions._type_tuples(_TypeReader(), cat, {("app", "q")}, fp, k_of, base, ["t"] * 6, {})
    by = {}
    for src_, vals, note, ors in got:
        i = next(j for j, (a, b) in enumerate(zip(vals, base)) if a != b or (a is None and "NULL" in note and j == 3))
        by.setdefault(params[i].name, []).append((src_, vals[i], ors[i]))
    assert [v for _, v, _ in by["p_msgs"]] == ['{"{}"}', '{"{}","{\\"a\\": 1}"}', '{"{}","{\\"a\\": 1}","[1, 2]"}']
    assert [v for _, v, _ in by["p_msg_ids"]][:3] == ['{"1"}', '{"1","2"}', '{"1","2","3"}']  # keys of the data
    assert [v for _, v, _ in by["p_msg_ids"]][3:] == ['{"1"}', '{"1","0"}', '{"1","0","-1"}']
    assert [v for _, v, _ in by["p_names"]] == ['{"Y"}', '{"Y",""}', '{"Y",""," "}']
    assert [v for _, v, _ in by["p_r"]] == ["low", "mid", "high", None]
    assert [v for _, v, _ in by["p_rs"]] == ['{"low"}', '{"low","mid"}', '{"low","mid","high"}']
    assert {s for x in by.values() for s, _, _ in x} == {functions.SOURCE_ARRAY, functions.SOURCE_ENUM}
    assert {o for x in by.values() for _, _, o in x} == {functions.ORIGIN_ARRAY, functions.ORIGIN_ENUM}
    assert "p_n" not in by  # a parameter of a built-in scalar type: nothing new


def test_every_call_failing_on_the_routines_own_validation_is_said_plainly() -> None:
    raised = "RaiseException: invalid queue name: x"
    assert functions.both_failed_text([(raised, raised)] * 3).startswith(
        "every call failed on both sides: no call passed the routine's own validation (every error, on both sides, "
        "was raised by its code: RAISE EXCEPTION)")
    other = "InvalidTextRepresentation: invalid input syntax"
    assert functions.both_failed_text([(raised, other)]).startswith("every call failed on both sides; the commonest")


# ---------------------------------------------------------------- last fix round: what the server made for a range type

def test_the_constructors_of_a_range_type_are_left_out_as_made_by_the_server() -> None:
    from types import SimpleNamespace
    scat, tcat = Catalog(schemas=["app"]), Catalog(schemas=["app"])
    for c in (scat, tcat):
        two = [Param("a", "double precision", "IN", "pg_catalog.float8")] * 2
        made = [Function("app", "floatrange", two, "floatrange", "range_constructor2", "internal"),
                Function("app", "floatrange", two + [Param("c", "text", "IN", "pg_catalog.text")], "floatrange",
                         "range_constructor3", "internal"),
                Function("app", "floatmultirange", [], "floatmultirange", "multirange_constructor0", "internal")]
        for f, how in zip(made, ("range", "range", "multirange")):
            f.made_for_type = ("app.float%s" % how, how)  # type: ignore[attr-defined]
        c.functions = made + [Function("app", "f_width", [Param("p", "integer", "IN", "pg_catalog.int4")], "integer",
                                       "SELECT upper(floatrange(1, p)) - 1", "sql")]
        c.units = {f.name: f.source for f in c.functions}
    src = SimpleNamespace(engine="postgres", read_only=True)
    eligible, left, _ = functions.select(src, src, scat, tcat)  # type: ignore[arg-type]
    assert [fp.name for fp in eligible] == ["f_width"]
    assert left["floatrange(double precision, double precision)"] == \
        "made by the server for the range type app.floatrange (a constructor that CREATE TYPE ... AS RANGE makes): " \
        "not code of the application; not compared"
    assert left["floatrange(double precision, double precision, text)"].startswith("made by the server for the range")
    assert left["floatmultirange"].startswith("made by the server for the multirange type app.floatmultirange")
