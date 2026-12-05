from sqlverify.engines.base import Catalog, Function, Param
from sqlverify.functions import same_value, select


class Fake:
    def __init__(self, engine):
        self.engine = engine


def _cat(schema, fns, units):
    c = Catalog(schemas=[schema])
    c.functions = fns
    c.units = units
    return c


def test_selection_rules():
    s = _cat("APP", [
        Function("APP", "F_OK", [Param("p_id", "NUMBER")], "NUMBER", "begin return 1; end"),
        Function("APP", "F_WRITES", [Param("p_id", "NUMBER")], "NUMBER", "begin insert into t values (1); end"),
        Function("APP", "F_BAD", [Param("p_id", "NUMBER")], "NUMBER", "", valid=False),
        Function("APP", "F_ARGS", [Param("a", "NUMBER")], "NUMBER", ""),
        Function("APP", "F_SOURCE_ONLY", [], "NUMBER", ""),
    ], {"f_ok": "begin return 1; end", "f_writes": "begin insert into t values (1); end"})
    t = _cat("app", [
        Function("app", "f_ok", [Param("p_id", "numeric", cast_type="pg_catalog.numeric")], "numeric", "select 1"),
        Function("app", "f_writes", [Param("p_id", "numeric")], "numeric", "select 1"),
        Function("app", "f_bad", [Param("p_id", "numeric")], "numeric", ""),
        Function("app", "f_args", [Param("a", "numeric"), Param("b", "numeric")], "numeric", ""),
    ], {"f_ok": "select 1", "f_writes": "select 1"})
    eligible, left, counts = select(Fake("oracle"), Fake("postgres"), s, t)
    assert [e.name for e in eligible] == ["f_ok"]
    assert left["f_writes"].startswith("changes data")
    assert left["f_bad"].startswith("not valid")
    assert left["f_args"].startswith("number of parameters differs")
    assert left["f_source_only"] == "not on the target"


def test_same_value_across_types():
    assert same_value({"value": {"dec": "5"}, "type": "number"}, {"value": 5, "type": "integer"}) == "same"
    assert same_value({"value": None, "type": "varchar2"}, {"value": "", "type": "text"}) == "differs"
    assert same_value({"value": "1", "type": "varchar2"}, {"value": 1, "type": "integer"}) == "not_comparable"
    assert same_value({"value": "TS:2020-01-01 00:00:00", "type": "timestamp(0)"},
                      {"value": "D:2020-01-01", "type": "date"}) == "same"


def test_function_results_compare_as_instants():
    # maxpaydate and the like: Oracle returns DATE, PostgreSQL timestamptz
    a = {"kind": "value", "value": "TS:2008-09-01 00:00:00", "type": "timestamp(0)"}
    b = {"kind": "value", "value": "TSZ:2008-09-01 00:00:00", "type": "timestamp with time zone"}
    assert same_value(a, b) == "same"
    b2 = dict(b, value="TSZ:2008-09-02 00:00:00")
    assert same_value(a, b2) == "differs"
