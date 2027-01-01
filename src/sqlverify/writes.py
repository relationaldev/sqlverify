"""Reading routine texts for the comparison by effects (phase 3): which tables a text writes, what in it must never
be called inside a rolled-back transaction, and which columns it feeds from a clock, a random value or a sequence.

All rules read a text with its comments removed and its string literals emptied (`sources.clean`, as the engine's
text: a dollar-quoted literal on PostgreSQL only), on each engine separately. They decide before any call; a rule
read from a text can be wrong, which is why every call is also guarded while it runs (`capture`).

Never called (`forbidden`): a text that holds COMMIT; ROLLBACK (ROLLBACK TO a savepoint stays inside the
transaction and is allowed); an autonomous transaction; DDL (CREATE, ALTER, DROP, TRUNCATE, GRANT, REVOKE, RENAME,
COMMENT ON, ANALYZE: on Oracle each commits); ALTER SESSION (a setting the rollback does not undo); dynamic SQL (what
it runs cannot be read); on PostgreSQL the routines that act outside the transaction (`sources.OUTSIDE`: dblink, the
server's files, session-level advisory locks, other sessions) and COPY to or from a file or a program. On Oracle the
calls outside the application are read by `builtins` (default deny), with EFFECTS_ALLOWED added: routines of
Oracle-supplied packages that change data only through the transaction (the writing routines of DBMS_LOB), allowed
here because every call is rolled back.

Written tables (`written`): INSERT INTO t (and every INTO t of a multi-table INSERT), UPDATE t ... SET, DELETE [FROM]
t, MERGE INTO t. A name the catalog cannot place (a view, a table of a schema not read, a name over a database link)
is returned as written; the caller decides (a routine that writes where the tool cannot read is left out).

Columns fed by nature (`fed_by_nature`): in INSERT INTO t (c1, ...) VALUES (e1, ...) and UPDATE t SET c = e, each
column whose expression names a clock or a random value (`clock.CLOCK`) or takes a sequence's next value (for the
statements run on the tables of triggers, also the session's login, `SESSION`: the two sides are reached by two
different logins); in a trigger
`:NEW.c := e` (Oracle) or `NEW.c := e` (PostgreSQL), and SELECT e INTO :NEW.c; and an assignment `p := e` to an OUT
parameter p. A column default or an identity column is read from the catalog by the caller (`default_by_nature`).
"""
from __future__ import annotations

import re

from .clock import CLOCK
from .sources import ANY_NAME, COPY, IDENT, OUTSIDE, QUALIFIED, _closing, clean, code_of, dynamic, split_args, \
    strip_comments, unplaced

_NAME = r"%s(?:\s*@\s*%s)?" % (QUALIFIED, QUALIFIED)  # with a database link: t@link
_KEYWORDS = {"on", "of", "or", "where", "set", "from", "returning", "when", "into", "for", "table", "only", "each",
             "row", "statement", "values", "select", "using", "as", "and", "the", "with", "default", "all", "first",
             "current", "then", "else", "end", "is", "not", "null", "in", "by", "nowait", "skip"}
# of these, what follows INSERT INTO, UPDATE ... SET, DELETE FROM or MERGE INTO without being a table's name; any other
# word there is one (a table may be named statement, first, row or values)
_NO_TABLE = {"table", "only", "the", "select"}
_NO_TABLE_ALONE = _KEYWORDS - {"statement", "first", "row", "values"}  # after DELETE without FROM

