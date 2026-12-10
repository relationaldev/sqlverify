"""Fifth round, without a server: numbers inside the ranges the code accepts and at one decimal more than its declared
scales (J1), text at the sizes of the character columns a routine writes, bytes against characters (J2), and the
package variables a routine reads that only another routine sets (J3)."""
from __future__ import annotations

import decimal

from sqlverify import effects, functions, lengths, scales, triggers
from sqlverify.engines.base import Catalog, Column, Function, Package, Param
from sqlverify.verdicts import NO_ERROR_ONE_SIDE

D = decimal.Decimal


def _shown(vals: list) -> list:
    return [(str(v), label) for v, label in vals]


# ---------------------------------------------------------------- J1

def test_values_strictly_inside_a_compared_range_and_at_a_scale() -> None:
    rng = scales.ranges([D("0"), D("0.5"), D("0")])
    assert rng == [(D("0"), D("0.5"))]
    vals = _shown(scales.values(rng, [2], None))
    assert vals == [
        ("0.25", "the midpoint of 0 and 0.5, which the text compares it with"),
        ("0.2", "1 decimal, strictly between 0 and 0.5"),
        ("0.186", "3 decimals, strictly between 0 and 0.5"),
        ("0.18568", "5 decimals, strictly between 0 and 0.5"),
        ("0.194", "3 decimals, one more than the declared scale 2 (rounds down)"),
        ("0.195", "3 decimals, one more than the declared scale 2 (rounds up)"),
        # 0.3.0 (L3): long decimals too, after the others
        ("0.18567895678956789568", "20 decimals, strictly between 0 and 0.5"),
        ("0.185678956789567895678956789568", "30 decimals, strictly between 0 and 0.5")]
    assert all(D("0") < D(v) < D("0.5") for v, _ in vals)
    # no range: next to a value from the data; the long decimals (0.3.0, L3) after
    assert [v for v, _ in _shown(scales.values([], [0], D("12.7")))] == [
        "13.4", "13.5", "12.37135791357913579136", "12.371357913579135791357913579136"]


def test_the_scales_that_differ_between_the_sides_come_first() -> None:
    src = ["PROCEDURE p(p_rate NUMBER) IS l_x NUMBER(12,4); BEGIN NULL; END;"]
    tgt = ["DECLARE l_rate numeric(5,2); l_x numeric(12,4); BEGIN NULL; END"]
    assert scales.declared_scales(src, tgt) == [2, 4]


def test_a_procedure_gets_the_numbers_in_its_tuples() -> None:
    fp = functions.FnPair("apply_rate", Function("APP", "APPLY_RATE", [Param("P_RATE", "NUMBER")], "",
                                                 "IF p_rate <= 0 OR p_rate >= 0.5 THEN RAISE_APPLICATION_ERROR(-20001, 'x'); "
                                                 "END IF;", kind="procedure"),
                          Function("app", "apply_rate", [Param("p_rate", "numeric")], "",
                                   "DECLARE l_rate numeric(5,2) := p_rate; BEGIN IF p_rate <= 0 OR p_rate >= 0.5 THEN "
                                   "RAISE EXCEPTION 'x'; END IF; END", kind="procedure"))
    consts = [[("n", "0"), ("n", "0.5")]]
    out = functions._number_tuples(fp, ["number"], consts, [{"dec": "1"}], [functions.ORIGIN_TOOL], None, None, None)
    vals = [t[0][0]["dec"] for t in out]
    assert "0.195" in vals and "0.194" in vals and "0.25" in vals
    assert all(t[2] == [functions.ORIGIN_NUMBER] for t in out)
    assert functions.ORIGIN_NUMBER in functions.TURNS


# ---------------------------------------------------------------- J2

def test_the_sizes_of_the_columns_a_routine_writes() -> None:
    cols = [("VARCHAR2(10)", "oracle"), ("VARCHAR2(30 CHAR)", "oracle"), ("NVARCHAR2(8)", "oracle"),
            ("character varying(10)", "postgres"), ("NUMBER(5,2)", "oracle")]
    assert lengths.column_sizes(cols) == [(8, "char"), (10, "byte"), (30, "char")]
    vals = [(lengths.short(v), label) for v, label in lengths.values(lengths.merge_sizes(lengths.column_sizes(cols)),
                                                                       bytes_counted=True)]
    assert ("éééééé", "6 two-byte characters (12 bytes, more than the declared 10)") in vals
    sizes_first = [label for _, label in vals]
    assert sizes_first.index("6 two-byte characters (12 bytes, more than the declared 10)") < \
        sizes_first.index("4000 one-byte characters (a boundary of a call path)")


