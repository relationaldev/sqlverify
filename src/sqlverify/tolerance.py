"""Tolerance rules: a second reading of every comparison, beside the strict one.

The rules are stated in the acceptance file (`acceptance.load`, table [rules]); each is off unless the file turns it
on. A rule is applied only to a pair of values that differ under the strict rules (`compare.values_equal`); it never
changes the strict reading, which every report keeps. A value pair agrees under the rules in force when it agrees
under ONE of them alone (rules are never chained: a single blank against NULL needs the trailing-blank rule and then
the empty-string rule, and so stays a difference).

  significant_digits = N    two numbers agree when both, rounded to N significant digits (a tie rounded away from
                            zero), are equal. Exact numbers and floating values alike. Never when both are whole
                            numbers (1234567 against 1234568 stays a difference); zero agrees only with zero; a
                            rounded value keeps its sign and its exponent.
  trailing_blanks           two texts agree when they are equal once the blanks (U+0020 only) at their ends are
                            removed. Leading blanks, blanks inside, tabs, line ends and other spaces still count.
  empty_string_as_null      NULL agrees with the empty text '' (and only with it: not with ' ').
  timestamps_to_the_second  two timestamps (or two times of day) agree when they fall in the same whole second
                            (each with its fraction of a second dropped), or when one is a whole second and the
                            other, rounded to the nearest second (half a second up), is that second.
  number_edges_set_aside    a call of a function or routine, or a trigger's statement, that passes a number at the
                            edges of the engines' number types (`functions.ORIGIN_EDGE`) and is not in agreement (a
                            value or an effect differs, or it failed on one side only) is set aside: neither a
                            difference nor an agreement; the verdict rests on the other calls. It reads calls, not
                            value pairs, and touches no view.

Rows of a view are matched in two steps: strictly first (`compare.multiset_diff`), then the rows left over are
matched again with the rules (`match_rows`): two rows match when every value pair agrees strictly or under a rule,
each column under its own rule (one column may agree by its digits, another by its blanks, a third by its second).
The rows are put in buckets by a key that two such rows share, then matched within each bucket; a last pass puts the
rows still left over in buckets by the columns no rule can touch alone, so that a pair is never missed because two
values that agree were given different keys (a rounding at a boundary, a float that agrees only at the tolerance).
"""
from __future__ import annotations

import collections
import datetime as dt
import decimal
import json
import math
import re
from dataclasses import dataclass
from typing import Any

from .compare import _GROUP, normalize, row_key, type_family, values_equal

DIGITS = "significant_digits"
TRAILING = "trailing_blanks"
EMPTY = "empty_string_as_null"
SECONDS = "timestamps_to_the_second"
EDGES = "number_edges_set_aside"
ORDER = (DIGITS, TRAILING, EMPTY, SECONDS, EDGES)  # the order in which a pair is tried and rules are listed
MEANING = {
    DIGITS: "numbers agree when both, rounded to %s significant digits (a tie away from zero), are equal; never two "
            "whole numbers",
    TRAILING: "texts agree when equal once the blanks (U+0020) at their ends are removed",
    EMPTY: "NULL agrees with the empty text '' (not with a blank)",
    SECONDS: "timestamps agree when in the same whole second, or when one is a whole second and the other rounds "
             "to it (half up)",
    EDGES: "calls and statements that pass a number at the edges of the engines' number types and are not in "
           "agreement are set aside (neither a difference nor an agreement)",
}
EDGES_ASIDE = "set_aside_number_edges"  # a call's outcome in the reading under number_edges_set_aside
MAX_DIGITS = 100
KUHN_MAX = 40_000  # buckets whose product of sizes is at most this are matched exactly (augmenting paths)
GREEDY_SCAN = 500  # in larger buckets, each row is tried against at most this many candidates