FORBIDDEN = [
    ("COMMIT", r"\bcommit\b"),
    ("ROLLBACK (it ends the transaction)", r"\brollback\b(?!\s+(?:work\s+)?to\b)"),
    ("an autonomous transaction", r"\bautonomous_transaction\b"),
    ("TRUNCATE (DDL)", r"\btruncate(?:\s+table\b)?(?:\s+[\w\"]|\")"),
    ("DDL", r"\b(?:create\s+(?:or\s+replace\s+)?(?:global\s+|local\s+|unique\s+|bitmap\s+|materialized\s+|"
            r"temporary\s+|temp\s+)*(?:table|index|sequence|view|function|procedure|trigger|package|type|synonym|"
            r"user|role|schema|extension|database|tablespace)\b|alter\s+(?:table|index|sequence|trigger|view|"
            r"package|procedure|function|type|user|role|database|system|materialized|tablespace|schema|"
            r"extension)\b|drop\s+(?:table|index|sequence|view|function|procedure|trigger|package|type|synonym|"
            r"user|role|schema|extension|materialized|tablespace|database)\b|grant\s+[\w,\s]+\bto\b|"
            r"revoke\s+[\w,\s]+\bfrom\b|rename\s+[\w$#\"]+\s+to\b|comment\s+on\b|analyze\s+(?:table|index)\b|"
            r"flashback\s+table\b|purge\s+(?:table|recyclebin|dba_recyclebin)\b)"),
    ("ALTER SESSION (a setting the rollback does not undo)", r"\balter\s+session\b"),
]
PG_OUTSIDE = [x for x in OUTSIDE["postgres"] if x[1] is not COPY] + \
    [("COPY to or from a file or a program of the server", COPY)]
# Oracle-supplied routines that change data only through the transaction: allowed in a routine compared by its
# effects (every call is rolled back), never in a function of phase 1 (which must change no data at all)
EFFECTS_ALLOWED = {"dbms_lob": {"write", "writeappend", "append", "copy", "erase", "trim", "converttoclob",
                                "converttoblob", "open", "close"}}


def forbidden(text: str, engine: str) -> list[str]:
    """What in a text makes a routine never called (see the module text), each once, in the order of FORBIDDEN."""
    c = code_of(text, engine)
    out = [label for label, pat in FORBIDDEN if re.search(pat, c)]
    if engine == "oracle":
        out += ["%s, which acts outside the transaction" % label for label, pat in OUTSIDE["oracle"]
                if re.search(pat, c)]
    if engine == "postgres":
        out += ["%s, which acts outside the transaction" % label for label, pat in PG_OUTSIDE
                if re.search(pat, c)]
    if engine == "oracle" and re.search(r"\blog\s+errors\b", c):
        out.append("LOG ERRORS (the rows it writes to the error table stay after a rollback)")
    if dynamic(c, engine):
        out.append(dynamic_reason(text, engine))
    return out + unplaced(c, engine)


# a dynamic statement whose text is one literal: EXECUTE IMMEDIATE '...' (Oracle), EXECUTE '...' (PL/pgSQL)
_FIXED_DYNAMIC = {"oracle": r"(?is)\bexecute\s+immediate\s+('(?:[^']|'')*')\s*(?=;|\busing\b|\binto\b|\breturning\b|"
                            r"\bbulk\b)",
                  "postgres": r"(?is)\bexecute\b\s*\(?\s*('(?:[^']|'')*')\s*\)?\s*(?=;|\busing\b|\binto\b)"}


def dynamic_reason(text: str, engine: str) -> str:
    """Why dynamic SQL makes a routine never called, exactly: when every dynamic statement of the text is a fixed
    literal, that text (shortened) and why it is still left out; when one is built at run time (a variable, a
    concatenation, DBMS_SQL), that what it runs cannot be read."""
    c = clean(text, engine)
    n_dyn = dynamic(code_of(text, engine), engine)
    fixed = [m.group(1) for m in re.finditer(_FIXED_DYNAMIC.get(engine, "(?!)"), strip_comments(text or "", engine))]
    if fixed and len(fixed) >= n_dyn and "dbms_sql" not in c:
        lit = " ".join(fixed[0][1:-1].replace("''", "'").split())
        shown = lit if len(lit) <= 60 else lit[:57] + "..."
        return "dynamic SQL of a fixed text ('%s'%s): the text is a literal of the source, yet the tool does not " \
               "read a statement given as text (what it changes, whether it ends the transaction), so it is left " \
               "out all the same" % (shown, "" if len(fixed) == 1 else ", and %d more" % (len(fixed) - 1))
    return "dynamic SQL (what it runs is built at run time and cannot be read)"


