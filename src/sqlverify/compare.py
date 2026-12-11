"""Comparing two results: type families, values across types, rows as multisets.

Rules:
- Each reported column type maps to a family (`type_family`). Integers, decimals and money are one family, "exact
  number": a NUMBER column against an integer column holding the same values is a change of type, reported as a
  note, not a difference.
- Values are compared after `normalize` for the pair of families: exact numbers by value (0.30 = 0.3 = 30e-2), a
  date as the timestamp at its midnight, dates and times as instants (a timestamp with a zone at UTC, a timestamp
  without a zone read as a time at UTC: `values.instant`), floating numbers at a relative tolerance of 1e-9 (an exact number against a
  float is compared as floats). Families that cannot hold the same value (a number against a text) are not
  compared; the columns are named and the result is a SHAPE.
- Rows are compared as multisets (a view has no order). Matching is by an exact key first, then, for rows left over
  that hold floating values, at the tolerance.
"""
from __future__ import annotations

import collections
import decimal
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

from .values import instant

REL_TOL = 1e-9

_INT = re.compile(r"^(tinyint|smallint|integer|int|bigint|int2|int4|int8|serial|bigserial|smallserial|"
                  r"binary_integer|pls_integer|natural|positive)$")


# A PostgreSQL type of the database itself (an enum, a domain, a composite, a range, an array of these), as the
# PostgreSQL engine names a column of it: by its schema-qualified name, never its object identifier, which differs
# between two servers; an enum with its labels in order: 'upg.rating (enum: 'low', 'mid', 'high')'.
_ENUM = re.compile(r"^(.*?) \(enum: (.*)\)$", re.S)
_QUALIFIED = re.compile(r'^(?:"(?:[^"]|"")+"|[^\s."(\[]+)\.')


def enum_parts(type_name: str | None) -> tuple[str, str] | None:
    """(the type's name, its labels as written) for an enum named as above, else None."""
    m = _ENUM.match(str(type_name or "").strip())
    return (m.group(1), m.group(2)) if m else None


def type_family(type_name: str | None) -> str:
    """An engine's reported column type -> a comparison family. A type of the database itself (schema-qualified, as
    the PostgreSQL engine names it) is a family of its own name; an enum's labels belong to its family, so that two
    enums of one name hold the same values only with the same labels in the same order."""
    raw = str(type_name or "").strip()
    e = enum_parts(raw)
    if e:
        return "other:%s (enum: %s)" % (re.sub(r"\s+", " ", e[0].lower()), e[1])
    t = re.sub(r"\s+", " ", raw.lower())
    if _QUALIFIED.match(t) and not re.match(r'^"?(pg_catalog|sys)"?\.', t):
        return "other:" + t
    t = re.sub(r"^(pg_catalog|sys)\.", "", t).strip('"')
    if t.endswith("[]") or t.startswith("_"):
        return "array"
    if _INT.match(t) or t.startswith(("decimal", "numeric", "number", "decfloat", "money", "smallmoney")):
        return "exact"
    if re.match(r"^(double|real|float|float4|float8|double precision|binary_double|binary_float)\b", t):
        return "float"
    if t in ("boolean", "bool", "bit"):
        return "boolean"
    if t.startswith(("varchar", "char", "character", "bpchar", "nvarchar", "nchar", "varchar2", "nvarchar2",
                     "clob", "nclob", "long", "text", "ntext", "string", "name", "uniqueidentifier", "uuid",
                     "sysname", "graphic", "vargraphic", "dbclob", "xml", "json", "jsonb", "citext", "rowid")):
        return "text"
    if t == "date":
        return "date"
    if t.startswith(("timestamp", "datetime", "smalldatetime")):
        if "time zone" in t or t in ("timestamptz", "datetimeoffset") or t.startswith("datetimeoffset"):
            return "timestamptz"
        return "timestamp"
    if t.startswith("datetimeoffset"):
        return "timestamptz"
    if t.startswith("time"):
        return "time"
    if t.startswith("interval"):
        return "interval"
    if t.startswith(("bytea", "blob", "raw", "binary", "varbinary", "image", "rowversion", "long raw", "bfile")):
        return "binary"
    return "other:" + t


def fine_family(type_name: str | None) -> str:
    """The family with integers and decimals told apart (for the notes on a change of type)."""
    f = type_family(type_name)
    if f == "exact":
        t = re.sub(r"^(pg_catalog|sys)\.", "", str(type_name or "").lower().strip())
        return "integer" if _INT.match(t) else "decimal"
    return f


_GROUP = {"exact": "number", "float": "number", "date": "datetime", "timestamp": "datetime",
          "timestamptz": "datetime", "time": "time", "text": "text"}


