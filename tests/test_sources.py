import pytest

from sqlverify.engines.base import Catalog, Function, Param
from sqlverify.pg_builtins import reads_views
from sqlverify.sources import call_site_selects, clean, closure, direct_reasons, stem_names
from sqlverify.writes import forbidden, written


def test_data_change_and_dynamic_sql():
    assert direct_reasons("BEGIN INSERT INTO t VALUES (1); END;", "oracle") == ["INSERT"]
    assert direct_reasons("BEGIN EXECUTE IMMEDIATE 'x'; END;", "oracle") == ["dynamic SQL"]
    assert direct_reasons("-- insert into t\nSELECT 'delete from t' INTO v FROM dual;", "oracle") == []
    assert direct_reasons("BEGIN EXECUTE 'select 1'; END", "postgres") == ["dynamic SQL"]
    assert direct_reasons("CREATE FUNCTION dbo.f(@a int) RETURNS int AS BEGIN RETURN @a END", "mssql") == []
    assert direct_reasons("CREATE FUNCTION f() RETURNS int BEGIN CREATE TABLE t (x int); END", "db2") == ["DDL"]


def test_closure_follows_calls():
    cl = closure({"a": "begin return b(1); end", "b": "begin update t set x = 1; end", "c": "begin return 1; end"},
                 "oracle")
    assert cl["a"] and cl["b"] == ["UPDATE"] and cl["c"] == []


def test_call_sites():
    texts = [("view v", "SELECT o.id, price(o.product_id, 2) AS p FROM orders o WHERE o.qty > 0")]
    sites = call_site_selects("price", 2, texts, "oracle")
    assert len(sites) == 1 and "product_id" in sites[0][1].lower() and "qty" in sites[0][1].lower()


def test_stems():
    assert stem_names("p_product_id") == ["product_id"]
    assert stem_names("PCostType") == ["pcosttype", "costtype"]


# ---------------------------------------------------------------- repaired in 0.4.1: texts that were misread

@pytest.mark.parametrize("engine,text,reason", [
    # a comment sign behind another comment's sign begins nothing
    ("oracle", "BEGIN --/*\n INSERT INTO t VALUES (1); --*/\n RETURN 1; END;", "INSERT"),
    ("oracle", "BEGIN /* a -- b */ COMMIT; END;", "COMMIT"),
    ("postgres", "BEGIN --/*\n PERFORM nextval('s'); --*/\n END", "a sequence"),
    ("postgres", "BEGIN /* a /* b */ c */ PERFORM nextval('s'); END", "a sequence"),
    ("postgres", "BEGIN -- a\rPERFORM nextval('s'); END", "a sequence"),
    # quotes that end where the engine ends them
    ("oracle", "BEGIN x := q'[it's]'; INSERT INTO t VALUES (1); END;", "INSERT"),
    ("oracle", "BEGIN x := nq'!it's!'; COMMIT; END;", "COMMIT"),
    ("oracle", 'BEGIN SELECT 1 "a\'b" INTO x FROM dual; COMMIT; END;', "COMMIT"),
    ("oracle", "BEGIN x := '/*'; COMMIT; END;", "COMMIT"),
    ("postgres", "BEGIN x := E'a\\'b'; PERFORM nextval('s'); END", "a sequence"),
    # no blank after EXECUTE, a quoted name of a routine
    ("postgres", "BEGIN EXECUTE('select 1'); END", "dynamic SQL"),
    ("postgres", "BEGIN EXECUTE$x$select 1$x$; END", "dynamic SQL"),
    ("postgres", "BEGIN EXECUTE format('select %s', 1); END", "dynamic SQL"),
    ("postgres", "BEGIN PERFORM \"setval\"('s', 1); END", "a sequence"),
    # a cursor opened for a text; a text that SQL runs
    ("oracle", "BEGIN OPEN c FOR 'select f(1) from dual'; END;", "dynamic SQL"),
    ("oracle", "BEGIN OPEN c FOR v_text USING p; END;", "dynamic SQL"),
    ("oracle", "BEGIN OPEN :c FOR/* a */q'[select 1 from dual]'; END;", "dynamic SQL"),
    ("oracle", "FUNCTION m RETURN VARCHAR2 SQL_MACRO IS BEGIN RETURN 'select f(1) from dual'; END;", "dynamic SQL"),
])
def test_a_text_is_read_as_the_engine_reads_it(engine: str, text: str, reason: str) -> None:
    assert reason in direct_reasons(text, engine)
    assert forbidden(text, engine) or written(text) or reason == "a sequence"  # compared by its effects: the same


