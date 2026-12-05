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
