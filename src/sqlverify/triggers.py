"""Triggers compared by their effects (phase 3), only with the door (`--compare-effects`, both
sides stated to be copies).

The unit compared is a TABLE AND AN EVENT (insert, update, delete), never a trigger by its name: what one engine does
with one trigger for several events the other may do with several triggers, or with one, at other timing points. For
each table held identically on both sides (Same rows first) that has a trigger on either side, and each event that a
trigger on either side fires on, the tool runs the same statements on both sides, each in its own rolled-back
transaction (`capture.Capturer.run_statement`, guarded as a routine's call is), and compares what they changed: the
row the statement touched and every row the triggers (and what they call, and the triggers of the tables they write,
and foreign keys with an action) wrote, in every table the texts can write; and the errors. One record per table and
event, named `TABLE:EVENT` in lower case (`orders:update`), kind `trigger`.

Pairing (`pair_triggers`), reported, never used to choose what runs: the triggers of each side that fire on the event
are paired by timing (BEFORE, AFTER, INSTEAD OF, or COMPOUND for an Oracle compound trigger), level (ROW,
STATEMENT) and, for UPDATE, the columns of UPDATE OF; what is left, one on each side, is paired with a note that its
timing or level differs; anything else is listed as on one side only. A table whose trigger is on one side only is
compared all the same, and the record says so.

Never run (the same rule and the same reading as for routines, `effects.Reacher` and `writes.forbidden`): the
statements of an event whose triggers, or anything they reach, can end or leave the transaction (COMMIT, ROLLBACK,
an autonomous transaction), run DDL or dynamic SQL, or act outside the database; and the statements of an event that
writes a name the catalog cannot place (the rows it changes could not be read). The other events of the table, whose
triggers reach no such thing, still run. Left out with the reason.

The statements (`statements`), on a sample of SAMPLE_ROWS existing rows of the source, chosen in the order of the
primary key (of every column, without one), identical in meaning on both sides:
  (a) UPDATE: each sampled row set to its own values (`SET c = c` for every column both sides hold, but identity and
      generated columns): an update that changes nothing;
  (b) UPDATE: one column of the first sampled row set to another value that exists in that column (the smallest
      other value, read from the source): one statement per column that an UPDATE OF trigger of either side names,
      and for the first OTHER_COLUMNS other columns that can be written as a literal; at most MAX_COLUMN_UPDATES;
  (c) INSERT: a row copied from each sampled row, as one INSERT ... VALUES (a single-row insert: on Oracle a row
      trigger that reads its own table raises ORA-04091 for INSERT ... SELECT, not for VALUES), with its primary key
      changed to a value not in use; each value as a literal, or, where it cannot be written as one (a LOB, a binary
      or floating value, a long text), read from the sampled row by a scalar subquery; a column that a clock, a
      sequence, an identity or a trigger fills on either side (by its text or its default) is left out of the
      statement, as an application leaves it (the engine supplies it: a stamp or a key only one side supplies is then
      seen) and is a value by nature;
  (d) DELETE: each sampled row;
  (e) UPDATE (`several_rows`): the first column of (b) set to its value in every sampled row in one statement;
  (f) UPDATE (`several_rows`): when the table has a primary or unique key with a numeric column and two rows that
      share the rest of the key, that column (the key's last numeric one) shifted by one over the two largest of that
      rest (two one apart first, no duplicate left at the end): PostgreSQL checks a key that is not deferrable row by row and can fail with a duplicate key where
      Oracle checks at the end of the statement;
  and, as further updates (UPDATE) or inserts (INSERT) of the first sampled row, the values of the columns the
  triggers read or set (`column_values`), the character columns at their declared sizes (`size_values`) and at most
  functions.MAX_EDGES_PER_TABLE_EVENT numbers at the edges of the engines' number types in a numeric column
  (`number_edge_values`), in turns, at most MAX_STATEMENTS statements in all.

Each statement runs twice on each side, the second pass PASS_GAP_S seconds after the first. Values by nature are not
dropped but reduced to what is stable: a column that a clock, a random value, a sequence or an identity fills (read
from the texts of the triggers, the columns' defaults and identity columns, and from what changed between the two runs
of one side) is compared as "a value" or NULL in an inserted row, and as "changed" or its unchanged value in an updated
row (`_project`). So a stamp written on one side only, or an update trigger that stamps on one side only, is still a
difference; the stamp's value is not compared.

A statement that fails on both sides is agreement, unless the two errors are of different classes that the tool can
tell apart (a unique, foreign key, not null or check constraint, or an error the code raised: Oracle ORA-20000 to
ORA-20999, PostgreSQL RAISE EXCEPTION), or both were raised by the code with other messages: that is a difference
("a different error"). A statement that fails on one side only is ERROR ON ONE SIDE.

Verdicts: NO DIFFERENCE IN n STATEMENTS (no difference was found in the n statements run; the triggers are not shown
to do the same), DIFFERENT EFFECTS, ERROR ON ONE SIDE, ONE SIDE ONLY, UNDEFINED ON THIS DATA, CANNOT TELL.
"""
from __future__ import annotations

import collections
import datetime as dt
import decimal
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import effects, fingerprint, functions, lengths, timeouts, tolerance
from .capture import Captured, TableSpec
from .compare import normalize, row_key
from .engines.base import Catalog, Engine, Param, Trigger
from .engines.oracle import number_range
from .kinds import kind
from .plsql import package_constants
from .values import plain_text
from .verdicts import (CANNOT, DIFFERENT_EFFECTS, DIFFERS, ERROR1, ONE_SIDE_ONLY, NO_DIFFERENCE_STATEMENTS, UNDEFINED,
                       text)

SAMPLE_ROWS = 3  # existing rows each statement kind is made on (chosen for variety, `choose_rows`)
CANDIDATE_ROWS = 50  # the first rows by primary key order, among which the sampled rows are chosen
MAX_TRIGGER_COLUMNS = 6  # columns the triggers read or set that take further values (`column_values`)
MAX_VALUES_PER_COLUMN = 12  # values tried per such column
MAX_STATEMENTS = 80  # statements per table and event, in all
OTHER_COLUMNS = 3  # (b): columns updated besides those an UPDATE OF trigger names
MAX_COLUMN_UPDATES = 10  # (b): at most this many single-column updates per table
EVENTS = ("INSERT", "UPDATE", "DELETE")
BY_NATURE_VALUE = "(a value by nature)"
BY_NATURE_CHANGED = "(changed, by nature)"
DOOR = effects.DOOR
LOB_KINDS = ("other",)
# column types whose values are never written as literals (large objects, binary, binary floating values, documents)
NOT_LITERAL = {"CLOB", "NCLOB", "BLOB", "BFILE", "LONG", "LONG RAW", "RAW", "XMLTYPE", "SYS.XMLTYPE", "BINARY_FLOAT",
               "BINARY_DOUBLE", "BYTEA", "XML", "JSON", "JSONB", "REAL", "DOUBLE PRECISION", "FLOAT4", "FLOAT8",
               "MONEY"}


# ---------------------------------------------------------------- the triggers of a table

def events_of(t: Trigger) -> list[str]:
    """The events a trigger fires on, among INSERT, UPDATE, DELETE (TRUNCATE is not one of the statements run)."""
    evs = [e.strip().upper() for e in re.split(r"\s+OR\s+|,", t.events or "") if e.strip()]
    return [e for e in EVENTS if e in evs]


def fires_on(t: Trigger, event: str) -> bool:
    return t.enabled and event in events_of(t)


def timing_label(t: Trigger) -> str:
    cols = getattr(t, "columns", None) or []
    return "%s %s %s%s%s" % (t.timing or "?", " OR ".join(events_of(t)) or (t.events or "?"), t.level or "?",
                             (" OF " + ", ".join(c.lower() for c in cols)) if cols else "",
                             " WHEN ..." if getattr(t, "when", "") else "")


def describe(t: Trigger, side: str) -> dict:
    d = {"side": side, "name": "%s.%s" % (t.schema, t.name), "timing": t.timing, "events": events_of(t) or [t.events],
         "level": t.level, "enabled": t.enabled}
    if getattr(t, "columns", None):
        d["update_of"] = [c.lower() for c in t.columns]
    if getattr(t, "when", ""):
        d["when"] = t.when
    if getattr(t, "transition", ""):
        d["transition_tables"] = t.transition
    if t.function:
        d["function"] = t.function
    return d


def pair_triggers(s_trigs: list[Trigger], t_trigs: list[Trigger], event: str) -> dict:
    """The triggers of each side that fire on the event, paired by timing, level and (for UPDATE) the columns of
    UPDATE OF; then, of what is left, one on each side with a note; never by name. {"pairs": [{"source", "target",
    "note"}], "source_only": [names], "target_only": [names]}."""
    def key(t: Trigger) -> tuple:
        cols = tuple(sorted(c.lower() for c in (getattr(t, "columns", None) or []))) if event == "UPDATE" else ()
        return (t.timing, t.level, cols)
    s = [t for t in s_trigs if fires_on(t, event)]
    t_ = [t for t in t_trigs if fires_on(t, event)]
    out: dict = {"pairs": [], "source_only": [], "target_only": []}
    sk = collections.defaultdict(list)
    tk = collections.defaultdict(list)
    for x in s:
        sk[key(x)].append(x)
    for x in t_:
        tk[key(x)].append(x)
    left_s, left_t = [], []
    for k in sorted(set(sk) | set(tk), key=str):
        a, b = sk.get(k, []), tk.get(k, [])
        if len(a) == 1 and len(b) == 1:
            out["pairs"].append({"source": "%s.%s" % (a[0].schema, a[0].name), "target": "%s.%s" % (
                b[0].schema, b[0].name), "note": "same timing, level%s" % (" and columns" if k[2] else "")})
        elif a and b:  # several of one kind on a side: compared together, not paired one by one (no guess)
            out["pairs"].append({"source": ", ".join("%s.%s" % (x.schema, x.name) for x in a),
                                 "target": ", ".join("%s.%s" % (x.schema, x.name) for x in b),
                                 "note": "%d and %d triggers of the same timing and level: compared together, by "
                                         "their effects" % (len(a), len(b))})
        else:
            left_s += a
            left_t += b
    if len(left_s) == 1 and len(left_t) == 1:
        a, b = left_s[0], left_t[0]
        out["pairs"].append({"source": "%s.%s" % (a.schema, a.name), "target": "%s.%s" % (b.schema, b.name),
                             "note": "the only trigger of this event on each side, at another timing point or level: "
                                     "source %s, target %s" % (timing_label(a), timing_label(b))})
    else:
        out["source_only"] = ["%s.%s (%s)" % (x.schema, x.name, timing_label(x)) for x in left_s]
        out["target_only"] = ["%s.%s (%s)" % (x.schema, x.name, timing_label(x)) for x in left_t]
    return out


