"""Phase 3 without a server: the door (the two options), the reading of routine texts (writes, what is never called,
columns fed by nature), the PL/SQL block of a call, the mapping of parameters and outputs, the capture of changed rows
and the guard, the verdicts of routines compared by their effects, and their place in the reports and the sign-off."""
from __future__ import annotations

import json
import os
import re

import pytest

from sqlverify import capture, cli, effects, history, report, writes
from sqlverify.engines.base import Function, Param, Result, TransactionEscaped
from sqlverify.engines.oracle import OracleEngine, plsql_block, plsql_type
from sqlverify.verdicts import AGREES, DIFFERENT_EFFECTS, DIFFERS, NO_DIFFERENCE, text

S, T = "oracle://A@h:1521/S", "postgresql://a@h:5432/d"


# ---------------------------------------------------------------- the door

@pytest.mark.parametrize("extra", [["--compare-effects"], ["--compare-effects", "--source-is-a-copy"],
                                   ["--compare-effects", "--target-is-a-copy"], ["--effects-max-rows", "10"],
                                   ["--copy-rows"], ["--copy-rows", "--source-is-a-copy"],
                                   ["--copy-rows", "--plan-only"], ["--objects", "views,procedures"],
                                   ["--source-is-a-copy", "--target-is-a-copy", "--effects-max-rows", "10"]])
def test_one_option_without_the_other_stops_with_exit_code_2(extra: list, monkeypatch: pytest.MonkeyPatch,
                                                              tmp_path: os.PathLike,
                                                              capsys: pytest.CaptureFixture) -> None:
    called = []
    monkeypatch.setattr(cli, "run", lambda *a: called.append(a))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--source", S, "--target", T, "--out", "out"] + extra) == 2
    assert not called, "nothing may connect when the door is half open"
    err = capsys.readouterr().err
    assert "--compare-effects" in err or "--copy-rows" in err
    if "--compare-effects" in extra or "--copy-rows" in extra:
        assert "cut off from mail, database links, jobs" in err and "never production" in err


def test_the_three_options_open_the_door_and_add_procedures(monkeypatch: pytest.MonkeyPatch, tmp_path: os.PathLike) -> None:
    seen = {}

    def fake(src: object, tgt: object, s: object) -> dict:
        seen["s"] = s
        return {"summary": {"compared": {}, "differ": 0}, "left_out": [], "exit_code": 0, "objects": []}
    monkeypatch.setattr(cli, "run", fake)
    monkeypatch.setattr(cli.report, "write_json", lambda r, p: None)
    monkeypatch.setattr(cli.report, "markdown", lambda r: "")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--source", S, "--target", T, "--out", "o", "--compare-effects", "--source-is-a-copy",
                     "--target-is-a-copy"]) == 0
    assert seen["s"].effects is True and seen["s"].objects == ("views", "functions", "procedures", "triggers")
    assert seen["s"].effects_max_rows == cli.EFFECTS_MAX_ROWS
    assert cli.main(["--source", S, "--target", T, "--out", "o"]) == 0
    assert seen["s"].effects is False and seen["s"].objects == ("views", "functions") and not seen["s"].copies
    assert cli.main(["--source", S, "--target", T, "--out", "o", "--source-is-a-copy"]) == 0
    assert not seen["s"].copies and seen["s"].command.endswith(" --out o --source-is-a-copy --target-is-a-copy")
    assert cli.main(["--source", S, "--target", T, "--out", "o", "--source-is-a-copy", "--target-is-a-copy"]) == 0
    assert seen["s"].copies and seen["s"].effects is False


def test_without_the_door_the_settings_say_so() -> None:
    from sqlverify.runner import Settings
    assert Settings().effects is False


# ---------------------------------------------------------------- reading the texts

def test_written_tables() -> None:
    txt = """PROCEDURE p IS BEGIN
      INSERT INTO orders (id) VALUES (1);
      UPDATE app.customers c SET credit = 0 WHERE id = 1;
      DELETE FROM order_lines WHERE 1 = 0;
      DELETE big_t WHERE id = 3;
      MERGE INTO stock s USING dual ON (1 = 1) WHEN MATCHED THEN UPDATE SET qty = 1;
      v_list.DELETE;  -- a collection method, not a table
      SELECT a INTO v_a FROM t FOR UPDATE;
      INSERT ALL INTO a1 VALUES (1) INTO a2 VALUES (2) SELECT * FROM dual;
      INSERT INTO remote_t@far_link VALUES (1);
    END;"""
    assert writes.written(txt) == ["orders", "remote_t@far_link", "a1", "a2", "app.customers", "order_lines",
                                   "big_t", "stock"]