def test_a_trigger_table_column_at_its_declared_size() -> None:
    vals = triggers.size_values(Column("NOTE", "VARCHAR2(10)"), Column("note", "character varying(10)"), "oracle",
                                "postgres")
    assert [(lengths.short(v) if len(v) > 64 else v, label) for v, label in vals] == [
        ("a" * 10, "10 one-byte characters (the source column's declared size)"),
        # 0.3.0, N1: the multi-byte value next to the one-byte values of its size
        ("é" * 6, "6 two-byte characters (12 bytes, more than the source column's declared size of 10 bytes)"),
        ("a" * 11, "11 one-byte characters (the source column's declared size + 1)")]


# ---------------------------------------------------------------- J3

SPEC = "CREATE OR REPLACE PACKAGE inv_pkg AS g_rate NUMBER; g_tax NUMBER := 0.2; PROCEDURE init; " \
       "PROCEDURE bill(p_id NUMBER); END;"
BODY = """CREATE OR REPLACE PACKAGE BODY inv_pkg AS
  PROCEDURE init IS BEGIN g_rate := 0.1; END;
  PROCEDURE bill(p_id NUMBER) IS BEGIN UPDATE t SET amount = amount * g_rate * g_tax WHERE id = p_id; END;
END;"""


def test_the_package_variables_read_that_only_another_routine_sets() -> None:
    cat = Catalog(schemas=["APP"])
    cat.packages[("app", "inv_pkg")] = Package("APP", "INV_PKG", SPEC, BODY)
    own = "PROCEDURE bill(p_id NUMBER) IS BEGIN UPDATE t SET amount = amount * g_rate * g_tax WHERE id = p_id; END;"
    # g_tax has an initial value; g_rate only init sets
    assert effects.state_read_unset("oracle", [("its own text", own)], cat, "INV_PKG") == ["INV_PKG.G_RATE"]
    assert effects.state_read_unset("oracle", [("its own text", own)], cat, "INV_PKG",
                                    written=["INV_PKG.G_RATE"]) == []
    pg = "BEGIN UPDATE t SET amount = amount * current_setting('inv_pkg.g_rate')::numeric WHERE id = p_id; END"
    assert effects.state_read_unset("postgres", [("its own text", pg)], Catalog(schemas=[])) == ["inv_pkg.g_rate"]
    rec = {"package_state_read": {"source": ["INV_PKG.G_RATE"], "target": ["inv_pkg.g_rate"]}}
    assert functions.state_read_text(rec) == (
        "; it reads package variables that another routine sets (source INV_PKG.G_RATE; target inv_pkg.g_rate): it "
        "was called in a fresh session state, so its behaviour after a set-up call was not compared")
    assert NO_ERROR_ONE_SIDE  # the weaker verdict of round three is untouched by J3


def test_the_numeric_declarations_the_cause_table_compares() -> None:
    # (precision, scale) of each numeric type declared with a precision, texts and column types alike, each once
    assert scales.declarations(["DECLARE l_rate numeric(5,2) := p_rate; -- numeric(9,9) in a comment",
                                "NUMBER(10)", "NUMBER", "numeric(5, 2)"]) == [(5, 2), (10, 0)]


# ---------------------------------------------------------------- 0.3.0, L2: numbers at the edges of the number types

def _fp_num(src_type: str = "NUMBER", tgt_type: str = "numeric") -> functions.FnPair:
    return functions.FnPair("set_amount", Function("APP", "SET_AMOUNT", [Param("P_ID", "NUMBER"),
                                                                          Param("P_AMOUNT", src_type)], "", "",
                                                    kind="procedure"),
                            Function("app", "set_amount", [Param("p_id", "numeric"), Param("p_amount", tgt_type)], "",
                                     "", kind="procedure"))


def test_numbers_at_the_edges_are_a_source_of_their_own_in_turns() -> None:
    vals = [v for v, _ in functions.NUMBER_EDGES]
    mx = functions.NUMBER_MAX
    assert D(mx) < D("1e126") and functions.significant_digits(D(mx)) == 38
    for x in (mx, "1e-130", "1e-40", "1e38", "1e39", "1e40", "1e125", "1e126", "1e-131"):
        assert x in vals and "-" + x in vals
    # 1E126 and 1E-131, beyond Oracle's NUMBER, first (not_fit there: they take no call), then those both hold
    assert vals[:4] == ["1e126", "-1e126", "1e-131", "-1e-131"] and vals[4:8] == [mx, "-" + mx, "1e-130", "-1e-130"]
    assert all(functions.both_hold([functions.dec(v)]) for v in vals)  # at most 38 significant digits each
    out = functions.edge_tuples(_fp_num(), ["number", "number"], [{"dec": "1"}, {"dec": "5"}],
                                [functions.ORIGIN_DATA, functions.ORIGIN_DATA])
    assert len(out) == 36 and all(functions.ORIGIN_EDGE in t[2] for t in out)
    assert out[8][1] == "P_ID = %s (the largest number Oracle's NUMBER holds)" % mx
    assert out[9][1].startswith("P_AMOUNT = " + mx) and out[9][0][0] == {"dec": "1"}
    assert functions.call_origin(out[0][2]) == functions.ORIGIN_EDGE
    assert functions.ORIGIN_EDGE in functions.ORIGINS and functions.ORIGIN_EDGE in functions.TURNS
    # a routine compared by its effects: the source takes its turn inside the 40 calls
    tuples = [{"tid": "d%d" % i, "values": [{"dec": str(i)}], "values_from": functions.ORIGIN_DATA,
               "origin": "data"} for i in range(40)] + \
        [{"tid": "e%d" % i, "values": t[0], "values_from": functions.ORIGIN_EDGE, "origin": "number edge"}
         for i, t in enumerate(out)]
    chosen = effects.choose_tuples(tuples, effects.EFFECTS)
    assert len(chosen) == effects.MAX_EFFECT_CALLS
    assert sum(t["values_from"] == functions.ORIGIN_EDGE for t in chosen) == 20


