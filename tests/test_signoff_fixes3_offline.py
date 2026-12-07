"""The third fix round of the sign-off workflow, offline.

H1: variable by nature is read routine by routine, not package by package. H2: a --plan-only report says what it is
and prints no internals. H3: a view whose only difference is rows on one side lists no differing column. H4: the
acceptance file is recorded by its path as given."""
from __future__ import annotations

import json
import os
from typing import Any

import pytest

from sqlverify import acceptance, clock, history, packages, report, runner, signoff, views
from sqlverify.engines.base import Catalog, Engine, Function, Package, Param, Result, View
from sqlverify.verdicts import DIFFERENT, SHAPE

README = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "README.md"), encoding="utf-8").read()


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: Any) -> None:
    monkeypatch.setattr(views, "READ_GAP_S", 0.0)


# ---------------------------------------------------------------- H1: routine by routine

STR_SPEC = """PACKAGE pkg_str AS
  g_last VARCHAR2(30);
  FUNCTION random_code(p_len NUMBER) RETURN VARCHAR2;
  FUNCTION up(p_s VARCHAR2) RETURN VARCHAR2;
  FUNCTION padded(p_s VARCHAR2) RETURN VARCHAR2;
  FUNCTION tagged(p_s VARCHAR2) RETURN VARCHAR2;
  FUNCTION day_name(p_d DATE) RETURN VARCHAR2;
END pkg_str;"""
STR_BODY = """PACKAGE BODY pkg_str AS
  FUNCTION random_code(p_len NUMBER) RETURN VARCHAR2 IS
  BEGIN
    RETURN DBMS_RANDOM.STRING('X', p_len);
  END random_code;
  FUNCTION up(p_s VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN UPPER(p_s); END up;
  FUNCTION padded(p_s VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN RPAD(up(p_s), 10); END padded;
  FUNCTION tagged(p_s VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN p_s || '-' || random_code(4); END tagged;
  FUNCTION day_name(p_d DATE) RETURN VARCHAR2 IS BEGIN RETURN TO_CHAR(p_d, 'DAY'); END day_name;
END pkg_str;"""
USE_SPEC = """PACKAGE pkg_use AS
  FUNCTION shout(p_s VARCHAR2) RETURN VARCHAR2;
  FUNCTION ticket(p_s VARCHAR2) RETURN VARCHAR2;
END pkg_use;"""
USE_BODY = """PACKAGE BODY pkg_use AS
  FUNCTION shout(p_s VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN pkg_str.padded(p_s) || '!'; END shout;
  FUNCTION ticket(p_s VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN pkg_str.tagged(p_s); END ticket;
END pkg_use;"""
SEED_SPEC = """PACKAGE pkg_seed AS
  FUNCTION seeded RETURN NUMBER;
  FUNCTION plain(p_n NUMBER) RETURN NUMBER;
END pkg_seed;"""
SEED_BODY = """PACKAGE BODY pkg_seed AS
  g_seed NUMBER := DBMS_RANDOM.VALUE;
  FUNCTION seeded RETURN NUMBER IS BEGIN RETURN g_seed; END seeded;
  FUNCTION plain(p_n NUMBER) RETURN NUMBER IS BEGIN RETURN p_n + 1; END plain;
END pkg_seed;"""


def _pkg(name: str, spec: str, body: str) -> Package:
    pk = Package("APP", name, spec, body, "VALID", "VALID")
    for i, d in enumerate(packages.parse_spec(spec).routines, 1):
        fn = Function("APP", d.name.upper(), [Param("p%d" % j, "VARCHAR2") for j in range(len(d.params))],
                      "VARCHAR2", "", "plsql", True, False, "", "function", name)
        fn.subprogram_id = i  # type: ignore[attr-defined]
        pk.routines.append(fn)
    return pk


def _catalog(str_body: str = STR_BODY) -> Catalog:
    c = Catalog(schemas=["APP"])
    for pk in (_pkg("PKG_STR", STR_SPEC, str_body), _pkg("PKG_USE", USE_SPEC, USE_BODY),
               _pkg("PKG_SEED", SEED_SPEC, SEED_BODY)):
        c.packages[pk.key] = pk
        c.units[pk.name.lower()] = pk.spec + "\n" + pk.body
    c.units["f_short"] = "FUNCTION f_short(p VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN pkg_str.up(p); END;"
    c.units["f_code"] = "FUNCTION f_code RETURN VARCHAR2 IS BEGIN RETURN pkg_use.ticket('a'); END;"
    c.views = {("app", "v_up"): View("app", "v_up", "SELECT pkg_str.up(name) n FROM t"),
               ("app", "v_code"): View("app", "v_code", "SELECT pkg_str.random_code(4) c FROM t"),
               ("app", "v_over"): View("app", "v_over", "SELECT c FROM v_code"),
               ("app", "v_short"): View("app", "v_short", "SELECT f_short(name) s FROM t"),
               ("app", "v_plain"): View("app", "v_plain", "SELECT f_code() c FROM t")}
    return c


