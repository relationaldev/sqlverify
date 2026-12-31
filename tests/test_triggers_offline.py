"""Phase 3 triggers without a server: pairing by timing, event and level (never by name), what is never run, the
statements and their bounds, values by nature reduced to what is stable, errors compared by class, the verdicts, and
their place in the command line, the reports and the sign-off."""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from sqlverify import acceptance, cli, effects, functions, history, report, triggers
from sqlverify.capture import Captured, TableChanges
from sqlverify.engines.base import Catalog, Column, Result, Table, TableFacts, Trigger
from sqlverify.engines.oracle import OracleEngine
from sqlverify.engines.postgres import PostgresEngine
from sqlverify.match import pair
from sqlverify.verdicts import AGREES, NO_DIFFERENCE_STATEMENTS, text

S, T = "oracle://A@h:1521/S", "postgresql://a@h:5432/d"
README = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "README.md"), encoding="utf-8").read()


def _trig(name: str, table: tuple, timing: str, events: str, level: str = "ROW", text_: str = "BEGIN NULL; END;",
          columns: list | None = None, enabled: bool = True, schema: str = "APP") -> Trigger:
    return Trigger(schema, name, table, timing, events, level, enabled, text_, columns=columns or [])


# ---------------------------------------------------------------- pairing

def test_events_and_firing() -> None:
    t = _trig("T", ("app", "t"), "AFTER", "INSERT OR UPDATE OR DELETE")
    assert triggers.events_of(t) == ["INSERT", "UPDATE", "DELETE"]
    assert triggers.fires_on(t, "UPDATE") and not triggers.fires_on(_trig("U", ("app", "t"), "AFTER", "INSERT",
                                                                          enabled=False), "INSERT")
    assert triggers.events_of(_trig("X", ("app", "t"), "AFTER", "TRUNCATE")) == []


def test_pairing_by_timing_level_and_columns_never_by_name() -> None:
    k = ("app", "t")
    src = [_trig("AUDIT_ALL", k, "AFTER", "INSERT OR UPDATE OR DELETE"),
           _trig("STAMP", k, "BEFORE", "UPDATE"),
           _trig("BAL", k, "AFTER", "UPDATE", columns=["BALANCE"])]
    tgt = [_trig("zz_after_upd", k, "AFTER", "UPDATE", schema="app"),
           _trig("aa_before", k, "BEFORE", "UPDATE", schema="app"),
           _trig("bal", k, "AFTER", "UPDATE", columns=["balance"], schema="app"),
           _trig("ins_only", k, "AFTER", "INSERT", schema="app")]
    p = triggers.pair_triggers(src, tgt, "UPDATE")
    got = {(x["source"], x["target"]) for x in p["pairs"]}
    assert got == {("APP.AUDIT_ALL", "app.zz_after_upd"), ("APP.STAMP", "app.aa_before"), ("APP.BAL", "app.bal")}
    assert p["source_only"] == [] and p["target_only"] == []
    p = triggers.pair_triggers(src, tgt, "INSERT")
    assert {(x["source"], x["target"]) for x in p["pairs"]} == {("APP.AUDIT_ALL", "app.ins_only")}


def test_the_only_trigger_of_an_event_at_another_timing_is_paired_with_a_note_and_two_are_not() -> None:
    k = ("app", "t")
    p = triggers.pair_triggers([_trig("A", k, "BEFORE", "DELETE")], [_trig("b", k, "AFTER", "DELETE")], "DELETE")
    assert len(p["pairs"]) == 1 and "another timing point or level" in p["pairs"][0]["note"]
    p = triggers.pair_triggers([_trig("A", k, "BEFORE", "DELETE"), _trig("C", k, "BEFORE", "DELETE", "STATEMENT")],
                               [_trig("b", k, "AFTER", "DELETE")], "DELETE")
    assert p["pairs"] == [] and len(p["source_only"]) == 2 and len(p["target_only"]) == 1
    p = triggers.pair_triggers([_trig("A", k, "AFTER", "DELETE")], [], "DELETE")
    assert p["pairs"] == [] and p["source_only"] == ["APP.A (AFTER DELETE ROW)"]


# ---------------------------------------------------------------- the plan: what runs, what never runs

def _cat(schema: str, tables: dict, trigs: list, pk: dict | None = None) -> Catalog:
    c = Catalog(schemas=[schema])
    for n, cols in tables.items():
        c.tables[(schema.lower(), n.lower())] = Table(schema, n, [Column(a, b) for a, b in cols])
    for k, cols in (pk or {}).items():
        c.facts[(schema.lower(), k.lower())] = TableFacts(primary_key=list(cols))
    c.triggers = trigs
    c.effects_read = True
    return c


def _plan(scat: Catalog, tcat: Catalog, ok: set | None = None) -> triggers.Plan:
    tp = pair(list(scat.tables), list(tcat.tables), scat.schemas, tcat.schemas)
    src = SimpleNamespace(engine="oracle")
    tgt = SimpleNamespace(engine="postgres")
    return triggers.plan(src, tgt, scat, tcat, tp, set(tp.pairs) if ok is None else ok)


def test_an_event_whose_trigger_commits_is_never_run_and_the_others_are() -> None:
    k = ("app", "acc")
    auto = _trig("ACC_AI", k, "AFTER", "INSERT", text_="DECLARE PRAGMA AUTONOMOUS_TRANSACTION; BEGIN INSERT INTO land "
                 "VALUES (1); COMMIT; END;")
    upd = _trig("ACC_BU", k, "BEFORE", "UPDATE", text_="BEGIN :NEW.at := SYSDATE; END;")
    scat = _cat("APP", {"ACC": [("ID", "NUMBER"), ("AT", "DATE")], "LAND": [("N", "NUMBER")]}, [auto, upd],
                {"ACC": ["ID"]})
    tcat = _cat("app", {"acc": [("id", "numeric"), ("at", "timestamp")], "land": [("n", "numeric")]}, [],
                {"acc": ["id"]})
    p = _plan(scat, tcat)
    assert [e.name for e in p.entries] == ["acc:update"]
    lo = {x["name"]: x["reason"] for x in p.left_out}
    assert lo["acc:insert"].startswith("never run") and "autonomous transaction" in lo["acc:insert"]
    assert p.entries[0].s_nature.get(k) == {"at"}  # :NEW.at := SYSDATE, read from the trigger's text
    assert p.one_sided == [{"table": "acc", "side": "source"}]