@dataclass(frozen=True)
class Rules:
    significant_digits: int | None = None
    trailing_blanks: bool = False
    empty_string_as_null: bool = False
    timestamps_to_the_second: bool = False
    number_edges_set_aside: bool = False

    @property
    def active(self) -> bool:
        return bool(self.significant_digits) or self.trailing_blanks or self.empty_string_as_null or \
            self.timestamps_to_the_second or self.number_edges_set_aside

    def in_force(self) -> list[str]:
        """The names of the rules in force, in a fixed order."""
        return [r for r in ORDER if (self.significant_digits if r == DIGITS else getattr(self, r))]

    def describe(self) -> list[dict]:
        out = []
        for r in self.in_force():
            d: dict[str, Any] = {"rule": r, "meaning": MEANING[r] % self.significant_digits if r == DIGITS
                                 else MEANING[r]}
            if r == DIGITS:
                d["n"] = self.significant_digits
            out.append(d)
        return out

    def label(self, rule: str) -> str:
        return "%s = %d" % (rule, self.significant_digits) if rule == DIGITS else rule


# ---------------------------------------------------------------- one value pair

def _number(v: Any) -> decimal.Decimal | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return decimal.Decimal(v)
    if isinstance(v, float):
        return decimal.Decimal(repr(v)) if math.isfinite(v) else None
    if isinstance(v, dict) and "dec" in v:
        try:
            d = decimal.Decimal(v["dec"])
        except (decimal.InvalidOperation, TypeError):
            return None
        return d if d.is_finite() else None
    return None


def round_sig(d: decimal.Decimal, n: int) -> decimal.Decimal:
    """d rounded to n significant digits, a tie away from zero (0 stays 0)."""
    if d == 0:
        return decimal.Decimal(0)
    return decimal.Context(prec=n, rounding=decimal.ROUND_HALF_UP, Emax=999999, Emin=-999999).plus(d)


def _whole(d: decimal.Decimal) -> bool:
    return d == d.to_integral_value()


def digits_agree(a: Any, b: Any, n: int) -> bool:
    da, db = _number(a), _number(b)
    if da is None or db is None:
        return False
    if _whole(da) and _whole(db):
        return False  # two whole numbers are compared to every digit
    return round_sig(da, n) == round_sig(db, n)


_STAMP = re.compile(r"^(TS|T):(?:(\d{4}-\d\d-\d\d) )?(\d\d):(\d\d):(\d\d)(?:\.(\d{1,9}))?$")


def _stamp(v: Any) -> tuple[str, dt.datetime, int] | None:
    """('TS' or 'T', the whole second, the fraction in nanoseconds) of a normalized timestamp or time of day."""
    if not isinstance(v, str):
        return None
    m = _STAMP.match(v)
    if not m or (m.group(1) == "TS") != (m.group(2) is not None):
        return None
    try:
        day = dt.date.fromisoformat(m.group(2)) if m.group(2) else dt.date(2000, 1, 1)
        whole = dt.datetime(day.year, day.month, day.day, int(m.group(3)), int(m.group(4)), int(m.group(5)))
    except ValueError:
        return None
    frac = int((m.group(6) or "").ljust(9, "0") or 0)
    return m.group(1), whole, frac


def seconds_agree(a: Any, b: Any) -> bool:
    sa, sb = _stamp(a), _stamp(b)
    if sa is None or sb is None or sa[0] != sb[0]:
        return False
    if sa[1] == sb[1]:
        return True  # the same whole second, each fraction dropped
    for x, y in ((sa, sb), (sb, sa)):
        if x[2] == 0 and y[2] >= 500_000_000:  # x a whole second; y rounded half up
            try:
                if y[1] + dt.timedelta(seconds=1) == x[1]:
                    return True
            except OverflowError:
                pass
    return False


def _is_text(v: Any, fam: str) -> bool:
    return isinstance(v, str) and fam == "text"


