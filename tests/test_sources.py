import pytest

from sqlverify.engines.base import Catalog, Function, Param
from sqlverify.pg_builtins import reads_views
from sqlverify.sources import Units, call_site_selects, clean, closure, direct_reasons, stem_names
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
    ("postgres", "BEGIN x := E'a' -- c\n  'b\\''; PERFORM nextval('s'); x := 'c'; END", "a sequence"),
    ("postgres", "BEGIN x := 'a'\n 'b\\'; PERFORM nextval('s'); x := 'c'; END", "a sequence"),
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


# ---------------------------------------------------------------- 0.4.1: what cannot be placed is not read, never nothing

def _reasons(text: str, engine: str = "postgres") -> list[str]:
    got = direct_reasons(text, engine)
    assert bool(got) == bool(forbidden(text, engine) or written(text) or got == ["a sequence"]), got  # phase 3: the same
    return got


@pytest.mark.parametrize("statement", [
    "COPY ((SELECT 1)) TO PROGRAM 'cat'", "COPY (((VALUES (1)))) TO '/tmp/x'", "COPY BINARY app.t TO '/tmp/x'",
    "COPY (TABLE app.t) TO '/tmp/x'", "COPY app . \"T x\" (id) TO '/tmp/x'", "COPY(SELECT 1)TO '/tmp/x'",
    "IF p > 1 THEN COPY t TO '/tmp/x'; END IF", "<<a>> COPY prüf TO '/tmp/x'", "COPY \"from\" FROM '/tmp/x'"])
def test_every_copy_is_seen(statement: str) -> None:
    assert any(r.startswith("COPY") for r in _reasons("BEGIN %s; RETURN 1; END" % statement))


@pytest.mark.parametrize("text", [
    "DECLARE copy int; BEGIN copy := 1; RETURN copy; END", "SELECT CASE WHEN a THEN copy ELSE 0 END FROM t",
    "BEGIN SELECT copy INTO x FROM t; RETURN x; END"])
def test_a_variable_or_a_column_named_copy_is_no_copy(text: str) -> None:
    assert _reasons(text) == []


@pytest.mark.parametrize("text,reason", [
    ("DECLARE function text := 'x'; BEGIN EXECUTE function; END", "dynamic SQL"),
    ("BEGIN EXECUTE procedure INTO x; END", "dynamic SQL"),
    ("BEGIN DO 'BEGIN COPY t TO ''/tmp/x''; END'; END", "runs a DO block whose text is not read"),
    ("BEGIN DO LANGUAGE plpython3u $x$ import os $x$; END", "runs a DO block whose text is not read"),
    ("BEGIN FROBNICATE t; RETURN 1; END", "a statement that begins with FROBNICATE"),
    ("BEGIN IF a THEN VACUUM t; END IF; END", "a statement that begins with VACUUM"),
    ("BEGIN PERFORM U&\"\\0066\"(1); END", "holds a name written U&"),
    ("BEGIN CREATE EXTENSION x; END", "a statement that begins with CREATE"),
    ("BEGIN ALTER ROLE u SET a = 'b'; END", "a statement that begins with ALTER"),
])
def test_a_statement_that_cannot_be_placed_leaves_the_function_out(text: str, reason: str) -> None:
    assert any(reason in r for r in _reasons(text)), _reasons(text)


ORDINARY = """
#variable_conflict use_column
<<outer_block>>
DECLARE c CURSOR (k int) FOR SELECT id, CASE WHEN id > k THEN 1 ELSE 2 END FROM t; r record; n int := 0; a int[];
BEGIN
  FOR r IN SELECT id, CASE WHEN id > 1 THEN 'a' ELSE 'b' END AS x FROM t WHERE id IN (1, 2) LOOP
    CONTINUE WHEN r.id = 3; n := n + CASE r.x WHEN 'a' THEN 1 ELSE 2 END;
  END LOOP;
  FOR i IN REVERSE 10 .. CASE WHEN n > 1 THEN 1 ELSE 2 END BY 2 LOOP a[i] := i; END LOOP;
  FOREACH n IN ARRAY a LOOP EXIT WHEN n > 3; END LOOP;
  WHILE n < 10 LOOP n = n + 1; END LOOP outer_loop;
  CASE WHEN n > 1 THEN r.id := 1; WHEN n IN (2, 3) THEN NULL; ELSE RAISE NOTICE 'x %', n USING HINT = 'y'; END CASE;
  CASE n WHEN 1, 2 THEN n := 3; ELSE n := 4; END CASE;
  IF n > 1 AND (CASE WHEN n > 2 THEN true ELSE false END) THEN RETURN n; ELSIF n = 0 THEN ASSERT n = 0; ELSE NULL; END IF;
  OPEN c(5); FETCH NEXT FROM c INTO r; MOVE c; CLOSE c;
  GET DIAGNOSTICS n = ROW_COUNT;
  DO $x$ DECLARE y int; BEGIN y := 1; END $x$;
  BEGIN outer_block.n := 1; EXCEPTION WHEN division_by_zero OR others THEN GET STACKED DIAGNOSTICS a = MESSAGE_TEXT; END;
  RETURN QUERY SELECT 1; RETURN NEXT; RETURN;
EXCEPTION WHEN no_data_found THEN RETURN 0;
END outer_block
"""