@pytest.mark.parametrize("body,why", [
    ("BEGIN EXECUTE IMMEDIATE 'DELETE FROM x'; END;", "dynamic SQL"),
    ("BEGIN UTL_FILE.FCLOSE_ALL; END;", "UTL_FILE"),
    ("BEGIN ROLLBACK; END;", "ROLLBACK"),
])
def test_what_a_trigger_reaches_decides_like_a_routine(body: str, why: str) -> None:
    k = ("app", "acc")
    scat = _cat("APP", {"ACC": [("ID", "NUMBER")]}, [_trig("X", k, "AFTER", "DELETE", text_=body)], {"ACC": ["ID"]})
    tcat = _cat("app", {"acc": [("id", "numeric")]}, [], {"acc": ["id"]})
    p = _plan(scat, tcat)
    assert not p.entries and why in p.left_out[0]["reason"]


def test_a_trigger_reached_through_a_write_is_read_too() -> None:
    a, b = ("app", "a"), ("app", "b")
    scat = _cat("APP", {"A": [("ID", "NUMBER")], "B": [("ID", "NUMBER")]},
                [_trig("A_AU", a, "AFTER", "UPDATE", text_="BEGIN INSERT INTO b VALUES (1); END;"),
                 _trig("B_AI", b, "AFTER", "INSERT", text_="BEGIN COMMIT; END;")], {"A": ["ID"], "B": ["ID"]})
    tcat = _cat("app", {"a": [("id", "numeric")], "b": [("id", "numeric")]}, [], {"a": ["id"], "b": ["id"]})
    p = _plan(scat, tcat)
    lo = {x["name"]: x["reason"] for x in p.left_out}
    assert "COMMIT (trigger APP.B_AI on app.b)" in lo["a:update"] and "b:insert" in lo


def test_views_tables_on_one_side_and_rows_that_differ_are_left_out() -> None:
    scat = _cat("APP", {"ACC": [("ID", "NUMBER")], "OLD": [("ID", "NUMBER")]},
                [_trig("V_II", ("app", "acc_v"), "INSTEAD OF", "INSERT"), _trig("O", ("app", "old"), "AFTER", "DELETE"),
                 _trig("A", ("app", "acc"), "AFTER", "DELETE")], {"ACC": ["ID"]})
    scat.views[("app", "acc_v")] = SimpleNamespace()
    scat.other_triggers = [{"name": "APP.DDL_LOG", "what": "a trigger on the schema, on DDL"}]
    tcat = _cat("app", {"acc": [("id", "numeric")]}, [], {"acc": ["id"]})
    p = _plan(scat, tcat, ok=set())
    lo = {x["name"]: x["reason"] for x in p.left_out}
    assert "INSTEAD OF" in lo["acc_v:insert"] and "DDL and system triggers" in lo["APP.DDL_LOG"]
    assert "on the source only" in lo["old:*"] and "not the same on both sides" in lo["acc:delete"]


# ---------------------------------------------------------------- the statements

class FakeSource:
    """An Oracle-like source that answers the tool's reads of the sample."""

    engine = "oracle"

    def __init__(self, rows: list, others: dict, maxes: dict):
        self.rows, self.others, self.maxes = rows, others, maxes
        self.ora = OracleEngine.__new__(OracleEngine)
        self.op, self.fn, self.read = self.ora.op, self.ora.fn, lambda sql: self.run(sql)

    def quote(self, n: str) -> str:
        return self.ora.quote(n)

    def qname(self, s: str, n: str) -> str:
        return self.ora.qname(s, n)

    def literal(self, v: object, p: object) -> str:
        return self.ora.literal(v, p)

    def string_literal(self, s: str) -> str:
        return self.ora.string_literal(s)

    def run(self, sql: str) -> Result:
        if sql.startswith("SELECT MAX("):
            return Result([("m", "number")], [[self.maxes.get(sql.split('"')[1])]])
        if "FETCH FIRST 1 ROWS ONLY" in sql and "ORDER BY 1" in sql:
            col = sql.split('"')[1]
            v = self.others.get(col)
            return Result([("c", "x")], [[v]] if v is not None else [])
        return Result([("c", "x")], self.rows)


def _ent(event: str, s_trigs: list, s_nature: dict | None = None) -> triggers.Entry:
    e = triggers.Entry("acc:" + event.lower(), "acc", event, ("app", "acc"), ("app", "acc"), s_trigs, [])
    e.s_nature = s_nature or {}
    return e


def _cats_acc(identity: bool = False) -> tuple[Catalog, Catalog]:
    cols = [("ID", "NUMBER(10)"), ("NAME", "VARCHAR2(40)"), ("BAL", "NUMBER(12,2)"), ("NOTE", "CLOB"),
            ("A", "NUMBER"), ("B", "NUMBER"), ("C", "NUMBER")]
    scat = _cat("APP", {"ACC": cols}, [], {"ACC": ["ID"]})
    tcat = _cat("app", {"acc": [(n.lower(), "numeric" if t.startswith("NUMBER") else "text") for n, t in cols]}, [],
                {"acc": ["id"]})
    if identity:
        tcat.facts[("app", "acc")].identity = {"id"}
    return scat, tcat


ROWS = [[{"dec": str(i)}, "n%d" % i, {"dec": "1.5"}, "long", 1, 2, 3] for i in (1, 2, 3)]


