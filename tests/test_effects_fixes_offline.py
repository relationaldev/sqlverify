"""Four faults of the first part of phase 3, offline. A1: a REF CURSOR (an OUT parameter or a result) may be the rows
a set-returning function returns, and OUT parameters the columns of the row it returns; never paired on a guess.
A2: --plan-only lists the standalone procedures paired, with the door's state. A3: procedures on one side only are
in Unmatched objects. A4: on Oracle a sequence moved when the session's own CURRVAL changed, not by LAST_NUMBER alone."""
from __future__ import annotations

from types import SimpleNamespace

from sqlverify import effects, packages, report, runner
from sqlverify.capture import Captured
from sqlverify.engines.base import Catalog, Function, Param
from sqlverify.match import pair


def _ora_proc(name: str, params: list) -> Function:
    return Function("APP", name, params, "", "", "plsql", True, False, "", "procedure")


def _pg_fn(name: str, params: list, cols: list, setof: bool = True) -> Function:
    f = Function("app", name, [p for p in params], "record", "", "plpgsql", True, setof, "1", "function")
    f.all_params = list(params) + [Param(c, t, "TABLE") for c, t in cols]  # type: ignore[attr-defined]
    return f


# ---------------------------------------------------------------- A1

def test_a1_a_cursor_out_parameter_is_the_rows_a_set_returning_function_returns() -> None:
    sp = [Param("P_CUST", "NUMBER", "IN"), Param("P_CUR", "REF CURSOR", "OUT")]
    tf = _pg_fn("cust_orders", [Param("p_cust", "numeric", "IN")], [("id", "numeric"), ("amount", "numeric")])
    shapes = effects.port_shapes(sp, "", tf, "postgres")
    assert [s for s, _ in shapes] == [effects.CURSOR_IS_ROWS]
    rp = effects.RPair("cust_orders", "procedure", effects.EFFECTS,
                       effects.Side(_ora_proc("CUST_ORDERS", sp), sp, engine="oracle"),
                       effects.Side(tf, effects.all_params(tf, "postgres"), "record", rows=True, engine="postgres"))
    assert effects.plan_outputs(rp) == ""
    assert rp.outputs == [("p_cur", "p_cur", "rows")] and rp.inputs == [(0, 0)]
    assert "REF CURSOR parameter p_cur is the rows the target returns" in rp.pairing_note


def test_a1_a_package_procedure_pairs_with_the_set_returning_function() -> None:
    s = _ora_proc("CUST_ORDERS", [Param("P_CUST", "NUMBER", "IN"), Param("P_CUR", "REF CURSOR", "OUT")])
    s.package = "PKG"
    tf = _pg_fn("cust_orders", [Param("p_cust", "numeric", "IN")], [("id", "numeric")])
    got = packages._pair_procedure(s, [s], [tf], "postgres")
    assert got[1] is tf and got[2] == ""
    other = _pg_fn("cust_orders", [Param("p_cust", "numeric", "IN")], [("id", "numeric"), ("x", "numeric")])
    got = packages._pair_procedure(s, [s], [tf, other], "postgres")
    assert got[1] is None and "fit its 2 parameters in different ways" in got[2]


def test_a1_out_parameters_are_the_columns_of_the_returned_row() -> None:
    sp = [Param("P_ID", "NUMBER", "IN"), Param("P_NAME", "VARCHAR2", "OUT"), Param("P_TOTAL", "NUMBER", "OUT")]
    tf = _pg_fn("cust_info", [Param("p_id", "numeric", "IN")], [("total", "numeric"), ("name", "text")])
    rp = effects.RPair("cust_info", "procedure", effects.EFFECTS,
                       effects.Side(_ora_proc("CUST_INFO", sp), sp, engine="oracle"),
                       effects.Side(tf, effects.all_params(tf, "postgres"), "record", rows=True, engine="postgres"))
    assert effects.plan_outputs(rp) == ""
    assert rp.outputs == [("p_name", "p_name", "column:name:0"), ("p_total", "p_total", "column:total:1")]
    assert "are the columns of the one row the target returns" in rp.pairing_note
    one = {"rows": {"columns": [("total", "numeric"), ("name", "text")], "rows": [[{"dec": "5"}, "Ann"]]}}
    assert effects._column_of_row(one, "column:name:0") == {"value": "Ann", "type": "text"}
    two = {"rows": {"columns": [("total", "numeric")], "rows": [[1], [2]]}}
    assert effects._column_of_row(two, "column:total:0")["value"] == "(2 rows returned, not one)"
    run = SimpleNamespace(table_names=lambda side, k: "%s.%s" % k)
    cp_s = Captured("x", {"kind": "value", "outputs": {"p_name": {"value": "Ann", "type": "varchar2"},
                                                      "p_total": {"value": {"dec": "5"}, "type": "number"}}})
    cp_t = Captured("y", {"kind": "value", "outputs": one})
    fs, ft = effects.facets(rp, cp_s, "source", run), effects.facets(rp, cp_t, "target", run)
    assert fs["out"]["p_name"]["value"] == ft["out"]["p_name"]["value"] == "Ann"
    assert ft["out"]["p_total"]["value"] == {"dec": "5"}


