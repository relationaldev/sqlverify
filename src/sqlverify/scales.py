"""Numbers at the scale the code declares, inside the ranges the code accepts: a further source of values for numeric
parameters (`functions.build_tuples`, origin ORIGIN_NUMBER), for functions and for routines compared by their effects.

A difference that shows only for some numbers: a rate the code accepts strictly between two literals (greater than 0,
less than 0.5), kept in a NUMBER on the source and in a numeric(5,2) on the target, is rounded on one side only when it
has three decimals. So, per numeric parameter:
  (a) between each pair of adjacent numeric literals that the routine's texts (either side) compare the parameter
      with or bound it by (`sources.compared_constants`), values strictly inside: the midpoint, and values with 1, 3
      and 5 decimals;
  (b) for each scale s declared for a numeric type in either side's texts (parameters, local variables) or in the
      columns the routine writes, the scales that differ between the two sides first (at most MAX_SCALES), values with
      s + 1 decimals whose last digit is 4 and 5 (rounding down and up): inside the ranges of (a) when there are any,
      else next to a value from the data (or 1);
  (c) long decimals (0.3.0): values with 20 and 30 decimals (LONG_DECIMALS, each within MAX_DIGITS significant
      digits) strictly inside each range of (a), or, without one, next to a value from the data (or 1): a division by
      such a number keeps 38 significant digits on Oracle and fewer on PostgreSQL.
"""
from __future__ import annotations

import decimal
import re
from typing import Any

from .sources import strip_comments

MAX_SCALES = 3  # scales read per routine
MAX_RANGES = 3  # ranges between literals used per parameter
LONG_DECIMALS = (20, 30)  # long decimals, inside each range or, without one, next to a value from the data (0.3.0, L3)
MAX_DIGITS = 38  # significant digits both engines hold (`functions.MAX_NUMBER_DIGITS`)
SPOT = decimal.Decimal("0.3713579")  # where inside a range a value with d decimals is placed (not a round place)
_NUM_DECL = re.compile(r"(?i)\b(number|numeric|decimal|dec)\s*\(\s*(\d+)\s*(?:,\s*(-?\d+)\s*)?\)")


def _scales(texts: list[str]) -> set[int]:
    out: set[int] = set()
    for t in texts:
        for m in _NUM_DECL.finditer(strip_comments(t or "")):
            s = int(m.group(3)) if m.group(3) is not None else 0
            if 0 <= s <= 10:
                out.add(s)
    return out


def declarations(texts: list[str]) -> list[tuple[int, int]]:
    """The (precision, scale) of every numeric type declared with a precision in the texts (a column type too:
    NUMBER(10) is (10, 0)), each once, in order: what the cause table compares between the two sides
    (`causes.r_scale_rounding`)."""
    out: set[tuple[int, int]] = set()
    for t in texts:
        for m in _NUM_DECL.finditer(strip_comments(t or "")):
            out.add((int(m.group(2)), int(m.group(3)) if m.group(3) is not None else 0))
    return sorted(out)


def declared_scales(source: list[str], target: list[str]) -> list[int]:
    """The scales declared for numeric types in the source's texts (and column types) and the target's: those
    declared on one side only first (where the two sides differ), then those of both; at most MAX_SCALES."""
    s, t = _scales(source), _scales(target)
    return (sorted(s ^ t) + sorted(s & t))[:MAX_SCALES]


def ranges(literals: list[decimal.Decimal]) -> list[tuple[decimal.Decimal, decimal.Decimal]]:
    """Adjacent pairs of the distinct literals, in order: (lo, hi) with lo < hi; at most MAX_RANGES."""
    xs = sorted(set(literals))
    return list(zip(xs, xs[1:]))[:MAX_RANGES]


LONG_SPOT = decimal.Decimal("0.371357913579135791357913579135791")  # SPOT's digits, carried on for long decimals


def _digits(v: decimal.Decimal) -> int:
    t = v.normalize(decimal.Context(prec=1000)).as_tuple()
    return len(t.digits) if v != 0 else 0


_WIDE = decimal.Context(prec=200)


def _q(x: decimal.Decimal, d: int) -> decimal.Decimal:
    return x.quantize(decimal.Decimal(1).scaleb(-d), rounding=decimal.ROUND_HALF_EVEN, context=_WIDE)


def _txt(x: decimal.Decimal) -> str:
    s = format(x, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def values(rngs: list[tuple[decimal.Decimal, decimal.Decimal]], scales: list[int],
           near: decimal.Decimal | None) -> list[tuple[decimal.Decimal, str]]:
    """[(value, label)]: (a) inside each range, (b) at each scale (see the module text); each value once."""
    out: list[tuple[decimal.Decimal, str]] = []
    seen: set = set()

    def add(v: decimal.Decimal, label: str) -> None:
        if v not in seen:
            seen.add(v)
            out.append((v, label))
    for lo, hi in rngs:
        add((lo + hi) / 2, "the midpoint of %s and %s, which the text compares it with" % (_txt(lo), _txt(hi)))
        for d in (1, 3, 5):
            v = _q(_WIDE.add(lo, _WIDE.multiply(_WIDE.subtract(hi, lo), SPOT)), d)
            if lo < v < hi:
                add(v, "%d decimal%s, strictly between %s and %s" % (d, "" if d == 1 else "s", _txt(lo), _txt(hi)))
    for s in scales:
        step = decimal.Decimal(1).scaleb(-(s + 1))
        bases = []
        for lo, hi in rngs:
            b = _q(lo + (hi - lo) * SPOT, s)
            if lo <= b < hi:
                bases.append((b, lo, hi))
        if not rngs:
            bases.append((_q(near if near is not None else decimal.Decimal(1), s), None, None))
        for b, lo, hi in bases[:1] if not rngs else bases:
            for last, how in ((4, "rounds down"), (5, "rounds up")):
                v = b + step * last
                if lo is not None and not lo < v < hi:
                    continue
                add(v, "%d decimals, one more than the declared scale %d (%s)" % (s + 1, s, how))
    # (c) long decimals, after the others: inside each range, or next to a value from the data (or 1)
    for lo, hi in rngs:
        for d in LONG_DECIMALS:
            v = _q(_WIDE.add(lo, _WIDE.multiply(_WIDE.subtract(hi, lo), LONG_SPOT)), d)
            if lo < v < hi and _digits(v) <= MAX_DIGITS:
                add(v, "%d decimals, strictly between %s and %s" % (d, _txt(lo), _txt(hi)))
    if not rngs:
        b = (near if near is not None else decimal.Decimal(1)).to_integral_value(rounding=decimal.ROUND_FLOOR)
        for d in LONG_DECIMALS:
            v = _WIDE.add(b, _q(LONG_SPOT, d))
            if _digits(v) <= MAX_DIGITS:
                add(v, "%d decimals, next to %s" % (d, _txt(b)))
    return out


def column_types(cat: Any, keys: list[tuple]) -> list[str]:
    """The types of the columns of the tables (catalog keys) a routine writes."""
    out = []
    for k in keys:
        t = getattr(cat, "tables", {}).get(k)
        if t is not None:
            out += [c.type for c in t.columns]
    return out


__all__ = ["declarations", "declared_scales", "ranges", "values", "column_types", "MAX_SCALES"]
