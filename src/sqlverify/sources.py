"""Reading object sources: which functions change data, and where a function is called.

Rules (applied to the source text of every function, procedure and package body, comments removed and string
literals emptied, on each engine separately; either engine's source decides):
- a function changes data when its text holds an INSERT, UPDATE ... SET, DELETE, MERGE, TRUNCATE, a sequence (NEXTVAL,
  nextval(), setval()), COMMIT, ROLLBACK, an autonomous transaction, or CREATE/ALTER/DROP of a table, index, sequence,
  view, function, procedure or trigger;
- dynamic SQL (EXECUTE IMMEDIATE, DBMS_SQL, PL/pgSQL EXECUTE, T-SQL EXEC of a string or sp_executesql): what it runs
  cannot be read before a call, so the function is left out and counted apart;
- a function that calls another unit of its engine that changes data or runs dynamic SQL inherits the reason, to any
  depth; a call is read where the unit's name stands in call position, never where it is a word of the grammar
  (DELETE FROM, CREATE TABLE: `Units`).
"""
from __future__ import annotations

import functools
import re
from collections.abc import Callable, Iterable

# a name written without quotes, in a cleaned text: every engine takes the letters of any language, and PostgreSQL every
# character that is not ASCII; a name with its quotes; a name with its schema
IDENT = r"(?:[^\W\d]|[^\x00-\x7f])(?:[\w$#]|[^\x00-\x7f])*"
ANY_NAME = r'(?:"(?:[^"]|"")*"|\[[^\]]*\]|%s)' % IDENT
QUALIFIED = r"%s(?:\s*\.\s*%s)*" % (ANY_NAME, ANY_NAME)

CHANGE = [
    ("INSERT", r"\binsert\s+(into|all|first)\b"),
    ("UPDATE", r"\bupdate\b\s*(?:only\b\s*)?%s(?:\s*\*)?(?:\s+(?:as\s+)?%s)?\s*\bset\b" % (QUALIFIED, ANY_NAME)),
    ("DELETE", r"\bdelete\s+from\b|\bdelete\b\s*%s\s*(\bwhere\b|;)" % QUALIFIED),
    ("MERGE", r"\bmerge\s+into\b"),
    ("TRUNCATE", r"\btruncate\b\s*(table\b\s*)?[\w\"\[]"),
    ("a sequence", r"\.\s*\"?nextval\b|\bnextval\s*\(|\bsetval\s*\(|\bnext\s+value\s+for\b"),
    ("COMMIT", r"\bcommit\b"),
    ("ROLLBACK", r"\brollback\b"),
    ("an autonomous transaction", r"\bautonomous_transaction\b"),
    ("DDL", r"\b(create|alter|drop)\s+(or\s+replace\s+)?(global\s+|local\s+)?(temporary\s+|temp\s+)?"
            r"(table|index|sequence|view|function|procedure|trigger)\b"),
]
# COPY inside a PostgreSQL routine always reads or writes the server's files or runs a program: STDIN and STDOUT are
# refused there. Whatever follows the word where a statement begins is a COPY, but an assignment to a variable of that
# name and a column of it behind THEN or ELSE
COPY = (r"(?:^|;|>>|(?<![\w$.])(?:begin|atomic|then|else|loop))\s*copy\b(?=\s*(?:\(|\"|[^\W\d]|[^\x00-\x7f]))"
        r"(?!\s+(?:end|else|when|then|and|or|is|in|not|like|ilike|between|as|from|collate|at|union|order|limit)\b)")
# PostgreSQL routines whose effect outlives the rollback of the call's transaction (another database, files of the
# server, session-level locks, other sessions, the server's configuration): a function that calls one is left out
OUTSIDE = {
    "postgres": [("a call to another database (dblink)", r"\bdblink\w*\s*\("),
                 ("a file of the server (lo_import, lo_export, pg_file_write)",
                  r"\b(?:lo_import|lo_export|pg_file_write|pg_file_rename|pg_file_unlink)\s*\("),
                 ("a session-level advisory lock, held after the rollback", r"\bpg_(?:try_)?advisory_(?:lock|lock_shared|"
                  r"unlock|unlock_shared|unlock_all)\s*\("),
                 ("an action on other sessions or on the server", r"\bpg_(?:terminate_backend|cancel_backend|"
                  r"reload_conf|rotate_logfile|switch_wal|create_restore_point|promote|log_backend_memory_contexts)"
                  r"\s*\("),
                 ("COPY (to or from a file or a program of the server)", COPY)],
    "oracle": [("code in another language (C, Java or JavaScript; not read)", r"\blanguage\s+(?:c|java)\b|"
                r"\bexternal\s+(?:name|library)\b|\bmle\s+(?:language|module)\b"),
               ("a request to another server, or a view read through a text (HTTPURITYPE, DBURITYPE, URIFACTORY)",
                r"\b(?:http|ftp|db|xdb)?uritype\b|\burifactory\b|\bsys_dburigen\b")],
}
DYNAMIC = {
    # OPEN c FOR a text (OPEN c FOR SELECT or WITH is a statement of the source); an SQL macro returns SQL text
    "oracle": r"\bexecute\s+immediate\b|\bdbms_sql\b|\bsql_macro\b|\bopen\b\s*[\w$#\".:]+(?:\s*\([^)]*\))?\s*\bfor\b"
              r"(?!\s*(?:\(\s*)*(?:select|with)(?![\w$#]))",
    "postgres": r"\bexecute\b",  # but in CREATE TRIGGER ... EXECUTE FUNCTION f() (`_code`)
    "mssql": r"\bsp_executesql\b|\bexec(ute)?\s*\(",
    "db2": r"\bexecute\s+immediate\b|\bprepare\b",
}


_CREATE_TRIGGER = re.compile(r"\bcreate\s+(?:or\s+replace\s+)?(?:constraint\s+)?trigger\b[^;]*")


def dynamic(c: str, engine: str) -> int:
    """How many places of a cleaned text run a text as SQL (`DYNAMIC`)."""
    return len(re.findall(DYNAMIC.get(engine, DYNAMIC["oracle"]), c))


# a PostgreSQL dollar quote's opening tag: $$ or $tag$ (a tag is an identifier without $), never inside a word ($1, a
# parameter, and v$session, an Oracle name, are none)
_DOLLAR = re.compile(r"\$(?:[A-Za-z_\u0080-\U0010ffff][A-Za-z0-9_\u0080-\U0010ffff]*)?\$")
# a dollar-quoted string that is code, not a literal: the body of CREATE FUNCTION or PROCEDURE (after AS) and of DO
_BODY_AS = re.compile(r"(?<![\w$])as\s*$")
_BODY_DO = re.compile(r"(?:^|[^\w$.])do(?:\s+language\s+[\w\"]+)?\s*$")
_CREATE_ROUTINE = re.compile(r"\bcreate\s+(?:or\s+replace\s+)?(?:function|procedure)\b")


_PLAIN = re.compile(r"[^$'\"/-]+")


def _dollar_body(before: str) -> bool:
    """Whether a dollar-quoted string that follows `before` (the cleaned text so far) is the body of a routine or of
    a DO block: code, read as such; any other is a literal."""
    st = before[before.rfind(";") + 1:]
    if _BODY_DO.search(st):
        return True
    return bool(_BODY_AS.search(st) and _CREATE_ROUTINE.search(st))


@functools.lru_cache(maxsize=4096)  # each text is read many times: by every rule, for every routine that reaches it
def clean(src: str, engine: str = "") -> str:
    """Comments removed, string literals emptied, lower case. engine: the engine whose text it is. On PostgreSQL
    (engine "postgres") only, a dollar-quoted string ($$...$$, $tag$...$tag$) is a literal, emptied like any other,
    whatever it holds (a quote, another tag); one that is the body of CREATE FUNCTION or PROCEDURE (after AS) or of DO
    is code: its own text is read (cleaned the same way, so that a string inside it is a literal). On every other
    engine a $ is a character of the text: in Oracle text $$name is an inquiry directive and $if, $then, $elsif, $else,
    $end, $error those of conditional compilation, so every branch is read as code."""
    s = src or ""
    dollars = engine == "postgres"
    out, i, n = [], 0, len(s)
    while i < n:
        ch = s[i]
        if dollars and ch == "$" and (i == 0 or not (s[i - 1].isalnum() or s[i - 1] in "_$")):
            m = _DOLLAR.match(s, i)
            j = s.find(m.group(0), m.end()) if m else -1
            if m and j >= 0:
                if _dollar_body("".join(out).lower()):
                    out.append(" " + clean(s[m.end():j], engine) + " ")
                else:
                    out.append("''")
                i = j + len(m.group(0))
                continue
        if ch == "'":
            i = literal_end(s, i, engine)
            out.append("''")
            continue
        if ch == '"' and s.find('"', i + 1) > 0:  # a quoted name: a quote or -- in it begins nothing
            j = s.find('"', i + 1) + 1
            out.append(s[i:j])
            i = j
            continue
        if ch in "-/" and s[i:i + 2] in ("--", "/*"):
            i = comment_end(s, i, engine)
            out.append(" ")
            continue
        m = _PLAIN.match(s, i + 1)  # up to the next character that may begin a literal, a comment or a quoted name
        j = m.end() if m else i + 1
        out.append(s[i:j])
        i = j
    return "".join(out).lower()


