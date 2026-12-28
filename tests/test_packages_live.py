"""Oracle packages against PostgreSQL ports under three naming conventions, live. Skipped unless both servers are
named: SQLVERIFY_TEST_ORA (for example oracle://APP@127.0.0.1:1521/FREEPDB1, a schema used for nothing else; the
test drops and creates the objects of tests/fixtures/oracle_packages.sql in it) with SQLVERIFY_TEST_ORA_PASSWORD,
and SQLVERIFY_TEST_PG with SQLVERIFY_TEST_PG_PASSWORD (a user that may create databases: one database per
convention is created and dropped).

The fixtures: tests/fixtures/oracle_packages.sql (the source), tests/fixtures/postgres_packages.sql (the port, a
template rendered under a convention by `render`), tests/fixtures/mapping_hand_port.toml (the mapping file of the
hand port)."""
from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator

import pytest

from sqlverify import cli
from sqlverify.endpoint import parse
from live_names import edges_rule, only_edges_set_aside, pg_database

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
ORA_OBJECTS = [("PACKAGE", '"MixedPkg"'), ("PACKAGE", "pkg_price"), ("PACKAGE", "pkg_util"), ("FUNCTION", "f_double"),
               ("VIEW", "v_items"), ("SEQUENCE", "audit_seq"), ("TABLE", "audit_log"), ("TABLE", "items")]
HAND_RENAMES = {"app.items": "stock_items", "app.v_items": "items_v", "app.f_double": "twice_it",
                "pkg_price.net": "net_price_of"}
CONVENTIONS = {"schema": "a schema per package", "dollar": "package$function", "hand": "package__function"}


def render(convention: str, app_schema: str) -> str:
    """The PostgreSQL port under a convention: schema (a schema per package), dollar (package$function in the
    application's schema) or hand (package__function in the application's schema, with the renames of the mapping
    file)."""
    text = open(os.path.join(FIX, "postgres_packages.sql"), encoding="utf-8").read()
    packages = sorted({m.group(1) for m in re.finditer(r"@(\w+)\.\w+@", text)} - {"app"})

    def name(m: re.Match) -> str:
        a, b = m.group(1), m.group(2)
        if convention == "hand" and "%s.%s" % (a, b) in HAND_RENAMES:
            return "%s.%s" % (app_schema, HAND_RENAMES["%s.%s" % (a, b)])
        if a == "app":
            return "%s.%s" % (app_schema, b)
        if convention == "schema":
            return "%s.%s" % (a, b)
        return "%s.%s%s%s" % (app_schema, a, "$" if convention == "dollar" else "__", b)
    head = "CREATE SCHEMA %s;\n" % app_schema
    if convention == "schema":
        head += "".join("CREATE SCHEMA %s;\n" % p for p in packages)
    body = "\n".join(l for l in text.splitlines() if not l.startswith("--"))
    return head + re.sub(r"@(\w+)\.(\w+)@", name, body)


def drop_oracle(url: str, password_env: str) -> None:
    """Drop the fixture's objects in the schema (those that are there)."""
    import oracledb
    ep = parse(url, password_env)
    con = oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))
    cur = con.cursor()
    for typ, name in ORA_OBJECTS:
        try:
            cur.execute("DROP %s %s%s" % (typ, name, " PURGE" if typ == "TABLE" else ""))
        except oracledb.DatabaseError:
            pass  # not there
    con.close()


def load_oracle(url: str, password_env: str) -> None:
    """Drop the fixture's objects in the schema, then create them (statements separated by lines holding '/')."""
    import oracledb
    drop_oracle(url, password_env)
    ep = parse(url, password_env)
    con = oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))
    cur = con.cursor()
    text = open(os.path.join(FIX, "oracle_packages.sql"), encoding="utf-8").read()
    for st in re.split(r"(?m)^/\s*$", text):
        st = "\n".join(l for l in st.splitlines() if not l.startswith("-- ")).strip()
        if st:
            cur.execute(st)
    cur.execute("SELECT object_name, object_type FROM user_objects WHERE status <> 'VALID'")
    bad = cur.fetchall()
    con.close()
    assert not bad, bad


