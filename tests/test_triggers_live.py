"""Phase 3 live: triggers compared by the effects of the same statements on both sides, Oracle against PostgreSQL,
and the four fixes of the procedures (a cursor ported as rows, OUT parameters as the columns of a row, procedures in
the plan and among the unmatched objects, sequences that moved read from the session's CURRVAL). Skipped unless
SQLVERIFY_TEST_ORA (a schema used for tests only: the objects of tests/fixtures/oracle_triggers.sql, all named TG_...,
are dropped and created in it) with SQLVERIFY_TEST_ORA_PASSWORD, and SQLVERIFY_TEST_PG with SQLVERIFY_TEST_PG_PASSWORD
(a user that may create databases: the database sqlverify_triggers is dropped and created) are set.

What is shown: without the two options no trigger statement is run and no table or sequence moves; with them each
table and event gets the verdict its fixture was written for, triggers are paired by timing and level, never by name,
the autonomous trigger's statements are never run (its landing table stays empty), the sequences that moved are
listed, every table holds the same rows after the run, and the guard stops a statement that ends the transaction."""
from __future__ import annotations

import json
import os

import pytest

from triggers_fixtures import drop_oracle, drop_postgres, load_oracle, load_postgres, oracle_count, oracle_state, \
    postgres_state
from sqlverify import cli, triggers
from sqlverify.engines.base import TransactionEscaped  # noqa: F401  (the guard's exception, raised in the run)

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
OPEN = ["--compare-effects"]
# the statement counts include, since the fifth round, the character columns at their declared sizes (N and N + 1
# characters; the fixture's text is declared in CHAR, as its port counts it)
EXPECTED = {
    "tg_accounts:insert": "NO DIFFERENCE IN 9 STATEMENTS", "tg_accounts:update": "NO DIFFERENCE IN 39 STATEMENTS",
    "tg_accounts:delete": "NO DIFFERENCE IN 3 STATEMENTS", "tg_orders:insert": "NO DIFFERENCE IN 3 STATEMENTS",
    "tg_limits:update": "NO DIFFERENCE IN 13 STATEMENTS", "tg_limits2:update": "DIFFERENT EFFECTS",
    "tg_limits3:update": "ERROR ON ONE SIDE", "tg_stamp_d:update": "DIFFERENT EFFECTS",
    "tg_seq_d:insert": "ERROR ON ONE SIDE", "tg_audit_d:delete": "DIFFERENT EFFECTS",
    "tg_items:update": "DIFFERENT EFFECTS", "tg_prices:update": "DIFFERENT EFFECTS",
    "tg_notes:insert": "ONE SIDE ONLY", "tg_notes:update": "ONE SIDE ONLY",
    "tg_parts:delete": "NO DIFFERENCE IN 2 STATEMENTS", "tg_auto_t:update": "NO DIFFERENCE IN 13 STATEMENTS",
    "tg_names:insert": "DIFFERENT EFFECTS", "tg_names:update": "DIFFERENT EFFECTS",
    "tg_codes:insert": "DIFFERENT EFFECTS", "tg_codes:update": "DIFFERENT EFFECTS",
    "tg_codes_ok:insert": "NO DIFFERENCE IN 13 STATEMENTS", "tg_codes_ok:update": "NO DIFFERENCE IN 13 STATEMENTS"}
# 0.3.0: an UPDATE that shifts the numeric primary key by one over two rows one apart (`triggers.KEY_SHIFT`) fails on
# PostgreSQL only with a duplicate key (checked row by row there, at the end of the statement on Oracle); these entries,
# which agreed in every other statement, are ERROR ON ONE SIDE by that statement alone
KEY_SHIFTED = ("tg_accounts:update", "tg_limits:update", "tg_auto_t:update", "tg_codes_ok:update")
EXPECTED.update({n: "ERROR ON ONE SIDE" for n in KEY_SHIFTED})


