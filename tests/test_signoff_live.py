"""Phase 2, the sign-off workflow, live, on a small application of its own (tests/fixtures/oracle_signoff.sql, its
port tests/fixtures/postgres_signoff.sql and the second state of the port, postgres_signoff_b.sql; every object is
named so_...). Skipped unless both servers are named, as in tests/test_fixes_live.py: SQLVERIFY_TEST_ORA (a schema
used for nothing else; the test drops and creates its so_ objects there, and drops them at the end) with
SQLVERIFY_TEST_ORA_PASSWORD, and SQLVERIFY_TEST_PG with SQLVERIFY_TEST_PG_PASSWORD (a user that may create
databases; the database sqlverify_signoff is created and dropped).

Checked, in this order (the last tests change the target into its second state): every tolerance rule makes its
planted difference agree and leaves every trap a difference; accepted objects do not count, and the entries that no
longer fit are listed with their kind; the start of an acceptance file is refused until reasons are written, then
accepts every difference; two runs on unchanged databases give the same verdicts and calls and an empty NEW, FIXED
and CHANGED, with the clock and random objects UNDEFINED both times; after the second state, every object falls in
the category its fixture states; a recheck runs only the objects not in agreement; the source's rows never change."""
from __future__ import annotations

import json
import os
import re
import tomllib

import pytest

from sqlverify import cli
from sqlverify.endpoint import parse
from live_names import pg_database

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
DATABASE = pg_database("sqlverify_signoff")
# 0.3.0: with the rule that sets aside the calls at the edges of the number types (numbers 1E126, 1E-131, ... at which
# the engines differ in almost any function of a number), so that the four value rules are read as before
RULES = "[rules]\nsignificant_digits = 15\ntrailing_blanks = true\nempty_string_as_null = true\n" \
        "timestamps_to_the_second = true\nnumber_edges_set_aside = true\n"


def _oracle(statements: list[str]) -> list:
    import oracledb
    ep = parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    con = oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))
    cur = con.cursor()
    out = []
    for st in statements:
        cur.execute(st)
        out.append(cur.fetchall() if cur.description else None)
    con.commit()
    con.close()
    return out


def _drop_oracle() -> None:
    (objs,) = _oracle(["SELECT object_type, object_name FROM user_objects WHERE object_name LIKE 'SO\\_%' ESCAPE '\\' "
                       "AND object_type IN ('VIEW', 'FUNCTION', 'TABLE')"])
    _oracle(["DROP %s %s%s" % (t, n, " PURGE" if t == "TABLE" else "") for t, n in objs])


def _pg(sql: str, database: str | None = None) -> None:
    from sqlverify.engines import connect
    url = PG if database is None else PG.split("?")[0].rsplit("/", 1)[0] + "/" + database
    eng = connect(parse(url, "SQLVERIFY_TEST_PG_PASSWORD"))
    r = eng.run(sql)
    eng.close()
    assert r.ok, r.error


SOURCE_ROWS = "SELECT COUNT(*), SUM(id), SUM(price), MAX(name), MAX(made) FROM so_items"


def _source_rows() -> list[str]:
    """The source table's rows summed up, as text (the driver returns Decimal or int depending on its settings)."""
    return [str(x) for x in _oracle([SOURCE_ROWS])[0][0]]


@pytest.fixture(scope="module")
def target() -> str:
    """The Oracle objects and the first state of the PostgreSQL port; returns the target URL. Removed at the end."""
    _drop_oracle()
    text = open(os.path.join(FIX, "oracle_signoff.sql"), encoding="utf-8").read()
    _oracle([st for st in ("\n".join(l for l in s.splitlines() if not l.startswith("-- ")).strip()
                           for s in re.split(r"(?m)^/\s*$", text)) if st])
    (bad,) = _oracle(["SELECT object_name FROM user_objects WHERE status <> 'VALID' AND object_name LIKE 'SO\\_%' "
                      "ESCAPE '\\'"])
    assert bad == [], bad
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    _pg("CREATE DATABASE %s" % DATABASE)
    _pg(open(os.path.join(FIX, "postgres_signoff.sql"), encoding="utf-8").read(), DATABASE)
    before = _source_rows()
    yield PG.split("?")[0].rsplit("/", 1)[0] + "/" + DATABASE + "?schema=app"
    assert _source_rows() == before  # no row of the source changed in any run
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    _drop_oracle()