_CONTINUED = re.compile(r"(?:[ \t\f\v]|--[^\r\n]*)*[\r\n](?:\s|--[^\r\n]*[\r\n])*'")
_Q_CLOSE = {"[": "]", "{": "}", "(": ")", "<": ">"}


def literal_end(s: str, i: int, engine: str = "") -> int:
    """Where the string literal whose quote is s[i] ends: '' in it is a quote; so is \\' in a PostgreSQL E'...'; an
    Oracle q'[...]' ends at its own closing pair."""
    before = re.search(r"(?i)(?<![\w$#])(n?q|e)$", s[max(0, i - 3):i])
    kind = before.group(1).lower() if before else ""
    if kind in ("q", "nq") and engine in ("", "oracle") and i + 1 < len(s):
        j = s.find(_Q_CLOSE.get(s[i + 1], s[i + 1]) + "'", i + 2)
        if j >= 0:
            return j + 2
    j = i + 1
    while j < len(s):
        if s[j] == "\\" and kind == "e" and engine == "postgres" or s.startswith("''", j):
            j += 2
        elif s[j] == "'":
            more = _CONTINUED.match(s, j + 1) if kind == "e" and engine == "postgres" else None
            if more is None:
                return j + 1
            j = more.end()  # goes on behind a line break, with the same rules
        else:
            j += 1
    return len(s)


_NESTED = re.compile(r"/\*|\*/")


def comment_end(s: str, i: int, engine: str = "") -> int:
    """Where the comment that begins at s[i] (-- or /*) ends. Whichever begins first is the comment: a /* behind a --
    begins nothing, nor does a -- inside /* */. On PostgreSQL and SQL Server a /* inside /* */ opens a comment of its
    own; on PostgreSQL a carriage return ends a -- comment as a new line does."""
    if s.startswith("--", i):
        m = re.compile(r"[\r\n]" if engine == "postgres" else r"\n").search(s, i)
        return m.start() if m else len(s)
    if engine not in ("postgres", "mssql"):
        j = s.find("*/", i + 2)
        return len(s) if j < 0 else j + 2
    depth, j = 1, i + 2
    while depth:
        m = _NESTED.search(s, j)
        if m is None:
            return len(s)
        depth += 1 if m.group(0) == "/*" else -1
        j = m.end()
    return j


HEADER = re.compile(r"^\s*create\s+(or\s+(replace|alter)\s+)?(editionable\s+)?(function|procedure|trigger)\b")


_QUOTED_CALL = re.compile(r'"(%s)"(?=\s*\()' % IDENT)


def called_names(c: str, engine: str) -> str:
    """A cleaned text with the quotes of a called name taken off on PostgreSQL ("setval"( is setval()."""
    return _QUOTED_CALL.sub(r"\1", c) if engine == "postgres" else c


def code_of(src: str, engine: str) -> str:
    """The cleaned text of a unit without the statement that created it (SQL Server and Db2 keep it with the source):
    that is no change of data. On PostgreSQL a CREATE TRIGGER ends with EXECUTE FUNCTION f(), which is no dynamic SQL."""
    c = clean(src, engine)
    if engine == "postgres":
        m = HEADER.match(c)
        if m and m.group(4) != "trigger":  # the body alone: the header is no statement of it
            body = re.search(r"(?<![\w$])as\b(?=\s)|(?<![\w$])(?=begin\s+atomic\b|return\b(?!s))", c)
            c = c[body.end():] if body else c
        c = _CREATE_TRIGGER.sub(" ", c)
    return called_names(HEADER.sub(" ", c, count=1), engine)


def direct_reasons(src: str, engine: str) -> list[str]:
    c = code_of(src, engine)
    from .writes import unplaced_kinds  # writes reads with the rules of this module
    out = [name for name, pat in CHANGE if re.search(pat, c)]
    out += [x for x in unplaced_kinds(c, engine) if x not in out]
    out += ["%s, which acts outside the call" % name for name, pat in OUTSIDE.get(engine, []) if re.search(pat, c)]
    if dynamic(c, engine):
        out.append("dynamic SQL")
    return out + unplaced(c, engine)


# ---------------------------------------------------------------- what the reader cannot place: not read, never "nothing"

ADDED = "pg_catalog (added)"  # shown as the schema of a routine in pg_catalog that is not the server's own
# behind the name of an extension: its routine is not compiled code; somebody may have added or replaced it, and it is not read
WRITTEN = ", written in SQL or a procedural language"
NOT_READ = "what it does is unknown"
# the first words of the statements a PostgreSQL routine may run without another rule: they change nothing, or only what
# the call's rollback undoes (a change of rows, DDL, COPY and dynamic SQL are found by the rules above)
_PG_STATEMENTS = frozenset((
    "select with values table insert update delete merge perform execute return raise assert get open fetch move close "
    "null exit continue call set reset show lock savepoint release rollback commit end notify "
    "listen unlisten explain create alter drop truncate copy").split())
_PG_TOKEN = re.compile(r'"(?:[^"]|"")*"|%s|<<|>>|:=|\'\'|\d[\w.]*|\S' % IDENT)
_ODD = re.compile(r'"[^"]*"|\[[^\]]*\]|([^\x00-\x7f])')


def pg_statements(c: str) -> list[tuple[str, str]]:
    """The statements of a PostgreSQL routine's cleaned text (PL/pgSQL or SQL): the first word of each, and the token
    behind it. The words that hold others (BEGIN, IF ... THEN, CASE, loops, EXCEPTION WHEN, labels, DO) are passed
    through, the declarations left out."""
    t = _PG_TOKEN.findall(re.sub(r"(?m)^\s*#\s*\w+\s+\w+\s*$", " ", c))  # a line such as #variable_conflict use_column
    out: list[tuple[str, str]] = []
    i, n, declared = 0, len(t), False

    def past(i: int, ends: tuple) -> int:
        """The index of the first of `ends` outside parentheses and CASE ... END; n when there is none."""
        depth = case = 0
        while i < n:
            if depth <= 0 and (case <= 0 or t[i] == ";") and t[i] in ends:
                return i
            if depth <= 0 and t[i] == ";":  # no THEN or LOOP before the statement ends: CASE is a name here
                out.append(("case", ""))
                return i
            depth += (t[i] == "(") - (t[i] == ")")
            case += (t[i] == "case") - (t[i] == "end")
            i += 1
        return n
    while i < n:
        w = t[i]
        if w == "<<":
            i = past(i, (">>",)) + 1
        elif w == "declare" and "begin" in t[i:]:  # without BEGIN it is a cursor of an SQL function
            declared, i = True, i + 1
        elif w == "begin":
            declared, i = False, i + (2 if t[i + 1:i + 2] == ["atomic"] else 1)
        elif declared:
            i = past(i, (";",)) + 1
        elif w in (";", "else", "loop", "exception"):
            i += 1
        elif w in ("if", "elsif", "elseif", "when"):
            i = past(i + 1, ("then",)) + 1
        elif w in ("while", "for", "foreach"):
            i = past(i + 1, ("loop",)) + 1
        elif w == "case":
            i = past(i + 1, ("when",))
        elif w == "do" and t[i + 1:i + 2] in (["begin"], ["declare"], ["<<"]):
            i += 1
        elif w == "do" and t[i + 1:i + 3] == ["language", "plpgsql"] and t[i + 3:i + 4] != ["''"]:
            i += 3
        else:
            out.append((w, t[i + 1] if i + 1 < n else ""))
            i = past(i, (";",)) + 1
    return out


_DO_NOT_READ = "runs a DO block whose text is not read (a quoted string, or another language): %s" % NOT_READ


