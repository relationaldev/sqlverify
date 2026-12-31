"""Scalar functions that change no data, called on both sides with the same arguments.

Which functions (decided from the catalogs and the sources, before any call):
  1. a function of the source exists under the same name (case ignored) with the same number of parameters on the
     target; among overloads, the pair whose parameter kinds (number, text, date, boolean) agree in most positions,
     the first on a tie;
  2. it returns a single value on both sides (no set, record, table, cursor or void; no OUT parameter);
  3. it changes no data and runs no dynamic SQL, read from its source on both sides (`sources.closure`); on an Oracle
     source it also reaches no code outside the application that is not known to change no data (`builtins`:
     default deny);
  3b. it takes and returns no BOOLEAN on a server whose SQL cannot pass one (Oracle before 23ai);
  4. the source version is valid (compiles);
  5. it reads no catalog of its engine (`sources.catalog_closure`: Oracle's dictionary views such as USER_CONSTRAINTS
     or V$SESSION, PostgreSQL's catalog relations such as pg_class and the views of information_schema, SQL Server's
     sys and INFORMATION_SCHEMA, Db2's SYSCAT and SYSIBM; a name qualified with pg_catalog, such as
     OPERATOR(pg_catalog.||), reads no catalog): the two engines do not hold their catalogs alike, so such a function
     is left out as not comparable, with the catalog named; in upgrade mode as well, with a reason of its own
     (`catalog_reason`).
An aggregate or a window function of the source (PostgreSQL) is never called alone: each is listed as left out with
the reason (`_aggregates`).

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
(`sources.compared_constants`; a number also one below and one above; on an Oracle source a package constant whose
value is one literal counts as that literal: `literal_text`); NULL; then by the parameter's kind:
  number: 1, 0, -1, 0.5, 1000000, 2147483647, 123.4567890123456789012345678, and 999999937 for a name ending in "id";
  text: '', ' ', the parameter's first value followed by three blanks, a string of 300 characters, 'NOWHERE-ID';
  date: 2021-06-15 13:45:30 (a time of day), 2021-06-15 (midnight), 2021-01-31 (a month end), 2024-02-29,
  1850-06-15 (before 1900), 2999-12-31 23:59:59 (far in the future);
  boolean: true, false;
and, for a text parameter that either side's text hands to an XML parser or constructor (`sources.xml_parsed`:
XMLTYPE, XMLPARSE, ::xml, CAST AS XML), the small well-formed documents XML_DOCS, in that order;
and, for a number parameter whose target type is an integer type narrower than the source's (a NUMBER that became
bigint), the smallest and the largest value of the target's type (`integer_edges`: two values, which fit both sides).
No tuple holding a number of more than MAX_NUMBER_DIGITS (38) significant digits is called: the two engines cannot
both hold it (Oracle would receive it rounded), so the two sides would be called with different values. No tuple
holding an argument that does not fit its parameter on either side (`Engine.fits`: a fraction for a bigint, a
number out of an integer type's range, a text that is no value of the type) is called either: the call is listed
with the outcome not_fit, is not a difference, and a narrowing by the port (the target refuses what the source takes)
is reported once per parameter (`narrowing`). A date or timestamp argument is passed only when both engines, given
the literal the verifier writes, hand back the same instant (`instant_problems`, `Engine.received`).
Derived tuples, beyond MAX_CALLS, from the derived sources (DERIVED_SOURCES, each at most MAX_PER_SOURCE calls of its
own; `_derived`, `lengths`, `scales`, NUMBER_EDGES): for a text parameter, values built around the
pieces of text the sources search for, split at, compare with or replace, and pairs for a parameter that a source
wraps in literals to search another; for a date parameter, days of the data as they stand and at midnight.
Tuples (`build_tuples`): the data tuples, then every combination of the values tried when there are at most GRID_MAX,
else each parameter at each of its values with the others from a base tuple (the first data tuple, then the next
while fewer than MIN_CALLS tuples are made; without data each parameter's first value), and the tuples in which
every parameter takes the j-th value of its kind (all NULL, all empty strings, ...). At most MAX_CALLS tuples. While
fewer than MIN_CALLS tuples are made, each parameter in turn takes further values of its kind (MORE).

Calls: one statement per call and side, inside a transaction rolled back right after the fetch, with a time limit;
every tuple is called twice, the second time after the first pass over all the function's tuples (a side whose first
call reached the time limit is not called again); for a function whose text reaches a clock or a random value
(`clock`), the second pass starts more than a second (SECOND_PASS_GAP_S) after the first ended, so that a clock of
whole seconds has moved between the two calls of every tuple. A tuple whose two calls give different results on one side makes
the function UNDEFINED ON THIS DATA (the clock, a random value).
Per call: same, differs (values differ; NULL against a value differs), not comparable (types that cannot hold the
same value), error on one side, error on both, limit; too long (set aside, not compared: one side failed at the return
of a character result longer than its SQL returns, which the other side returned, `Engine.return_too_long`).
Each tuple and call carries its origin (`values_from`, ORIGINS): from the data; from the data at midnight or another
time of day; built around a literal of the function's text; a fixed value of the tool (or proposed, in the model
mode). A call is labelled by the first of these that one of its arguments has.
Verdict per function: UNDEFINED ON THIS DATA, else DIFFERENT (a call differs), else SHAPE (only not comparable),
else ERROR ON ONE SIDE (a call fails on one side only), else NO DIFFERENCE IN n CALLS (n calls returned the same
value on both sides or raised an error on both, at least one returned a value), else CANNOT TELL (also when every
call judged was set aside as too long). Every call made is listed in the record ("calls"), whatever the verdict. A
function that differs and whose every call not in agreement (values that differ, an error on one side) passes an
empty string is flagged (differs_only_with_empty_string): in the calls made, only calls that pass an empty string
differ; values never tried may still differ.
When a function's result changes between the two calls of a tuple, a call whose two reads both show the same one-sided
outcome (an error on the same one side, or NULL on the same one side, the other side returning a value both times:
`stable_difference`) is still a difference: the function is DIFFERENT or ERROR ON ONE SIDE on those calls alone,
with a note that its values are otherwise not repeatable (`not_repeatable`); it is UNDEFINED ON THIS DATA only when
no call shows such a stable difference.
A function whose text reaches a clock or a random value (`clock`, FnPair.volatile) is variable by nature
(`variable_by_nature` on the record), even when its two reads agree (a value of the current minute, read twice
within one minute): its verdict is what its calls show, with a note in its reason; its calls with a stable one-sided
outcome are marked as above, and its fingerprint holds only those calls, never its values (`fingerprint`).
"""
from __future__ import annotations

import collections
import decimal
import itertools
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import clock, fingerprint, lengths, scales, tolerance, unusual
from .compare import REL_TOL, comparable, enum_labels_differ, normalize, not_comparable_text, type_family, \
    values_equal
from .engines.base import Catalog, Engine, Function, Result, log
from .kinds import is_integer_type, kind
from .match import match_key, pair
from .builtins import unit_reasons
from .pg_builtins import reads_views, unit_reasons as pg_unit_reasons
from .sources import (MAX_LITERALS, Units, all_literals, call_site_selects, clean, catalog_closure, closure, compared_constants,
                      search_literals, stem_names, strip_comments, words, wrappings, xml_parsed)
from .plsql import package_constants, with_constants
from .values import dec, plain_text
from .verdicts import CANNOT, DIFFERENT, DIFFERS, ERROR1, NO_DIFFERENCE, SHAPE, UNDEFINED, text
from .timeouts import NOT_MADE, Stopper, again_if_lost, ran_out_of_time
from . import timeouts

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
# Where a call's arguments come from (`values_from` of each tuple and call), most chosen first: a call is labelled by
# the first of these that one of its arguments has
ORIGIN_TOOL = "a fixed value of the tool"
ORIGIN_LITERAL = "built around a literal of the function's text"  # pieces of LIKE patterns and regular expressions too
ORIGIN_DATA_DAY = "from the data at midnight or another time of day"
ORIGIN_DATA = "from the data"
ORIGIN_LENGTH = "text at a declared or boundary length"  # `lengths`: N, N + 1 and two-byte text, 4000, 32767, ...
ORIGIN_NUMBER = "a number inside a compared range, at a declared scale or with long decimals"  # `scales`
ORIGIN_UNUSUAL = "an unusual value for what the text does with it"  # `unusual`: negative intervals, formats, Unicode
ORIGIN_EDGE = "a number at the edges of the engines' number types"  # NUMBER_EDGES
ORIGIN_PROPOSED = "proposed"
ORIGIN_NONE = "no arguments"  # a function without parameters
# PostgreSQL: an array parameter's arrays of one, two and three elements, an enum parameter's labels (`_type_tuples`)
ORIGIN_ARRAY = "an array of one, two or three elements, of values its element type gets (or keys of the data)"
ORIGIN_ENUM = "a label of the parameter's enum type"
ORIGINS = (ORIGIN_LENGTH, ORIGIN_UNUSUAL, ORIGIN_NUMBER, ORIGIN_EDGE, ORIGIN_TOOL, ORIGIN_LITERAL, ORIGIN_DATA_DAY, ORIGIN_DATA,
           ORIGIN_ARRAY, ORIGIN_ENUM)  # the last two: a call of `_type_tuples` holds no other origin
# numbers at the edges of the engines' number types (ORIGIN_EDGE), a further source of values for numeric parameters,
# in this order: 1E126 and 1E-131, beyond what Oracle's NUMBER holds (where a side's type cannot hold them they are
# listed as not made and take no call), then the largest and smallest magnitudes NUMBER holds (38 nines times 10^88,
# just under 1E126; and 1E-130), the digit edges 1E40, 1E125, 1E39, 1E38 and 1E-40; each positive, then negative. Each value has at most 38 significant digits (`both_hold` passes it). A value that the
# parameter's type on either side cannot hold or be given (beyond Oracle's NUMBER, an integer type, a real: the
# engines' `fits`) is not a value of the routine's domain: the call is listed as not made (not_fit), never made.
NUMBER_MAX = "9." + "9" * 37 + "e125"  # the largest magnitude Oracle's NUMBER holds
NUMBER_EDGES = [(v, lab) for x, lab in (
    ("1e126", "beyond the largest number Oracle's NUMBER holds"),
    ("1e-131", "below the smallest positive number Oracle's NUMBER holds"),
    (NUMBER_MAX, "the largest number Oracle's NUMBER holds"),
    ("1e-130", "the smallest positive number Oracle's NUMBER holds"),
    ("1e40", "41 whole digits, beyond 38"),
    ("1e125", "the largest power of ten Oracle's NUMBER holds"),
    ("1e39", "40 whole digits, beyond 38"),
    ("1e38", "39 whole digits, beyond 38"),
    ("1e-40", "40 decimals")) for v, lab in (
        (x, lab), ("-" + x, "the negative of %s, %s" % (x, lab)))]
MAX_EDGES_PER_TABLE_EVENT = 2  # trigger statements with such numbers, per table and event (`triggers.statements`)
# the flag differs_only_at_number_edges, in words: a statement about the calls made, not about the function
EDGES_ONLY = "in the calls made, only calls that pass a number at the edges of the engines' number types differ"
# integer types and the values they hold (None: no bound); a NUMBER is not an integer type
INTEGER_RANGE = {t: (-(2 ** (b - 1)), 2 ** (b - 1) - 1) for ts, b in (
    (("smallint", "int2"), 16), (("integer", "int", "int4", "pls_integer", "binary_integer", "simple_integer"), 32),
    (("bigint", "int8"), 64)) for t in ts}
INTEGER_RANGE.update({"tinyint": (0, 255), "natural": (0, 2 ** 31 - 1), "naturaln": (0, 2 ** 31 - 1),
                      "positive": (1, 2 ** 31 - 1), "positiven": (1, 2 ** 31 - 1)})
SET_ASIDE = "too_long"  # the outcome of a call set aside: one side's result is longer than its SQL returns
# for a text parameter the function parses as XML (`xml_parameters`): small well-formed documents, in this order
XML_DOCS = ["<a/>", "<a>1</a>", '<r k="v"><a>1</a><b>2</b></r>']
XML_LABEL = "a small well-formed XML document (the function parses this parameter as XML)"
# the flag differs_only_with_empty_string, in words: a statement about the calls made, not about the function
EMPTY_ONLY = "in the calls made, only calls that pass an empty string differ"
# the derived sources of values: each makes at most MAX_PER_SOURCE calls of its own, on top of the calls from the data
# and the tool's fixed values and never taken from another source; a value that does not fit (not_fit) or repeats a
# call counts against nothing, the source's next value takes its place (`build_tuples`, `effects.choose_tuples`)
SOURCE_LITERAL = "literal"  # values built around the pieces of text the texts search for (`_derived`)
SOURCE_DAYS = "days"  # days of the data, as they stand and at midnight (`_derived`)
SOURCE_LENGTH = "length"  # text at declared or boundary lengths (`lengths`)
SOURCE_NUMBER = "number"  # numbers inside ranges, at a declared scale or with long decimals (`scales`)
SOURCE_EDGE = "number edge"  # numbers at the edges of the engines' number types (NUMBER_EDGES)
DERIVED_SOURCES = (SOURCE_LITERAL, SOURCE_DAYS, SOURCE_LENGTH, SOURCE_NUMBER, SOURCE_EDGE)
# unusual values for what the text does with a parameter (`unusual`): a source with a budget of its own
# (unusual.MAX_UNUSUAL), made after the others and taking no call from them; not one of DERIVED_SOURCES, whose bounds
# and order are unchanged
SOURCE_UNUSUAL = "unusual value"
# PostgreSQL's array and enum parameters (`_type_tuples`): two more sources with budgets of their own, made after the
# unusual values and taking no call from any other source
SOURCE_ARRAY = "array value"
SOURCE_ENUM = "enum label"
MAX_ARRAY_CALLS = 6  # calls with a non-empty array per routine: one, two and three elements, of keys and of values
MAX_ENUM_CALLS = 12  # calls with a label of an enum (or NULL) per routine
# the constants the texts compare a parameter with, beyond the first MAX_CONSTANTS of each side: made last, on top of every
# other call, the same ones on both sides, until one side has spent CONSTANT_SECONDS on their first calls (each is made
# twice). What is left is named (`constants_not_tried`), and the run is not clean for sign-off
SOURCE_CONSTANT = "constant"
MAX_CONSTANT_CALLS = 240
CONSTANT_SECONDS = 2.5
JSON_DOCS = ["{}", '{"a": 1}', "[1, 2]"]  # elements of a json or jsonb array (a type that gets no value of its own)
MAX_PER_SOURCE = 12  # calls each derived source makes at most, per routine compared by its effects
MAX_DERIVED = MAX_PER_SOURCE * len(DERIVED_SOURCES)  # 60: the derived calls of such a routine at most, all sources
# a function compared by its values (and a routine compared by its outputs or rows): each derived source keeps the
# whole bound the derived sources shared before they had bounds of their own (60), so that none gives up a call
MAX_PER_SOURCE_FUNCTION = 60
DATE_SAMPLE = 4  # days taken from the data for a date parameter, besides the earliest and the latest
NOT_FIT = "not_fit"  # the outcome of a call not made: an argument does not fit a parameter
SECOND_PASS_GAP_S = 1.1  # seconds between the first and the second pass of a function that reaches a clock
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
    package: str = ""  # a routine of an Oracle package: the package's name
    paired_by: str = ""  # how the counterpart was found (a package routine)
    state: list = field(default_factory=list)  # the package variables it reads or sets
    reset_source_state: bool = False  # reset the source's package state before every call
    src_tables: set | None = None  # tables a package routine reaches (by the words of the texts it reaches)
    rules: Any = None  # tolerance.Rules in force (the acceptance file), None for the strict reading only
    volatile: bool = False  # its text reaches a clock or a random value (`clock`): the second calls wait a second
    clock_note: str = ""  # an Oracle package routine: what on its way reaches a clock (`packages.ClockReach`)
    stopper: Any = None  # its calls that ran out of time (`timeouts.Stopper`), over the whole run: made by run_calls
    state_read: dict = field(default_factory=dict)  # package variables it reads that only another routine sets (J3)