def agrees_under(a: Any, b: Any, fa: str, fb: str, rules: Rules) -> str:
    """The rule under which two normalized values that differ strictly agree ('' when none does). fa, fb: the
    families of the two values (`compare.type_family`); a date or time compared as text has the family text."""
    if a is None and b is None:
        return ""
    if rules.significant_digits and _GROUP.get(fa) == "number" and _GROUP.get(fb) == "number":
        if digits_agree(a, b, rules.significant_digits):
            return DIGITS
    if rules.trailing_blanks and _is_text(a, fa) and _is_text(b, fb) and a.rstrip(" ") == b.rstrip(" "):
        return TRAILING
    if rules.empty_string_as_null and ((a is None and b == "" and fb == "text") or
                                       (b is None and a == "" and fa == "text")):
        return EMPTY
    if rules.timestamps_to_the_second and fa in ("date", "timestamp", "timestamptz", "time") and \
            fb in ("date", "timestamp", "timestamptz", "time") and seconds_agree(a, b):
        return SECONDS
    return ""


def pair_reading(a: Any, b: Any, fa: str, fb: str, rules: Rules) -> str:
    """'same' when two values agree strictly, else the rule under which they agree, else 'differs'."""
    if values_equal(a, b):
        return "same"
    return agrees_under(a, b, fa, fb, rules) or "differs"


# ---------------------------------------------------------------- function results

def call_rule(src: dict, tgt: dict, rules: Rules) -> str:
    """For a call whose two results differ strictly (outcomes {"kind": "value", "value", "type"}): the rule under
    which they agree, or ''."""
    if src.get("kind") != "value" or tgt.get("kind") != "value":
        return ""
    fa, fb = type_family(src.get("type")), type_family(tgt.get("type"))
    text_mode = "text" in (fa, fb) and fa != fb
    a, b = normalize(src["value"], text_mode), normalize(tgt["value"], text_mode)
    if text_mode:
        fa = fb = "text"
    return agrees_under(a, b, fa, fb, rules)


# ---------------------------------------------------------------- rows of a view

def column_families(scols: list, tcols: list) -> list[tuple[str, str]]:
    """Per column, the families of the two sides as the comparison reads them (text for a date compared as text)."""
    out = []
    for s, t in zip(scols, tcols):
        fa, fb = type_family(s[1]), type_family(t[1])
        if fa != fb and "text" in (_GROUP.get(fa), _GROUP.get(fb)):
            fa = fb = "text"
        out.append((fa, fb))
    return out


def _soft(fams: tuple[str, str], rules: Rules) -> bool:
    """A column whose values may agree other than by equal keys: a rule can apply, or a floating value."""
    fa, fb = fams
    if "float" in (fa, fb):
        return True
    if rules.significant_digits and _GROUP.get(fa) == "number" and _GROUP.get(fb) == "number":
        return True
    if (rules.trailing_blanks or rules.empty_string_as_null) and "text" in (fa, fb):
        return True
    dts = ("date", "timestamp", "timestamptz", "time")
    return rules.timestamps_to_the_second and fa in dts and fb in dts


def _coarse(v: Any, fams: tuple[str, str], rules: Rules, step: int) -> Any:
    """A key equal for any two values that agree (strictly or under a rule), so that rows are matched within buckets.
    Numbers: rounded to N significant digits under that rule, else floating values to 6 digits (as the strict
    comparison buckets them). Timestamps under the seconds rule: step 0 cut to the second, step 1 rounded to the second
    (half up), step 2 left out of the key. Step 3 (`match_rows`'s last pass) leaves every such column out. Texts: blanks at the end removed, '' as NULL, under those rules."""
    if v is None:
        return None
    d = None if isinstance(v, str) else _number(v)
    if d is not None:
        if rules.significant_digits:
            # the rounded value's own form ("1.50000000000000" and "1.5" are one number): the key of a number
            return "n:" + str(round_sig(d, rules.significant_digits).normalize())
        if "float" in fams or isinstance(v, float):
            return float("%.6g" % float(d)) if d else 0.0
        return v
    if isinstance(v, str):
        st = _stamp(v) if rules.timestamps_to_the_second else None
        if st is not None:
            if step == 2:
                return "~ts"
            whole = st[1]
            if step == 1 and st[2] >= 500_000_000:
                try:
                    whole = whole + dt.timedelta(seconds=1)
                except OverflowError:
                    pass
            return st[0] + ":" + whole.isoformat()
        if rules.trailing_blanks:
            v = v.rstrip(" ")
        if rules.empty_string_as_null and v == "":
            return None
    return v


