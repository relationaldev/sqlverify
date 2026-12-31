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
A view whose text reaches a clock or a random value (`clock`) is variable by nature (`variable_by_nature`): its
verdict is what its reads show; its fingerprint keeps no row (`variable_by_nature` below).
"""
from __future__ import annotations

import collections
import json
import time
from typing import Any

from . import clock, fingerprint, tolerance
from .compare import REL_TOL, Comparison, compare_results, enum_labels_differ, multiset_diff, normalize, \
    not_comparable_text, pair_rows, row_key, rows_only, type_family, values_equal
from .engines.base import Column, Engine, Result, View
from .verdicts import CANNOT, DIFFERENT, DIFFERS, ERROR1, SAME, SHAPE, UNDEFINED, text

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
    return eng.read(sql), sql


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
    again = eng.read(sql)
    if again.ok and _changed(first.rows, again.rows):
        return "result changed when run again on the same rows", [{"probe": "run again", "result": "changed"}], \
            again.rows
    probes.append({"probe": "run again", "result": "same" if again.ok else "failed: " + again.error[:120]})
    for label, before, suffix, after in eng.plan_variants():
        errs = [r.error for r in (eng.run(s) for s in before) if r.error]
        r = eng.read(sql + suffix) if not errs else Result(error="; ".join(errs))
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


def compare_view(src: Engine, tgt: Engine, sv: View, tv: View, rules: tolerance.Rules | None = None,
                 volatile: bool = False) -> dict[str, Any]:
    """One view on both sides: the strict reading (the verdict of 0.1.0) and, when tolerance rules are in force, the
    reading under them (`tolerance.apply_reading`: the record's verdict is then the reading under the rules and the
    strict one is kept under "strict"). volatile: the view's text reaches a clock or a random value (`clock`); when
    its two results agree, each side is read again after more than a second, so that such a view is UNDEFINED ON
    THIS DATA on every run, never SAME on one run and UNDEFINED on the next."""
    ctx: dict[str, Any] = {}
    rec = _compare_view(src, tgt, sv, tv, volatile, ctx)
    _fingerprint(rec, ctx)
    _float_note(rec, ctx, rules)
    if rules is not None and rules.active:
        reading, counts = _under_rules(rec, ctx, rules)
        tolerance.apply_reading(rec, reading, counts, rules)
        if reading is None:
            _pairs_under_rules(rec, ctx, rules)
    if volatile:
        variable_by_nature(rec)
    return rec


def variable_by_nature(rec: dict) -> None:
    """A view whose text reaches a clock or a random value is variable by nature, whatever its reads showed: its
    verdict stays what they show, with a note in its reason; each reading's fingerprint keeps only an error on one
    side, never a row (`fingerprint.of_variable_view`), so a move of its values between runs changes nothing there."""
    rec["variable_by_nature"] = clock.NOTE
    for d in (rec, rec.get("strict")):
        if not d:
            continue
        if d.get("verdict") != UNDEFINED and clock.NOTE not in (d.get("reason") or ""):
            d["reason"] = (d["reason"] + "; " if d.get("reason") else "") + clock.NOTE
        if "fingerprint" in d and d.get("verdict") != ERROR1:
            d["fingerprint"] = fingerprint.of_variable_view()


def _pairs_under_rules(rec: dict, ctx: dict, rules: tolerance.Rules) -> None:
    """When no row agrees under the rules, the record's evidence is the strict one; its rows then list, under the
    reading under the rules, only the columns whose values differ and agree under no rule (the strict evidence, with
    every column that differs strictly, is kept under "strict")."""
    ev = rec.get("evidence") or {}
    if not ev.get("pairs"):
        return
    s, t = (ctx["sub_s"], ctx["sub_t"]) if rec.get("set_aside") and "sub_s" in ctx else (ctx.get("s"), ctx.get("t"))
    if s is None or t is None or len(s.columns) != len(t.columns):
        return
    fams = tolerance.column_families(s.columns, t.columns)
    names = [c[0] for c in s.columns]
    rec["strict"]["evidence"] = json.loads(json.dumps(ev, default=str))
    for p in ev["pairs"]:
        p["columns"] = [c for c in p.get("columns", []) if c in names and not tolerance.agrees_under(
            p["source"][names.index(c)], p["target"][names.index(c)], fams[names.index(c)][0],
            fams[names.index(c)][1], rules)]


def _fingerprint(rec: dict, ctx: dict) -> None:
    """The fingerprint of a view that differs (`fingerprint`): over every row on one side only of the comparison the
    verdict rests on (the columns that do not change between reads, for a view with columns set aside)."""
    if rec["verdict"] not in DIFFERS:
        return
    if rec["verdict"] == ERROR1:
        e = rec.get("errors") or {}
        side = "source" if e.get("source") else "target"
        rec["fingerprint"] = fingerprint.of_error(side, e.get(side) or "")
        return
    sa = rec.get("set_aside")
    cmp, s, t = (ctx["sub"], ctx["sub_s"], ctx["sub_t"]) if sa and "sub" in ctx else \
        (ctx.get("cmp"), ctx.get("s"), ctx.get("t"))
    if cmp is None:
        return
    rec["fingerprint"] = fingerprint.of_rows(cmp.only_source, cmp.only_target, cmp.differing_columns,
                                             _shape(cmp, s, t))


def _shape(cmp: Comparison, s: Result, t: Result) -> list:
    return [list(cmp.rows), [[c[0].lower(), str(c[1]).lower()] for c in s.columns],
            [[c[0].lower(), str(c[1]).lower()] for c in t.columns]]


def _float_note(rec: dict, ctx: dict, rules: tolerance.Rules | None) -> None:
    """`float_tolerance` on a view some of whose value pairs were compared as floating values (a float against a
    float or an exact number): how many, how many agreed only at the built-in relative tolerance (compare.REL_TOL)
    and, with significant_digits in force, how many of those would differ at that many digits (the built-in
    tolerance governs)."""
    cmp = ctx.get("cmp")
    if cmp is None or not cmp.float_pairs:
        return
    ft: dict[str, Any] = {"rel_tol": REL_TOL, "value_pairs": cmp.float_pairs,
                          "agreed_only_at_tolerance": len(cmp.float_loose)}
    n = rules.significant_digits if rules is not None else None
    if n:
        ft["significant_digits"] = n
        ft["would_differ_at_significant_digits"] = sum(not tolerance.digits_agree(a, b, n)
                                                       for a, b in cmp.float_loose)
    rec["float_tolerance"] = ft


def _compare_view(src: Engine, tgt: Engine, sv: View, tv: View, volatile: bool, ctx: dict) -> dict[str, Any]:
    t0 = time.time()
    rec: dict[str, Any] = {"kind": "view", "source": "%s.%s" % (sv.schema, sv.name),
                           "target": "%s.%s" % (tv.schema, tv.name), "ways": []}
    # `read`: the server puts the text of an SQL function that the view calls into the plan, under the path in force then
    sd = src.read("SELECT * FROM %s WHERE 1 %s 0" % (src.qname(sv.schema, sv.name), src.op("=")))
    tdsc = tgt.read("SELECT * FROM %s WHERE 1 %s 0" % (tgt.qname(tv.schema, tv.name), tgt.op("=")))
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
        from .functions import sqlstates_differ
        why = sqlstates_differ(src, tgt, s.error, t.error)
        if why:  # upgrade mode: both failed, with different SQLSTATEs (the messages are not compared)
            rec["ways"].append({"way": "a different SQLSTATE", "sqlstates": why})
            return _final(rec, DIFFERENT, "both sides raised an error, with different SQLSTATEs (%s): the source: "
                          "%s; the target: %s" % (why, s.error[:200], t.error[:200]), t0)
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
    ctx.update(cmp=cmp, s=s, t=t)
    if cmp.values_equal and cmp.shape_equal:
        rec["n"] = len(s.rows)
        if volatile:
            again = _read_again_when_agreeing(src, tgt, ssql, tsql, s, t, s_done, t_done, rec)
            if again is not None:
                rec.pop("n")
                return _set_aside(rec, cmp, s, t, again[0], again[1], again[2], t0, ctx)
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
        return _set_aside(rec, cmp, s, t, again_s, again_t, why, t0, ctx)
    if cmp.rows[0] == cmp.rows[1] and cmp.columns[0] == cmp.columns[1] and not cmp.values_equal:
        return _final(rec, DIFFERENT, _rows_differ(cmp.only_source, cmp.only_target, cmp.differing_columns), t0)
    return _final(rec, SHAPE, "; ".join(w["detail"] for w in ways), t0)


def _rows_differ(only_s: list, only_t: list, differing: list) -> str:
    """The reason of a view DIFFERENT: rows with values that differ, or rows on one side only (no differing column:
    `compare.rows_only`)."""
    if not differing:
        return ROWS_ONLY % (len(only_s), len(only_t))
    return "%d rows differ (%d on the source only, %d on the target only)" % (
        max(len(only_s), len(only_t)), len(only_s), len(only_t))


ROWS_ONLY = "rows on one side only: %d on the source, %d on the target (no row of one side is a row of the other " \
            "with some values changed: no column differs)"


def _read_again_when_agreeing(src: Engine, tgt: Engine, ssql: str, tsql: str, s: Result, t: Result,
                              s_done: float, t_done: float, rec: dict) -> tuple | None:
    """A view whose two results agree and whose text reaches a clock or a random value: each side is read again,
    more than a second after its first read ended. (rows read again on the source or None, the same on the target,
    why) when a side's own result changed; None when neither did."""
    probes: dict[str, list] = {}
    again: dict[str, list | None] = {}
    for side, eng, sql, first, done in (("source", src, ssql, s, s_done), ("target", tgt, tsql, t, t_done)):
        _wait_past_a_second(done)
        r = eng.read(sql)
        changed = r.ok and _changed(first.rows, r.rows)
        probes[side] = [{"probe": "run again (the results agreed; the view's text reaches a clock or a random "
                                  "value)", "result": "changed" if changed else "same" if r.ok else
                         "failed: " + r.error[:120]}]
        again[side] = r.rows if changed else None
    rec["definedness_probes"] = probes
    if again["source"] is None and again["target"] is None:
        return None
    sides = [x for x in ("source", "target") if again[x] is not None]
    why = "; ".join("the %s's own result changed when run again on the same rows" % x for x in sides)
    return again["source"], again["target"], why