def _variable(c: Catalog) -> dict[str, bool]:
    cr = packages.ClockReach(c, set())
    out = {}
    for key, m in cr.models.items():
        for fn in m.pkg.routines:
            _, body = m.own[fn.subprogram_id]
            out["%s.%s" % (key[1], fn.name.lower())] = any(cr.walk(("own", key, fn.name.lower(), body or m.pkg.body),
                                                                   whole_start=not body))
    for n in ("f_short", "f_code"):
        out[n] = any(cr.text(c.units[n]))
    for k in c.views:
        out[k[1]] = cr.view(k)
    return out


def test_h1_only_the_random_routine_and_its_real_callers_are_variable() -> None:
    got = _variable(_catalog())
    assert {k for k, v in got.items() if v} == {
        "pkg_str.random_code", "pkg_str.tagged",  # the random routine and the one that calls it
        "pkg_use.ticket",  # another package's routine that calls tagged
        "pkg_seed.seeded",  # reads a variable its package initialises from DBMS_RANDOM
        "f_code",  # a standalone function calling ticket
        "v_code", "v_over", "v_plain"}  # views calling random_code, naming v_code, calling f_code
    # deterministic helpers of the same package, and every caller of them only, are not
    for n in ("pkg_str.up", "pkg_str.padded", "pkg_str.day_name", "pkg_use.shout", "pkg_seed.plain", "f_short",
              "v_up", "v_short"):
        assert got[n] is False, n
    # the reading by units (before this round) marked every function of the three packages
    old = clock.reaching(_catalog())[1]
    assert {"pkg_str", "pkg_use", "pkg_seed"} <= old


def test_h1_the_note_names_what_reaches_the_clock() -> None:
    c = _catalog()
    cr = packages.ClockReach(c, set())
    m = cr.models[("app", "pkg_use")]
    _, body = m.own[2]
    note = packages.clock_note(*cr.walk(("own", ("app", "pkg_use"), "ticket", body)))
    # tagged only calls it: the note names the routine whose own text holds the name
    assert note == clock.NOTE + "; named in PKG_STR.RANDOM_CODE"
    seeded = packages.clock_note(*cr.walk(("own", ("app", "pkg_seed"), "seeded", cr.models[("app", "pkg_seed")].own[1][1])))
    assert "the initialisation of package PKG_SEED" in seeded


def test_h1_a_body_that_cannot_be_split_is_read_whole_and_says_so() -> None:
    broken = STR_BODY.replace(" END day_name;\nEND pkg_str;", "")  # the last block is never closed
    c = _catalog(broken)
    cr = packages.ClockReach(c, set())
    assert cr.models[("app", "pkg_str")].body.problem
    labels, wholes = cr.walk(("own", ("app", "pkg_str"), "up", broken), whole_start=True)
    assert labels == [] and wholes == ["PKG_STR"]
    note = packages.clock_note(labels, wholes)
    assert note == clock.NOTE + "; the name occurs somewhere in the body of package PKG_STR, which could not be read " \
                                "routine by routine"
    assert "UP" not in note and "RANDOM_CODE" not in note  # no routine of that package is named
    # a caller in another package reaches the whole body too, and says so
    m = cr.models[("app", "pkg_use")]
    labels, wholes = cr.walk(("own", ("app", "pkg_use"), "shout", m.own[1][1]))
    assert labels == [] and wholes == ["PKG_STR"]


def test_h1_the_selection_carries_the_note_of_each_package_function() -> None:
    c = _catalog()
    t = Catalog(schemas=["app"])
    for key in c.packages:
        for fn in c.packages[key].routines:
            f = Function(key[1], fn.name.lower(), [Param("p%d" % i, "varchar") for i in range(len(fn.params))],
                         "character varying", "select 1", "sql", True, False,
                         "%s.%s" % (key[1], fn.name.lower()), "function")
            t.functions.append(f)
            t.units[f.name.lower()] = f.source
    sel = packages.select("oracle", "postgres", c, t, ["app"], ["pkg_str", "pkg_use", "pkg_seed"], set(), "auto",
                          None, set())
    notes = {fp.name: fp.clock_note for fp in sel.eligible}
    assert notes["pkg_str.random_code"] and notes["pkg_use.ticket"] and notes["pkg_seed.seeded"]
    assert notes["pkg_str.up"] == notes["pkg_use.shout"] == notes["pkg_seed.plain"] == ""