def test_written_ignores_the_header_of_a_trigger() -> None:
    txt = "TRIGGER t BEFORE INSERT OR UPDATE OR DELETE ON orders FOR EACH ROW BEGIN :NEW.x := 1; END;"
    assert writes.written(txt) == []


@pytest.mark.parametrize("text,engine,found", [
    ("BEGIN INSERT INTO t VALUES (1); COMMIT; END;", "oracle", "COMMIT"),
    ("BEGIN ROLLBACK; END;", "oracle", "ROLLBACK (it ends the transaction)"),
    ("DECLARE PRAGMA AUTONOMOUS_TRANSACTION; BEGIN NULL; END;", "oracle", "an autonomous transaction"),
    ("BEGIN TRUNCATE TABLE marker; END;", "postgres", "TRUNCATE (DDL)"),
    ("BEGIN CREATE TABLE x (a int); END;", "postgres", "DDL"),
    ("BEGIN EXECUTE IMMEDIATE 'DROP TABLE t'; END;", "oracle",
     "dynamic SQL of a fixed text ('DROP TABLE t'): the text is a literal of the source, yet the tool does not read a "
     "statement given as text (what it changes, whether it ends the transaction), so it is left out all the same"),
    ("BEGIN EXECUTE IMMEDIATE 'DELETE FROM ' || p_t; END;", "oracle",
     "dynamic SQL (what it runs is built at run time and cannot be read)"),
    ("BEGIN ALTER SESSION SET NLS_DATE_FORMAT = 'YYYY'; END;", "oracle",
     "ALTER SESSION (a setting the rollback does not undo)"),
    ("BEGIN PERFORM dblink_exec('x', 'y'); END;", "postgres",
     "a call to another database (dblink), which acts outside the transaction"),
    ("BEGIN COPY marker TO PROGRAM 'cat'; END;", "postgres",
     "COPY to or from a file or a program of the server, which acts outside the transaction"),
])
def test_never_called(text: str, engine: str, found: str) -> None:
    assert found in writes.forbidden(text, engine)


@pytest.mark.parametrize("text", [
    "BEGIN SAVEPOINT a; UPDATE t SET x = 1; ROLLBACK TO a; END;",
    "BEGIN UPDATE t SET x = 1; EXCEPTION WHEN OTHERS THEN ROLLBACK TO SAVEPOINT a; RAISE; END;",
    "BEGIN INSERT INTO t VALUES (s.NEXTVAL, SYSDATE); DELETE FROM u; END;",
    "BEGIN v := 'COMMIT'; -- COMMIT in a comment\n END;",
])
def test_allowed_inside_a_rolled_back_transaction(text: str) -> None:
    assert writes.forbidden(text, "oracle") == []


def test_columns_fed_by_nature() -> None:
    txt = """BEGIN
      INSERT INTO orders (id, customer_id, created, note) VALUES (ord_seq.NEXTVAL, p_c, SYSDATE, 'x');
      UPDATE customers SET touched = CURRENT_TIMESTAMP, credit = p_credit WHERE id = p_c;
      p_when := SYSTIMESTAMP;
      SELECT dbms_random.value INTO p_luck FROM dual;
    END;"""
    got = writes.fed_by_nature(txt, out_params=["p_when", "p_luck", "p_other"])
    assert got == {"orders": {"id", "created"}, "customers": {"touched"}, "": {"p_when", "p_luck"}}
    trig = "BEGIN :NEW.created := SYSDATE; :NEW.n := 1; SELECT aud_seq.NEXTVAL INTO :NEW.id FROM dual; END;"
    assert writes.fed_by_nature(trig, "app.orders") == {"app.orders": {"created", "id"}}
    assert writes.default_by_nature("nextval('aud_seq'::regclass)") and writes.default_by_nature("sysdate")
    assert not writes.default_by_nature("'open'")


# ---------------------------------------------------------------- the PL/SQL block of a call

class _Ora(OracleEngine):
    def __init__(self) -> None:  # no connection: only the text of the block is built
        pass


