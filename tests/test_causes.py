from sqlverify.causes import load, name_causes


def _view(pairs, diff_cols, cols, verdict="DIFFERENT"):
    return {"kind": "view", "verdict": verdict, "reason": "", "rows": [1, 1],
            "evidence": {"columns": [[c, "text"] for c in cols], "differing_columns": diff_cols,
                         "pairs": [{"source": s, "target": t} for s, t in pairs]}}


def test_cause_table_loads():
    t = load()
    assert len(t) > 20 and all({"id", "name", "description", "pairs", "rule"} <= set(c) for c in t)


def test_concat_null_named():
    rec = _view([(["03323"], [None])], ["postal"], ["postal"])
    got = name_causes(rec, {"source_text": "select a || b as postal", "target_text": "select a || b"},
                      "oracle>postgres", load())
    assert any(c["rule"] == "concat_null" for c in got)


def test_empty_string_named():
    rec = _view([([None], [""])], ["x"], ["x"])
    got = name_causes(rec, {}, "oracle>postgres", load())
    assert [c["rule"] for c in got] == ["empty_string_null"]


def test_xml_escaping_named_only_for_its_pair():
    rec = _view([(["A & B"], ["A &amp; B"])], ["x"], ["x"])
    assert name_causes(rec, {}, "mssql>postgres", load())[0]["rule"] == "xml_escaping"
    assert not name_causes(rec, {}, "oracle>postgres", load())


def test_no_cause_without_evidence():
    rec = _view([(["a"], ["b"])], ["x"], ["x"])
    assert name_causes(rec, {}, "oracle>postgres", load()) == []


# ---------------------------------------------------------------- bytes against characters; a scale on one side only

E12899 = 'ORA-12899: value too large for column "APP"."JV_NOTES"."NOTE" (actual: 12, maximum: 10)'
E06502 = "ORA-06502: PL/SQL: value or conversion error: character string buffer too small"


def _one_sided(kind, values, source, target, sql="", compared_by="effects", longer=("error_both", 11)):
    """An entry with one call failing on the source only; longer: the outcome and length of a call that passes a text of
    one-byte characters longer than the size (None: no such call)."""
    call = {"tid": "e7", "values": values, "source": source, "target": target, "source_sql": sql, "target_sql": sql,
            "outcome": "error_source"}
    rec = {"kind": kind, "verdict": "ERROR ON ONE SIDE", "reason": "",
           "evidence": {"differing_calls": [], "one_sided_errors": [call]}, "calls": [call]}
    if longer:
        outcome, n = longer
        rec["calls"].append({"tid": "e8", "values": [1, "a" * n], "outcome": outcome,
                             "source": {"error": "ORA-12899"}, "target": {"error": "value too long"}})
    if compared_by:
        rec["compared_by"] = compared_by
    return rec


def _rules(rec, ctx=None):
    return [c["rule"] for c in name_causes(rec, ctx or {}, "oracle>postgres", load())]


def test_multibyte_text_refused_by_a_byte_sized_column_on_the_source_only():
    rec = _one_sided("procedure", [1, "é" * 6], {"error": E12899}, {"changed rows": {"app.jv_notes": {"updated": 1}}})
    got = name_causes(rec, {}, "oracle>postgres", load())
    assert [c["id"] for c in got] == ["oracle-byte-length-multibyte-text"]
    assert got[0]["matched_because"] == "the source refuses 6 characters (12 bytes) with ORA-12899 at a size of 10 " \
                                        "bytes, and the target takes them, while no text of more one-byte characters " \
                                        "fails on the source only (call e7)"
    # a longer one-byte text taken by both sides shows it too (a size counted otherwise on the source alone)
    assert _rules(_one_sided("procedure", [1, "é" * 6], {"error": E12899}, {"digest": "x"},
                             longer=("same", 2001))) == ["byte_char_length"]