def enum_labels_differ(a: str, b: str) -> bool:
    """Two enums of one name whose labels differ (in their set or their order)."""
    ea, eb = enum_parts(a), enum_parts(b)
    return bool(ea and eb and ea[0].lower() == eb[0].lower() and ea[1] != eb[1])


def not_comparable_text(column: str, a: str, b: str) -> str:
    """How a column (or a result) whose two types cannot hold the same value is named: 'r (int4 / text)'; two enums
    of one name whose labels differ say so, with both lists of labels."""
    if enum_labels_differ(a, b):
        ea, eb = enum_parts(a), enum_parts(b)
        return "%s (the enum type %s has other labels: source %s; target %s)" % (column, ea[0], ea[1], eb[1])
    return "%s (%s / %s)" % (column, a, b)


def comparable(a: str, b: str) -> bool:
    """Can two families hold the same value?"""
    if a == b:
        return True
    ga, gb = _GROUP.get(a, a), _GROUP.get(b, b)
    return ga == gb or {ga, gb} == {"datetime", "text"}


def normalize(v: Any, text_mode: bool = False) -> Any:
    """A canonical value made comparable across families of one group: integers as exact decimals, a date as the
    timestamp at its midnight. With text_mode (a date or time compared with a text) the tags are removed."""
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, int):
        return {"dec": str(v)}
    if isinstance(v, str):
        if v.startswith("D:"):
            v = "TS:" + v[2:] + " 00:00:00"
        elif v.startswith("TSZ:"):
            v = instant(v)
        if text_mode:
            for tag in ("TSZ:", "TS:", "T:"):
                if v.startswith(tag):
                    return v[len(tag):]
        return v
    if isinstance(v, list):
        return [normalize(x, text_mode) for x in v]
    return v


def values_equal(a: Any, b: Any, tol: bool = True) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    fa, fb = _as_float(a), _as_float(b)
    if (isinstance(a, float) or isinstance(b, float)) and fa is not None and fb is not None:
        return math.isclose(fa, fb, rel_tol=REL_TOL, abs_tol=0.0) if tol else fa == fb
    if isinstance(a, dict) and isinstance(b, dict) and "dec" in a and "dec" in b:
        return decimal.Decimal(a["dec"]) == decimal.Decimal(b["dec"])
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(values_equal(x, y, tol) for x, y in zip(a, b))
    return a == b


def _as_float(v: Any) -> float | None:
    if isinstance(v, float):
        return v
    if isinstance(v, int) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, dict) and "dec" in v:
        return float(decimal.Decimal(v["dec"]))
    return None


def rows_equal(r1: list, r2: list, tol: bool = True) -> bool:
    return len(r1) == len(r2) and all(values_equal(x, y, tol) for x, y in zip(r1, r2))


def row_key(row: list) -> str:
    return json.dumps(row, sort_keys=True, default=str, ensure_ascii=False)


def _approx(v: Any) -> Any:
    f = _as_float(v) if not isinstance(v, bool) else None
    if f is not None:
        return float("%.6g" % f) if f else 0.0
    return v


def multiset_diff(rows1: list, rows2: list, tol: bool = True, matched: list | None = None) -> tuple[list, list]:
    """Rows of each side not matched by a row of the other (multisets). Linear in the number of rows: exact keys
    first; leftovers are paired at the float tolerance within buckets of approximate keys. matched, when given,
    receives the pairs of rows matched only at the tolerance."""
    c1 = collections.Counter(row_key(r) for r in rows1)
    c2 = collections.Counter(row_key(r) for r in rows2)
    if c1 == c2:
        return [], []
    left1, left2 = c1 - c2, c2 - c1
    # in the order of their keys, not the order in which an engine returned them: the same rows are matched and shown
    # on every run
    only1 = [json.loads(k) for k, n in sorted(left1.items()) for _ in range(n)]
    only2 = [json.loads(k) for k, n in sorted(left2.items()) for _ in range(n)]
    if not tol or not only1 or not only2:
        return only1, only2
    buckets: dict[str, list] = collections.defaultdict(list)
    for r in only2:
        buckets[row_key([_approx(v) for v in r])].append(r)
    rest1 = []
    for r in only1:
        cand = buckets.get(row_key([_approx(v) for v in r]), [])
        for i, b in enumerate(cand):
            if rows_equal(r, b, True):
                cand.pop(i)
                if matched is not None:
                    matched.append((r, b))
                break
        else:
            rest1.append(r)
    rest2 = [r for lst in buckets.values() for r in lst]
    return rest1, rest2