def test_the_edges_reach_oracle_as_it_reads_them_and_do_not_fit_narrow_types() -> None:
    from sqlverify.engines.oracle import OracleEngine, exponent_literal
    from sqlverify.engines.postgres import PostgresEngine
    ora = OracleEngine.__new__(OracleEngine)
    pg = PostgresEngine.__new__(PostgresEngine)
    big, tiny = functions.dec("1e126"), functions.dec("1e-131")
    # 0.000...1 written in 131 decimals is misread by Oracle (-9E-129): such numbers are written as 1E-131
    assert ora.literal(big, Param("P", "NUMBER")) == "1E126"
    assert ora.literal(tiny, Param("P", "NUMBER")) == "1E-131"
    mx = functions.dec(functions.NUMBER_MAX)
    assert ora.literal(mx, Param("P", "NUMBER")) == "9." + "9" * 37 + "E125"
    # 0.3.0, M1: a number that Oracle's number type cannot hold is no value of the parameter's domain: not_fit
    assert ora.fits(big, Param("P", "NUMBER")) == "more than this side's number type holds (NUMBER holds magnitudes " \
                                                  "below 1E126)"
    assert ora.fits(functions.dec("-1e126"), Param("P", "FLOAT")).startswith("more than this side's number type")
    assert ora.fits(tiny, Param("P", "NUMBER")) == "less than this side's number type holds (NUMBER holds no " \
                                                   "magnitude below 1E-130 but zero)"
    assert ora.fits(mx, Param("P", "NUMBER")) == "" and ora.fits(functions.dec("1e-130"), Param("P", "NUMBER")) == ""
    fp = _fp_num()
    nf = functions.fit_problems(ora, pg, fp, [{"dec": "1"}, big])
    assert [(x["side"], x["why"][:44]) for x in nf] == [("source", "more than the source's number type holds (NU")]
    assert functions.fit_problems(ora, pg, fp, [{"dec": "1"}, mx]) == []
    assert pg.fits(functions.dec("1e131072"), Param("p", "numeric")).startswith("more than this side's number type")
    assert ora.literal(functions.dec("-1e40"), Param("P", "NUMBER")) == "-1E40"
    assert ora.literal(functions.dec("1e38"), Param("P", "NUMBER")) == "1" + "0" * 38  # within 38: as digits
    assert ora.literal(functions.dec("123.25"), Param("P", "NUMBER")) == "123.25" and exponent_literal("0.5") == ""
    assert pg.literal(big, Param("p", "numeric")) == "CAST('1%s' AS numeric)" % ("0" * 126)
    assert pg.fits(big, Param("p", "numeric")) == ""
    assert ora.fits(big, Param("P", "BINARY_DOUBLE")).startswith("a number beyond what a NUMBER literal holds")
    assert ora.fits(functions.dec("1e-40"), Param("P", "BINARY_DOUBLE")) == ""
    assert pg.fits(functions.dec("1e39"), Param("p", "real")) == "outside the range of real"
    assert pg.fits(functions.dec("1e38"), Param("p", "real")) == ""
    assert pg.fits(big, Param("p", "double precision")) == ""
    assert pg.fits(big, Param("p", "bigint")) == "outside the range of bigint"
    assert ora.fits(big, Param("P", "PLS_INTEGER")) == "outside the range of PLS_INTEGER"


def _edge_call(tid: str, outcome: str, edge: bool, source: object = None, target: object = None) -> dict:
    c = {"tid": tid, "origin": "number edge" if edge else "edge",
         "values_from": functions.ORIGIN_EDGE if edge else functions.ORIGIN_TOOL,
         "values": [{"dec": "1"}, {"dec": "1" + "0" * 125} if edge else {"dec": "7"}],
         "source": source if source is not None else {"digest": "a"},
         "target": target if target is not None else {"digest": "a"},
         "source_sql": "BEGIN \"APP\".\"SET_AMOUNT\"(1, %s); END;" % ("1E125" if edge else "7"),
         "target_sql": "CALL app.set_amount(1, 1)", "outcome": outcome, "_observed": True}
    if outcome == "differs":
        c["differences"] = [{"what": "changed rows", "table": "acc", "columns": ["change", "V"], "rows": [1, 1],
                             "differing_columns": ["V"], "pairs": [{"source": ["updated", {"dec": "0"}],
                                                                    "target": ["updated", {"dec": "1"}],
                                                                    "columns": ["V"]}]}]
    return c


