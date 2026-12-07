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
                  r"\s*\(")],
}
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
    out += ["%s, which acts outside the call" % name for name, pat in OUTSIDE.get(engine, []) if re.search(pat, c)]
    if re.search(DYNAMIC.get(engine, DYNAMIC["oracle"]), c):
        out.append("dynamic SQL")
    return out


def closure(units: dict[str, str], engine: str, extra: dict[str, list[str]] | None = None) -> dict[str, list[str]]:
    """units: lower-case name -> source. Returns name -> reasons, following calls to other units to any depth. extra:
    reasons of a unit's own text found elsewhere (Oracle: `builtins.unit_reasons`, calls outside the application)."""
    direct = {n: direct_reasons(s, engine) + list((extra or {}).get(n, [])) for n, s in units.items()}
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
