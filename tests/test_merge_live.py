"""The fixes after the independent spot check of phase 1, live, on a few functions of their own (every object named
mg_..., created here and dropped at the end; the PostgreSQL port in the database sqlverify_merge). Skipped unless both
servers are named, as in tests/test_packages_live.py: SQLVERIFY_TEST_ORA with SQLVERIFY_TEST_ORA_PASSWORD, and
SQLVERIFY_TEST_PG with SQLVERIFY_TEST_PG_PASSWORD (a user that may create databases).

Checked: the empty-string flag looks at every call not in agreement (U1); a function whose values move with the clock
but whose target fails on every call is ERROR ON ONE SIDE, not undefined, on two runs alike (U2); a parameter parsed
as XML is given small well-formed documents (U3); the note on a fraction for an Oracle integer type (U4)."""
from __future__ import annotations

import json
import os
import re

import pytest

from sqlverify import cli, functions
from sqlverify.endpoint import parse
from live_names import pg_database

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
DATABASE = pg_database("sqlverify_merge")
NAMES = ("mg_len", "mg_len_err", "mg_clock", "mg_xml", "mg_frac")
ORACLE = [
    "CREATE FUNCTION mg_len(p_s VARCHAR2) RETURN NUMBER IS BEGIN RETURN NVL(LENGTH(p_s), -1); END;",
    "CREATE FUNCTION mg_len_err(p_s VARCHAR2) RETURN NUMBER IS BEGIN RETURN NVL(LENGTH(p_s), -1); END;",
    "CREATE FUNCTION mg_clock(p_n NUMBER) RETURN NUMBER IS BEGIN "
    "RETURN (CAST(SYSTIMESTAMP AS DATE) - DATE '2000-01-01') * 86400 + p_n; END;",
    "CREATE FUNCTION mg_xml(p_doc VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN XMLTYPE(p_doc).getRootElement(); END;",
    "CREATE FUNCTION mg_frac(p_n PLS_INTEGER) RETURN NUMBER IS BEGIN RETURN p_n * 2; END;",
]
POSTGRES = """
CREATE SCHEMA app;
CREATE FUNCTION app.mg_len(p_s varchar) RETURNS numeric LANGUAGE sql AS $$ SELECT coalesce(length(p_s), -1) $$;
CREATE FUNCTION app.mg_len_err(p_s varchar) RETURNS numeric LANGUAGE sql AS
$$ SELECT CASE WHEN p_s = 'NOWHERE-ID' THEN 1 / (length(p_s) - 10) ELSE coalesce(length(p_s), -1) END $$;
CREATE FUNCTION app.mg_clock(p_n numeric) RETURNS numeric LANGUAGE sql AS
$$ SELECT extract(epoch FROM localtimestamp(0)) + p_n / (p_n - p_n) $$;
CREATE FUNCTION app.mg_xml(p_doc varchar) RETURNS varchar LANGUAGE sql AS
$$ SELECT upper((xpath('local-name(/*)', p_doc::xml))[1]::text) $$;
CREATE FUNCTION app.mg_frac(p_n numeric) RETURNS numeric LANGUAGE sql AS $$ SELECT p_n * 2 $$;
"""


def _oracle(statements: list[str], ignore: bool = False) -> None:
    import oracledb
    ep = parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    con = oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))
    cur = con.cursor()
    for st in statements:
        try:
            cur.execute(st)
        except oracledb.DatabaseError:
            if not ignore:
                raise
    con.close()


@pytest.fixture(scope="module")
def target() -> str:
    from sqlverify.engines import connect
    _oracle(["DROP FUNCTION %s" % n for n in NAMES], ignore=True)
    _oracle(ORACLE)
    eng = connect(parse(PG, "SQLVERIFY_TEST_PG_PASSWORD"))
    eng.run("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    assert eng.run("CREATE DATABASE %s" % DATABASE).ok
    eng.close()
    base = PG.split("?")[0].rsplit("/", 1)[0] + "/" + DATABASE
    eng = connect(parse(base, "SQLVERIFY_TEST_PG_PASSWORD"))
    r = eng.run(POSTGRES)
    eng.close()
    assert r.ok, r.error
    yield base + "?schema=app"
    _oracle(["DROP FUNCTION %s" % n for n in NAMES], ignore=True)
    eng = connect(parse(PG, "SQLVERIFY_TEST_PG_PASSWORD"))
    eng.run("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    eng.close()


def _run(target: str, out: str, *extra: str) -> dict:
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", ORA, "--target", target, "--source-password-env", "SQLVERIFY_TEST_ORA_PASSWORD",
                     "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--objects", "functions",
                     "--only", "^mg_", "--out", out, *extra])
    assert code == 1
    with open(os.path.join(out, "report.json"), encoding="utf-8") as f:
        return json.load(f)


def test_the_spot_check_fixes_on_live_engines(target: str, tmp_path: os.PathLike) -> None:
    one = _run(target, os.path.join(str(tmp_path), "one"))
    objs = {o["name"].lower(): o for o in one["objects"]}
    assert set(objs) == set(NAMES), sorted(objs)
    # U1: '' differs on mg_len only; mg_len_err also fails on the target for a text that is no empty string
    assert objs["mg_len"]["differs_only_with_empty_string"] is True
    assert functions.EMPTY_ONLY in objs["mg_len"]["reason"]
    assert objs["mg_len_err"]["verdict"] == "DIFFERENT" and "differs_only_with_empty_string" not in objs["mg_len_err"]
    assert re.search(r"\bfails? on one side only", objs["mg_len_err"]["reason"])  # "1 more fails", "2 more fail"
    # U2: the clock moves the source's value; the target fails on every call: an error on one side
    clock = objs["mg_clock"]
    assert clock["verdict"] == "ERROR ON ONE SIDE", (clock["verdict"], clock["reason"])
    assert "otherwise not repeatable" in clock["reason"]
    assert any(c.get("stable_difference") == "error on the target" for c in clock["calls"])
    # U3: the XML documents were passed, and the port's difference is found on them
    xml = objs["mg_xml"]
    docs = [c for c in xml["calls"] if c["values"] and c["values"][0] in functions.XML_DOCS]
    assert len(docs) >= len(functions.XML_DOCS) and xml["verdict"] == "DIFFERENT", (xml["verdict"], xml["reason"])
    assert any(c["outcome"] == "differs" and c["source"] == "a" and c["target"] == "A" for c in docs)
    # U4: a fraction for a PLS_INTEGER is not passed, and the note says what the tool knows
    whys = [x["why"] for c in objs["mg_frac"]["calls"] for x in c.get("not_fit", [])]
    assert whys and all("round" not in w for w in whys)
    assert any("the source turns it into a whole number" in w for w in whys)
    # U2, across runs: the same verdict, and UNCHANGED since the last run
    two = _run(target, os.path.join(str(tmp_path), "two"), "--previous",
               os.path.join(str(tmp_path), "one", "report.json"))
    rows = {r["name"].lower(): r for r in two["since_last_run"]["objects"]}
    assert rows["mg_clock"]["category"] == "UNCHANGED" and rows["mg_clock"]["now"] == "ERROR ON ONE SIDE"
