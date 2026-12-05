"""Views: every column, every row, on both sides, compared.

Per view: its columns are described (no row read), then every row is read on both sides and the two results are
compared (`compare.compare_results`: as multisets, values across types where the families can hold the same value).
When they are not the same, the result is first tested for being defined on these rows: each side is run again, and
then run with other plans (session settings or query hints that change join and scan methods; nothing is written).
Both sides are tested; a side is read again only after more than one whole second has passed since its first read
ended (READ_GAP_S), so that a clock of whole seconds on either engine has moved. When a side's own result changes, the columns whose values changed between its two reads (on
either side) are set aside and named, and the other columns are compared: a difference there is DIFFERENT (SHAPE when
the row counts differ), with the set-aside columns named in the reason; when the other columns agree, or every column
changes, the verdict is UNDEFINED ON THIS DATA.

Verdicts: ERROR ON ONE SIDE (one side raises an error), DIFFERENT (same number of rows and columns, a value differs),
SHAPE (the row count, the column count, the column names differ, or a column's types cannot hold the same value),
UNDEFINED ON THIS DATA, SAME ON n (n rows compared), CANNOT TELL (both fail, a time limit, or no row on either side).
A change of type whose values agree (NUMBER against integer) is a note on the record, not a verdict.
"""
from __future__ import annotations

import collections
import time
from typing import Any

from .compare import Comparison, compare_results, multiset_diff, normalize, pair_rows, row_key, type_family
from .engines.base import Column, Engine, Result, View
from .verdicts import CANNOT, DIFFERENT, ERROR1, SAME, SHAPE, UNDEFINED, text

MAX_SHOW = 5
READ_GAP_S = 1.1  # seconds between the end of a side's first read and the start of its read again: more than one
#                   whole second, so that a clock of whole seconds (Oracle SYSDATE) has moved between the two


def _read(eng: Engine, v: View, desc: Result, other: Result) -> tuple[Result, str]:
    """The view's rows and the statement that read them."""
    if not desc.ok:
        return desc, ""
    cols = [Column(n, t) for n, t in desc.columns]
    as_text = set()
    if other.ok and len(other.columns) == len(cols):
        as_text = {c.name for c, (_, ot) in zip(cols, other.columns) if type_family(ot) == "text"}
    sql = eng.select_columns(v.schema, v.name, cols, as_text)
    return eng.run(sql), sql


def _changed(a: list, b: list) -> bool:
    x, y = multiset_diff([[normalize(v) for v in r] for r in a], [[normalize(v) for v in r] for r in b])
    return bool(x or y)


def _wait_past_a_second(first_done: float | None) -> None:
    """Sleep until READ_GAP_S seconds have passed since the first read of a side ended (time.monotonic()), so that
    an engine clock of whole seconds read in the first read and again in the second has moved."""
    if first_done is None:
        return
    left = first_done + READ_GAP_S - time.monotonic()
    if left > 0:
        time.sleep(left)


def _undefined(eng: Engine, sql: str, first: Result, first_done: float | None = None
               ) -> tuple[str, list, list | None]:
    """Why this side's own result is not defined on these rows ('' if it held), the probes run, and the rows of the
    read that differed from the first (None if none did). The read again starts at least READ_GAP_S seconds after the
    first read ended (first_done, time.monotonic()), so that a value of a clock of whole seconds changes between
    the two whichever engine's clock is coarser."""
    probes = []
    _wait_past_a_second(first_done)
    again = eng.run(sql)
    if again.ok and _changed(first.rows, again.rows):
        return "result changed when run again on the same rows", [{"probe": "run again", "result": "changed"}], \
            again.rows
    probes.append({"probe": "run again", "result": "same" if again.ok else "failed: " + again.error[:120]})
    for label, before, suffix, after in eng.plan_variants():
        errs = [r.error for r in (eng.run(s) for s in before) if r.error]
        r = eng.run(sql + suffix) if not errs else Result(error="; ".join(errs))
        for s in after:
            eng.run(s)
        if not r.ok:
            probes.append({"probe": label, "result": "failed: " + r.error[:120]})
            continue
        if _changed(first.rows, r.rows):
            probes.append({"probe": label, "result": "changed"})
            return "result changed under another plan (%s) on the same rows" % label, probes, r.rows
        probes.append({"probe": label, "result": "same"})
    return "", probes, None


def _project(rows: list, keep: list[int]) -> list:
    return [[r[i] for i in keep] for r in rows]