# ---------------------------------------------------------------- the plan

@dataclass
class Entry:
    """One table and one event: what runs, what is read, what is set aside."""
    name: str  # TABLE:EVENT as the report names it
    table: str  # the table's name as the pairing gives it
    event: str
    skey: tuple
    tkey: tuple
    s_trigs: list = field(default_factory=list)  # the triggers of the table on each side (every event)
    t_trigs: list = field(default_factory=list)
    s_tables: list = field(default_factory=list)  # [TableSpec] read before and after each statement
    t_tables: list = field(default_factory=list)
    s_nature: dict = field(default_factory=dict)  # table key -> columns by nature (texts, defaults, identity)
    t_nature: dict = field(default_factory=dict)
    s_texts: list = field(default_factory=list)
    t_texts: list = field(default_factory=list)


@dataclass
class Plan:
    entries: list = field(default_factory=list)  # [Entry]
    left_out: list = field(default_factory=list)  # [{"kind": "trigger", "name", "reason", ...}]
    one_sided: list = field(default_factory=list)  # tables with triggers on one side only (compared all the same)


def _statement_text(cat: Catalog, key: tuple, event: str) -> str:
    """A text that writes the table the way the event does, for the reading of what it reaches (`effects.Reacher`):
    its writes and the foreign keys with an action that a delete or an update of the table fires."""
    q = "%s.%s" % key
    if event == "INSERT":
        return "INSERT INTO %s (x) VALUES (1);" % q
    if event == "UPDATE":
        return "UPDATE %s SET x = x;" % q
    return "DELETE FROM %s;" % q


def plan(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, tp: Any, ok_tables: set, schema_reach: Any = None) \
        -> Plan:
    """Every table and event to compare, or left out with the reason (see the module text). tp: the pairing of the
    tables (`match.Pairing`); ok_tables: the names of the tables held identically."""
    out = Plan()
    sr = effects.Reacher(src, scat, schema_reach)
    tr = effects.Reacher(tgt, tcat)
    sr.session_by_nature = tr.session_by_nature = True  # two logins: a stamp of the user differs by the connection
    s_by = collections.defaultdict(list)
    t_by = collections.defaultdict(list)
    for t in scat.triggers:
        s_by[t.table].append(t)
    for t in tcat.triggers:
        t_by[t.table].append(t)
    # triggers not on a table of the schemas read as a table: INSTEAD OF triggers on views, and system triggers
    for side, cat, by in (("source", scat, s_by), ("target", tcat, t_by)):
        for k, ts in sorted(by.items()):
            if k in cat.tables:
                continue
            for t in ts:
                what = "a trigger on the view %s.%s" % k if k in cat.views else "a trigger on %s.%s, which is not a " \
                    "table of the schemas read" % k
                out.left_out.append({"kind": "trigger", "name": "%s:%s" % (k[1], "/".join(events_of(t)).lower() or
                                                                           (t.events or "?").lower()),
                                     "trigger": "%s.%s" % (t.schema, t.name), "side": side,
                                     "reason": "%s (%s): its statements are not run in this version (INSTEAD OF "
                                               "triggers on views are not compared)" % (what, timing_label(t))})
        for t in getattr(cat, "other_triggers", []) or []:
            out.left_out.append({"kind": "trigger", "name": t["name"], "trigger": t["name"], "side": side,
                                 "reason": "%s: DDL and system triggers are not compared (no statement of the tool "
                                           "fires them)" % t["what"]})
    keys = [("source", k) for k in sorted(s_by) if k in scat.tables] + \
        [("target", k) for k in sorted(t_by) if k in tcat.tables]
    seen: set = set()
    for side_has, k in keys:
        name = (tp.index_s if side_has == "source" else tp.index_t).get(k)
        pairk = tp.pairs.get(name) if name else None
        if (name, pairk is None and side_has) in seen:
            continue
        seen.add((name, pairk is None and side_has))
        if pairk is None:
            out.left_out.append({"kind": "trigger", "name": "%s:*" % (name or k[1]),
                                 "reason": "its table %s.%s is on the %s only: there is no table to compare it with" % (
                                     k[0], k[1], side_has)})
            continue
        sk, tk = pairk
        s_trigs, t_trigs = s_by.get(sk, []), t_by.get(tk, [])
        for t in s_trigs + t_trigs:
            if "TRUNCATE" in (t.events or "").upper():
                out.left_out.append({"kind": "trigger", "name": "%s:truncate" % name,
                                     "trigger": "%s.%s" % (t.schema, t.name),
                                     "reason": "fires on TRUNCATE, which the tool never runs (DDL)"})
        events = [e for e in EVENTS if any(fires_on(t, e) for t in s_trigs + t_trigs)]
        if not events:
            continue
        if bool([t for t in s_trigs if t.enabled]) != bool([t for t in t_trigs if t.enabled]):
            out.one_sided.append({"table": name, "side": "source" if any(t.enabled for t in s_trigs) else "target"})
        for ev in events:
            en = "%s:%s" % (name, ev.lower())
            if name not in ok_tables:
                out.left_out.append({"kind": "trigger", "name": en, "reason": "its table's rows are not the same on "
                                     "both sides (Same rows first)"})
                continue
            s_fire = [t for t in s_trigs if fires_on(t, ev)]
            t_fire = [t for t in t_trigs if fires_on(t, ev)]
            info_s = sr.read(_statement_text(scat, sk, ev), sk[0], fires={sk: s_fire})
            info_t = tr.read(_statement_text(tcat, tk, ev), tk[0], fires={tk: t_fire})
            bad = ["source: " + x for x in info_s["forbidden"]] + ["target: " + x for x in info_t["forbidden"]]
            if bad:
                out.left_out.append({"kind": "trigger", "name": en,
                                     "reason": "never run: a trigger it fires, or what that trigger reaches, could end "
                                               "or leave the transaction, run dynamic SQL, or act outside the "
                                               "database: " + "; ".join(bad)[:900]})
                continue
            unknown = ["source: " + x for x in info_s["unknown"]] + ["target: " + x for x in info_t["unknown"]]
            if unknown:
                out.left_out.append({"kind": "trigger", "name": en, "reason": "the tool cannot tell which rows it "
                                     "changes: " + "; ".join(unknown)[:600]})
                continue
            e = Entry(en, name, ev, sk, tk, s_trigs, t_trigs)
            e.s_tables = [effects._spec(scat, x) for x in info_s["tables"]]
            e.t_tables = [effects._spec(tcat, x) for x in info_t["tables"]]
            e.s_nature, e.t_nature = info_s["nature"], info_t["nature"]
            e.s_texts, e.t_texts = info_s["texts"], info_t["texts"]
            out.entries.append(e)
    return out


# ---------------------------------------------------------------- the row as the triggers read it

def _row_aliases(text: str) -> list[str]:
    """The names a row trigger's text gives the row: NEW and OLD, and those of an Oracle REFERENCING clause."""
    names = ["new", "old"]
    m = re.search(r"\breferencing\b(.*?)(?:\bfor\s+each\b|\bwhen\b|\bbegin\b|\bdeclare\b|$)", text, re.S)
    if m:
        for a in re.findall(r"\b(?:new|old)\s+(?:as\s+)?([^\W\d][\w$#]*)", m.group(1)):
            if a not in names and a not in ("table", "as", "row"):
                names.append(a)
    return names


def _clean(t: Trigger, lower: bool = True) -> str:
    """A trigger's text without comments, with its WHEN condition; lower case unless lower is False (the literals)."""
    from .sources import strip_comments
    text = strip_comments(t.text or "") + "\n" + (t.when or "")
    return text.lower() if lower else text


def row_columns(trigs: list, event: str, columns: list[str]) -> list[str]:
    """The columns (of `columns`, lower case, in that order) that the row-level triggers firing on the event read or
    set: `:NEW.c`, `:OLD.c` (Oracle, and the names of a REFERENCING clause), `NEW.c`, `OLD.c` (PostgreSQL), in their
    texts and WHEN conditions, and the columns of UPDATE OF."""
    found: set = set()
    for t in trigs:
        if not fires_on(t, event) or (t.level != "ROW" and t.timing != "COMPOUND"):
            continue
        text = _clean(t)
        al = "|".join(re.escape(a) for a in _row_aliases(text))
        found |= set(re.findall(r'(?<![\w$#]):?(?:%s)\s*\.\s*"?([^\W\d][\w$#]*)' % al, text))
        found |= {c.lower() for c in (getattr(t, "columns", None) or [])}
    return [c for c in columns if c in found]


def text_values(trigs: list, event: str, cols: list[str], kinds: dict, qualified: dict | None = None) -> dict:
    """Per column, the values the texts of the triggers firing on the event compare it with (`sources.
    compared_constants`, with each package constant read as its literal: `plsql.with_constants`) and, for a text
    column, the pieces of text they search for (`sources.search_literals`): {column: [(value, label)]}."""
    from .functions import _canon_const
    from .plsql import with_constants
    from .sources import compared_constants, search_literals
    out: dict = {}
    for t in trigs:
        if not fires_on(t, event):
            continue
        text = _clean(t, lower=False)
        al = "|".join(re.escape(a) for a in _row_aliases(text.lower()))
        bare = re.sub(r'(?<![\w$#]):?(?:%s)\s*\.\s*' % al, " ", with_constants(text, {}, qualified or {}),
                      flags=re.I)
        for c, lits in zip(cols, compared_constants(bare, cols)):
            for lit in lits:
                for v in _canon_const(lit, kinds.get(c, "")) if kinds.get(c, "") in ("number", "text", "date") else []:
                    if (v, LITERAL_LABEL) not in out.setdefault(c, []):
                        out[c].append((v, LITERAL_LABEL))
        for piece in search_literals(bare)[:3]:
            for c in cols:
                if kinds.get(c) == "text" and (piece, SEARCH_LABEL) not in out.setdefault(c, []):
                    out[c].append((piece, SEARCH_LABEL))
    return out