def test_a1_the_out_parameters_must_match_the_named_columns_in_number() -> None:
    sp = [Param("P_ID", "NUMBER", "IN"), Param("P_NAME", "VARCHAR2", "OUT"), Param("P_TOTAL", "NUMBER", "OUT")]
    tf = _pg_fn("cust_info", [Param("p_id", "numeric", "IN")], [("name", "text")])
    assert effects.port_shapes(sp, "", tf, "postgres") == []


def test_a1_a_cursor_result_of_a_function_is_the_rows_too() -> None:
    sp = [Param("P_CUST", "NUMBER", "IN")]
    tf = _pg_fn("cust_orders", [Param("p_cust", "numeric", "IN")], [("id", "numeric")])
    assert [s for s, _ in effects.port_shapes(sp, "REF CURSOR", tf, "postgres")] == [effects.CURSOR_IS_ROWS]
    sp2 = [Param("P_CUST", "NUMBER", "IN"), Param("P_LIMIT", "NUMBER", "IN")]
    assert effects.port_shapes(sp2, "REF CURSOR", tf, "postgres") == []  # the inputs do not correspond


def test_a1_standalone_two_candidates_that_fit_are_a_doubt() -> None:
    s = _ora_proc("P", [Param("P_CUST", "NUMBER", "IN"), Param("P_CUR", "REF CURSOR", "OUT")])
    a = _pg_fn("p", [Param("p_cust", "numeric", "IN")], [("id", "numeric")])
    b = _pg_fn("p", [Param("p_cust", "numeric", "IN")], [("id", "numeric"), ("y", "numeric")])
    sf, tf, why = effects._one_pair([s], [a, b], "oracle", "postgres", every=True)
    assert sf is None and "cannot be paired without doubt" in why
    sf, tf, why = effects._one_pair([s], [a], "oracle", "postgres", every=True)
    assert tf is a


# ---------------------------------------------------------------- A2 and A3

def _cats() -> tuple[Catalog, Catalog]:
    s = Catalog(schemas=["APP"])
    s.functions += [_ora_proc("P_ONE", [Param("P_A", "NUMBER")]), _ora_proc("P_GONE", [])]
    t = Catalog(schemas=["app"])
    t.functions += [Function("app", "p_one", [Param("p_a", "numeric")], "", "", "plpgsql", True, False, "1",
                             "procedure"),
                    Function("app", "p_new", [], "", "", "plpgsql", True, False, "2", "procedure")]
    return s, t


def test_a2_plan_only_lists_each_standalone_procedure_pair_with_the_door() -> None:
    s, t = _cats()
    pp = effects.pair_procedures("oracle", "postgres", s, t, pair([], [], ["APP"], ["app"]), {}, None,
                                 apply_mapping=False)
    procs = {"pairs": pp["pairs"], "source_only": ["p_gone"], "target_only": pp["target_only"], "door": False}
    empty = pair([], [], ["APP"], ["app"])
    rows = runner._pair_list(empty, empty, None, s, t, None, procs)
    assert rows == [{"kind": "procedure", "name": "p_one", "source": "APP.P_ONE", "target": "app.p_one (a procedure)",
                     "how": "same name; " + runner.DOOR_SHUT}]
    procs["door"] = True
    assert runner._pair_list(empty, empty, None, s, t, None, procs)[0]["how"].endswith(runner.DOOR_OPEN)
    md = "\n".join(report._pairs({"pairing": {"objects": rows}}))
    assert "| procedure | APP.P_ONE | app.p_one (a procedure) |" in md


def test_a3_procedures_on_one_side_only_are_unmatched_objects() -> None:
    s, t = _cats()
    empty = pair([], [], ["APP"], ["app"])
    um = runner._unmatched(empty, empty, empty, t, None, {"source_only": ["p_gone"], "target_only": ["p_new"],
                                                         "t_taken": set()})
    assert {"kind": "procedure", "name": "p_new", "nearest": None} in um["target_only"] or \
        any(x["kind"] == "procedure" and x["name"] == "p_new" for x in um["target_only"])
    assert any(x["kind"] == "procedure" and x["name"] == "p_gone" for x in um["source_only"])
    # a target function that phase 3 paired with a source procedure is not unmatched
    f = Function("app", "p_fn", [], "integer", "", "plpgsql", True, False, "3", "function")
    t.functions.append(f)
    um = runner._unmatched(empty, empty, empty, t, None, {"source_only": [], "target_only": [], "t_taken": {f.key}})
    assert not any(x["name"] == "app.p_fn" for x in um["target_only"])


def test_a3_without_the_door_unmatched_is_as_before() -> None:
    s, t = _cats()
    empty = pair([], [], ["APP"], ["app"])
    um = runner._unmatched(empty, empty, empty, t, None)
    assert not any(x["kind"] == "procedure" for x in um["source_only"] + um["target_only"])


# ---------------------------------------------------------------- A4