def test_update_statements_and_their_bounds() -> None:
    scat, tcat = _cats_acc()
    src = FakeSource(ROWS, {"NAME": "zz", "BAL": {"dec": "9"}, "A": 7, "B": 8, "C": 9}, {})
    tgt = PostgresEngine.__new__(PostgresEngine)
    e = _ent("UPDATE", [_trig("U", ("app", "acc"), "AFTER", "UPDATE", columns=["BAL"])])
    sts, notes = triggers.statements(src, tgt, scat, tcat, e, ["bal"])
    a = [s for s in sts if s.tid.startswith("a")]
    b = [s for s in sts if s.tid.startswith("b")]
    assert len(a) == triggers.SAMPLE_ROWS
    assert a[0].source_sql.startswith('UPDATE "APP"."ACC" SET "ID" = "ID", "NAME" = "NAME"') and \
        a[0].source_sql.endswith('WHERE "ID" = 1')
    assert a[0].target_sql.startswith('UPDATE "app"."acc" SET "id" = "id"')
    # the column UPDATE OF names first, then OTHER_COLUMNS others that can be written as literals (not the CLOB)
    assert [s.label.split(" of ")[0] for s in b] == ["UPDATE: bal", "UPDATE: name", "UPDATE: a", "UPDATE: b"]
    assert len(b) <= triggers.MAX_COLUMN_UPDATES and "named by UPDATE OF" in b[0].label
    assert b[0].source_sql == 'UPDATE "APP"."ACC" SET "BAL" = 9 WHERE "ID" = 1'


class FakeKeySource(FakeSource):
    """FakeSource that also answers the reads of the statements over several rows (0.3.0, L4): two rows of a key one
    apart (`pair`), or none."""

    def __init__(self, rows: list, others: dict, maxes: dict, pair: list | None):
        super().__init__(rows, others, maxes)
        self.pair, self.seen = pair, []

    def run(self, sql: str) -> Result:
        self.seen.append(sql)
        if "WHERE EXISTS (SELECT 1 FROM" in sql:
            return Result([("c", "x")], [self.pair] if self.pair else [])
        if "HAVING COUNT(*) >= 2" in sql:
            return Result([("c", "x")], [])
        return super().run(sql)


def test_update_statements_over_several_rows_and_a_key_shifted_by_one() -> None:
    scat, tcat = _cats_acc()
    src = FakeKeySource(ROWS, {"NAME": "zz", "BAL": {"dec": "9"}, "A": 7, "B": 8, "C": 9}, {}, [{"dec": "1"}])
    tgt = PostgresEngine.__new__(PostgresEngine)
    e = _ent("UPDATE", [_trig("U", ("app", "acc"), "AFTER", "UPDATE", columns=["BAL"])])
    sts, _ = triggers.statements(src, tgt, scat, tcat, e, ["bal"])
    by = {s.tid: s for s in sts}
    m, k = by["m1"], by["k1"]
    assert m.kind == triggers.SEVERAL_ROWS and k.kind == triggers.KEY_SHIFT
    assert m.source_sql == 'UPDATE "APP"."ACC" SET "BAL" = 9 WHERE ("ID" = 1) OR ("ID" = 2) OR ("ID" = 3)'
    assert m.target_sql.startswith('UPDATE "app"."acc" SET "bal" = CAST(\'9\' AS numeric) WHERE ("id" OPERATOR(pg_catalog.=) ')
    assert m.label == "UPDATE: bal set to 9 in the 3 sampled rows at once"
    assert k.source_sql == 'UPDATE "APP"."ACC" SET "ID" = "ID" + 1 WHERE "ID" IN (1, 2)'
    eq = "OPERATOR(pg_catalog.=)"  # no operator of the application's own is taken in a statement of the tool
    assert k.target_sql == 'UPDATE "app"."acc" SET "id" = "id" OPERATOR(pg_catalog.+) 1 WHERE ("id" %s CAST(\'1\' AS numeric) ' \
                           'OR "id" %s CAST(\'2\' AS numeric))' % (eq, eq)
    assert k.label == "UPDATE: id + 1 over the two rows 1 and 2 (key id)"
    assert any('WHERE EXISTS (SELECT 1 FROM "APP"."ACC" b WHERE b."ID" = a."ID" + 1)' in q for q in src.seen)
    # within the limits, in turns over the kinds of statement
    assert len(sts) <= triggers.MAX_STATEMENTS
    kinds = [s.kind for s in functions.in_turns(sts, key=lambda st: st.kind)]
    assert kinds.index(triggers.KEY_SHIFT) < len(set(kinds))
    # a key of two columns: the rows that share the rest of the key
    scat2 = _cat("APP", {"LINES": [("ORD_ID", "NUMBER(10)"), ("LINE_NO", "NUMBER(5)"), ("QTY", "NUMBER")]}, [],
                 {"LINES": ["ORD_ID", "LINE_NO"]})
    tcat2 = _cat("app", {"lines": [("ord_id", "numeric(10)"), ("line_no", "numeric(5)"), ("qty", "numeric")]}, [],
                 {"lines": ["ord_id", "line_no"]})
    rows2 = [[{"dec": "7"}, {"dec": str(i)}, {"dec": "1"}] for i in (1, 2)]
    src2 = FakeKeySource(rows2, {"QTY": {"dec": "5"}}, {}, [{"dec": "7"}, {"dec": "1"}])
    e2 = triggers.Entry("lines:update", "lines", "UPDATE", ("app", "lines"), ("app", "lines"),
                        [_trig("L", ("app", "lines"), "AFTER", "UPDATE")], [])
    sts2, _ = triggers.statements(src2, tgt, scat2, tcat2, e2, [])
    k2 = [s for s in sts2 if s.kind == triggers.KEY_SHIFT][0]
    assert k2.source_sql == 'UPDATE "APP"."LINES" SET "LINE_NO" = "LINE_NO" + 1 WHERE "ORD_ID" = 7 AND "LINE_NO" ' \
                            'IN (1, 2)', k2.source_sql
    assert k2.label == "UPDATE: line_no + 1 over the two rows 1 and 2 with ord_id = 7 (key ord_id, line_no)"
    # no pair of rows found: no key statement; no several rows when fewer than two rows can be addressed
    src3 = FakeKeySource(ROWS[:1], {"NAME": "zz", "BAL": {"dec": "9"}, "A": 7, "B": 8, "C": 9}, {}, None)
    sts3, _ = triggers.statements(src3, tgt, scat, tcat, e, ["bal"])
    assert not [s for s in sts3 if s.kind in (triggers.SEVERAL_ROWS, triggers.KEY_SHIFT)]
    # INSERT and DELETE get neither
    for ev in ("INSERT", "DELETE"):
        sts4, _ = triggers.statements(src, tgt, scat, tcat, _ent(ev, []), [])
        assert not [s for s in sts4 if s.kind in (triggers.SEVERAL_ROWS, triggers.KEY_SHIFT)]