def _single_value(fn: Function, engine: str) -> str:
    """'' when the function returns one value through IN parameters only, else why not."""
    if any(p.mode not in ("IN", "i") for p in fn.params) or any(m not in ("i", "v") for m in getattr(fn, "modes", [])):
        return "has OUT parameters"
    if engine == "oracle" and fn.returns.upper() not in ORA_SCALAR:
        return "returns %s" % (fn.returns or "nothing")
    if engine == "postgres" and (fn.returns_set or fn.returns in PG_NOT_SINGLE or fn.returns.startswith("TABLE")):
        return "returns %s%s" % ("SETOF " if fn.returns_set else "", fn.returns)
    if engine == "mssql" and fn.returns.lower() == "table":
        return "returns a table"
    return ""


def boolean_reason(fn: Function, eng: Engine) -> str:
    """'' unless the function takes or returns BOOLEAN on a server whose SQL cannot pass it (Oracle before 23ai)."""
    note = getattr(eng, "boolean_note", None)
    if note is None:
        return ""
    for where, t in [("parameter %s" % p.name, p.type) for p in fn.params] + [("the result", fn.returns)]:
        if kind(t, eng.engine) == "boolean":
            return "a PL/SQL-only type on this server: BOOLEAN (%s); %s" % (where, note)
    return ""


def is_upgrade(src: Engine, tgt: Engine) -> bool:
    """Upgrade mode: PostgreSQL on both sides (one major version against another, the same code and rows)."""
    return src.engine == "postgres" and tgt.engine == "postgres"


def refused(*engines: Engine) -> bool:
    """Whether a read-only PostgreSQL side (the source of upgrade mode; the target too without the door) refused a
    write since the caller last cleared its refusals (`runner._refused`, before every object): no further call of
    the object is made on either side."""
    return any(getattr(e, "refusals", None) for e in engines)


_PG_ERROR_CLASS = re.compile(r"^([A-Z][A-Za-z_]*): ")
# SQLSTATE classes that tell of the run, not of the code: 08 connection, 53 insufficient resources, 57 operator
# intervention (57014 a statement time limit); an error of these classes on either side is never a difference
_NOT_BEHAVIOUR = {"08", "53", "57"}


def sqlstate_of(error: str) -> str:
    """The SQLSTATE of an error a PostgreSQL server raised, as the tool records it ("UndefinedFunction: function ...
    does not exist ...": the class psycopg gives each SQLSTATE, `PostgresEngine._execute`); '' when the text names no
    class of a SQLSTATE (a limit, a lost connection, a message of the tool)."""
    m = _PG_ERROR_CLASS.match(str(error or ""))
    if not m:
        return ""
    try:
        from psycopg import errors as pg_errors
    except ImportError:
        return ""
    cls = getattr(pg_errors, m.group(1), None)
    state = getattr(cls, "sqlstate", None) if isinstance(cls, type) else None
    return state if isinstance(state, str) and len(state) == 5 else ""


def sqlstates_differ(src: Engine, tgt: Engine, a: str, b: str) -> str:
    """Upgrade mode only (the same engine on both sides, whose SQLSTATEs are comparable): when a call failed on both
    sides with different SQLSTATEs, what differs ("SQLSTATE 22023 on the source, 23001 on the target"); '' otherwise,
    and always '' for other engine pairs. The messages' text is not compared."""
    if src is None or tgt is None or not is_upgrade(src, tgt):
        return ""
    sa, sb = sqlstate_of(a), sqlstate_of(b)
    if sa[:2] in _NOT_BEHAVIOUR or sb[:2] in _NOT_BEHAVIOUR:  # a time limit, a lost connection, a lack of resources
        return ""
    if sa and sb and sa != sb:
        return "SQLSTATE %s on the source, %s on the target" % (sa, sb)
    return ""


def _arg_types(f: Function) -> list[str]:
    return [p.type.lower() for p in f.params]


DATA_CHANGE = r"INSERT|UPDATE|DELETE|MERGE|TRUNCATE|sequence|COMMIT|ROLLBACK|autonomous|DDL"


def change_reason(rs: list[str], rt: list[str], upgrade: bool = False) -> str:
    """The reason a function is left out, from the reasons found on the source (rs) and the target (rt): dynamic SQL
    only; whether it changes data is unknown (every reason is a call whose effect cannot be read); or changes
    data. upgrade (a PostgreSQL source): reasons none of which is a change of data or dynamic SQL are "not called on
    a PostgreSQL source (default deny)" (`pg_builtins`)."""
    every = rs + rt
    if upgrade and not any(re.search(DATA_CHANGE + "|dynamic SQL", x) for x in every):
        parts = (["source: " + "; ".join(rs)] if rs else []) + (["target: " + "; ".join(rt)] if rt else [])
        return "not called on a PostgreSQL source (default deny): " + "; ".join(parts)
    dyn_only = all("dynamic SQL" in x or "DBMS_SQL" in x for x in every) and not any(
        re.search(r"INSERT|UPDATE|DELETE|MERGE|TRUNCATE|sequence|COMMIT|ROLLBACK|autonomous|DDL|outside the call|"
                  r"unknown", x) for x in every)
    unknown = all("unknown" in x for x in every)
    parts = (["source: " + "; ".join(rs)] if rs else []) + (["target: " + "; ".join(rt)] if rt else [])
    return ("dynamic SQL: " if dyn_only else "whether it changes data is unknown: " if unknown
            else "changes data: ") + "; ".join(parts)


UPGRADE_CATALOG = "not comparable: reads PostgreSQL's own catalog, which two servers do not hold alike (the " \
                  "identifiers of the objects, and from one major version to another the catalog's columns and " \
                  "PostgreSQL's own objects): "


def catalog_reason(parts: str, upgrade: bool = False) -> str:
    """The reason a routine that reads its engine's own catalog is left out (parts: 'source: ...; target: ...').
    Upgrade mode keeps it left out too: the two catalogs are PostgreSQL's on both sides, yet they hold other object
    identifiers, and another major version has other catalog columns and other objects of its own."""
    if upgrade:
        return UPGRADE_CATALOG + parts
    return "not comparable: reads the engine's own catalog, which the two engines do not hold alike: " + parts


AGGREGATE_REASON = {
    "aggregate": "an aggregate (CREATE AGGREGATE): computed over rows, never called with values alone; this version "
                 "does not compare aggregates",
    "window": "a window function: computed over the rows of a window, never called with values alone; this version "
              "does not compare window functions"}


def _aggregates(scat: Catalog, tcat: Catalog, left_out: dict, taken: set) -> None:
    """Every aggregate and window function of the schemas read on the source (PostgreSQL: pg_proc.prokind 'a' and
    'w'; the catalog's other kinds are functions and procedures) is listed as left out, with the reason, never
    silently absent: by its name, with its argument types when the name has more than one such routine or is a
    function's name too; 'not on the target' added when the target has no routine of that name and kind."""
    on_target = {(f.schema.lower(), f.name.lower(), f.kind) for f in tcat.functions}
    by_name: dict[tuple, list[Function]] = collections.defaultdict(list)
    for f in scat.functions:
        if f.kind in AGGREGATE_REASON:
            by_name[(f.schema.lower(), f.name.lower())].append(f)
    many_schemas = len(scat.schemas) > 1
    for (sch, name), fs in sorted(by_name.items()):
        base = "%s.%s" % (sch, name) if many_schemas else name
        for f in fs:
            m = base
            if len(fs) > 1 or m in left_out or m in taken:
                m = "%s(%s)" % (base, ", ".join(_arg_types(f)))
            why = AGGREGATE_REASON[f.kind]
            if (sch, name, f.kind) not in on_target:
                why += "; not on the target"
            left_out[m] = why


def closures(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog) -> tuple[dict, dict]:
    """The reasons of every unit of each side, by its key (`sources.Units`: the lower-case name; `schema.name` on
    PostgreSQL when two schemas read hold the name), to any depth (`sources.closure`, a call read where the name stands
    in call position: `sources.Units.calls`): what changes data, runs DDL or dynamic SQL, and (an Oracle source; a
    PostgreSQL source of upgrade mode) the calls outside the application (default deny). A PostgreSQL unit holds every
    routine of its name in its schema, its overloads together."""
    extra = unit_reasons(scat) if src.engine == "oracle" else pg_unit_reasons(scat) if is_upgrade(src, tgt) else None
    for n, rs in reads_views(scat, src.engine).items():
        extra = extra or {}
        extra[n] = extra.get(n, []) + rs
    t_extra = target_reasons(tcat, tgt.engine)
    return closure(scat, src.engine, extra), closure(tcat, tgt.engine, t_extra)


def target_reasons(tcat: Catalog, engine: str) -> dict[str, list[str]]:
    """Per unit of a PostgreSQL target (`sources.Units`): what it reaches that is not read (`pg_builtins.Resolver`, the
    target's rule), and the views it reads that run code that must not run. Nothing for another engine."""
    if engine != "postgres":
        return {}
    out = pg_unit_reasons(tcat, target=True)
    for n, rs in reads_views(tcat, engine).items():
        out[n] = out.get(n, []) + rs
    return out


NO_DOOR_TAIL = "compared by its effects only with --compare-effects, --source-is-a-copy and --target-is-a-copy, " \
    "which were not all given"
# a transaction-level advisory lock (on the default deny's lists, `pg_builtins`): the routine is called, and says so
XACT_LOCK = re.compile(r"\bpg_(?:try_)?advisory_xact_lock(?:_shared)?\s*\(")
XACT_LOCK_NOTE = "takes a transaction-level advisory lock (pg_advisory_xact_lock or the like): called all the same, " \
                 "since the lock ends with the call's rolled-back transaction; a call that waits for a lock another " \
                 "session holds runs out of time (--call-timeout)"


def takes_xact_lock(texts: list[str]) -> bool:
    """Whether one of the texts (PostgreSQL texts, upgrade mode: comments removed, literals emptied) takes a
    transaction-level advisory lock."""
    return any(XACT_LOCK.search(clean(t or "", "postgres")) for t in texts)


def made_for_type_reason(fn: Function) -> str:
    """Why a routine that the server made for a type of the database (a constructor of a range or multirange type,
    made by CREATE TYPE ... AS RANGE: pg_depend 'i' on the type) is left out."""
    typ, what = fn.made_for_type  # type: ignore[attr-defined]
    return "made by the server for the %s type %s (a constructor that CREATE TYPE ... AS RANGE makes): not code of " \
           "the application; not compared" % (what, typ)


TRIGGER_FUNCTION = "a trigger function: never called alone; compared through its triggers (with the door)"


def trigger_function_reason(fn: Function, cat: Catalog) -> str:
    """Why a PostgreSQL trigger function (RETURNS trigger or event_trigger) is left out: it is never called alone. One
    that a trigger on a table of the compared schemas fires is compared through its triggers (with the door); one that
    no such trigger fires is compared nowhere, and the reason says so; an event trigger's is never compared (event
    triggers are not). The catalog's `trigger_functions` (`PostgresEngine.catalog`) tells which are fired; a catalog
    without it keeps the first reason."""
    key = (fn.schema.lower(), fn.name.lower())
    if (fn.returns or "").lower() == "event_trigger":
        used = getattr(cat, "event_trigger_functions", None)
        if used is not None and key not in used:
            return "an event trigger function that no event trigger of the database uses: never called alone, so " \
                   "it is not compared"
        return "an event trigger function: never called alone; event triggers (DDL) are not compared"
    used = getattr(cat, "trigger_functions", None)
    if used is not None and key not in used:
        return "a trigger function that no trigger of the compared schemas uses: never called alone and compared " \
               "through no trigger, so it is not compared"
    return TRIGGER_FUNCTION


def no_door_reason(rs: list[str], rt: list[str]) -> str:
    """Upgrade mode without the door: the reason a routine whose texts (its own, its overloads', every unit they name,
    to any depth: rs on the source, rt on the target) give any reason is never called on either side; '' when they
    give none. The two options are named only when every reason is a change of rows the door compares (INSERT,
    UPDATE, DELETE, MERGE), nothing else."""
    if not rs and not rt:
        return ""
    why = change_reason(rs, rt, True)
    plain = re.sub(r"\b(?:source|target|calls [\w$#]+)\b|INSERT|UPDATE|DELETE|MERGE|[:;,()\s]", "", "; ".join(rs + rt))
    if why.startswith("changes data") and not plain:
        return "%s; %s" % (why, NO_DOOR_TAIL)
    return why