def _set_aside(rec: dict, cmp: Comparison, s: Result, t: Result, again_s: list | None, again_t: list | None,
               why: str, t0: float, ctx: dict | None = None) -> dict:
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
    if ctx is not None:
        ctx.update(sub=sub, sub_s=Result(sc, _project(s.rows, keep)), sub_t=Result(tc, _project(t.rows, keep)),
                   why=why, named=named)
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


def _under_rules(rec: dict, ctx: dict, rules: tolerance.Rules) -> tuple[dict | None, dict]:
    """The reading of a view under the tolerance rules: (None when it is the strict reading, the value pairs that
    agree only under each rule). The rows left over by the strict comparison are matched again under the rules; the
    row counts, the column names and the types are never changed by a rule."""
    sa = rec.get("set_aside")
    if rec["verdict"] in (DIFFERENT, SHAPE) and not sa and "cmp" in ctx:
        cmp, s, t = ctx["cmp"], ctx["s"], ctx["t"]
    elif sa and sa.get("rest") == "differ" and "sub" in ctx:
        cmp, s, t = ctx["sub"], ctx["sub_s"], ctx["sub_t"]
    else:
        return None, {}
    if cmp.columns[0] != cmp.columns[1] or not (cmp.only_source and cmp.only_target):
        return None, {}
    fams = tolerance.column_families(s.columns, t.columns)
    rest_s, rest_t, pairs = tolerance.match_rows(cmp.only_source, cmp.only_target, fams, rules)
    counts = tolerance.count_rules(pairs, fams, rules)
    if not pairs:
        return None, dict(counts)
    names = [c[0] for c in s.columns]
    c2 = Comparison(rows=cmp.rows, columns=cmp.columns, names_equal=cmp.names_equal,
                    type_changes=cmp.type_changes, not_comparable=cmp.not_comparable, only_source=rest_s,
                    only_target=rest_t,
                    differing_columns=[] if rows_only(rest_s, rest_t) else
                    tolerance.differing_columns(rest_s, rest_t, names, fams, rules))
    ev = _evidence(c2, s, t)
    if c2.differing_columns and c2.columns[0] == c2.columns[1]:
        idx = [i for i, n in enumerate(names) if n in c2.differing_columns]
        ev["pairs"] = [{"source": a, "target": b, "columns": [names[i] for i in idx if not values_equal(
            a[i], b[i]) and not tolerance.agrees_under(a[i], b[i], fams[i][0], fams[i][1], rules)]}
            for a, b in tolerance.pair_evidence(rest_s, rest_t, idx, fams, rules)]
        if not ev["pairs"]:
            ev.pop("pairs")
    out: dict[str, Any] = {"ways": _ways(c2), "evidence": ev,
                           "fingerprint": fingerprint.of_rows(rest_s, rest_t, c2.differing_columns, _shape(c2, s, t))}
    shape_ok = c2.rows[0] == c2.rows[1] and c2.names_equal and not c2.not_comparable
    if sa:
        tail = "; set aside the columns that change between two reads (%s: %s)" % (ctx["named"], ctx["why"])
        if c2.values_equal and shape_ok:
            out.update(verdict=UNDEFINED, reason="%s; set aside the columns that change between two reads (%s); the "
                       "other %d columns agree on every row under the rules in force" % (
                           ctx["why"], ctx["named"], len(names)), ways=[], evidence={})
            out.pop("fingerprint")
        elif shape_ok:
            out.update(verdict=DIFFERENT, reason="%d rows differ in the columns that do not change between reads "
                       "(%d on the source only, %d on the target only)%s" % (
                           max(len(rest_s), len(rest_t)), len(rest_s), len(rest_t), tail))
        else:
            out.update(verdict=SHAPE, reason="; ".join(w["detail"] for w in out["ways"]) + tail)
    elif c2.values_equal and c2.shape_equal:
        out.update(verdict=SAME, n=c2.rows[0], reason="", ways=[], evidence={})
        out.pop("fingerprint")
    elif c2.rows[0] == c2.rows[1] and c2.columns[0] == c2.columns[1] and not c2.values_equal:
        out.update(verdict=DIFFERENT, reason=_rows_differ(rest_s, rest_t, c2.differing_columns))
    else:
        out.update(verdict=SHAPE, reason="; ".join(w["detail"] for w in out["ways"]))
    out["verdict_text"] = text(out["verdict"], out.get("n", 0))
    return out, dict(counts)