@pytest.mark.parametrize("engine,text", [
    ("oracle", "BEGIN OPEN c FOR SELECT amt FROM t; END;"),
    ("oracle", "BEGIN OPEN c FOR (SELECT amt FROM t); END;"),
    ("oracle", "BEGIN OPEN c FOR /* insert into t */ WITH x AS (SELECT 1 a FROM dual) SELECT a FROM x; END;"),
    ("oracle", "BEGIN OPEN c(1); FOR r IN d LOOP NULL; END LOOP; END;"),
    ("oracle", "BEGIN x := q'[insert into t]'; y := 'commit'; END;"),
    ("oracle", "BEGIN -- commit; /*\n RETURN 1; /* insert into t */ END;"),
    ("postgres", "CREATE TRIGGER g BEFORE INSERT ON t FOR EACH ROW EXECUTE FUNCTION f()"),
    ("postgres", "BEGIN x := E'\\\\'; RETURN copy_of(1); END"),
    ("postgres", "SELECT copy, execute_at FROM t WHERE copy = 1"),
])
def test_a_text_that_does_none_of_it_stays_as_it_was(engine: str, text: str) -> None:
    assert direct_reasons(text, engine) == []


@pytest.mark.parametrize("statement,is_copy", [
    ("copy (select 1) to '/tmp/x'", True), ("COPY t TO PROGRAM 'cat'", True), ('copy"a"."t"to \'/tmp/x\'', True),
    ("copy a.t (x, y) from '/tmp/x'", True), ("select copy from t", False), ("select t.copy(1) from t", False)])
def test_copy_to_the_server_is_seen(statement: str, is_copy: bool) -> None:
    got = direct_reasons("BEGIN %s; END" % statement, "postgres")
    assert any(r.startswith("COPY") for r in got) == is_copy, got


@pytest.mark.parametrize("text", [
    "function f(p number) return number as language java name 'X.y(int) return int';",
    "function f(p number) return number as external name \"f\" library l;",
    "function f(p number) return number as mle language javascript {{ return P; }};",
    "begin return length(httpuritype('http://127.0.0.1/').getclob()); end;"])
def test_code_in_another_language_and_requests_are_never_called(text: str) -> None:
    assert [r for r in direct_reasons(text, "oracle") if "acts outside the call" in r]
    assert [r for r in forbidden(text, "oracle") if "acts outside the transaction" in r]


def test_every_member_of_a_circle_of_calls_has_the_reasons_of_all() -> None:
    texts = {"a": "begin return b(1); end", "b": "begin return c(1); end", "ok": "begin return 1; end",
             "c": "begin if p > 3 then return a(1); end if; insert into t values (1); return 1; end"}
    for names in (("a", "b", "c", "ok"), ("c", "ok", "b", "a"), ("b", "a", "ok", "c")):
        cl = closure({n: texts[n] for n in names}, "oracle")
        assert cl["ok"] == [] and all(any("INSERT" in r for r in cl[n]) for n in "abc"), cl


def test_a_private_synonym_is_followed() -> None:
    cat = Catalog(schemas=["APP"])
    cat.units = {"f": "begin syn_log('x'); return 1; end;", "log_access": "begin commit; end;",
                 "g": "begin return 1; end;"}
    cat.synonyms = {"syn_log": ("APP", "LOG_ACCESS")}
    cl = closure(cat, "oracle")
    assert cl["f"] == ["calls log_access (COMMIT)"] and cl["g"] == []


@pytest.mark.parametrize("table", ["statement", "first", "row", "values", "orders"])
def test_a_table_may_be_named_like_a_word_of_the_grammar(table: str) -> None:
    assert written("begin update %s set bal = bal + 1 where id = 1; end" % table) == [table]
    assert written("begin insert into app.%s (id) values (1); end" % table) == ["app." + table]


def test_a_postgresql_function_that_reads_a_view_that_moves_a_sequence() -> None:
    class V:
        def __init__(self, text: str) -> None:
            self.text, self.kind = text, "view"
    cat = Catalog(schemas=["app"])
    cat.views = {("app", "v_seq"): V("SELECT nextval('s') n"), ("app", "v_on"): V("SELECT n FROM v_seq"),
                 ("app", "v_ok"): V("SELECT id FROM t")}
    for n, v in (("f", "v_on"), ("g", "v_ok")):
        src = "select max(n) from %s" % v
        cat.functions.append(Function("app", n, [Param("p", "integer")], "integer", src))
        cat.units[n] = src
    got = {k.split(".")[-1]: v for k, v in reads_views(cat, "postgres").items()}
    assert "a sequence" in got["f"][0] and not got.get("g")
    assert clean("a$b", "oracle") == "a$b"