LITERAL_LABEL = "a value a trigger's text compares it with"
SEARCH_LABEL = "a piece of text a trigger's text searches for"
OTHER_ROW_LABEL = "a value of another row"


def _type_limits(type_: str) -> tuple[int | None, int | None, int | None]:
    """(characters, digits before the point, digits after it) a column type allows, None where not stated."""
    m = re.search(r"\((\d+)(?:\s*,\s*(-?\d+))?", type_ or "")
    if not m:
        return None, None, None
    a, b = int(m.group(1)), int(m.group(2)) if m.group(2) is not None else None
    k = (type_ or "").lower()
    if k.startswith(("number", "numeric", "decimal")):
        return None, a - (b or 0), (b or 0)
    if k.startswith(("timestamp", "time", "float", "interval")):
        return None, None, None
    return a, None, None


def _fits_column(v: Any, sc: Any, tc: Any, se: str, te: str, not_null: bool) -> bool:
    """A value both columns take as it is: NULL only where neither side declares NOT NULL; a text no longer than
    either side allows; a number with no more whole digits than either allows and, for a column of no decimals or an
    integer type, a whole one; a time of day only where neither side is a date without one."""
    if v is None:
        return not not_null
    if not _literal_ok(sc, tc, se, te, v):
        return False
    for col, eng in ((sc, se), (tc, te)):
        chars, whole, dec = _type_limits(col.type)
        base = (col.type or "").lower().split("(")[0].strip()
        if isinstance(v, str) and not re.match(r"^(TS|TSZ|D|T):", v):
            if chars is not None and len(v) > chars:
                return False
        elif isinstance(v, dict) and "dec" in v:
            d = decimal.Decimal(v["dec"])
            if eng == "oracle" and number_range(v, col.type):
                return False  # beyond what Oracle's number type holds: no value of the column's domain
            if whole is not None and len(str(d.copy_abs().to_integral_value(decimal.ROUND_FLOOR))) > max(whole, 1):
                return False
            if (dec == 0 or base in ("integer", "int", "int4", "int8", "int2", "bigint", "smallint")) and \
                    d != d.to_integral_value():
                return False
            if base in ("smallint", "int2") and abs(d) > 32767:
                return False
        elif isinstance(v, str) and v.startswith("TS:") and not v.endswith(" 00:00:00") and base == "date" and \
                eng != "oracle":
            return False
    return True


FIXED_TEXT = [("NULL", None), ("a single blank", " "), ("leading blanks", "LEAD"), ("trailing blanks", "TRAIL"),
              ("lower case", "LOWER"), ("upper case", "UPPER"), ("mixed case", "MIXED")]
FIXED_NUMBER = [("NULL", None), ("zero", {"dec": "0"}), ("a negative", {"dec": "-1"}), ("a large number", "LARGE")]
FIXED_DATE = [("NULL", None), ("an ordinary day with a time of day", "TS:2021-06-15 13:45:30"),
              ("an ordinary day at midnight", "TS:2021-06-15 00:00:00"), ("29 February", "TS:2024-02-29 00:00:00"),
              ("the last second of a year", "TS:1999-12-31 23:59:59")]
FIXED_BOOL = [("NULL", None), ("true", True), ("false", False)]


def _mixed(s: str) -> str:
    return "".join(ch.upper() if i % 2 == 0 else ch.lower() for i, ch in enumerate(s))


def column_values(src: Engine, sq: str, sc: Any, tc: Any, se: str, te: str, sf: Any, tf: Any, rows: list,
                  i: int, literals: list) -> list[tuple[Any, str]]:
    """The values a column that the triggers read or set takes, as a function's parameter of its type would (at most
    MAX_VALUES_PER_COLUMN, in this order, each once, each only when both sides' columns take it, `_fits_column`): the
    tool's fixed kinds of value for its type (NULL; for a text a single blank and a value of the column with leading
    blanks, with trailing blanks, in lower, upper and mixed case; for a number zero, a negative and the largest whole
    number the column holds; for a date an ordinary day with and without a time of day, 29 February and the last
    second of a year; for a boolean true and false), the values the triggers' texts compare it with or search for,
    and up to 3 values of other rows of the table. An empty string is not tried where Oracle is one side: Oracle
    stores it as NULL, so the statement itself would differ before any trigger ran."""
    n = sc.name.lower()
    not_null = (sf is not None and n in sf.not_null) or (tf is not None and n in tf.not_null)
    k = _kind(sc, se)
    existing = next((r[i] for r in rows if r[i] is not None), None)
    out: list = []
    seen: set = set()

    def add(v: Any, lab: str) -> None:
        key = json.dumps(v, sort_keys=True, default=str)
        if key in seen or len(out) >= MAX_VALUES_PER_COLUMN or not _fits_column(v, sc, tc, se, te, not_null):
            return
        seen.add(key)
        out.append((v, lab))
    if k == "text":
        base = plain_text(existing).strip() if isinstance(existing, str) and existing.strip() else "Abc"
        if "oracle" not in (se, te):
            add("", "an empty string")
        for lab, v in FIXED_TEXT:
            add({"LEAD": "  " + base, "TRAIL": base + "  ", "LOWER": base.lower(), "UPPER": base.upper(),
                 "MIXED": _mixed(base.lower())}.get(v, v) if isinstance(v, str) and v.isupper() and len(v) > 2 else v,
                lab)
    elif k == "number":
        chars, whole, dec = _type_limits(sc.type)
        _, whole_t, _ = _type_limits(tc.type)
        w = min(x for x in (whole, whole_t, 7) if x is not None)
        for lab, v in FIXED_NUMBER:
            add({"dec": "9" * max(w, 1)} if v == "LARGE" else v, lab)
    elif k == "date":
        for lab, v in FIXED_DATE:
            add(v, lab)
    elif k == "boolean":
        for lab, v in FIXED_BOOL:
            add(v, lab)
    for v, lab in literals:
        add(v, lab)
    q = src.quote(sc.name)
    rr = src.run("SELECT DISTINCT %s FROM %s WHERE %s IS NOT NULL ORDER BY 1 FETCH FIRST 4 ROWS ONLY" % (q, sq, q)) \
        if _plain_column(sc, se) and _plain_column(tc, te) else None
    if rr is not None and rr.ok:
        for r_ in rr.rows[:4]:
            if r_[0] != rows[0][i]:
                add(r_[0], OTHER_ROW_LABEL)
    return out


MAX_SIZED_COLUMNS = 3  # character columns of a trigger's table tried at their declared sizes