@pytest.fixture(scope="module")
def estate() -> str:
    load_oracle(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    yield load_postgres(PG, "SQLVERIFY_TEST_PG_PASSWORD")
    drop_oracle(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    drop_postgres(PG, "SQLVERIFY_TEST_PG_PASSWORD")


def _run(target: str, out: str, extra: list, monkeypatch: pytest.MonkeyPatch) -> tuple[int, dict]:
    monkeypatch.setenv("SQLVERIFY_SOURCE_PASSWORD", os.environ["SQLVERIFY_TEST_ORA_PASSWORD"])
    monkeypatch.setenv("SQLVERIFY_TARGET_PASSWORD", os.environ["SQLVERIFY_TEST_PG_PASSWORD"])
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", ORA, "--target", target, "--out", out, "--only", "^tg_"] + extra)
    path = os.path.join(out, "report.json")
    return code, (json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {})


def _states() -> tuple[dict, dict]:
    return oracle_state(ORA, "SQLVERIFY_TEST_ORA_PASSWORD"), postgres_state(PG, "SQLVERIFY_TEST_PG_PASSWORD")


def _tables(st: tuple[dict, dict]) -> tuple[dict, dict]:
    return tuple({k: v for k, v in x.items() if not k.startswith("seq ")} for x in st)  # type: ignore[return-value]


def test_without_the_door_no_trigger_statement_is_run(estate: str, tmp_path: os.PathLike,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    before = _states()
    code, res = _run(estate, os.path.join(str(tmp_path), "closed"), [], monkeypatch)
    assert code == 0
    assert _states() == before, "a table or a sequence moved without the door"
    assert not any(o["kind"] == "trigger" for o in res["objects"]) and "triggers" not in res
    # upgrade-mode fix round: without the door every table's triggers are listed in left_out, by the names a run with
    # the door gives them, with a reason that names the two options; nothing is run and no verdict changes
    listed = {x["name"]: x["reason"] for x in res["left_out"] if x["kind"] == "trigger"}
    assert set(EXPECTED) <= set(listed), sorted(set(EXPECTED) - set(listed))
    assert all("--compare-effects, --source-is-a-copy and --target-is-a-copy" in r for r in listed.values()), listed
    assert all("--compare-effects, --source-is-a-copy and --target-is-a-copy" in x["reason"] for x in res["left_out"]
               if x["kind"] == "procedure")


def test_triggers_by_their_effects(estate: str, tmp_path: os.PathLike, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _states()
    code, res = _run(estate, os.path.join(str(tmp_path), "open"), OPEN, monkeypatch)
    after = _states()
    assert code == 1
    assert _tables(after) == _tables(before), "a table holds other rows after the run"
    assert oracle_count(ORA, "SQLVERIFY_TEST_ORA_PASSWORD", "TG_AUTO_LAND") == 0
    got = {o["name"]: o["verdict_text"] for o in res["objects"] if o["kind"] == "trigger"}
    assert got == EXPECTED
    by = {o["name"]: o for o in res["objects"]}
    for n in KEY_SHIFTED:
        off = [c for c in by[n]["calls"] if c["outcome"] not in ("same", "error_both")]
        assert off and all(c["values_from"] == triggers.KEY_SHIFT and c["outcome"] == "error_target" and
                           "duplicate key" in c["target"]["error"] for c in off), (n, off)
        assert "pg-unique-key-checked-row-by-row" in [c["id"] for c in by[n].get("causes", [])], by[n].get("causes")
    # paired by timing and level, never by name: one Oracle trigger for three events, three PostgreSQL triggers
    for ev, t in (("insert", "tg_acc_ai"), ("update", "tg_acc_au"), ("delete", "tg_acc_ad")):
        pairs = by["tg_accounts:" + ev]["triggers"]["pairs"]
        assert any(p["source"] == "APP.TG_ACC_AUDIT" and p["target"] == "app4." + t for p in pairs), pairs
    assert any(p["source"] == "APP.TG_ACC_BAL" and p["target"] == "app4.tg_acc_bal" and "columns" in p["note"]
               for p in by["tg_accounts:update"]["triggers"]["pairs"])
    assert "on the target fires on INSERT" in by["tg_notes:insert"]["one_sided"]
    # T2: a trigger on one side only is a difference of its own kind, counted among those that differ
    assert by["tg_notes:insert"]["reason"].startswith("ONE SIDE ONLY: a trigger on the source (APP.TG_NOTES_BI)")
    assert res["summary"]["differ"] >= sum(v in ("DIFFERENT EFFECTS", "ERROR ON ONE SIDE", "ONE SIDE ONLY")
                                           for v in EXPECTED.values())
    # T1: the columns the triggers read take the values a function's parameter would: trailing blanks, NULL
    assert by["tg_names:update"]["columns_read"] == ["name"] and by["tg_names:update"]["statements_varied"] > 0
    assert any("trailing blanks" in c["values"][0] for c in by["tg_names:update"]["evidence"]["differing_calls"])
    assert any("code set to NULL" in c["values"][0] for c in by["tg_codes:insert"]["evidence"]["differing_calls"])
    assert all(o.get("statements_run") for o in res["objects"] if o["kind"] == "trigger")
    # T3: a cursor routine whose parameter is compared with a date column gets that column's days
    ev = by["tg_events_on"]
    assert ev["verdict_text"] == "DIFFERENT EFFECTS"
    assert any(c.get("values_from") in ("from the data", "from the data at midnight or another time of day")
               for c in ev["evidence"]["differing_calls"])
    assert "compared in the texts with: p_day: tg_events.happened" in " ".join(ev["notes"])
    assert {"table": "tg_notes", "side": "source"} in res["triggers"]["one_sided"]
    # what differs, as the fixture was written
    d = by["tg_prices:update"]["evidence"]["differing_calls"][0]
    assert d["tid"].startswith("a") and d["differences"][0]["what"] == "a table written on the source only"
    assert by["tg_limits2:update"]["evidence"]["differing_calls"][0]["differences"][0]["what"] == "a different error"
    assert any("tg_audit.id" == c for c in by["tg_accounts:insert"]["by_nature"]["columns"])
    # the compound trigger takes part like any other
    assert by["tg_parts:delete"]["triggers"]["source"][0]["timing"] == "COMPOUND"
    # left out: the autonomous trigger's event (never run), the INSTEAD OF trigger, the DDL trigger
    lo = {x["name"]: x["reason"] for x in res["left_out"] if x["kind"] == "trigger"}
    assert "autonomous transaction" in lo["tg_auto_t:insert"]
    assert "INSTEAD OF" in lo["tg_acc_v:insert"]
    assert "DDL and system triggers" in lo["APP.TG_SCHEMA_DDL"]
    # the sequences that moved, with the entries that moved them; on Oracle read from the session's CURRVAL
    moved = {(m["side"], m["sequence"].lower()): m for m in res["effects"]["sequences_moved"]}
    assert ("source", "app.tg_aud_seq") in moved and ("target", "app4.tg_aud_seq") in moved
    assert "tg_orders:insert" in moved[("source", "app.tg_ord_seq")]["by"]
    assert not any(m.get("read_by") for m in moved.values())
    # A1: a cursor ported as the rows of a set-returning function; OUT parameters as the columns of its row
    assert by["tg_acc_list"]["verdict_text"].startswith("NO DIFFERENCE IN")
    assert "REF CURSOR parameter p_cur is the rows" in by["tg_acc_list"]["pairing_note"]
    assert by["tg_acc_info"]["verdict_text"].startswith("NO DIFFERENCE IN")
    assert "are the columns of the one row" in by["tg_acc_info"]["pairing_note"]
    # A3: a procedure on the target only is an unmatched object
    assert any(x["kind"] == "procedure" and x["name"] == "tg_only_here" for x in res["unmatched"]["target_only"])
    md = open(os.path.join(str(tmp_path), "open", "report.md"), encoding="utf-8").read()
    assert "## Triggers (22 tables and events compared" in md and "triggers (table and event)" in md
    assert "### tg_items:update (trigger): DIFFERENT EFFECTS" in md


def test_a_trigger_with_conditional_compilation_that_reaches_a_committing_package_is_never_run(
        estate: str, tmp_path: os.PathLike, monkeypatch: pytest.MonkeyPatch) -> None:
    """tg_cc_prefs: its trigger, written with conditional compilation ($if $$flag $then ... $end, Oracle's inquiry
    directives, never PostgreSQL dollar quotes), calls the package TG_CC_LOGGER without parentheses, which commits in
    an autonomous transaction. With both options its two events are never run, for what the package does, and neither
    the table's rows nor the package's log table move."""
    before = _states()
    code, res = _run(estate, os.path.join(str(tmp_path), "cc"), OPEN + ["--objects", "triggers", "--exclude",
                                                                         "^tg_(?!cc_)"], monkeypatch)
    assert code == 2, code  # every trigger is left out: nothing was compared (0.4.1)
    assert _tables(_states()) == _tables(before), "a table holds other rows after the run"
    assert oracle_count(ORA, "SQLVERIFY_TEST_ORA_PASSWORD", "TG_CC_LOGS") == 0
    assert not [o["name"] for o in res["objects"] if o["kind"] == "trigger"]
    lo = {x["name"]: x["reason"] for x in res["left_out"] if x["kind"] == "trigger"}
    for ev in ("insert", "update"):
        r = lo["tg_cc_prefs:" + ev]
        assert r.startswith("never run: a trigger it fires, or what that trigger reaches, could end or leave the "
                            "transaction"), r
        assert "source: COMMIT (unit TG_CC_LOGGER)" in r and \
            "source: an autonomous transaction (unit TG_CC_LOGGER)" in r, r


def test_triggers_alone_and_the_sign_off(estate: str, tmp_path: os.PathLike, monkeypatch: pytest.MonkeyPatch) -> None:
    out1 = os.path.join(str(tmp_path), "t1")
    code, res = _run(estate, out1, OPEN + ["--objects", "triggers"], monkeypatch)
    assert code == 1 and {o["kind"] for o in res["objects"]} == {"trigger"}
    acc = os.path.join(str(tmp_path), "accept.toml")
    with open(acc, "w", encoding="utf-8") as f:
        f.write('[[accept]]\nobject = "tg_items:update"\nkind = "trigger"\nreason = "the port audits elsewhere"\n'
                'by = "the tests"\n\n[[accept]]\nobject = "tg_notes:insert"\nkind = "trigger"\n'
                'reason = "upper case is kept by the application"\nby = "the tests"\n')
    out2 = os.path.join(str(tmp_path), "t2")
    code, res2 = _run(estate, out2, OPEN + ["--objects", "triggers", "--accept", acc, "--recheck",
                                            os.path.join(out1, "report.json")], monkeypatch)
    assert code == 1
    by = {o["name"]: o for o in res2["objects"]}
    assert by["tg_items:update"].get("accepted") and by["tg_notes:insert"].get("accepted")
    assert set(by) == {n for n, v in EXPECTED.items()
                       if not v.startswith("NO DIFFERENCE")}  # only those not in agreement
    cats = {r["name"]: r["category"] for r in res2["since_last_run"]["objects"]}
    assert cats["tg_items:update"] == "UNCHANGED" and cats["tg_accounts:insert"] == "NOT RUN NOW"


def test_plan_only_lists_the_procedure_pairs_with_the_door(estate: str, tmp_path: os.PathLike,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    code, res = _run(estate, os.path.join(str(tmp_path), "plan"), ["--plan-only"], monkeypatch)
    assert code == 0
    pairs = {o["name"]: o for o in res["pairing"]["objects"] if o["kind"] == "procedure"}
    assert pairs["tg_acc_list"]["how"].endswith("not compared: procedures are compared only with --compare-effects, "
                                                "--source-is-a-copy and --target-is-a-copy")
    assert res["pairing"]["procedures"]["on_both"] >= 2
    assert any(x["name"] == "tg_only_here" for x in res["unmatched"]["target_only"])


def test_the_guard_stops_a_statement_that_ends_the_transaction(estate: str, tmp_path: os.PathLike,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """A statement is forced to be COMMIT, on each side in turn: the guard after the statement stops the run (exit
    code 2), naming the table and event."""
    real = triggers.statements
    for side in ("source", "target"):
        def forced(*a: object, **k: object) -> tuple:
            sts, notes = real(*a, **k)
            if sts:
                if side == "source":
                    sts[0].source_sql = "COMMIT"
                else:
                    sts[0].target_sql = "COMMIT"
            return sts, notes
        monkeypatch.setattr(triggers, "statements", forced)
        before = _states()
        code, _ = _run(estate, os.path.join(str(tmp_path), "g" + side), OPEN + ["--objects", "triggers", "--only",
                                                                                  "^tg_items"], monkeypatch)
        assert code == 2
        assert _tables(_states()) == _tables(before)
    monkeypatch.setattr(triggers, "statements", real)
