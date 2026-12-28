"""The previous run, read from its report.json alone: what --recheck runs again, and the section Since the last run.

Each object is in one of five states in a run, from its reading (under the rules in force in that run):
    D  differs: DIFFERENT, SHAPE or ERROR ON ONE SIDE
    R  agrees only under the rules: no difference under the rules in force, but a difference under the strict rules
    A  agrees strictly: SAME ON n or NO DIFFERENCE IN n CALLS
    U  UNDEFINED ON THIS DATA
    C  CANNOT TELL

Categories of an object compared in both runs (previous state -> state now):
    NEW        A, R or C -> D           (it differs now and did not before)
    FIXED      D -> A or R              (it differed before and does not now)
    CHANGED    D -> D with another verdict, or, for a view DIFFERENT in both, another set of differing columns;
               A <-> R (agreement under the rules gained or lost); any move to or from U or C not listed above
    UNCHANGED  the same state, and for D the same verdict and (a DIFFERENT view) the same differing columns
An object UNDEFINED in either run is never NEW or FIXED. A function is never NEW or FIXED by calls that one of the
two runs did not compare (outcome too_long: set aside, one side's result longer than its SQL returns; outcome
not_fit: not made, an argument does not fit its parameter; outcome not_made_time_limit: not made, earlier calls of
the routine ran out of time, `timeouts`), matched between the runs by their arguments: a move from
D in which a call that found something before (differs, error on one side, not comparable) was set aside or not made
now (it cannot be called fixed), or a move to D in which every call that finds something now was set aside or not
made before, is CHANGED, with why in the detail. A function CANNOT TELL because every call it could judge was set
aside as too long (`functions.cannot_tell_too_long`) is state C like any CANNOT TELL: D -> C is CHANGED, never FIXED,
and C -> D is NEW only when a call that finds something now was compared before. A previous report that lists no
calls for a function gives no match: a move from D is then CHANGED when calls were set aside or not made now.
An object VARIABLE BY NATURE in either run (`variable_by_nature`: its text reaches a clock or a random value) is
compared by its stable part alone (`fingerprint.stable_items`): the same stable part is UNCHANGED whatever the two
verdicts, another is CHANGED; never NEW or FIXED. A move of its values alone is never NEW, FIXED or CHANGED.
An object compared in one run only is APPEARED (compared now only) or DISAPPEARED (compared before only); one paired
but not run in one of the runs (--recheck, --only, --exclude, --objects) is NOT RUN NOW or NOT RUN BEFORE, never
APPEARED or DISAPPEARED.

Reports written before this version lack some fields: their objects have no strict reading (state R cannot occur in
them), and a report without the list of objects not run counts every object it lacks as APPEARED. A report that is
not a report.json of sqlverify, or was written by --plan-only, is refused (exit code 2).
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
from dataclasses import dataclass, field
from typing import Any

from . import fingerprint
from .acceptance import norm_name
from .verdicts import AGREES, CANNOT, DIFFERENT, DIFFERS, ORDER, UNDEFINED

NEW, FIXED, CHANGED, UNCHANGED = "NEW", "FIXED", "CHANGED", "UNCHANGED"
APPEARED, DISAPPEARED, NOT_RUN_NOW, NOT_RUN_BEFORE = "APPEARED", "DISAPPEARED", "NOT RUN NOW", "NOT RUN BEFORE"
CATEGORIES = (NEW, CHANGED, FIXED, APPEARED, DISAPPEARED, UNCHANGED, NOT_RUN_NOW, NOT_RUN_BEFORE)
KINDS = ("view", "function", "procedure", "trigger")


class HistoryError(ValueError):
    """The previous report cannot be used (the run is not made: exit code 2)."""


@dataclass
class Previous:
    path: str
    sha256: str
    report: dict
    objects: dict = field(default_factory=dict)  # (kind, normalized name) -> object record
    not_selected: set = field(default_factory=set)  # (kind, normalized name) paired but not run in that run

    def describe(self) -> dict:
        r = self.report
        return {"file": os.path.basename(self.path), "path": self.path, "sha256": self.sha256,
                "started": r.get("started"),
                "finished": r.get("finished"), "tool_version": (r.get("tool") or {}).get("version"),
                "rules_in_force": [x.get("rule") for x in r.get("rules_in_force") or []],
                "objects": len(self.objects)}

    def to_recheck(self, kind: str, name: str) -> bool:
        """--recheck: an object is run again when the report has it and its reading there was not an agreement (a
        function CANNOT TELL because its result is too long is run again; a function NO DIFFERENCE IN n CALLS with
        calls set aside as too long or not made is an agreement and is not: why_not says so)."""
        o = self.objects.get((kind, norm_name(name)))
        return o is not None and o["verdict"] not in AGREES

    def why_not(self, kind: str, name: str) -> str:
        o = self.objects.get((kind, norm_name(name)))
        if o is None:
            return "not compared"
        # an agreement keeps its calls not compared (set aside as too long, not made): rerunning gives them again
        aside = {k: v for k, v in (o.get("outcomes") or {}).items() if k in UNCOMPARED and v}
        return "in agreement (%s%s)" % (o.get("verdict_text", o["verdict"]), ("; calls not compared: " +
                                                                           _uncompared_text(aside)) if aside else "")


def load(path: str) -> Previous:
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise HistoryError("cannot read the previous report %s: %s" % (path, e)) from e
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise HistoryError("the previous report %s is not JSON: %s" % (path, e)) from e
    if not isinstance(doc, dict) or (doc.get("tool") or {}).get("name") != "sqlverify":
        raise HistoryError("%s is not a report.json written by sqlverify (no tool.name \"sqlverify\")" % path)
    if doc.get("plan_only"):
        raise HistoryError("the previous report %s was written by --plan-only: it holds no verdicts" % path)
    if doc.get("catalogs_only"):
        raise HistoryError("the previous report %s is of a run that read the catalogs only: it holds no verdicts" % path)
    objs = doc.get("objects")
    if not isinstance(objs, list):
        raise HistoryError("the previous report %s holds no list of objects" % path)
    p = Previous(path, hashlib.sha256(raw).hexdigest(), doc)
    for i, o in enumerate(objs):
        if not isinstance(o, dict) or not isinstance(o.get("name"), str) or o.get("kind") not in KINDS or \
                o.get("verdict") not in ORDER:
            raise HistoryError("the previous report %s: object %d has no name, kind (view, function, procedure or "
                               "trigger) or verdict that this version knows" % (path, i + 1))
        p.objects[(o["kind"], norm_name(o["name"]))] = o
    for x in doc.get("not_selected") or []:
        if isinstance(x, dict) and x.get("kind") in KINDS and isinstance(x.get("name"), str):
            p.not_selected.add((x["kind"], norm_name(x["name"])))
    return p


def state(o: dict) -> str:
    v = o["verdict"]
    if v in DIFFERS:
        return "D"
    if v == UNDEFINED:
        return "U"
    if v == CANNOT:
        return "C"
    return "R" if (o.get("strict") or {}).get("verdict") in DIFFERS else "A"


def _cols(o: dict) -> list[str] | None:
    ev = o.get("evidence")
    if not isinstance(ev, dict) or "differing_columns" not in ev:
        return None
    return sorted({str(c).lower() for c in ev["differing_columns"]})


def _verdict(o: dict) -> str:
    return o.get("verdict_text") or o["verdict"]


FOUND = ("differs", "error_source", "error_target", "not_comparable")  # the outcomes of a call that found something
UNCOMPARED = {"too_long": "set aside as too long", "not_fit": "not made (an argument does not fit)",
              "not_made_time_limit": "not made (earlier calls ran out of time)",
              "too_many_rows": "not compared (both sides returned more rows than are read)"}


def _key(c: dict) -> str:
    return json.dumps(c.get("values"), sort_keys=True, default=str)


def _found(o: dict) -> list[dict]:
    """The calls of a function record that found a difference in its reading (a call that agrees under a rule in force
    found nothing in that reading)."""
    calls = [c for c in o.get("calls") or [] if c.get("outcome") in FOUND and not c.get("agrees_under")]
    if o.get("not_repeatable"):  # values that change between reads: only the stable one-sided outcomes count
        calls = [c for c in calls if c.get("stable_difference")]
    return calls


def _uncompared(found_in: dict, other: dict) -> tuple[int, dict[str, int]] | None:
    """Of the calls that found something in one run (found_in), those whose arguments were not compared in the other
    run (too_long or not_fit there): (calls found, {outcome: n}); None when found_in lists no such call."""
    found = _found(found_in)
    if not found:
        return None
    there = {}
    for c in other.get("calls") or []:
        there.setdefault(_key(c), c.get("outcome"))
    per: dict[str, int] = {}
    for c in found:
        oc = there.get(_key(c))
        if oc in UNCOMPARED:
            per[oc] = per.get(oc, 0) + 1
    return len(found), per


def _uncompared_text(per: dict[str, int]) -> str:
    return ", ".join("%d %s" % (n, UNCOMPARED[k]) for k, n in per.items())


def _not_by_uncompared(before: dict, now: dict, a: str, b: str) -> str:
    """For a function whose move would be NEW or FIXED: why it is CHANGED instead (calls one run did not compare
    explain the move), or '' when it stays NEW or FIXED."""
    if now.get("kind") not in ("function", "procedure", "trigger"):
        return ""
    if a == "D":  # would be FIXED
        u = _uncompared(before, now)
        if u is not None:
            n, per = u
            if per:
                return "%d of the %d calls that found a difference before were not compared now (%s): not FIXED by " \
                       "that" % (sum(per.values()), n, _uncompared_text(per))
            return ""
        now_aside = {k: v for k, v in (now.get("outcomes") or {}).items() if k in UNCOMPARED and v}
        if not before.get("calls") and now_aside:
            return "the previous report lists no calls, and calls were not compared now (%s): not FIXED by that" % \
                _uncompared_text(now_aside)
        return ""
    u = _uncompared(now, before)  # would be NEW
    if u is not None:
        n, per = u
        if per and sum(per.values()) == n:
            return "every call that finds a difference now (%d) was not compared before (%s): not NEW by that" % (
                n, _uncompared_text(per))
    return ""


def variable(before: dict, now: dict) -> bool:
    """An object variable by nature in either run (its text reaches a clock or a random value: `clock`)."""
    return bool(before.get("variable_by_nature") or now.get("variable_by_nature"))


def _category_variable(before: dict, now: dict) -> tuple[str, str]:
    """An object variable by nature: only what is stable is compared (`fingerprint.stable_items`: which side fails or
    returns NULL on both reads), never its values. The same stable part is UNCHANGED, whatever the verdicts (a move
    between agreeing, differing in values and undefined is a move of its values alone); another stable part is
    CHANGED, never NEW or FIXED (the one-sided outcome may itself depend on the clock)."""
    vb, vn = _verdict(before), _verdict(now)
    sb, sn = fingerprint.stable_items(before), fingerprint.stable_items(now)
    moved = vn if vb == vn else "%s, now %s" % (vb, vn)
    what = "calls failing or returning NULL on one side on both reads" if now.get("kind") in ("function", "procedure",
                                                                                             "trigger") else \
        "an error on one side"
    if sb == sn:
        return UNCHANGED, "%s; %s: %s" % (moved, "variable by nature (its values depend on the clock or on chance)",
                                          ("the same stable difference as before (%d %s)" % (len(sn), what)) if sn
                                          else "no stable difference (%s) before or now, and a move of its values "
                                          "alone is neither new, fixed nor changed" % what)
    gone, new = len(set(sb) - set(sn)), len(set(sn) - set(sb))
    parts = (["%d not there before" % new] if new else []) + (["%d before that are not there now" % gone] if gone
                                                             else [])
    return CHANGED, "%s; variable by nature (its values depend on the clock or on chance): its stable difference " \
                    "(%s) changed: %s; never NEW or FIXED by that, since such an outcome may itself depend on the " \
                    "clock" % (moved, what, "; ".join(parts) or "another one")


def category(before: dict, now: dict) -> tuple[str, str]:
    """(category, detail) of an object compared in both runs."""
    if variable(before, now):
        return _category_variable(before, now)
    a, b = state(before), state(now)
    vb, vn = _verdict(before), _verdict(now)
    if a == b == "D":
        if before["verdict"] != now["verdict"]:
            return CHANGED, "another verdict: %s, now %s" % (vb, vn)
        if now["kind"] == "view" and now["verdict"] == DIFFERENT:
            cb, cn = _cols(before), _cols(now)
            if cb is None:
                return UNCHANGED, "%s (the previous report gives no differing columns)" % vn
            if cb != cn:
                return CHANGED, "other columns differ: %s, now %s" % (", ".join(cb) or "-", ", ".join(cn or []) or "-")
        fb, fn = (before.get("fingerprint") or {}).get("sha256"), (now.get("fingerprint") or {}).get("sha256")
        if fb is None or fn is None:
            return UNCHANGED, vn + ("" if fb is not None or fn is None else
                                    " (the previous report holds no fingerprint: other values cannot be seen)")
        if fb != fn:
            return CHANGED, "the same verdict (%s), other evidence: %s" % (vn, other_evidence(before, now))
        return UNCHANGED, vn
    if a == b:
        return UNCHANGED, vn
    if b == "D" and a in ("A", "R", "C"):
        why = _not_by_uncompared(before, now, a, b)
        if why:
            return CHANGED, "%s, now %s; %s" % (vb, vn, why)
        return NEW, "%s, now %s" % (vb, vn)
    if a == "D" and b in ("A", "R"):
        why = _not_by_uncompared(before, now, a, b)
        if why:
            return CHANGED, "%s, now %s; %s" % (vb, vn, why)
        return FIXED, "%s, now %s%s" % (vb, vn, " (agrees under the rules in force)" if b == "R" else "")
    if {a, b} == {"A", "R"}:
        return CHANGED, ("agreement under the rules gained: agreed strictly, now only under the rules (%s)" % vn
                         if b == "R" else "agreement under the rules lost: agreed only under the rules, now strictly "
                         "(%s)" % vn)
    return CHANGED, "%s, now %s%s" % (vb, vn, _too_long_note(before, now))


def _shown(c: dict) -> tuple:
    if c.get("stable_difference"):  # the other side's value moves by nature: compared as the fingerprint does
        return (fingerprint.call_item(c),)
    return (c.get("outcome"), json.dumps(fingerprint.result(c.get("source")), sort_keys=True, default=str),
            json.dumps(fingerprint.result(c.get("target")), sort_keys=True, default=str))


def other_evidence(before: dict, now: dict) -> str:
    """Why two fingerprints of one object differ, in words: for a function, its calls matched by their arguments;
    for a view, its differing rows by their short hashes (when both reports keep them)."""
    if now.get("kind") in ("function", "procedure", "trigger"):
        fb = {_key(c): c for c in fingerprint.found_calls(before)}
        fn = {_key(c): c for c in fingerprint.found_calls(now)}
        allb = {_key(c): c for c in before.get("calls") or []}
        alln = {_key(c): c for c in now.get("calls") or []}
        counts = collections.Counter()
        for k, c in fn.items():
            if k not in allb:
                counts["differ that were not called before"] += 1
            elif k not in fb:
                counts["differ that agreed before"] += 1
            elif _shown(fb[k]) != _shown(c):
                counts["that differed before now differ otherwise (another outcome or other values)"] += 1
        for k in fb:
            if k not in fn:
                counts["that differed before agree now" if k in alln else
                       "that differed before were not called now"] += 1
        parts = ["%d calls %s" % (n, w) for w, n in counts.items()]
        return "; ".join(parts) or "the calls that differ are the same, their results are not"
    rb, rn = (before.get("fingerprint") or {}).get("rows"), (now.get("fingerprint") or {}).get("rows")
    if rb is None or rn is None:
        return "the rows on one side only are not what they were (too many to say which)"
    cb, cn = collections.Counter(rb), collections.Counter(rn)
    gone, new = sum((cb - cn).values()), sum((cn - cb).values())
    parts = []
    if new:
        parts.append("%d rows on one side only that were not before" % new)
    if gone:
        parts.append("%d rows on one side only before that are not now" % gone)
    return "; ".join(parts) or "the rows on one side only are the same; the columns or the shape are not"


def _too_long_note(before: dict, now: dict) -> str:
    """For a move to or from a function CANNOT TELL because its result is too long: said in the detail."""
    for o, when in ((now, "now"), (before, "before")):
        if o.get("kind") in ("function", "procedure", "trigger") and o.get("verdict") == CANNOT and \
                o.get("calls_set_aside"):
            return "; CANNOT TELL %s because every call it could judge was set aside as too long (not compared): " \
                   "neither a fix nor a new difference" % when
    return ""


def found_by_origin(o: dict) -> dict[str, int]:
    """The calls of a differing function by where their arguments come from (`values_from`)."""
    out: dict[str, int] = {}
    for c in _found(o):
        k = c.get("values_from") or "-"
        out[k] = out.get(k, 0) + 1
    return out


def compare(prev: Previous, res: dict) -> dict:
    """The section Since the last run: every object of either run with its category."""
    now = {(o["kind"], norm_name(o["name"])): o for o in res["objects"]}
    not_run_now = {(x["kind"], norm_name(x["name"])): x for x in res.get("not_selected", [])}
    left_now = {norm_name(x["name"]): x for x in res.get("left_out", [])}
    left_before = {norm_name(x["name"]): x for x in prev.report.get("left_out", []) if isinstance(x, dict) and
                   isinstance(x.get("name"), str)}
    kinds_now = {k.rstrip("s") for k in (res.get("settings") or {}).get("objects", ["views", "functions"])}
    kinds_before = {k.rstrip("s") for k in (prev.report.get("settings") or {}).get("objects", ["views", "functions"])}
    rows = []
    # every object compared in either run, and every object paired but not run now (listed in not_selected), even when
    # the previous report did not compare it: the section counts as many NOT RUN NOW as the summary counts not run
    for key in sorted(set(now) | set(prev.objects) | set(not_run_now)):
        kind, _ = key
        b, n = prev.objects.get(key), now.get(key)
        if b is None and n is None:
            x = not_run_now[key]
            lb = left_before.get(key[1])
            rows.append({"kind": kind, "name": x["name"], "category": NOT_RUN_NOW, "before": "-",
                         "detail": "not run now (%s); not compared before (%s)" % (
                             x["why"], ("left out: %s" % lb["reason"]) if lb else
                             "not run in that run" if key in prev.not_selected else "not in the previous report")})
            continue
        name = (n or b)["name"]
        row: dict[str, Any] = {"kind": kind, "name": name}
        if b is not None and n is not None:
            row["category"], row["detail"] = category(b, n)
            row["before"], row["now"] = _verdict(b), _verdict(n)
        elif n is not None:
            row["now"] = _verdict(n)
            if key in prev.not_selected or kind not in kinds_before:
                row["category"], row["detail"] = NOT_RUN_BEFORE, "not run in the previous run; now %s" % row["now"]
            else:
                lb = left_before.get(key[1])
                row["category"] = APPEARED
                row["detail"] = "now %s%s" % (row["now"], ("; left out before: %s" % lb["reason"]) if lb else
                                              "; not compared before")
        else:
            row["before"] = _verdict(b)
            if key in not_run_now or kind not in kinds_now:
                row["category"] = NOT_RUN_NOW
                row["detail"] = "%s before; not run now (%s)" % (row["before"], not_run_now[key]["why"] if key in
                                                                 not_run_now else "--objects")
                if key not in not_run_now:  # a kind not compared now: never paired, so not in not_selected
                    row["kind_not_compared"] = True
            else:
                ln = left_now.get(key[1])
                row["category"] = DISAPPEARED
                row["detail"] = "%s before; %s" % (row["before"], ("left out now: %s" % ln["reason"]) if ln else
                                                   "not compared now")
        if n is not None:
            row["differs_now"] = n["verdict"] in DIFFERS
            row["accepted"] = bool(n.get("accepted"))
            if row["differs_now"] and kind in ("function", "procedure", "trigger"):
                by = found_by_origin(n)
                if by:  # where the arguments of the calls that find the difference come from
                    row["differing_calls_by_origin"] = by
                if n.get("differs_only_with_empty_string"):
                    row["differs_only_with_empty_string"] = True
                if n.get("differs_only_at_number_edges"):
                    row["differs_only_at_number_edges"] = True
        rows.append(row)
    counts = {c: sum(r["category"] == c for r in rows) for c in CATEGORIES}
    notes = []
    blind = [r for r in rows if "previous report holds no fingerprint" in r.get("detail", "")]
    if blind:
        notes.append("the previous report holds no fingerprints (written by an earlier version): for %d objects that "
                     "differ in both runs with the same verdict, a change of their values or rows cannot be seen; "
                     "they are UNCHANGED" % len(blind))
    pr = [x.get("rule") for x in prev.report.get("rules_in_force") or []]
    nr = [x["rule"] for x in res.get("rules_in_force") or []]
    pn = {x.get("rule"): x.get("n") for x in prev.report.get("rules_in_force") or []}
    nn = {x["rule"]: x.get("n") for x in res.get("rules_in_force") or []}
    if pr != nr or pn != nn:
        notes.append("the rules in force differ: before %s, now %s; a reading may have changed with them" % (
            _rules_text(prev.report.get("rules_in_force") or []), _rules_text(res.get("rules_in_force") or [])))
    if "rules_in_force" not in prev.report:
        notes.append("the previous report was written by an earlier version: it holds the strict reading only")
    for side in ("source", "target"):
        pe = (prev.report.get(side) or {}).get("endpoint")
        ne = (res.get(side) or {}).get("endpoint")
        if pe and ne and pe != ne:
            notes.append("the %s differs: before %s, now %s" % (side, pe, ne))
    return {"previous": prev.describe(), "counts": counts, "notes": notes, "objects": rows}


def _rules_text(rules: list) -> str:
    if not rules:
        return "none"
    return ", ".join(("%s = %s" % (x.get("rule"), x["n"])) if x.get("n") is not None else str(x.get("rule"))
                     for x in rules)


COUNTED = (NEW, CHANGED, APPEARED)  # the categories of a difference not in the previous run, or of another kind


def counted_since(row: dict) -> bool:
    """With --exit-on-new: an object that counts towards the exit code: it differs now, is not accepted, and is NEW,
    CHANGED or APPEARED (a difference not in the previous run, or of another kind than there)."""
    return bool(row.get("differs_now")) and not row.get("accepted") and row["category"] in COUNTED