def test_h1_on_postgresql_each_function_by_its_own_text() -> None:
    units = {"random_code": "select upper(substr(md5(random()::text), 1, p_len))",
             "up": "select upper(p_s)", "tagged": "select p_s || '-' || pkg_str.random_code(4)",
             "shout": "select pkg_str.up(p_s) || '!'"}
    c = Catalog(schemas=["app"])
    c.units = units
    reach = clock.reaching(c)[1]
    assert reach == {"random_code", "tagged"}
    assert not clock.function_reaches(units["shout"], reach, units, "shout")
    # an overload of the same name that reaches the clock does not make this one variable
    assert not clock.function_reaches("select up(p_s)", {"up"}, {"up": "x"}, "up")


def test_h1_the_readme_states_the_routine_rule_and_the_limits() -> None:
    flat = " ".join(README.split())
    assert "routine by routine" in flat
    assert "A variable of a package that a routine sets from the clock is not followed" in flat
    assert "a name anywhere in the package counts for every function of the package" not in flat


# ---------------------------------------------------------------- H2: the plan-only report

def test_h2_a_plan_only_report_has_its_own_summary_and_no_internals() -> None:
    res = {"tool": {"name": "sqlverify", "version": "0.1.0"}, "started": "s", "finished": "f", "seconds": 1,
           "settings": {"objects": ["views", "functions"]}, "plan_only": True, "rules_in_force": [],
           "source": {"endpoint": "oracle://app@h:1521/S", "version": "Oracle 23"},
           "target": {"endpoint": "postgres://app@h:5432/d", "version": "PostgreSQL 17"},
           "rows": {"mode": "verified", "summary": {"identical": 7, "rows differ": 1}, "rows_held_identically": 70},
           "pairing": {"by": "name", "tables": {"on_both": 8, "source_only": ["t9"], "target_only": [], "ambiguous": []},
                       "views": {"on_both": 3, "source_only": [], "target_only": ["v9"], "ambiguous": []},
                       "functions": {"compared": 4, "left_out": 2},
                       "objects": [{"kind": "view", "name": "v", "source": "APP.V", "target": "app.v",
                                    "how": "same name"}]},
           "objects": [], "left_out": [{"kind": "function", "name": "f_out", "reason": "changes data"}]}
    md = report.markdown(res)
    assert "## Plan summary" in md
    assert "Plan only: nothing was compared and no function was called." in md
    assert "{'identical'" not in md and "```" not in md
    assert "identical 7, rows differ 1" in md
    assert "| views | 3 | 0 | 1 |" in md


def test_h2_the_readme_says_what_a_plan_only_report_opens_with() -> None:
    flat = " ".join(README.split())
    assert "a `--plan-only` report opens with a plan summary instead" in flat


# ---------------------------------------------------------------- H3: rows on one side only

class _Stub(Engine):
    def __init__(self, cols: list, rows: list) -> None:
        super().__init__(None)
        self.cols, self.rows_ = cols, rows

    def run(self, sql: str) -> Result:
        return Result(list(self.cols), [] if sql.endswith("WHERE 1 = 0") else self.rows_)


COLS = [("ID", "NUMBER"), ("NAME", "VARCHAR2")]


def _view(src: list, tgt: list) -> dict:
    v = View("APP", "V")
    rec = views.compare_view(_Stub(COLS, src), _Stub(COLS, tgt), v, v)
    return dict(rec, name="v", source="APP.V", target="app.v", kind="view")