def test_the_cause_of_a_key_checked_row_by_row() -> None:
    from sqlverify import causes
    table = causes.load()

    def rec(outcome: str, src_: dict, tgt_: dict, kind: str = triggers.KEY_SHIFT) -> dict:
        return {"kind": "trigger", "compared_by": "statements", "verdict": "ERROR ON ONE SIDE",
                "calls": [{"tid": "k1", "values_from": kind, "outcome": outcome, "source": src_, "target": tgt_,
                           "values": ["UPDATE: line_no + 1 over the two rows 1 and 2"]}]}
    dup = {"error": 'ERROR: duplicate key value violates unique constraint "lines_pkey"\nDETAIL: Key (ord_id, '
                    'line_no)=(7, 2) already exists.'}
    got = causes.name_causes(rec("error_target", {"digest": "a"}, dup), {}, "oracle>postgres", table)
    assert [c["id"] for c in got] == ["pg-unique-key-checked-row-by-row"]
    assert got[0]["matched_because"] == "a statement that shifts a key column by one over two rows fails on the " \
                                        "target only with a duplicate key (statement k1)"
    assert causes.name_causes(rec("error_both", dup, dup), {}, "oracle>postgres", table) == []
    assert causes.name_causes(rec("error_target", {"digest": "a"}, dup, triggers.SEVERAL_ROWS), {},
                              "oracle>postgres", table) == []
    assert causes.KEY_SHIFT == triggers.KEY_SHIFT


def test_insert_statements_take_a_key_not_in_use_or_leave_it_to_the_engine() -> None:
    scat, tcat = _cats_acc()
    src = FakeSource(ROWS, {}, {"ID": {"dec": "41"}})
    tgt = PostgresEngine.__new__(PostgresEngine)
    sts, _ = triggers.statements(src, tgt, scat, tcat, _ent("INSERT", []), [])
    assert [s.tid for s in sts if s.tid[0] == "c"] == ["c1", "c2", "c3"]
    # the character columns at their declared sizes (fifth round, J2), and (0.3.0, L2) at most 2 numbers at the edges
    # of the number types in a numeric column: further inserts of sampled row 1
    assert all(s.tid[0] == "w" and ("declared size" in s.label or s.kind == functions.EDGE_STATEMENTS[1])
               for s in sts if s.tid[0] != "c")
    assert 1 <= sum(s.kind == functions.EDGE_STATEMENTS[1] for s in sts) <= functions.MAX_EDGES_PER_TABLE_EVENT
    assert sts[0].source_sql.startswith('INSERT INTO "APP"."ACC" ("ID", "NAME", "BAL", "NOTE", "A", "B", "C") VALUES '
                                        "(42, 'n1', 1.5, (SELECT \"NOTE\" FROM \"APP\".\"ACC\" WHERE \"ID\" = 1 FETCH "
                                        "FIRST 1 ROWS ONLY), 1, 2, 3)")
    assert "with id = 43" in sts[1].label and sts[0].supplied == []
    scat, tcat = _cats_acc(identity=True)
    sts, _ = triggers.statements(src, tgt, scat, tcat, _ent("INSERT", []), [])
    assert '"ID"' not in sts[0].source_sql.split("VALUES")[0] and sts[0].supplied == ["id"]
    assert "supplied by the engine" in sts[0].label
    # a trigger on the source that fills the key from a sequence: left to the engine as well
    scat, tcat = _cats_acc()
    sts, _ = triggers.statements(src, tgt, scat, tcat, _ent("INSERT", [], {("app", "acc"): {"id"}}), [])
    assert sts[0].supplied == ["id"]


def test_delete_statements_and_an_empty_table() -> None:
    scat, tcat = _cats_acc()
    tgt = PostgresEngine.__new__(PostgresEngine)
    sts, _ = triggers.statements(FakeSource(ROWS[:2], {}, {}), tgt, scat, tcat, _ent("DELETE", []), [])
    assert [s.source_sql for s in sts] == ['DELETE FROM "APP"."ACC" WHERE "ID" = 1', 'DELETE FROM "APP"."ACC" WHERE '
                                                                                    '"ID" = 2']
    sts, notes = triggers.statements(FakeSource([], {}, {}), tgt, scat, tcat, _ent("DELETE", []), [])
    assert sts == [] and "holds no row" in notes[0]


# ---------------------------------------------------------------- comparing

def test_values_by_nature_are_reduced_to_what_is_stable() -> None:
    f = {"t": {"columns": [("id", "number"), ("at", "date"), ("v", "number")],
               "inserted": [[1, "TS:2024-01-01 10:00:00", 5], [2, None, 6]], "deleted": [],
               "updated": [[3, "TS:2024-01-01 10:00:01", 7], [4, "TS:2020-01-01 00:00:00", 8]],
               "before": [[3, "TS:2020-01-01 00:00:00", 7], [4, "TS:2020-01-01 00:00:00", 9]]}}
    p = triggers._project(f, {("t", "at")})
    assert p["t"]["inserted"] == [[1, triggers.BY_NATURE_VALUE, 5], [2, None, 6]]
    assert p["t"]["updated"] == [[3, triggers.BY_NATURE_CHANGED, 7], [4, "TS:2020-01-01 00:00:00", 8]]


def _cap(changes: dict | None = None, error: str = "") -> Captured:
    if error:
        return Captured("x", {"kind": "error", "error": error})
    return Captured("x", {"kind": "value", "outputs": {}}, changes or {})


def test_a_stamp_on_one_side_only_is_a_difference_and_its_value_is_not() -> None:
    run = SimpleNamespace(table_names=lambda side, k: k[1])
    cols = [("id", "number"), ("touched", "date")]
    stamped = {("app", "t"): TableChanges(cols, updated=[([1, "TS:2020-01-01 00:00:00"], [1, "TS:2026-12-07 10:00:00"])])}
    stamped2 = {("app", "t"): TableChanges(cols, updated=[([1, "TS:2020-01-01 00:00:00"], [1, "TS:2026-12-07 10:00:05"])])}
    aside = {("t", "touched")}
    strict, _, _ = triggers._compare(_cap(stamped), _cap(stamped2), run, aside, None)
    assert strict == []
    strict, _, _ = triggers._compare(_cap(stamped), _cap({}), run, aside, None)
    assert strict and strict[0]["what"] == "a table written on the source only"