def select(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, schema_map: dict | None = None,
           explicit: dict | None = None, out: dict | None = None) -> tuple[list[FnPair], dict[str, str], dict]:
    """(eligible pairs, left out with the reason, counts). schema_map and explicit come from a mapping file
    (`match.pair`); out, when given, receives the pairing ("pairing")."""
    sfun: dict[tuple, list[Function]] = collections.defaultdict(list)
    tfun: dict[tuple, list[Function]] = collections.defaultdict(list)
    for f in scat.functions:
        if f.kind == "function":
            sfun[f.key].append(f)
    for f in tcat.functions:
        if f.kind == "function":
            tfun[f.key].append(f)
    p = pair(list(sfun), list(tfun), scat.schemas, tcat.schemas, schema_map, explicit)
    if out is not None:
        out["pairing"] = p
    # Oracle: calls outside the application (Oracle-supplied code not known to change no data, other schemas,
    # database links, wrapped texts) are reasons too (`builtins`)
    # PostgreSQL to PostgreSQL (upgrade mode): PostgreSQL-supplied code not on the lists, extensions, schemas not
    # read, foreign tables and what a read-only transaction does not stop (`pg_builtins`), on the source only
    upgrade = is_upgrade(src, tgt)
    part, tcat = tcat, tcat.whole or tcat  # the routines called may stand in the schemas named after packages
    scl, tcl = closures(src, tgt, scat, tcat)
    # the constants of the packages read, which a standalone function may name as PACKAGE.NAME (`literal_text`)
    qualified = package_constants(scat.packages)[1] if src.engine == "oracle" and scat.packages else {}
    scat_cat, tcat_cat = catalog_closure(scat, src.engine), catalog_closure(tcat, tgt.engine)
    s_units, t_units = Units(scat, src.engine), Units(tcat, tgt.engine)
    eligible, left_out = [], {}
    for m in p.source_only:
        left_out[m] = "not on the target"
    for m in p.ambiguous:
        left_out[m] = "the name occurs in more than one schema"
    _aggregates(scat, part, left_out, set(p.pairs))
    todo: list[tuple[str, Function, Function, int]] = []
    for m, (sk, tk) in sorted(p.pairs.items()):
        sl, tl = sfun[sk], tfun[tk]
        if not any(f.valid for f in sl):
            left_out[m] = "not valid on the source (does not compile there)"
            continue
        if upgrade:  # the same argument types, overload by overload; each pair compared on its own
            same = [(a, b) for a in sl if a.valid for b in tl if _arg_types(a) == _arg_types(b)]
            if not same:
                left_out[m] = "no function of the same argument types on the target (source %s; target %s)" % (
                    ", ".join("(%s)" % ", ".join(_arg_types(f)) for f in sl),
                    ", ".join("(%s)" % ", ".join(_arg_types(f)) for f in tl))
                continue
            for a, b in same:
                todo.append((m if len(same) == 1 else "%s(%s)" % (m, ", ".join(_arg_types(a))), a, b, 1))
            for a in sl:
                if a.valid and all(a is not x for x, _ in same):
                    left_out["%s(%s)" % (m, ", ".join(_arg_types(a)))] = \
                        "no function of the same argument types on the target"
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
        todo.append((m, a, b, len(cands)))
    for m, a, b, ncands in todo:
        if getattr(a, "made_for_type", None):
            left_out[m] = made_for_type_reason(a)
            continue
        fp = FnPair(m, a, b)
        if qualified:
            a.constants_qualified = qualified  # type: ignore[attr-defined]
        if ncands > 1:
            fp.notes.append("overloads: %d pairs with this name and number of parameters" % ncands)
        if upgrade and (a.returns or "").lower() in ("trigger", "event_trigger"):
            left_out[m] = trigger_function_reason(a, scat)
            continue
        why = [x for x in ("source " + _single_value(a, src.engine) if _single_value(a, src.engine) else "",
                           "target " + _single_value(b, tgt.engine) if _single_value(b, tgt.engine) else "") if x]
        if why:
            left_out[m] = "does not return a single value: " + "; ".join(why)
            if upgrade:  # the reason phase 3 gives instead with the door, when one of the texts' reasons governs
                rs, rt = scl.get(s_units.key(a), []), tcl.get(t_units.key(b), [])
                a.change_reason = change_reason(rs, rt, upgrade) if rs or rt else ""  # type: ignore[attr-defined]
            continue
        why_b = boolean_reason(a, src) or boolean_reason(b, tgt)
        if why_b:
            left_out[m] = why_b
            continue
        rs, rt = scl.get(s_units.key(a), []), tcl.get(t_units.key(b), [])
        if rs or rt:
            left_out[m] = change_reason(rs, rt, upgrade)
            continue
        cs, ct = scat_cat.get(s_units.key(a), []), tcat_cat.get(t_units.key(b), [])
        if cs or ct:
            parts = (["source: " + ", ".join(cs)] if cs else []) + (["target: " + ", ".join(ct)] if ct else [])
            left_out[m] = catalog_reason("; ".join(parts), upgrade)
            continue
        if upgrade and takes_xact_lock([s_units.texts.get(k, "") for k in s_units.reach(s_units.key(a))] +
                                       [t_units.texts.get(k, "") for k in t_units.reach(t_units.key(b))]):
            fp.notes.append(XACT_LOCK_NOTE)
        eligible.append(fp)
    counts = {"source_functions": len(sfun), "target_functions": len(tfun), "on_both": len(p.pairs),
              "eligible": len(eligible), "target_only": len(p.target_only)}
    return eligible, left_out, counts


# ---------------------------------------------------------------- tuples

class Reader:
    def __init__(self, eng: Engine):
        self.eng = eng

    def rows(self, sql: str) -> tuple[list, str]:
        check = getattr(self.eng, "runs_unread", None)
        why = check(sql) if check is not None else ""  # a type or a policy whose code must not run: no values from there
        if why:
            return [], why[:200]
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
    order = ("%s(%s('|', %s)), " % (eng.fn("md5"), eng.fn("concat_ws"), ", ".join("(%s)::%s" % (h, eng.fn("text")) for h in hashed))
             ) if hashed else ""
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
    if k == "boolean":
        return [txt.strip().lower() in ("t", "true", "y", "yes", "on", "1")] if re.fullmatch(
            r"(?i)\s*(?:t|true|y|yes|on|1|f|false|n|no|off|0)\s*", txt) else []
    return [txt] if typ == "s" else []  # a time, an interval, an address ..: whether it fits is asked (`Engine.fits`)


def param_values(params: list, k_of: list[str], data: list[list], consts: list[list], extra_dates: dict,
                 edges: dict | None = None) -> list[list]:
    """Per parameter, the values tried, in order, each (value, label): values from the data (at most DATA_PER_PARAM
    distinct ones), for a date the earliest and the latest of its column (else of every date column), the constants the sources compare it with,
    then NULL and the values of its kind (EDGES), then the further values given in edges (index -> [(value, label)]:
    `integer_edges`)."""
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
            for v in _canon_const(lit, k) if k != "other" else []:  # that it fits is asked first (`SOURCE_CONSTANT`)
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
        for v, label in (edges or {}).get(i, []):
            add(v, label)
        out.append(vals)
    return out


FROM_SOURCES = ("from the data", "earliest or latest date of the data",
                "a constant its source compares it with")


def literal_text(fn: Function) -> str:
    """A function's text as the literal rules read it (`sources.compared_constants`, `search_literals`,
    `wrappings`): each package constant it names whose declared value is one literal (`plsql.constants`: of its own
    package unqualified, of any package read as PACKAGE.NAME) replaced by that literal, so that `p IN (g_west,
    g_south)` gives the values a literal would have given. Set on Oracle functions by `select` and
    `packages.select`; the text itself is unchanged everywhere else."""
    own, qualified = getattr(fn, "constants_own", None), getattr(fn, "constants_qualified", None)
    if not own and not qualified:
        return fn.source
    return with_constants(fn.source, own or {}, qualified or {})


def xml_parameters(fp: FnPair) -> list[int]:
    """The positions of the parameters that either side's text hands to an XML parser or constructor
    (`sources.xml_parsed`)."""
    out: set[int] = set()
    for fn in (fp.src, fp.tgt):
        for i, yes in enumerate(xml_parsed(literal_text(fn), [p.name for p in fn.params])):
            if yes:
                out.add(i)
    return sorted(i for i in out if i < len(fp.src.params) and i < len(fp.tgt.params))


def label_origin(label: str) -> str:
    """The origin (ORIGINS) of a value tried, from its label in `param_values`."""
    if label in ("from the data", "earliest or latest date of the data"):
        return ORIGIN_DATA
    if label == "a constant its source compares it with":
        return ORIGIN_LITERAL
    return ORIGIN_TOOL


def call_origin(origins: list[str]) -> str:
    """A call's origin from those of its arguments: the first of ORIGINS that one argument has (a call with no
    argument: from the data)."""
    for o in ORIGINS:
        if o in origins:
            return o
    return ORIGIN_DATA


def origin_of(c: dict) -> str:
    """A call's origin: `values_from` when the tuple was labelled, else from how it was built."""
    if c.get("values_from"):
        return c["values_from"]
    if c.get("origin") == "proposed":
        return ORIGIN_PROPOSED
    if c.get("origin") == "no parameters":
        return ORIGIN_NONE
    return ORIGIN_DATA if c.get("origin") in ("data", "no parameters") else ORIGIN_TOOL


def calls_text(n: int, noun: str = "call") -> str:
    """'1 call', '3 calls'."""
    return "%d %s%s" % (n, noun, "" if n == 1 else "s")


def fail_text(n: int, noun: str = "call") -> str:
    """'1 call fails', '3 calls fail'."""
    return "%s fail%s" % (calls_text(n, noun), "s" if n == 1 else "")


def both_failed_text(pairs: list[tuple[str, str]], noun: str = "routine", call: str = "call") -> str:
    """The reason of CANNOT TELL when every call failed on both sides (pairs: the two errors of each call): the
    commonest error of each side, and, when every call failed with the same error on each side, that the routine may
    need its package to be set up by another call first (each routine is called in a fresh state)."""
    s = "every %s failed on both sides" % call
    if not pairs:
        return s
    if all(str(e or "").startswith("RaiseException") for p in pairs for e in p):
        # PostgreSQL: every error on both sides was raised by the code itself (RAISE EXCEPTION), as a routine that
        # checks its arguments raises: say so plainly
        s += ": no call passed the routine's own validation (every error, on both sides, was raised by its code: " \
             "RAISE EXCEPTION)"
    same_each = True
    for i, side in enumerate(("source", "target")):
        errs = [" ".join(str(p[i] or "").split())[:160] for p in pairs]
        counts = collections.Counter(errs)
        e, n = counts.most_common(1)[0]
        s += "; the commonest error on the %s (%d of %d %ss): %s" % (side, n, len(errs), call, e)
        same_each = same_each and len(counts) == 1
    if same_each and len(pairs) > 1 and noun:
        s += "; every call failed with the same error on each side: the %s may need its package to be set up by " \
             "another call first, since each routine is called in a fresh state" % noun
    return s


def n_more(n: int) -> str:
    return "%d more" % n


def is_are(n: int) -> str:
    """The verb after a count: '1 more ... is', '2 more ... are'."""
    return "is" if n == 1 else "are"


TURNS = (ORIGIN_DATA, ORIGIN_DATA_DAY, ORIGIN_LITERAL, ORIGIN_LENGTH, ORIGIN_NUMBER, ORIGIN_EDGE,
         ORIGIN_TOOL, ORIGIN_UNUSUAL)  # the order of the sources in `in_turns`


def in_turns(items: list, key: Callable[[Any], str] = origin_of) -> list:
    """The items in turns over the sources of their values (key: an item's source), one of each source at a time,
    the sources in the order TURNS (any other after them, as first met), each source's items in their given order. It
    is the order in which a routine's calls are made, so that the first calls made are spread over the sources: when
    the calls of a routine stop early (`timeouts`), every source has had its first calls."""
    buckets: dict[str, list] = {o: [] for o in TURNS}
    for x in items:
        buckets.setdefault(key(x), []).append(x)
    queues = [list(q) for q in buckets.values() if q]
    out: list = []
    while queues:
        for q in queues:
            out.append(q.pop(0))
        queues = [q for q in queues if q]
    return out


def integer_range(type_name: str) -> tuple | None:
    """(smallest, largest) value of an integer type, or None for a type that is not one (NUMBER, numeric, ...)."""
    t = re.sub(r"^(pg_catalog|sys)\.", "", (type_name or "").lower().strip()).strip('"').split("(")[0].strip()
    return INTEGER_RANGE.get(t)


def integer_edges(src_param: Any, tgt_param: Any) -> list[tuple]:
    """When the target parameter is an integer type narrower than the source parameter's type: its smallest and
    its largest value, each (value, label); they fit both sides. Else []."""
    tr = integer_range(tgt_param.cast_type or tgt_param.type) or integer_range(tgt_param.type)
    if tr is None:
        return []
    sr = integer_range(src_param.cast_type or src_param.type) or integer_range(src_param.type)
    if sr is not None and sr[0] >= tr[0] and sr[1] <= tr[1]:
        return []  # the target's type holds every value of the source's: not narrower
    out = []
    for v, which in ((tr[0], "smallest"), (tr[1], "largest")):
        if sr is None or sr[0] <= v <= sr[1]:  # only a value the source's type holds too
            out.append((dec(v), "the %s value of the target's %s" % (which, tgt_param.type)))
    return out


def _typical(k: str) -> Any:
    return {"number": TYPICAL_NUMBER, "text": TYPICAL_TEXT, "date": TYPICAL_DATE, "boolean": True}.get(k)


def fit_problems(src: Engine, tgt: Engine, fp: FnPair, values: list, path: str = "sql") -> list[dict]:
    """The arguments of a tuple that cannot be given to their parameter as they are, on either side (the engines'
    `fits`), or that the call path cannot carry (the engines' `carries`: path "sql", a call from SQL, or "plsql", a call
    from a PL/SQL block of the tool's own): [{"side", "index", "parameter", "value", "why"}]. Such a tuple is never
    called."""
    out = []
    for i, v in enumerate(values):
        for side, eng, fn in (("source", src, fp.src), ("target", tgt, fp.tgt)):
            fits = getattr(eng, "fits", None)
            if fits is None or i >= len(fn.params):
                continue
            why = fits(v, fn.params[i])
            carries = getattr(eng, "carries", None)
            if not why and carries is not None:
                why = carries(v, fn.params[i], path)
            why = why.replace("this side", "the " + side)
            if why:
                out.append({"side": side, "index": i, "parameter": fn.params[i].name, "value": v, "why": why})
        if i < len(fp.src.params) and i < len(fp.tgt.params) and not any(x["index"] == i for x in out):
            for side, why in instant_problems(src, tgt, fp.src.params[i], fp.tgt.params[i], v):
                p = (fp.src if side == "source" else fp.tgt).params[i]
                out.append({"side": side, "index": i, "parameter": p.name, "value": v, "why": why})
    return out


def _is_moment(v: Any) -> bool:
    return isinstance(v, str) and v.startswith(("TS:", "D:", "TSZ:"))