def _run(tmp_path: os.PathLike, target: str, name: str, *extra: str) -> tuple[int, dict]:
    out = os.path.join(str(tmp_path), name)
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", ORA, "--target", target, "--source-password-env", "SQLVERIFY_TEST_ORA_PASSWORD",
                     "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--copy-rows", "--out", out] +
                    list(extra))
    rep = json.load(open(os.path.join(out, "report.json"), encoding="utf-8")) if code != 2 else {}
    return code, rep


def _file(tmp_path: os.PathLike, name: str, body: str) -> str:
    p = os.path.join(str(tmp_path), name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(body)
    return p


def _by(rep: dict) -> dict:
    return {o["name"]: o for o in rep["objects"]}


def _entry(obj: str, extra: str = "") -> str:
    return '[[accept]]\nobject = "%s"\nreason = "known"\nby = "the test"\n%s\n' % (obj, extra)


# what each object reads strictly, and under the four rules (the traps stay differences)
STRICT = {"so_v_same": "SAME ON 5", "so_v_digits": "DIFFERENT", "so_v_mix": "DIFFERENT", "so_v_pad": "DIFFERENT",
          "so_v_lead": "DIFFERENT", "so_v_empty": "DIFFERENT", "so_v_blank": "DIFFERENT", "so_v_round": "DIFFERENT",
          "so_v_cut": "DIFFERENT", "so_v_hour": "DIFFERENT", "so_v_int": "DIFFERENT", "so_v_sign": "DIFFERENT",
          "so_v_shape": "SHAPE", "so_v_clock": "UNDEFINED ON THIS DATA", "so_v_rand": "UNDEFINED ON THIS DATA",
          "so_v_drop": "SAME ON 5", "so_f_ratio": "DIFFERENT", "so_f_pad": "DIFFERENT", "so_f_trim": "DIFFERENT",
          "so_f_stamp": "DIFFERENT", "so_f_real": "DIFFERENT", "so_f_mixed": "DIFFERENT",
          "so_f_same": "NO DIFFERENCE", "so_f_now": "UNDEFINED ON THIS DATA"}
UNDER_RULES = dict(STRICT, so_v_digits="SAME ON 5", so_v_pad="SAME ON 5", so_v_empty="SAME ON 5",
                   so_v_round="SAME ON 5", so_v_cut="SAME ON 5", so_f_ratio="NO DIFFERENCE",
                   so_f_pad="NO DIFFERENCE", so_f_trim="NO DIFFERENCE", so_f_stamp="NO DIFFERENCE")
RULE_OF = {"so_v_digits": "significant_digits", "so_v_pad": "trailing_blanks", "so_v_empty": "empty_string_as_null",
           "so_v_round": "timestamps_to_the_second", "so_v_cut": "timestamps_to_the_second",
           "so_f_ratio": "significant_digits", "so_f_pad": "trailing_blanks", "so_f_trim": "empty_string_as_null",
           "so_f_stamp": "timestamps_to_the_second"}


def test_tolerance_rules_cover_their_differences_and_hide_no_other(target: str, tmp_path: os.PathLike) -> None:
    code, rep = _run(tmp_path, target, "rules", "--accept", _file(tmp_path, "a.toml", RULES))
    assert code == 1
    objs = _by(rep)
    assert set(objs) == set(STRICT)
    edges_only = set()
    for n, want in STRICT.items():
        st = objs[n]["strict"]
        if want.startswith("NO DIFFERENCE") and st.get("differs_only_at_number_edges"):
            edges_only.add(n)  # 0.3.0: strictly it differs, only in calls at the edges of the number types
            continue
        assert st["verdict_text"].startswith(want), (n, st)
    for n, want in UNDER_RULES.items():
        assert objs[n]["verdict_text"].startswith(want), (n, objs[n]["verdict_text"], objs[n]["reason"])
    for n, rule in RULE_OF.items():
        assert objs[n]["agree_only_under"][rule] > 0, (n, objs[n]["agree_only_under"])
    # the traps: a real difference mixed with a rule-covered one stays, in its own column only
    assert objs["so_v_mix"]["evidence"]["differing_columns"] == ["LABEL"]
    assert objs["so_v_mix"]["agree_only_under"]["significant_digits"] == 4
    assert objs["so_v_sign"]["reason"].startswith("1 rows differ")  # the sign of row 4
    assert objs["so_f_mixed"]["reason"].startswith("1 of ")  # p = 7
    # a day of October 1582 that Oracle's calendar reads as another day is not passed (outcome not_fit), so the
    # calendars no longer make a difference that the seconds rule could not cover
    stamp = [c for c in objs["so_f_stamp"]["calls"] if "1582-10-10" in json.dumps(c["values"])]
    assert stamp and all(c["outcome"] == "not_fit" for c in stamp)
    assert rep["signoff"]["agreeing_only_under_a_rule"] == 9 + len(edges_only), edges_only
    md = open(os.path.join(str(tmp_path), "rules", "report.md"), encoding="utf-8").read()
    assert md.startswith("# sqlverify report\n\n## Sign-off summary")
    assert "Readings: strict DIFFERENT; under the rules in force SAME ON 5" in md


def test_accepted_objects_do_not_count_and_entries_that_no_longer_fit_are_listed(target: str,
                                                                                 tmp_path: os.PathLike) -> None:
    body = RULES + _entry("so_v_mix", 'columns = ["label"]') + _entry("so_v_hour", 'kind = "view"') + \
        _entry("so_f_real", "until = 2020-01-01") + _entry("so_v_gone") + _entry("so_v_same") + \
        _entry("so_v_lead", 'columns = ["id"]')
    code, rep = _run(tmp_path, target, "accept", "--accept", _file(tmp_path, "a.toml", body))
    assert code == 1
    objs = _by(rep)
    assert {n for n, o in objs.items() if o.get("accepted")} == {"so_v_mix", "so_v_hour"}
    assert {e["object"]: e["kind"] for e in rep["no_longer_fit"]} == {
        "so_f_real": "lapsed", "so_v_gone": "object does not exist", "so_v_same": "no longer differs",
        "so_v_lead": "differs outside the accepted scope"}
    rest = sorted(n for n, o in objs.items() if o["verdict"] in ("DIFFERENT", "SHAPE", "ERROR ON ONE SIDE")
                  and not o.get("accepted"))
    assert rep["signoff"]["differences_not_accepted"] == len(rest) == 7
    every = RULES + "".join(_entry(n) for n in rest + ["so_v_mix", "so_v_hour"])
    code, rep = _run(tmp_path, target, "all", "--accept", _file(tmp_path, "b.toml", every))
    assert code == 0 and rep["signoff"]["clean"] and rep["signoff"]["accepted"] == 9


def test_the_start_of_an_acceptance_file_is_refused_until_reasons_are_written(target: str,
                                                                              tmp_path: os.PathLike) -> None:
    start = os.path.join(str(tmp_path), "start.toml")
    code, rep = _run(tmp_path, target, "first", "--accept", _file(tmp_path, "r.toml", RULES),
                     "--write-acceptance", start)
    assert code == 1
    doc = tomllib.loads(open(start, encoding="utf-8").read())
    assert sorted(e["object"] for e in doc["accept"]) == sorted(
        n for n, o in _by(rep).items() if o["verdict"] in ("DIFFERENT", "SHAPE", "ERROR ON ONE SIDE"))
    assert _run(tmp_path, target, "refused", "--accept", start)[0] == 2
    text = open(start, encoding="utf-8").read().replace('reason = ""', 'reason = "accepted for the test"') \
        .replace('by = ""', 'by = "the test"')
    code, rep = _run(tmp_path, target, "accepted", "--accept", _file(tmp_path, "filled.toml", text))
    assert code == 0 and rep["signoff"]["clean"], rep["signoff"]


def _calls(rep: dict) -> dict:
    return {o["name"]: [(c["tid"], json.dumps(c["values"]), c["source_sql"], c["target_sql"]) for c in o.get("calls", [])]
            for o in rep["objects"]}


def test_two_runs_on_unchanged_databases_are_the_same(target: str, tmp_path: os.PathLike) -> None:
    acc = _file(tmp_path, "a.toml", RULES)
    _, one = _run(tmp_path, target, "one", "--accept", acc)
    _, two = _run(tmp_path, target, "two", "--accept", acc, "--previous", os.path.join(str(tmp_path), "one",
                                                                                     "report.json"))
    assert {o["name"]: o["verdict_text"] for o in one["objects"]} == {o["name"]: o["verdict_text"]
                                                                     for o in two["objects"]}
    assert _calls(one) == _calls(two)
    c = two["since_last_run"]["counts"]
    assert c["NEW"] == c["FIXED"] == c["CHANGED"] == c["APPEARED"] == c["DISAPPEARED"] == 0, c
    for n in ("so_v_clock", "so_v_rand", "so_f_now"):
        assert _by(one)[n]["verdict"] == _by(two)[n]["verdict"] == "UNDEFINED ON THIS DATA"


EXPECTED_B = {"so_v_pad": "FIXED", "so_v_shape": "FIXED", "so_f_real": "FIXED", "so_v_same": "NEW",
              "so_f_same": "NEW", "so_v_mix": "CHANGED", "so_v_hour": "CHANGED", "so_v_drop": "DISAPPEARED",
              "so_v_new": "APPEARED"}


def test_since_the_last_run_after_the_second_state_and_a_recheck(target: str, tmp_path: os.PathLike) -> None:
    _, first = _run(tmp_path, target, "a")
    _pg(open(os.path.join(FIX, "postgres_signoff_b.sql"), encoding="utf-8").read(), DATABASE)
    prev = os.path.join(str(tmp_path), "a", "report.json")
    code, rep = _run(tmp_path, target, "b", "--previous", prev, "--exit-on-new")
    assert code == 1
    cats = {r["name"]: r["category"] for r in rep["since_last_run"]["objects"]}
    # 0.3.0, without rules: so_f_same differs in the first state only at the edges of the number types, and so_f_real
    # in the second; each differs in both states, so each is CHANGED where it was NEW and FIXED
    assert _by(first)["so_f_same"].get("differs_only_at_number_edges"), _by(first)["so_f_same"]["reason"]
    assert _by(rep)["so_f_real"].get("differs_only_at_number_edges"), _by(rep)["so_f_real"]["reason"]
    assert cats == {n: dict(EXPECTED_B, so_f_same="CHANGED", so_f_real="CHANGED").get(n, "UNCHANGED")
                    for n in cats}, cats
    assert set(cats) == set(STRICT) | {"so_v_new"}
    # only the NEW and CHANGED count with --exit-on-new: once they are accepted, the exit code is 0
    acc = _file(tmp_path, "new.toml", "".join(_entry(n) for n in ("so_v_same", "so_f_same", "so_v_mix",
                                                                  "so_v_hour", "so_f_real")))
    assert _run(tmp_path, target, "b2", "--previous", prev, "--exit-on-new", "--accept", acc)[0] == 0
    # recheck: only the objects not in agreement in the report given
    code, re_ = _run(tmp_path, target, "re", "--recheck", os.path.join(str(tmp_path), "b", "report.json"))
    ran = {o["name"] for o in re_["objects"]}
    assert ran == {o["name"] for o in rep["objects"] if not o["verdict"].startswith(("SAME", "NO DIFFERENCE"))}
    c = re_["since_last_run"]["counts"]
    assert c["NOT RUN NOW"] == len(rep["objects"]) - len(ran) and c["NEW"] == c["FIXED"] == c["CHANGED"] == 0
    assert not re_["signoff"]["clean"]