def test_plsql_block_of_a_procedure_with_out_in_out_and_a_cursor() -> None:
    fn = Function("APP", "P", [], "", package="PKG")
    params = [Param("p_id", "NUMBER", "IN"), Param("p_name", "VARCHAR2", "IN/OUT"), Param("p_old", "VARCHAR2", "OUT"),
              Param("p_cur", "REF CURSOR", "OUT"), Param("p_ok", "PL/SQL BOOLEAN", "OUT")]
    text, outs = plsql_block(_Ora(), fn, params, [{"dec": "4"}, "Ada", None, None, None], "")
    assert '"APP"."PKG"."P"(P_ID => 4, P_NAME => v2, P_OLD => v3, P_CUR => v4, P_OK => v5)' in text
    assert "v2 VARCHAR2(32767) := 'Ada';" in text and "v4 SYS_REFCURSOR;" in text and "v5 BOOLEAN;" in text
    assert ":o5 := CASE WHEN v5 THEN 1 WHEN NOT v5 THEN 0 END;" in text
    assert outs == [("o2", "p_name", "text"), ("o3", "p_old", "text"), ("o4", "p_cur", "cursor"),
                    ("o5", "p_ok", "boolean")]


def test_plsql_block_of_a_function_and_its_null_and_boolean_arguments() -> None:
    fn = Function("APP", "F", [], "VARCHAR2")
    text, outs = plsql_block(_Ora(), fn, [Param("p_a", "VARCHAR2", "IN"), Param("p_b", "BOOLEAN", "IN")],
                             [None, True], "VARCHAR2")
    assert 'vr := "APP"."F"(P_A => NULL, P_B => TRUE);' in text and ":r := vr;" in text
    assert outs == [("r", "return", "text")]


def test_types_a_block_cannot_hold_leave_the_routine_out() -> None:
    assert plsql_type("PL/SQL RECORD") is None and plsql_type("TABLE (PKG.T)") is None
    with pytest.raises(ValueError):
        plsql_block(_Ora(), Function("A", "P", [], ""), [Param("r", "PL/SQL RECORD", "OUT")], [None], "")


# ---------------------------------------------------------------- parameters and outputs

def _side(fn: Function, params: list, returns: str = "", rows: bool = False) -> effects.Side:
    return effects.Side(fn, params, returns, rows=rows)


def test_parameters_mapped_by_name_then_by_position() -> None:
    sp = [Param("p_customer", "NUMBER", "IN"), Param("p_amount", "NUMBER", "IN"), Param("p_id", "NUMBER", "OUT")]
    tp = [Param("amount", "numeric", "IN"), Param("customer", "numeric", "IN"), Param("id", "numeric", "OUT")]
    m, how, why = effects.map_params(sp, tp)
    assert (m, how, why) == ([(0, 1), (1, 0), (2, 2)], "by name", "")
    m, how, _ = effects.map_params(sp, [Param("a", "x"), Param("b", "x"), Param("c", "x", "OUT")])
    assert how == "by position" and m == [(0, 0), (1, 1), (2, 2)]


def test_a_procedure_ported_as_a_function_with_out_parameters() -> None:
    sp = [Param("p_c", "NUMBER", "IN"), Param("p_id", "NUMBER", "OUT"), Param("p_status", "VARCHAR2", "OUT")]
    tp = [Param("p_c", "numeric", "IN"), Param("p_id", "numeric", "OUT"), Param("p_status", "varchar", "OUT")]
    rp = effects.RPair("add", "procedure", effects.EFFECTS, _side(Function("A", "ADD", [], "", kind="procedure"), sp),
                       _side(Function("a", "add", [], "record"), tp))
    assert effects.plan_outputs(rp) == ""
    assert rp.inputs == [(0, 0)] and rp.outputs == [("p_id", "p_id", "p_id"), ("p_status", "p_status", "p_status")]


def test_one_out_parameter_ported_as_the_result_and_a_cursor_as_rows() -> None:
    sp = [Param("p_c", "NUMBER", "IN"), Param("p_cur", "REF CURSOR", "OUT")]
    tp = [Param("p_c", "numeric", "IN")]
    rp = effects.RPair("orders", "procedure", effects.EFFECTS,
                       _side(Function("A", "O", [], "", kind="procedure"), sp),
                       _side(Function("a", "o", [], "record", returns_set=True), tp, "record", rows=True))
    assert effects.plan_outputs(rp) == ""
    assert rp.outputs == [("p_cur", "p_cur", "rows")]


def test_a_function_result_ported_as_one_more_out_parameter() -> None:
    sp = [Param("p_full", "VARCHAR2", "IN"), Param("p_first", "VARCHAR2", "OUT")]
    tp = [Param("p_full", "varchar", "IN"), Param("p_first", "varchar", "OUT"), Param("p_last", "varchar", "OUT")]
    rp = effects.RPair("np", "function", effects.OUTPUTS, _side(Function("A", "NP", [], "VARCHAR2"), sp, "VARCHAR2"),
                       _side(Function("a", "np", [], "record"), tp))
    assert effects.plan_outputs(rp) == ""
    assert ("return", "return", "p_last") in rp.outputs and ("p_first", "p_first", "p_first") in rp.outputs