def unplaced(c: str, engine: str) -> list[str]:
    """What in a routine's cleaned text this version cannot place, each with the reason it is not read."""
    if engine != "postgres":
        # an engine's own reading of such a character (a letter, a blank, a sign) is not known here
        odd = next((m.group(1) for m in _ODD.finditer(c) if m.group(1) and not re.match(r"[\w\u0300-\u036f]", m.group(1))),
                   "")
        return ["holds the character U+%04X outside its strings and quoted names, which is not read: %s" % (
            ord(odd), NOT_READ)] if odd else []
    out = []
    if re.search(r'(?<![\w$])u&"', c):
        out.append('holds a name written U&"...", which is not read: %s' % NOT_READ)
    if re.search(r"(?<![\w$.])treat\s*\(", c):  # TREAT(x AS f) is no cast on PostgreSQL: it calls the function f(x)
        out.append("holds TREAT(... AS name), which calls the function of that name: %s" % NOT_READ)
    # a DO block whose body was read here as PL/pgSQL, but whose language, named behind it, is another
    if re.search(r"(?<![\w$.])do\b(?!\s+(?:nothing|update|also|instead)\b)", c) and \
            any(x != "plpgsql" for x in re.findall(r"(?<![\w$.\"])language\s*(\"?[\w$]+|'')", c)):
        out.append(_DO_NOT_READ)
    for w, nxt in pg_statements(c):
        if w == "copy" and nxt not in (":=", "=", ".", "[") and not re.search(COPY, c):
            out.append("COPY (to or from a file or a program of the server), which acts outside the call")
        elif w == "do":
            out.append(_DO_NOT_READ)
        elif not (w in _PG_STATEMENTS or w == "(" or nxt in (":=", "=", ".", "[")) or \
                w in ("create", "alter", "drop") and not re.search(CHANGE[-1][1], c):
            out.append("holds a statement that begins with %s, which this version does not read: %s" % (
                w[:40].upper(), NOT_READ))
    return list(dict.fromkeys(out))


# a PostgreSQL routine written in these languages is read; any other text is not
PG_LANGUAGES = ("", "sql", "plpgsql")


PATH_BY_CASE = "sets a search_path with the name of a schema that differs from one that is read by upper and lower case, " \
    "or that holds a comma: %s" % NOT_READ
_PATH_NAMES = re.compile(r'"((?:[^"]|"")*)"|([^,\s"]+)')
_PATH_SET = re.compile(r"(?i)(?:search_path|(?<![\w$])set\s+(?:(?:local|session)\s+)?schema(?![\w$]))([^;]*)")


def path_by_case(fn: object, read: Iterable[str]) -> bool:
    """Whether a PostgreSQL routine's own search_path, or one that its text sets, names a schema that this version, which
    compares names in lower case, takes for another one that is read (read: the schemas as the catalog holds them)."""
    names: list[str] = []
    for k, _, v in (str(c).partition("=") for c in getattr(fn, "config", None) or []):
        if k.strip().lower() == "search_path":
            names += [q or w.lower() for q, w in _PATH_NAMES.findall(v)]
    for said in _PATH_SET.findall(strip_comments(getattr(fn, "source", "") or "", "postgres")):
        names += re.findall(r"[^\s,\"'()]+", said if re.search(r"[\"']", said.lstrip("'\"")) else said.lower())
    held: dict[str, list[str]] = {}
    for x in read:
        held.setdefault(x.lower(), []).append(x)
    return any("," in n or held.get(n.lower(), [n]) != [n] for n in names)


def sets_path(text: str) -> bool:
    """Whether a PostgreSQL text sets the search_path (SET SCHEMA 'x' is SET search_path TO x)."""
    return bool(_PATH_SET.search(strip_comments(text or "", "postgres")))


def paths_set(text: str) -> set[str] | None:
    """The schemas, lower case, of every search_path that a PostgreSQL text sets; None where one is not written as plain
    names, or where the text gives a setting back to its default, which may be any path."""
    raw, c = strip_comments(text or "", "postgres"), clean(text or "", "postgres")
    if re.search(r"(?i)(?<![\w$])(?:(?:reset|discard)\s+(?:all|role|session)(?![\w$])|set\s+(?:(?:local|session)\s+)?schema(?![\w$])(?!\s*[=.,]))", raw):
        return None
    said = re.findall(r"(?<![\w$.])set\s+(?:(?:local|session)\s+)?search_path\s*(?:=|to(?![\w$]))([\w$\"\s,]+)(?:;|$)", c) + re.findall(
        r"(?i)(?<![\w$])set_config\s*\(\s*'search_path'\s*,\s*'([\w\", ]+)'\s*,", raw)
    names = {(q or w).lower() for x in said for q, w in _PATH_NAMES.findall(x)}
    return names if len(said) == len(re.findall("(?i)search_path", raw)) and "default" not in names else None


def path_unknown(fn: object, read: Iterable[str], users: Iterable[str] = ()) -> str:
    """Why the search_path that a PostgreSQL routine has or sets is not followed, or ''. users: the schemas that have the
    name of a role: "$user" is that of the role the call runs as, which SECURITY DEFINER changes."""
    if path_by_case(fn, read):
        return PATH_BY_CASE
    said = [str(c) for c in getattr(fn, "config", None) or [] if str(c).lower().startswith("search_path")]
    said += _PATH_SET.findall(strip_comments(getattr(fn, "source", "") or "", "postgres"))
    if users and "$user" in " ".join(said).lower():
        return 'sets a search_path with "$user", and a schema has the name of a role (%s): %s' % (", ".join(sorted(users)), NOT_READ)
    return ""


def not_read_unit(fn: object, read: Iterable[str] = (), users: Iterable[str] = ()) -> str:
    """Why the text of a PostgreSQL routine says nothing of what it runs ('' when it is read): another language, or an
    aggregate whose functions are not known (`support`, `PostgresEngine.catalog`)."""
    lang = (getattr(fn, "language", "") or "").lower()
    if getattr(fn, "made_for_type", None):  # a constructor the server made
        return ""
    if getattr(fn, "kind", "") == "aggregate":
        return "" if getattr(fn, "support", None) is not None else "its functions are not read: %s" % NOT_READ
    if path_unknown(fn, read, users):
        return path_unknown(fn, read, users)
    if getattr(fn, "backslash", False) and "\\" in (getattr(fn, "source", "") or ""):
        return "holds a backslash and runs with standard_conforming_strings = off, under which its strings are not read: " \
               "%s" % NOT_READ
    return "" if lang in PG_LANGUAGES else "is written in the language %s, which is not read: %s" % (lang, NOT_READ)


# ---------------------------------------------------------------- which units a text calls

# Oracle's reserved words of SQL and PL/SQL: none can name an object unless it is quoted
ORA_GRAMMAR = frozenset((
    "access add all alter and any as asc at audit begin between by case char check cluster clusters colauth column "
    "columns column_value comment compress connect crash create current cursor date decimal declare default delete desc "
    "distinct drop else end exception exclusive exists fetch file float for from function goto grant group having "
    "identified if immediate in increment index indexes initial insert integer intersect into is level like lock long "
    "maxextents minus mlslabel mode modify nested_table_id noaudit nocompress not nowait null number of offline on "
    "online option or order overlaps pctfree prior procedure public raw rename resource revoke row rowid rownum rows "
    "select session set share size smallint sql start subtype successful synonym sysdate tabauth table then to trigger "
    "type uid union unique update user validate values varchar varchar2 view views whenever when where with").split())
# T-SQL's reserved keywords
MSSQL_GRAMMAR = frozenset((
    "add all alter and any as asc authorization backup begin between break browse bulk by cascade case check checkpoint "
    "close clustered coalesce collate column commit compute constraint contains containstable continue convert create "
    "cross current current_date current_time current_timestamp current_user cursor database dbcc deallocate declare "
    "default delete deny desc disk distinct distributed double drop dump else end errlvl escape except exec execute "
    "exists exit external fetch file fillfactor for foreign freetext freetexttable from full function goto grant group "
    "having holdlock identity identity_insert identitycol if in index inner insert intersect into is join key kill left "
    "like lineno load merge national nocheck nonclustered not null nullif of off offsets on open opendatasource "
    "openquery openrowset openxml option or order outer over percent pivot plan precision primary print proc procedure "
    "public raiserror read readtext reconfigure references replication restore restrict return revert revoke right "
    "rollback rowcount rowguidcol rule save schema securityaudit select semantickeyphrasetable "
    "semanticsimilaritydetailstable semanticsimilaritytable session_user set setuser shutdown some statistics "
    "system_user table tablesample textsize then to top tran transaction trigger truncate try_convert tsequal union "
    "unique unpivot update updatetext use user values varying view waitfor when where while with within writetext").split())