@pytest.mark.parametrize("a,b,same", [
    ("ORA-00001: unique constraint (APP.PK) violated", "UniqueViolation: duplicate key value", True),
    ("ORA-02292: integrity constraint violated - child record found", "ForeignKeyViolation: update or delete", True),
    ("ORA-20001: ORA-20001: no closing here ORA-06512: at line 3", "RaiseException: no closing here CONTEXT: x", True),
    ("ORA-20001: ORA-20001: no closing here ORA-06512: at line 3", "RaiseException: closing refused CONTEXT: x", False),
    ("ORA-20001: ORA-20001: no closing here", "UniqueViolation: duplicate key value", False),
    ("ORA-00001: unique constraint violated", "CheckViolation: new row violates check", False),
    ("ORA-01722: invalid number", "InvalidTextRepresentation: bad", True),
])
def test_errors_on_both_sides_agree_unless_their_classes_or_raised_messages_differ(a: str, b: str, same: bool) -> None:
    assert (triggers.errors_differ(a, b) == "") is same


def test_the_verdicts_of_a_table_and_an_event() -> None:
    assert NO_DIFFERENCE_STATEMENTS in AGREES and text(NO_DIFFERENCE_STATEMENTS, 4) == "NO DIFFERENCE IN 4 STATEMENTS"
    rec = {"by_nature": {"columns": []}}
    calls = [{"tid": "a1", "values_from": "update itself", "values": ["x"], "outcome": "same"},
             {"tid": "a2", "values_from": "update itself", "values": ["y"], "outcome": "error_both"}]
    triggers._verdict(rec, calls, 0.0, None)
    assert rec["verdict_text"] == "NO DIFFERENCE IN 2 STATEMENTS"
    rec = {"by_nature": {"columns": []}}
    calls.append({"tid": "d1", "values_from": "delete", "values": ["z"], "outcome": "differs",
                  "source": {}, "target": {}, "differences": [{"what": "changed rows"}]})
    triggers._verdict(rec, calls, 0.0, None)
    assert rec["verdict"] == "DIFFERENT EFFECTS" and "1 of 3 statements differ" in rec["reason"]
    assert rec["fingerprint"]["items"] == 1


def test_a_table_on_which_every_statement_failed_on_both_sides_is_not_in_agreement() -> None:
    def rec(*errors: tuple) -> dict:
        r: dict = {"kind": "trigger", "name": "t:insert", "by_nature": {"columns": []}}
        triggers._verdict(r, [{"tid": "a%d" % i, "values_from": "insert", "values": ["x"], "outcome": "same" if not a else "error_both",
                               "source": {"error": a}, "target": {"error": b}} for i, (a, b) in enumerate(errors)], 0.0, None)
        return r
    long, check = ("ORA-12899: too long", "StringDataRightTruncation: too long"), ("ORA-02290: check", "CheckViolation: check")
    got = rec(long, check, long)
    assert got["verdict"] == "CANNOT TELL" and got["reason"] == (
        "every statement failed on both sides; the commonest error on the source (2 of 3 statements): ORA-12899: too long; the "
        "commonest error on the target (2 of 3 statements): StringDataRightTruncation: too long; what stands behind the refusal was "
        "never run"), got
    assert rec(long, ("", ""))["verdict_text"] == "NO DIFFERENCE IN 2 STATEMENTS"
    raised = rec(long, ("ORA-20001: ORA-20001: closed ORA-06512: at", "RaiseException: closed CONTEXT: x"))
    assert raised["verdict"] == "CANNOT TELL" and raised["every_statement_failed"] == 2  # a RAISE of the trigger's own is a refusal too


def test_a_trigger_on_one_side_only_is_a_difference_of_its_own_kind() -> None:
    from sqlverify.verdicts import DIFFERS, ONE_SIDE_ONLY
    calls = [{"tid": "a1", "values_from": "update itself", "values": ["x"], "outcome": "same"}]
    rec = {"by_nature": {"columns": []}, "event": "update",
           "one_side_only": {"side": "source", "triggers": ["APP.T_BU"]}}
    triggers._verdict(rec, calls, 0.0, None)
    assert rec["verdict"] == ONE_SIDE_ONLY and ONE_SIDE_ONLY in DIFFERS
    assert rec["reason"].startswith("ONE SIDE ONLY: a trigger on the source (APP.T_BU) and none on the target fires "
                                    "on UPDATE") and "NO DIFFERENCE IN 1 STATEMENTS" in rec["reason"]
    assert rec["strict"]["verdict"] == ONE_SIDE_ONLY and rec["fingerprint"]["items"] == 1
    other = {"by_nature": {"columns": []}, "event": "update",
             "one_side_only": {"side": "source", "triggers": ["APP.T_BU", "APP.T_BU2"]}}
    triggers._verdict(other, calls, 0.0, None)
    assert other["fingerprint"]["sha256"] != rec["fingerprint"]["sha256"]  # another trigger: another fingerprint


# ---------------------------------------------------------------- the command line, reports and sign-off

def test_objects_triggers_needs_the_door(monkeypatch: pytest.MonkeyPatch, tmp_path: os.PathLike,
                                         capsys: pytest.CaptureFixture) -> None:
    monkeypatch.setattr(cli, "run", lambda *a: pytest.fail("nothing may run"))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--source", S, "--target", T, "--out", "o", "--objects", "triggers"]) == 2
    assert "--objects triggers needs --compare-effects" in capsys.readouterr().err


def _trigger_rec(verdict: str = "DIFFERENT EFFECTS") -> dict:
    return {"kind": "trigger", "name": "acc:update", "table": "acc", "event": "update", "compared_by": "statements",
            "source": "APP.ACC", "target": "app.acc", "verdict": verdict, "verdict_text": verdict,
            "reason": "1 of 1 statements differ", "triggers": {"source": [{"name": "APP.T", "timing": "AFTER",
                                                                           "level": "ROW"}], "target": [],
                                                                "pairs": [], "source_only": ["APP.T (AFTER UPDATE ROW)"],
                                                                "target_only": []},
            "one_sided": "no trigger on the target fires on UPDATE for this table",
            "calls": [{"tid": "a1", "values": ["UPDATE: sampled row 1 set to its own values"], "outcome": "differs",
                       "source_sql": "UPDATE a", "target_sql": "UPDATE b", "source": {}, "target": {},
                       "differences": [{"what": "a table written on the source only", "table": "audit",
                                        "rows": {"inserted": 1}, "example": {}}]}],
            "evidence": {"differing_calls": [], "one_sided_errors": []}, "tables_written": {"source": [], "target": []},
            "by_nature": {"columns": []}, "outcomes": {"differs": 1}}