def _edge_rp() -> effects.RPair:
    fp = _fp_num()
    side = effects.Side(fp.src, list(fp.src.params))
    rp = effects.RPair("set_amount", "procedure", effects.EFFECTS, side, effects.Side(fp.tgt, list(fp.tgt.params)))
    rp.fp = fp
    return rp


def test_the_flag_when_only_calls_at_the_edges_differ() -> None:
    from sqlverify import report
    from sqlverify.tolerance import Rules
    err = {"error": "ORA-01426: numeric overflow\nORA-06512: at \"APP.SET_AMOUNT\", line 3"}
    calls = [_edge_call("e0", "same", False), _edge_call("e1", "same", False),
             _edge_call("e2", "error_source", True, err, {"digest": "b"})]
    rec = {"kind": "procedure", "compared_by": "effects"}
    effects._verdict(rec, _edge_rp(), calls, 0.0, None)
    assert rec["verdict"] == "ERROR ON ONE SIDE" and rec["differs_only_at_number_edges"] is True
    assert functions.EDGES_ONLY in rec["reason"] and rec["strict"]["differs_only_at_number_edges"] is True
    # a difference elsewhere: no flag
    rec2 = {"kind": "procedure", "compared_by": "effects"}
    effects._verdict(rec2, _edge_rp(), calls + [_edge_call("e3", "differs", False)], 0.0, None)
    assert rec2["verdict"] == "DIFFERENT EFFECTS" and "differs_only_at_number_edges" not in rec2
    # the rule sets the calls at the edges aside: the verdict rests on the others
    rec3 = {"kind": "procedure", "compared_by": "effects"}
    effects._verdict(rec3, _edge_rp(), [dict(c) for c in calls], 0.0, Rules(number_edges_set_aside=True))
    assert rec3["verdict"] == "NO DIFFERENCE IN n CALLS" and rec3["n"] == 2, rec3["reason"]
    assert "1 more call set aside under the rule number_edges_set_aside: it passes a number at the edges of the " \
           "engines' number types and is not in agreement" in rec3["reason"], rec3["reason"]
    assert rec3["strict"]["verdict"] == "ERROR ON ONE SIDE" and rec3["agree_only_under"] == {
        "number_edges_set_aside": 1}
    assert rec3["strict"]["differs_only_at_number_edges"] is True  # the strict reading keeps its flag
    assert rec3["calls"][2]["set_aside_under"] == "number_edges_set_aside" and "differs_only_at_number_edges" \
        not in rec3
    # every judged call set aside: CANNOT TELL
    rec4 = {"kind": "procedure", "compared_by": "effects"}
    effects._verdict(rec4, _edge_rp(), [calls[2]], 0.0, Rules(number_edges_set_aside=True))
    assert rec4["verdict"] == "CANNOT TELL" and "set aside under the rule number_edges_set_aside" in rec4["reason"]
    # the summary, the report and the sign-off count it
    from test_effects_offline import _res
    res = _res([dict(rec, name="set_amount", source="APP.SET_AMOUNT", target="app.set_amount")])
    assert res["summary"]["differ_only_at_number_edges"] == 1
    md = report.markdown(res)
    assert "only those that pass a number at the edges of the engines' number types differ" in md
    assert "`differs_only_at_number_edges`" in md


def test_a_function_flagged_and_set_aside_at_the_edges() -> None:
    from sqlverify.tolerance import Rules
    fp = functions.FnPair("twice", Function("APP", "TWICE", [Param("P_V", "NUMBER")], "NUMBER", ""),
                          Function("app", "twice", [Param("p_v", "numeric")], "numeric", ""))

    def call(tid: str, edge: bool, s: object, t: object) -> dict:
        v = {"dec": "1" + "0" * 126} if edge else {"dec": "2"}
        return {"tid": tid, "origin": "number edge" if edge else "edge", "values": [v],
                "values_from": functions.ORIGIN_EDGE if edge else functions.ORIGIN_TOOL,
                "source_sql": "SELECT twice(1E126)", "target_sql": "SELECT twice(1)",
                "source": s, "target": t,
                "outcome": "same" if s == t else "error_source" if s["kind"] == "error" else "differs"}
    ok = {"kind": "value", "value": {"dec": "4"}, "type": "NUMBER"}
    calls = [call("e0", False, ok, ok), call("e1", True, {"kind": "error", "error": "ORA-01426: numeric overflow"},
                                             {"kind": "value", "value": {"dec": "2" + "0" * 126}, "type": "numeric"})]
    rec = functions.judge({"kind": "function", "notes": []}, fp, calls, [], 0.0)
    assert rec["verdict"] == "ERROR ON ONE SIDE" and rec["differs_only_at_number_edges"] is True
    fp.rules = Rules(number_edges_set_aside=True)
    rec = functions.judge({"kind": "function", "notes": []}, fp, calls, [], 0.0)
    assert rec["verdict"] == "NO DIFFERENCE IN n CALLS" and rec["n"] == 1, rec["reason"]
    assert rec["reason"].startswith("1 call: 1 returned the same value on both sides, 0 raised an error on both "
                                    "sides; 1 more call set aside under the rule number_edges_set_aside")
    assert rec["strict"]["verdict"] == "ERROR ON ONE SIDE" and rec["strict"]["differs_only_at_number_edges"]
    assert rec["calls"][1]["set_aside_under"] == "number_edges_set_aside"