def test_modes_that_do_not_correspond_are_not_paired() -> None:
    rp = effects.RPair("x", "procedure", effects.EFFECTS,
                       _side(Function("A", "X", [], "", kind="procedure"), [Param("p", "NUMBER", "OUT")]),
                       _side(Function("a", "x", [], "", kind="procedure"), [Param("p", "numeric", "IN")]))
    assert "OUT on the source" in effects.plan_outputs(rp)


# ---------------------------------------------------------------- capture: changed rows and the guard

COLS = [("ID", "number"), ("V", "varchar2(10)")]


def test_changed_rows_by_primary_key() -> None:
    before = [[{"dec": "1"}, "a"], [{"dec": "2"}, "b"], [{"dec": "3"}, "c"]]
    after = [[{"dec": "1"}, "a"], [{"dec": "2"}, "B"], [{"dec": "4"}, "d"]]
    ch = capture.diff(COLS, before, after, ["ID"])
    assert ch.by_key and ch.inserted == [[{"dec": "4"}, "d"]] and ch.deleted == [[{"dec": "3"}, "c"]]
    assert ch.updated == [([{"dec": "2"}, "b"], [{"dec": "2"}, "B"])]


def test_changed_rows_without_a_key_are_a_multiset() -> None:
    before = [["a", 1], ["a", 1], ["b", 2]]
    after = [["a", 1], ["b", 3]]
    ch = capture.diff([("X", "t"), ("Y", "n")], before, after, [])
    assert not ch.by_key and ch.inserted == [["b", 3]] and sorted(ch.deleted) == [["a", 1], ["b", 2]]


class FakeEngine:
    """An engine that runs nothing: its transaction id is a counter, and an action may 'commit' (move it)."""
    engine = "oracle"

    def __init__(self) -> None:
        self.txid, self.rolled_back, self.rows = 0, 0, [[{"dec": "1"}, "a"]]

    def qname(self, schema: str, name: str) -> str:
        return "%s.%s" % (schema, name)

    def run(self, sql: str) -> Result:
        return Result([("C", "number")], [[{"dec": str(len(self.rows))}]])

    def effects_begin(self, timeout_s: int, write: bool = True) -> str:
        self.txid += 1
        self.snapshot = [list(r) for r in self.rows]
        return str(self.txid)

    def effects_txid(self) -> str | None:
        return str(self.txid)

    def effects_exec(self, sql: str, max_rows: int | None = None) -> Result:
        return Result(list(COLS), [list(r) for r in self.rows])

    def effects_rollback(self) -> None:
        self.rolled_back += 1
        self.rows = self.snapshot


def test_capture_reads_changed_rows_and_rolls_back() -> None:
    eng = FakeEngine()
    cap = capture.Capturer(eng, "source", 10)  # type: ignore[arg-type]
    spec = capture.TableSpec(("app", "t"), "APP", "T", ["ID"])

    def action() -> tuple[str, dict]:
        eng.rows.append([{"dec": "2"}, "b"])
        return "CALL p()", {"kind": "value", "outputs": {}}
    got = cap.run("procedure p", action, [spec])
    assert got.changes[("app", "t")].inserted == [[{"dec": "2"}, "b"]]
    assert eng.rolled_back == 1 and eng.rows == [[{"dec": "1"}, "a"]]
    assert cap.count(spec) == 1


def test_the_guard_stops_at_a_routine_that_left_the_transaction() -> None:
    eng = FakeEngine()
    cap = capture.Capturer(eng, "target", 10)  # type: ignore[arg-type]

    def commits() -> tuple[str, dict]:
        eng.txid += 1  # what a COMMIT followed by a new transaction looks like
        return "CALL p_commits()", {"kind": "value", "outputs": {}}
    with pytest.raises(TransactionEscaped) as e:
        cap.run("procedure p_commits(1)", commits, [])
    assert "procedure p_commits(1) on the target" in str(e.value) and eng.rolled_back == 1


def test_no_table_is_read_when_the_door_is_closed() -> None:
    cap = capture.Capturer(FakeEngine(), "source", 10, write=False)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        cap.run("x", lambda: ("", {"kind": "value"}), [capture.TableSpec(("a", "t"), "A", "T")])