@dataclass
class Comparison:
    """What `compare_results` found."""
    rows: tuple[int, int]
    columns: tuple[int, int]
    names_equal: bool
    type_changes: list = field(default_factory=list)  # [(column, source type, target type)] values comparable
    not_comparable: list = field(default_factory=list)  # [(column, source type, target type)]
    only_source: list = field(default_factory=list)
    only_target: list = field(default_factory=list)
    differing_columns: list = field(default_factory=list)  # column names whose values differ
    float_pairs: int = 0  # value pairs compared as floating values (a float against a float or an exact number)
    float_loose: list = field(default_factory=list)  # [(a, b)] such pairs that agreed only at REL_TOL

    @property
    def values_equal(self) -> bool:
        return not self.only_source and not self.only_target

    @property
    def shape_equal(self) -> bool:
        return self.rows[0] == self.rows[1] and self.columns[0] == self.columns[1] and self.names_equal and \
            not self.not_comparable


def compare_results(scols: list, srows: list, tcols: list, trows: list) -> Comparison:
    """scols/tcols: [(name, type)]. Values are compared whenever the column counts agree (also when the row counts
    differ: the rows found on one side only are the evidence)."""
    sn = [c[0].lower() for c in scols]
    tn = [c[0].lower() for c in tcols]
    cmp = Comparison(rows=(len(srows), len(trows)), columns=(len(scols), len(tcols)), names_equal=sn == tn)
    if len(scols) != len(tcols):
        return cmp
    modes = []
    for i, (s, t) in enumerate(zip(scols, tcols)):
        fa, fb = type_family(s[1]), type_family(t[1])
        name = s[0] if s[0].lower() == t[0].lower() else "%s/%s" % (s[0], t[0])
        if fa == fb:
            modes.append("same")
            if fine_family(s[1]) != fine_family(t[1]):
                cmp.type_changes.append((name, s[1], t[1]))
        elif comparable(fa, fb):
            cmp.type_changes.append((name, s[1], t[1]))
            modes.append("text" if "text" in (_GROUP.get(fa), _GROUP.get(fb)) else "cross")
        else:
            cmp.not_comparable.append((name, s[1], t[1]))
            modes.append("skip")

    def norm(rows: list) -> list:
        out = []
        for r in rows:
            out.append([None if m == "skip" else normalize(v, m == "text") for v, m in zip(r, modes)])
        return out

    ns, nt = norm(srows), norm(trows)
    loose_rows: list = []
    cmp.only_source, cmp.only_target = multiset_diff(ns, nt, matched=loose_rows)
    fcols = [i for i, (s, t) in enumerate(zip(scols, tcols)) if modes[i] != "skip" and
             "float" in (type_family(s[1]), type_family(t[1]))]
    if fcols:
        left = collections.Counter(row_key(r) for r in cmp.only_source)
        for r in ns:  # the source rows matched by a target row, exactly or at the tolerance
            k = row_key(r)
            if left[k]:
                left[k] -= 1
                continue
            cmp.float_pairs += sum(r[i] is not None for i in fcols)
        for a, b in loose_rows:
            cmp.float_loose += [(a[i], b[i]) for i in fcols if a[i] is not None and b[i] is not None and
                                not values_equal(a[i], b[i], tol=False)]
    if (cmp.only_source or cmp.only_target) and not rows_only(cmp.only_source, cmp.only_target):
        names = [c[0] for c in scols]
        for i, name in enumerate(names):
            a = collections.Counter(row_key([r[i]]) for r in cmp.only_source)
            b = collections.Counter(row_key([r[i]]) for r in cmp.only_target)
            if a != b:
                cmp.differing_columns.append(name)
    return cmp


def rows_only(only_s: list, only_t: list) -> bool:
    """The rows left over differ as whole rows only: one side has no row left over (extra or missing rows), or, with
    two columns or more, no row of one side holds in any column a value (not NULL) that a row of the other side holds
    in that column, so no row of one side can be a row of the other with some values changed. Such a difference names
    no differing column: it is rows on one side only. (With one column, a row left over on each side is read as a
    value that changed.)"""
    if not only_s or not only_t:
        return True
    n = min(len(only_s[0]), len(only_t[0]))
    if n < 2:
        return False
    for i in range(n):
        a = {row_key([r[i]]) for r in only_s if r[i] is not None}
        if any(row_key([r[i]]) in a for r in only_t if r[i] is not None):
            return False
    return True


def pair_rows(only_s: list, only_t: list, differing: list[int], limit: int = 5) -> list[tuple[list, list]]:
    """Pairs of a source row and a target row that agree on every column outside `differing` (evidence)."""
    keep = lambda r: row_key([v for i, v in enumerate(r) if i not in differing])  # noqa: E731
    pool: dict[str, list] = collections.defaultdict(list)
    for r in only_t:
        pool[keep(r)].append(r)
    out = []
    for r in only_s:
        lst = pool.get(keep(r))
        if lst:
            out.append((r, lst.pop()))
            if len(out) >= limit:
                break
    return out
