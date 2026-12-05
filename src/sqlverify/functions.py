"""Scalar functions that change no data, called on both sides with the same arguments.

Which functions (decided from the catalogs and the sources, before any call):
  1. a function of the source exists under the same name (case ignored) with the same number of parameters on the
     target; among overloads, the pair whose parameter kinds (number, text, date, boolean) agree in most positions,
     the first on a tie;
  2. it returns a single value on both sides (no set, record, table, cursor or void; no OUT parameter);
  3. it changes no data and runs no dynamic SQL, read from its source on both sides (`sources.closure`);
  4. the source version is valid (compiles);
  5. it reads no catalog of its engine (`sources.catalog_closure`: Oracle's dictionary views such as USER_CONSTRAINTS
     or V$SESSION, PostgreSQL's pg_catalog and information_schema, SQL Server's sys and INFORMATION_SCHEMA, Db2's
     SYSCAT and SYSIBM): the two engines do not hold their catalogs alike, so such a function is left out as not
     comparable, with the catalog named.

Argument tuples (read on the source, each read in a rolled-back transaction):
  a. call sites: every call of the function in the source's views and in the sources of its functions, procedures,
     packages and triggers whose arguments are columns or literals (at least one column): the site's own SELECT
     with the arguments as its select list, distinct, first MAX_DATA;
  b. otherwise columns matched by name and kind: each parameter's name (without a prefix such as p_) against the
     columns of the tables held identically, exact name first, else a column ending in _<name>; the table matching
     most parameters gives the tuples (its distinct non-NULL combinations, in a fixed pseudo-random order, first
     MAX_DATA); a parameter not in that table takes values of its best other column, or NULL;
  c. a function with no parameter is called once with none.
Values tried per parameter (`param_values`): up to DATA_PER_PARAM distinct values from the data tuples; for a date,
the earliest and latest value of its matched column (else of every date column of the tables held identically); the literals each side's own source compares the parameter with
(`sources.compared_constants`; a number also one below and one above); NULL; then by the parameter's kind:
  number: 1, 0, -1, 0.5, 1000000, 2147483647, 123.4567890123456789012345678, and 999999937 for a name ending in "id";
  text: '', ' ', the parameter's first value followed by three blanks, a string of 300 characters, 'NOWHERE-ID';
  date: 2021-06-15 13:45:30 (a time of day), 2021-06-15 (midnight), 2021-01-31 (a month end), 2024-02-29,
  1850-06-15 (before 1900), 2999-12-31 23:59:59 (far in the future);
  boolean: true, false.
No tuple holding a number of more than MAX_NUMBER_DIGITS (38) significant digits is called: the two engines cannot
both hold it (Oracle would receive it rounded), so the two sides would be called with different values.
Tuples (`build_tuples`): the data tuples, then every combination of the values tried when there are at most GRID_MAX,
else each parameter at each of its values with the others from a base tuple (the first data tuple, then the next
while fewer than MIN_CALLS tuples are made; without data each parameter's first value), and the tuples in which
every parameter takes the j-th value of its kind (all NULL, all empty strings, ...). At most MAX_CALLS tuples. While
fewer than MIN_CALLS tuples are made, each parameter in turn takes further values of its kind (MORE).

Calls: one statement per call and side, inside a transaction rolled back right after the fetch, with a time limit;
every tuple is called twice, the second time after the first pass over all the function's tuples (a side whose first
call reached the time limit is not called again). A tuple whose two calls give different results on one side makes
the function UNDEFINED ON THIS DATA (the clock, a random value).
Per call: same, differs (values differ; NULL against a value differs), not comparable (types that cannot hold the
same value), error on one side, error on both, limit.
Verdict per function: UNDEFINED ON THIS DATA, else DIFFERENT (a call differs), else SHAPE (only not comparable),
else ERROR ON ONE SIDE (a call fails on one side only), else NO DIFFERENCE IN n CALLS (n calls returned the same
value on both sides or raised an error on both, at least one returned a value), else CANNOT TELL. Every call made is
listed in the record ("calls"), whatever the verdict.
"""
from __future__ import annotations

import collections
import decimal
import itertools
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from .compare import comparable, normalize, type_family, values_equal
from .engines.base import Catalog, Engine, Function, Result, log
from .kinds import kind
from .match import match_key, pair
from .sources import call_site_selects, catalog_closure, closure, compared_constants, stem_names
from .values import dec, plain_text
from .verdicts import CANNOT, DIFFERENT, ERROR1, NO_DIFFERENCE, SHAPE, UNDEFINED, text

MAX_DATA = 50  # tuples from the data
DATA_PER_PARAM = 3  # distinct values from the data per parameter, in the values tried
MIN_CALLS = 40  # tuples a function gets where its parameters allow
GRID_MAX = 200  # every combination of the values tried, when there are at most this many
MAX_CALLS = 240  # tuples a function gets at most
TRAILING = object()  # the parameter's first value followed by three blanks
EDGE_NUMBER = [("one", {"dec": "1"}), ("zero", {"dec": "0"}), ("a negative", {"dec": "-1"}),
               ("a fraction", {"dec": "0.5"}), ("a large value", {"dec": "1000000"}),
               ("a very large value", {"dec": "2147483647"}),
               ("many decimals", {"dec": "123.4567890123456789012345678"})]