def load_postgres(url: str, password_env: str, database: str, convention: str, app_schema: str) -> str:
    """A new database holding the port under a convention; returns its URL (without schemas)."""
    from sqlverify.engines import connect
    eng = connect(parse(url, password_env))
    eng.run("DROP DATABASE IF EXISTS %s" % database)
    r = eng.run("CREATE DATABASE %s" % database)
    eng.close()
    assert r.ok, r.error
    base = url.split("?")[0].rsplit("/", 1)[0] + "/" + database
    eng = connect(parse(base, password_env))
    r = eng.run(render(convention, app_schema))
    eng.close()
    assert r.ok, r.error
    return base


def drop_postgres(url: str, password_env: str, database: str) -> None:
    from sqlverify.engines import connect
    eng = connect(parse(url, password_env))
    eng.run("DROP DATABASE IF EXISTS %s WITH (FORCE)" % database)
    eng.close()


def _counts(url: str, password_env: str, tables: list[str]) -> dict:
    from sqlverify.engines import connect
    eng = connect(parse(url, password_env))
    out = {t: eng.run("SELECT COUNT(*) FROM %s" % t).rows for t in tables}
    eng.close()
    return out


@pytest.fixture(scope="module")
def oracle_loaded() -> Iterator[str]:
    load_oracle(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    yield ORA
    drop_oracle(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")  # the objects are removed at the end, as CONTRIBUTING.md says


def _run(tmp_path: os.PathLike, target: str, *extra: str) -> tuple[int, dict]:
    out = os.path.join(str(tmp_path), "out")
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", ORA, "--target", target, "--source-password-env", "SQLVERIFY_TEST_ORA_PASSWORD",
                     "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--copy-rows", "--out", out] +
                    list(extra))
    return code, json.load(open(os.path.join(out, "report.json"), encoding="utf-8"))


EXPECTED = {  # package routine -> the verdict, or the start of the reason it is left out
    "pkg_price.net": "NO DIFFERENCE", "pkg_price.gross": "NO DIFFERENCE", "pkg_price.label(number)": "DIFFERENT",
    "pkg_price.label(varchar2)": "NO DIFFERENCE", "pkg_price.ratio": "DIFFERENT", "pkg_price.with_tax": "NO DIFFERENCE",
    "pkg_price.next_ticket": "NO DIFFERENCE", "pkg_price.discounted": "NO DIFFERENCE",
    "pkg_price.doubled": "NO DIFFERENCE", "pkg_util.twice": "NO DIFFERENCE", "mixedpkg.calc": "NO DIFFERENCE",
    "pkg_price.log_price": "changes data", "pkg_price.is_cheap": "NO DIFFERENCE",
    "pkg_price.split": "an OUT or IN OUT parameter", "pkg_price.audit_auto": "changes data",
    "pkg_price.via_util": "changes data", "pkg_price.dyn_count": "dynamic SQL",
    "pkg_price.obj_count": "not comparable", "pkg_price.fmt": "a PL/SQL-only type: a record",
    "pkg_price.amb(number)": "an overload that cannot be called without doubt",
    "pkg_price.amb(number, number)": "NO DIFFERENCE",
    "pkg_price.pick(number)": "an overload that cannot be paired without doubt",
    "pkg_price.pick(binary_double)": "an overload that cannot be paired without doubt",
    "pkg_price.missing_on_target": "no counterpart", "pkg_price.reprice": "a procedure",
    "pkg_util.touch": "a procedure", "pkg_price.round_it": "private", "pkg_price.write_log": "private"}


