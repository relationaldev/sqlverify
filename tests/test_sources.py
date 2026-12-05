from sqlverify.sources import call_site_selects, closure, direct_reasons, stem_names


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