def instant_problems(src: Engine, tgt: Engine, sp: Any, tp: Any, v: Any) -> list[tuple[str, str]]:
    """A date or timestamp value is passed only when each engine, given the literal the verifier writes for its
    parameter, hands back the same instant (`Engine.received`, asked of the server once per type and value): Oracle
    reads 1582-10-10 as 1582-10-15 (its calendar has no 5 to 14 October 1582), a PostgreSQL date drops a time of day,
    an Oracle DATE a fraction of a second. [(side, why)] for the sides that do not receive the value as written (both,
    when neither does and the two still differ); [] when the two agree or an engine cannot say."""
    if not _is_moment(v) or "timestamptz" in (type_family(sp.cast_type or sp.type), type_family(tp.cast_type or
                                                                                              tp.type)):
        return []  # a type with a time zone: read in the session's zone on one side and not the other, not compared
    rs, rt = getattr(src, "received", None), getattr(tgt, "received", None)
    if rs is None or rt is None:
        return []
    a, b = rs(v, sp), rt(v, tp)
    if a is None or b is None:
        return []
    out = []
    for side, got in (("source", a), ("target", b)):
        if got[0] == "error":
            out.append((side, "a date or time this side refuses (%s)" % got[1][:120]))
    if out:
        return out
    na, nb, nv = normalize(a[1]), normalize(b[1]), normalize(v)
    if na == nb:
        return []
    for side, got in (("source", na), ("target", nb)):
        if got != nv:
            out.append((side, _instant_gap(nv, got)))
    return out or [("source", _instant_gap(nv, na)), ("target", _instant_gap(nv, nb))]


def _instant_gap(sent: str, got: Any) -> str:
    """Why a side does not receive a date or timestamp as written, in words (sent and got normalised: 'TS:...')."""
    s, g = str(sent)[3:], str(got)[3:] if isinstance(got, str) else str(got)
    if s[:10] == g[:10] and g[11:19] == "00:00:00" and s[11:19] != "00:00:00":
        return "a time of day (it keeps the day only)"
    if s[:19] == g[:19]:
        return "a fraction of a second (it does not keep it as written)"
    return "a date it reads as another instant (%s is read as %s)" % (s, g)


def compared_columns(texts: list[str], names: list[str], k_of: list[str], cols: dict, engine: str) -> dict[int, list]:
    """Per parameter (by position), the columns the texts compare it with or set from it: `col = p`, `p = col` (and
    <>, <, >, <=, >=, LIKE), each side possibly wrapped in one function or cast (`TRUNC(col) = TRUNC(p_day)`,
    `e.col = p_day::date`), `col` optionally qualified by an alias. A column counts when a table held identically
    (cols) that the same text names has it, with the parameter's kind: {index: [(table key, column)]}, in the order
    found, tables named first. For the routines of phase 3 (`build_tuples`, phase3), whose parameters are seldom named
    after a column."""
    out: dict[int, list] = {}
    op = r"(?:=|<>|!=|<=|>=|<|>|\blike\b)"
    for text in texts:
        c = strip_comments(text or "").lower()
        ws = words(c, engine)
        tabs = [t for t in sorted(cols) if t[1] in ws]
        for i, nm in enumerate(names):
            n = re.escape(nm.lower())
            pexpr = r"(?:[^\W\d][\w$#.]*\s*\(\s*)?(?<![\w$#.:])%s(?![\w$#])(?:\s*(?:,[^()]*)?\))?(?:\s*::\s*[a-z_ ]+)?" % n
            cexpr = r"(?:[^\W\d][\w$#.]*\s*\(\s*)?(?:[^\W\d][\w$#]*\.)?\"?(?P<col>[^\W\d][\w$#]*)\"?" \
                    r"(?:\s*(?:,[^()]*)?\))?(?:\s*::\s*[a-z_ ]+)?"
            found = []
            for pat in (r"%s\s*%s\s*%s" % (cexpr, op, pexpr), r"%s\s*%s\s*%s" % (pexpr, op, cexpr)):
                for m in re.finditer(pat, c):
                    col = m.group("col")
                    if col != nm.lower() and col not in found:
                        found.append(col)
            for col in found:
                for t in tabs:
                    for cn, ty in cols[t]:
                        if cn.lower() == col and kind(ty, engine) == k_of[i] and (t, cn) not in out.get(i, []):
                            out.setdefault(i, []).append((t, cn))
    return out


def build_tuples(src: Engine, scat: Catalog, identical: set, fp: FnPair, cache: dict,
                 tgt: Engine | None = None, keys: set | None = None, phase3_texts: list | None = None,
                 size_texts: list | None = None, path: str = "sql", target_texts: list | None = None,
                 columns: list | None = None, per_source: int = MAX_PER_SOURCE_FUNCTION) -> dict[str, Any]:
    """The argument tuples of one function: {"tuples": [...], "data_from": ..., "notes": [...]}.

    1. Tuples from the data (call sites, else columns matched by name), at most MAX_DATA.
    2. The values tried per parameter (`param_values`): values from the data, the constants each side's source
       compares the parameter with, NULL, and the values of its kind.
    3. When the product of the numbers of values is at most GRID_MAX, every combination ("grid"). Otherwise each
       parameter takes each of its values in turn while the others keep a base tuple's values ("edge"): the first
       data tuple (without data, each parameter's first value), then the next ones while fewer than MIN_CALLS
       tuples are made; and the tuples where every parameter takes the j-th value of its kind ("aligned": all NULL,
       all empty strings and zeros, ...).
    At most MAX_CALLS tuples in all; then, from each derived source (DERIVED_SOURCES), at most per_source more of its
    own (MAX_PER_SOURCE_FUNCTION for a function, MAX_PER_SOURCE for a routine compared by its effects), the sources in turns, each such tuple carrying its "source": for a text parameter, values built around
    the pieces of text the sources search for (`sources.search_literals`, `sources.wrappings`); for a date parameter,
    days of the data as they stand and at midnight; text at declared and boundary lengths; numbers inside ranges, at
    a declared scale or with long decimals; numbers at the edges of the number types. A tuple holding an argument that does not
    fit its parameter on either side (with tgt given: `fit_problems`) is kept, to be listed as not made, and is not
    counted in these limits. keys (phase 3, routines compared by their effects): {(table key, column lower)} of the
    key columns of the tables; a parameter also matches a key column whose name is its own followed by '_' or 'id'
    (p_order and ORDER_ID), or the one-column key of a table named after it (p_customer and CUSTOMERS.ID), so that
    its values are keys that exist. phase3_texts (the routines of phase 3: their own texts on both sides): a parameter
    that no column name matches also matches the columns those texts compare it with (`compared_columns`), so that
    it gets the values, earliest and latest and days of that column."""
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
        by_text = compared_columns(phase3_texts, [p.name for p in params], [kind(p.type, eng) for p in params],
                                   cols, eng) if phase3_texts else {}
        if by_text:
            notes.append("compared in the texts with: %s" % "; ".join("%s: %s" % (params[i].name, ", ".join(
                "%s.%s" % (t[1], c.lower()) for t, c in v[:3])) for i, v in sorted(by_text.items())))
        data, matched, data_from = _name_match(src, rd, scat, params, cols, rowcount, notes, keys, by_text)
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
            rr, _ = rd.rows("SELECT %s(%s), %s(%s) FROM %s" % (src.fn("MIN"), src.quote(c), src.fn("MAX"), src.quote(c),
                                                                src.qname(tab.schema, tab.name)))
            if rr and rr[0][0] is not None:
                extra_dates[i] = list(rr[0])
        if i not in extra_dates:
            if "date_minmax" not in cache:
                cache["date_minmax"] = _all_dates_minmax(src, rd, scat, cols)
            extra_dates[i] = list(cache["date_minmax"])
    consts = [[] for _ in params]
    for side_fn in (fp.src, fp.tgt):
        for i, lits in enumerate(compared_constants(literal_text(side_fn), [p.name for p in side_fn.params])):
            if i < len(consts):
                consts[i] += [x for x in lits if x not in consts[i]]
    every = [list(c) for c in consts]  # and those beyond MAX_CONSTANTS
    for side_fn in (fp.src, fp.tgt):
        for i, lits in enumerate(compared_constants(literal_text(side_fn), [p.name for p in side_fn.params], None)):
            if i < len(every):
                every[i] += [x for x in lits if x not in every[i]]
    nconst = sum(len(c) for c in every)
    said = [set(c) for c in every]  # and every other literal of the two texts, whatever they do with it
    for lit in [x for side_fn in (fp.src, fp.tgt) for x in all_literals(literal_text(side_fn))]:
        for i, k in enumerate(k_of):
            if lit not in every[i] and (lit[0] == "s" or k == "number"):
                every[i].append(lit)
    if nconst:
        notes.append("constants read from the two sources: %d" % nconst)
    edges = {i: integer_edges(p, fp.tgt.params[i]) for i, p in enumerate(params)
             if k_of[i] == "number" and i < len(fp.tgt.params)}
    xml_at = xml_parameters(fp)
    for i in xml_at:
        if k_of[i] == "text":
            edges.setdefault(i, []).extend((d, XML_LABEL) for d in XML_DOCS)
    if xml_at:
        notes.append("parsed as XML by the function's text: %s; %d small well-formed documents tried" % (
            ", ".join(params[i].name for i in xml_at), len(XML_DOCS)))
    pv = param_values(params, k_of, data, consts, extra_dates, edges)
    too_long = [0]  # tuples not called: a number that the two engines cannot both hold
    unfit: list[dict] = []  # tuples with an argument that does not fit its parameter: listed, never called

    def fits(vals: list) -> bool:
        return tgt is None or not fit_problems(src, tgt, fp, vals, path)
    tuples = []
    for i, v in enumerate(data):
        t_ = {"tid": "d%d" % i, "origin": origin, "values": list(v), "values_from": ORIGIN_DATA}
        if not both_hold(list(v)):
            too_long[0] += 1
        elif fits(list(v)):
            tuples.append(t_)
        else:
            unfit.append(t_)
    seen = {json.dumps(t["values"], sort_keys=True) for t in tuples + unfit}
    made: list[dict] = []

    def add(vals: list, org: str, note: str, origins: list[str], limit: int = MAX_CALLS,
            source: str = "") -> bool:
        """Make the tuple (True), or list it as not made (an argument does not fit), or skip it (a repeat, a number
        too long, the limit reached): False. source: the derived source that made it (DERIVED_SOURCES)."""
        key = json.dumps(vals, sort_keys=True)
        if key in seen or len(tuples) + len(made) >= limit:
            return False
        if not both_hold(vals):
            seen.add(key)
            too_long[0] += 1
            return False
        seen.add(key)
        t_ = {"values": vals, "origin": org, "note": note, "values_from": call_origin(origins)}
        if source:
            t_["source"] = source
        if not fits(vals):
            unfit.append(dict(t_, tid="n%d" % len(unfit)))
            return False
        made.append(dict(t_, tid="e%d" % len(made)))
        return True

    def first_value(i: int, vals: list) -> tuple:
        """A parameter's value in a base tuple without data: its first value from the data or the sources, else
        the typical value of its kind; with its origin."""
        for v, lab in vals:
            if lab in FROM_SOURCES:
                return v, label_origin(lab)
        return _typical(k_of[i]), ORIGIN_TOOL
    names = [p.name for p in params]
    size = 1
    for vals in pv:
        size *= max(1, len(vals))
    if size <= GRID_MAX:
        for combo in itertools.product(*pv):
            add([v for v, _ in combo], "grid", "; ".join("%s = %s (%s)" % (n, _show(v), lab)
                                                         for n, (v, lab) in zip(names, combo)),
                [label_origin(lab) for _, lab in combo])
    else:
        firsts = [first_value(i, vals) for i, vals in enumerate(pv)]
        bases = [(list(t), [ORIGIN_DATA] * len(t)) for t in data] or [([v for v, _ in firsts],
                                                                        [o for _, o in firsts])]
        kinds_vals = [[(v, lab) for v, lab in vals if lab not in FROM_SOURCES] for vals in pv]
        for j in range(max(len(x) for x in kinds_vals)):
            t_, labs, ors = [], [], []
            for i, kv in enumerate(kinds_vals):
                if j < len(kv):
                    v, lab = kv[j]
                    o = label_origin(lab)
                else:
                    v, lab, o = bases[0][0][i], "as the base tuple", bases[0][1][i]
                t_.append(v)
                labs.append(lab)
                ors.append(o)
            add(t_, "aligned", "every parameter: " + "; ".join("%s %s" % (n, lab) for n, lab in zip(names, labs)),
                ors)
        # one parameter at a time, NULL and the values of its kind before those from the data and the sources, in
        # turns across the parameters (so that the limit MAX_CALLS cannot leave a later parameter without them)
        order = [kinds_vals[i] + [(v, lab) for v, lab in vals if lab in FROM_SOURCES] for i, vals in enumerate(pv)]
        for b, (base, base_or) in enumerate(bases):
            if b > 0 and len(tuples) + len(made) >= MIN_CALLS:
                break
            for r in range(max(len(o) for o in order)):
                for i, vals in enumerate(order):
                    if r >= len(vals):
                        continue
                    v, lab = vals[r]
                    t_, ors = list(base), list(base_or)
                    t_[i], ors[i] = v, label_origin(lab)
                    add(t_, "edge", "%s = %s (%s)%s" % (names[i], _show(v), lab, "" if b == 0 else
                                                       "; others from data tuple %d" % b), ors)
    if data:
        base, base_or = list(data[0]), [ORIGIN_DATA] * len(data[0])
    else:
        firsts = [first_value(i, vals) for i, vals in enumerate(pv)]
        base, base_or = [v for v, _ in firsts], [o for _, o in firsts]
    if len(tuples) + len(made) < MIN_CALLS:
        # fewer than MIN_CALLS: each parameter in turn takes further values of its kind (MORE), the others those of
        # the first data tuple (without data, each parameter's first value)
        more = [MORE.get(k, []) for k in k_of]
        for r in range(max(len(m) for m in more)):
            for i, m in enumerate(more):
                if r < len(m) and len(tuples) + len(made) < MIN_CALLS:
                    t_, ors = list(base), list(base_or)
                    t_[i], ors[i] = m[r], ORIGIN_TOOL
                    add(t_, "edge", "%s = %s (a further value of its kind)" % (names[i], _show(m[r])), ors)
    # the derived sources (DERIVED_SOURCES), in turns: values built around the literals of the texts, days of the
    # data, text at declared and boundary lengths (`lengths`), numbers inside ranges, at a scale or with long decimals
    # (`scales`), numbers at the edges of the number types; each at most MAX_PER_SOURCE calls of its own, a value
    # that does not fit or repeats a call not counted (its next value takes its place)
    d_origins: list[str] = []
    derived = [(vals, note, [o if k < len(base) and vals[k] != base[k] else base_or[k] for k in range(len(vals))])
               for (vals, note), o in zip(_derived(src, rd, scat, cols, fp, k_of, matched, extra_dates, base, cache,
                                                   d_origins, tgt.engine if tgt is not None else ""), d_origins)]
    longs = _length_tuples(src, scat, fp, k_of, base, base_or, size_texts, columns)
    nums = _number_tuples(fp, k_of, consts, base, base_or, size_texts, target_texts, columns)
    edges_ = edge_tuples(fp, k_of, base, base_or)
    lit = [x for x, o in zip(derived, d_origins) if o == ORIGIN_LITERAL]
    days = [x for x, o in zip(derived, d_origins) if o != ORIGIN_LITERAL]
    queues = [(SOURCE_LITERAL, "derived", lit), (SOURCE_DAYS, "derived", days), (SOURCE_LENGTH, "length", longs),
              (SOURCE_NUMBER, "number", nums), (SOURCE_EDGE, "number edge", edges_)]
    count = {src_: 0 for src_ in DERIVED_SOURCES}
    pos = {src_: 0 for src_ in DERIVED_SOURCES}
    while True:  # in turns: each source makes its next call, skipping values that are not made
        moved = False
        for src_, org, lst in queues:
            while count[src_] < per_source and pos[src_] < len(lst):
                vals, note, ors = lst[pos[src_]]
                pos[src_] += 1
                if add(vals, org, note, ors, 10 ** 9, src_):
                    count[src_] += 1
                    moved = True
                    break
        if not moved:
            break
    # unusual values (`unusual`): after every other source, with a budget of their own
    n_unusual = 0
    for vals, note, ors in _unusual_tuples(src, fp, k_of, base, base_or, size_texts, target_texts):
        if n_unusual >= unusual.MAX_UNUSUAL:
            break
        if add(vals, "unusual", note, ors, 10 ** 9, SOURCE_UNUSUAL):
            n_unusual += 1
    # arrays and enum labels (PostgreSQL), each with a budget of its own, after every other source
    if eng == "postgres":
        n_src = {SOURCE_ARRAY: 0, SOURCE_ENUM: 0}
        cap = {SOURCE_ARRAY: MAX_ARRAY_CALLS, SOURCE_ENUM: MAX_ENUM_CALLS}
        for src_, vals, note, ors in _type_tuples(rd, scat, identical, fp, k_of, base, base_or, cache):
            # labelled by its own origin alone (the others' arguments are the base tuple's)
            if n_src[src_] < cap[src_] and add(vals, "type", note, [o for o in ors if o in (ORIGIN_ARRAY, ORIGIN_ENUM)],
                                               10 ** 9, src_):
                n_src[src_] += 1
    constants: list[tuple] = []  # (parameter's position, value) of every constant that both engines hold
    around: list[tuple] = []  # numbers one below and one above those beyond MAX_CONSTANTS
    for j in range(max(len(x) for x in every)):
        for i, lits in enumerate(every):
            if j < len(lits):
                vs = [v for v in _canon_const(lits[j], k_of[i]) if both_hold([v]) and (
                    k_of[i] != "other" or fits([v if x == i else None for x in range(len(params))]))]
                if not vs and lits[j] in said[i] and not lits[j][1].strip() == "":  # compared with it, and no value of its type
                    constants.append((i, {"text": lits[j][1]}))
                constants += [(i, v) for v in vs[:1]]
                around += [(i, v) for v in vs[1:] if lits[j] in said[i] and lits[j] not in consts[i]]
    have = {(i, json.dumps(v, sort_keys=True)) for t in tuples + made + unfit for i, v in enumerate(t["values"])}
    n = 0
    for i, v in constants + around:
        if n < MAX_CONSTANT_CALLS and (i, json.dumps(v, sort_keys=True)) not in have:
            n += add(base[:i] + [v] + base[i + 1:], "edge", "%s = %s (%s)" % (names[i], _show(v), FROM_SOURCES[2]),
                     base_or[:i] + [ORIGIN_LITERAL] + base_or[i + 1:], 10 ** 9, SOURCE_CONSTANT)
    if too_long[0]:
        notes.append("%d tuples not called: %s" % (too_long[0], NUMBER_TOO_LONG))
    return {"tuples": tuples + made + unfit, "data_from": data_from, "notes": notes, "constants": constants}