def size_values(sc: Any, tc: Any, se: str, te: str) -> list[tuple[Any, str]]:
    """A character column at its declared size, as a routine's text parameter takes the sizes of the columns it writes
    (`lengths`): N and N + 1 one-byte characters, and floor(N/2) + 1 two-byte characters when the source counts the
    column in bytes, for the size of each side (one side may refuse what the other takes: these values are not
    held to what both columns take)."""
    out: list[tuple[Any, str]] = []
    seen: set = set()
    for col, eng in ((sc, se), (tc, te)):
        for n, sem in lengths.column_sizes([(col.type, eng)]):
            cand = [(lengths.ONE_BYTE * n, "%d one-byte characters (the %s column's declared size)" % (
                         n, "source" if col is sc else "target"))]
            if sem == "byte" and eng == se:  # the multi-byte value next to the one-byte values of the size
                cand.append((lengths.TWO_BYTE * (n // 2 + 1), "%d two-byte characters (%d bytes, more than the source "
                             "column's declared size of %d bytes)" % (n // 2 + 1, 2 * (n // 2 + 1), n)))
            cand.append((lengths.ONE_BYTE * (n + 1), "%d one-byte characters (the %s column's declared size + 1)" % (
                n + 1, "source" if col is sc else "target")))
            for v, lab in cand:
                if (v[:1], len(v)) not in seen:
                    seen.add((v[:1], len(v)))
                    out.append((v, lab))
    return out


EDGE_LABELS = {lab for _, lab in functions.NUMBER_EDGES}


def number_edge_values(scat: Catalog, tcat: Catalog, sk: tuple, tk: tuple, by_name: dict, writable: list, skip: set,
                       read_cols: list, se: str, te: str, sf: Any, tf: Any) -> list[tuple[str, Any, str]]:
    """[(column, value, label)]: at most functions.MAX_EDGES_PER_TABLE_EVENT numbers at the edges of the engines'
    number types (`functions.NUMBER_EDGES`, the positive ones first, in their order) for the numeric columns that a
    statement may write (not a key column, not one the engine supplies), the columns the triggers read first, each
    value only where both sides' columns take it as written (`_fits_column`: no more whole digits than either
    declares, a whole number for a column without decimals)."""
    order = [c for c in read_cols if c in by_name] + [c for c in by_name if c not in read_cols]
    cols = [c for c in order if c not in skip and by_name[c] in writable and _kind(by_name[c][0], se) == "number"
            and _plain_column(by_name[c][0], se) and _plain_column(by_name[c][1], te)]
    vals = [x for x in functions.NUMBER_EDGES if not x[0].startswith("-")] + \
        [x for x in functions.NUMBER_EDGES if x[0].startswith("-")]
    out: list[tuple[str, Any, str]] = []
    for c in cols:
        sc, tc = by_name[c]
        not_null = (sf is not None and c in sf.not_null) or (tf is not None and c in tf.not_null)
        for v, lab in vals:
            if len(out) >= functions.MAX_EDGES_PER_TABLE_EVENT:
                return out
            d = {"dec": format(decimal.Decimal(v).normalize(decimal.Context(prec=1000)), "f")}
            places = -decimal.Decimal(v).normalize().as_tuple().exponent
            if any(x is not None and places > x for x in (_type_limits(sc.type)[2], _type_limits(tc.type)[2])):
                continue  # more decimals than a side's column keeps: rounded on both sides, nothing to see
            if _fits_column(d, sc, tc, se, te, not_null):
                out.append((c, d, lab))
    return out


def choose_rows(rows: list, cols: list[int]) -> list:
    """SAMPLE_ROWS rows among the candidates (the first CANDIDATE_ROWS by primary key order), chosen for variety in the
    columns the triggers read: the first row, then each time the earliest row that adds the most features not yet in
    the sample (a column NULL or not NULL, a value not yet seen). Without such columns, the first rows by key."""
    if not cols:
        return rows[:SAMPLE_ROWS]
    chosen: list[int] = []
    have: set = set()

    def feats(r: list) -> set:
        out = set()
        for c in cols:
            v = r[c]
            out.add((c, "null" if v is None else "value"))
            out.add((c, json.dumps(v, sort_keys=True, default=str)))
        return out
    while len(chosen) < min(SAMPLE_ROWS, len(rows)):
        best, gain = None, -1
        for j, r in enumerate(rows):
            if j in chosen:
                continue
            g = len(feats(r) - have)
            if g > gain:
                best, gain = j, g
        chosen.append(best)
        have |= feats(rows[best])
    return [rows[j] for j in chosen]


# ---------------------------------------------------------------- the statements

@dataclass
class Statement:
    tid: str  # a1, b1, c1, d1, ...
    kind: str  # "update itself", "update one column", "insert", "delete"
    label: str  # what it does, in words (the same on both sides)
    source_sql: str
    target_sql: str
    supplied: list = field(default_factory=list)  # key columns the engine supplies (insert)


def _cols(cat: Catalog, key: tuple) -> list:
    return list(cat.tables[key].columns)


def _common(scat: Catalog, sk: tuple, tcat: Catalog, tk: tuple) -> list[tuple]:
    """[(source column, target column)] of the columns both tables hold, by name, in the source's order."""
    tc = {c.name.lower(): c for c in _cols(tcat, tk)}
    return [(c, tc[c.name.lower()]) for c in _cols(scat, sk) if c.name.lower() in tc]


def _kind(col: Any, engine: str) -> str:
    return kind((col.type or "").split("(")[0].strip(), engine)


def _writable(sc: Any, tc: Any, scat: Catalog, sk: tuple, tcat: Catalog, tk: tuple) -> bool:
    """A column a statement may name: not computed or generated (virtual), not an identity column on either side."""
    sf, tf = scat.facts.get(sk), tcat.facts.get(tk)
    n = sc.name.lower()
    ident = (sf is not None and n in sf.identity and "nextval(" not in sf.defaults.get(n, "")) or \
        (tf is not None and n in tf.identity and "nextval(" not in tf.defaults.get(n, ""))
    gen = (sf is not None and n in sf.generated) or (tf is not None and n in tf.generated)
    return not (sc.computed or tc.computed or ident or gen)


def _plain_column(col: Any, engine: str) -> bool:
    """A column whose values the tool writes as literals: a number (not a binary floating one), a text that is not a
    large object, a date or time, a boolean."""
    base = re.sub(r"\s*\(.*$", "", (col.type or "").strip().upper())
    if base in NOT_LITERAL or base.endswith("[]"):
        return False
    return _kind(col, engine) not in LOB_KINDS


def _literal_ok(sc: Any, tc: Any, se: str, te: str, value: Any) -> bool:
    """A value the tool may write as a literal on both sides: a number, a short text, a date or time, a boolean."""
    if not (_plain_column(sc, se) and _plain_column(tc, te)):
        return False
    if value is None:
        return True
    if isinstance(value, float) or (isinstance(value, str) and len(value) > 1000):
        return False
    return not (isinstance(value, dict) and "dec" not in value)


def _where(eng: Engine, cols: list, values: list) -> str:
    """col = literal for each (column, value); IS NULL for a NULL."""
    parts = []
    for c, v in zip(cols, values):
        q = eng.quote(c.name)
        parts.append("%s IS NULL" % q if v is None else "%s %s %s" % (q, eng.op("="), eng.literal(v, Param(c.name, c.type))))
    return " AND ".join(parts) or "1 %s 1" % eng.op("=")


def _show(v: Any) -> str:
    """A value as the statement's label shows it: NULL, a number or a date as written, a text in quotes."""
    if v is None:
        return "NULL"
    if isinstance(v, dict) and "dec" in v:
        x = decimal.Decimal(v["dec"])
        if x != 0 and abs(x.adjusted()) > 38:  # a number at the edges of the number types: 1E+126, 1E-131
            return str(x.normalize(decimal.Context(prec=1000)))
    if isinstance(v, str) and lengths.short(v) is not v:
        return str(lengths.short(v))  # a long text of one character: 'a' x 41
    t = plain_text(v)
    return "'%s'" % t if isinstance(v, str) and not re.match(r"^(TS|TSZ|D|T):", v) else t


def _new_key(src: Engine, scat: Catalog, sk: tuple, col: Any, i: int) -> Any:
    """A value of the key column not in use on the source (the tables are held identically, so not on the target
    either): a number above the largest, a text with a suffix, a day after the latest; None when none is found."""
    q = src.qname(scat.tables[sk].schema, scat.tables[sk].name)
    k = _kind(col, src.engine)
    if k == "number":
        r = src.run("SELECT MAX(%s) FROM %s" % (src.quote(col.name), q))
        v = r.rows[0][0] if r.ok and r.rows else None
        base = decimal.Decimal(plain_text(v)) if v is not None else decimal.Decimal(0)
        return {"dec": str(base.to_integral_value(decimal.ROUND_FLOOR) + 1 + i)}
    if k == "date":
        r = src.run("SELECT MAX(%s) FROM %s" % (src.quote(col.name), q))
        v = r.rows[0][0] if r.ok and r.rows else None
        if isinstance(v, str) and re.match(r"^(TS|D|TSZ):\d{4}-\d\d-\d\d", v):
            pfx, rest = v.split(":", 1)
            d = dt.date.fromisoformat(rest[:10]) + dt.timedelta(days=1 + i)
            return "%s:%s%s" % (pfx, d.isoformat(), rest[10:])
        return None
    if k == "text":
        for n in range(1, 50):
            cand = "N%d~%d" % (i + 1, n)
            r = src.run("SELECT COUNT(*) FROM %s WHERE %s = %s" % (q, src.quote(col.name), src.string_literal(cand)))
            v = r.rows[0][0] if r.ok and r.rows else None
            if v is not None and int(plain_text(v)) == 0:
                return cand
        return None
    return None


SEVERAL_ROWS = "update several rows at once"  # (e): a non-key column of the sampled rows in one statement
KEY_SHIFT = "update a key column over several rows"  # (f): a numeric key column shifted by one over two rows


def several_rows(src: Engine, tgt: Engine, sq: str, tq: str, sf: Any, by_name: dict, idx: dict, rows: list,
                 where_pair: Callable[[list], tuple | None], several: tuple | None,
                 notes: list) -> list[Statement]:
    """The UPDATE statements over several rows of a table with an UPDATE trigger (0.3.0, L4):
    (e) the first column of (b) set to its value in every sampled row at once (one statement, several rows);
    (f) when the table has a primary or unique key with a numeric column and two rows that share the rest of the
        key: that column (the key's last numeric one) shifted by one over the two rows with the largest numbers of
        that rest (so that no two rows share a key after it; two one apart first). PostgreSQL checks a key that is not deferrable row by row, and can fail with a duplicate key
        where Oracle checks at the end of the statement."""
    out: list[Statement] = []
    ws = [w for w in (where_pair(r) for r in rows) if w is not None]
    if several is not None and len(ws) >= 2:
        c, v = several
        sc, tc = by_name[c]
        out.append(Statement("m1", SEVERAL_ROWS, "UPDATE: %s set to %s in the %d sampled rows at once" % (
            c, _show(v), len(ws)),
            "UPDATE %s SET %s = %s WHERE %s" % (sq, src.quote(sc.name), src.literal(v, Param(sc.name, sc.type)),
                                                " OR ".join("(%s)" % w[0] for w in ws)),
            "UPDATE %s SET %s = %s WHERE %s" % (tq, tgt.quote(tc.name), tgt.literal(v, Param(tc.name, tc.type)),
                                                " OR ".join("(%s)" % w[1] for w in ws))))
    keys = ([[k.lower() for k in sf.primary_key]] if sf is not None and sf.primary_key else []) + \
        ([[k.lower() for k in u] for u in sf.unique_keys] if sf is not None else [])
    for key in keys:
        if not key or not all(k in by_name for k in key):
            continue
        num = [k for k in key if _kind(by_name[k][0], src.engine) == "number" and
               _plain_column(by_name[k][0], src.engine) and _plain_column(by_name[k][1], tgt.engine)]
        if not num:
            continue
        n = num[-1]  # the last numeric column of the key: a line or position number within the rest of the key
        rest = [k for k in key if k != n]
        sn, tn = by_name[n]
        q = src.quote(sn.name)
        same = " AND ".join("b.%s = a.%s" % (src.quote(by_name[k][0].name), src.quote(by_name[k][0].name))
                            for k in rest)
        sel = ", ".join(["a.%s" % src.quote(by_name[k][0].name) for k in rest] + ["a.%s" % q])
        # two rows that share the rest of the key and are the two largest of that rest, so that after the shift no
        # two rows share a key (the statement can run where the key is checked at its end); one apart first, so that a
        # check row by row meets the second row's old value
        and_ = (same.replace("b.", "c.") + " AND ") if same else ""
        r = src.run("SELECT %s FROM %s a WHERE EXISTS (SELECT 1 FROM %s b WHERE %sb.%s = a.%s + 1) AND NOT EXISTS "
                    "(SELECT 1 FROM %s c WHERE %sc.%s > a.%s + 1) ORDER BY %d FETCH FIRST 1 ROWS ONLY" % (
                        sel, sq, sq, (same + " AND ") if same else "", q, q, sq, and_, q, q, len(rest) + 1))
        pair_: list = []
        if r.ok and r.rows:
            vals, n1 = list(r.rows[0][:-1]), r.rows[0][-1]
            pair_ = [n1, {"dec": str(decimal.Decimal(plain_text(n1)) + 1)}]
        else:
            g = ", ".join(src.quote(by_name[k][0].name) for k in rest)
            if rest:
                r = src.run("SELECT %s FROM %s GROUP BY %s HAVING COUNT(*) >= 2 ORDER BY 1 FETCH FIRST 1 ROWS ONLY" % (
                    g, sq, g))
                if not r.ok or not r.rows:
                    continue
                vals = list(r.rows[0])
                rr = src.read("SELECT %s FROM %s WHERE %s ORDER BY 1 DESC FETCH FIRST 2 ROWS ONLY" % (
                    q, sq, _where(src, [by_name[k][0] for k in rest], vals)))
            else:
                vals, rr = [], src.run("SELECT %s FROM %s ORDER BY 1 DESC FETCH FIRST 2 ROWS ONLY" % (q, sq))
            if not rr.ok or len(rr.rows) < 2:
                continue
            pair_ = [rr.rows[1][0], rr.rows[0][0]]
        if not all(_literal_ok(sn, tn, src.engine, tgt.engine, x) for x in pair_ + vals):
            continue

        def where(eng: Engine, which: int) -> str:
            col = [by_name[k][which] for k in rest]
            parts = [_where(eng, col, vals)] if rest else []
            c_ = by_name[n][which]
            lits, eq = [eng.literal(x, Param(c_.name, c_.type)) for x in pair_], eng.op("=")
            parts.append("%s IN (%s)" % (eng.quote(c_.name), ", ".join(lits)) if eq == "=" else "(%s)" % " OR ".join(
                "%s %s %s" % (eng.quote(c_.name), eq, x) for x in lits))
            return " AND ".join(parts)
        out.append(Statement("k1", KEY_SHIFT, "UPDATE: %s + 1 over the two rows %s%s (key %s)" % (
            n, " and ".join(_show(x) for x in pair_), (" with %s" % ", ".join("%s = %s" % (k, _show(v)) for k, v in
                                                                             zip(rest, vals))) if rest else "",
            ", ".join(key)),
            "UPDATE %s SET %s = %s %s 1 WHERE %s" % (sq, q, q, src.op("+"), where(src, 0)),
            "UPDATE %s SET %s = %s %s 1 WHERE %s" % (tq, tgt.quote(tn.name), tgt.quote(tn.name), tgt.op("+"), where(tgt, 1))))
        break
    return out


def statements(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, e: Entry, update_of: list[str],
               read_cols: list[str] = (), literals: dict | None = None) -> tuple[list[Statement], list[str]]:
    """The statements of one table and event, built from a sample of the source's rows (see the module text), and
    notes on what could not be built. update_of: the columns an UPDATE OF trigger of either side names; read_cols: the
    columns the row triggers of the event read or set (`row_columns`), which choose the sampled rows (`choose_rows`)
    and take the values of `column_values` in further updates and inserts; literals: per such column, the values the
    triggers' texts compare it with or search for (`text_values`)."""
    sk, tk = e.skey, e.tkey
    st_, tt_ = scat.tables[sk], tcat.tables[tk]
    sq, tq = src.qname(st_.schema, st_.name), tgt.qname(tt_.schema, tt_.name)
    common = _common(scat, sk, tcat, tk)
    sf, tf = scat.facts.get(sk), tcat.facts.get(tk)
    pk = [c.lower() for c in (sf.primary_key if sf else [])]
    notes: list[str] = []
    by_name = {sc.name.lower(): (sc, tc) for sc, tc in common}
    if pk and all(p in by_name for p in pk):
        addr = [by_name[p] for p in pk]
        order = [p for p in pk]
    else:
        addr = [(sc, tc) for sc, tc in common if _plain_column(sc, src.engine) and _plain_column(tc, tgt.engine)]
        order = [sc.name.lower() for sc, _ in addr]
        notes.append("no primary key on both sides: rows are chosen and addressed by every column that can be "
                     "written as a literal (%s)" % ", ".join(order))
    if not addr:
        return [], ["no column can address a row: no statement made"]
    r = src.run("SELECT %s FROM %s ORDER BY %s FETCH FIRST %d ROWS ONLY" % (
        ", ".join(src.quote(sc.name) for sc, _ in common), sq, ", ".join(src.quote(by_name[o][0].name) for o in order),
        CANDIDATE_ROWS))
    if not r.ok:
        return [], ["the sample of rows could not be read on the source: %s" % r.error[:200]]
    idx = {sc.name.lower(): i for i, (sc, _) in enumerate(common)}
    read_cols = [c for c in read_cols if c in by_name]
    rows = choose_rows(r.rows, [idx[c] for c in read_cols])
    if not rows:
        return [], ["the table holds no row: no statement made (CANNOT TELL)"]
    out: list[Statement] = []

    def where_pair(row: list) -> tuple[str, str] | None:
        vals = [row[idx[sc.name.lower()]] for sc, _ in addr]
        if not all(_literal_ok(sc, tc, src.engine, tgt.engine, v) for (sc, tc), v in zip(addr, vals)):
            return None
        return _where(src, [sc for sc, _ in addr], vals), _where(tgt, [tc for _, tc in addr], vals)

    writable = [(sc, tc) for sc, tc in common if _writable(sc, tc, scat, sk, tcat, tk)]
    if e.event == "UPDATE":
        for i, row in enumerate(rows):
            w = where_pair(row)
            if w is None or not writable:
                continue
            out.append(Statement("a%d" % (i + 1), "update itself", "UPDATE: sampled row %d set to its own values" % (
                i + 1), "UPDATE %s SET %s WHERE %s" % (sq, ", ".join("%s = %s" % (src.quote(sc.name), src.quote(
                    sc.name)) for sc, _ in writable), w[0]),
                "UPDATE %s SET %s WHERE %s" % (tq, ", ".join("%s = %s" % (tgt.quote(tc.name), tgt.quote(tc.name))
                                                          for _, tc in writable), w[1])))
        named = [c for c in update_of if c in by_name and by_name[c] in writable]
        others = [sc.name.lower() for sc, tc in writable if sc.name.lower() not in named and sc.name.lower() not in pk
                  and _plain_column(sc, src.engine) and _plain_column(tc, tgt.engine)]
        chosen = (named + others[:OTHER_COLUMNS])[:MAX_COLUMN_UPDATES]
        w = where_pair(rows[0])
        several: tuple | None = None  # the first column and value of (b): (e) sets it in the sampled rows at once
        for j, c in enumerate(chosen):
            sc, tc = by_name[c]
            if w is None:
                break
            cur = rows[0][idx[c]]
            cond = "%s IS NOT NULL" % src.quote(sc.name) if cur is None else "%s %s %s" % (
                src.quote(sc.name), src.op("<>"), src.literal(cur, Param(sc.name, sc.type)))
            rr = src.read("SELECT %s FROM %s WHERE %s ORDER BY 1 FETCH FIRST 1 ROWS ONLY" % (src.quote(sc.name), sq,
                                                                                          cond))
            if not rr.ok or not rr.rows or not _literal_ok(sc, tc, src.engine, tgt.engine, rr.rows[0][0]):
                notes.append("column %s: no other value in the column that can be written as a literal; not updated "
                             "alone" % c)
                continue
            v = rr.rows[0][0]
            if several is None:
                several = (c, v)
            out.append(Statement("b%d" % (j + 1), "update one column", "UPDATE: %s of sampled row 1 set to %s, a value "
                                 "of that column%s" % (c, _show(v), " (named by UPDATE OF)" if c in named else
                                                       ""),
                                 "UPDATE %s SET %s = %s WHERE %s" % (sq, src.quote(sc.name), src.literal(
                                     v, Param(sc.name, sc.type)), w[0]),
                                 "UPDATE %s SET %s = %s WHERE %s" % (tq, tgt.quote(tc.name), tgt.literal(
                                     v, Param(tc.name, tc.type)), w[1])))
        out += several_rows(src, tgt, sq, tq, sf, by_name, idx, rows, where_pair, several, notes)
    elif e.event == "INSERT":
        # columns a trigger, a default or an identity fills by nature on either side: left to the engine, as an
        # application leaves them (a stamp or a key that only one side supplies is then seen)
        by_nat = {x.lower() for x in e.s_nature.get(sk, set()) | e.t_nature.get(tk, set())}
        by_nat |= {c for c in (sf.identity if sf else set()) | (tf.identity if tf else set())}
        supplied = {c for c in by_nat if c in by_name}
        nature_keys = {p for p in pk if p in supplied}
        change = [p for p in pk if p not in nature_keys]
        cols = [(sc, tc) for sc, tc in writable if sc.name.lower() not in supplied]

        def insert_stmt(i: int, row: list, extra: dict, tid: str, what: str) -> Statement | None:
            """A copy of a sampled row as one INSERT ... VALUES under a key not in use (i: which new key), with the
            columns in extra given those values."""
            w = where_pair(row)
            if w is None:
                return None
            new = {}
            if pk and not nature_keys:
                for p in reversed(change):  # the last key column that can take a new value
                    v = _new_key(src, scat, sk, by_name[p][0], i)
                    if v is not None:
                        new[p] = v
                        break
                if not new:
                    if "insert: no value of the key that is not in use could be made" not in notes:
                        notes.append("insert: no value of the key that is not in use could be made")
                    return None
            given = dict(extra, **new)

            def vals(eng: Engine, which: int, q: str, where: str) -> str:
                """One value per column: the new key or a value given, else the sampled row's value as a literal,
                else (a value that cannot be written as one: a LOB, a binary or floating value, a long text) read
                from the row itself by a scalar subquery."""
                parts = []
                for pair_ in cols:
                    c = pair_[which]
                    n = pair_[0].name.lower()
                    v = given[n] if n in given else row[idx[n]]
                    if n in given or _literal_ok(pair_[0], pair_[1], src.engine, tgt.engine, v):
                        parts.append(eng.literal(v, Param(c.name, c.type)))
                    else:
                        parts.append("(SELECT %s FROM %s WHERE %s FETCH FIRST 1 ROWS ONLY)" % (eng.quote(c.name), q,
                                                                                               where))
                return ", ".join(parts)
            label = what
            if new:
                label += " with %s" % ", ".join("%s = %s" % (k, _show(v)) for k, v in new.items())
            if supplied:
                label += " without %s (supplied by the engine: a trigger, a default or an identity)" % ", ".join(
                    sorted(supplied))
            return Statement(
                tid, "insert", label,
                "INSERT INTO %s (%s) VALUES (%s)" % (sq, ", ".join(src.quote(sc.name) for sc, _ in cols),
                                                     vals(src, 0, sq, w[0])),
                "INSERT INTO %s (%s) VALUES (%s)" % (tq, ", ".join(tgt.quote(tc.name) for _, tc in cols),
                                                     vals(tgt, 1, tq, w[1])), sorted(supplied))
        for i, row in enumerate(rows):
            st = insert_stmt(i, row, {}, "c%d" % (i + 1), "INSERT: a copy of sampled row %d" % (i + 1))
            if st is not None:
                out.append(st)
    else:
        for i, row in enumerate(rows):
            w = where_pair(row)
            if w is None:
                continue
            out.append(Statement("d%d" % (i + 1), "delete", "DELETE: sampled row %d" % (i + 1),
                                 "DELETE FROM %s WHERE %s" % (sq, w[0]), "DELETE FROM %s WHERE %s" % (tq, w[1])))
    if len(rows) < SAMPLE_ROWS:
        notes.append("the table holds %d rows: the sample is smaller than %d" % (len(rows), SAMPLE_ROWS))
    # the row as a function's arguments: each column the triggers read or set takes the values a function's parameter
    # of its type would take (fixed kinds, the literals of the triggers' texts, values of other rows), in further
    # updates (UPDATE) or inserts (INSERT) of the first sampled row; one column at a time, the columns in turns
    skip = set(pk) | (supplied if e.event == "INSERT" else set())
    # every character column of the table at its declared size (`size_values`), the sizes counted in bytes on one
    # side and in characters on the other among them
    sized = [c for c in by_name if c not in skip and by_name[c] in writable and _kind(by_name[c][0], src.engine) ==
             "text" and size_values(by_name[c][0], by_name[c][1], src.engine, tgt.engine)][:MAX_SIZED_COLUMNS]
    # numbers at the edges of the engines' number types (`functions.NUMBER_EDGES`, positive ones first) in a numeric
    # column, the columns the triggers read first: at most MAX_EDGES_PER_TABLE_EVENT statements, each value only where
    # both sides' columns take it as written (`_fits_column`)
    edges = number_edge_values(scat, tcat, sk, tk, by_name, writable, skip, read_cols, src.engine, tgt.engine,
                               sf, tf) if e.event in ("UPDATE", "INSERT") else []
    if e.event in ("UPDATE", "INSERT") and (read_cols or sized or edges):
        targets = [c for c in read_cols if c not in skip and by_name[c] in writable][:MAX_TRIGGER_COLUMNS]
        per = []
        for c in targets:
            sc, tc = by_name[c]
            vs = column_values(src, sq, sc, tc, src.engine, tgt.engine, sf, tf, rows,
                               idx[c], (literals or {}).get(c, []))
            per.append([(c, v, lab) for v, lab in vs])
        sizes_per = [[(c, v, lab) for v, lab in size_values(by_name[c][0], by_name[c][1], src.engine, tgt.engine)]
                     for c in sized]
        w = where_pair(rows[0])
        k = [0]

        def emit(c: str, v: Any, lab: str) -> bool:
            """One further statement of the first sampled row with the column given the value; False when none
            could be made (no row to address, no key not in use for an insert)."""
            k[0] += 1
            sc, tc = by_name[c]
            what = "%s set to %s (%s)" % (c, _show(v), lab)
            edge = lab in EDGE_LABELS
            if e.event == "UPDATE":
                if w is None:
                    return False
                out.append(Statement("v%d" % k[0], functions.EDGE_STATEMENTS[0] if edge else
                                     "update a column at its declared size" if "declared size" in lab
                                     else "update a column the triggers read", "UPDATE: sampled row 1, %s" % what,
                                     "UPDATE %s SET %s = %s WHERE %s" % (sq, src.quote(sc.name), src.literal(
                                         v, Param(sc.name, sc.type)), w[0]),
                                     "UPDATE %s SET %s = %s WHERE %s" % (tq, tgt.quote(tc.name), tgt.literal(
                                         v, Param(tc.name, tc.type)), w[1])))
                return True
            st = insert_stmt(0, rows[0], {c: v}, "w%d" % k[0], "INSERT: a copy of sampled row 1 with %s" % what)
            if st is None:
                return False
            st.kind = functions.EDGE_STATEMENTS[1] if edge else "insert a column at its declared size" \
                if "declared size" in lab else "insert a value the triggers read"
            out.append(st)
            return True

        def in_turns(lists: list, bound: int) -> int:
            """The values of the lists in turns (the r-th of each, then the next), at most `bound` statements made;
            a value from which no statement could be made takes nothing. Returns how many were made."""
            made = 0
            for r_ in range(max([len(x) for x in lists] + [0])):
                for x in lists:
                    if r_ < len(x) and made < bound and emit(*x[r_]):
                        made += 1
            return made
        # the columns the triggers read or set, within MAX_STATEMENTS for the table and event; the character columns
        # at their declared sizes and the numbers at the edges, with statements of their own on top (at most
        # functions.MAX_PER_SOURCE and MAX_EDGES_PER_TABLE_EVENT), never taken from the columns' values
        in_turns(per, MAX_STATEMENTS - len(out))
        cut = len(out) >= MAX_STATEMENTS and sum(len(x) for x in per) > 0
        in_turns(sizes_per, functions.MAX_PER_SOURCE)
        in_turns([edges], functions.MAX_EDGES_PER_TABLE_EVENT)
        if cut:
            notes.append("at most %d statements for a table and event, the further sizes and numbers at the edges "
                         "besides: the values of the columns the triggers read beyond were not tried" % MAX_STATEMENTS)
    return out, notes


# ---------------------------------------------------------------- comparing

ERROR_CLASSES = [
    ("unique", r"\bORA-00001\b|UniqueViolation"),
    ("foreign key", r"\bORA-0229[12]\b|ForeignKeyViolation"),
    ("not null", r"\bORA-014(00|07)\b|NotNullViolation"),
    ("check", r"\bORA-02290\b|CheckViolation"),
    ("raised", r"\bORA-20\d\d\d\b|RaiseException"),
]


def error_class(msg: str) -> str:
    for name, pat in ERROR_CLASSES:
        if re.search(pat, msg or ""):
            return name
    return "other"


def raised_text(msg: str) -> str:
    """The message an error raised by the code carries, without the engine's code or class and its stack."""
    m = re.search(r"\bORA-20\d\d\d:\s*(?:ORA-20\d\d\d:\s*)?(.*?)(?:\s+ORA-\d{5}:|$)", msg or "")
    if m:
        return m.group(1).strip()
    m = re.search(r"RaiseException:\s*(.*?)(?:\s+CONTEXT:|$)", msg or "")
    return m.group(1).strip() if m else ""


def errors_differ(a: str, b: str) -> str:
    """'' when two errors count as the same failure; else what differs."""
    ca, cb = error_class(a), error_class(b)
    if ca != cb and "other" not in (ca, cb):
        return "a %s error on the source, a %s error on the target" % (ca, cb)
    if ca != cb and "raised" in (ca, cb):
        return "an error raised by the code on the %s only" % ("source" if ca == "raised" else "target")
    if ca == cb == "raised" and raised_text(a) != raised_text(b):
        return "both raised an error, with other messages"
    return ""


def _aside_columns(e: Entry, run: effects.Run, statements_: list, runs: dict) -> tuple[set, dict]:
    """{(table name, column)} by nature, and why: from the texts, defaults and identity columns of both sides, the
    key columns the engine supplies, and the columns that changed between the two runs of one side."""
    aside, why = set(), {}
    for side, nat, key in (("source", e.s_nature, e.skey), ("target", e.t_nature, e.tkey)):
        for k, cols in nat.items():
            if not k:
                continue
            tn = run.table_names(side, k)
            for c in cols:
                aside.add((tn, c.lower()))
                why.setdefault("%s.%s" % (tn, c.lower()), "on the %s, a clock, a random value, a sequence or an "
                               "identity gives it (a trigger's text or the column's default)" % side)
    for s in statements_:
        for c in s.supplied:
            aside.add((e.table, c))
            why.setdefault("%s.%s" % (e.table, c), "the engine supplies the key of the row inserted")
    for s in statements_:
        for side in ("source", "target"):
            a, b = runs.get((s.tid, side, 1)), runs.get((s.tid, side, 2))
            if a is None or b is None or a.outcome.get("kind") != "value" or b.outcome.get("kind") != "value":
                continue
            fa, fb = _facets(a, side, run), _facets(b, side, run)
            for tn in set(fa) & set(fb):
                ta, tb = fa[tn], fb[tn]
                for op in ("inserted", "updated"):
                    ra, rb = ta[op], tb[op]
                    if len(ra) != len(rb) or not ra:
                        continue
                    ka = sorted(ra, key=row_key)
                    kb = sorted(rb, key=row_key)
                    for i, col in enumerate(ta["columns"]):
                        if any(normalize(x[i]) != normalize(y[i]) for x, y in zip(ka, kb)):
                            aside.add((tn, col[0].lower()))
                            why.setdefault("%s.%s" % (tn, col[0].lower()), "it changed between two runs of the same "
                                           "statement on the %s" % side)
    return aside, why


def _facets(cp: Captured, side: str, run: effects.Run) -> dict:
    out = {}
    for k, ch in cp.changes.items():
        out[run.table_names(side, k)] = {"columns": ch.columns, "inserted": ch.inserted, "deleted": ch.deleted,
                                         "updated": [a for _, a in ch.updated], "before": [b for b, _ in ch.updated]}
    return out


def _project(f: dict, aside: set) -> dict:
    """The changed rows with what is by nature reduced to what is stable: in an inserted row a value (or NULL), in an
    updated row 'changed' (or the unchanged value); a deleted row as it was."""
    out = {}
    for tn, t in f.items():
        cols = [c[0].lower() for c in t["columns"]]
        idx = [i for i, c in enumerate(cols) if (tn, c) in aside]
        ins = [[(None if r[i] is None else BY_NATURE_VALUE) if i in idx else r[i] for i in range(len(r))]
               for r in t["inserted"]]
        upd = []
        for a, b in zip(t["updated"], t["before"]):
            upd.append([(BY_NATURE_CHANGED if normalize(a[i]) != normalize(b[i]) else a[i]) if i in idx else a[i]
                        for i in range(len(a))])
        out[tn] = {"columns": [(c[0], "text" if i in idx else c[1]) for i, c in enumerate(t["columns"])],
                   "inserted": ins, "updated": upd, "deleted": [list(r) for r in t["deleted"]]}
    return out


def _digest(p: dict) -> str:
    d = {tn: {op: sorted(row_key([normalize(v) for v in r]) for r in t[op]) for op in ("inserted", "updated",
                                                                                         "deleted")}
         for tn, t in sorted(p.items()) if any(t[op] for op in ("inserted", "updated", "deleted"))}
    return hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def _summary(cp: Captured, side: str, run: effects.Run, aside: set) -> dict:
    k = cp.outcome.get("kind")
    if k == "error":
        return {"error": cp.outcome.get("error", "")}
    if k == "limit":
        return {"error": "limit: %s" % cp.outcome.get("limit", "")}
    p = _project(_facets(cp, side, run), aside)
    ch = {t: {op: len(x[op]) for op in ("inserted", "updated", "deleted") if x[op]} for t, x in sorted(p.items())
          if any(x[op] for op in ("inserted", "updated", "deleted"))}
    return {"changed rows": ch, "digest": _digest(p)}


def _repeatable(a: Captured | None, b: Captured | None, side: str, run: effects.Run, aside: set) -> bool:
    if a is None or b is None:
        return True
    ka, kb = a.outcome.get("kind"), b.outcome.get("kind")
    if "limit" in (ka, kb):
        return True  # a limit is never a result: not a sign that the statement's effects change
    if ka != kb:
        return False
    if ka == "error":
        return error_class(a.outcome.get("error", "")) == error_class(b.outcome.get("error", ""))
    if ka != "value":
        return True
    return _digest(_project(_facets(a, side, run), aside)) == _digest(_project(_facets(b, side, run), aside))


def _compare(a: Captured, b: Captured, run: effects.Run, aside: set, rules: Any) -> tuple[list, list, dict]:
    fa, fb = _project(_facets(a, "source", run), aside), _project(_facets(b, "target", run), aside)
    strict, loose = [], []
    counts: collections.Counter = collections.Counter()
    for tn in sorted(set(fa) | set(fb)):
        ta, tb = fa.get(tn), fb.get(tn)
        if ta is None or tb is None:
            t, side = (ta, "source") if tb is None else (tb, "target")
            d = {"what": "a table written on the %s only" % side, "table": tn,
                 "rows": {op: len(t[op]) for op in ("inserted", "updated", "deleted")},
                 "example": effects._first_change(t)}
            strict.append(d)
            loose.append(d)
            continue
        na = [c[0].lower() for c in ta["columns"]]
        nb = [c[0].lower() for c in tb["columns"]]
        common = [n for n in na if n in nb]
        ca = [("change", "text")] + [ta["columns"][na.index(n)] for n in common]
        cb = [("change", "text")] + [tb["columns"][nb.index(n)] for n in common]

        def rows_of(t: dict, names: list) -> list:
            ix = [names.index(n) for n in common]
            return [[op] + [r[i] for i in ix] for op in ("inserted", "updated", "deleted") for r in t[op]]
        s_, l_, n_ = effects._rows_diff(ca, rows_of(ta, na), cb, rows_of(tb, nb), rules,
                                        {"what": "changed rows", "table": tn})
        strict += s_
        loose += l_
        counts.update(n_)
    return strict, loose, dict(counts)


def _judge(c: dict, runs: dict, run: effects.Run, aside: set, rules: Any) -> None:
    s1, t1 = runs.get((c["tid"], "source", 1)), runs.get((c["tid"], "target", 1))
    s2, t2 = runs.get((c["tid"], "source", 2)), runs.get((c["tid"], "target", 2))
    for cp in (s1, t1, s2, t2):  # a run made again after the server closed the connection: said in the call's note
        n = cp.outcome.get("first_try_lost") if cp is not None else ""
        if n and n not in (c.get("note") or ""):
            c["note"] = (c["note"] + "; " if c.get("note") else "") + n
    if s1 is None or t1 is None:  # the table and event was stopped: its statements kept running out of time
        c["source"] = _summary(s1, "source", run, aside) if s1 else {"not_called": timeouts.NOT_CALLED}
        c["target"] = _summary(t1, "target", run, aside) if t1 else {"not_called": timeouts.NOT_CALLED}
        made = s1 or t1
        c["outcome"] = "limit" if made is not None else timeouts.NOT_MADE
        c["_timed_out"] = made is not None and timeouts.ran_out_of_time(made.outcome)
        return
    c["source"], c["target"] = _summary(s1, "source", run, aside), _summary(t1, "target", run, aside)
    ks, kt = s1.outcome.get("kind"), t1.outcome.get("kind")
    c["_timed_out"] = timeouts.ran_out_of_time(s1.outcome) or timeouts.ran_out_of_time(t1.outcome)
    unstable = [side for side, a, b in (("source", s1, s2), ("target", t1, t2))
                if not _repeatable(a, b, side, run, aside)]
    if unstable:
        c["unstable"] = unstable
    if ks == "limit" or kt == "limit":
        c["outcome"] = "limit"
    elif ks == "error" and kt == "error":
        why = errors_differ(s1.outcome.get("error", ""), t1.outcome.get("error", ""))
        what = "a different error"
        if not why:  # upgrade mode: both failed, with different SQLSTATEs (the messages are not compared)
            why = functions.sqlstates_differ(getattr(run, "src", None), getattr(run, "tgt", None), s1.outcome.get("error", ""),
                                             t1.outcome.get("error", ""))
            what = "a different SQLSTATE"
        if why:
            c["outcome"] = "differs"
            c["differences"] = [{"what": what, "name": why, "source": s1.outcome.get("error", "")[:300],
                                 "target": t1.outcome.get("error", "")[:300]}]
        else:
            c["outcome"] = "error_both"
    elif ks == "error":
        c["outcome"] = "error_source"
    elif kt == "error":
        c["outcome"] = "error_target"
    else:
        strict, loose, counts = _compare(s1, t1, run, aside, rules)
        c["outcome"] = "differs" if strict else "same"
        if strict:
            c["differences"] = strict[:effects.MAX_SHOWN]
            if len(strict) > effects.MAX_SHOWN:
                c["more_differences"] = len(strict) - effects.MAX_SHOWN
        if strict and not loose:
            c["agrees_under"] = ", ".join(sorted(counts)) or "the rules in force"
        if counts:
            c["agree_counts"] = counts
    if unstable and c["outcome"] in ("error_source", "error_target"):
        side = "source" if c["outcome"] == "error_source" else "target"
        other = "target" if side == "source" else "source"
        mine = [runs.get((c["tid"], side, p)) for p in (1, 2)]
        theirs = [runs.get((c["tid"], other, p)) for p in (1, 2)]
        if all(x is not None and x.outcome.get("kind") == "error" for x in mine) and \
                all(x is not None and x.outcome.get("kind") == "value" for x in theirs):
            c["stable_difference"] = "error on the " + side


def compare_entry(run: effects.Run, src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, e: Entry,
                  rules: Any, on_statement: Callable[[str], None] | None = None) -> dict:
    """Run the statements of one table and event, twice on each side, and judge them (see the module text)."""
    t0 = time.time()
    update_of = sorted({c.lower() for t in e.s_trigs + e.t_trigs if fires_on(t, "UPDATE")
                        for c in (getattr(t, "columns", None) or [])})
    names = [c.name.lower() for c in scat.tables[e.skey].columns]
    read_cols = row_columns(e.s_trigs + e.t_trigs, e.event, names)
    kinds = {c.name.lower(): _kind(c, src.engine) for c in scat.tables[e.skey].columns}
    qualified = package_constants(scat.packages)[1] if scat.packages else {}
    literals = text_values(e.s_trigs + e.t_trigs, e.event, read_cols, kinds, qualified)
    sts, notes = statements(src, tgt, scat, tcat, e, update_of, read_cols, literals)
    runs: dict = {}
    stop = timeouts.Stopper("trigger %s" % e.name, run.timeout_s)
    order = functions.in_turns(sts, key=lambda st: st.kind)  # run in turns over the kinds of statement
    for pass_ in (1, 2):
        if pass_ == 2 and sts and not stop.stopped:
            time.sleep(effects.PASS_GAP_S)
        for s in order:
            for side, sql, tables in (("source", s.source_sql, e.s_tables), ("target", s.target_sql, e.t_tables)):
                if pass_ == 2 and (s.tid, side, 1) not in runs:
                    continue  # not run the first time: the table and event was stopped
                if pass_ == 2 and (runs[(s.tid, side, 1)].outcome.get("kind") == "limit" or
                                   runs[(s.tid, side, 1)].outcome.get("lost_connection")):
                    continue
                if stop.stopped:  # its statements kept running out of time: no further statement (`timeouts`)
                    if pass_ == 2:
                        stop.repeats_not_made += 1
                    continue
                runs[(s.tid, side, pass_)] = effects.again_if_lost(  # once more if the server closed the connection
                    lambda side=side, sql=sql, tables=tables, s=s: run.cap[side].run_statement(
                        "trigger %s: %s" % (e.name, s.label), sql, tables), side)
                stop.see(runs[(s.tid, side, pass_)].outcome)
        if on_statement is not None:
            on_statement(e.name)
    aside, why = _aside_columns(e, run, sts, runs)
    calls: list[dict] = []
    here: list = []  # of each statement that both sides took: the partitions in which it changed rows, on each side
    for s in sts:
        c = {"tid": s.tid, "origin": "statement", "values_from": s.kind, "values": [s.label],
             "source_sql": s.source_sql, "target_sql": s.target_sql}
        _judge(c, runs, run, aside, rules)
        calls.append(c)
        if c["outcome"] == "same":  # a row that an UPDATE moves to another partition fires no trigger for UPDATE there
            took = [{k for k, as_many in runs[(s.tid, side, 1)].partitions if as_many is (e.event == "UPDATE")} for side in ("source", "target")]
            here += [took] if all(took) else []
    pr = pair_triggers(e.s_trigs, e.t_trigs, e.event)
    rec: dict[str, Any] = {
        "kind": "trigger", "name": e.name, "table": e.table, "event": e.event.lower(), "compared_by": "statements",
        "source": "%s.%s" % (scat.tables[e.skey].schema, scat.tables[e.skey].name),
        "target": "%s.%s" % (tcat.tables[e.tkey].schema, tcat.tables[e.tkey].name),
        "triggers": {"source": [describe(t, "source") for t in e.s_trigs if fires_on(t, e.event)],
                     "target": [describe(t, "target") for t in e.t_trigs if fires_on(t, e.event)],
                     "disabled": [describe(t, side) for side, ts in (("source", e.s_trigs), ("target", e.t_trigs))
                                  for t in ts if not t.enabled and e.event in events_of(t)],
                     **pr},
        "tables_written": {"source": ["%s.%s" % (x.schema, x.name) for x in e.s_tables],
                           "target": ["%s.%s" % (x.schema, x.name) for x in e.t_tables]},
        "by_nature": {"outputs": [], "returned_columns": [], "columns": ["%s.%s" % x for x in sorted(aside)],
                      "why": dict(sorted(why.items()))},
        "notes": notes, "runs": len(runs), "calls_made": len(runs), "statements_run": len(sts),
        "statements_varied": sum(s.tid[0] in "vw" for s in sts), "columns_read": read_cols}
    not_made = sum(c["outcome"] == timeouts.NOT_MADE for c in calls)
    stopped = stop.record(not_made, "statements")
    if stopped:  # statements_run counts those run; the others are in the list of calls, outcome not_made_time_limit
        rec[timeouts.FIELD] = stopped
        rec["statements_run"] = len(sts) - not_made
    one = [x for x in ("source", "target") if not rec["triggers"][x]]
    if one:
        has = "target" if one[0] == "source" else "source"
        rec["one_sided"] = "no trigger on the %s fires on %s for this table: the triggers of the %s only take part" % (
            one[0], e.event, has)
        rec["one_side_only"] = {"side": has, "triggers": sorted(t["name"] for t in rec["triggers"][has])}
    elif pr["source_only"] or pr["target_only"]:
        rec["more_on_one_side"] = "both sides have triggers on %s, but %s without a counterpart of the same timing and " \
            "level: compared by their effects together" % (e.event, "; ".join(
                x for x in ("source: " + ", ".join(pr["source_only"]) if pr["source_only"] else "",
                            "target: " + ", ".join(pr["target_only"]) if pr["target_only"] else "") if x))
    if here:
        rec["_partitions"] = here
    _verdict(rec, calls, t0, rules, run.timeout_s)
    return rec


def _verdict(rec: dict, calls: list, t0: float, rules: Any, timeout_s: int = 0) -> None:
    def reading(cs: list) -> dict:
        out: dict[str, Any] = {}
        counted = [c for c in cs if not c.get("unstable") or c.get("stable_difference")]
        unstable = [c for c in cs if c.get("unstable")]
        differ = [c for c in counted if c["outcome"] == "differs"]
        one = [c for c in counted if c["outcome"] in ("error_source", "error_target")]
        same = [c for c in counted if c["outcome"] == "same"]
        both = [c for c in counted if c["outcome"] == "error_both"]
        out["ways"] = []
        if differ:
            out["ways"].append({"way": "different effects", "calls": len(differ)})
        if one:
            out["ways"].append({"way": "error on one side", "calls": len(one)})
        out["evidence"] = {"differing_calls": [_shown(c) for c in differ[:3]],
                           "one_sided_errors": [_shown(c) for c in one[:3]]}
        tail = ""
        if unstable:
            tail = "; %s not repeatable on one side (two runs differ otherwise than in what is set " \
                   "aside), not counted" % functions.calls_text(
                       len([c for c in unstable if not c.get("stable_difference")]), "statement")
        named = (rec.get("by_nature") or {}).get("columns", [])
        if named:
            tail += "; values by nature compared only as set or changed: %s" % ", ".join(named[:12])
        if rec.get("more_on_one_side"):
            tail += "; " + rec["more_on_one_side"]
        stop_tail = timeouts.not_made_text(rec, "statements")
        not_equal = differ + one
        if not_equal and all(functions.at_number_edges(c) for c in not_equal):
            # every statement not in agreement writes a number at the edges of the engines' number types (L2)
            out["differs_only_at_number_edges"] = True
            tail += "; in the statements run, only statements that write a number at the edges of the engines' " \
                    "number types differ"
        edges_aside = sum(c["outcome"] == tolerance.EDGES_ASIDE for c in cs)
        if edges_aside:
            tail += functions.edges_aside_text(edges_aside, "statement")
        listed = [c for c in cs if c["outcome"] not in (timeouts.NOT_MADE, tolerance.EDGES_ASIDE)]
        if differ:
            what = collections.Counter(d["what"] for c in differ for d in c.get("differences", []))
            out.update(verdict=DIFFERENT_EFFECTS, reason="%d of %d statements differ (%s)%s%s%s" % (
                len(differ), len(listed), ", ".join("%s %d" % kv for kv in sorted(what.items())),
                ("; %s fail%s on one side only" % (functions.n_more(len(one)), "s" if len(one) == 1 else "")) if one
                else "", tail, stop_tail))
        elif one:
            c = one[0]
            side = "source" if c["outcome"] == "error_source" else "target"
            out.update(verdict=ERROR1, reason="%s on one side only; e.g. the %s: %s%s%s" % (
                functions.fail_text(len(one), "statement"), side, str((c[side] or {}).get("error", ""))[:200], tail, stop_tail))
        elif unstable and not same and not both:
            out.update(verdict=UNDEFINED, reason="every statement gave another result when run again on the same "
                       "side%s%s" % (tail, stop_tail))
        elif both and not same:  # no statement was taken, whatever refused it: the server or the trigger's own RAISE
            out["every_statement_failed"] = len(both)
            out["refused_with"] = str((both[0].get("target") or both[0].get("source") or {}).get("error", "")).split("\n")[0][:200]
            out["failed_alike"] = all(str((c.get("source") or {}).get("error", "")).split("\n")[0] == str((c.get(
                "target") or {}).get("error", "")).split("\n")[0] for c in both)
            out.update(verdict=CANNOT, reason=functions.both_failed_text([tuple(str((c.get(x) or {}).get(
                "error", "")) for x in ("source", "target")) for c in both], noun="", call="statement") +
                "; what stands behind the refusal was never run" + tail + stop_tail)
        elif same or both:
            nl = sum(c["outcome"] == "limit" for c in cs)
            out.update(verdict=NO_DIFFERENCE_STATEMENTS, n=len(same) + len(both),
                       reason="%s: %d with no difference found in their effects, %d failed on both sides%s%s%s" % (
                           functions.calls_text(len(same) + len(both), "statement"), len(same), len(both),
                           ("; %s reached a limit and %s not counted" % (functions.n_more(nl), functions.is_are(nl)))
                           if nl else "", tail, stop_tail))
        elif unstable:
            out.update(verdict=UNDEFINED, reason="the statements that ran gave another result when run again%s%s" % (
                tail, stop_tail))
        else:
            limits = [c for c in cs if c["outcome"] == "limit"]
            timed = [c for c in limits if c.get("_timed_out")]
            if timed and (rec.get(timeouts.FIELD) or len(timed) == len(limits)):
                why = timeouts.cannot_tell_reason(rec, len(timed), timeout_s, "statements")
                if len(timed) < len(limits):
                    why += "; %d more reached another limit" % (len(limits) - len(timed))
            elif limits:
                why = "a limit was reached on every statement" + stop_tail
            elif edges_aside:
                why = "every statement that could be judged was set aside under the rule %s" % tolerance.EDGES
            else:
                why = "no statement was made: %s" % ("; ".join(rec.get("notes") or []) or "nothing to run")
            out.update(verdict=CANNOT, reason=why + tail)
        out["verdict_text"] = text(out["verdict"], out.get("n", 0))
        found = [c for c in counted if c["outcome"] in fingerprint.FOUND]
        if out["verdict"] in DIFFERS:
            out["fingerprint"] = fingerprint.of_calls([_shown(c) for c in found])
        os_ = rec.get("one_side_only")
        if os_:
            # a trigger on one side only is a difference of its own, whatever the statements showed
            other = "target" if os_["side"] == "source" else "source"
            out["reason"] = "ONE SIDE ONLY: a trigger on the %s (%s) and none on the %s fires on %s for this table; " \
                "the statements run on both sides gave %s: %s" % (os_["side"], ", ".join(os_["triggers"]), other,
                                                                 rec.get("event", "").upper(), out["verdict_text"],
                                                                 out["reason"])
            out["ways"] = [{"way": "a trigger on one side only", "side": os_["side"]}] + out["ways"]
            items = [fingerprint._canon(["one side only", os_["side"], os_["triggers"]])] + \
                [fingerprint.call_item(_shown(c)) for c in found]
            out["fingerprint"] = {"sha256": fingerprint._digest(items), "items": len(items),
                                  "of": "the triggers on one side only and the statements not in agreement"}
            out["verdict"], out["verdict_text"] = ONE_SIDE_ONLY, ONE_SIDE_ONLY
            out.pop("n", None)
        return out

    rec["calls"] = [_shown(c) for c in calls]
    rec["outcomes"] = dict(collections.Counter(c["outcome"] for c in calls))
    rec["calls_by_origin"] = dict(collections.Counter(c["values_from"] for c in calls
                                                      if c["outcome"] != timeouts.NOT_MADE))
    strict = reading(calls)
    for f in functions.FLAGS:
        rec.pop(f, None)
    rec.update(strict)
    rec["seconds"] = round(time.time() - t0, 2)
    tolerance.mark_strict(rec)
    for f in functions.FLAGS:
        if strict.get(f):
            rec["strict"][f] = True
    if rules is None or not rules.active:
        return
    effects.loose_reading(rec, calls, strict, rules, reading, "statement")


def told_by_parents(objects: list, entries: list) -> None:
    """PostgreSQL copies a partitioned table's row trigger for each partition. Where every statement on a partition failed
    (its new keys fall into another one), and all triggers that fire there are such copies on both sides, of a table whose
    own entry has a statement that both sides took without a difference and that changed rows of this partition on both (a
    WHEN may be true in one partition only), they were compared there: said in both entries.
    Not where one of the statements failed with another error on the other side."""
    done, at = {o["name"]: o for o in objects}, {(e.skey, e.tkey, e.event): e for e in entries}
    for e in entries:
        o, up = done.get(e.name, {}), e
        while up is not None and o.get("every_statement_failed") and o.get("failed_alike"):
            of = [{t.parent for t in trigs if fires_on(t, e.event)} for trigs in (up.s_trigs, up.t_trigs)]
            up = at.get((*[x.pop() if len(x) == 1 else () for x in of], e.event))
            p = done.get(up.name, {}) if up is not None else {}
            if p.get("verdict") == NO_DIFFERENCE_STATEMENTS and any(e.skey in a and e.tkey in b for a, b in p.get("_partitions", ())):
                del o["every_statement_failed"]
                o["compared_on"] = p["name"]
                o["reason"] += "; its triggers are the server's copies of those that %s compares" % p["name"]
                p.setdefault("same_on_partitions", []).append(o["name"])
    for o in objects:
        o.pop("_partitions", None)


def _shown(c: dict) -> dict:
    return effects._shown(c)


__all__ = ["plan", "compare_entry", "pair_triggers", "statements", "Entry", "Plan", "error_class", "errors_differ",
           "SAMPLE_ROWS", "OTHER_COLUMNS", "MAX_COLUMN_UPDATES"]