# Db2 reserves almost nothing: the words that stand before a "(" of its grammar
DB2_GRAMMAR = frozenset((
    "all and any as between by case cast char check column create decimal delete distinct else exists for from group "
    "having in index insert integer into key not null on or order partition select set some table then union unique "
    "update using values varchar when where with").split())
GRAMMAR = {"oracle": ORA_GRAMMAR, "mssql": MSSQL_GRAMMAR, "db2": DB2_GRAMMAR}
# the words a statement or a clause begins with: written without "(" after them (DELETE FROM, CREATE TABLE, INSERT
# INTO, UPDATE x SET), or before a "(" of the grammar (VALUES (, IN (, EXISTS (), they are never a call of a routine of
# that name. Each engine has its own (`GRAMMAR`): NORMALIZE or LIMIT may name a routine on Oracle, not on PostgreSQL
_STATEMENT_WORDS = frozenset((
    "delete insert update merge alter drop truncate replace set declare begin exec execute call return returns raise "
    "commit rollback savepoint open close exit loop if elsif while goto cursor type record exception pragma comment "
    "perform revoke rename lock nvl decode").split())
SQL_WORDS = {e: g | _STATEMENT_WORDS for e, g in GRAMMAR.items()}
# before a name and its "(", what makes it no call on PostgreSQL: a cast (x::numeric(10, 2)), a name the statement
# creates, drops, alters or fills (CREATE TABLE t (, INSERT INTO t (, EXECUTE FUNCTION f(), DROP FUNCTION f(, REFERENCES
# t (, COPY t (), an alias's column list (AS t(a, b)), a common table expression's (WITH q(a) AS)
_PG_NOT_CALL_BEFORE = re.compile(r"(?:::|(?<![\w$])(?:into|table|function|procedure|routine|trigger|references|type|"
                                 r"view|sequence|domain|index|aggregate|operator|copy|as|exists|only|with|"
                                 r"recursive))\s*$")
_PG_INDEX_ON = re.compile(r"(?<![\w$])on\s+(?:only\s+)?$")
# clause words of the grammar that PostgreSQL does not reserve, followed by "(" only where the text before says so
_PG_CLAUSE = {"filter": r"\)\s*$", "over": r"\)\s*$", "include": r"\)\s*$", "group": r"(?<![\w$])within\s+$",
              "key": r"(?<![\w$])(?:primary|foreign)\s+$", "conflict": r"(?<![\w$])on\s+$",
              "range": r"(?<![\w$])by\s+$", "list": r"(?<![\w$])by\s+$", "hash": r"(?<![\w$])by\s+$"}
_PG_IDENT = r'"(?:[^"]|"")+"|' + IDENT
_PG_START = r'(?:(?<![\w$."])|(?<=\.\.))'  # where a name may begin (behind the two dots of 1..f(3) too)
_PG_CALL = re.compile(_PG_START + r'(?:(%s)\s*\.\s*)?(?:(%s)\s*\.\s*)?(%s)\s*\(' % (_PG_IDENT, _PG_IDENT, _PG_IDENT))
_PG_WORD = re.compile(r'(?<![\w$"])(?:%s)' % _PG_IDENT)
# what stands before a name: an expression's end and a dot, then names with a dot each
_PG_QUALS = re.compile(r'((?:[)\]]|\$\d+)\s*\.\s*)?((?:(?<![\w$"])(?:%s)\s*\.\s*)*)$' % _PG_IDENT)
_PG_VALUES = ("current_date", "current_time", "current_timestamp", "localtime", "localtimestamp", "current_user", "current_role",
              "session_user", "system_user", "user", "current_catalog", "current_schema")
_PG_ROUTINE_WORD = re.compile(r"(?<![\w$])(?:function|procedure|routine|aggregate)\s+$")
_WORD_AT = re.compile(r'"([^"]+)"|\[([^\[\]]+)\]|(%s)' % IDENT)


def _unq(name: str) -> str:
    """A name as the catalog holds it, in lower case: without its quotes; PostgreSQL keeps the first 63 bytes."""
    n = name[1:-1].replace('""', '"') if name.startswith('"') else name
    return n if len(n) < 21 else n.encode("utf-8")[:63].decode("utf-8", "ignore")


def _behind_function(c: str, alias: str) -> bool:
    """Whether a name may be the alias of a function in FROM, or that function's own name, and so stand for a value that is
    no row; behind a table, (SELECT ..), (VALUES ..) or a join in parentheses it stands for a row."""
    name = r'"?%s"?(?![\w$])' % re.escape(alias)
    if re.search(r"(?<![\w$])(?:%s)\s*(?:as\s+)?%s" % ("|".join(_PG_VALUES), name), c):
        return True
    for m in re.finditer(r"(?<![\w$\"])%s\s*\(" % name, c):
        if not re.search(r"(?:\)|(?<![\w$])as)\s*$", c[:m.start()]):  # else the list of columns of an alias
            return True
    for m in re.finditer(r"\)\s*(?:as\s+)?%s" % name, c):
        depth, i = 1, m.start() - 1
        while i >= 0 and depth:
            depth += (c[i] == ")") - (c[i] == "(")
            i -= 1
        before = c[:i + 1]
        if not re.search(r"(?:(?<![\w$])(?:from|join|lateral)|[,(])\s*$", before) or re.search(r"(?<![\w$])rows\s+from\s*$", before):
            return True
    return False


def named_calls(c: str, held: Callable[[str], bool], field: Callable[[str, bool], bool]) -> list[tuple[str, str, bool]]:
    """Where a PostgreSQL text (cleaned) may call a routine whose name `held` takes: [(name, the name before its dot,
    whether a "(" follows)]. Every such name before a "(" counts, whatever stands around it, also a word of the grammar (with
    plain arguments SUBSTRING and OVERLAY are the function of that name on the search path, and a version of PostgreSQL may
    not know a word yet), but for INSERT INTO name ( and ON CONFLICT (columns) DO. Without a "(" PostgreSQL calls a function
    only as a field, x.name for name(x): that counts where field(name, whether x is a row for sure) says so, and a name behind FUNCTION, PROCEDURE, ROUTINE or
    AGGREGATE. A name before a dot is that of a schema, a table or a value."""
    out = []
    for m in _PG_WORD.finditer(c):
        name = _unq(m.group(0))
        if not held(name):
            continue
        q = _PG_QUALS.search(c[max(0, m.start() - 400):m.start()])
        # a name before a dot is that of a schema, a table or a value, but for a field of an expression: (x).name.a
        if not q.group(1) and re.match(r"\s*\.(?!\.)", c[m.end():m.end() + 200]):
            continue
        quals = [_unq(x) for x in re.findall(_PG_IDENT, q.group(2))]
        dot = bool(q.group(1) or quals)
        if re.match(r"\s*\(", c[m.end():]):
            before = c[max(0, m.start() - 400):q.start(2) + max(0, m.start() - 400)]
            if re.search(r"(?<![\w$\"])insert\s+into\s+$", before) or name == "conflict" and not dot and re.search(
                    r"(?<![\w$])on\s+$", before) and re.match(r"\s*\([\w\s,]*\)\s*do(?![\w$])", c[m.end():]):
                continue  # the table that is filled; ON CONFLICT (columns) DO, where DO is a reserved word: neither is a call
            out.append((name, quals[-1] if quals else "", True))
        elif dot:
            x = quals[0] if len(quals) == 1 and not q.group(1) else ""
            # the alias of a function or of a word such as CURRENT_DATE may stand for a value that is no row
            row = bool(x) and x not in _PG_VALUES and not _behind_function(c, x)
            if field(name, row):
                out.append((name, x, False))
        elif _PG_ROUTINE_WORD.search(c[max(0, m.start() - 60):m.start()]):
            out.append((name, "", False))
    return out


def _search_path(fn: object) -> list[str] | None:
    """The schemas of a PostgreSQL routine's own SET search_path, lower case; None without one."""
    for c in getattr(fn, "config", None) or []:
        k, _, v = str(c).partition("=")
        if k.strip().lower() == "search_path":
            return [x.strip().strip('"').lower() for x in v.split(",") if x.strip()]
    return None


def synonyms_of(cat: object) -> dict[str, str]:
    """The synonyms of an Oracle catalog (private, and public ones of code) that lead to an object of the schemas read,
    also through another synonym: lower-case name -> the object's lower-case name."""
    read = {s.lower() for s in (getattr(cat, "schemas", None) or [])}
    public = getattr(getattr(cat, "supplied", None), "public", None) or {}
    pairs = {**{k: v[:2] for k, v in public.items() if not v[3]}, **(getattr(cat, "synonyms", None) or {})}
    out = {k: v[1].lower() for k, v in pairs.items() if v[0].lower() in read}
    unread = getattr(cat, "unread", None)
    for k in sorted({x[1].lower() for x in unread.synonyms} - set(out)) if unread is not None else []:
        to = unread.leads_to(k)
        if to is not None:
            out[k] = to[1]
    for k in out:
        for _ in range(9):
            if out[k] in out and out[k] != k:
                out[k] = out[out[k]]
    return out


