from sqlverify.endpoint import parse
from sqlverify.engines.base import Function, Param
from sqlverify.engines.oracle import OracleEngine
from sqlverify.engines.postgres import PostgresEngine, pg_canon


def test_fixed_length_character_parameter_keeps_the_full_argument():
    # fault 2 of the earlier tool: CAST(x AS character) is character(1) and cut 'AV' to 'A'.
    # The verifier casts to the type's own name (bpchar has no length limit).
    eng = PostgresEngine(parse("postgresql://u@h/d", "NONE"))
    p = Param("p_costtype", "character", "IN", "pg_catalog.bpchar")
    assert eng.literal("AV", p) == "CAST('AV' AS pg_catalog.bpchar)"
    fn = Function("public", "m_get_cost", [p], "numeric")
    assert eng.call_sql(fn, ["STA"]) == 'SELECT "public"."m_get_cost"(CAST(\'STA\' AS pg_catalog.bpchar))'


def test_postgres_money_canonical():
    assert pg_canon("$1,500,000.00", "money") == {"dec": "1500000"}


def test_oracle_literals():
    eng = OracleEngine(parse("oracle://u@h/FREEPDB1", "NONE"))
    assert eng.literal("TS:2021-01-22 10:00:00", Param("d", "DATE")) == \
        "TO_DATE('2021-01-22 10:00:00', 'YYYY-MM-DD HH24:MI:SS')"
    assert eng.literal({"dec": "123.45"}, Param("n", "NUMBER")) == "123.45"
    assert eng.literal("", Param("t", "VARCHAR2")) == "''"
    assert eng.literal(None, Param("t", "VARCHAR2")) == "NULL"


def test_endpoint_parsing():
    ep = parse("postgresql://app@127.0.0.1:5433/shop?schema=a,b", "NONE")
    assert (ep.engine, ep.port, ep.database, ep.schemas) == ("postgres", 5433, "shop", ["a", "b"])
    assert "password" not in ep.describe()