class ConstantTime:
    """The time the first calls of the constants beyond MAX_CONSTANTS took on each side (`SOURCE_CONSTANT`)."""

    def __init__(self, tuples: list[dict]):
        self.tids = {t["tid"] for t in tuples if t.get("source") == SOURCE_CONSTANT}
        self.spent: collections.Counter = collections.Counter()
        self.left: set = set()  # the calls not made any more

    def last(self, order: list[dict]) -> list[dict]:
        """The calls in their order, those of the constants after all others."""
        return [c for c in order if c["tid"] not in self.tids] + [c for c in order if c["tid"] in self.tids]

    def over(self, c: dict) -> bool:
        """Whether this call is not made: asked before its call on the first side, so that both make the same calls."""
        if c["tid"] in self.tids and max(self.spent.values(), default=0) >= CONSTANT_SECONDS:
            self.left.add(c["tid"])
        return c["tid"] in self.left

    def add(self, c: dict, side: str, seconds: float) -> None:
        if c["tid"] in self.tids:
            self.spent[side] += seconds


def constants_not_tried(constants: list[tuple], names: list[str], calls: list[dict]) -> list[dict]:
    """Per parameter, how many of the constants its texts compare it with were passed in no call listed."""
    passed = {(i, json.dumps(v, sort_keys=True)) for c in calls for i, v in enumerate(c["values"])}
    out = []
    for i in sorted({i for i, _ in constants}):
        mine = {json.dumps(v, sort_keys=True): v for k, v in constants if k == i}
        left = [v for key, v in mine.items() if (i, key) not in passed]
        if left:
            out.append({"parameter": names[i], "tried": len(mine) - len(left), "of": len(mine),
                        "not_tried": [_show(v) for v in left[:MAX_DATA]]})
    return out


def _pg_array(elements: list) -> str:
    """A PostgreSQL array's text from canonical values (each quoted; NULL unquoted)."""
    out = []
    for v in elements:
        if v is None:
            out.append("NULL")
        else:
            out.append('"%s"' % plain_text(v).replace("\\", "\\\\").replace('"', '\\"'))
    return "{%s}" % ",".join(out)


def _enum_labels(rd: Reader, type_name: str, cache: dict) -> list[str]:
    """The labels of a PostgreSQL enum type in their order ([] for any other type), read once per type."""
    got = cache.setdefault("enum_labels", {})
    if type_name not in got:
        lit = "'%s'" % type_name.replace("'", "''")
        rows, _ = rd.rows("SELECT e.enumlabel FROM pg_catalog.pg_enum e WHERE e.enumtypid %s CAST(%s AS "
                          "pg_catalog.regtype) ORDER BY e.enumsortorder" % (rd.eng.op("="), lit))
        got[type_name] = [r[0] for r in rows or []]
    return got[type_name]


def _array_keys(rd: Reader, scat: Catalog, identical: set, param_name: str, cache: dict) -> list:
    """Up to three keys of the data for an array of integers: the smallest values of the integer column, of a table
    held identically, that is named as the parameter is (without a prefix and a plural s: p_msg_ids and MSG_ID), or
    of the one-column integer key of such a table (the first of at most five such columns that holds a value); []
    when none."""
    stems = []
    for st in stem_names(param_name):
        for x in (st, st[:-1] if st.endswith("s") else st):
            stems += [x, x + "_id", x + "id"]
    cols = []
    for k in sorted(identical):
        t = scat.tables.get(k)
        if t is None:
            continue
        for c in t.columns:
            if c.name.lower() in stems and is_integer_type(c.type.split("(")[0].strip().lower()):
                cols.append((t, c.name))
    if not cols:
        for k in sorted(identical):
            facts = scat.facts.get(k) if getattr(scat, "facts", None) else None
            t = scat.tables.get(k)
            if t is not None and facts is not None and len(facts.primary_key) == 1:
                c = next((c for c in t.columns if c.name == facts.primary_key[0]), None)
                if c is not None and is_integer_type(c.type.split("(")[0].strip().lower()):
                    cols.append((t, c.name))
    for t, c in cols[:5]:  # the first such column that holds a value
        key = ("array_keys", t.schema, t.name, c)
        if key not in cache:
            rows, _ = rd.rows("SELECT DISTINCT %s FROM %s WHERE %s IS NOT NULL ORDER BY 1 LIMIT 3" % (
                rd.eng.quote(c), rd.eng.qname(t.schema, t.name), rd.eng.quote(c)))
            cache[key] = [dec(r[0]) for r in rows or []]
        if cache[key]:
            return cache[key]
    return []


def _type_tuples(rd: Reader, scat: Catalog, identical: set, fp: FnPair, k_of: list[str], base: list,
                 base_or: list, cache: dict) -> list[tuple[str, list, str, list]]:
    """[(source, values, note, origins)] of a PostgreSQL routine (`build_tuples`, after every other source, each
    source with a budget of its own): each array parameter in turn takes arrays of one, two and three elements,
    first of keys of the data for an array of integers (`_array_keys`), then of values its element type gets (the
    first of its kind: 1, 0, -1; the typical text, an empty one, a blank; ...; a label of an enum; a small JSON
    document), and each enum parameter each label of its type, then NULL; the others keep the base tuple's values."""
    out: list[tuple[str, list, str, list]] = []
    for i, p in enumerate(fp.src.params):
        if i >= len(base):
            continue
        typ = (p.type or "").strip()
        if typ.endswith("[]"):
            elem = typ[:-2].strip()
            ek = kind(elem, "postgres")
            elems: list = []
            if is_integer_type(elem.lower()):
                keys = _array_keys(rd, scat, identical, p.name, cache)
                for n in range(1, len(keys) + 1):
                    v = _pg_array(keys[:n])
                    t_, ors = list(base), list(base_or)
                    t_[i], ors[i] = v, ORIGIN_ARRAY
                    out.append((SOURCE_ARRAY, t_, "%s = %s (an array of %d key%s of the data)" % (
                        p.name, v, n, "" if n == 1 else "s"), ors))
            if elem.lower().split(".")[-1] in ("json", "jsonb"):
                elems = list(JSON_DOCS)
            elif ek == "number":
                elems = [v for _, v in EDGE_NUMBER[:3]]
            elif ek == "text":
                elems = [TYPICAL_TEXT, "", " "]
            elif ek == "date":
                elems = [v for _, v in EDGE_DATE[:3]]
            elif ek == "boolean":
                elems = [True, False, True]
            else:
                elems = list(_enum_labels(rd, elem, cache)[:3])
            for n in range(1, min(3, len(elems)) + 1):
                v = _pg_array(elems[:n])
                t_, ors = list(base), list(base_or)
                t_[i], ors[i] = v, ORIGIN_ARRAY
                out.append((SOURCE_ARRAY, t_, "%s = %s (an array of %d value%s its element type gets)" % (
                    p.name, v, n, "" if n == 1 else "s"), ors))
        elif k_of[i] == "other":
            labels = _enum_labels(rd, p.cast_type or typ, cache)
            for lab in labels + ([None] if labels else []):
                t_, ors = list(base), list(base_or)
                t_[i], ors[i] = lab, ORIGIN_ENUM
                out.append((SOURCE_ENUM, t_, "%s = %s (%s)" % (p.name, _show(lab), "a label of its enum type"
                                                               if lab is not None else "NULL"), ors))
    return out


def _unusual_tuples(src: Engine, fp: FnPair, k_of: list[str], base: list, base_or: list, size_texts: list | None,
                    target_texts: list | None) -> list[tuple[list, str, list]]:
    """[(values, note, origins)]: each parameter in turn takes the values of `unusual.values_for` (negative
    intervals, documented format patterns, texts with characters of recent Unicode versions: by what the texts of
    either side do with it), the others those of the base tuple; the parameters in turns."""
    texts = (list(size_texts) if size_texts is not None else [fp.src.source, getattr(fp.src, "unit_text", "") or ""]) \
        + (list(target_texts) if target_texts is not None else [fp.tgt.source])
    per = []
    for i, k in enumerate(k_of):
        if i >= len(fp.src.params) or i >= len(base):
            continue
        p = fp.src.params[i]
        names = [p.name] + ([fp.tgt.params[i].name] if i < len(fp.tgt.params) else [])
        vals: list = []
        for nm in dict.fromkeys(names):
            for v in unusual.values_for(nm, p.type, k, src.engine, texts):
                if v not in vals:
                    vals.append(v)
        per.append([(i, v, label) for v, label in vals])
    out: list[tuple[list, str, list]] = []
    for r in range(max((len(x) for x in per), default=0)):
        for lst in per:
            if r < len(lst):
                i, v, label = lst[r]
                t_, ors = list(base), list(base_or)
                t_[i], ors[i] = v, ORIGIN_UNUSUAL
                out.append((t_, "%s = %s (%s)" % (fp.src.params[i].name, _show(v), label), ors))
    return out


def _length_tuples(src: Engine, scat: Catalog, fp: FnPair, k_of: list[str], base: list, base_or: list,
                   size_texts: list | None, columns: list | None = None) -> list[tuple[list, str, list]]:
    """[(values, note, origins)]: each text parameter in turn takes the values of `lengths.values`, the others those of
    the base tuple; each value in each text parameter before the next value. The sizes are those of the character
    columns of the tables the routine writes (columns: [(type, engine)], both catalogs), then those its own text
    declares, then those of the other texts it reaches (`lengths.merge_sizes`), each the smallest first."""
    texts = list(size_texts) if size_texts is not None else [fp.src.source, getattr(fp.src, "unit_text", "") or ""]
    # the sizes that can matter first: the columns the routine writes, then its own text, then the others it reaches
    sizes = lengths.merge_sizes(lengths.column_sizes(columns or []), lengths.declared_sizes(texts[:1], scat),
                                lengths.declared_sizes(texts[1:], scat))
    bytes_counted = getattr(src, "length_semantics", "") == "BYTE" and getattr(src, "multibyte", False)
    vals = lengths.values(sizes, bytes_counted)
    text_params = [i for i, k in enumerate(k_of) if k == "text"]
    out: list[tuple[list, str, list]] = []
    for v, label in vals:
        for i in text_params:
            t_, ors = list(base), list(base_or)
            t_[i], ors[i] = v, ORIGIN_LENGTH
            out.append((t_, "%s = %s (%s)" % (fp.src.params[i].name, _show(v), label), ors))
    return out