_PARTS = re.compile(r"%s|[.@]" % ANY_NAME)


def _name(raw: str) -> str:
    """A name as `written` gives it: without its quotes and the blanks around its dots, lower case."""
    return "".join(x[1:-1] if x[0] in '"[' else x for x in _PARTS.findall(raw)).lower()


def written(text: str, engine: str = "") -> list[str]:
    """The names a text writes (INSERT, UPDATE, DELETE, MERGE), lower case, as written (schema.table, table,
    table@link), each once in the order found. engine: the engine whose text it is (`sources.clean`)."""
    c = clean(text, engine)
    out: list[str] = []

    def add(raw: str, words: set = _NO_TABLE) -> None:
        n = _name(raw)
        if n and n not in words and n not in out:
            out.append(n)
    for m in re.finditer(r"\binsert\s+into\b\s*(%s)" % _NAME, c):
        add(m.group(1))
    for m in re.finditer(r"\binsert\s+(?:all|first)\b", c):
        end = _ALL_ENDS.search(c[m.end():])
        part = c[m.end(): m.end() + (end.start() if end else len(c))]
        for m2 in re.finditer(r"\binto\b\s*(%s)" % _NAME, part):
            add(m2.group(1))
    for m in re.finditer(r"(?<![\w.$#])update\b\s*(?:only\s+)?(%s)(?:\s+(?:as\s+)?%s)?\s*\bset\b" % (_NAME, ANY_NAME), c):
        add(m.group(1))
    for m in re.finditer(r"(?<![\w.$#])delete\b\s*(from\b\s*)?(?:only\s+)?(%s)" % _NAME, c):
        add(m.group(2), _NO_TABLE if m.group(1) else _NO_TABLE_ALONE)
    for m in re.finditer(r"\bmerge\s+into\b\s*(%s)" % _NAME, c):
        add(m.group(1))
    return out


def written_events(text: str, engine: str = "") -> list[tuple[str, str]]:
    """The names a text writes, each with the event of the statement that writes it (INSERT, UPDATE, DELETE; a MERGE
    each of the three), as `written` reads them, each pair once in the order found."""
    c = clean(text, engine)
    out: list[tuple[str, str]] = []

    def add(raw: str, *events: str, words: set = _NO_TABLE) -> None:
        n = _name(raw)
        if n and n not in words:
            for ev in events:
                if (n, ev) not in out:
                    out.append((n, ev))
    for m in re.finditer(r"\binsert\s+into\b\s*(%s)" % _NAME, c):
        add(m.group(1), "INSERT")
        if re.match(r"[^;]*?\bon\s+conflict\b[^;]*?\bdo\s+update\b", c[m.end():]):
            add(m.group(1), "UPDATE")
    for m in re.finditer(r"\binsert\s+(?:all|first)\b", c):
        end = _ALL_ENDS.search(c[m.end():])
        part = c[m.end(): m.end() + (end.start() if end else len(c))]
        for m2 in re.finditer(r"\binto\b\s*(%s)" % _NAME, part):
            add(m2.group(1), "INSERT")
    for m in re.finditer(r"(?<![\w.$#])update\b\s*(?:only\s+)?(%s)(?:\s+(?:as\s+)?%s)?\s*\bset\b" % (_NAME, ANY_NAME), c):
        add(m.group(1), "UPDATE")
    for m in re.finditer(r"(?<![\w.$#])delete\b\s*(from\b\s*)?(?:only\s+)?(%s)" % _NAME, c):
        add(m.group(2), "DELETE", words=_NO_TABLE if m.group(1) else _NO_TABLE_ALONE)
    for m in re.finditer(r"\bmerge\s+into\b\s*(%s)" % _NAME, c):
        add(m.group(1), "INSERT", "UPDATE", "DELETE")
    return out