# ---------------------------------------------------------------- verdicts, reports, sign-off

def test_the_verdicts_of_effects() -> None:
    assert NO_DIFFERENCE in AGREES and DIFFERENT_EFFECTS in DIFFERS
    assert text(NO_DIFFERENCE, 12) == "NO DIFFERENCE IN 12 CALLS"


def test_a_routine_compared_by_its_effects_with_no_difference_is_no_difference_never_same() -> None:
    """Release 0.3.0 (L1): a routine compared by its effects, none of whose calls differs, is NO DIFFERENCE IN n CALLS
    (as a function is), the entry saying how it was compared; a table and event, NO DIFFERENCE IN n STATEMENTS. The
    meaning says that no difference was found in what was tried and that the routine is not shown to be the same."""
    from sqlverify import triggers, verdicts
    fn = Function("APP", "SET_WINDOW", [Param("P_WINDOW", "NUMBER")], "", kind="procedure")
    side = effects.Side(fn, list(fn.params))
    rp = effects.RPair("set_window", "procedure", effects.EFFECTS, side, side)
    c = {"tid": "e0", "origin": "edge", "values_from": "a fixed value of the tool", "values": [1], "outcome": "same",
         "source": {"digest": "a"}, "target": {"digest": "a"}, "source_sql": "s", "target_sql": "t",
         "_observed": True}
    rec = {"kind": "procedure", "compared_by": "effects"}
    effects._verdict(rec, rp, [c], 0.0, None)
    assert rec["verdict"] == NO_DIFFERENCE and rec["verdict_text"] == "NO DIFFERENCE IN 1 CALLS", rec
    assert rec["reason"].startswith("1 call: 1 with no difference found in their effects"), rec["reason"]
    assert verdicts.text(verdicts.NO_DIFFERENCE_STATEMENTS, 3) == "NO DIFFERENCE IN 3 STATEMENTS"
    assert verdicts.NO_DIFFERENCE_STATEMENTS in AGREES
    for v in (NO_DIFFERENCE, verdicts.NO_DIFFERENCE_STATEMENTS):
        assert "no difference was found" in report.MEANING[v] and "not shown to be the same" in \
            report.MEANING[v].replace("not shown to do the same", "not shown to be the same"), report.MEANING[v]
    res = _res([dict(_rec(NO_DIFFERENCE), reason=rec["reason"], outcomes={"same": 1})])
    md, js = report.markdown(res), json.dumps(res)
    assert "### set_credit (procedure): NO DIFFERENCE IN 1 CALLS" in md and "Compared by" in md
    assert res["exit_code"] == 0 and res["summary"]["verdicts"]["procedure"] == {NO_DIFFERENCE: 1}
    assert "| NO DIFFERENCE IN n CALLS | 0 | 0 | 1 |" in md
    for text_ in (md, js, triggers.__doc__, effects.__doc__):
        assert not re.search(r"SAME\sEFFECTS", text_), text_