@pytest.mark.parametrize("convention", list(CONVENTIONS))
def test_package_functions_under_each_convention(oracle_loaded: str, convention: str, tmp_path: os.PathLike) -> None:
    database = pg_database("sqlverify_pk_%s" % convention)
    app = "shop" if convention == "hand" else "app"
    base = load_postgres(PG, "SQLVERIFY_TEST_PG_PASSWORD", database, convention, app)
    try:
        extra = ["--mapping", os.path.join(FIX, "mapping_hand_port.toml")] if convention == "hand" else []
        target = base if convention == "hand" else base + "?schema=app"
        before = _counts(ORA, "SQLVERIFY_TEST_ORA_PASSWORD", ["items", "audit_log"])
        code, res = _run(tmp_path, target, *(extra + edges_rule(str(tmp_path))))
        assert code == 1
        only_edges_set_aside(res)
        assert _counts(ORA, "SQLVERIFY_TEST_ORA_PASSWORD", ["items", "audit_log"]) == before
        assert res["tables_after_calls"]["changed"] == []
        routines = {r["name"]: r for r in res["packages"]["routines"]}
        assert set(routines) == set(EXPECTED), sorted(set(routines) ^ set(EXPECTED))
        for name, want in EXPECTED.items():
            r = routines[name]
            got = r.get("verdict") or r.get("left_out", "")
            if name == "pkg_price.is_cheap" and got.startswith("a PL/SQL-only type on this server: BOOLEAN"):
                continue  # an Oracle server before 23ai: SQL cannot pass BOOLEAN, and the reason says so
            assert got.startswith(want), (name, got)
        naming = res["packages"]["naming"]
        want_conv = {"schema": "schema", "dollar": "dollar", "hand": "double-underscore"}[convention]
        assert naming["PKG_PRICE"]["convention"] == want_conv, naming
        # every paired package function names its target; the target of net in the hand port comes from the file
        assert routines["pkg_price.net"]["target"] == ("shop.net_price_of" if convention == "hand" else
                                                       {"schema": "pkg_price.net", "dollar": "app.pkg_price$net"}[
                                                           convention])
        assert routines["pkg_price.is_cheap"]["target"]  # left out, and still paired
        assert "reads PKG_PRICE.G_RATE" in routines["pkg_price.with_tax"]["package_state"]
        assert "sets PKG_PRICE.G_COUNTER" in routines["pkg_price.next_ticket"]["package_state"]
        assert res["packages"]["per_package"]["PKG_PRICE"]["private"] == 2
        # unmatched objects, with the nearest name
        um = {x["name"]: x for x in res["unmatched"]["source_only"]}
        assert um["pkg_price.missing_on_target"]["nearest"].endswith("missing_on_targt")
        # the views and the standalone function keep their verdicts under every convention
        objs = {o["name"]: o for o in res["objects"]}
        assert objs["v_items"]["verdict"] == "SAME ON n" and objs["f_double"]["verdict"] == "NO DIFFERENCE IN n CALLS"
        if convention == "hand":
            entries = {e["source"]: e["status"] for e in res["mapping"]["entries"]}
            assert entries["PKG_PRICE.NO_SUCH_FUNCTION"].startswith("source: matches nothing")
            assert res["mapping"]["not_applied"] == 1
            assert objs["v_items"]["paired_by"] == "mapping file"
    finally:
        drop_postgres(PG, "SQLVERIFY_TEST_PG_PASSWORD", database)


def test_plan_only_shows_the_pairing_and_calls_nothing(oracle_loaded: str, tmp_path: os.PathLike,
                                                       capsys: pytest.CaptureFixture) -> None:
    database = pg_database("sqlverify_pk_plan")
    base = load_postgres(PG, "SQLVERIFY_TEST_PG_PASSWORD", database, "dollar", "app")
    try:
        out = os.path.join(str(tmp_path), "out")
        code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                         "--source", ORA, "--target", base + "?schema=app", "--source-password-env",
                         "SQLVERIFY_TEST_ORA_PASSWORD", "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD",
                         "--plan-only", "--out", out])
        assert code == 0
        md = capsys.readouterr().out
        assert "| package function | APP.PKG_PRICE.NET(NUMBER) | app.pkg_price$net(numeric) | naming convention " \
               "package$function (detected from the target) |" in md
        res = json.load(open(os.path.join(out, "report.json"), encoding="utf-8"))
        assert res["plan_only"] and not res["objects"] and "tables_after_calls" not in res
    finally:
        drop_postgres(PG, "SQLVERIFY_TEST_PG_PASSWORD", database)