def _number_tuples(fp: FnPair, k_of: list[str], consts: list, base: list, base_or: list, size_texts: list | None,
                   target_texts: list | None, columns: list | None) -> list[tuple[list, str, list]]:
    """[(values, note, origins)]: each numeric parameter in turn takes the values of `scales.values` (inside the
    ranges between the literals the texts compare it with, and at one decimal more than the scales either side
    declares), the others those of the base tuple."""
    src_texts = list(size_texts) if size_texts is not None else [fp.src.source,
                                                                 getattr(fp.src, "unit_text", "") or ""]
    tgt_texts = list(target_texts) if target_texts is not None else [fp.tgt.source]
    cols = columns or []
    sc = scales.declared_scales(src_texts + [t for t, e in cols if e == "oracle"],
                                tgt_texts + [t for t, e in cols if e != "oracle"])
    out: list[tuple[list, str, list]] = []
    per: list[list] = []
    for i, k in enumerate(k_of):
        if k != "number":
            continue
        lits = []
        for typ, txt in consts[i] if i < len(consts) else []:
            try:
                d = decimal.Decimal(str(txt).strip())
            except decimal.InvalidOperation:
                continue
            if d.is_finite():
                lits.append(d)
        near = _number_of(base[i]) if i < len(base) else None
        vals = scales.values(scales.ranges(lits), sc, near)
        per.append([(i, v, label) for v, label in vals])
    for r in range(max((len(x) for x in per), default=0)):  # the parameters in turns
        for lst in per:
            if r < len(lst):
                i, v, label = lst[r]
                t_, ors = list(base), list(base_or)
                t_[i], ors[i] = dec(v), ORIGIN_NUMBER
                out.append((t_, "%s = %s (%s)" % (fp.src.params[i].name, _show(dec(v)), label), ors))
    return out


def edge_tuples(fp: FnPair, k_of: list[str], base: list, base_or: list) -> list[tuple[list, str, list]]:
    """[(values, note, origins)]: each numeric parameter in turn takes the numbers at the edges of the engines' number
    types (NUMBER_EDGES, in that order), the others those of the base tuple; the parameters in turns. A value that a
    parameter's type cannot be given on either side is left to `fit_problems` (the call is listed as not made)."""
    out: list[tuple[list, str, list]] = []
    nums = [i for i, k in enumerate(k_of) if k == "number"]
    for v, label in NUMBER_EDGES:
        for i in nums:
            t_, ors = list(base), list(base_or)
            t_[i], ors[i] = dec(v), ORIGIN_EDGE
            out.append((t_, "%s = %s (%s)" % (fp.src.params[i].name, v, label), ors))
    return out


EDGE_STATEMENTS = ("update a column to a number at the edges of the number types",
                   "insert a number at the edges of the number types")  # `triggers.statements`, kinds


def at_number_edges(c: dict) -> bool:
    """A call (or a trigger's statement) that passes a number at the edges of the engines' number types."""
    return c.get("values_from") in (ORIGIN_EDGE,) + EDGE_STATEMENTS or c.get("origin") == "number edge"


def _derived(src: Engine, rd: Reader, scat: Catalog, cols: dict, fp: FnPair, k_of: list[str], matched: dict,
             extra_dates: dict, base: list, cache: dict, origins: list | None = None,
             tgt_engine: str = "") -> list[tuple[list, str]]:
    """Further tuples, in a fixed order, each the base tuple with one or two parameters changed:
    - text: around each piece of text the two sources search for, split at, compare with or replace
      (`sources.search_literals`), the piece alone, at the start, at the end, in the middle and twice ('@', 'a@',
      '@a', 'a@b', 'a@b@c'); and when a source wraps one text parameter in literals and searches with the result
      (`'<' || p_tag || '>'`), pairs in which another text parameter holds the first one's value so wrapped
      ('b' and '<b>no</b>');
    - date: days of the data (a sample of DATE_SAMPLE besides the earliest and the latest), each as it stands and
      at midnight; when every one is at midnight, one with a time of day.
    The pairs first, then the parameters in turns, so that MAX_DERIVED cannot leave a later parameter without its
    values. origins, when given, receives the origin of each tuple's changed values, in the same order (ORIGINS)."""
    names = [p.name for p in fp.src.params]
    texts = [i for i, k in enumerate(k_of) if k == "text"]
    per: list[list[tuple[list, str, str]]] = [[] for _ in k_of]
    pairs: list[tuple[list, str, str]] = []
    if texts:
        pieces: list[str] = []
        wraps: list[list[tuple[str, str]]] = [[] for _ in k_of]
        for side_fn in (fp.src, fp.tgt):
            for x in search_literals(literal_text(side_fn)):
                if x not in pieces:
                    pieces.append(x)
            for i, w in enumerate(wrappings(literal_text(side_fn), [p.name for p in side_fn.params])):
                if i < len(wraps):
                    wraps[i] += [x for x in w if x not in wraps[i]]
        pieces = pieces[:MAX_LITERALS]
        for i in texts:
            for lit in pieces:
                for v in (lit, "a" + lit, lit + "a", "a" + lit + "b", "a" + lit + "b" + lit + "c"):
                    t_ = list(base)
                    t_[i] = v
                    per[i].append((t_, "%s = %s (built around %s, a piece of text its source searches for)" % (
                        names[i], _show(v), _show(lit)), ORIGIN_LITERAL))
        for a in texts:
            if not wraps[a]:
                continue
            (pre, post), rest = wraps[a][0], wraps[a][1:]
            v = "b"
            w1 = pre + v + post
            closing = rest[0][0] + v + rest[0][1] if rest else ""
            for b in texts:
                if b == a:
                    continue
                for form in (w1 + "no" + closing, w1, "x" + w1 + "y"):
                    t_ = list(base)
                    t_[a], t_[b] = v, form
                    pairs.append((t_, "%s = %s, %s = %s (the second holds the first wrapped as its source wraps it)"
                                  % (names[a], _show(v), names[b], _show(form)), ORIGIN_LITERAL))
    for i, k in enumerate(k_of):
        if k != "date":
            continue
        days = list(extra_dates.get(i, [])) + _date_sample(src, rd, scat, cols, fp, matched.get(i), cache, tgt_engine)
        days = [d for d in days if isinstance(d, str) and d.startswith(("TS:", "D:"))]
        seen: list[str] = []
        for d in days:
            stamp = "TS:" + d[2:] + " 00:00:00" if d.startswith("D:") else d
            for v, how, org in ((stamp, "a day of the data as it stands", ORIGIN_DATA),
                                ("TS:" + stamp[3:13] + " 00:00:00", "a day of the data at midnight", ORIGIN_DATA_DAY)):
                if v not in seen:
                    seen.append(v)
                    t_ = list(base)
                    t_[i] = v
                    per[i].append((t_, "%s = %s (%s)" % (names[i], _show(v), how), org))
        if seen and all(v.endswith(" 00:00:00") for v in seen):
            v = "TS:" + seen[0][3:13] + " 12:30:00"
            t_ = list(base)
            t_[i] = v
            per[i].append((t_, "%s = %s (a day of the data with a time of day)" % (names[i], _show(v)),
                           ORIGIN_DATA_DAY))
    out = list(pairs)
    for r in range(max([len(x) for x in per] + [0])):
        for x in per:
            if r < len(x):
                out.append(x[r])
    if origins is not None:
        origins[:] = [o for _, _, o in out]
    return [(t_, note) for t_, note, _ in out]


def _date_sample(src: Engine, rd: Reader, scat: Catalog, cols: dict, fp: FnPair, col: tuple | None,
                 cache: dict, tgt_engine: str = "") -> list:
    """Up to DATE_SAMPLE days of the data, in a fixed pseudo-random order: from the parameter's matched column, else
    one from each date column of the tables held identically, the tables the function's sources name first."""
    if col is not None:
        t, c = col
        tab = scat.tables[t]
        q = src.quote(c)
        rr, _ = rd.rows(_distinct_first(src, "SELECT DISTINCT %s FROM %s WHERE %s IS NOT NULL" % (
            q, src.qname(tab.schema, tab.name), q), 1, [q]))
        return [r[0] for r in rr[:DATE_SAMPLE]]
    ws = words(fp.src.source, src.engine) | words(fp.tgt.source, tgt_engine)
    keys = sorted(cols, key=lambda t: (t[1] not in ws, t))
    out: list = []
    for t in keys:
        for c, ty in cols[t]:
            if len(out) >= DATE_SAMPLE:
                return out
            if not _date_kind(ty, src.engine):
                continue
            ck = ("date_sample", t, c)
            if ck not in cache:
                tab = scat.tables[t]
                q = src.quote(c)
                rr, _ = rd.rows(_distinct_first(src, "SELECT DISTINCT %s FROM %s WHERE %s IS NOT NULL" % (
                    q, src.qname(tab.schema, tab.name), q), 1, [q]))
                cache[ck] = rr[0][0] if rr else None
            if cache[ck] is not None and cache[ck] not in out:
                out.append(cache[ck])
    return out


def _show(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, str) and lengths.short(v) is not v:
        return str(lengths.short(v))
    s = json.dumps(v, ensure_ascii=False)
    return s if len(s) <= 40 else s[:37] + "..."