EDGE_TEXT = [("an empty string", ""), ("a single blank", " "), ("trailing blanks", TRAILING),
             ("a long string", "abcdefghij" * 30), ("a value that exists nowhere", "NOWHERE-ID")]
EDGE_DATE = [("a time of day", "TS:2021-06-15 13:45:30"), ("midnight", "TS:2021-06-15 00:00:00"),
             ("a month end", "TS:2021-01-31 00:00:00"), ("29 February", "TS:2024-02-29 00:00:00"),
             ("before 1900", "TS:1850-06-15 00:00:00"), ("far in the future", "TS:2999-12-31 23:59:59")]
# further values of each kind, used only while a function has fewer than MIN_CALLS tuples
MORE = {"number": [{"dec": x} for x in ("2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "24", "28",
                                        "29", "30", "31", "59", "60", "99", "100", "365", "366", "1000", "-2", "-0.5",
                                        "0.001", "0.25", "1.5", "99.99", "-1000000", "9999999999")],
        "text": ["Y", "N", "A", "a", "abc", "ABC", "0", "1", "-1", "%", "_", "'", "Y ", " Y", "yes", "no", "true",
                 "false", "NULL", "2021-06-15", "D", "M", "W", "DD", "MM", "YYYY", "CO", "AR", "AP", "\u00c4\u20ac",
                 "b", "B", "z", "Z", "X", "00", "01", "10", "2", "99", "1.5", "-", ".", "a b", "A-1", "N "],
        "date": ["TS:%s" % x for x in ("2000-01-01 00:00:00", "1900-01-01 00:00:00", "1970-01-01 00:00:00",
                                       "1999-12-31 23:59:59", "2000-02-29 00:00:00", "2100-02-28 00:00:00",
                                       "2021-03-28 02:30:00", "2021-10-31 01:30:00", "2021-12-31 23:59:59",
                                       "2021-02-28 00:00:00", "2020-12-31 00:00:00", "1582-10-10 00:00:00",
                                       "1000-01-01 00:00:00", "0001-01-01 00:00:00", "2038-01-19 03:14:08",
                                       "2021-06-15 23:59:59", "2021-06-15 12:00:00", "2021-07-01 00:00:00",
                                       "2021-04-30 00:00:00", "2021-09-30 00:00:00", "2022-01-01 00:00:00")] +
                ["TS:2021-%02d-%s" % (m, d) for m in range(1, 13) for d in ("01 00:00:00", "15 08:30:00")]}
NOWHERE_NUM = {"dec": "999999937"}
MAX_NUMBER_DIGITS = 38  # significant digits of a number that both engines hold (Oracle NUMBER keeps 38 for certain)
NUMBER_TOO_LONG = "a number of more than %d significant digits, which the two engines cannot both hold" % \
    MAX_NUMBER_DIGITS