def test_the_report_has_a_triggers_section_and_column() -> None:
    o = _trigger_rec()
    o["evidence"]["differing_calls"] = o["calls"]
    res = {"source": {"endpoint": "s", "version": "v"}, "target": {"endpoint": "t", "version": "v"}, "started": "x",
           "tool": {"version": "0"}, "objects": [o], "left_out": [{"kind": "trigger", "name": "acc:insert",
                                                                  "reason": "never run: COMMIT"}],
           "summary": {"verdicts": {"trigger": {"DIFFERENT EFFECTS": 1}}, "left_out": {"trigger": 1}, "differ": 1,
                       "same_with_type_change": 0}, "exit_code": 1, "settings": {},
           "triggers": {"sample_rows": 3, "limits": ["INSTEAD OF triggers on views: left out"], "one_sided": [
               {"table": "acc", "side": "source"}]}, "rows": {}}
    md = report.markdown(res)
    assert "| verdict | views | functions | procedures | triggers (table and event) | meaning |" in md
    assert "| DIFFERENT EFFECTS | 0 | 0 | 0 | 1 |" in md
    assert "## Triggers (1 tables and events compared, 1 left out)" in md
    assert "Without a counterpart of the same timing and level: source APP.T (AFTER UPDATE ROW)" in md
    assert "Tables with a trigger on one side only (compared all the same): acc (source)." in md
    assert "a table written on the source only: audit" in md


def test_an_acceptance_entry_and_a_previous_report_take_triggers(tmp_path: os.PathLike) -> None:
    p = os.path.join(str(tmp_path), "a.toml")
    with open(p, "w", encoding="utf-8") as f:
        f.write('[[accept]]\nobject = "acc:update"\nkind = "trigger"\nreason = "known"\nby = "me"\n')
    acc = acceptance.load(p)
    assert acc.entries[0].kind == "trigger"
    import json
    rp = os.path.join(str(tmp_path), "report.json")
    with open(rp, "w", encoding="utf-8") as f:
        json.dump({"tool": {"name": "sqlverify"}, "objects": [_trigger_rec()], "settings": {}}, f)
    prev = history.load(rp)
    assert prev.to_recheck("trigger", "acc:update")


def test_the_reacher_reads_a_trigger_s_new_columns_by_nature_under_its_table() -> None:
    k = ("app", "orders")
    cat = _cat("APP", {"ORDERS": [("ID", "NUMBER")], "AUD": [("ID", "NUMBER")]},
               [_trig("T", k, "BEFORE", "INSERT", text_="BEGIN :NEW.id := ord_seq.NEXTVAL; :NEW.at := SYSDATE; END;")])
    r = effects.Reacher(SimpleNamespace(engine="postgres"), cat)
    info = r.read("INSERT INTO app.orders (x) VALUES (1);", "app")
    assert info["nature"][k] == {"id", "at"}


def test_the_readme_says_how_triggers_are_compared() -> None:
    flat = " ".join(README.split())
    assert "## Triggers" in README
    assert "`--objects triggers`" in flat or "triggers" in flat
    assert "NO DIFFERENCE IN n STATEMENTS" in flat
    assert "sample of %d rows" % triggers.SAMPLE_ROWS in flat or "%d rows of each table" % triggers.SAMPLE_ROWS in flat


def test_an_insert_leaves_every_column_filled_by_nature_to_the_engine() -> None:
    """A stamp that a trigger or a default writes is left out of the INSERT, as an application leaves it: a side that
    does not supply it then shows NULL (or fails), which is a difference."""
    scat, tcat = _cats_acc()
    tcat.facts[("app", "acc")].defaults["a"] = "now()"
    src = FakeSource(ROWS, {}, {"ID": {"dec": "41"}})
    tgt = PostgresEngine.__new__(PostgresEngine)
    e = _ent("INSERT", [], {("app", "acc"): {"bal"}})
    e.t_nature = {("app", "acc"): {"a"}}
    sts, _ = triggers.statements(src, tgt, scat, tcat, e, [])
    head = sts[0].source_sql.split("VALUES")[0]
    assert '"BAL"' not in head and '"A"' not in head and '"ID"' in head and sts[0].supplied == ["a", "bal"]


def test_a_trigger_that_stamps_the_session_s_login_feeds_a_value_by_nature() -> None:
    k = ("app", "acc")
    scat = _cat("APP", {"ACC": [("ID", "NUMBER"), ("BY", "VARCHAR2")]},
                [_trig("ACC_BU", k, "BEFORE", "UPDATE", text_="BEGIN :NEW.by := USER; END;")], {"ACC": ["ID"]})
    tcat = _cat("app", {"acc": [("id", "numeric"), ("by", "text")]},
                [_trig("acc_bu", k, "BEFORE", "UPDATE", text_="BEGIN NEW.by := current_user; RETURN NEW; END",
                       schema="app")], {"acc": ["id"]})
    p = _plan(scat, tcat)
    assert p.entries[0].s_nature[k] == {"by"} and p.entries[0].t_nature[k] == {"by"}
    # a routine's own text is read as before: the login is not a value by nature there
    r = effects.Reacher(SimpleNamespace(engine="postgres"), scat)
    assert r.read("BEGIN p_who := USER; END;", "app", out_params=["p_who"])["nature"].get("", set()) == set()


# ---------------------------------------------------------------- fix round: the row as a function's arguments