def changing_columns(a: list, b: list, ncols: int) -> set[int]:
    """The positions of the columns whose values change between two reads of one side (a, b: rows): first the
    columns whose multiset of values differs; then, while the rows over the other columns still differ, the columns
    whose values differ among the rows left over. Every column when the row counts differ or nothing else explains
    the change (rows that only trade values between them)."""
    if len(a) != len(b):
        return set(range(ncols))
    na = [[normalize(v) for v in r] for r in a]
    nb = [[normalize(v) for v in r] for r in b]
    cols: set[int] = set()
    for i in range(ncols):
        if collections.Counter(row_key([r[i]]) for r in na) != collections.Counter(row_key([r[i]]) for r in nb):
            cols.add(i)
    while len(cols) < ncols:
        keep = [i for i in range(ncols) if i not in cols]
        x, y = multiset_diff(_project(na, keep), _project(nb, keep))
        if not x and not y:
            return cols
        more = {keep[j] for j in range(len(keep))
                if collections.Counter(row_key([r[j]]) for r in x) != collections.Counter(row_key([r[j]]) for r in y)}
        if not more:
            return set(range(ncols))
        cols |= more
    return cols


def _show(rows: list) -> list:
    return sorted(rows, key=row_key)[:MAX_SHOW]


def compare_view(src: Engine, tgt: Engine, sv: View, tv: View) -> dict[str, Any]:
    t0 = time.time()
    rec: dict[str, Any] = {"kind": "view", "source": "%s.%s" % (sv.schema, sv.name),
                           "target": "%s.%s" % (tv.schema, tv.name), "ways": []}
    sd = src.run("SELECT * FROM %s WHERE 1 = 0" % src.qname(sv.schema, sv.name))
    tdsc = tgt.run("SELECT * FROM %s WHERE 1 = 0" % tgt.qname(tv.schema, tv.name))
    s, ssql = _read(src, sv, sd, tdsc)
    s_done = time.monotonic()
    t, tsql = _read(tgt, tv, tdsc, sd)
    t_done = time.monotonic()
    rec["rows"] = [len(s.rows), len(t.rows)]
    rec["source_sql"], rec["target_sql"] = "SELECT * FROM %s" % src.qname(sv.schema, sv.name), \
        "SELECT * FROM %s" % tgt.qname(tv.schema, tv.name)
    if s.limit or t.limit:
        return _final(rec, CANNOT, "a limit was reached: %s" % "; ".join(
            "%s: %s" % (side, r.limit) for side, r in (("source", s), ("target", t)) if r.limit), t0)
    if s.error and t.error:
        rec["errors"] = {"source": s.error, "target": t.error}
        return _final(rec, CANNOT, "both sides raised an error", t0)
    if s.error or t.error:
        side = "source" if s.error else "target"
        rec["errors"] = {"source": s.error or None, "target": t.error or None}
        rec["ways"].append({"way": "error on one side", "side": side})
        return _final(rec, ERROR1, "the %s raised an error on these rows: %s" % (side, (s.error or t.error)[:300]),
                      t0)
    if not s.rows and not t.rows:
        return _final(rec, CANNOT, "no row on either side", t0)
    cmp = compare_results(s.columns, s.rows, t.columns, t.rows)
    if cmp.type_changes:
        rec["type_changes"] = [{"column": c, "source": a, "target": b} for c, a, b in cmp.type_changes]
    if cmp.values_equal and cmp.shape_equal:
        rec["n"] = len(s.rows)
        return _final(rec, SAME, "", t0)
    ways = _ways(cmp)
    rec["ways"] += ways
    rec["evidence"] = _evidence(cmp, s, t)
    why_s, probes_s, again_s = _undefined(src, ssql, s, s_done)
    why_t, probes_t, again_t = _undefined(tgt, tsql, t, t_done)
    rec["definedness_probes"] = {"source": probes_s, "target": probes_t}
    if why_s or why_t:
        why = "the %s's own %s" % ("source" if why_s else "target", why_s or why_t)
        if why_s and why_t:
            why = "the source's own %s; the target's own %s" % (why_s, why_t)
        return _set_aside(rec, cmp, s, t, again_s, again_t, why, t0)
    if cmp.rows[0] == cmp.rows[1] and cmp.columns[0] == cmp.columns[1] and not cmp.values_equal:
        return _final(rec, DIFFERENT, "%d rows differ (%d on the source only, %d on the target only)" % (
            max(len(cmp.only_source), len(cmp.only_target)), len(cmp.only_source), len(cmp.only_target)), t0)
    return _final(rec, SHAPE, "; ".join(w["detail"] for w in ways), t0)


