import pathlib
import sys

import pytest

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


# ---------------------------------------------------------------- 0.4.1: no message and no file holds a password

SECRET = "Zq9SecretX7"
FORMS = ["postgresql://u:%s@h:5432/d", "postgresql://h/db?user=u&password=%s", "postgresq://u:%s@h/d",
         "postgresql:/u:%s@h/d", "u:%s@h:5432/d", "host=h user=u password=%s", "oracle://scott/%s@h:1521/X",
         "scott/%s@//h:1521/X", "scott/%s@h:1521/X", "postgresql://u:%s#1@h/d", "postgresql://u:a/%s@h/d",
         "postgresql://u:%s[@h/d", "postgresql://u:%s\u2100@h/d", "mssql://u@h:1433;password=%s",
         "jdbc:postgresql://h/d?user=u&password=%s"]
ELSEWHERE = ["--out", "--source-password-env", "--accept", "--previous", "--recheck", "--mapping", "--time-zone", "--only",
             "--exclude", "--objects", "--call-timeout", "--package-naming", "--password", "--pasword", "--sorce", "-x",
             "--copy-rows"]


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("option", ["--source", "--target"] + ELSEWHERE)
def test_no_password_is_shown_or_stored(option: str, form: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
                                        capsys: pytest.CaptureFixture) -> None:
    from sqlverify import cli
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "run", lambda *a: (_ for _ in ()).throw(RuntimeError("refused: %s" % sys.argv)))
    value = form % SECRET
    for given in ([option, value], [option + "=" + value]):
        base = {"--source": "postgresql://u@127.0.0.1:1/d", "--target": "postgresql://u@127.0.0.1:1/e", "--out": "out"}
        base.pop(option, None)
        argv = [x for kv in base.items() for x in kv] + given
        monkeypatch.setattr(sys, "argv", ["sqlverify"] + argv)
        try:
            code = cli.main(argv)
        except SystemExit as e:
            code = e.code
        shown = capsys.readouterr()
        assert code == 2 and SECRET not in shown.out + shown.err, shown.err
        assert not [p for p in tmp_path.rglob("*") if SECRET in str(p)]


def test_ordinary_values_are_still_named_in_the_messages(capsys: pytest.CaptureFixture) -> None:
    from sqlverify import cli
    with pytest.raises(SystemExit):
        cli.main(["--source", "postgresql://u@h/d", "--target", "postgresql://u@h/d", "--out", "o", "--sorce", "x"])
    assert "unrecognized arguments: --sorce" in capsys.readouterr().err
    with pytest.raises(ValueError, match="unknown engine 'mysql'"):
        parse("mysql://u@h/d", "NONE")


@pytest.mark.parametrize("given", [
    ["--source-password", "%s"], ["--source-password=%s"], ["--target-password", "%s"], ["-p%s"], ["-p", "%s"], ["-v%s"],
    ["--%s"], ["--source-password%s"], ["--sorce%s"], ["--source-password-env", "%s"], ["--target-password-env=%s"], ["--package-naming", "%s"],
    ["--call-timeout", "%s"], ["--copy-rows=%s"], ["%s"], ["--source", "postgresql://u@%s@127.0.0.1:1/d"],
    ["--source", "postgresql://postgres@%s@127.0.0.1:1/d?schema=a"], ["--only", "u@%s@h"], ["--out", "u@%s@h"],
    ["--source", "postgresql://u;%s@127.0.0.1:1/d"], ["--source", "postgresql://127.0.0.1:1/d", "--source-password", "%s"],
    ["--source", "postgresql://127.0.0.1:1/d", "--source-password-env", "%s"]])
@pytest.mark.parametrize("secret", ["hunterx", "Zq9SecretX7", "it's\\me"])
def test_a_password_typed_in_the_wrong_place_is_not_shown(given: list, secret: str, tmp_path: pathlib.Path,
                                                          monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from sqlverify import cli
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "run", lambda *a: (_ for _ in ()).throw(RuntimeError("refused")))
    base = {"--source": "postgresql://u@127.0.0.1:1/d", "--target": "postgresql://u@127.0.0.1:1/e", "--out": "out"}
    given = [x % secret if "%s" in x else x for x in given]
    argv = [x for k, v in base.items() if k not in given for x in (k, v)] + given
    try:
        code = cli.main(argv)
    except SystemExit as e:
        code = e.code
    shown = capsys.readouterr()
    assert code == (0 if given == ["-vhunterx"] else 2)  # -v -h: the help
    assert secret not in shown.out + shown.err, shown.err
    assert not [p for p in tmp_path.rglob("*") if secret in str(p)]


def test_an_option_is_written_in_full_and_a_variable_is_named_when_it_is_set(monkeypatch: pytest.MonkeyPatch,
                                                                             capsys: pytest.CaptureFixture) -> None:
    from sqlverify import cli
    base = ["--source", "postgresql://u@h/d", "--target", "postgresql://u@h/d", "--out", "o"]
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(base + ["--copy"])
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(base + ["--source-password", "x"])
    err = capsys.readouterr().err
    assert "--source-password (no option; --source-password-env is one), argument number 8" in err
    assert cli.build_parser().parse_args(base + ["--copy-rows"]).copy_rows
    monkeypatch.setenv("MY_VARIABLE", "x")
    for name, shown in (("SQLVERIFY_SOURCE_PASSWORD", True), ("MY_VARIABLE", True), ("NOT_SET_ANYWHERE", False)):
        with pytest.raises(ValueError, match="names no user") as e:
            parse("postgresql://h/d", name)
        assert (name in str(e.value)) == shown
    assert parse("postgresql://a%40b@h/d", "NONE").user == "a@b"  # written as it must be
    assert parse("postgresql://u:p@ss@h/d", "NONE").password == "p@ss"


@pytest.mark.parametrize("password,message,want", [
    ("postgres", 'PostgreSQL: connection failed for user "postgres" at postgres:postgres@h',
     'PostgreSQL: connection failed for user "postgres" at postgres:(password not shown)@h'),
    ("app", 'user "app" of application app: password=app', 'user "app" of application app: password=(password not shown)'),
    ("failed", "connection failed: scott/failed@h", "connection failed: scott/(password not shown)@h"),
    ("Zq9SecretX7", "bad Zq9SecretX7, password='Zq9SecretX7' xZq9SecretX7x",
     "bad (password not shown), password='(password not shown)' x(password not shown)x"),
    ("hunterx", "bad hunterx, hunterxes", "bad (password not shown), hunterxes"),
    ("a b$c", "bad a b$c.", "bad (password not shown)."), ("x", "xx x: password: x", "xx x: password: (password not shown)"),
])
def test_a_password_is_cut_out_where_it_stands(password: str, message: str, want: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlverify import cli
    monkeypatch.setenv("SQLVERIFY_SOURCE_PASSWORD", password)
    monkeypatch.delenv("SQLVERIFY_TARGET_PASSWORD", raising=False)
    a = cli.build_parser().parse_args(["--source", "postgresql://app@h:1/d", "--target", "postgresql://postgres@h:1/e",
                                       "--out", "o"])
    assert cli.without_passwords(message, a) == want