def test_the_cause_of_a_number_beyond_oracles_number_needs_its_evidence() -> None:
    from sqlverify import causes
    table = causes.load()
    rule = [c for c in table if c["id"] == "oracle-number-range-edges"][0]
    assert rule["rule"] == "number_edges" and "number_edges" in causes.EVERY_KIND

    def ids(calls: list, kind: str = "procedure") -> list[str]:
        rec = {"kind": kind, "compared_by": "effects", "calls": calls, "verdict": "DIFFERENT EFFECTS"}
        return [c["id"] for c in causes.name_causes(rec, {}, "oracle>postgres", table)]
    # 0.3.0, M1: the numbers passed are those both sides hold (1E125 here); the overflow is inside the routine
    over = _edge_call("e2", "error_source", True, {"error": "ORA-01426: numeric overflow\nORA-06512: at "
                                                            "\"APP.SET_AMOUNT\", line 3"}, {"digest": "b"})
    assert ids([over]) == ["oracle-number-range-edges"]
    why = causes.r_number_edges({"kind": "procedure", "calls": [over]}, {})
    assert why == "a call that passes 1E+125 fails on the source with ORA-01426 (numeric overflow), and the target " \
                  "takes it (call e2)"
    # an error the code raised, not an overflow: no cause
    other = _edge_call("e2", "error_source", True, {"error": "ORA-20001: rate out of range"}, {"digest": "b"})
    assert ids([other]) == []
    # zero where the target holds 1E-131: 1E-130 passed, divided by 10 inside the routine
    tiny = _edge_call("e3", "differs", True)
    tiny["values"][1] = {"dec": "0." + "0" * 129 + "1"}
    tiny["source_sql"] = "BEGIN \"APP\".\"SET_AMOUNT\"(1, 1E-130); END;"
    tiny["differences"][0]["pairs"][0]["target"] = ["updated", {"dec": "0." + "0" * 130 + "1"}]
    assert causes.r_number_edges({"kind": "procedure", "calls": [tiny]}, {}) == \
        "a call that passes 1E-130 gives 0 on the source where the target holds 1E-131, below the smallest number " \
        "the source's NUMBER holds (call e3)"
    # an infinity read back as 1E126 where the target holds the product (the largest NUMBER passed, doubled)
    inf = _edge_call("e4", "differs", True)
    inf["values"][1] = functions.dec(functions.NUMBER_MAX)
    inf["differences"][0]["pairs"][0] = {"source": ["updated", {"dec": "1" + "0" * 126}],
                                         "target": ["updated", {"dec": "2" + "0" * 126}], "columns": ["V"]}
    assert "gives an infinity on the source (read back as 1E+126) where the target holds 2E+126" in \
        causes.r_number_edges({"kind": "procedure", "calls": [inf]}, {})
    # a difference at an ordinary value: no cause
    assert ids([_edge_call("e5", "differs", False)]) == []
    # a trigger's statement: the number read from the Oracle side's statement
    st = dict(over, values=["UPDATE: sampled row 1, v set to 1E+125 (the largest power of ten Oracle's NUMBER holds)"],
              values_from=functions.EDGE_STATEMENTS[0], source_sql='UPDATE "APP"."ACC" SET "V" = 1E125 WHERE "ID" = 1',
              source={"error": "ORA-01426: numeric overflow\nORA-06512: at \"APP.ACC_BU\", line 2"})
    assert ids([st], "trigger") == ["oracle-number-range-edges"]