def test_no_byte_cause_without_its_evidence():
    # one-byte text one character over the size: a size kept, not bytes against characters
    e = 'ORA-12899: value too large for column "APP"."JV_NOTES"."NOTE" (actual: 11, maximum: 10)'
    assert _rules(_one_sided("procedure", [1, "a" * 11], {"error": e}, {"digest": "x"})) == []
    # the target refuses it too: not one side
    assert _rules(_one_sided("procedure", [1, "é" * 6], {"error": E12899}, {"error": "value too long"})) == []
    # more characters than the size: refused for its characters, not for its bytes
    e = 'ORA-12899: value too large for column "APP"."T"."C" (actual: 22, maximum: 10)'
    assert _rules(_one_sided("procedure", [1, "é" * 11], {"error": e}, {"digest": "x"})) == []
    # the target holds no size at all: 11 one-byte characters fail on the source only as well
    assert _rules(_one_sided("procedure", [1, "é" * 6], {"error": E12899}, {"digest": "x"},
                             longer=("error_source", 11))) == []
    # no text of more one-byte characters than the size was passed: nothing shows how the target counts
    assert _rules(_one_sided("procedure", [1, "é" * 6], {"error": E12899}, {"digest": "x"}, longer=None)) == []


def test_multibyte_text_refused_by_a_byte_sized_variable_needs_a_size_in_bytes():
    rec = _one_sided("function", ["é" * 6], {"error": E06502}, "éééééé", compared_by="")
    assert _rules(rec, {"source_sizes": [(10, "byte")]}) == ["byte_char_length"]
    assert _rules(rec, {"source_sizes": [(10, "")], "source_bytes_default": True}) == ["byte_char_length"]
    assert _rules(rec, {"source_sizes": [(10, "char")]}) == []
    assert _rules(rec, {"source_sizes": [(4, "byte")]}) == []  # 6 characters do not fit 4 bytes either way
    assert _rules(rec, {}) == []


def test_a_trigger_statement_carries_its_text_in_its_statement():
    sql = "UPDATE \"APP\".\"JV_LOG\" SET \"NOTE\" = 'éééééé' WHERE \"ID\" = 1"
    rec = _one_sided("trigger", ["update NOTE = 6 two-byte characters"], {"error": E12899}, {"digest": "x"}, sql,
                     compared_by="")
    assert _rules(rec) == ["byte_char_length"]
    long_ = _one_sided("procedure", [1, "'é' x 1001"], {"error": E12899.replace("12, maximum: 10", "2002, maximum: "
                                                                                 "2000")}, {"digest": "x"},
                       longer=("error_both", 2001))
    assert _rules(long_) == ["byte_char_length"]  # the short form of the reports is read as the text it stands for


def _differing(note, kind="procedure"):
    return {"kind": kind, "compared_by": "effects", "verdict": "DIFFERENT EFFECTS", "reason": "",
            "evidence": {"one_sided_errors": [], "differing_calls": [
                {"tid": "e3", "values": [1, {"dec": "0.195"}], "note": note,
                 "source": {"changed rows": {}}, "target": {"changed rows": {}}}]}}


def test_a_number_at_one_decimal_more_than_a_scale_declared_on_one_side_only():
    rec = _differing("P_RATE = 0.195 (3 decimals, one more than the declared scale 2 (rounds up))")
    ctx = {"source_numeric": [(10, 0)], "target_numeric": [(5, 2), (10, 0)]}
    got = name_causes(rec, ctx, "oracle>postgres", load())
    assert [c["id"] for c in got] == ["port-numeric-scale-rounds-one-side"]
    assert got[0]["matched_because"] == "a call that differs passes a number of 3 decimals, one more than the scale " \
                                        "2, which the two sides declare differently (source none, target (5,2); call e3)"
    # another precision at the same scale is a difference of declaration too
    assert _rules(rec, {"source_numeric": [(7, 2)], "target_numeric": [(5, 2)]}) == ["scale_rounding"]


def test_no_scale_cause_without_its_evidence():
    rec = _differing("P_RATE = 0.195 (3 decimals, one more than the declared scale 2 (rounds up))")
    assert _rules(rec, {"source_numeric": [(5, 2)], "target_numeric": [(5, 2)]}) == []  # declared alike
    other = _differing("P_RATE = 0.186 (3 decimals, strictly between 0 and 0.5)")  # not the label of a scale
    assert _rules(other, {"source_numeric": [], "target_numeric": [(5, 2)]}) == []


def test_an_entry_compared_by_its_effects_gets_only_the_rules_that_read_its_evidence():
    rec = _differing("P_TEXT = '' (an empty string)")
    rec["evidence"]["differing_calls"][0]["values"] = [1, ""]
    assert _rules(rec) == []  # the empty-string rule reads functions compared by value, not effects
    fn = dict(rec, kind="function")
    fn.pop("compared_by")
    assert _rules(fn) == ["empty_string_null"]