def test_no_former_verdict_name_is_left_in_the_tree() -> None:
    """The former names of the two verdicts are told only where the history is: CHANGELOG.md and
    docs/HOW_IT_WAS_CHECKED.md."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    found = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith(".") and x not in ("__pycache__", "build", "venv")
                   and not x.endswith(".egg-info")]
        for f in files:
            p = os.path.join(d, f)
            rel = os.path.relpath(p, root)
            if rel in ("CHANGELOG.md", os.path.join("docs", "HOW_IT_WAS_CHECKED.md")):
                continue
            try:
                with open(p, encoding="utf-8") as fh:
                    if re.search(r"SAME\sEFFECTS", fh.read()):
                        found.append(rel)
            except (UnicodeDecodeError, OSError):
                continue
    assert not found, found


def _rec(verdict: str, kind: str = "procedure") -> dict:
    call = {"tid": "e1", "origin": "edge", "values_from": "a fixed value of the tool", "values": [{"dec": "1"}],
            "source_sql": "DECLARE ... BEGIN \"APP\".\"SET_CREDIT\"(P_C => 1); END;",
            "target_sql": "CALL app.set_credit(CAST('1' AS numeric))",
            "source": {"changed rows": {"customers": {"updated": 1}}, "digest": "a"},
            "target": {"changed rows": {"customers": {"updated": 1}}, "digest": "b"}, "outcome": "differs",
            "differences": [{"what": "changed rows", "table": "customers", "columns": ["change", "ID", "CREDIT"],
                             "rows": [1, 1], "differing_columns": ["CREDIT"],
                             "only_source": [["updated", {"dec": "1"}, {"dec": "0.5"}]],
                             "only_target": [["updated", {"dec": "1"}, {"dec": "1"}]],
                             "pairs": [{"source": ["updated", {"dec": "1"}, {"dec": "0.5"}],
                                        "target": ["updated", {"dec": "1"}, {"dec": "1"}], "columns": ["CREDIT"]}]}]}
    return {"kind": kind, "name": "set_credit", "source": "APP.SET_CREDIT", "target": "app.set_credit",
            "compared_by": "effects", "verdict": verdict, "verdict_text": text(verdict, 1),
            "reason": "1 of 1 calls differ (changed rows 1)", "params": [["p_c", "NUMBER", "IN"]],
            "target_params": [["p_c", "numeric", "IN"]], "outputs_compared": [], "returns": ["", ""],
            "tables_written": {"source": ["APP.CUSTOMERS"], "target": ["app3.customers"]},
            "by_nature": {"outputs": [], "returned_columns": [], "columns": ["orders.created"],
                          "why": {"orders.created": "it changed between two runs of the same call on the source"}},
            "calls": [call], "outcomes": {"differs": 1}, "evidence": {"differing_calls": [call]},
            "fingerprint": {"sha256": "x", "items": 1}, "strict": {"verdict": verdict}, "agree_only_under": {}}


def _res(objs: list) -> dict:
    from sqlverify.runner import _summarise
    res = {"tool": {"name": "sqlverify", "version": "x"}, "started": "s", "finished": "f", "settings": {
        "objects": ["views", "functions", "procedures"]}, "objects": objs, "left_out": [], "could_not": [],
           "source": {"endpoint": "s", "version": "v", "session": {}}, "target": {"endpoint": "t", "version": "v",
                                                                                   "session": {}},
           "rows": {"mode": "verified", "summary": {}, "tables": []},
           "effects": {"door": True, "max_rows": 100000, "sequences_moved": [
               {"side": "source", "sequence": "APP.ORD_SEQ", "before": {"last_number": "1", "currval": None},
                "after": {"last_number": "21", "currval": "2"}, "by": ["add_order"]}]}}
    _summarise(res)
    return res


def test_the_report_shows_a_procedure_and_what_differs() -> None:
    res = _res([_rec(DIFFERENT_EFFECTS)])
    assert res["exit_code"] == 1 and res["summary"]["compared"] == {"procedure": 1}
    md = report.markdown(res)
    assert "### set_credit (procedure): DIFFERENT EFFECTS" in md
    assert "changed rows in customers" in md and "CREDIT: source 0.5, target 1" in md
    assert "| verdict | views | functions | procedures | meaning |" in md
    assert "### Sequences that moved (1)" in md and "APP.ORD_SEQ" in md
    assert "Set aside as values that differ by nature (not compared): orders.created" in md
    line = cli.summary_line(res, "out")
    assert "1 procedures compared; 1 differ" in line


def test_a_report_without_phase_3_keeps_its_old_table_of_verdicts() -> None:
    res = _res([])
    res.pop("effects")
    md = report.markdown(res)
    assert "| verdict | views | functions | meaning |" in md and "EFFECTS" not in md


def test_since_the_last_run_and_acceptance_know_procedures(tmp_path: os.PathLike) -> None:
    from sqlverify import acceptance, signoff
    from sqlverify.runner import Settings
    before = _rec(DIFFERENT_EFFECTS)
    p = os.path.join(str(tmp_path), "report.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(_res([before]), f)
    prev = history.load(p)
    now = _rec(NO_DIFFERENCE)
    now.pop("fingerprint")
    res = _res([now])
    cmpd = history.compare(prev, res)
    assert [(r["kind"], r["name"], r["category"]) for r in cmpd["objects"]] == [("procedure", "set_credit", "FIXED")]
    a = os.path.join(str(tmp_path), "accept.toml")
    with open(a, "w", encoding="utf-8") as f:
        f.write('[[accept]]\nobject = "set_credit"\nkind = "procedure"\nreason = "known"\nby = "the dba"\n')
    acc = acceptance.load(a)
    res2 = _res([_rec(DIFFERENT_EFFECTS)])
    signoff.finish(res2, Settings(objects=("views", "functions", "procedures"), acceptance=acc))
    assert res2["exit_code"] == 0 and res2["objects"][0]["accepted"]["reason"] == "known"
    assert res2["signoff"]["clean"] is True