_AFTER_INSERT = re.compile(r"\s*(%s)" % _NAME)
# the query of INSERT ALL: no name that holds the word (X$SELECT, "SELECT"), and no INTO of the statement after it
_ALL_ENDS = re.compile(r"(?<![\w$#.\"])select(?![\w$#\"])(?![^;]*\binto\b)")
_AFTER_UPDATE = re.compile(r"\s*(?:only\s+)?(%s)(?:\s+(?:as\s+)?%s)?\s*\bset\b" % (_NAME, ANY_NAME))
# what stands behind FOR UPDATE; anything else is the statement UPDATE behind a name that ends in FOR
_FOR_UPDATE = re.compile(r"\s*(?:$|[;)]|(?:of|nowait|wait|skip|loop|end|limit|offset|fetch|union|into|using)(?![\w.$#]))")
_AFTER_DELETE = re.compile(r"\s*(from\b\s*)?(?:only\s+)?(%s)" % _NAME)


def unplaced_writes(text: str, engine: str) -> list[str]:
    """The reasons of `unplaced_kinds`: such a text writes a table that no one can name."""
    return ["writes by a form of %s that this version does not read: the table it writes is not found" % k
            for k in unplaced_kinds(clean(text, engine), engine)]


def unplaced_kinds(c: str, engine: str) -> list[str]:
    """The kinds of the statements (INSERT, UPDATE, DELETE, MERGE) of a cleaned Oracle or PostgreSQL text that write a
    table whose name `written` does not find (an inline view, a partition, a collection of a row, ONLY with
    parentheses: the grammar has more forms than the rules above read), each once."""
    if engine not in ("oracle", "postgres"):
        return []
    out: list[str] = []

    def named(m: re.Match | None, group: int, words: set) -> bool:
        return m is not None and _name(m.group(group)) not in words

    def add(what: str) -> None:
        if what not in out:
            out.append(what)
    for m in re.finditer(r"(?<![\w.$#])(insert|merge)\s+into\b", c):
        if not named(_AFTER_INSERT.match(c, m.end()), 1, _NO_TABLE):
            add(m.group(1).upper())
    for m in re.finditer(r"(?<![\w.$#])insert\s+(?:all|first)\b", c):
        end = _ALL_ENDS.search(c[m.end():])
        for m2 in re.finditer(r"\binto\b", c[m.end(): m.end() + end.start() if end else len(c)]):
            if not named(_AFTER_INSERT.match(c, m.end() + m2.end()), 1, _NO_TABLE):
                add("INSERT")
    for m in re.finditer(r"(?<![\w.$#])update\b(?!\s*(?:set|on|of|or)(?![\w$#]))(?=[^;]*\bset\b)", c):
        if re.search(r"(?<![\w.$#])for\s+(?:no\s+key\s+)?$", c[max(0, m.start() - 20):m.start()]) and _FOR_UPDATE.match(c, m.end()) or \
                not re.match(r"\s*(?:\(|%s)" % ANY_NAME, c[m.end():]):
            continue  # FOR UPDATE; a name of the application
        if not named(_AFTER_UPDATE.match(c, m.end()), 1, _NO_TABLE):
            add("UPDATE")
    # DELETE without FROM is Oracle's: in PostgreSQL delete(h, k) is a call
    begins = r"(?:from\b|\(|(?:only|table|the)\s*\()" if engine != "postgres" else r"from\b"
    for m in re.finditer(r"(?<![\w.$#])delete\b(?=\s*%s)" % begins, c):
        if re.search(r"(?<![\w.$#])(?:procedure|function)\s+$", c[max(0, m.start() - 20):m.start()]):
            continue
        a = _AFTER_DELETE.match(c, m.end())
        if not named(a, 2, _NO_TABLE if a and a.group(1) else _NO_TABLE_ALONE):
            add("DELETE")
    return out


# the session's identity: the two sides are reached by two different logins, so a value of these differs by the
# connection, not by the code (a trigger that stamps the user who changed a row)
SESSION = frozenset(("user", "uid", "sys_context", "ora_login_user", "current_user", "session_user", "current_role",
                     "current_schema", "inet_client_addr", "pg_backend_pid", "suser_sname", "system_user"))


