"""Text values at the lengths a routine's source declares, and at the lengths where a call path ends: a further source
of values for text parameters (`functions.build_tuples`, origin ORIGIN_LENGTH), for functions and for routines
compared by their effects.

Differences that show only with long or multi-byte text: Oracle fails when a text passes 32767 bytes in PL/SQL; a
variable declared VARCHAR2(2000) under byte length semantics refuses 1001 two-byte characters that a PostgreSQL port
accepts. So, for each size N declared for a character type in the texts of the routine's source (its parameters' types,
the columns behind table.column%TYPE, local variables, the package variables of its package), at most MAX_SIZES sizes
(the sizes of the columns the routine writes first, then those of its own text, then the others, each the smallest
first):
  - N one-byte characters;
  - when the source counts lengths in bytes (Oracle's NLS_LENGTH_SEMANTICS BYTE, or a declaration in BYTE) and its
    character set is multi-byte (AL32UTF8, UTF8): floor(N/2) + 1 two-byte characters (more bytes than N);
  - N + 1 one-byte characters;
and, after every size, the general boundaries BOUNDARIES: 4000 and 4001 one-byte characters (Oracle's SQL), 32767 and
32768 (PL/SQL), and 16384 two-byte characters (32768 bytes). A value the call path cannot carry is not made (outcome
not_fit, `functions.fit_problems`, the engine's `carries`) and counts against nothing. These values are a derived
source of their own, with calls of their own on top of the others (functions.MAX_PER_SOURCE for a routine compared
by its effects, functions.MAX_PER_SOURCE_FUNCTION for a function). Reports show them in short form (`short`): 'a' x 32767, never the whole text.
"""
from __future__ import annotations

import re
from typing import Any

from .sources import strip_comments

ONE_BYTE, TWO_BYTE = "a", "é"  # é: two bytes in UTF-8
BOUNDARIES = [(4000, ONE_BYTE), (4001, ONE_BYTE), (32767, ONE_BYTE), (32768, ONE_BYTE), (16384, TWO_BYTE)]
MAX_SIZES = 6  # declared sizes read per routine (the texts' and the written columns'), the smallest first
SHORT_FROM = 64  # a text of one repeated character longer than this is shown as 'a' x N
_DECL = re.compile(r"(?i)\b(nvarchar2|varchar2|varchar|nchar|char|string|character\s+varying|character)\s*\(\s*(\d+)"
                   r"\s*(byte|char)?\s*\)")
_TYPE_REF = re.compile(r"(?i)\b(?:[^\W\d][\w$#]*\.)?([^\W\d][\w$#]*)\.([^\W\d][\w$#]*)%type\b")


def _semantics(kind_: str, unit: str | None) -> str:
    """'char' for a size counted in characters (NCHAR types, a declared CHAR), 'byte' for one declared in BYTE, ''
    when the database's default decides."""
    if kind_.lower().startswith("n"):
        return "char"
    return (unit or "").lower()


def declared_sizes(texts: list[str], cat: Any = None) -> list[tuple[int, str]]:
    """The sizes declared for character types in the texts, with how each is counted ('byte', 'char' or ''): at
    most MAX_SIZES, the smallest first. table.column%TYPE is read from the catalog's column types."""
    found: dict[int, str] = {}
    for t in texts:
        c = strip_comments(t or "")
        for m in _DECL.finditer(c):
            n = int(m.group(2))
            if n > 0:
                found.setdefault(n, _semantics(m.group(1), m.group(3)))
        if cat is None:
            continue
        for m in _TYPE_REF.finditer(c):
            tab, col = m.group(1).lower(), m.group(2).lower()
            for k, table in getattr(cat, "tables", {}).items():
                if k[1] != tab:
                    continue
                for column in table.columns:
                    if column.name.lower() == col:
                        mm = _DECL.search(column.type)
                        if mm:
                            found.setdefault(int(mm.group(2)), _semantics(mm.group(1), mm.group(3)))
    return sorted(found.items())