def test_trigger_statements_at_the_edges_two_per_table_and_event() -> None:
    cols = {"id": (Column("ID", "NUMBER(10)"), Column("id", "numeric(10)")),
            "v": (Column("V", "NUMBER"), Column("v", "numeric")),
            "price": (Column("PRICE", "NUMBER(10,2)"), Column("price", "numeric(10,2)")),
            "w": (Column("W", "NUMBER"), Column("w", "numeric"))}
    writable = list(cols.values())
    out = triggers.number_edge_values(None, None, (), (), cols, writable, {"id"}, ["price"], "oracle", "postgres",
                                      None, None)
    # the column the triggers read first, but NUMBER(10,2) takes none of them as written; then v: the largest NUMBER
    # and 1E-130 (0.3.0, M1: 1E126 and 1E-131, beyond what NUMBER holds, are no values of the column's domain)
    assert [(c, v["dec"][:8], lab.split(" ")[1]) for c, v, lab in out] == [
        ("v", "99999999", "largest"), ("v", "0.000000", "smallest")]
    assert len(out) == functions.MAX_EDGES_PER_TABLE_EVENT == 2
    assert triggers._show(out[0][1]) == "9." + "9" * 37 + "E+125" and triggers._show(out[1][1]) == "1E-130"
    assert not triggers._fits_column(functions.dec("1e126"), cols["v"][0], cols["v"][1], "oracle", "postgres", False)
    assert functions.at_number_edges({"values_from": functions.EDGE_STATEMENTS[0]})


# ---------------------------------------------------------------- 0.3.0, L3: long decimals

def test_long_decimals_inside_a_range_or_next_to_a_value_within_38_digits() -> None:
    vals = scales.values([], [], None)
    assert [(str(v), lab) for v, lab in vals] == [("1.37135791357913579136", "20 decimals, next to 1"),
                                                  ("1.371357913579135791357913579136", "30 decimals, next to 1")]
    # never more than 38 significant digits: next to a number of 12 whole digits only the 20 decimals
    big = scales.values([], [], D("123456789012.5"))
    assert [lab for _, lab in big] == ["20 decimals, next to 123456789012"]
    assert all(functions.both_hold([functions.dec(v)]) for v, _ in vals + big)
    assert functions.ORIGIN_NUMBER == "a number inside a compared range, at a declared scale or with long decimals"
    # in the tuples of a procedure without a compared range or a declared scale
    fp = functions.FnPair("set_pct", Function("APP", "SET_PCT", [Param("P_PCT", "NUMBER")], "", "", kind="procedure"),
                          Function("app", "set_pct", [Param("p_pct", "numeric")], "", "", kind="procedure"))
    out = functions._number_tuples(fp, ["number"], [[]], [{"dec": "3"}], [functions.ORIGIN_DATA], [""], [""], [])
    assert [t[0][0]["dec"] for t in out] == ["3.37135791357913579136", "3.371357913579135791357913579136"]
    assert out[0][1].startswith('P_PCT = {"dec": "3.3713') and out[0][1].endswith(" (20 decimals, next to 3)")


def test_the_digits_of_a_division_named_for_a_routine_compared_by_its_effects() -> None:
    from sqlverify import causes
    table = causes.load()
    a, b = "29.661164829542405811093843808386829853", "29.661164829542405811093843808387"

    def rec(note: str, s: str, t: str) -> dict:
        c = {"tid": "e7", "outcome": "differs", "values_from": functions.ORIGIN_NUMBER, "note": note,
             "values": [{"dec": "1"}, {"dec": "3.371357913579135791357913579136"}],
             "differences": [{"what": "changed rows", "table": "ld_acc", "columns": ["change", "ID", "AMOUNT"],
                              "rows": [1, 1], "differing_columns": ["AMOUNT"],
                              "pairs": [{"source": ["updated", {"dec": "1"}, {"dec": s}],
                                         "target": ["updated", {"dec": "1"}, {"dec": t}], "columns": ["AMOUNT"]}]}]}
        return {"kind": "procedure", "compared_by": "effects", "verdict": "DIFFERENT EFFECTS", "calls": [c]}
    ctx = {"source_text": "UPDATE ld_acc SET amount = base / p_pct", "target_text": "amount = base / p_pct"}
    note = "P_PCT = 3.371357913579135791357913579136 (30 decimals, next to 3)"
    got = causes.name_causes(rec(note, a, b), ctx, "oracle>postgres", table)
    assert [c["id"] for c in got] == ["oracle-number-division-digits"], got
    assert "a number of 30 decimals" in got[0]["matched_because"] and "the target keeping fewer digits" in \
        got[0]["matched_because"]
    # not found this way (an ordinary value), or no division in the texts, or the target keeping more: no cause
    assert causes.name_causes(rec("P_PCT = 3 (a further value of its kind)", a, b), ctx, "oracle>postgres", table) == []
    assert causes.name_causes(rec(note, a, b), {"source_text": "x", "target_text": "y"}, "oracle>postgres",
                              table) == []
    assert causes.name_causes(rec(note, b, a), ctx, "oracle>postgres", table) == []