def _clocky(expr: str, session: bool = False) -> bool:
    ws = set(re.findall(IDENT, expr))
    return bool(ws & CLOCK) or (session and bool(ws & SESSION)) or "nextval" in ws or \
        bool(re.search(r"\bcurrent\s+(date|time|timestamp)\b", expr))


def fed_by_nature(text: str, trigger_table: str = "", out_params: list[str] | None = None,
                  session: bool = False, engine: str = "") -> dict[str, set]:
    """{written name (as `written` gives it) or '' for the trigger's own table: {columns}, "": {OUT parameters}}
    fed from a clock, a random value or a sequence's next value by this text (see the module text). Column and
    parameter names lower case. trigger_table: the table key name of a trigger whose text this is (its NEW columns
    are reported under that name). session: the session's login (`SESSION`) counts too (the triggers). engine: the
    engine whose text it is (`sources.clean`)."""
    c = clean(text, engine)
    out: dict[str, set] = {}
    for m in re.finditer(r"\binsert\s+into\b\s*(%s)(?:\s+(?:as\s+)?%s)?\s*\(" % (_NAME, ANY_NAME), c):
        close = _closing(c, m.end())
        cols = [_name(x.split(".")[-1]) for x in split_args(c[m.end():close])]
        rest = c[close + 1:]
        mv = re.match(r"\s*values\s*\(", rest)
        if not mv:
            continue
        start = close + 1 + mv.end()
        vals = split_args(c[start:_closing(c, start)])
        for col, val in zip(cols, vals):
            if _clocky(val, session):
                out.setdefault(_name(m.group(1)), set()).add(col)
    for m in re.finditer(r"(?<![\w.$#])update\b\s*(?:only\s+)?(%s)(?:\s+(?:as\s+)?%s)?\s*\bset\s+" % (_NAME, ANY_NAME), c):
        depth, j, n = 0, m.end(), len(c)
        while j < n:
            ch = c[j]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    break
            elif depth == 0 and (ch == ";" or re.match(r"\b(where|returning|from)\b", c[j:j + 10])):
                break
            j += 1
        for part in split_args(c[m.end():j]):
            a = re.match(r"\s*(%s)\s*=(.*)$" % QUALIFIED, part, re.S)
            if a and _clocky(a.group(2), session):
                out.setdefault(_name(m.group(1)), set()).add(_name(a.group(1).split(".")[-1]))
    for m in re.finditer(r"(?<![\w$#.]):?new\s*\.\s*(%s)\s*:=([^;]*)" % ANY_NAME, c):
        if _clocky(m.group(2), session):
            out.setdefault(trigger_table, set()).add(_name(m.group(1)))
    for m in re.finditer(r"\bselect\s+([^;]*?)\binto\s+:?new\s*\.\s*(%s)" % ANY_NAME, c):
        if _clocky(m.group(1), session):
            out.setdefault(trigger_table, set()).add(_name(m.group(2)))
    for p in out_params or []:
        pn = re.escape(p.lower())
        for m in re.finditer(r"(?<![\w$#.])%s\s*:=([^;]*)" % pn, c):
            if _clocky(m.group(1), session):
                out.setdefault("", set()).add(p.lower())
        for m in re.finditer(r"\bselect\s+([^;]*?)\binto\s+%s\b" % pn, c):
            if _clocky(m.group(1), session):
                out.setdefault("", set()).add(p.lower())
    return out


def default_by_nature(expr: str, session: bool = False, engine: str = "") -> bool:
    """A column default (lower-case expression) that gives a clock's value, a random value or a sequence's next
    value (and with session, the session's login)."""
    return _clocky(clean(expr or "", engine), session)


__all__ = ["forbidden", "written", "unplaced_writes", "written_events", "fed_by_nature", "default_by_nature", "EFFECTS_ALLOWED"]