def _row_agrees(r: list, q: list, cols: list[int], fams: list, rules: Rules) -> bool:
    for i in cols:
        a, b = r[i], q[i]
        if values_equal(a, b):
            continue
        if not agrees_under(a, b, fams[i][0], fams[i][1], rules):
            return False
    return True


def _match_bucket(S: list, T: list, cols: list[int], fams: list, rules: Rules) -> list[tuple[int, int]]:
    """Pairs (i, j) of rows of S and T that agree on the columns `cols`: a maximum matching (augmenting paths) when
    the bucket is small, else a greedy one in the rows' order."""
    if len(S) * len(T) <= KUHN_MAX:
        adj = [[j for j, q in enumerate(T) if _row_agrees(r, q, cols, fams, rules)] for r in S]
        owner: dict[int, int] = {}

        def augment(i: int, seen: set) -> bool:
            for j in adj[i]:
                if j in seen:
                    continue
                seen.add(j)
                if j not in owner or augment(owner[j], seen):
                    owner[j] = i
                    return True
            return False
        for i in range(len(S)):
            augment(i, set())
        return sorted((i, j) for j, i in owner.items())
    out, free = [], list(range(len(T)))
    for i, r in enumerate(S):
        for k, j in enumerate(free[:GREEDY_SCAN]):
            if _row_agrees(r, T[j], cols, fams, rules):
                out.append((i, j))
                free.pop(k)
                break
    return out


def match_rows(only_s: list, only_t: list, fams: list, rules: Rules, cols: list[int] | None = None
               ) -> tuple[list, list, list[tuple[list, list]]]:
    """The rows left over by the strict comparison, matched again under the rules on the columns `cols` (all when
    None): (source rows still unmatched, target rows still unmatched, matched pairs). Deterministic: rows are taken
    in the order of their keys."""
    n = len(fams)
    cols = list(range(n)) if cols is None else cols
    soft = [i for i in cols if _soft(fams[i], rules)]
    hard = [i for i in cols if i not in soft]
    S = sorted(only_s, key=row_key)
    T = sorted(only_t, key=row_key)
    pairs: list[tuple[list, list]] = []
    stamps = rules.timestamps_to_the_second and any(
        {fams[i][0], fams[i][1]} & {"date", "timestamp", "timestamptz", "time"} for i in soft)
    for step in (0, 1, 2, 3):
        if not S or not T:
            break
        if step in (1, 2) and not stamps:
            continue  # steps 1 and 2 differ from the first only for timestamps under the seconds rule
        if step == 3 and not soft:
            break
        bs: dict[str, list[int]] = collections.defaultdict(list)
        bt: dict[str, list[int]] = collections.defaultdict(list)

        def key(r: list) -> str:
            # step 3: only the columns no rule can touch; every soft column is left to `_row_agrees`
            return row_key([r[i] for i in hard] + ([] if step == 3 else
                                                  [_coarse(r[i], fams[i], rules, step) for i in soft]))
        for i, r in enumerate(S):
            bs[key(r)].append(i)
        for j, q in enumerate(T):
            bt[key(q)].append(j)
        used_s, used_t = set(), set()
        for k in sorted(bs):
            if k not in bt:
                continue
            si, tj = bs[k], bt[k]
            for a, b in _match_bucket([S[i] for i in si], [T[j] for j in tj], soft, fams, rules):
                used_s.add(si[a])
                used_t.add(tj[b])
                pairs.append((S[si[a]], T[tj[b]]))
        S = [r for i, r in enumerate(S) if i not in used_s]
        T = [q for j, q in enumerate(T) if j not in used_t]
    return S, T, pairs