class Units:
    """The units of one side (functions, procedures, packages, by name) and which of them a text calls.

    A unit is keyed by its lower-case name. On PostgreSQL a unit holds every routine of one name in one schema (its
    overloads together); when two schemas read hold routines of the same name, each is keyed `schema.name`, so that
    the two are never taken for one another. A text calls a unit (`calls`):
      - PostgreSQL: where the unit's name stands in call position, followed by "(" (qualified with the unit's schema
        or not), but for the table that an INSERT fills and ON CONFLICT ( (`named_calls`). A routine called in
        attribute notation (x.f for f(x), a routine of one parameter of a composite type) counts too. An unqualified
        name that two schemas hold reaches the routines of the schemas of its search path (the routine's own SET
        search_path, else the schemas read and public, as the tool's session has it) that hold it, else all of them;
      - other engines (where a routine may be called without parentheses): where the name stands as a word, except
        a word of the engine's grammar (SQL_WORDS) in its place: not followed by "(", or before a "(" that the grammar
        itself takes (VALUES (, IN (); a quoted name is always the unit's;
      - Oracle, besides: every unit that ALL_DEPENDENCIES says the calling unit uses, whatever its text shows
        (`builtins.Unread.uses`).
    """

    def __init__(self, src: object, engine: str):
        self.engine = engine
        self.texts: dict[str, str] = {}
        self.paths: dict[str, list[str] | None] = {}
        self.schema_of: dict[str, str] = {}  # key -> its schema, where known
        self.by_name: dict[str, list[str]] = {}  # name -> keys
        self.attribute: set[str] = set()  # names of routines callable in attribute notation (PostgreSQL)
        self.one: set[str] = set()  # names of routines callable with one argument (PostgreSQL)
        if isinstance(src, dict):
            units, fns, self.schemas = src, [], []
        else:
            units = getattr(src, "units", None) or {}
            fns = list(getattr(src, "functions", None) or []) if engine == "postgres" else []
            self.schemas = [s.lower() for s in (getattr(src, "schemas", None) or [])]
        as_held = getattr(src, "schemas", None) or [] if not isinstance(src, dict) else []
        users = getattr(src, "role_schemas", None) or ()
        unread = getattr(src, "unread", None) if engine == "oracle" else None
        self.uses: dict[str, set] = unread.uses() if unread is not None else {}  # unit name -> what the catalog says it uses
        self.known = bool(fns)  # the routines (and their parameters) are known, not only their texts
        self.not_read: dict[str, str] = {}  # key -> why its text says nothing of what it runs (`not_read_unit`)
        # the aggregates of PostgreSQL, apart from the functions of the same name: name -> keys ("the aggregate s.n"),
        # the text of each the calls of its functions
        self.aggregates: dict[str, list[str]] = {}
        for f in [x for x in fns if getattr(x, "kind", "") == "aggregate"]:
            k = "the aggregate %s.%s" % (f.schema.lower(), f.name.lower())
            if k not in self.texts:
                self.aggregates.setdefault(f.name.lower(), []).append(k)
                self.schema_of[k], self.texts[k], self.paths[k] = f.schema.lower(), "", None
            self.texts[k] += "select %s;" % f.support if getattr(f, "support", None) else ""
            if not_read_unit(f, as_held, users):
                self.not_read[k] = not_read_unit(f, as_held, users)
        fns = [x for x in fns if getattr(x, "kind", "") != "aggregate"]
        held: dict[str, set] = {}
        for f in fns:
            held.setdefault(f.name.lower(), set()).add(f.schema.lower())
        for f in fns:
            n, s = f.name.lower(), f.schema.lower()
            k = n if len(held[n]) == 1 else "%s.%s" % (s, n)
            if k not in self.texts:
                self.by_name.setdefault(n, []).append(k)
                self.schema_of[k] = s
                # one schema: the unit as the catalog made it; two or more: the routines of each schema apart
                self.texts[k] = units.get(n, "") if k == n and n in units else ""
                self.paths[k] = None
            if k != n or n not in units:
                self.texts[k] += "\n;\n" + (f.source or "")
            why = not_read_unit(f, as_held, users)
            if why or getattr(f, "made_for_type", None):
                self.not_read.update({k: why} if why else {})
                self.texts[k] = self.texts[k].replace(f.source or "\0", "")
            p = _search_path(f)
            if p is not None:
                self.paths[k] = (self.paths[k] or []) + [x for x in p if x not in (self.paths[k] or [])]
            ins = [x for x in f.params if x.mode in ("IN", "IN/OUT", "i", "b")]
            if ins and all(getattr(x, "has_default", False) or getattr(x, "variadic", False) for x in ins[1:]):  # callable with one argument
                self.one.add(n)
                if _composite(ins[0]):
                    self.attribute.add(n)
        for n, t in units.items():  # units the routines did not give (another engine, a catalog made by hand)
            if n not in self.by_name and n not in self.aggregates:
                self.by_name[n] = [n]
                self.texts[n] = t
                self.paths[n] = None
        if engine == "oracle" and not isinstance(src, dict):  # a synonym is another name of the unit it leads to
            for syn, unit in synonyms_of(src).items():
                if syn not in self.by_name and unit in self.by_name:
                    self.by_name[syn] = self.by_name[unit]

    def key(self, fn: object) -> str:
        """The key of a routine's unit."""
        return self.key_of(getattr(fn, "name", ""), getattr(fn, "schema", ""))

    def key_of(self, name: str, schema: str = "") -> str:
        n = (name or "").lower()
        keys = self.by_name.get(n, [n])
        if len(keys) == 1:
            return keys[0]
        return "%s.%s" % ((schema or "").lower(), n)

    def calls(self, text: str, own: str = "") -> list[str]:
        """The keys of the units a text calls (see the class text), in order; own: the key of the unit whose text it
        is (its search path; it is not listed)."""
        c = clean(text, self.engine)
        found: list[str] = []
        if self.engine == "postgres":
            path = self.paths.get(own) or (self.schemas + ["public"])
            for name, qual, paren in named_calls(c, lambda n: n in self.by_name or n in self.aggregates, self._as_field):
                found += [k for k in self.aggregates.get(name, []) if not (paren and qual) or self.schema_of[k] == qual]
                if name in self.by_name:
                    found += self._resolve(name, qual if paren else "", path)
        else:
            grammar, special = (x.get(self.engine, x["db2"]) for x in (GRAMMAR, SQL_WORDS))
            for m in _WORD_AT.finditer(c):
                name = m.group(1) or m.group(2) or m.group(3)
                if name not in self.by_name:
                    continue
                if not m.group(3) or name not in special:
                    found += self.by_name[name]
                    continue
                # a word of the grammar: a call only before a "(" the grammar does not take, never as a member (x.delete)
                if re.match(r"\s*\(", c[m.end():]) and name not in grammar and \
                        not (m.start() > 0 and c[m.start() - 1] == "."):
                    found += self.by_name[name]
            found += [k for x in sorted(self.uses.get(own, ())) for k in self.by_name.get(x, [])]
        out: list[str] = []
        for k in found:
            if k != own and k not in out:
                out.append(k)
        return out

    def _as_field(self, name: str, row: bool) -> bool:
        """Whether x.name can be the call name(x); row: x is a row for sure."""
        return not self.known or name in self.aggregates or name in self.attribute or name in self.one and not row

    def _resolve(self, name: str, qual: str, path: list[str]) -> list[str]:
        keys = self.by_name[name]
        if qual:
            hit = [k for k in keys if self.schema_of.get(k, qual) == qual]
            return hit
        if len(keys) == 1:
            return keys
        on_path = [k for k in keys if self.schema_of.get(k) in path]
        return on_path or keys

    @staticmethod
    def _pg_call_here(c: str, start: int, name: str) -> bool:
        before = c[max(0, start - 200):start]
        if _PG_NOT_CALL_BEFORE.search(before):
            return False
        statement = c[c.rfind(";", 0, start) + 1:start]
        if _PG_INDEX_ON.search(before) and re.search(r"\bcreate\s+(?:unique\s+)?index\b", statement):
            return False
        if name in ("range", "list", "hash") and not re.search(r"\bcreate\b", statement):  # ORDER BY hash(a): a function
            return True
        pat = _PG_CLAUSE.get(name)
        return not (pat and re.search(pat, before))

    def reach(self, key: str) -> list[str]:
        """The keys of the units a unit calls, to any depth (itself first)."""
        out, i = [key], 0
        while i < len(out):
            for k in self.calls(self.texts.get(out[i], ""), out[i]):
                if k not in out:
                    out.append(k)
            i += 1
        return out

    def graph(self) -> dict[str, list[str]]:
        """Every unit's key -> the keys of the units its text calls."""
        return {k: sorted(self.calls(t, k)) for k, t in self.texts.items()}