def test_the_columns_row_triggers_read_or_set() -> None:
    k = ("app", "t")
    ora = _trig("T_BIU", k, "BEFORE", "INSERT OR UPDATE", text_="TRIGGER t_biu BEFORE INSERT OR UPDATE ON t "
                "REFERENCING NEW AS n OLD AS o FOR EACH ROW BEGIN :n.name := TRIM(:n.name); IF :o.code = 'X' THEN "
                "NULL; END IF; END;")
    pg = _trig("t_biu", k, "BEFORE", "UPDATE", text_="BEGIN NEW.note := upper(NEW.note); RETURN NEW; END",
               schema="app")
    stmt = _trig("T_S", k, "AFTER", "UPDATE", "STATEMENT", text_="BEGIN INSERT INTO log VALUES (1); END;")
    cols = ["id", "name", "code", "note", "other"]
    assert triggers.row_columns([ora, pg, stmt], "UPDATE", cols) == ["name", "code", "note"]
    assert triggers.row_columns([ora, pg], "INSERT", cols) == ["name", "code"]
    assert triggers.row_columns([stmt], "UPDATE", cols) == []


def test_the_literals_a_trigger_compares_a_column_with() -> None:
    t = _trig("T", ("app", "t"), "BEFORE", "UPDATE", text_="BEGIN IF :NEW.state IN ('OPEN', 'HOLD') THEN NULL; END IF;"
              " IF :NEW.qty > 10 THEN NULL; END IF; :NEW.code := REPLACE(:NEW.code, '-', ''); END;")
    got = triggers.text_values([t], "UPDATE", ["state", "qty", "code"], {"state": "text", "qty": "number",
                                                                         "code": "text"})
    assert [v for v, _ in got["state"] if _ == triggers.LITERAL_LABEL] == ["OPEN", "HOLD"]
    assert {"dec": "10"} in [v for v, _ in got["qty"]]
    assert ("-", triggers.SEARCH_LABEL) in got["code"]


def test_rows_are_chosen_for_variety_in_the_columns_read() -> None:
    rows = [[1, "A", 5], [2, "A", 5], [3, "A", None], [4, "b", 5], [5, "A", 5]]
    assert [r[0] for r in triggers.choose_rows(rows, [1, 2])] == [1, 3, 4]
    assert [r[0] for r in triggers.choose_rows(rows, [])] == [1, 2, 3]


def test_the_values_a_column_takes_and_what_both_sides_can_hold() -> None:
    sc, tc = Column("NAME", "VARCHAR2(6)"), Column("name", "character varying(6)")
    src = FakeSource([], {}, {})
    src.rows = [["Zed"], ["Ann"]]
    facts = TableFacts(not_null={"name"})
    vals = triggers.column_values(src, '"APP"."T"', sc, tc, "oracle", "postgres", facts, None, [["Brian"]], 0,
                                  [("OPEN", triggers.LITERAL_LABEL)])
    got = [v for v, _ in vals]
    assert None not in got  # NOT NULL on one side
    assert "" not in got  # Oracle stores an empty string as NULL: not tried
    assert " " in got and "brian" in got and "BRIAN" in got and "BrIaN" in got and "OPEN" in got
    assert "  Brian" not in got and "Brian  " not in got  # longer than 6 characters
    assert "Zed" in got and len(got) <= triggers.MAX_VALUES_PER_COLUMN
    n_s, n_t = Column("QTY", "NUMBER(4,0)"), Column("qty", "integer")
    nums = [v for v, _ in triggers.column_values(src, "q", n_s, n_t, "oracle", "postgres", None, None, [[None]], 0,
                                                 [({"dec": "0.5"}, "x")])]
    assert None in nums and {"dec": "9999"} in nums and {"dec": "-1"} in nums and {"dec": "0.5"} not in nums
    d_s, d_t = Column("D", "DATE"), Column("d", "date")
    days = [v for v, _ in triggers.column_values(src, "q", d_s, d_t, "oracle", "postgres", None, None, [[None]], 0,
                                                 [])]
    assert "TS:2021-06-15 13:45:30" not in days and "TS:2024-02-29 00:00:00" in days  # a date without a time


def test_updates_and_inserts_vary_the_columns_the_triggers_read_within_the_bounds() -> None:
    scat, tcat = _cats_acc()
    src = FakeSource(ROWS, {"NAME": "zz"}, {"ID": {"dec": "41"}})
    tgt = PostgresEngine.__new__(PostgresEngine)
    e = _ent("UPDATE", [])
    sts, _ = triggers.statements(src, tgt, scat, tcat, e, [], ["name", "bal"], {"name": [("OPEN", "lit")]})
    varied = [s for s in sts if s.tid.startswith("v")]
    assert varied and varied[0].label.startswith("UPDATE: sampled row 1, name set to")
    assert any("'OPEN'" in s.source_sql for s in varied) and any("trailing blanks" in s.label for s in varied)
    assert len(sts) <= triggers.MAX_STATEMENTS
    e = _ent("INSERT", [])
    sts, _ = triggers.statements(src, tgt, scat, tcat, e, [], ["name"], {})
    ins = [s for s in sts if s.tid.startswith("w")]
    assert ins and all(s.source_sql.startswith('INSERT INTO "APP"."ACC"') for s in ins)
    assert any("name set to NULL" in s.label for s in ins)
    e = _ent("DELETE", [])
    sts, _ = triggers.statements(src, tgt, scat, tcat, e, [], ["name"], {})
    assert all(s.tid.startswith("d") for s in sts)  # a delete is not varied: its rows are chosen for variety


# ---------------------------------------------------------------- Oracle conditional compilation in a trigger's reach

# an Oracle trigger body with conditional compilation ($if $$flag $then ... $else ... $end) that calls a package
# procedure and a standalone procedure without parentheses; the package commits in an autonomous transaction. In
# Oracle text $$name is an inquiry directive, never a PostgreSQL dollar quote: every branch is read (as 0.3.0 did)
CC_TRIGGER = """BEGIN
  $if $$prefs_check $then
    :new.pref_type := upper(:new.pref_type);
  $end
  logger.null_global_contexts;
  lg_touch;
  $if $$currently_installing is null or not $$currently_installing $then
    logger.log_pref(:new.pref_name);
  $elsif $$prefs_quiet $then
    NULL;
  $else
    :new.pref_name := upper(:new.pref_name);
  $end
END;"""
CC_PACKAGE = """PACKAGE logger AS
  PROCEDURE null_global_contexts;
  PROCEDURE log_pref(p IN VARCHAR2);
END logger;
PACKAGE BODY logger AS
  PROCEDURE save(p IN VARCHAR2) IS
    l_unit VARCHAR2(30) := $$plsql_unit;
    PRAGMA AUTONOMOUS_TRANSACTION;
  BEGIN
    $if $$no_op $then
      NULL;
    $else
      INSERT INTO logger_logs (text) VALUES (p || l_unit);
      COMMIT;
    $end
  END save;
  PROCEDURE null_global_contexts IS
  BEGIN
    $if $$no_op $then NULL; $else save('reset'); $end
  END null_global_contexts;
  PROCEDURE log_pref(p IN VARCHAR2) IS
  BEGIN
    save(p);
  END log_pref;
END logger;"""