def _set_aside(rec: dict, cmp: Comparison, s: Result, t: Result, again_s: list | None, again_t: list | None,
               why: str, t0: float) -> dict:
    """A view one of whose sides changes between two reads: the columns that change (on either side) are set aside
    and named; the other columns are compared. A difference there is DIFFERENT (SHAPE when the row counts differ);
    otherwise the verdict is UNDEFINED ON THIS DATA."""
    n = len(s.columns)
    if len(t.columns) != n:
        return _final(rec, UNDEFINED, why, t0)
    cs = changing_columns(s.rows, again_s, n) if again_s is not None else set()
    ct = changing_columns(t.rows, again_t, n) if again_t is not None else set()
    keep = [i for i in range(n) if i not in cs | ct]
    rec["set_aside"] = {"columns": [s.columns[i][0] for i in range(n) if i in cs | ct],
                        "changed_on_source": [s.columns[i][0] for i in sorted(cs)],
                        "changed_on_target": [t.columns[i][0] for i in sorted(ct)],
                        "compared_columns": len(keep)}
    named = ", ".join(rec["set_aside"]["columns"])
    if not keep:
        return _final(rec, UNDEFINED, "%s; every column changes, nothing is left to compare" % why, t0)
    sc, tc = [s.columns[i] for i in keep], [t.columns[i] for i in keep]
    sub = compare_results(sc, _project(s.rows, keep), tc, _project(t.rows, keep))
    if sub.values_equal and sub.rows[0] == sub.rows[1] and sub.names_equal and not sub.not_comparable:
        rec["set_aside"]["rest"] = "equal"
        return _final(rec, UNDEFINED, "%s; set aside the columns that change between two reads (%s); the other %d "
                      "columns agree on every row" % (why, named, len(keep)), t0)
    rec["set_aside"]["rest"] = "differ"
    rec["set_aside"]["why"] = why
    rec["ways"] = _ways(sub)
    rec["evidence"] = _evidence(sub, Result(sc, _project(s.rows, keep)), Result(tc, _project(t.rows, keep)))
    tail = "; set aside the columns that change between two reads (%s: %s)" % (named, why)
    if sub.rows[0] == sub.rows[1] and sub.names_equal and not sub.not_comparable:
        return _final(rec, DIFFERENT, "%d rows differ in the columns that do not change between reads (%d on the "
                      "source only, %d on the target only)%s" % (max(len(sub.only_source), len(sub.only_target)),
                                                               len(sub.only_source), len(sub.only_target), tail), t0)
    return _final(rec, SHAPE, "; ".join(w["detail"] for w in rec["ways"]) + tail, t0)


def _ways(cmp: Comparison) -> list[dict]:
    ways = []
    if cmp.rows[0] != cmp.rows[1]:
        ways.append({"way": "row count", "detail": "rows: source %d, target %d" % cmp.rows})
    if cmp.columns[0] != cmp.columns[1]:
        ways.append({"way": "column count", "detail": "columns: source %d, target %d" % cmp.columns})
    elif not cmp.names_equal:
        ways.append({"way": "column names", "detail": "column names differ"})
    if cmp.not_comparable:
        ways.append({"way": "type change", "detail": "types that cannot hold the same value: %s" % ", ".join(
            "%s (%s / %s)" % x for x in cmp.not_comparable)})
    if not cmp.values_equal and cmp.columns[0] == cmp.columns[1]:
        ways.append({"way": "changed value", "detail": "values differ in %s" % ", ".join(cmp.differing_columns[:8])})
    return ways


def _evidence(cmp: Comparison, s: Result, t: Result) -> dict[str, Any]:
    ev: dict[str, Any] = {"differing_rows": [len(cmp.only_source), len(cmp.only_target)],
                          "differing_columns": cmp.differing_columns,
                          "columns": [[c[0], c[1]] for c in s.columns],
                          "target_columns": [[c[0], c[1]] for c in t.columns],
                          "only_source": _show(cmp.only_source), "only_target": _show(cmp.only_target)}
    if cmp.columns[0] == cmp.columns[1]:
        idx = [i for i, (n, _) in enumerate(s.columns) if n in cmp.differing_columns]
        ev["pairs"] = [{"source": a, "target": b} for a, b in pair_rows(cmp.only_source, cmp.only_target, idx)]
        if not ev["pairs"] and cmp.columns[0] == cmp.columns[1]:
            ev.pop("pairs")
    if not cmp.columns[0] == cmp.columns[1]:
        ev["source_rows"] = _show(s.rows)
        ev["target_rows"] = _show(t.rows)
    return ev


def _final(rec: dict, verdict: str, reason: str, t0: float) -> dict:
    rec["verdict"] = verdict
    rec["verdict_text"] = text(verdict, rec.get("n", 0))
    rec["reason"] = reason
    rec["seconds"] = round(time.time() - t0, 2)
    return rec