def _composite(p: object) -> bool:
    """A PostgreSQL parameter whose type may be a row (a table's, a composite type's, record): a routine of that one
    parameter can be called as x.f."""
    cast = (getattr(p, "cast_type", "") or "").lower()
    typ = (getattr(p, "type", "") or "").lower().strip()
    if cast:
        return not cast.startswith("pg_catalog.") or cast == "pg_catalog.record" or cast.startswith("pg_catalog.any")
    return typ == "record" or ("." in typ and not typ.startswith("pg_catalog."))


def units_of(src: object, engine: str) -> Units:
    """The units of a catalog (or of a dict name -> text) and their calls (`Units`)."""
    return src if isinstance(src, Units) else Units(src, engine)


# what the rules look for in the reasons of a routine or a view reached
_TOLD = re.compile(r"an autonomous transaction|a sequence|dynamic SQL|unknown|outside the call|over a database link")


def shortened(reasons: str, size: int) -> str:
    """Reasons cut to a size for the reader. What a rule still looks for in them (`_TOLD`) is not lost by the cut: it
    stands behind the text that was kept."""
    kept = reasons[:size]
    lost = [w for w in dict.fromkeys(_TOLD.findall(reasons)) if w not in kept]
    return kept + (" ... " + ", ".join(lost) if lost else "")


def _inherit(direct: dict[str, list[str]], calls: dict[str, list[str]]) -> dict[str, list[str]]:
    """Unit key -> its own reasons and those of the units it calls, to any depth. Units that call each other in a circle
    all get what any of them reaches: a reading made while the circle was open is not complete, so a unit left without
    a reason is read once more over everything it reaches."""
    memo: dict[str, list[str]] = {}

    def go(n: str, stack: frozenset) -> list[str]:
        if n in memo:
            return memo[n]
        if n in stack:
            return []
        rs = list(direct[n])
        for m in calls[n]:
            sub = go(m, stack | {n})
            if sub:
                rs.append("calls %s (%s)" % (m, shortened("; ".join(sorted(set(sub))), 200)))
        memo[n] = rs
        return rs
    out = {n: go(n, frozenset()) for n in direct}
    for n in [n for n in direct if not out[n] and calls[n]]:
        order, seen = [n], {n}
        for k in order:  # grows while it is read
            new = [m for m in calls[k] if m not in seen]
            order += new
            seen.update(new)
        out[n] = ["calls %s (%s)" % (m, shortened("; ".join(sorted(set(direct[m]))), 200)) for m in order[1:] if direct[m]]
    return out


def closure(units: object, engine: str, extra: dict[str, list[str]] | None = None) -> dict[str, list[str]]:
    """units: a catalog, or lower-case name -> source (`Units`). Returns unit key -> reasons, following the calls to
    other units (`Units.calls`) to any depth. extra: reasons of a unit's own text found elsewhere (Oracle:
    `builtins.unit_reasons`, calls outside the application; a PostgreSQL source: `pg_builtins.unit_reasons`)."""
    u = units_of(units, engine)
    direct = {n: direct_reasons(s, engine) + ([u.not_read[n]] if n in u.not_read else []) for n, s in u.texts.items()}
    for n, rs in direct.items():
        rs += [x for x in (extra or {}).get(n, []) if x not in rs]
    return _inherit(direct, u.graph())


# The engines' own catalogs, as a function's source names them (comments removed, string literals emptied, lower
# case). Two engines never hold their catalogs alike (Oracle's USER_CONSTRAINTS holds system-named constraints that a
# PostgreSQL emulation of it does not), so a function that reads one is not comparable.
_ORA_DICT = (r"(?:user|all|dba|cdb)_(?:tables|tab_columns|tab_cols|tab_comments|col_comments|constraints|cons_columns|"
             r"indexes|ind_columns|ind_expressions|objects|source|views|triggers|trigger_cols|sequences|synonyms|users|"
             r"procedures|arguments|dependencies|role_privs|sys_privs|tab_privs|col_privs|types|type_attrs|errors|"
             r"jobs|scheduler_jobs|mviews|segments|extents|db_links|directories|lobs|part_tables|tab_partitions|"
             r"ind_partitions|identifiers|plsql_object_settings|tablespaces|free_space|data_files|roles|"
             r"tab_statistics|tab_modifications|updatable_columns|recyclebin|queues|policies|editions|libraries|"
             r"coll_types|nested_tables|varrays|stored_settings|ts_quotas|tab_identity_cols)"
             r"|dictionary|dict_columns|nls_session_parameters|nls_database_parameters|nls_instance_parameters|"
             r"session_roles|session_privs|database_properties|global_name|product_component_version|"
             r"role_role_privs|role_sys_privs|role_tab_privs")
# PostgreSQL: a relation of the catalog (pg_class, ..., a view of information_schema) or a function that reads one;
# a name qualified with pg_catalog (an operator such as OPERATOR(pg_catalog.||), a function such as pg_catalog.upper,
# a type such as pg_catalog.text) reads no catalog, nor does a domain or a helper function of information_schema
_PG_CAT = (r"information_schema\"?\s*\.\s*\"?(?!(?:cardinal_number|character_data|sql_identifier|time_stamp|yes_or_no)"
           r"\b|_pg_)[a-z_][a-z0-9_]*|pg_stat(?:io)?_[a-z0-9_]+|pg_get_(?:constraintdef|viewdef|functiondef|"
           r"indexdef|triggerdef|ruledef|expr|serial_sequence|userbyid|function_arguments|function_result)|"
           r"pg_(?:class|proc|namespace|attribute|attrdef|constraint|index|indexes|type|depend|description|views|"
           r"tables|roles|user|authid|auth_members|database|settings|trigger|sequence|sequences|inherits|matviews|"
           r"locks|am|amop|amproc|opclass|operator|language|rewrite|rules|tablespace|enum|extension|event_trigger|"
           r"policy|policies|publication|subscription|statistic|stats|shdepend|shdescription|cast|collation|"
           r"conversion|foreign_table|partitioned_table|range|largeobject|aggregate|available_extensions|"
           r"prepared_statements|cursors|file_settings|replication_slots|seclabels|shadow|group)")
CATALOG = {
    "oracle": r"(?<![\w$#])(?:%s|g?v\$[a-z0-9_$#]+)(?![\w$#])" % _ORA_DICT,
    "postgres": r"(?<![\w$#])(?:%s)(?![\w$#])" % _PG_CAT,
    "mssql": r"(?<![\w$#])(?:\[?sys\]?\s*\.\s*\[?(?!fn_|sp_)[a-z_][a-z0-9_]*|\[?information_schema\]?\s*\.\s*\[?"
             r"[a-z_][a-z0-9_]*|sysobjects|syscolumns|sysindexes|sysusers|sysdatabases|syscomments)(?![\w$#])",
    "db2": r"(?<![\w$#])(?:syscat|sysibm|sysstat|sysibmadm)\s*\.\s*(?!sysdummy1\b)[a-z_][a-z0-9_]*(?![\w$#])",
}


def catalogs_named(src: str, engine: str) -> list[str]:
    """The catalogs of its own engine that a source names (dictionary views, system catalogs), in the order found,
    each once; Oracle and Db2 names in upper case."""
    pat = CATALOG.get(engine)
    if not pat:
        return []
    c = HEADER.sub(" ", clean(src, engine), count=1)
    out: list[str] = []
    for m in re.finditer(pat, c):
        name = re.sub(r"[\s\[\]\"]", "", m.group(0))
        name = name.upper() if engine in ("oracle", "db2") else name
        if name not in out:
            out.append(name)
    return out


def catalog_closure(units: object, engine: str) -> dict[str, list[str]]:
    """units: a catalog, or lower-case name -> source (`Units`). Returns unit key -> the catalogs of the engine the
    unit reads, directly or through the units it calls (`Units.calls`), to any depth: 'USER_CONSTRAINTS', 'calls f
    (USER_CONSTRAINTS)'."""
    u = units_of(units, engine)
    direct = {n: catalogs_named(s, engine) for n, s in u.texts.items()}
    return _inherit(direct, u.graph())