def _cc_cats() -> tuple[Catalog, Catalog]:
    k = ("app", "logger_prefs")
    trig = _trig("BIU_LOGGER_PREFS", k, "BEFORE", "INSERT OR UPDATE", text_=CC_TRIGGER)
    scat = _cat("APP", {"LOGGER_PREFS": [("PREF_NAME", "VARCHAR2(255)"), ("PREF_TYPE", "VARCHAR2(30)")],
                        "LOGGER_LOGS": [("TEXT", "VARCHAR2(4000)")]}, [trig], {"LOGGER_PREFS": ["PREF_NAME"]})
    scat.units = {"logger": CC_PACKAGE,
                  "lg_touch": "PROCEDURE lg_touch IS BEGIN $if $$debug $then NULL; $end UPDATE logger_logs SET "
                              "text = text; END;"}
    tcat = _cat("app", {"logger_prefs": [("pref_name", "varchar(255)"), ("pref_type", "varchar(30)")],
                        "logger_logs": [("text", "varchar(4000)")]}, [], {"logger_prefs": ["pref_name"]})
    return scat, tcat


def test_a_trigger_with_conditional_compilation_reaches_the_package_it_calls_and_is_never_run() -> None:
    scat, tcat = _cc_cats()
    k = ("app", "logger_prefs")
    info = effects.Reacher(SimpleNamespace(engine="oracle"), scat).read(
        triggers._statement_text(scat, k, "INSERT"), "app", fires={k: scat.triggers})
    labels = [lab for lab, _ in info["texts"]]
    assert "unit LOGGER" in labels and "unit LG_TOUCH" in labels, labels
    for why in ("COMMIT (unit LOGGER)", "an autonomous transaction (unit LOGGER)"):
        assert why in info["forbidden"], info["forbidden"]
    p = _plan(scat, tcat)
    assert not p.entries
    lo = {x["name"]: x["reason"] for x in p.left_out}
    for ev in ("insert", "update"):
        r = lo["logger_prefs:%s" % ev]
        assert r.startswith("never run: a trigger it fires") and "source: COMMIT (unit LOGGER)" in r and \
            "source: an autonomous transaction (unit LOGGER)" in r, r


def test_oracle_inquiry_directives_are_no_dollar_quotes_and_postgresql_ones_still_are() -> None:
    from sqlverify import writes
    from sqlverify.sources import Units, clean, direct_reasons
    # Oracle: every branch of the conditional compilation is read, whatever $$name stands between
    c = clean(CC_PACKAGE)
    assert "commit" in c and "insert into logger_logs" in c and "$$plsql_unit" in c
    assert direct_reasons(CC_PACKAGE, "oracle") == ["INSERT", "COMMIT", "an autonomous transaction"]
    assert "COMMIT" in writes.forbidden(CC_PACKAGE, "oracle")
    assert Units({"logger": CC_PACKAGE, "lg_touch": "x"}, "oracle").calls(CC_TRIGGER) == ["logger", "lg_touch"]
    for engine in ("db2", "mssql"):
        assert "commit" in clean("BEGIN x := $$a; COMMIT; y := $$b; END", engine)
    # PostgreSQL: a dollar-quoted literal is emptied, a routine's body read as code, as the last round made it
    pg = "BEGIN v := $q$it's$q$; DELETE FROM app.log WHERE msg = $$commit$$; END"
    assert direct_reasons(pg, "postgres") == ["DELETE"] and "'s" not in clean(pg, "postgres")


@pytest.mark.parametrize("parents,verdict,same,alike,told", [
    ((("app", "p"), ("app", "p")), "NO DIFFERENCE IN n STATEMENTS", 3, True, True),
    ((("app", "p"), ("app", "p")), "NO DIFFERENCE IN n STATEMENTS", -3, True, False),  # none of the three changed a row of p0 on both sides
    ((("app", "p"), ("app", "p")), "NO DIFFERENCE IN n STATEMENTS", 3, False, False),  # failed with another error on one side
    ((("app", "p"), ("app", "p")), "NO DIFFERENCE IN n STATEMENTS", 0, True, False),
    ((("app", "p"), ("app", "p")), "DIFFERENT EFFECTS", 3, True, False), ((("app", "p"), ()), "NO DIFFERENCE IN n STATEMENTS", 3, True, False)])
def test_a_partition_whose_triggers_its_table_compares_is_told_there(parents: tuple, verdict: str, same: int, alike: bool,
                                                                       told: bool) -> None:
    def trig(table: str, parent: tuple = ()) -> Trigger:
        return Trigger("app", "tr", ("app", table), "AFTER", "INSERT", "ROW", parent=parent)
    top = triggers.Entry("p:insert", "p", "INSERT", ("app", "p"), ("app", "p"), [trig("p")], [trig("p")])
    part = triggers.Entry("p0:insert", "p0", "INSERT", ("app", "p0"), ("app", "p0"), [trig("p0", parents[0])], [trig("p0", parents[1])])
    objects = [{"name": "p:insert", "verdict": verdict, "outcomes": {"same": abs(same), "error_both": 1}, "reason": "x",
                "_partitions": [({("app", "p1")}, {("app", "p1")}), ({("app", "p0")}, {("app", "p0")} if same > 0 else set())] if same else []},
               {"name": "p0:insert", "verdict": "CANNOT TELL", "outcomes": {"error_both": 4}, "reason": "y", "every_statement_failed": 4,
                "failed_alike": alike}]
    triggers.told_by_parents(objects, [top, part])
    assert "_partitions" not in objects[0]
    assert ("every_statement_failed" not in objects[1]) is told and (objects[0].get("same_on_partitions") == ["p0:insert"]) is told
