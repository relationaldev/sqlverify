"""Which views and functions reach a clock or a random value, read from their texts.

Such an object's result is by nature not repeatable. When its two results happen to agree on one run (both sides read
in the same second), it is still read again (a view) or called a second time (a function) more than one second
later, so that it comes out UNDEFINED ON THIS DATA on every run, not SAME on one run and UNDEFINED on the next. The
list below only decides where this extra read is made: an object is UNDEFINED only when its result did change.

A view or function reaches a clock or a random value when its own text, or the text of any function, procedure,
package or view it names (followed through every unit it names in turn), names one of CLOCK (as a word, any case),
or Db2's `CURRENT DATE`, `CURRENT TIME`, `CURRENT TIMESTAMP` (two words), or holds one of PostgreSQL's special date
inputs as a string literal ('now', 'today', 'tomorrow', 'yesterday', read when cast to a date or time). A word that
only looks like one (a column named `now`) costs one more read, and makes the object variable by nature (below).
`reaching` follows the units a text names (a function name on PostgreSQL, SQL Server, Db2: one routine each, its
overloads together); on an Oracle source the reading is made routine by routine through the packages instead
(`packages.ClockReach`), since one package unit holds many routines.

Such an object is also VARIABLE BY NATURE (`NOTE`), whatever its two reads showed: its values may move between two
runs even when they did not move between the two reads of one run (a clock of minutes, a code that changes every 30
seconds). Its verdict within a run is what the calls or reads show; but its fingerprint holds only what is stable
(which side fails, or returns NULL, on both reads), never its values, and in Since the last run a move of its values
alone is never NEW, FIXED or CHANGED (`history`).
"""
from __future__ import annotations

import re

from .engines.base import Catalog
from .sources import clean, comment_end

CLOCK = frozenset((
    # Oracle
    "sysdate", "systimestamp", "current_date", "current_timestamp", "localtimestamp", "dbms_random", "sys_guid",
    "randomnumber", "randominteger", "randombytes", "get_time", "get_cpu_time",
    # PostgreSQL
    "now", "clock_timestamp", "statement_timestamp", "transaction_timestamp", "timeofday", "random",
    "random_normal", "gen_random_uuid", "uuid_generate_v1", "uuid_generate_v1mc", "uuid_generate_v4", "localtime",
    "current_time", "txid_current", "pg_current_xact_id",
    # SQL Server
    "getdate", "getutcdate", "sysdatetime", "sysutcdatetime", "sysdatetimeoffset", "newid", "newsequentialid",
    "rand", "crypt_gen_random",
    # Db2
    "generate_unique",
    # PostgreSQL extensions and later versions: pgcrypto's random bytes and salts, tablefunc's normal_rand, the random UUIDs of PostgreSQL 18
    "gen_random_bytes", "gen_salt", "normal_rand", "uuidv4", "uuidv7",
))
SPECIAL = frozenset(("now", "today", "tomorrow", "yesterday"))  # PostgreSQL's special date inputs, as literals
NOTE = "its values depend on the clock or on chance (its text, or a routine or view it reaches, names a clock or a " \
       "random value): between two runs only what is stable is compared (which side fails or returns NULL), never its values"
_DB2 = re.compile(r"\bcurrent\s+(date|time|timestamp)\b")
_WORD = re.compile(r"[^\W\d][\w$#]*")


def _words(text: str, engine: str = "") -> set[str]:
    return set(_WORD.findall(clean(text or "", engine)))


def literals(text: str, engine: str = "") -> list[str]:
    """The string literals of a text (comments skipped; '' inside a literal read as one quote), as written."""
    s = text or ""
    out, i, n = [], 0, len(s)
    while i < n:
        ch = s[i]
        if ch == "'":
            j, buf = i + 1, []
            while j < n:
                if s[j] == "'" and j + 1 < n and s[j + 1] == "'":
                    buf.append("'")
                    j += 2
                    continue
                if s[j] == "'":
                    break
                buf.append(s[j])
                j += 1
            out.append("".join(buf))
            i = j + 1
            continue
        if s.startswith(("--", "/*"), i):
            i = comment_end(s, i, engine)
            continue
        i += 1
    return out


def _direct(text: str, engine: str = "") -> bool:
    c = clean(text or "", engine)
    if CLOCK & set(_WORD.findall(c)) or _DB2.search(c):
        return True
    return any(x.strip().lower() in SPECIAL for x in literals(text, engine))


direct = _direct  # a text names a clock or a random value (itself, not through what it names)


def reaching(cat: Catalog, engine: str = "") -> tuple[set, set]:
    """(keys of the views, lower-case names of the units) whose texts reach a clock or a random value, directly or
    through the units and views they name. engine: the engine whose texts they are (`sources.clean`)."""
    texts: dict[str, str] = {}
    for name, src in cat.units.items():
        texts[name] = texts.get(name, "") + "\n" + (src or "")
    vnames: dict[str, list] = {}
    for k, v in cat.views.items():
        vnames.setdefault(k[1], []).append(k)
        texts["view:" + k[0] + "." + k[1]] = v.text or ""
    direct = {n for n, t in sorted(texts.items()) if _direct(t, engine)}
    words = {n: _words(t, engine) for n, t in texts.items()}
    reached = set(direct)
    changed = True
    while changed:  # a fixed point over the names each text holds
        changed = False
        for n in sorted(texts):
            if n in reached:
                continue
            ws = words[n]
            hit = any(u in reached for u in ws if u in cat.units) or any(
                "view:%s.%s" % k in reached for w in ws for k in vnames.get(w, ()))
            if hit:
                reached.add(n)
                changed = True
    views = {k for k in cat.views if "view:%s.%s" % k in reached}
    units = {n for n in cat.units if n in reached}
    return views, units


def function_reaches(text: str, units: set, cat_units: dict, own: str = "", engine: str = "") -> bool:
    """A function's own text names a clock or a random value, or a unit that reaches one. `own`: the function's own
    name, which in its text is its header (or a call of itself), never another unit: an overload of the same name
    that reaches a clock does not make it reach one."""
    if _direct(text, engine):
        return True
    return any(w in units for w in _words(text, engine) if w in cat_units and w != own)