def words(src: str, engine: str = "") -> set[str]:
    """The words of a text, read as `clean` reads the engine's text (comments removed, literals emptied)."""
    c = clean(src, engine)
    out = set(re.findall(IDENT, c)) | {x.replace('""', '"') for x in re.findall(r'"((?:[^"]|"")+)"', c)}
    if engine == "postgres":  # a longer name is that of its first 63 bytes
        out |= {_unq(x) for x in out if len(x) > 20}
    return out | \
        (set(re.findall(r"\[([^\[\]]+)\]", c)) if engine in ("", "mssql") else set())


def statements(text: str) -> list[str]:
    """The SELECT statements in a source: from each SELECT to the ';' or the ')' that closes its level, with an
    INTO list removed."""
    low = text.lower()
    out = []
    for m in re.finditer(r"\bselect\b", low):
        i, depth, j, n, inq = m.start(), 0, m.start(), len(text), False
        while j < n:
            ch = text[j]
            if ch == "'":
                inq = not inq
            elif not inq:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth < 0:
                        break
                elif ch == ";" and depth == 0:
                    break
            j += 1
        st = re.sub(r"(?is)\b(bulk\s+collect\s+)?into\s+[\w$#.:,@\s]+?(?=\bfrom\b)", " ", text[i:j], count=1)
        out.append(st)
    return out


def split_args(s: str) -> list[str]:
    out, depth, cur, inq = [], 0, "", False
    for ch in s:
        if ch == "'":
            inq = not inq
        if not inq:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == "," and depth == 0:
                out.append(cur.strip())
                cur = ""
                continue
        cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def call_site_selects(fname: str, nparams: int, texts: list[tuple[str, str]], dialect: str) -> list[tuple[str, str]]:
    """For every call of `fname` whose arguments are columns or literals (at least one column), in the given texts
    (view texts are whole statements; other texts are searched for SELECT statements): (where, the call site's own
    SELECT with the arguments as its select list)."""
    import sqlglot
    from sqlglot import exp
    out, seen = [], set()
    pat = re.compile(r"\b%s\s*\(" % re.escape(fname), re.I)
    for where, text in texts:
        if not pat.search(text):
            continue
        for st in ([text] if where.startswith("view ") else statements(text)):
            if not pat.search(st):
                continue
            try:
                tree = sqlglot.parse_one(st, read=dialect)
            except Exception:  # a text the parser does not read gives no call site
                continue
            if tree is None:
                continue
            for node in tree.find_all(exp.Func):
                try:
                    sql = node.sql(dialect=dialect)
                except Exception:  # a node the parser cannot write back
                    continue
                m = re.match(r"(?is)^(?:[\w$#\"\[\]]+\.)?\"?%s\"?\s*\((.*)\)$" % re.escape(fname), sql)
                if not m:
                    continue
                args = split_args(m.group(1)) if m.group(1).strip() else []
                if len(args) != nparams:
                    continue
                parsed, ok, has_col = [], True, False
                for a in args:
                    try:
                        x = sqlglot.parse_one(a, read=dialect)
                    except Exception:  # an argument the parser does not read
                        ok = False
                        break
                    if isinstance(x, exp.Neg) and isinstance(x.this, exp.Literal):
                        pass
                    elif isinstance(x, exp.Column):
                        has_col = True
                    elif not isinstance(x, (exp.Literal, exp.Null)):
                        ok = False
                        break
                    parsed.append(x)
                if not ok or not has_col:
                    continue
                sel = node.find_ancestor(exp.Select)
                if sel is None:
                    continue
                new = sel.copy()
                new.set("expressions", [x.copy().as_("a%d" % i) for i, x in enumerate(parsed)])
                for k in ("order", "limit", "offset", "distinct", "into"):
                    new.set(k, None)
                try:
                    inner = new.sql(dialect=dialect)
                except Exception:  # cannot be written back
                    continue
                if inner in seen:
                    continue
                seen.add(inner)
                out.append((where, inner))
    return out


def strip_comments(src: str, engine: str = "") -> str:
    """Comments removed; string literals kept as written (case kept)."""
    out, i, n = [], 0, len(src or "")
    s = src or ""
    while i < n:
        ch = s[i]
        if ch == "'":
            j = literal_end(s, i, engine)
            out.append(s[i:j])
            i = j
            continue
        if s[i:i + 2] in ("--", "/*"):
            i = comment_end(s, i, engine)
            out.append(" ")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


_LIT = r"'(?:[^']|'')*'|(?<![\w.$#])-?\d+(?:\.\d+)?(?![\w.])"
_OP = r"(?:=(?!>)|<>|!=|\^=|<=|>=|<(?![=>])|>(?!=)|\bnot\s+like\b|\blike\b)"
_WRAP = (r"\b(?:upper|lower|trim|ltrim|rtrim|nvl|coalesce|isnull|ifnull|to_char|to_number|to_date|to_timestamp|trunc|"
         r"round|abs)\s*\(\s*")
_LITWRAP = r"(?:\b(?:to_date|to_timestamp|to_number)\s*\(\s*|\b(?:date|timestamp)\s+)?"
MAX_CONSTANTS = 12


def _lit_value(lit: str) -> tuple[str, str]:
    """('s', text) for a string literal, ('n', digits) for a number literal."""
    lit = lit.strip()
    if lit.startswith("'"):
        return ("s", lit[1:-1].replace("''", "'"))
    return ("n", lit)


def _closing(s: str, start: int) -> int:
    """The index of the ')' that closes the '(' just before `start` (quotes respected); len(s) if none."""
    depth, inq, j = 0, False, start
    while j < len(s):
        ch = s[j]
        if ch == "'":
            inq = not inq
        elif not inq:
            if ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    return j
                depth -= 1
        j += 1
    return len(s)


def param_aliases(src: str, names: list[str]) -> list[list[str]]:
    """Per parameter, the names its function's source may use for it: its own name, `$n` (PostgreSQL), and a name
    declared `ALIAS FOR $n`."""
    out = [[n.strip('"').lstrip("@")] if n else [] for n in names]
    for i in range(len(names)):
        out[i].append("$%d" % (i + 1))
    for m in re.finditer(r"(?i)\b([a-z_][\w$#]*)\s+alias\s+for\s+\$(\d+)", src or ""):
        k = int(m.group(2)) - 1
        if 0 <= k < len(out):
            out[k].append(m.group(1))
    return out


_XML_PARSERS = (  # ways a text is handed to an XML parser or constructor; {a} stands for the parameter
    r"\b(?:sys\s*\.\s*)?xmltype\s*\(\s*(?:xmldata\s*=>\s*)?{a}(?![\w$#])",  # Oracle XMLTYPE(p)
    r"\bxmltype\s*\.\s*createxml\s*\(\s*(?:xmldata\s*=>\s*)?{a}(?![\w$#])",  # Oracle XMLTYPE.CREATEXML(p)
    r"\bxmlparse\s*\(\s*(?:document|content)\s+{a}(?![\w$#])",  # XMLPARSE(DOCUMENT p), both engines
    r"(?<![\w$#]){a}\s*::\s*xml\b",  # PostgreSQL p::xml
    r"\bcast\s*\(\s*{a}\s+as\s+(?:sys\s*\.\s*)?xml(?:type)?\b",  # CAST(p AS xml) / CAST(p AS XMLTYPE)
    r"\bxml_is_well_formed(?:_document|_content)?\s*\(\s*{a}(?![\w$#])",  # PostgreSQL's well-formedness check
)


def xml_parsed(src: str, names: list[str]) -> list[bool]:
    """Per parameter (by position), whether the function's source hands it to an XML parser or constructor
    (`_XML_PARSERS`: XMLTYPE, XMLTYPE.CREATEXML, XMLPARSE, ::xml, CAST AS XML or XMLTYPE, xml_is_well_formed), under
    its own name or an alias (`param_aliases`). Comments and the insides of string literals are ignored."""
    text = re.sub(r"'(?:[^']|'')*'", "''", strip_comments(src or ""))
    out = []
    for al in param_aliases(src or "", names):
        pats = [p.format(a="(?<![\\w$#])" + re.escape(a)) for p in _XML_PARSERS for a in al if a]
        out.append(any(re.search(p, text, re.I) for p in pats))
    return out


