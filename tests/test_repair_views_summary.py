"""Repair run, change 3 (a view whose result changes between two reads: the changing columns set aside and named,
the rest compared) and change 4 (UNDEFINED and CANNOT TELL counted apart from the objects that differ; the exit code
1 only when something differs, errors on one side or has a different shape)."""
from __future__ import annotations

import itertools
from typing import Callable

import pytest

from sqlverify import cli, report, runner
from sqlverify.engines.base import Column, Engine, Result, View
from sqlverify.views import changing_columns, compare_view
from sqlverify.verdicts import CANNOT, DIFFERENT, ERROR1, NO_DIFFERENCE, SAME, SHAPE, UNDEFINED, text


class ViewStub(Engine):
    """One view whose rows are made anew at every read (read: the number of the read, from 0)."""

    def __init__(self, engine: str, columns: list[tuple[str, str]], rows: Callable[[int], list]) -> None:
        super().__init__(None)
        self.engine = engine
        self.cols = columns
        self.rows = rows
        self.reads = itertools.count()

    def run(self, sql: str) -> Result:
        if sql.endswith("WHERE 1 = 0"):
            return Result(list(self.cols), [])
        return Result(list(self.cols), self.rows(next(self.reads)))


COLS = [("DOCUMENTNO", "varchar"), ("QTY", "numeric"), ("DATEPROMISED", "timestamp")]


def _clock(n: int) -> str:
    return "TS:2026-12-04 16:26:%02d.%06d" % (n, n * 1000)


def _view(src_rows: Callable[[int], list], tgt_rows: Callable[[int], list]) -> dict:
    v = View("APP", "RV_MRP")
    return compare_view(ViewStub("oracle", COLS, src_rows), ViewStub("postgres", COLS, tgt_rows), v, v)


def test_changing_columns_are_found() -> None:
    a = [["x", 1, _clock(0)], ["y", 2, _clock(0)]]
    b = [["x", 1, _clock(1)], ["y", 2, _clock(1)]]
    assert changing_columns(a, b, 3) == {2}
    assert changing_columns(a, a, 3) == set()
    assert changing_columns(a, a[:1], 3) == {0, 1, 2}  # the row count changed: nothing can be kept


def test_a_difference_in_the_columns_that_do_not_change_is_reported() -> None:
    # the clock column changes on the target between reads; one document number differs in a column that does not
    src = lambda n: [["Safety Stock", 1, _clock(0)], ["A-1", 2, _clock(0)]]  # noqa: E731
    tgt = lambda n: [["Safety Strock", 1, _clock(n + 1)], ["A-1", 2, _clock(n + 1)]]  # noqa: E731
    rec = _view(src, tgt)
    assert rec["verdict"] == DIFFERENT, rec["reason"]
    assert rec["set_aside"]["columns"] == ["DATEPROMISED"]
    assert rec["set_aside"]["changed_on_target"] == ["DATEPROMISED"]
    assert rec["set_aside"]["compared_columns"] == 2
    assert "DATEPROMISED" in rec["reason"] and "set aside" in rec["reason"]
    assert rec["evidence"]["differing_columns"] == ["DOCUMENTNO"]
    md = "\n".join(report._object(dict(rec, name="rv_mrp")))
    assert "Columns set aside because their values change between two reads: DATEPROMISED" in md


def test_undefined_when_the_other_columns_agree() -> None:
    src = lambda n: [["A-1", 1, _clock(n)]]  # noqa: E731
    tgt = lambda n: [["A-1", 1, _clock(n + 30)]]  # noqa: E731
    rec = _view(src, tgt)
    assert rec["verdict"] == UNDEFINED
    assert rec["set_aside"]["columns"] == ["DATEPROMISED"] and rec["set_aside"]["rest"] == "equal"
    assert "the other 2 columns agree" in rec["reason"]


def test_a_row_count_difference_beside_a_clock_column_is_shape() -> None:
    src = lambda n: [["A-1", 1, _clock(n)], ["A-2", 1, _clock(n)]]  # noqa: E731
    tgt = lambda n: [["A-1", 1, _clock(n + 30)]]  # noqa: E731
    rec = _view(src, tgt)
    assert rec["verdict"] == SHAPE and rec["set_aside"]["columns"] == ["DATEPROMISED"]


# ---------------------------------------------------------------- change 4

def _res(*verdicts: str) -> dict:
    objs = [{"kind": "view" if v != NO_DIFFERENCE else "function", "name": "o%d" % i, "verdict": v,
             "verdict_text": text(v, 3), "source": "a", "target": "a", "reason": "", "rows": [1, 1],
             "returns": ["x", "y"]} for i, v in enumerate(verdicts)]
    res = {"objects": objs, "left_out": [], "could_not": [], "source": {"endpoint": "s", "version": "v"},
           "target": {"endpoint": "t", "version": "v"}, "started": "x", "tool": {"version": "0"}, "rows": {}}
    runner._summarise(res)
    return res


@pytest.mark.parametrize("verdicts,code", [
    ((UNDEFINED, CANNOT, SAME, NO_DIFFERENCE), 0),
    ((UNDEFINED, CANNOT, DIFFERENT), 1),
    ((CANNOT, SHAPE), 1),
    ((ERROR1,), 1),
    ((CANNOT, CANNOT), 0),
])
def test_exit_code_is_1_only_when_something_differs(verdicts: tuple, code: int) -> None:
    assert _res(*verdicts)["exit_code"] == code


def test_undefined_and_cannot_tell_are_counted_apart_in_the_headline() -> None:
    res = _res(UNDEFINED, CANNOT, CANNOT, DIFFERENT, SAME, NO_DIFFERENCE)
    sm = res["summary"]
    assert (sm["differ"], sm["undefined"], sm["cannot_tell"], sm["no_difference"]) == (1, 1, 2, 2)
    line = cli.summary_line(res, "out")
    assert "1 differ (0 with a named cause); 1 undefined on this data, 2 cannot tell;" in line
    assert "not SAME" not in line
    md = report.markdown(res)
    assert "Objects that differ (DIFFERENT, SHAPE, ERROR ON ONE SIDE): **1**" in md
    assert "Not decided, counted apart: UNDEFINED ON THIS DATA 1, CANNOT TELL 2" in md
    assert "## Objects that differ (1)" in md
    assert "## Objects undefined on this data or that cannot be told (3)" in md
    assert "## Objects with no difference found (2)" in md