def count_rules(pairs: list[tuple[list, list]], fams: list, rules: Rules) -> collections.Counter:
    """Per rule, the value pairs of matched rows that differ strictly and agree under that rule."""
    c: collections.Counter = collections.Counter()
    for r, q in pairs:
        for i, (a, b) in enumerate(zip(r, q)):
            if not values_equal(a, b):
                rule = agrees_under(a, b, fams[i][0], fams[i][1], rules)
                if rule:
                    c[rule] += 1
    return c


def differing_columns(rest_s: list, rest_t: list, names: list[str], fams: list, rules: Rules) -> list[str]:
    """The columns whose values differ under the rules among the rows left over: per column, the multisets of its
    values matched under the rules; a column with a value left on either side differs."""
    out = []
    for i, name in enumerate(names):
        a = [[r[i]] for r in rest_s]
        b = [[r[i]] for r in rest_t]
        x, y = _strict_left(a, b)
        if not x and not y:
            continue
        x, y, _ = match_rows(x, y, [fams[i]], rules)
        if x or y:
            out.append(name)
    return out


def _strict_left(a: list, b: list) -> tuple[list, list]:
    ca = collections.Counter(row_key(r) for r in a)
    cb = collections.Counter(row_key(r) for r in b)
    return [json.loads(k) for k, n in (ca - cb).items() for _ in range(n)], \
        [json.loads(k) for k, n in (cb - ca).items() for _ in range(n)]


def pair_evidence(rest_s: list, rest_t: list, differing: list[int], fams: list, rules: Rules,
                  limit: int = 5) -> list[tuple[list, list]]:
    """Pairs of a source row and a target row left over that agree, strictly or under the rules, on every column
    outside `differing` (evidence of the reading under the rules)."""
    keep = [i for i in range(len(fams)) if i not in differing]
    _, _, pairs = match_rows(rest_s, rest_t, fams, rules, keep)
    return sorted(pairs, key=lambda p: row_key(p[0]))[:limit]


# ---------------------------------------------------------------- the two readings on one record

READING_KEYS = ("verdict", "verdict_text", "reason", "ways", "evidence", "fingerprint")
STRICT_KEYS = ("verdict", "verdict_text", "reason", "fingerprint")  # kept under "strict" for every object


def mark_strict(rec: dict) -> None:
    """Every compared object carries its strict reading under "strict" and its counts of value pairs that agree only
    under a rule under "agree_only_under" (empty when no rule is in force)."""
    if "strict" not in rec:
        rec["strict"] = {k: rec[k] for k in STRICT_KEYS if k in rec}
    rec.setdefault("agree_only_under", {})


def apply_reading(rec: dict, reading: dict | None, counts: dict, rules: Rules) -> None:
    """Keep the strict reading under "strict" and make the reading under the rules (when it differs) the record's
    verdict, reason, ways and evidence; count the value pairs that agree only under each rule in force."""
    rec["strict"] = {k: rec[k] for k in STRICT_KEYS if k in rec}
    rec["agree_only_under"] = {r: int(counts.get(r, 0)) for r in rules.in_force()}
    if reading is None:
        return
    for k in ("ways", "evidence"):
        if k in rec:
            rec["strict"][k] = rec[k]
    for k in READING_KEYS:
        if k in reading:
            rec[k] = reading[k]
        elif k in ("ways", "evidence", "fingerprint"):
            rec.pop(k, None)
    if "n" in reading:
        rec["n"] = reading["n"]


__all__ = ["Rules", "ORDER", "agrees_under", "pair_reading", "call_rule", "match_rows", "count_rules",
           "differing_columns", "pair_evidence", "column_families", "mark_strict", "apply_reading"]