TYPICAL_NUMBER, TYPICAL_TEXT, TYPICAL_DATE = {"dec": "1"}, "Y", "TS:2021-06-15 13:45:30"
ORA_SCALAR = ("NUMBER", "INTEGER", "FLOAT", "BINARY_INTEGER", "PLS_INTEGER", "BINARY_DOUBLE", "BINARY_FLOAT", "DATE",
              "VARCHAR2", "VARCHAR", "CHAR", "NCHAR", "NVARCHAR2", "CLOB", "NCLOB", "BOOLEAN", "PL/SQL BOOLEAN",
              "TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "TIMESTAMP WITH LOCAL TIME ZONE", "RAW", "LONG")
PG_NOT_SINGLE = ("record", "void", "trigger", "refcursor", "event_trigger", "cstring", "internal")


def significant_digits(d: decimal.Decimal) -> int:
    """The significant digits of a finite number (0 for zero): 1.000000000000000000000000000000000000001 has 40,
    9999999999999999999999999999999999999900 has 38."""
    if not d.is_finite() or d == 0:
        return 0
    return len(d.normalize(decimal.Context(prec=1000)).as_tuple().digits)


def _number_of(v: Any) -> decimal.Decimal | None:
    if isinstance(v, dict) and "dec" in v:
        try:
            return decimal.Decimal(v["dec"])
        except (decimal.InvalidOperation, TypeError):
            return None
    if isinstance(v, decimal.Decimal):
        return v
    if isinstance(v, int) and not isinstance(v, bool):
        return decimal.Decimal(v)
    return None


def both_hold(values: list) -> bool:
    """False when an argument is a number of more than MAX_NUMBER_DIGITS significant digits: Oracle would receive it
    rounded and PostgreSQL exact, so the two engines would be called with two different values."""
    for v in values:
        d = _number_of(v)
        if d is not None and significant_digits(d) > MAX_NUMBER_DIGITS:
            return False
    return True


@dataclass
class FnPair:
    name: str
    src: Function
    tgt: Function
    notes: list = field(default_factory=list)


def _single_value(fn: Function, engine: str) -> str:
    """'' when the function returns one value through IN parameters only, else why not."""
    if any(p.mode not in ("IN", "i") for p in fn.params) or any(m not in ("i",) for m in getattr(fn, "modes", [])):
        return "has OUT parameters"
    if engine == "oracle" and fn.returns.upper() not in ORA_SCALAR:
        return "returns %s" % (fn.returns or "nothing")
    if engine == "postgres" and (fn.returns_set or fn.returns in PG_NOT_SINGLE or fn.returns.startswith("TABLE")):
        return "returns %s%s" % ("SETOF " if fn.returns_set else "", fn.returns)
    if engine == "mssql" and fn.returns.lower() == "table":
        return "returns a table"
    return ""


def select(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog) -> tuple[list[FnPair], dict[str, str], dict]:
    """(eligible pairs, left out with the reason, counts)."""
    sfun: dict[tuple, list[Function]] = collections.defaultdict(list)
    tfun: dict[tuple, list[Function]] = collections.defaultdict(list)
    for f in scat.functions:
        if f.kind == "function":
            sfun[f.key].append(f)
    for f in tcat.functions:
        if f.kind == "function":
            tfun[f.key].append(f)
    p = pair(list(sfun), list(tfun), scat.schemas, tcat.schemas)
    scl, tcl = closure(scat.units, src.engine), closure(tcat.units, tgt.engine)
    scat_cat, tcat_cat = catalog_closure(scat.units, src.engine), catalog_closure(tcat.units, tgt.engine)
    eligible, left_out = [], {}
    for m in p.source_only:
        left_out[m] = "not on the target"
    for m in p.ambiguous:
        left_out[m] = "the name occurs in more than one schema"
    for m, (sk, tk) in sorted(p.pairs.items()):
        sl, tl = sfun[sk], tfun[tk]
        if not any(f.valid for f in sl):
            left_out[m] = "not valid on the source (does not compile there)"
            continue
        cands = []
        for i, a in enumerate(f for f in sl if f.valid):
            for j, b in enumerate(tl):
                if len(a.params) != len(b.params):
                    continue
                agree = sum(kind(x.type, src.engine) == kind(y.type, tgt.engine) for x, y in zip(a.params, b.params))
                cands.append((-agree, i, j, a, b))
        if not cands:
            left_out[m] = "number of parameters differs (source %s, target %s)" % (
                sorted({len(f.params) for f in sl}), sorted({len(f.params) for f in tl}))
            continue
        cands.sort(key=lambda x: x[:3])
        _, _, _, a, b = cands[0]
        fp = FnPair(m, a, b)
        if len(cands) > 1:
            fp.notes.append("overloads: %d pairs with this name and number of parameters" % len(cands))
        why = [x for x in ("source " + _single_value(a, src.engine) if _single_value(a, src.engine) else "",
                           "target " + _single_value(b, tgt.engine) if _single_value(b, tgt.engine) else "") if x]
        if why:
            left_out[m] = "does not return a single value: " + "; ".join(why)
            continue
        rs, rt = scl.get(a.name.lower(), []), tcl.get(b.name.lower(), [])
        if rs or rt:
            dyn_only = all("dynamic SQL" in x for x in rs + rt) and not any(
                re.search(r"INSERT|UPDATE|DELETE|MERGE|TRUNCATE|sequence|COMMIT|ROLLBACK|autonomous|DDL", x)
                for x in rs + rt)
            parts = (["source: " + "; ".join(rs)] if rs else []) + (["target: " + "; ".join(rt)] if rt else [])
            left_out[m] = ("dynamic SQL: " if dyn_only else "changes data: ") + "; ".join(parts)
            continue
        cs, ct = scat_cat.get(a.name.lower(), []), tcat_cat.get(b.name.lower(), [])
        if cs or ct:
            parts = (["source: " + ", ".join(cs)] if cs else []) + (["target: " + ", ".join(ct)] if ct else [])
            left_out[m] = "not comparable: reads the engine's own catalog, which the two engines do not hold " \
                          "alike: " + "; ".join(parts)
            continue
        eligible.append(fp)
    counts = {"source_functions": len(sfun), "target_functions": len(tfun), "on_both": len(p.pairs),
              "eligible": len(eligible), "target_only": len(p.target_only)}
    return eligible, left_out, counts


# ---------------------------------------------------------------- tuples

class Reader:
    def __init__(self, eng: Engine):
        self.eng = eng

    def rows(self, sql: str) -> tuple[list, str]:
        r = self.eng.run_rolled_back(sql, 60)
        return (r.rows, "") if r.ok else ([], (r.limit or r.error)[:200])


def _distinct_first(eng: Engine, inner: str, n: int, hashed: list[str] | None = None) -> str:
    """SELECT DISTINCT * FROM (inner), ordered (by a hash of the columns first, when given), first n rows."""
    pos = ", ".join(str(i + 1) for i in range(n))
    if eng.engine == "oracle":
        order = ("ORA_HASH(%s), " % " || '|' || ".join(hashed)) if hashed else ""
        nulls = ", ".join("%d NULLS LAST" % (i + 1) for i in range(n)) if not hashed else pos
        return "SELECT DISTINCT * FROM (%s) ORDER BY %s%s FETCH FIRST %d ROWS ONLY" % (inner, order, nulls, MAX_DATA)
    if eng.engine == "mssql":
        order = ("CHECKSUM(%s), " % ", ".join(hashed)) if hashed else ""
        return "SELECT DISTINCT TOP %d * FROM (%s) q ORDER BY %s%s" % (MAX_DATA, inner, order, pos)
    order = ("md5(concat_ws('|', %s)), " % ", ".join("(%s)::text" % h for h in hashed)) if hashed else ""
    nulls = ", ".join("%d NULLS LAST" % (i + 1) for i in range(n)) if not hashed else pos
    if hashed:
        return "SELECT * FROM (SELECT DISTINCT * FROM (%s) q) q2 ORDER BY %s%s LIMIT %d" % (inner, order, pos,
                                                                                         MAX_DATA)
    return "SELECT DISTINCT * FROM (%s) q ORDER BY %s LIMIT %d" % (inner, nulls, MAX_DATA)


def _date_kind(col_type: str, engine: str) -> bool:
    if engine == "oracle":
        return col_type.upper() == "DATE"
    return kind(col_type, engine) == "date"


def _canon_const(lit: tuple[str, str], k: str) -> list:
    """A literal a source compares a parameter with, as values of the parameter's kind (numbers also one below and
    one above)."""
    typ, txt = lit
    if k == "number":
        try:
            d = decimal.Decimal(txt.strip())
        except decimal.InvalidOperation:
            return []
        if not d.is_finite():
            return []
        return [dec(d), dec(d - 1), dec(d + 1)]
    if k == "text":
        return [txt]
    if k == "date":
        m = re.fullmatch(r"(\d{4}-\d\d-\d\d)(?:[ T](\d\d:\d\d:\d\d))?", txt.strip())
        return ["TS:%s %s" % (m.group(1), m.group(2) or "00:00:00")] if m else []
    return []


def param_values(params: list, k_of: list[str], data: list[list], consts: list[list], extra_dates: dict) -> list[list]:
    """Per parameter, the values tried, in order, each (value, label): values from the data (at most DATA_PER_PARAM
    distinct ones), for a date the earliest and the latest of its column (else of every date column), the constants the sources compare it with,
    then NULL and the values of its kind (EDGES)."""
    out = []
    for i, pr in enumerate(params):
        k = k_of[i]
        vals: list[tuple] = []
        seen: set = set()

        def add(v: Any, label: str) -> None:
            key = json.dumps(v, sort_keys=True)
            if key not in seen:
                seen.add(key)
                vals.append((v, label))
        n = 0
        for t in data:
            if i < len(t) and t[i] is not None and n < DATA_PER_PARAM:
                before = len(vals)
                add(t[i], "from the data")
                n += len(vals) - before
        for v in extra_dates.get(i, []):
            if v is not None:
                add(v, "earliest or latest date of the data")
        for lit in consts[i] if i < len(consts) else []:
            for v in _canon_const(lit, k):
                add(v, "a constant its source compares it with")
        add(None, "NULL")
        first = next((v for v, _ in vals if v is not None), None)
        if k == "number":
            for label, v in EDGE_NUMBER:
                add(v, label)
            if pr.name.lower().endswith("id"):
                add(NOWHERE_NUM, "a value that exists nowhere")
        elif k == "text":
            base = plain_text(first) if first is not None else TYPICAL_TEXT
            for label, v in EDGE_TEXT:
                add(base + "   " if v is TRAILING else v, label)
        elif k == "date":
            for label, v in EDGE_DATE:
                add(v, label)
        elif k == "boolean":
            add(True, "true")
            add(False, "false")
        out.append(vals)
    return out


FROM_SOURCES = ("from the data", "earliest or latest date of the data",
                "a constant its source compares it with")


def _typical(k: str) -> Any:
    return {"number": TYPICAL_NUMBER, "text": TYPICAL_TEXT, "date": TYPICAL_DATE, "boolean": True}.get(k)


def build_tuples(src: Engine, scat: Catalog, identical: set, fp: FnPair, cache: dict) -> dict[str, Any]:
    """The argument tuples of one function: {"tuples": [...], "data_from": ..., "notes": [...]}.

    1. Tuples from the data (call sites, else columns matched by name), at most MAX_DATA.
    2. The values tried per parameter (`param_values`): values from the data, the constants each side's source
       compares the parameter with, NULL, and the values of its kind.
    3. When the product of the numbers of values is at most GRID_MAX, every combination ("grid"). Otherwise each
       parameter takes each of its values in turn while the others keep a base tuple's values ("edge"): the first
       data tuple (without data, each parameter's first value), then the next ones while fewer than MIN_CALLS
       tuples are made; and the tuples where every parameter takes the j-th value of its kind ("aligned": all NULL,
       all empty strings and zeros, ...).
    At most MAX_CALLS tuples in all."""
    rd = Reader(src)
    fn = fp.src
    params = fn.params
    eng = src.engine
    notes: list[str] = []
    if "texts" not in cache:
        cache["texts"] = [("view " + v.name.lower(), v.text) for _, v in sorted(scat.views.items())] + \
            [("source %s#%s" % (n, t), s) for n, t, s in sorted(scat.sources, key=lambda x: (x[0], x[1]))]
        cache["cols"] = {k: [(c.name, c.type) for c in t.columns] for k, t in scat.tables.items() if k in identical}
        cache["rowcount"] = {}
    texts, cols, rowcount = cache["texts"], cache["cols"], cache["rowcount"]
    data: list[list] = []
    matched: dict[int, tuple] = {}
    origin, data_from = "data", ""
    if not params:
        return {"tuples": [{"tid": "d0", "origin": "no parameters", "values": []}], "data_from": "no parameters",
                "notes": notes}
    for where, inner in call_site_selects(fn.name, len(params), texts, src.dialect):
        rows, err = rd.rows(_distinct_first(src, inner, len(params)))
        for r in rows:
            if r not in data and len(data) < MAX_DATA:
                data.append(r)
    if data:
        data_from = "call sites"
    else:
        data, matched, data_from = _name_match(src, rd, scat, params, cols, rowcount, notes)
        if not data:
            data_from = "no match"
            notes.append("no parameter matched a column: each parameter starts from its first value")
    k_of = [kind(p.type, eng) for p in params]
    extra_dates: dict[int, list] = {}
    for i, k in enumerate(k_of):
        if k != "date":
            continue
        if i in matched:
            t, c = matched[i]
            tab = scat.tables[t]
            rr, _ = rd.rows("SELECT MIN(%s), MAX(%s) FROM %s" % (src.quote(c), src.quote(c),
                                                                src.qname(tab.schema, tab.name)))
            if rr and rr[0][0] is not None:
                extra_dates[i] = list(rr[0])
        if i not in extra_dates:
            if "date_minmax" not in cache:
                cache["date_minmax"] = _all_dates_minmax(src, rd, scat, cols)
            extra_dates[i] = list(cache["date_minmax"])
    consts = [[] for _ in params]
    for side_fn in (fp.src, fp.tgt):
        for i, lits in enumerate(compared_constants(side_fn.source, [p.name for p in side_fn.params])):
            if i < len(consts):
                consts[i] += [x for x in lits if x not in consts[i]]
    nconst = sum(len(c) for c in consts)
    if nconst:
        notes.append("constants read from the two sources: %d" % nconst)
    pv = param_values(params, k_of, data, consts, extra_dates)
    too_long = [0]  # tuples not called: a number that the two engines cannot both hold
    tuples = []
    for i, v in enumerate(data):
        if both_hold(list(v)):
            tuples.append({"tid": "d%d" % i, "origin": origin, "values": list(v)})
        else:
            too_long[0] += 1
    seen = {json.dumps(t["values"], sort_keys=True) for t in tuples}
    made: list[dict] = []

    def add(vals: list, org: str, note: str) -> None:
        key = json.dumps(vals, sort_keys=True)
        if key in seen or len(tuples) + len(made) >= MAX_CALLS:
            return
        if not both_hold(vals):
            seen.add(key)
            too_long[0] += 1
            return
        seen.add(key)
        made.append({"tid": "e%d" % len(made), "origin": org, "values": vals, "note": note})
    names = [p.name for p in params]
    size = 1
    for vals in pv:
        size *= max(1, len(vals))
    if size <= GRID_MAX:
        for combo in itertools.product(*pv):
            add([v for v, _ in combo], "grid", "; ".join("%s = %s (%s)" % (n, _show(v), lab)
                                                         for n, (v, lab) in zip(names, combo)))
    else:
        bases = [list(t) for t in data] or [[next((v for v, lab in vals if lab in FROM_SOURCES), _typical(k_of[i]))
                                             for i, vals in enumerate(pv)]]
        kinds_vals = [[(v, lab) for v, lab in vals if lab not in FROM_SOURCES] for vals in pv]
        for j in range(max(len(x) for x in kinds_vals)):
            t_, labs = [], []
            for i, kv in enumerate(kinds_vals):
                v, lab = kv[j] if j < len(kv) else (bases[0][i], "as the base tuple")
                t_.append(v)
                labs.append(lab)
            add(t_, "aligned", "every parameter: " + "; ".join("%s %s" % (n, lab) for n, lab in zip(names, labs)))
        # one parameter at a time, NULL and the values of its kind before those from the data and the sources, in
        # turns across the parameters (so that the limit MAX_CALLS cannot leave a later parameter without them)
        order = [kinds_vals[i] + [(v, lab) for v, lab in vals if lab in FROM_SOURCES] for i, vals in enumerate(pv)]
        for b, base in enumerate(bases):
            if b > 0 and len(tuples) + len(made) >= MIN_CALLS:
                break
            for r in range(max(len(o) for o in order)):
                for i, vals in enumerate(order):
                    if r >= len(vals):
                        continue
                    v, lab = vals[r]
                    t_ = list(base)
                    t_[i] = v
                    add(t_, "edge", "%s = %s (%s)%s" % (names[i], _show(v), lab, "" if b == 0 else
                                                       "; others from data tuple %d" % b))
    if len(tuples) + len(made) < MIN_CALLS:
        # fewer than MIN_CALLS: each parameter in turn takes further values of its kind (MORE), the others those of
        # the first data tuple (without data, each parameter's first value)
        base = list(data[0]) if data else [next((v for v, lab in vals if lab in FROM_SOURCES), _typical(k_of[i]))
                                           for i, vals in enumerate(pv)]
        more = [MORE.get(k, []) for k in k_of]
        for r in range(max(len(m) for m in more)):
            for i, m in enumerate(more):
                if r < len(m) and len(tuples) + len(made) < MIN_CALLS:
                    t_ = list(base)
                    t_[i] = m[r]
                    add(t_, "edge", "%s = %s (a further value of its kind)" % (names[i], _show(m[r])))
    if too_long[0]:
        notes.append("%d tuples not called: %s" % (too_long[0], NUMBER_TOO_LONG))
    return {"tuples": tuples + made, "data_from": data_from, "notes": notes}


def _show(v: Any) -> str:
    if v is None:
        return "NULL"
    s = json.dumps(v, ensure_ascii=False)
    return s if len(s) <= 40 else s[:37] + "..."


def _name_match(src: Engine, rd: Reader, scat: Catalog, params: list, cols: dict, rowcount: dict,
                notes: list) -> tuple:
    eng = src.engine
    cand = []
    for p in params:
        k = kind(p.type, eng)
        names = stem_names(p.name)
        exact, suffix = [], []
        for t, cl in cols.items():
            for c, ty in cl:
                ck = kind(ty, eng)
                if ck != k:
                    continue
                cl_ = c.lower()
                if cl_ in names:
                    exact.append((t, c))
                elif any(cl_.endswith("_" + nm) for nm in names):
                    suffix.append((t, c))
        cand.append(exact or suffix)
    tabs = {t for cs in cand for t, _ in cs}
    for t in sorted(tabs):
        if t not in rowcount:
            rr, _ = rd.rows("SELECT COUNT(*) FROM %s" % src.qname(scat.tables[t].schema, scat.tables[t].name))
            v = rr[0][0] if rr else 0
            rowcount[t] = int(v["dec"]) if isinstance(v, dict) else int(v or 0)
    score: collections.Counter = collections.Counter()
    for cs in cand:
        for t in {t for t, _ in cs}:
            score[t] += 1
    for t in sorted(score, key=lambda t: (-score[t], -rowcount.get(t, 0), t)):
        if rowcount.get(t, 0) == 0:
            continue
        incols = {i: [c for tt, c in cs if tt == t][0] for i, cs in enumerate(cand) if any(tt == t for tt, _ in cs)}
        cl = [incols[i] for i in sorted(incols)]
        qc = [src.quote(c) for c in cl]
        inner = "SELECT DISTINCT %s FROM %s WHERE %s" % (", ".join(qc), src.qname(scat.tables[t].schema, scat.tables[t].name),
                                                         " AND ".join("%s IS NOT NULL" % c for c in qc))
        rows, _ = rd.rows(_distinct_first(src, inner, len(cl), qc))
        if not rows:
            continue
        others: dict[int, list] = {}
        for i, cs in enumerate(cand):
            if i in incols:
                continue
            for t2, c in sorted(cs, key=lambda x: (-rowcount.get(x[0], 0), x[0], x[1])):
                if rowcount.get(t2, 0) == 0:
                    continue
                q = src.quote(c)
                vr, _ = rd.rows(_distinct_first(src, "SELECT DISTINCT %s FROM %s WHERE %s IS NOT NULL" % (
                    q, src.qname(scat.tables[t2].schema, scat.tables[t2].name), q), 1, [q]))
                if vr:
                    others[i] = [x[0] for x in vr]
                    notes.append("parameter %s from %s.%s" % (params[i].name, t2[1], c.lower()))
                    break
            else:
                notes.append("parameter %s matched no column holding a value: NULL" % params[i].name)
        notes.insert(0, "name match: %s(%s)" % (t[1], ", ".join(c.lower() for c in cl)))
        data = []
        for j, r in enumerate(rows):
            tup, it = [], iter(r)
            for i in range(len(params)):
                if i in incols:
                    tup.append(next(it))
                elif others.get(i):
                    tup.append(others[i][j % len(others[i])])
                else:
                    tup.append(None)
            if tup not in data:
                data.append(tup)
        return data, {i: (t, c) for i, c in incols.items()}, "name match"
    return [], {}, ""


def _all_dates_minmax(src: Engine, rd: Reader, scat: Catalog, cols: dict) -> list:
    lo, hi = None, None
    for t, cl in cols.items():
        dc = [c for c, ty in cl if _date_kind(ty, src.engine)]
        if not dc:
            continue
        tab = scat.tables[t]
        rows, _ = rd.rows("SELECT %s FROM %s" % (", ".join("MIN(%s), MAX(%s)" % (src.quote(c), src.quote(c))
                                                          for c in dc), src.qname(tab.schema, tab.name)))
        if not rows:
            continue
        for v in rows[0]:
            if v is None:
                continue
            nv = normalize(v)
            lo = v if lo is None or nv < normalize(lo) else lo
            hi = v if hi is None or nv > normalize(hi) else hi
    return [lo, hi]


# ---------------------------------------------------------------- calls

def _outcome(r: Result) -> dict[str, Any]:
    if r.limit:
        return {"kind": "limit", "limit": r.limit[:300]}
    if r.error:
        return {"kind": "error", "error": r.error[:300]}
    if len(r.rows) != 1 or len(r.rows[0]) != 1:
        return {"kind": "error", "error": "not one value: %d rows" % len(r.rows)}
    return {"kind": "value", "value": r.rows[0][0], "type": r.columns[0][1]}


def same_value(a: dict, b: dict) -> str:
    va, vb = a["value"], b["value"]
    if va is None or vb is None:
        return "same" if va is None and vb is None else "differs"
    fa, fb = type_family(a["type"]), type_family(b["type"])
    if fa != fb and not comparable(fa, fb):
        return "not_comparable"
    text_mode = "text" in (fa, fb) and fa != fb
    return "same" if values_equal(normalize(va, text_mode), normalize(vb, text_mode)) else "differs"


def _stable(o1: dict, o2: dict) -> bool:
    if o1["kind"] != o2["kind"]:
        return o1["kind"] == "limit" or o2["kind"] == "limit"
    if o1["kind"] != "value":
        return True
    return same_value(o1, o2) == "same"


def run_calls(src: Engine, tgt: Engine, fp: FnPair, tuples: list[dict], timeout_s: int) -> tuple[list, list, int]:
    """Make the calls of the given tuples: each on both sides, every tuple a second time after the first pass (a side
    whose first call reached the time limit is not called again); each call in a transaction rolled back right after
    the fetch. A tuple holding a number of more than MAX_NUMBER_DIGITS significant digits is not called (the tuples
    and the proposals are checked before; this is the last guard). Returns (calls with their outcomes, unstable
    calls, statements made)."""
    calls = []
    for tp in tuples:
        if not both_hold(tp["values"]):
            log.warning("function %s: tuple %s not called: %s", fp.name, tp["tid"], NUMBER_TOO_LONG)
            continue
        c = {"tid": tp["tid"], "origin": tp["origin"], "values": tp["values"], "note": tp.get("note", ""),
             "source_sql": src.call_sql(fp.src, tp["values"]), "target_sql": tgt.call_sql(fp.tgt, tp["values"])}
        for extra in ("from", "reasoning", "round"):
            if extra in tp:
                c[extra] = tp[extra]
        calls.append(c)
    made = 0
    for c in calls:
        c["source"] = _outcome(src.run_rolled_back(c["source_sql"], timeout_s))
        c["target"] = _outcome(tgt.run_rolled_back(c["target_sql"], timeout_s))
        made += 2
    unstable = []
    for c in calls:
        for side, eng in (("source", src), ("target", tgt)):
            o1 = c[side]
            if o1["kind"] == "limit":
                continue  # a limit is never a result of the function: not called again
            o2 = _outcome(eng.run_rolled_back(c["%s_sql" % side], timeout_s))
            made += 1
            if not _stable(o1, o2):
                unstable.append({"tid": c["tid"], "side": side, "first": o1, "second": o2,
                                 "sql": c["%s_sql" % side]})
    for c in calls:
        s, t = c["source"], c["target"]
        if s["kind"] == "limit" or t["kind"] == "limit":
            c["outcome"] = "limit"
        elif s["kind"] == "value" and t["kind"] == "value":
            c["outcome"] = same_value(s, t)
        elif s["kind"] == "value":
            c["outcome"] = "error_target"
        elif t["kind"] == "value":
            c["outcome"] = "error_source"
        else:
            c["outcome"] = "error_both"
    return calls, unstable, made


def check_function(src: Engine, tgt: Engine, fp: FnPair, tuples: dict, timeout_s: int,
                   keep: dict | None = None) -> dict[str, Any]:
    """Call the function with every tuple and judge it. keep (the model mode) receives the calls as made and the
    unstable calls, so that further calls can be judged with them."""
    t0 = time.time()
    calls, unstable, made = run_calls(src, tgt, fp, tuples["tuples"], timeout_s)
    if keep is not None:
        keep["calls"], keep["unstable"] = calls, unstable
    rec: dict[str, Any] = {
        "kind": "function", "source": "%s.%s" % (fp.src.schema, fp.src.name),
        "target": "%s.%s" % (fp.tgt.schema, fp.tgt.name),
        "params": [[p.name, p.type, q.cast_type or q.type] for p, q in zip(fp.src.params, fp.tgt.params)],
        "returns": [fp.src.returns, fp.tgt.returns], "data_from": tuples["data_from"],
        "notes": fp.notes + tuples["notes"], "tuples": {}, "calls_made": made, "outcomes": {}, "ways": []}
    return judge(rec, fp, calls, unstable, t0)


def judge(rec: dict, fp: FnPair, calls: list, unstable: list, t0: float) -> dict[str, Any]:
    """The verdict of a function from all its calls (the rule in the module text). Sets the record's counts, calls,
    ways, evidence, verdict and reason."""
    for k in ("n", "unstable_calls"):
        rec.pop(k, None)
    counts = collections.Counter(c["outcome"] for c in calls)
    origins = collections.Counter(c["origin"] for c in calls)
    rec["tuples"] = dict(origins)
    rec["outcomes"] = dict(counts)
    rec["ways"] = []
    rec["calls"] = [dict(_show_call(c), outcome=c["outcome"]) for c in calls]
    from_data = ("data", "no parameters")
    differ = [c for c in calls if c["outcome"] == "differs"]
    one_sided = [c for c in calls if c["outcome"] in ("error_source", "error_target")]
    if one_sided:
        rec["ways"].append({"way": "error on one side", "calls": len(one_sided)})
    proposed = [c for c in differ if c["origin"] == "proposed"]  # the model mode's calls (none without it)
    if differ:
        rec["ways"].append({"way": "changed value", "calls": len(differ),
                            "from_the_data": sum(c["origin"] in from_data for c in differ),
                            "edge_values": sum(c["origin"] not in from_data + ("proposed",) for c in differ)})
        if proposed:
            rec["ways"][-1]["proposed"] = len(proposed)
    rec["evidence"] = {"differing_calls": [_show_call(c) for c in differ[:5]],
                       "one_sided_errors": [_show_call(c) for c in one_sided[:3]]}
    if unstable:
        rec["unstable_calls"] = unstable[:3]
        u = unstable[0]
        return _final(rec, UNDEFINED, "the %s gave another result for the same call (%s) when called again" % (
            u["side"], u["tid"]), t0)
    if differ:
        why = "%d of %d calls differ (%d with arguments from the data, %d with values the verifier chose" % (
            len(differ), len(calls), sum(c["origin"] in from_data for c in differ),
            sum(c["origin"] not in from_data + ("proposed",) for c in differ))
        if proposed:
            why += ", %d proposed (%s)" % (len(proposed), proposed[0].get("from", "proposer"))
        return _final(rec, DIFFERENT, why + ")", t0)
    if counts.get("not_comparable"):
        return _final(rec, SHAPE, "the two results are of types that cannot hold the same value (%s / %s)" % (
            fp.src.returns, fp.tgt.returns), t0)
    if one_sided:
        c = one_sided[0]
        side = "source" if c["outcome"] == "error_source" else "target"
        return _final(rec, ERROR1, "%d calls fail on one side only; e.g. the %s: %s" % (
            len(one_sided), side, c[side]["error"][:200]), t0)
    if counts.get("same"):
        rec["n"] = counts["same"] + counts.get("error_both", 0)
        why = "%d calls: %d returned the same value on both sides, %d raised an error on both sides" % (
            rec["n"], counts["same"], counts.get("error_both", 0))
        if counts.get("limit"):
            why += "; %d more reached the time limit and are not counted" % counts["limit"]
        return _final(rec, NO_DIFFERENCE, why, t0)
    why = "every call failed on both sides" if counts.get("error_both") else "a limit was reached on every call"
    return _final(rec, CANNOT, why, t0)


def _show_call(c: dict) -> dict:
    out = {"tid": c["tid"], "origin": c["origin"], "values": c["values"], "source_sql": c["source_sql"],
           "target_sql": c["target_sql"]}
    for side in ("source", "target"):
        o = c[side]
        out[side] = o.get("value") if o["kind"] == "value" else {"error": o.get("error") or o.get("limit")}
    if c.get("note"):
        out["note"] = c["note"]
    for extra in ("from", "round", "reasoning"):  # set only by the model mode
        if extra in c:
            out[extra] = c[extra]
    return out


def _final(rec: dict, verdict: str, reason: str, t0: float) -> dict:
    rec["verdict"] = verdict
    rec["verdict_text"] = text(verdict, rec.get("n", 0))
    rec["reason"] = reason
    rec["seconds"] = round(time.time() - t0, 2)
    return rec


def by_match(scat: Catalog, tcat: Catalog) -> bool:
    return len(scat.schemas) > 1 and len(tcat.schemas) > 1


__all__ = ["FnPair", "build_tuples", "check_function", "match_key", "select"]