@pytest.mark.parametrize("text", [
    ORDINARY, "BEGIN ATOMIC SELECT 1; WITH q AS (SELECT 1 a) SELECT a FROM q; END", "RETURN (p + 1)", "(SELECT 1) UNION SELECT 2",
    "SELECT 1; VALUES (2); TABLE t", "", "BEGIN END", "BEGIN SET LOCAL work_mem = '1MB'; SHOW x; END",
    "CREATE FUNCTION app.f(a int) RETURNS int LANGUAGE sql AS $$ SELECT a $$",
    "CREATE FUNCTION app.f(a int) RETURNS int LANGUAGE sql RETURN a + 1"])
def test_ordinary_statements_are_all_placed(text: str) -> None:
    assert _reasons(text) == []


@pytest.mark.parametrize("engine,text,odd", [
    ("oracle", "BEGIN\u00a0 RETURN 1; END;", "U+00A0"), ("oracle", "BEGIN x := 1 \u2212 y; END;", "U+2212"),
    ("mssql", "BEGIN RETURN f\u3000(1) END", "U+3000")])
def test_a_character_the_reader_did_not_expect_is_named(engine: str, text: str, odd: str) -> None:
    assert any(odd in r and "unknown" in r for r in _reasons(text, engine))


@pytest.mark.parametrize("text", [
    "BEGIN /* \u20ac \u2212 */ x := '\u20ac'; größe := prüf_1(\"a \u20ac b\"); RETURN Ωμέγα; END;"])
def test_letters_literals_comments_and_quoted_names_hold_any_character(text: str) -> None:
    assert _reasons(text, "oracle") == _reasons(text, "postgres") == []


NAMES = [("prüf_log", "prüf_log('x')"), ("log it", "\"Log It\"('x')"), ("größe", "GRÖßE(1)"), ("журнал", "Журнал(1)"),
         ("a-b", "\"a-b\"(1)"), ("log it", "app.\"Log It\"(1)"), ("log_it", "app . log_it(1)")]


@pytest.mark.parametrize("engine", ["oracle", "postgres", "mssql", "db2"])
@pytest.mark.parametrize("unit,call", NAMES + [("a.b", "\"a.b\"(1)")])
def test_a_call_is_followed_whatever_its_name_is_written_with(engine: str, unit: str, call: str) -> None:
    cl = closure({"f": "BEGIN x := %s; END" % call, unit: "BEGIN INSERT INTO l VALUES (1); END", "g": "BEGIN y := 1; END",
                  "h": "BEGIN y := 1; -- %s\n END" % call}, engine)
    assert cl["f"] == ["calls %s (INSERT)" % unit], cl
    assert cl["g"] == cl["h"] == []
    if engine == "mssql" and '"' in call:
        text = "BEGIN x = [%s](1); END" % unit
        assert closure({"f": text, unit: "BEGIN INSERT INTO l VALUES (1); END"}, engine)["f"]


@pytest.mark.parametrize("table", ["prüf_log", '"Log It"', 'app."Log It"', "größe", 'app . "a-b"'])
def test_a_table_of_any_name_is_written(table: str) -> None:
    want = [".".join(x.strip().strip('"').lower() for x in table.split("."))]
    for st in ("INSERT INTO %s VALUES (1)", "INSERT INTO %s(a) SELECT 1", "UPDATE %s SET a = 1", "UPDATE %s z SET a = 1",
               "DELETE FROM %s", "DELETE FROM %s WHERE a = 1", "MERGE INTO %s USING q ON (1 = 1)"):
        text = "BEGIN %s; END" % (st % table)
        assert written(text) == want, text
        assert direct_reasons(text, "oracle") == [st.split()[0]], text


