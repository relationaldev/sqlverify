"""Unusual values a parameter receives only when the routine's text shows what it does with it: a further source of
values (`functions.build_tuples`, origin ORIGIN_UNUSUAL, source SOURCE_UNUSUAL), for functions and for routines compared
by their effects, with a budget of its own (MAX_UNUSUAL calls per routine) that takes no call from another source.

A difference that shows only for some values: extract(quarter from a negative interval), to_number(text, 'RN'), the
decomposition of a character assigned in Unicode 16.0. So, per parameter:
  (a) an interval parameter (a PostgreSQL source; an Oracle interval is written otherwise and is not given these):
      negative intervals and mixes of signs between months, days and time (INTERVALS);
  (b) a text parameter that the routine's text passes as the format of to_number, to_char, to_date or to_timestamp
      (the second argument): the documented format patterns most likely to read otherwise (FORMATS: roman numerals,
      time zones and offsets, ISO weeks, quarters, Julian days, scientific notation, signs);
  (c) a text parameter that the routine's text passes to normalize, is_normalized, upper, lower, initcap, casefold,
      unicode_assigned, a regular expression match or SIMILAR TO: texts holding characters assigned in recent Unicode
      versions (UNICODE_TEXTS: 15.1 and 16.0, whose decompositions, case mappings and character classes newer servers
      know and older ones do not).
The parameters take their values in turns; the others keep the base tuple's values.
"""
from __future__ import annotations

import re

from .sources import strip_comments

MAX_UNUSUAL = 12  # calls this source makes at most per routine (its own budget, `functions.build_tuples`)

INTERVALS = [
    ("-1 days", "a negative interval of days"),
    ("-1 mons", "a negative interval of months"),
    ("-1 mons +15 days", "months negative, days positive"),
    ("1 mons -40 days", "months positive, days negative"),
    ("-3 days +02:00:00", "days negative, time positive"),
    ("-01:30:00", "a negative time"),
    ("-1 years -2 mons", "a negative interval of years and months"),
    ("-4 mons", "a negative interval of four months"),
    ("-13 mons", "a negative interval of thirteen months"),
    ("-15 days", "a negative interval of fifteen days"),
]
FORMATS = [
    ("RN", "roman numerals (RN)"),
    ("FMRN", "roman numerals without padding (FMRN)"),
    ("YYYY-MM-DD HH24:MI TZ", "a time zone abbreviation (TZ)"),
    ("YYYY-MM-DD HH24:MI OF", "a time zone offset (OF)"),
    ("YYYY-MM-DD HH24:MI TZH:TZM", "time zone hours and minutes (TZH:TZM)"),
    ("IYYY-IW-ID", "ISO year, week and day (IYYY-IW-ID)"),
    ("Q", "the quarter (Q)"),
    ("J", "the Julian day (J)"),
    ("9.99EEEE", "scientific notation (EEEE)"),
    ("S9999.99", "a sign anchored to the number (S)"),
    ("FM9990.00MI", "a trailing minus sign (MI)"),
    ("DDDTH", "the day of the year with its ordinal suffix (DDDTH)"),
]
# characters assigned in Unicode 16.0 (PostgreSQL 18) and 15.1 (PostgreSQL 17): each with a decomposition, a case pair
# or a character class that a newer server knows
UNICODE_TEXTS = [
    ("\U000105c9", "U+105C9, assigned in Unicode 16.0 (Todhri, with a compatibility decomposition)"),
    ("\U00010d70", "U+10D70, assigned in Unicode 16.0 (Garay small letter, upper case U+10D50)"),
    ("\U00010d50", "U+10D50, assigned in Unicode 16.0 (Garay capital letter, lower case U+10D70)"),
    ("ᲊ", "U+1C8A, assigned in Unicode 16.0 (Cyrillic small letter, upper case U+1C89)"),
    ("Ɤ", "U+A7CB, assigned in Unicode 16.0 (Latin capital letter, lower case U+0264)"),
    ("\U0002ebf0", "U+2EBF0, assigned in Unicode 15.1 (a CJK ideograph)"),
    ("a\U000105c9b", "a text with U+105C9 between ASCII letters"),
]

_FORMAT_CALL = r"\bto_(?:number|char|date|timestamp)\s*\(\s*[^;]*?,\s*(?:[a-z_][a-z0-9_$]*\s*\.\s*)?%s\s*[,)]"
_UNICODE_CALL = (r"\b(?:normalize|is_normalized|upper|lower|initcap|casefold|unicode_assigned|nls_upper|nls_lower|"
                 r"regexp_\w+)\s*\(\s*(?:[a-z_][a-z0-9_$]*\s*\.\s*)?%s\b|(?<![\w$.])%s\s*(?:!?~\*?|similar\s+to\b|"
                 r"(?:not\s+)?similar\b|is\s+(?:nf[ckd]+\s+)?normalized\b)")


def _uses(text: str, pattern: str, name: str) -> bool:
    n = re.escape(name.strip('"'))
    return bool(re.search(pattern.replace("%s", n), text, re.I | re.S))


def values_for(param_name: str, param_type: str, k: str, engine: str, texts: list[str]) -> list[tuple[str, str]]:
    """[(value, label)] this source gives the parameter, in order ([] for none): see the module text. texts: the
    routine's own text and those of the units it reaches (either side)."""
    name = (param_name or "").strip()
    if not name or name.startswith("$"):
        return []
    text = "\n".join(strip_comments(t or "") for t in texts)
    t = (param_type or "").lower().strip()
    if engine == "postgres" and re.match(r"^(?:pg_catalog\.)?interval\b", t):
        return list(INTERVALS)
    if k != "text":
        return []
    out: list[tuple[str, str]] = []
    if _uses(text, _FORMAT_CALL, name):
        out += FORMATS
    if _uses(text, _UNICODE_CALL, name):
        out += UNICODE_TEXTS
    return out


__all__ = ["MAX_UNUSUAL", "INTERVALS", "FORMATS", "UNICODE_TEXTS", "values_for"]