def test_h3_extra_rows_with_no_paired_row_list_no_differing_column() -> None:
    rows = [[{"dec": "1"}, "a"], [{"dec": "2"}, "b"]]
    rec = _view(rows, rows + [[{"dec": "3"}, "c"]])
    assert rec["verdict"] == SHAPE
    assert rec["evidence"]["differing_columns"] == [] and rec["evidence"]["differing_rows"] == [0, 1]
    assert "rows on one side only: 0 on the source, 1 on the target" in rec["reason"]
    assert not any(w["way"] == "changed value" for w in rec["ways"])
    # the same row count, rows that pair with no row of the other side by any column
    rec = _view(rows, [[{"dec": "8"}, "x"], [{"dec": "9"}, "y"]])
    assert rec["verdict"] == DIFFERENT and rec["evidence"]["differing_columns"] == []
    assert rec["reason"].startswith("rows on one side only: 2 on the source, 2 on the target")
    # a value difference in a paired row still names its column
    rec = _view(rows, [[{"dec": "1"}, "a"], [{"dec": "2"}, "B"]])
    assert rec["evidence"]["differing_columns"] == ["NAME"]


def test_h3_the_template_has_no_columns_and_says_what_differs(tmp_path: Any) -> None:
    rows = [[{"dec": "1"}, "a"], [{"dec": "2"}, "b"]]
    rec = _view(rows, [[{"dec": "8"}, "x"], [{"dec": "9"}, "y"]])
    res = {"tool": {"version": "0.1.0"}, "started": "s", "objects": [rec]}
    text = signoff.template(res, runner.Settings())
    assert "columns = " not in text and "rows on one side only: 2 on the source, 2 on the target" in text
    assert "values differ in" not in text
    # an entry for it accepts the row-set difference
    p = os.path.join(str(tmp_path), "a.toml")
    with open(p, "w", encoding="utf-8") as f:
        f.write('[[accept]]\nobject = "v"\nkind = "view"\nreason = "extra rows"\nby = "the administrator"\n')
    r2 = {"objects": [dict(rec)], "left_out": [], "not_selected": [], "settings": {"objects": ["views"]}}
    acceptance.apply(acceptance.load(p), r2, __import__("datetime").date(2026, 1, 1))
    assert r2["objects"][0].get("accepted")
    # an entry with columns does not accept it
    with open(p, "w", encoding="utf-8") as f:
        f.write('[[accept]]\nobject = "v"\ncolumns = ["name"]\nreason = "x"\nby = "the administrator"\n')
    r3 = {"objects": [dict(rec)], "left_out": [], "not_selected": [], "settings": {"objects": ["views"]}}
    acceptance.apply(acceptance.load(p), r3, __import__("datetime").date(2026, 1, 1))
    assert not r3["objects"][0].get("accepted")
    assert "rows on one side only" in r3["no_longer_fit"][0]["detail"]


def test_h3_since_the_last_run_sees_a_move_between_rows_and_values() -> None:
    rows = [[{"dec": "1"}, "a"], [{"dec": "2"}, "b"]]
    only_rows = _view(rows, [[{"dec": "8"}, "x"], [{"dec": "9"}, "y"]])
    values = _view(rows, [[{"dec": "1"}, "a"], [{"dec": "2"}, "B"]])
    cat, detail = history.category(only_rows, values)
    assert cat == history.CHANGED and "other columns differ: -, now name" in detail
    cat, detail = history.category(values, only_rows)
    assert cat == history.CHANGED and "other columns differ: name, now -" in detail
    assert history.category(only_rows, only_rows)[0] == history.UNCHANGED


# ---------------------------------------------------------------- H4: the acceptance file's path

def test_h4_the_acceptance_file_is_recorded_by_its_path_as_given(tmp_path: Any) -> None:
    p = os.path.join(str(tmp_path), "sub", "accept.toml")
    os.makedirs(os.path.dirname(p))
    with open(p, "w", encoding="utf-8") as f:
        f.write('[[accept]]\nobject = "v"\nreason = "known"\nby = "the administrator"\n')
    acc = acceptance.load(p)
    res = {"tool": {"name": "sqlverify", "version": "0.1.0"}, "started": "2026-12-05 10:00:00 UTC",
           "finished": "f", "settings": {"objects": ["views", "functions"], "acceptance": acc.describe()},
           "source": {"endpoint": "e", "version": "Oracle 23"}, "target": {"endpoint": "e", "version": "PostgreSQL 17"},
           "rows": {}, "objects": [], "left_out": [],
           "summary": {"verdicts": {}, "left_out": {}, "differ": 0, "same_with_type_change": 0},
           "rules_in_force": []}
    signoff.finish(res, runner.Settings(acceptance=acc))
    rec = res["signoff"]["record"]["acceptance_file"]
    assert rec["path"] == p and rec["file"] == "accept.toml" and len(rec["sha256"]) == 64
    assert "`%s`, SHA-256" % p in report.markdown(res)
    assert json.loads(json.dumps(acc.describe()))["path"] == p