def test_the_summary_line_and_the_result_count_the_edges_and_the_empty_string() -> None:
    """0.3.0, M2: after "N differ (M with a named cause" come, when not zero, the objects that differ only at number
    edges and only with an empty string; the JSON summary keeps its fields."""
    from sqlverify import cli, report
    from test_effects_offline import _res
    err = {"error": "ORA-01426: numeric overflow"}
    edge = {"kind": "procedure", "compared_by": "effects"}
    effects._verdict(edge, _edge_rp(), [_edge_call("e0", "same", False),
                                        _edge_call("e1", "error_source", True, err, {"digest": "b"})], 0.0, None)
    empty = {"kind": "procedure", "compared_by": "effects"}
    c = _edge_call("e2", "differs", False)
    c["values"] = [{"dec": "1"}, ""]
    effects._verdict(empty, _edge_rp(), [_edge_call("e0", "same", False), c], 0.0, None)
    assert edge["differs_only_at_number_edges"] and empty["differs_only_with_empty_string"]
    res = _res([dict(edge, name="a", source="APP.A", target="app.a"),
                dict(empty, name="b", source="APP.B", target="app.b")])
    assert res["summary"]["differ_only_at_number_edges"] == 1 and res["summary"]["differ_only_with_empty_string"] == 1
    line = cli.summary_line(res, "out")
    assert "; 2 differ (0 with a named cause; 1 only at number edges; 1 only with an empty string); " in line, line
    md = report.markdown(res)
    assert "**2**, of which 0 with a cause named from the cause table, 1 only at number edges, 1 only with an empty " \
           "string." in md
    # nothing to add when both are zero
    res0 = _res([dict(_edge_call("x", "same", False), kind="procedure", name="c", source="APP.C", target="app.c",
                      compared_by="effects", verdict="NO DIFFERENCE IN n CALLS", verdict_text="NO DIFFERENCE IN 1 "
                      "CALLS", reason="", calls=[], strict={})])
    assert "; 0 differ (0 with a named cause); " in cli.summary_line(res0, "out")


def test_the_scale_cause_reads_every_differing_call_not_only_the_three_shown() -> None:
    """Found with the values of 0.3.0: a call at one decimal more than a declared scale that is the fourth differing
    call of a routine is not in its evidence (which shows three); the cause reads every call."""
    from sqlverify import causes

    def call(tid: str, note: str) -> dict:
        return {"tid": tid, "outcome": "differs", "note": note, "values": [{"dec": "1"}, {"dec": "0.2"}]}
    calls = [call("e%d" % i, "p_rate = 0.18%d (3 decimals, strictly between 0 and 0.5)" % i) for i in range(3)] + \
        [call("e9", "p_rate = 0.194 (3 decimals, one more than the declared scale 2 (rounds down))")]
    rec = {"kind": "procedure", "compared_by": "effects", "calls": calls, "evidence": {"differing_calls": calls[:3]}}
    why = causes.r_scale_rounding(rec, {"source_numeric": [], "target_numeric": [[5, 2]]})
    assert why.endswith("(source none, target (5,2); call e9)"), why


# ---------------------------------------------------------------- 0.3.0, N1: calls of their own for each derived source

def test_a_value_that_does_not_fit_takes_no_call_of_its_source_and_the_sizes_that_matter_come_first() -> None:
    """A routine compared by its effects: each derived source makes at most MAX_PER_SOURCE calls of its own; a value
    that does not fit is listed as not made and its source's next value takes its place; the sizes of the columns the
    routine writes come first, each with its multi-byte value next to its one-byte values."""
    from test_fixes_offline import _Reader, _Side, _fn

    class Src(_Reader):
        length_semantics, multibyte = "BYTE", True

        def carries(self, value: object, param: Param, path: str) -> str:
            n = len(value.encode("utf-8")) if isinstance(value, str) else 0
            return "a text of %d bytes, more than this test carries (100 bytes)" % n if n > 100 else ""

    text = "PROCEDURE set_note(p_id NUMBER, p_note VARCHAR2) IS a VARCHAR2(10); b VARCHAR2(20); c VARCHAR2(30); " \
           "d VARCHAR2(40); e VARCHAR2(50); BEGIN UPDATE notes SET note = p_note WHERE id = p_id; END;"
    fp = functions.FnPair("set_note", _fn("SET_NOTE", [("p_id", "NUMBER"), ("p_note", "VARCHAR2")], "", source=text),
                          Function("app", "set_note", [Param("p_id", "numeric"), Param("p_note", "varchar")], "",
                                   "", kind="procedure"))
    out = functions.build_tuples(Src("oracle"), Catalog(schemas=["APP"]), set(), fp, {}, _Side("postgres"),
                                 None, None, [text], "plsql", [""], [("VARCHAR2(200 BYTE)", "oracle")],
                                 functions.MAX_PER_SOURCE)
    lengths_made = [t for t in out["tuples"] if t.get("source") == functions.SOURCE_LENGTH and
                    not t["tid"].startswith("n")]
    lengths_unfit = [t for t in out["tuples"] if t.get("source") == functions.SOURCE_LENGTH and
                     t["tid"].startswith("n")]
    # the column's size first (200 bytes: 'a' x 200, 'é' x 101, 'a' x 201), not made here (more than 100 bytes) and
    # counting against nothing: 12 made from the declared sizes after them
    assert [len(t["values"][1]) for t in lengths_unfit] == [200, 101, 201]
    assert len(lengths_made) == functions.MAX_PER_SOURCE == 12
    assert [(t["values"][1][0], len(t["values"][1])) for t in lengths_made[:3]] == [("a", 10), ("é", 6), ("a", 11)]
    # every derived source within its own bound, none taking from another
    by = {}
    for t in out["tuples"]:
        if t.get("source") and not t["tid"].startswith("n"):
            by[t["source"]] = by.get(t["source"], 0) + 1
    assert all(n <= functions.MAX_PER_SOURCE for n in by.values()) and by.get(functions.SOURCE_EDGE) == 12, by
    # chosen for the calls: the 40 from the data and the fixed values, and every derived tuple on top
    chosen = effects.choose_tuples(out["tuples"], effects.EFFECTS)
    made = [t for t in chosen if not t["tid"].startswith("n")]
    base = [t for t in made if not t.get("source")]
    assert len(base) == min(effects.MAX_EFFECT_CALLS, len([t for t in out["tuples"] if not t.get("source") and
                                                             not t["tid"].startswith("n")]))
    assert len(made) - len(base) == sum(by.values()) and len(made) <= effects.MAX_ROUTINE_CALLS == 100
    assert all(t in chosen for t in lengths_unfit)  # listed, as not made