def _name_match(src: Engine, rd: Reader, scat: Catalog, params: list, cols: dict, rowcount: dict,
                notes: list, keys: set | None = None, by_text: dict | None = None) -> tuple:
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
                elif keys and (t, cl_) in keys and any(
                        cl_.startswith(nm + "_") or cl_ == nm + "id" or
                        (t[1] in (nm, nm + "s", nm + "es") and sum(k[0] == t for k in keys) == 1) for nm in names):
                    suffix.append((t, c))
        cand.append(exact or suffix or (by_text or {}).get(len(cand), []))
    tabs = {t for cs in cand for t, _ in cs}
    for t in sorted(tabs):
        if t not in rowcount:
            rr, _ = rd.rows("SELECT %s(*) FROM %s" % (src.fn("COUNT"), src.qname(scat.tables[t].schema, scat.tables[t].name)))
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
        rows, _ = rd.rows("SELECT %s FROM %s" % (", ".join("%s(%s), %s(%s)" % (src.fn("MIN"), src.quote(c), src.fn("MAX"), src.quote(c))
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


def float_pair(a: dict, b: dict) -> bool:
    """Two results compared as floating values: both numbers, not NULL, at least one of a floating type."""
    if a.get("value") is None or b.get("value") is None:
        return False
    fa, fb = type_family(a.get("type")), type_family(b.get("type"))
    return "float" in (fa, fb) and {fa, fb} <= {"float", "exact"}


def _stable(o1: dict, o2: dict) -> bool:
    if o1["kind"] != o2["kind"]:  # a limit, or a read not made (`timeouts`), is never a result
        return o1["kind"] in ("limit", NOT_MADE) or o2["kind"] in ("limit", NOT_MADE)
    if o1["kind"] != "value":
        return True
    return same_value(o1, o2) == "same"


def _too_long(side: str, eng: Engine, fn: Function, failed: dict, other: dict) -> str:
    """Why a call is set aside, or '': this side failed with a size error at the return of a character result
    (`Engine.return_too_long`: Oracle's ORA-06502 at the RETURN, called from SQL), and the other side's value is a
    text longer than this side's SQL returns. Not a difference: this side's result was never seen."""
    if failed["kind"] != "error" or other["kind"] != "value" or not isinstance(other.get("value"), str):
        return ""
    how = getattr(eng, "return_too_long", None)
    limit = how(failed.get("error", ""), fn) if how is not None else None
    size = len(other["value"].encode("utf-8"))
    if not limit or size <= limit:
        return ""
    return "the %s's result is longer than its SQL returns (at most %d bytes; the other side returned %d), so it " \
           "was not compared" % (side, limit, size)


def run_calls(src: Engine, tgt: Engine, fp: FnPair, tuples: list[dict], timeout_s: int) -> tuple[list, list, int]:
    """Make the calls of the given tuples: each on both sides, every tuple a second time after the first pass (a side
    whose first call reached the time limit is not called again); each call in a transaction rolled back right after
    the fetch. A tuple holding a number of more than MAX_NUMBER_DIGITS significant digits is not called (the tuples
    and the proposals are checked before; this is the last guard). The calls are made in turns over the sources of
    their values (`in_turns`) and listed in the tuples' order. Once TIMEOUTS_TO_STOP of the function's calls have run
    out of time over the run (fp.stopper, `timeouts`), no further call is made: the calls left get the outcome
    NOT_MADE. Returns (calls with their outcomes, unstable calls, statements made)."""
    if fp.stopper is None:
        fp.stopper = Stopper("function %s" % fp.name, timeout_s)
    stop = fp.stopper
    calls, unfit = [], []
    for tp in tuples:
        if not both_hold(tp["values"]):
            log.warning("function %s: tuple %s not called: %s", fp.name, tp["tid"], NUMBER_TOO_LONG)
            continue
        c = {"tid": tp["tid"], "origin": tp["origin"], "values": tp["values"], "note": tp.get("note", "")}
        c["values_from"] = origin_of(tp)
        for extra in ("from", "reasoning", "round"):
            if extra in tp:
                c[extra] = tp[extra]
        nf = fit_problems(src, tgt, fp, tp["values"])
        if nf:  # the verifier's own conversion would fail or change the value: never called
            c.update(source={"kind": NOT_FIT}, target={"kind": NOT_FIT}, outcome=NOT_FIT, not_fit=nf,
                     source_sql="", target_sql="")
            unfit.append(c)
            continue
        c["source_sql"], c["target_sql"] = src.call_sql(fp.src, tp["values"]), tgt.call_sql(fp.tgt, tp["values"])
        calls.append(c)
    made = 0
    constant = ConstantTime(tuples)
    order = constant.last(in_turns(calls))
    for c in order:
        if constant.over(c):
            continue
        for side, eng in (("source", src), ("target", tgt)):
            if stop.stopped or refused(src, tgt):  # out of time too often, or a side refused a write: no further call
                c[side] = {"kind": NOT_MADE}
                continue
            def once(side: str = side, eng: Engine = eng) -> dict:
                if side == "source" and fp.reset_source_state:
                    src.reset_package_state()
                return _outcome(eng.run_rolled_back(c["%s_sql" % side], timeout_s))
            lost: list = []
            began = time.time()
            c[side] = again_if_lost(once, side, lost)  # the server closed the connection: once more (`timeouts`)
            constant.add(c, side, time.time() - began)
            _note(c, lost)
            stop.see(c[side])
            made += 1
    calls = [c for c in calls if c["tid"] not in constant.left]
    order = [c for c in order if c["tid"] not in constant.left]
    unstable = []
    if fp.volatile and calls and not stop.stopped:
        time.sleep(SECOND_PASS_GAP_S)
    for c in order:
        for side, eng in (("source", src), ("target", tgt)):
            o1 = c[side]
            if o1["kind"] in ("limit", NOT_MADE) or o1.get("lost_connection"):
                continue  # a limit is never a result of the function, and a call lost twice is not tried a third time
            if stop.stopped:
                stop.repeats_not_made += 1
                continue
            if refused(src, tgt):  # a read-only side refused a write: the function is left out, nothing more is called
                continue
            def again(side: str = side, eng: Engine = eng) -> dict:
                if side == "source" and fp.reset_source_state:
                    src.reset_package_state()
                return _outcome(eng.run_rolled_back(c["%s_sql" % side], timeout_s))
            lost = []
            o2 = again_if_lost(again, side, lost)
            _note(c, lost)
            stop.see(o2)
            made += 1
            c.setdefault("second", {})[side] = o2
            if not _stable(o1, o2):
                unstable.append({"tid": c["tid"], "side": side, "first": o1, "second": o2,
                                 "sql": c["%s_sql" % side]})
    made += _through_plsql(src, tgt, fp, calls, unstable, timeout_s)
    for c in calls:
        s, t = c["source"], c["target"]
        if s["kind"] == NOT_MADE and t["kind"] == NOT_MADE:
            c["outcome"] = NOT_MADE
        elif s["kind"] in ("limit", NOT_MADE) or t["kind"] in ("limit", NOT_MADE):
            c["outcome"] = "limit"
        elif s["kind"] == "value" and t["kind"] == "value":
            c["outcome"] = same_value(s, t)
            if float_pair(s, t):
                c["float_pair"] = True
                if c["outcome"] == "same" and not values_equal(s["value"], t["value"], tol=False):
                    c["float_tolerance"] = True  # agreed only at the built-in relative tolerance
        elif _too_long("source", src, fp.src, s, t) or _too_long("target", tgt, fp.tgt, t, s):
            c["outcome"] = SET_ASIDE
            c["set_aside"] = _too_long("source", src, fp.src, s, t) or _too_long("target", tgt, fp.tgt, t, s)
            if c.get("through_plsql"):
                c["set_aside"] += "; called from PL/SQL too, which hands back at most 32767 bytes, it failed again"
        elif s["kind"] == "value":
            c["outcome"] = "error_target"
        elif t["kind"] == "value":
            c["outcome"] = "error_source"
        else:
            c["outcome"] = "error_both"
            why = sqlstates_differ(src, tgt, s.get("error", ""), t.get("error", ""))
            if why:  # upgrade mode: both failed, with different SQLSTATEs (the messages are not compared)
                c["outcome"] = "differs"
                c["sqlstates_differ"] = why
        if unstable or fp.volatile:  # a function variable by nature: its stable one-sided calls are marked too
            mark = stable_difference(c)
            if mark:
                c["stable_difference"] = mark
    return calls + unfit, unstable, made


def _through_plsql(src: Engine, tgt: Engine, fp: FnPair, calls: list, unstable: list, timeout_s: int) -> int:
    """Phase 3, the 4000-byte limit removed: a call that one side failed because its character result is longer
    than its SQL returns (`_too_long`) is made again on that side, both reads, from a PL/SQL block of the tool's own
    (`OracleEngine.call_block`), where a VARCHAR2 result of up to 32767 bytes (a CLOB of any length) is handed back.
    The call then compares that result. When the block cannot fetch it either, the call stays set aside. These calls
    count towards the function's calls that ran out of time (fp.stopper) and are not made once it is stopped.
    Returns the statements made."""
    made = 0
    stop = fp.stopper
    for c in calls:
        for side, eng, fn, other in (("source", src, fp.src, "target"), ("target", tgt, fp.tgt, "source")):
            if not hasattr(eng, "call_block") or not _too_long(side, eng, fn, c[side], c[other]):
                continue
            if stop is not None and stop.stopped:
                continue  # not made again: the call stays set aside as it is
            reads = []
            text = ""
            for _ in range(2):
                if stop is not None and stop.stopped:
                    reads.append({"kind": NOT_MADE})
                    stop.repeats_not_made += 1
                    continue
                got: dict = {}

                def block(eng: Engine = eng, fn: Function = fn) -> dict:
                    got["text"], o_ = eng.call_block_rolled_back(fn, list(fn.params), list(c["values"]), fn.returns,
                                                                 timeout_s)  # type: ignore[attr-defined]
                    return o_
                lost = []
                o = again_if_lost(block, side, lost)
                text = got["text"]
                _note(c, lost)
                made += 1
                if stop is not None:
                    stop.see(o)
                out = (o.get("outputs") or {}).get("return")
                if o["kind"] == "value" and out is not None:
                    reads.append({"kind": "value", "value": out["value"], "type": out["type"]})
                else:
                    reads.append({"kind": o["kind"], "error": o.get("error", ""), "limit": o.get("limit", "")}
                                 if o["kind"] != "value" else {"kind": "error", "error": "no result"})
            c[side] = reads[0]
            c.setdefault("second", {})[side] = reads[1]
            c["%s_sql" % side] = text
            c["through_plsql"] = side
            if not _stable(reads[0], reads[1]):
                unstable.append({"tid": c["tid"], "side": side, "first": reads[0], "second": reads[1], "sql": text})
    return made


def _note(c: dict, notes: list) -> None:
    """Add notes to a call's note (a call made again after a lost connection)."""
    for n in notes:
        c["note"] = (c["note"] + "; " if c.get("note") else "") + n


def state_read_text(rec: dict) -> str:
    """The reason's tail for a routine that reads package variables only another routine sets, or ''."""
    r = rec.get("package_state_read") or {}
    names = "; ".join("%s %s" % (side, ", ".join(r[side])) for side in ("source", "target") if r.get(side))
    if not names:
        return ""
    return "; it reads package variables that another routine sets (%s): it was called in a fresh session state, " \
           "so its behaviour after a set-up call was not compared" % names


def stable_difference(c: dict) -> str:
    """For a call made twice on both sides: 'error on the source', 'error on the target', 'NULL on the source' or
    'NULL on the target' when both reads show that same one-sided outcome (the other side returned a value, not NULL,
    both times, whatever the value), else ''. Such a call is a difference even when the function's values change
    between reads."""
    second = c.get("second") or {}
    if "source" not in second or "target" not in second:
        return ""
    reads = {"source": (c["source"], second["source"]), "target": (c["target"], second["target"])}
    for side, other in (("source", "target"), ("target", "source")):
        mine, theirs = reads[side], reads[other]
        if not all(o["kind"] == "value" and o.get("value") is not None for o in theirs):
            continue
        if all(o["kind"] == "error" for o in mine):
            return "error on the " + side
        if all(o["kind"] == "value" and o.get("value") is None for o in mine):
            return "NULL on the " + side
    return ""


def check_function(src: Engine, tgt: Engine, fp: FnPair, tuples: dict, timeout_s: int,
                   keep: dict | None = None) -> dict[str, Any]:
    """Call the function with every tuple and judge it. keep (the model mode) receives the calls as made and the
    unstable calls, so that further calls can be judged with them."""
    t0 = time.time()
    calls, unstable, made = run_calls(src, tgt, fp, tuples["tuples"], timeout_s)
    if keep is not None:
        keep["calls"], keep["unstable"] = calls, unstable
    rec: dict[str, Any] = {
        "kind": "function", "source": fp.src.qualified, "target": fp.tgt.qualified,
        "params": [[p.name, p.type, q.cast_type or q.type] for p, q in zip(fp.src.params, fp.tgt.params)],
        "returns": [fp.src.returns, fp.tgt.returns], "data_from": tuples["data_from"],
        "notes": fp.notes + tuples["notes"], "tuples": {}, "calls_made": made, "outcomes": {}, "ways": []}
    if fp.package:
        rec["package"], rec["paired_by"] = fp.package, fp.paired_by
        if fp.state:
            rec["package_state"] = fp.state
    left = constants_not_tried(tuples.get("constants") or [], [p.name for p in fp.src.params], calls)
    if left and not fp.stopper.stopped:  # type: ignore[union-attr]  # a stopped routine's calls not made are told already
        rec["constants_not_tried"] = left
    null_sides = [side for side, e in (("source", src), ("target", tgt)) if getattr(e, "empty_string_is_null", False)]
    if null_sides:
        rec["empty_string_is_null_on"] = null_sides
    if fp.volatile:  # its text reaches a clock or a random value: variable by nature, whatever its two reads showed
        rec["variable_by_nature"] = fp.clock_note or clock.NOTE
    if fp.state_read:  # package variables only another routine sets (J3): named, and said in the notes and reason
        rec["package_state_read"] = fp.state_read
        rec["notes"] = rec["notes"] + [state_read_text(rec)[2:]]
    return judge(rec, fp, calls, unstable, t0)


def judge(rec: dict, fp: FnPair, calls: list, unstable: list, t0: float) -> dict[str, Any]:
    """The verdict of a function from all its calls (the rule in the module text). Sets the record's counts, calls,
    ways, evidence, verdict and reason. With tolerance rules in force (fp.rules), the strict reading is kept under
    "strict" and the verdict is the reading in which every call whose two results agree under a rule counts as the
    same; each such call carries `agrees_under` (the rule) in the list of calls, its outcome staying the strict one.
    The flag differs_only_with_empty_string belongs to a reading: the record's flag to the record's verdict (the
    reading under the rules), the strict reading's to "strict"; calls set aside (too_long) and calls not made
    (not_fit) are the same in both readings, since a rule only ever applies to two values that were compared."""
    _judge(rec, fp, calls, unstable, t0)
    strict_flags = {f: bool(rec.get(f)) for f in FLAGS}
    rules = fp.rules
    if rules is None or not rules.active:
        rec["strict"] = {k: rec[k] for k in ("verdict", "verdict_text", "reason", "fingerprint") if k in rec}
        _strict_flag(rec, strict_flags)
        rec["agree_only_under"] = {}
        return rec
    under: dict[int, str] = {}
    for i, c in enumerate(calls):
        if c["outcome"] == "differs":
            r = tolerance.call_rule(c["source"], c["target"], rules)
            if r:
                under[i] = r
    aside = edges_set_aside(calls, rules, set(under))
    counts = collections.Counter(under.values())
    if aside:
        counts[tolerance.EDGES] = len(aside)
    if not under and not aside:
        tolerance.apply_reading(rec, None, counts, rules)
        _strict_flag(rec, strict_flags)
        return rec
    strict = {k: rec[k] for k in ("verdict", "verdict_text", "reason", "ways", "evidence", "fingerprint") if k in rec}
    shown, outcomes = rec["calls"], rec["outcomes"]
    _judge(rec, fp, [dict(c, outcome="same") if i in under else dict(c, outcome=tolerance.EDGES_ASIDE) if i in aside
                     else c for i, c in enumerate(calls)], unstable, t0)
    reading = {k: rec[k] for k in ("verdict", "verdict_text", "reason", "ways", "evidence", "fingerprint") if k in rec}
    if reading["verdict"] == NO_DIFFERENCE and under:
        reading["reason"] += "; of them %d agree only under the rules in force (%s)" % (len(under), ", ".join(
            "%s: %d" % (rules.label(r), counts[r]) for r in tolerance.ORDER if counts.get(r) and r != tolerance.EDGES))
    for k, v in strict.items():
        rec[k] = v
    rec["calls"], rec["outcomes"] = shown, outcomes
    for i, r in under.items():
        rec["calls"][i]["agrees_under"] = r
    for i in aside:
        rec["calls"][i]["set_aside_under"] = tolerance.EDGES
    tolerance.apply_reading(rec, reading, counts, rules)
    _strict_flag(rec, strict_flags)  # the record's own flags are the reading's, set by the second _judge
    return rec


NOT_IN_AGREEMENT = ("differs", "error_source", "error_target", "not_comparable")


def edges_set_aside(calls: list, rules: Any, skip: set | None = None) -> set[int]:
    """Under the rule number_edges_set_aside: the indexes of the calls (or statements) not in agreement that pass a
    number at the edges of the engines' number types (`at_number_edges`), which the reading under the rules sets
    aside; else none."""
    if rules is None or not getattr(rules, "number_edges_set_aside", False):
        return set()
    return {i for i, c in enumerate(calls) if i not in (skip or set()) and c.get("outcome") in NOT_IN_AGREEMENT
            and at_number_edges(c)}


def edges_aside_text(n: int, noun: str = "call") -> str:
    """The reason's tail for the calls set aside under the rule number_edges_set_aside."""
    return "; %s set aside under the rule %s: %s at the edges of the engines' number types and %s not in " \
           "agreement" % (n_more(n) + " " + noun + ("" if n == 1 else "s"), tolerance.EDGES,
                          "it passes a number" if n == 1 else "they pass numbers", "is" if n == 1 else "are")


def cannot_tell_too_long(o: dict) -> bool:
    """A function record CANNOT TELL because every call that could be judged was set aside as too long (outcome
    too_long, SET_ASIDE): not a difference and not an agreement, whatever an earlier run said."""
    return o.get("kind") == "function" and o.get("verdict") == CANNOT and bool(o.get("calls_set_aside"))


def set_aside_or_not_made(o: dict) -> dict[str, int]:
    """The calls of a function record that were not compared: {"too_long": n, "not_fit": n, "not_made_time_limit": n}
    (zero counts left out)."""
    out = o.get("outcomes") or {}
    return {k: int(out[k]) for k in (SET_ASIDE, NOT_FIT, NOT_MADE, "too_many_rows") if out.get(k)}


FLAGS = ("differs_only_with_empty_string", "differs_only_at_number_edges")  # flags that belong to a reading


def _strict_flag(rec: dict, flags: dict) -> None:
    """The strict reading's flags (FLAGS: differs_only_with_empty_string, differs_only_at_number_edges), under
    "strict" (absent when False)."""
    for f in FLAGS:
        if flags.get(f):
            rec["strict"][f] = True
        else:
            rec["strict"].pop(f, None)


def _judge(rec: dict, fp: FnPair, calls: list, unstable: list, t0: float) -> dict[str, Any]:
    """One reading of a function from its calls (`_verdict`), with its fingerprint when it differs and the count of
    value pairs that agreed only at the built-in float tolerance."""
    _verdict(rec, fp, calls, unstable, t0)
    if rec.get("variable_by_nature") and rec["verdict"] != UNDEFINED:
        rec["reason"] = (rec["reason"] + "; " if rec["reason"] else "") + rec["variable_by_nature"]
    rec["reason"] += state_read_text(rec)
    rec.pop("fingerprint", None)
    if rec["verdict"] in DIFFERS:
        rec["fingerprint"] = fingerprint.of_calls(fingerprint.found_calls(rec))
    _float_note(rec, fp, calls)
    return rec


def _float_note(rec: dict, fp: FnPair, calls: list) -> None:
    """`float_tolerance` on a function some of whose calls compared a floating value with a number: how many such
    value pairs were compared, how many agreed only at the built-in relative tolerance (compare.REL_TOL) and, with
    significant_digits in force, how many of those would differ at that many digits (the built-in tolerance
    governs: the rule never makes a comparison stricter)."""
    rec.pop("float_tolerance", None)
    pairs = [c for c in calls if c.get("float_pair")]
    if not pairs:
        return
    loose = [c for c in pairs if c.get("float_tolerance")]
    ft: dict[str, Any] = {"rel_tol": REL_TOL, "value_pairs": len(pairs), "agreed_only_at_tolerance": len(loose)}
    n = getattr(fp.rules, "significant_digits", None) if fp.rules is not None else None
    if n:
        ft["significant_digits"] = n
        ft["would_differ_at_significant_digits"] = sum(
            not tolerance.digits_agree(c["source"]["value"], c["target"]["value"], n) for c in loose)
    rec["float_tolerance"] = ft


def _verdict(rec: dict, fp: FnPair, calls: list, unstable: list, t0: float) -> dict[str, Any]:
    for k in ("n", "unstable_calls", "differs_only_with_empty_string", "differs_only_at_number_edges",
              "calls_set_aside", "not_repeatable", timeouts.FIELD):
        rec.pop(k, None)
    counts = collections.Counter(c["outcome"] for c in calls)
    origins = collections.Counter(c["origin"] for c in calls if c["outcome"] not in (NOT_FIT, NOT_MADE))
    rec["calls_by_origin"] = dict(collections.Counter(origin_of(c) for c in calls
                                                      if c["outcome"] not in (NOT_FIT, NOT_MADE)))
    stopped = fp.stopper.record(counts.get(NOT_MADE, 0)) if fp.stopper is not None else None
    if stopped:  # its calls kept running out of time: the calls not made (`timeouts`)
        rec[timeouts.FIELD] = stopped
    stop_tail = timeouts.not_made_text(rec)
    # the calls made: neither those not made because an argument does not fit nor those not made after the stop
    n_listed = len(calls) - counts.get(NOT_MADE, 0) - counts.get(NOT_FIT, 0) - counts.get(tolerance.EDGES_ASIDE, 0)
    edges_tail = edges_aside_text(counts[tolerance.EDGES_ASIDE]) if counts.get(tolerance.EDGES_ASIDE) else ""
    narrowed = narrowing(fp, calls)
    rec.pop("narrowed", None)
    if narrowed:
        rec["narrowed"] = narrowed
    rec["notes"] = [n for n in rec.get("notes", []) if not n.startswith("does not fit: ")] + [
        "does not fit: " + x["note"] for x in narrowed]
    rec["tuples"] = dict(origins)
    rec["outcomes"] = dict(counts)
    rec["ways"] = []
    rec["calls"] = [dict(_show_call(c), outcome=c["outcome"]) for c in calls]
    differ = [c for c in calls if c["outcome"] == "differs"]
    one_sided = [c for c in calls if c["outcome"] in ("error_source", "error_target")]
    if unstable:
        # a result that changes between two reads: only a call whose two reads show the same one-sided outcome (an
        # error on the same one side, or NULL on the same one side) counts; every other value is not repeatable
        differ = [c for c in differ if c.get("stable_difference")]
        one_sided = [c for c in one_sided if c.get("stable_difference")]
    aside = [c for c in calls if c["outcome"] == SET_ASIDE]
    if aside:
        rec["calls_set_aside"] = {"calls": len(aside), "why": aside[0]["set_aside"]}
    if one_sided:
        rec["ways"].append({"way": "error on one side", "calls": len(one_sided)})
    by_origin = collections.Counter(origin_of(c) for c in differ)
    proposed = [c for c in differ if c["origin"] == "proposed"]  # the model mode's calls (none without it)
    if differ:
        # from_the_data and edge_values (the fixed values of the tool) kept for readers of 0.1.0's report.json
        rec["ways"].append({"way": "changed value", "calls": len(differ), "by_origin": dict(by_origin),
                            "from_the_data": by_origin[ORIGIN_DATA], "edge_values": by_origin[ORIGIN_TOOL]})
        if proposed:
            rec["ways"][-1]["proposed"] = len(proposed)
    rec["evidence"] = {"differing_calls": [_show_call(c) for c in differ[:5]],
                       "one_sided_errors": [_show_call(c) for c in one_sided[:3]]}
    not_equal = differ + one_sided + [c for c in calls if c["outcome"] == "not_comparable" and not unstable]
    only_empty = ""
    if not_equal and all(any(v == "" for v in c["values"]) for c in not_equal):
        # every call not in agreement (values that differ, an error on one side) passes an empty string
        rec["differs_only_with_empty_string"] = True
        only_empty = "; %s ('')" % EMPTY_ONLY
        null_on = rec.get("empty_string_is_null_on") or []
        if len(null_on) == 1:
            only_empty += ", which the %s reads as NULL: the function received NULL there and '' on the %s" % (
                null_on[0], "target" if null_on[0] == "source" else "source")
    if not_equal and all(at_number_edges(c) for c in not_equal):
        # every call not in agreement passes a number at the edges of the engines' number types
        rec["differs_only_at_number_edges"] = True
        only_empty += "; %s" % EDGES_ONLY
    stop_tail = edges_tail + stop_tail
    if unstable:
        rec["unstable_calls"] = unstable[:3]
        u = unstable[0]
        moved = "the %s gave another result for the same call (%s) when called again" % (u["side"], u["tid"])
        if not differ and not one_sided:
            return _final(rec, UNDEFINED, moved + stop_tail, t0)
        rec["not_repeatable"] = "its values are otherwise not repeatable (%s); only the calls whose two reads show " \
                                "the same one-sided outcome are counted" % moved
    if differ:
        parts = ["%d with arguments %s" % (by_origin[ORIGIN_DATA], ORIGIN_DATA)]
        parts += ["%d %s" % (by_origin[o], o) for o in (ORIGIN_DATA_DAY, ORIGIN_LITERAL) if by_origin[o]]
        if by_origin[ORIGIN_NONE]:
            parts.append("%d with no arguments" % by_origin[ORIGIN_NONE])
        if by_origin[ORIGIN_TOOL]:
            parts.append("%d with fixed values of the tool" % by_origin[ORIGIN_TOOL])
        why = "%d of %d calls differ (%s" % (len(differ), n_listed, ", ".join(parts))
        if proposed:
            why += ", %d proposed (%s)" % (len(proposed), proposed[0].get("from", "proposer"))
        why += ")"
        states = [c for c in differ if c.get("sqlstates_differ")]
        if states:  # upgrade mode: calls that failed on both sides with different SQLSTATEs count among those
            why += "; %d of them fail%s on both sides with different SQLSTATEs (%s)" % (
                len(states), "s" if len(states) == 1 else "", states[0]["sqlstates_differ"])
        if one_sided:
            why += "; %s fail%s on one side only" % (n_more(len(one_sided)), "s" if len(one_sided) == 1 else "")
        why += only_empty
        if counts.get(NOT_FIT):
            why += "; %d more %s not made: an argument does not fit its parameter" % (
                counts[NOT_FIT], "was" if counts[NOT_FIT] == 1 else "were")
        if aside:
            why += "; %d more set aside: %s" % (len(aside), aside[0]["set_aside"])
        if rec.get("not_repeatable"):
            why += "; " + rec["not_repeatable"]
        return _final(rec, DIFFERENT, why + stop_tail, t0)
    if counts.get("not_comparable") and not unstable:
        c = next(c for c in calls if c["outcome"] == "not_comparable")
        a, b = c["source"].get("type") or fp.src.returns, c["target"].get("type") or fp.tgt.returns
        if enum_labels_differ(a, b):
            return _final(rec, SHAPE, "the two results are of enum types whose labels differ: %s%s" % (
                not_comparable_text("the result", a, b), stop_tail), t0)
        return _final(rec, SHAPE, "the two results are of types that cannot hold the same value (%s / %s)%s" % (
            a, b, stop_tail), t0)
    if one_sided:
        c = one_sided[0]
        side = "source" if c["outcome"] == "error_source" else "target"
        why = "%s on one side only; e.g. the %s: %s" % (fail_text(len(one_sided)), side, c[side]["error"][:200])
        why += only_empty + (("; " + rec["not_repeatable"]) if rec.get("not_repeatable") else "")
        return _final(rec, ERROR1, why + stop_tail, t0)
    if counts.get("same"):
        rec["n"] = counts["same"] + counts.get("error_both", 0)
        why = "%s: %d returned the same value on both sides, %d raised an error on both sides" % (
            calls_text(rec["n"]), counts["same"], counts.get("error_both", 0))
        if counts.get("limit"):
            why += "; %s reached the time limit and %s not counted" % (n_more(counts["limit"]),
                                                                      is_are(counts["limit"]))
        if counts.get(NOT_FIT):
            why += "; %d more %s not made: an argument does not fit its parameter" % (
                counts[NOT_FIT], "was" if counts[NOT_FIT] == 1 else "were")
        if aside:
            why += "; %d more set aside: %s" % (len(aside), aside[0]["set_aside"])
        return _final(rec, NO_DIFFERENCE, why + stop_tail, t0)
    if aside:
        return _final(rec, CANNOT, "%s%s%s" % (aside[0]["set_aside"], "" if len(aside) == 1 else
                                               " (%d calls; no other call could be judged)" % len(aside),
                                               stop_tail), t0)
    if counts.get(tolerance.EDGES_ASIDE) and not counts.get("error_both") and not counts.get("limit"):
        return _final(rec, CANNOT, "every call that could be judged was set aside under the rule %s (%d: %s)" % (
            tolerance.EDGES, counts[tolerance.EDGES_ASIDE], "they pass numbers at the edges of the engines' number "
            "types and are not in agreement"), t0)
    timed = [c for c in calls if c["outcome"] == "limit" and (ran_out_of_time(c["source"]) or
                                                               ran_out_of_time(c["target"]))]
    if counts.get("error_both"):
        why = both_failed_text([(c["source"].get("error", ""), c["target"].get("error", "")) for c in calls
                                if c["outcome"] == "error_both"], "function") + stop_tail
    elif timed and (stopped or len(timed) == counts.get("limit")):
        # no call could be compared: the calls ran out of time (and, once stopped, the others were not made)
        why = timeouts.cannot_tell_reason(rec, len(timed), (fp.stopper.timeout_s if fp.stopper is not None else 0))
        if len(timed) < counts.get("limit", 0):
            why += "; %d more reached another limit" % (counts["limit"] - len(timed))
    elif counts.get("limit"):
        why = "a limit was reached on every call"
    else:
        why = "no call was made: every argument tuple holds a value that does not fit a parameter"
    return _final(rec, CANNOT, why, t0)


def narrowing(fp: FnPair, calls: list) -> list[dict]:
    """Per parameter, the kinds of argument that the target could not be given while the source could (calls not
    made), as a note for the administrator: the port narrowed the parameter (a NUMBER that became bigint takes no
    fraction; an Oracle DATE that became a PostgreSQL date takes no time of day). A value neither side takes (a
    fraction for a BINARY_INTEGER that became integer: both hold the same whole numbers) or only the source refuses
    is no narrowing and gives no note; its calls are still listed as not made."""
    agg: dict[tuple, dict] = {}
    for c in calls:
        if c["outcome"] != NOT_FIT:
            continue
        refused_by_source = {x["index"] for x in c.get("not_fit", []) if x["side"] == "source"}
        for x in c.get("not_fit", []):
            if x["side"] != "target" or x["index"] in refused_by_source:
                continue
            k = (x["side"], x["index"])
            a = agg.setdefault(k, {"parameter": x["parameter"], "side": x["side"], "cannot_pass": [],
                                   "calls_not_made": 0, "examples": []})
            if x["why"] not in a["cannot_pass"]:
                a["cannot_pass"].append(x["why"])
            if len(a["examples"]) < 3 and x["value"] not in a["examples"]:
                a["examples"].append(x["value"])
            a["calls_not_made"] += 1
    out = []
    for (side, i), a in sorted(agg.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        sp = fp.src.params[i] if i < len(fp.src.params) else None
        tp = fp.tgt.params[i] if i < len(fp.tgt.params) else None
        a["source_type"], a["target_type"] = (sp.type if sp else ""), (tp.type if tp else "")
        a["note"] = ("parameter %s: the source parameter takes %s and the target parameter takes %s, so %s cannot "
                     "be passed to the %s; %d calls not made (for example %s)" % (
                         a["parameter"], a["source_type"], a["target_type"], " or ".join(a["cannot_pass"]),
                         side, a["calls_not_made"], ", ".join(_show(v) for v in a["examples"])))
        out.append(a)
    return out


def _show_call(c: dict) -> dict:
    """A call as the reports show it; a long text (an argument, a result, a literal of a statement) in short form,
    'a' x 32767 (`lengths.short`), never written out in full."""
    out = {"tid": c["tid"], "origin": c["origin"], "values_from": origin_of(c),
           "values": [lengths.short(v) for v in c["values"]],
           "source_sql": lengths.short_sql(c["source_sql"]), "target_sql": lengths.short_sql(c["target_sql"])}
    for side in ("source", "target"):
        o = c[side]
        if o["kind"] == NOT_FIT:
            out[side] = {"not_called": "an argument does not fit its parameter"}
        elif o["kind"] == NOT_MADE:
            out[side] = {"not_called": timeouts.NOT_CALLED}
        else:
            out[side] = lengths.short(o.get("value")) if o["kind"] == "value" else \
                {"error": o.get("error") or o.get("limit")}
    if c.get("not_fit"):
        out["not_fit"] = [dict({k: x[k] for k in ("side", "parameter", "why")}, value=lengths.short(x["value"]))
                          for x in c["not_fit"]]
    if c.get("set_aside"):
        out["set_aside"] = c["set_aside"]
    if c.get("stable_difference"):
        out["stable_difference"] = c["stable_difference"]
    if c.get("through_plsql"):  # phase 3: that side was called from PL/SQL (its result is longer than SQL returns)
        out["through_plsql"] = c["through_plsql"]
    if c.get("sqlstates_differ"):  # upgrade mode: both sides failed, with different SQLSTATEs
        out["sqlstates_differ"] = c["sqlstates_differ"]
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