def column_sizes(columns: list[tuple[str, str]]) -> list[tuple[int, str]]:
    """The sizes of the character columns of the tables a routine writes (or of a trigger's table), with how each is
    counted: columns: [(type, engine)]. On Oracle a column is counted in bytes unless its type says CHAR (CHAR_USED
    'C', read by the catalog as 'VARCHAR2(n CHAR)'); NCHAR types, and every PostgreSQL and SQL Server column, in
    characters."""
    out: dict[int, str] = {}
    for typ, engine in columns:
        m = _DECL.search(typ or "")
        if not m:
            continue
        n = int(m.group(2))
        if engine == "oracle":
            sem = "char" if (m.group(1).lower().startswith("n") or (m.group(3) or "").lower() == "char") else "byte"
        else:
            sem = "char"
        if n > 0 and (n not in out or sem == "byte"):
            out[n] = sem
    return sorted(out.items())


def merge_sizes(*lists: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Sizes from several readings, each once (counted in bytes when any reading says so), at most MAX_SIZES: the
    readings in the order given (the one given first matters most), each reading's sizes the smallest first."""
    out: dict[int, str] = {}
    for lst in lists:
        for n, sem in sorted(lst):
            if n in out:
                if sem == "byte":
                    out[n] = sem
            elif len(out) < MAX_SIZES:
                out[n] = sem
    return list(out.items())


def values(sizes: list[tuple[int, str]], bytes_counted: bool) -> list[tuple[str, str]]:
    """[(value, label)] for the sizes and the boundaries, each value once. bytes_counted: the source counts the
    lengths of undeclared semantics in bytes, in a multi-byte character set."""
    out: list[tuple[str, str]] = []
    seen: set = set()

    def add(v: str, label: str) -> None:
        key = (v[:1], len(v))
        if key not in seen:
            seen.add(key)
            out.append((v, label))
    for n, sem in sizes:  # the multi-byte value of a size next to its one-byte values: N, then it, then N + 1
        add(ONE_BYTE * n, "%d one-byte characters (a declared size)" % n)
        if sem == "byte" or (sem == "" and bytes_counted):
            add(TWO_BYTE * (n // 2 + 1), "%d two-byte characters (%d bytes, more than the declared %d)" % (
                n // 2 + 1, 2 * (n // 2 + 1), n))
        add(ONE_BYTE * (n + 1), "%d one-byte characters (a declared size + 1)" % (n + 1))
    for n, ch in BOUNDARIES:
        add(ch * n, "%d %s characters (a boundary of a call path)" % (n, "one-byte" if ch == ONE_BYTE else "two-byte"))
    return out


def short(v: Any) -> Any:
    """A value as the reports show it: a text of one repeated character longer than SHORT_FROM as 'a' x 32767 (with
    its length); any other text longer than 1000 characters cut, with its length; anything else as it is."""
    if not isinstance(v, str) or len(v) <= SHORT_FROM:
        return v
    if len(set(v)) == 1:
        return "'%s' x %d" % (v[0], len(v))
    if len(v) > 1000:
        return "%s... (%d characters)" % (v[:40], len(v))
    return v


_PIECE = re.compile(r"TO_CLOB\('((.)\2*)'\)|'((.)\4*)'")


def short_sql(sql: str) -> str:
    """A statement as the reports show it: a long literal of one repeated character (written in pieces joined by
    ||, each piece perhaps TO_CLOB(...)) as 'a' x N."""
    if not sql or len(sql) <= 300:
        return sql
    pieces = list(_PIECE.finditer(sql))
    out, pos, i = [], 0, 0
    while i < len(pieces):
        m = pieces[i]
        ch, n = (m.group(2), len(m.group(1))) if m.group(1) is not None else (m.group(4), len(m.group(3)))
        j, end = i, m.end()
        while j + 1 < len(pieces):  # the next piece of the same character, joined by ||
            nxt = pieces[j + 1]
            nch = nxt.group(2) if nxt.group(1) is not None else nxt.group(4)
            if nch != ch or not re.fullmatch(r"\s*\|\|\s*", sql[end:nxt.start()]):
                break
            n += len(nxt.group(1) if nxt.group(1) is not None else nxt.group(3))
            j, end = j + 1, nxt.end()
        if n > SHORT_FROM:
            out.append(sql[pos:m.start()])
            out.append("'%s' x %d" % (ch, n))
            pos = end
        i = j + 1
    out.append(sql[pos:])
    return "".join(out)


__all__ = ["declared_sizes", "values", "short", "short_sql", "BOUNDARIES", "MAX_SIZES"]