def test_a4_oracle_a_sequence_moved_by_the_sessions_own_currval() -> None:
    m = effects.sequence_moved
    assert m({"last_number": "21", "currval": None}, {"last_number": "21", "currval": "1"}) == "exact"
    assert m({"last_number": "21", "currval": "1"}, {"last_number": "21", "currval": "2"}) == "exact"
    assert m({"last_number": "21", "currval": "2"}, {"last_number": "21", "currval": "2"}) == ""
    # the high-water mark moved, but this session took nothing: another session, or the cache aged out
    assert m({"last_number": "21", "currval": "2"}, {"last_number": "41", "currval": "2"}) == ""
    assert m({"last_number": "21", "currval": None}, {"last_number": "41", "currval": None}) == ""
    # the session was lost: LAST_NUMBER decides, and the record says it is inexact
    assert m({"last_number": "21", "currval": "2"}, {"last_number": "41", "currval": None}).startswith("LAST_NUMBER")
    assert m({"last_number": "21", "currval": "?"}, {"last_number": "41", "currval": "?"}).endswith("not be read")
    assert m({"last_value": "3"}, {"last_value": "4"}) == "exact"  # PostgreSQL
    assert m({"last_value": "3"}, {"last_value": "3"}) == ""


# ---------------------------------------------------------------- fix round: arguments of the routines of phase 3

def test_a_parameter_compared_with_a_column_in_the_texts_takes_its_values() -> None:
    from sqlverify import functions
    cols = {("app", "events"): [("ID", "NUMBER(10)"), ("HAPPENED", "DATE"), ("LABEL", "VARCHAR2(20)")],
            ("app", "other"): [("HAPPENED", "DATE")]}
    texts = ["OPEN p_cur FOR SELECT id FROM events WHERE TRUNC(happened) = TRUNC(p_day) AND label LIKE p_like;",
             "SELECT e.id FROM events e WHERE e.happened = p_day::date"]
    got = functions.compared_columns(texts, ["P_DAY", "P_LIKE", "P_N"], ["date", "text", "number"], cols, "oracle")
    assert got == {0: [(("app", "events"), "HAPPENED")], 1: [(("app", "events"), "LABEL")]}


def test_the_calls_of_a_routine_are_shared_among_the_sources_of_their_values() -> None:
    from sqlverify import functions
    tool = [{"tid": "e%d" % i, "values_from": functions.ORIGIN_TOOL} for i in range(60)]
    days = [{"tid": "e%d" % (60 + i), "values_from": functions.ORIGIN_DATA_DAY} for i in range(6)]
    lits = [{"tid": "e%d" % (66 + i), "values_from": functions.ORIGIN_LITERAL} for i in range(3)]
    unfit = [{"tid": "n0", "values_from": functions.ORIGIN_TOOL}]
    got = effects.choose_tuples(tool + days + lits + unfit, effects.EFFECTS)
    made = [t for t in got if not t["tid"].startswith("n")]
    assert len(made) == effects.MAX_EFFECT_CALLS
    assert all(t in made for t in days + lits)  # the days of the data, made last, are not cut off by the cap
    assert got[-1]["tid"] == "n0" and [t["tid"] for t in made] == sorted([t["tid"] for t in made],
                                                                         key=lambda x: int(x[1:]))
    assert effects.choose_tuples(tool, effects.OUTPUTS) == tool


# ---------------------------------------------------------------- without the door: procedures and triggers listed

def test_without_the_door_every_procedure_is_listed_by_its_door_name() -> None:
    s, t = _cats()
    eng_s, eng_t = SimpleNamespace(engine="oracle"), SimpleNamespace(engine="postgres")
    res: dict = {"left_out": [], "not_selected": []}
    runner._procedures_without_door(eng_s, eng_t, s, t, pair([], [], ["APP"], ["app"]), None, {}, None,
                                    runner.Settings(), res)
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    assert left["p_one"] == "a procedure: " + runner.NO_DOOR
    assert left["p_gone"].startswith("no counterpart on the target; a procedure is " + runner.NO_DOOR)
    assert "--compare-effects, --source-is-a-copy and --target-is-a-copy" in runner.NO_DOOR
    res2: dict = {"left_out": [], "not_selected": []}
    runner._procedures_without_door(eng_s, eng_t, s, t, pair([], [], ["APP"], ["app"]), None, {}, None,
                                    runner.Settings(exclude=["one"]), res2)
    assert "p_one" not in {x["name"] for x in res2["left_out"]}  # --exclude still applies


def test_without_the_door_a_failed_trigger_catalog_read_costs_nothing_else() -> None:
    class Broken:
        engine = "oracle"
        supports_effects = True

        def effects_catalog(self, cat: Catalog) -> None:
            raise RuntimeError("ORA-00942: table or view does not exist")
    s, t = _cats()
    res: dict = {"left_out": [], "could_not": []}
    runner._triggers_without_door(Broken(), Broken(), s, t, t, runner.Settings(), res, None, set())
    assert res["left_out"] == [] and "ORA-00942" in res["could_not"][0]
    res = {"left_out": [], "could_not": []}  # an engine whose triggers are not read: nothing, as before
    runner._triggers_without_door(SimpleNamespace(engine="mssql"), Broken(), s, t, t, runner.Settings(), res, None,
                                  set())
    assert res == {"left_out": [], "could_not": []}
