"""Reading object sources: which functions change data, and where a function is called.

Rules (applied to the source text of every function, procedure and package body, comments removed and string
literals emptied, on each engine separately; either engine's source decides):
- a function changes data when its text holds an INSERT, UPDATE ... SET, DELETE, MERGE, TRUNCATE, a sequence (NEXTVAL,
  nextval(), setval()), COMMIT, ROLLBACK, an autonomous transaction, or CREATE/ALTER/DROP of a table, index, sequence,
  view, function, procedure or trigger;
- dynamic SQL (EXECUTE IMMEDIATE, DBMS_SQL, PL/pgSQL EXECUTE, T-SQL EXEC of a string or sp_executesql): what it runs
  cannot be read before a call, so the function is left out and counted apart;
- a function that names (as a word) another unit of its engine that changes data or runs dynamic SQL inherits the
  reason, to any depth.
"""
from __future__ import annotations

import re

CHANGE = [
    ("INSERT", r"\binsert\s+(into|all|first)\b"),
    ("UPDATE", r"\bupdate\s+[\w$#\".\[\]]+(\s+[\w$#\"]+)?\s+set\b"),
    ("DELETE", r"\bdelete\s+from\b|\bdelete\s+[\w$#\".\[\]]+\s+(where\b|;)"),
    ("MERGE", r"\bmerge\s+into\b"),
    ("TRUNCATE", r"\btruncate\s+(table\s+)?[\w\"\[]"),
    ("a sequence", r"\.\s*nextval\b|\bnextval\s*\(|\bsetval\s*\(|\bnext\s+value\s+for\b"),
    ("COMMIT", r"\bcommit\b"),
    ("ROLLBACK", r"\brollback\b"),
    ("an autonomous transaction", r"\bautonomous_transaction\b"),
    ("DDL", r"\b(create|alter|drop)\s+(or\s+replace\s+)?(global\s+|local\s+)?(temporary\s+|temp\s+)?"
            r"(table|index|sequence|view|function|procedure|trigger)\b"),
]
DYNAMIC = {
    "oracle": r"\bexecute\s+immediate\b|\bdbms_sql\b",
    "postgres": r"\bexecute\s+(?!procedure\b|function\b)",
    "mssql": r"\bsp_executesql\b|\bexec(ute)?\s*\(",
    "db2": r"\bexecute\s+immediate\b|\bprepare\b",
}


def clean(src: str) -> str:
    """Comments removed, string literals emptied, lower case."""
    s = re.sub(r"(?s)/\*.*?\*/", " ", src or "")
    out, i, n = [], 0, len(s)
    while i < n:
        ch = s[i]
        if ch == "'":
            j = i + 1
            while j < n:
                if s[j] == "'" and j + 1 < n and s[j + 1] == "'":
                    j += 2
                    continue
                if s[j] == "'":
                    break
                j += 1
            out.append("''")
            i = j + 1
            continue
        if ch == "-" and s[i:i + 2] == "--":
            j = s.find("\n", i)
            i = n if j < 0 else j
            continue
        out.append(ch)
        i += 1
    return "".join(out).lower()


HEADER = re.compile(r"^\s*create\s+(or\s+(replace|alter)\s+)?(editionable\s+)?(function|procedure|trigger)\b")


def direct_reasons(src: str, engine: str) -> list[str]:
    # the statement that created the unit (SQL Server and Db2 keep it with the source) is not a change of data
    c = HEADER.sub(" ", clean(src), count=1)
    out = [name for name, pat in CHANGE if re.search(pat, c)]
    if re.search(DYNAMIC.get(engine, DYNAMIC["oracle"]), c):
        out.append("dynamic SQL")
    return out


def closure(units: dict[str, str], engine: str) -> dict[str, list[str]]:
    """units: lower-case name -> source. Returns name -> reasons, following calls to other units to any depth."""
    direct = {n: direct_reasons(s, engine) for n, s in units.items()}
    words = {n: set(re.findall(r"[a-z_][a-z0-9_$#]*", clean(s))) for n, s in units.items()}
    calls = {n: sorted((words[n] & set(units)) - {n}) for n in units}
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
                rs.append("calls %s (%s)" % (m, "; ".join(sorted(set(sub)))[:200]))
        memo[n] = rs
        return rs
    return {n: go(n, frozenset()) for n in units}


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
_PG_CAT = (r"pg_catalog|information_schema|pg_stat(?:io)?_[a-z0-9_]+|pg_get_(?:constraintdef|viewdef|functiondef|"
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
    c = HEADER.sub(" ", clean(src), count=1)
    out: list[str] = []
    for m in re.finditer(pat, c):
        name = re.sub(r"[\s\[\]]", "", m.group(0))
        name = name.upper() if engine in ("oracle", "db2") else name
        if name not in out:
            out.append(name)
    return out


def catalog_closure(units: dict[str, str], engine: str) -> dict[str, list[str]]:
    """units: lower-case name -> source. Returns name -> the catalogs of the engine the unit reads, directly or through
    the units it calls (named as words), to any depth: 'USER_CONSTRAINTS', 'calls f (USER_CONSTRAINTS)'."""
    direct = {n: catalogs_named(s, engine) for n, s in units.items()}
    wds = {n: set(re.findall(r"[a-z_][a-z0-9_$#]*", clean(s))) for n, s in units.items()}
    calls = {n: sorted((wds[n] & set(units)) - {n}) for n in units}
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
                rs.append("calls %s (%s)" % (m, "; ".join(sorted(set(sub)))[:200]))
        memo[n] = rs
        return rs
    return {n: go(n, frozenset()) for n in units}


def words(src: str) -> set[str]:
    return set(re.findall(r"[a-z_][a-z0-9_$#]*", clean(src)))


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


def strip_comments(src: str) -> str:
    """Comments removed; string literals kept as written (case kept)."""
    out, i, n = [], 0, len(src or "")
    s = src or ""
    while i < n:
        ch = s[i]
        if ch == "'":
            j = i + 1
            while j < n:
                if s[j] == "'" and j + 1 < n and s[j + 1] == "'":
                    j += 2
                    continue
                if s[j] == "'":
                    break
                j += 1
            out.append(s[i:j + 1])
            i = j + 1
            continue
        if s[i:i + 2] == "--":
            j = s.find("\n", i)
            i = n if j < 0 else j
            continue
        if s[i:i + 2] == "/*":
            j = s.find("*/", i + 2)
            i = n if j < 0 else j + 2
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


def compared_constants(src: str, names: list[str]) -> list[list[tuple[str, str]]]:
    """Per parameter (by position), the literals the source compares it with, in the order they first occur, at
    most MAX_CONSTANTS: `p = lit`, `lit = p` (and <>, !=, <, >, <=, >=, LIKE), `p [NOT] IN (lit, ...)`, `p BETWEEN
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
        out.append(lits[:MAX_CONSTANTS])
    return out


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