def _ways(cmp: Comparison) -> list[dict]:
    ways = []
    if cmp.rows[0] != cmp.rows[1]:
        ways.append({"way": "row count", "detail": "rows: source %d, target %d" % cmp.rows})
    if cmp.columns[0] != cmp.columns[1]:
        ways.append({"way": "column count", "detail": "columns: source %d, target %d" % cmp.columns})
    elif not cmp.names_equal:
        ways.append({"way": "column names", "detail": "column names differ"})
    labels = [x for x in cmp.not_comparable if enum_labels_differ(x[1], x[2])]
    other = [x for x in cmp.not_comparable if x not in labels]
    if other:
        ways.append({"way": "type change", "detail": "types that cannot hold the same value: %s" % ", ".join(
            "%s (%s / %s)" % x for x in other)})
    if labels:
        ways.append({"way": "type change", "detail": "enum types whose labels differ: %s" % ", ".join(
            not_comparable_text(*x) for x in labels)})
    if not cmp.values_equal and cmp.columns[0] == cmp.columns[1]:
        if cmp.differing_columns:
            ways.append({"way": "changed value", "detail": "values differ in %s" % ", ".join(
                cmp.differing_columns[:8])})
        else:
            ways.append({"way": "rows on one side only", "detail": ROWS_ONLY % (len(cmp.only_source),
                                                                                len(cmp.only_target))})
    return ways


def _evidence(cmp: Comparison, s: Result, t: Result) -> dict[str, Any]:
    ev: dict[str, Any] = {"differing_rows": [len(cmp.only_source), len(cmp.only_target)],
                          "differing_columns": cmp.differing_columns,
                          "columns": [[c[0], c[1]] for c in s.columns],
                          "target_columns": [[c[0], c[1]] for c in t.columns],
                          "only_source": _show(cmp.only_source), "only_target": _show(cmp.only_target)}
    if cmp.columns[0] == cmp.columns[1]:
        idx = [i for i, (n, _) in enumerate(s.columns) if n in cmp.differing_columns]
        names = [c[0] for c in s.columns]
        ev["pairs"] = [{"source": a, "target": b, "columns": [names[i] for i in idx if not values_equal(a[i], b[i])]}
                       for a, b in pair_rows(cmp.only_source, cmp.only_target, idx)]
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