def compared_constants(src: str, names: list[str], most: int | None = MAX_CONSTANTS) -> list[list[tuple[str, str]]]:
    """Per parameter (by position), the literals the source compares it with, in the order they first occur, at
    most `most` (None: all): `p = lit`, `lit = p` (and <>, !=, <, >, <=, >=, LIKE), `p [NOT] IN (lit, ...)`, `p BETWEEN
    lit AND lit`, `CASE p WHEN lit ...`, `DECODE(p, lit, ..., lit, ...)`; `p` may be wrapped in one function such as
    UPPER(p) or NVL(p, lit), whose literal is also taken. Each literal as ('s', text) or ('n', number text)."""
    text = strip_comments(src)
    out: list[list[tuple[str, str]]] = []
    for aliases in param_aliases(text, names):
        found: list[tuple[int, tuple[str, str]]] = []
        for nm in aliases:
            name_re = r'(?<![\w$#.])"?%s"?(?![\w$#])' % re.escape(nm)
            pexpr = r"(?:%s%s(?:\s*,\s*(?P<dflt>%s))?\s*\)|%s)" % (_WRAP, name_re, _LIT, name_re)
            pats = [
                (r"(?is)%s\s*%s\s*%s(?P<lit>%s)" % (pexpr, _OP, _LITWRAP, _LIT), "lit"),
                (r"(?is)(?P<lit>%s)\s*%s\s*%s" % (_LIT, _OP, pexpr), "lit"),
                (r"(?is)%s\s+(?:not\s+)?in\s*\(\s*(?P<list>(?:%s)(?:\s*,\s*(?:%s))*)\s*\)" % (pexpr, _LIT, _LIT), "list"),
                (r"(?is)%s\s+between\s+(?P<lit>%s)\s+and\s+(?P<lit2>%s)" % (pexpr, _LIT, _LIT), "lit"),
            ]
            for pat, kind in pats:
                for m in re.finditer(pat, text):
                    if m.groupdict().get("dflt"):
                        found.append((m.start("dflt"), _lit_value(m.group("dflt"))))
                    if kind == "list":
                        for lm in re.finditer(_LIT, m.group("list")):
                            found.append((m.start("list") + lm.start(), _lit_value(lm.group(0))))
                    else:
                        found.append((m.start("lit"), _lit_value(m.group("lit"))))
                        if m.groupdict().get("lit2"):
                            found.append((m.start("lit2"), _lit_value(m.group("lit2"))))
            for m in re.finditer(r"(?is)\bcase\s+%s\s+(?=when\b)" % pexpr, text):
                end = re.search(r"(?i)\bend\b", text[m.end():])
                body = text[m.end(): m.end() + (end.start() if end else 2000)]
                for wm in re.finditer(r"(?is)\bwhen\s+(%s)" % _LIT, body):
                    found.append((m.end() + wm.start(1), _lit_value(wm.group(1))))
            for m in re.finditer(r"(?is)\bdecode\s*\(\s*%s\s*," % name_re, text):
                close = _closing(text, m.end())
                args = split_args(text[m.end():close])
                for k in range(0, len(args) - 1, 2):
                    if re.fullmatch(_LIT, args[k].strip()):
                        found.append((m.end(), _lit_value(args[k])))
        seen, lits = set(), []
        for _, v in sorted(found, key=lambda x: x[0]):
            if v not in seen:
                seen.add(v)
                lits.append(v)
        out.append(lits[:most])
    return out


def all_literals(src: str) -> list[tuple[str, str]]:
    """Every string and number literal of a text as `compared_constants` gives them, each once, in order: however the text
    uses it (through a variable, a nested call, an array), a parameter may be compared with it."""
    out = [_lit_value(m.group(0)) for m in re.finditer(_LIT, re.sub(r"(?i)(?<![\w$#])e(?=')", " ", strip_comments(src or "")))]
    return list(dict.fromkeys(out))


def stem_names(name: str) -> list[str]:
    """A parameter's name, lower case, with a leading p_, pi_, par_, v_, i_, in_, @ or _ removed; a name of p followed
    by a letter is also tried without the p."""
    n = name.lower().strip('"').lstrip("@")
    for pre in ("p_", "pi_", "par_", "v_", "i_", "in_", "_"):
        if n.startswith(pre) and len(n) > len(pre) + 1:
            return [n[len(pre):]]
    if re.match(r"^p[a-z]", n) and len(n) > 3:
        return [n, n[1:]]
    return [n]


# ---------------------------------------------------------------- literals a function searches, splits or compares with

SEARCH_FUNCS = {"instr", "instrb", "instrc", "substr", "substrb", "replace", "translate", "regexp_like",
                "regexp_substr", "regexp_instr", "regexp_replace", "regexp_count", "regexp_match", "regexp_matches",
                "regexp_split_to_array", "regexp_split_to_table", "strpos", "position", "split_part", "ltrim",
                "rtrim", "btrim", "trim", "starts_with", "concat", "decode", "nvl", "coalesce", "nullif"}
_COMPARE = {"=", "<", ">", "!", "^", "~", "like", "ilike", "similar"}
_REGEX_META = r"[.^$*+?()\[\]{}|\\]+"
MAX_LITERALS = 6  # literal pieces per function, in the order they first occur
MAX_LITERAL_LEN = 20


def _literal_text(raw: str) -> str:
    """The value of a string literal token as written in the source ('a''b', N'x', q'[x]', E'x')."""
    s = raw
    if s[:1] in "nNeE" and s[1:2] in ("'", "q", "Q"):
        s = s[1:]
    if s[:1] in "qQ" and len(s) >= 4:
        return s[3:-2]
    return s[1:-1].replace("''", "'")


def search_literals(src: str) -> list[str]:
    """The pieces of text that a function's source searches for, splits at, compares with or replaces: every string
    literal written as an argument of INSTR, SUBSTR, REPLACE, TRANSLATE, a REGEXP function, STRPOS, POSITION,
    SPLIT_PART, TRIM and the like (`SEARCH_FUNCS`), next to a comparison or LIKE, or next to a concatenation (||).
    A LIKE pattern gives the pieces between its wildcards, a regular expression the pieces between its
    metacharacters. Pieces of 1 to MAX_LITERAL_LEN characters, each once, at most MAX_LITERALS."""
    from .plsql import tokens
    t = tokens(src or "")
    out: list[str] = []
    for i, x in enumerate(t):
        if x.kind != "s":
            continue
        prev = t[i - 1].v if i > 0 else ""
        nxt = t[i + 1].v if i + 1 < len(t) else ""
        depth, j, func = 0, i - 1, ""
        while j >= 0:
            if t[j].kind == "p" and t[j].v == ")":
                depth += 1
            elif t[j].kind == "p" and t[j].v == "(":
                if depth == 0:
                    func = t[j - 1].v if j > 0 and t[j - 1].kind == "w" else ""
                    break
                depth -= 1
            j -= 1
        like = prev in ("like", "ilike", "similar") or (prev == "to" and i > 1 and t[i - 2].v == "similar")
        regex = func.startswith("regexp_") or prev == "~" or (prev == "*" and i > 1 and t[i - 2].v == "~")
        if not (prev in _COMPARE or nxt in _COMPARE or prev == "|" or nxt == "|" or func in SEARCH_FUNCS or like):
            continue
        value = _literal_text(src[x.start:x.end])
        if like:
            pieces = re.split(r"[%_]+", value)
        elif regex:
            pieces = re.split(_REGEX_META, value)
        else:
            pieces = [value]
        for p in pieces:
            if 1 <= len(p) <= MAX_LITERAL_LEN and p not in out:
                out.append(p)
    return out[:MAX_LITERALS]


def wrappings(src: str, names: list[str]) -> list[list[tuple[str, str]]]:
    """Per parameter (by position), the literals its value is wrapped in by a concatenation in the source:
    `'<' || p_tag || '>'` gives ('<', '>') for p_tag; `p || '%'` gives ('', '%'). In the order found, each once."""
    from .plsql import tokens
    t = tokens(src or "")
    al = [{a.lower() for a in x} for x in param_aliases(src or "", names)]
    out: list[list[tuple[str, str]]] = [[] for _ in names]

    def cat_lit(i: int, step: int) -> str | None:
        """The literal concatenated on one side of token i (step -1: before it, +1: after it), or None."""
        a, b, c = i + step, i + 2 * step, i + 3 * step
        if 0 <= c < len(t) and t[a].v == "|" and t[b].v == "|" and t[c].kind == "s":
            return _literal_text(src[t[c].start:t[c].end])
        return None
    for i, x in enumerate(t):
        if x.kind not in ("w", "q") or (i > 0 and t[i - 1].v == "."):
            continue
        for k, names_k in enumerate(al):
            if x.v in names_k:
                pre, post = cat_lit(i, -1), cat_lit(i, 1)
                if (pre or post) and (pre or "", post or "") not in out[k]:
                    out[k].append((pre or "", post or ""))
    return out