def test_a_function_keeps_the_whole_derived_bound_for_each_source() -> None:
    assert functions.MAX_PER_SOURCE_FUNCTION == 60 == functions.MAX_DERIVED
    tuples = [{"tid": "d%d" % i, "values": [i], "values_from": functions.ORIGIN_DATA, "origin": "data"}
              for i in range(50)] + \
        [{"tid": "e%d" % i, "values": [100 + i], "values_from": functions.ORIGIN_LENGTH, "origin": "length",
          "source": functions.SOURCE_LENGTH} for i in range(12)]
    assert effects.choose_tuples(tuples, effects.OUTPUTS) == tuples  # not by effects: every tuple
    chosen = effects.choose_tuples(tuples, effects.EFFECTS)
    assert len(chosen) == 52 and sum(t.get("source") == functions.SOURCE_LENGTH for t in chosen) == 12



def test_trigger_sizes_and_edges_have_statements_of_their_own_beyond_the_column_values() -> None:
    """N3: the values of the columns the triggers read fill MAX_STATEMENTS; the character columns at their declared
    sizes and the numbers at the edges still get their statements, on top."""
    from test_triggers_offline import FakeKeySource, _cat, _trig
    from sqlverify.engines.postgres import PostgresEngine
    cols = [("ID", "NUMBER(10)")] + [("C%d" % i, "VARCHAR2(30)") for i in range(6)] + [("NOTE", "VARCHAR2(10 BYTE)"),
                                                                                       ("V", "NUMBER")]
    scat = _cat("APP", {"T": cols}, [], {"T": ["ID"]})
    tcat = _cat("app", {"t": [(n.lower(), "numeric" if t.startswith("NUMBER") else "varchar(%s)" % t[9:11].strip(
        "( B")) for n, t in cols]}, [], {"t": ["id"]})
    rows = [[{"dec": str(r)}] + ["x%d%d" % (i, r) for i in range(6)] + ["n", {"dec": "1"}] for r in (1, 2, 3)]
    others = {"C%d" % i: "zz" for i in range(6)}
    body = "BEGIN " + " ".join(":NEW.C%d := :NEW.C%d;" % (i, i) for i in range(6)) + " END;"
    text = "".join(["IF :NEW.C%d = 'L%d_%d' THEN NULL; END IF; " % (i, i, j) for i in range(6) for j in range(10)])
    e = triggers.Entry("t:update", "t", "UPDATE", ("app", "t"), ("app", "t"),
                       [_trig("TU", ("app", "t"), "BEFORE", "UPDATE", text_="BEGIN " + text + body)], [])
    src = FakeKeySource(rows, others, {}, None)
    sts, notes = triggers.statements(src, PostgresEngine.__new__(PostgresEngine), scat, tcat, e,
                                     ["c%d" % i for i in range(6)],
                                     ["c%d" % i for i in range(6)],
                                     {"c%d" % i: [("L%d_%d" % (i, j), "a value a trigger's text compares it with")
                                                  for j in range(10)] for i in range(6)})
    read = [s for s in sts if s.kind == "update a column the triggers read"]
    sized = [s for s in sts if s.kind == "update a column at its declared size"]
    edges = [s for s in sts if s.kind == functions.EDGE_STATEMENTS[0]]
    assert len(sts) - len(sized) - len(edges) == triggers.MAX_STATEMENTS, (len(sts), len(sized), len(edges))
    assert read and sized and len(edges) == functions.MAX_EDGES_PER_TABLE_EVENT
    assert any("two-byte characters" in s.label for s in sized), [s.label for s in sized]
    assert any("further sizes and numbers at the edges besides" in n for n in notes), notes