@pytest.mark.parametrize("text", ['x := s1."NEXTVAL"', "x := s1.nextval", 'x := "S 1" . nextval', 'x := app.prüf."NEXTVAL"'])
def test_a_sequence_is_seen_with_quotes_too(text: str) -> None:
    assert direct_reasons("BEGIN %s; END;" % text, "oracle") == ["a sequence"]
    assert direct_reasons("BEGIN x := s1.\"CURRVAL\"; x := t.nextval_of; END;", "oracle") == []


@pytest.mark.parametrize("name", ["normalize", "position", "limit", "offset", "overlay", "time", "interval", "extract",
                                  "coalesce", "substring", "trim", "least", "some", "analyze", "do", "true"])
def test_each_engine_has_its_own_words(name: str) -> None:
    unit = "FUNCTION %s RETURN NUMBER IS BEGIN COMMIT; RETURN 1; END;" % name
    for call in ("x := %s(p)", "x := %s", "x := %s.nxt(p)", "x := app.%s"):
        assert closure({"f": "BEGIN %s; END;" % (call % name), name: unit}, "oracle")["f"], call
    # with plain arguments PostgreSQL calls an own substring; a word that is grammar in one version is none in another
    assert closure({"f": "BEGIN x := %s(p); END" % name, name: "BEGIN INSERT INTO l VALUES (1); END"}, "postgres")["f"]


def test_the_words_of_the_grammar_are_still_no_calls() -> None:
    units = {n: "BEGIN COMMIT; END;" for n in ("delete", "insert", "values", "in", "exists", "table", "replace", "set")}
    text = "BEGIN DELETE FROM t WHERE a IN (1) AND EXISTS (SELECT 1 FROM t); INSERT INTO t VALUES (1); x.delete; END;"
    for engine in ("oracle", "db2", "mssql"):
        assert Units({**units, "f": text}, engine).calls(text, "f") == [], engine


def test_httpuritype_and_its_kin_are_requests() -> None:
    for t in ("httpuritype", "dburitype", "xdburitype", "ftpuritype", "uritype", "urifactory.geturi", "sys_dburigen"):
        assert [r for r in _reasons("begin return length(%s('/APP/V').getclob()); end;" % t, "oracle") if "outside the call" in r]
    assert _reasons("begin return my_dburitype2; end;", "oracle") == []


def test_a_routine_in_another_language_and_an_aggregate() -> None:
    def fn(name: str, src: str, lang: str = "sql", kind: str = "function") -> Function:
        return Function("app", name, [Param("p", "integer")], "integer", src, lang, True, False, "", kind)
    cat = Catalog(schemas=["app"])
    agg, plain = fn("agg_w", "", "internal", "aggregate"), fn("agg_ok", "", "internal", "aggregate")
    agg.support, plain.support = "app.step()", ""  # type: ignore[attr-defined]
    cat.functions = [fn("py", "return 1", "plpython3u"), fn("a", "SELECT py(p)"), fn("step", "INSERT INTO l VALUES (1)"),
                     fn("b", "SELECT agg_w(p) FROM t"), fn("c", "SELECT agg_ok(p) FROM t"), agg, plain,
                     fn("d", "SELECT agg_old(p) FROM t"), fn("agg_old", "", "internal", "aggregate"),
                     fn("agg_w", "SELECT 1")]
    cat.units = {f.name: f.source for f in cat.functions}
    cl = closure(cat, "postgres")
    assert "is written in the language plpython3u" in cl["py"][0] and "plpython3u" in cl["a"][0]
    assert "INSERT" in cl["b"][0] and cl["c"] == [] and "its functions are not read" in cl["d"][0]
    assert cl["agg_w"] == []  # the function of the same name is no aggregate


def test_a_long_postgresql_name_is_cut_as_the_server_cuts_it() -> None:
    name = "prüf_" + "x" * 80
    cut = name.encode()[:63].decode()
    assert closure({"f": "SELECT %s(1)" % name, cut: "INSERT INTO l VALUES (1)"}, "postgres")["f"]
