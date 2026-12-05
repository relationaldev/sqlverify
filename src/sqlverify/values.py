"""Canonical values.

Every engine adapter turns what its driver returns into one JSON-friendly form, so that two engines are compared
value by value and not by how their clients print:

    NULL -> None                  boolean -> bool                 integer -> int
    exact decimal -> {"dec": "1.5"} (no trailing zeros, full precision)
    floating -> float, or "NaN" / "Inf" / "-Inf"
    date -> "D:2024-02-29"        timestamp -> "TS:2024-02-29 10:00:00.5" (fraction without trailing zeros)
    timestamp with zone -> "TSZ:" + the UTC instant                time -> "T:23:59:59.999"
    interval -> "I:<months>mon <microseconds>us" when it can be read, else "I:" + the engine's text
    binary -> "HEX:00ff"          text -> str
"""
from __future__ import annotations

import datetime as dt
import decimal
import math
import re
import struct
from typing import Any

# Decimals are normalised in a context wide enough for any engine's exact numbers (Oracle NUMBER carries up to 40
# significant digits), so two values that differ in their 30th digit stay different.
_WIDE = decimal.Context(prec=100)

Canon = Any  # a canonical value (see the module text)


def dec_text(v: decimal.Decimal) -> str:
    """An exact decimal as plain text without trailing zeros, at full precision."""
    if v == 0:
        return "0"
    return format(v.normalize(_WIDE), "f")


def dec(v: decimal.Decimal | int | str) -> dict:
    return {"dec": dec_text(decimal.Decimal(v))}


def _frac(s: str) -> str:
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def ts_text(s: str) -> str:
    """A timestamp's text from a server ('2020-01-01 10:00:00.500000') -> canonical."""
    return "TS:" + _frac(s.strip().replace("T", " "))


_ZONED = re.compile(r"^(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d)(?:\.(\d+))?\s*(?:([+-])(\d\d)(?::?(\d\d))?(?::?(\d\d))?|Z)?$")


def instant(v: str) -> str:
    """A timestamp with a time zone ("TSZ:...") -> the same instant written as a timestamp at UTC ("TS:...").

    The adapters already put a value with a zone at UTC (every session runs in UTC), so this mostly changes the tag;
    a text that still carries an offset ('2020-01-01 10:00:00+05:30') is moved to UTC first. A text that cannot be
    read ('infinity', a year before 1 or after 9999) keeps its text under the tag "TS:". A value without "TSZ:" is
    returned unchanged. Used only to compare: a timestamp without a zone is read as a time at UTC (see the README)."""
    if not isinstance(v, str) or not v.startswith("TSZ:"):
        return v
    body = v[4:].strip()
    m = _ZONED.match(body)
    if not m:
        return "TS:" + body
    frac = (m.group(2) or "")
    try:
        t = dt.datetime.strptime(m.group(1).replace("T", " "), "%Y-%m-%d %H:%M:%S")
        if m.group(3):
            off = dt.timedelta(hours=int(m.group(4)), minutes=int(m.group(5) or 0), seconds=int(m.group(6) or 0))
            t = t - off if m.group(3) == "+" else t + off
    except (ValueError, OverflowError):
        return "TS:" + body
    return "TS:" + _frac(t.isoformat(sep=" ", timespec="seconds") + ("." + frac if frac else ""))


def f32(x: float) -> float:
    """A float rounded to 32 bits (for REAL and BINARY_FLOAT columns)."""
    try:
        return struct.unpack("f", struct.pack("f", x))[0]
    except OverflowError:
        return math.copysign(math.inf, x)


def canon(v: Any) -> Canon:
    """A Python value from any driver -> canonical form."""
    if v is None or isinstance(v, bool) or isinstance(v, int):
        return v
    if isinstance(v, float):
        if math.isnan(v):
            return "NaN"
        if math.isinf(v):
            return "Inf" if v > 0 else "-Inf"
        return v
    if isinstance(v, decimal.Decimal):
        if v.is_nan():
            return "NaN"
        if v.is_infinite():
            return "Inf" if v > 0 else "-Inf"
        return {"dec": dec_text(v)}
    if isinstance(v, dt.datetime):
        if v.tzinfo is not None:
            v = v.astimezone(dt.timezone.utc).replace(tzinfo=None)
            return "TSZ:" + _frac(v.isoformat(sep=" ", timespec="microseconds"))
        return "TS:" + _frac(v.isoformat(sep=" ", timespec="microseconds"))
    if isinstance(v, dt.date):
        return "D:" + v.isoformat()
    if isinstance(v, dt.time):
        return "T:" + _frac(v.replace(tzinfo=None).isoformat(timespec="microseconds"))
    if isinstance(v, dt.timedelta):
        us = (v.days * 86400 + v.seconds) * 1_000_000 + v.microseconds
        return "I:0mon %dus" % us
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "HEX:" + bytes(v).hex()
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):
        return [canon(x) for x in v]
    return "%s:%s" % (type(v).__name__, v)


def interval_text(s: str) -> str:
    """An interval's text in PostgreSQL's 'postgres' style -> "I:<months>mon <microseconds>us" (days counted as 24
    hours). A text that does not parse is kept as "I:" + text."""
    t = str(s).strip()
    months, us = 0, 0
    units = {"year": 12, "years": 12, "mon": 1, "mons": 1, "month": 1, "months": 1}
    for num, unit in re.findall(r"([+-]?\d+) (years?|mons?|months?|days?)", t):
        if unit.startswith("day"):
            us += int(num) * 86_400_000_000
        else:
            months += int(num) * units[unit]
    rest = re.sub(r"([+-]?\d+) (years?|mons?|months?|days?)", "", t).strip()
    if rest:
        m = re.fullmatch(r"([+-]?)(\d+):(\d\d):(\d\d)(?:\.(\d+))?", rest)
        if not m:
            return "I:" + t
        x = ((int(m.group(2)) * 60 + int(m.group(3))) * 60 + int(m.group(4))) * 1_000_000 + \
            int((m.group(5) or "").ljust(6, "0")[:6] or 0)
        us += -x if m.group(1) == "-" else x
    elif not re.search(r"\d", t):
        return "I:" + t
    return "I:%dmon %dus" % (months, us)


def parse_money(text: str) -> Canon:
    """PostgreSQL money as printed under lc_monetary 'C' (the adapter sets it): '$1,500,000.00', '-$1.25',
    '($1.25)'. Read back as an exact decimal, never as text. A text that is not in that form (another locale
    reached the client) is kept as text and marked, so it can never compare equal to a number by accident."""
    s = text.strip()
    neg = s.startswith("-") or (s.startswith("(") and s.endswith(")"))
    body = re.sub(r"[^0-9.,]", "", s)
    if not re.fullmatch(r"\d{1,3}(,\d{3})*(\.\d+)?|\d+(\.\d+)?", body):
        return "MONEY-TEXT:" + text
    num = decimal.Decimal(body.replace(",", ""))
    return {"dec": dec_text(-num if neg else num)}


def is_text(v: Canon) -> bool:
    return isinstance(v, str) and not re.match(r"^(D|TS|TSZ|T|I|HEX):", v) and v not in ("NaN", "Inf", "-Inf")


def plain_text(v: Canon) -> str:
    """A canonical value as a person would type it (used for literals and for reports)."""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, dict) and "dec" in v:
        return v["dec"]
    if isinstance(v, str):
        for tag in ("TSZ:", "TS:", "D:", "T:", "I:"):
            if v.startswith(tag):
                return v[len(tag):]
        return v
    return str(v)
