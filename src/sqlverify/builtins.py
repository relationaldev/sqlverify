"""Code a function reaches outside the application: Oracle-supplied packages and routines, other schemas, synonyms
and database links. Default deny: a function is compared only when everything it reaches is either the
application's own readable code or on the lists below of Oracle-supplied code known to change no data and to act
nowhere outside the call.

A function that reaches (directly or through any routine it reaches):
- a routine of an Oracle-supplied package (owned by a user Oracle maintains: SYS, XDB, MDSYS, CTXSYS, ...) that is
  not on PURE_PACKAGES or PURE_ROUTINES;
- an Oracle-supplied standalone function or procedure (reached through a public synonym or its owner's name) that is
  not on PURE_STANDALONE;
- code of a schema that is not read, directly or through a synonym (its source is not read);
- anything through a database link (NAME@LINK);
- a wrapped unit, or a package whose body cannot be read;
- anything the account that reads the catalog cannot see (`Unread`: a helper, a package body, a view, a type's methods,
  what a synonym leads to), or a view whose reading runs such code (`packages.views_that_run`);
is left out, with the routine and the package named. Leaving a function out is the safe choice: it is listed, never
called.

The lists. A package is listed whole only when none of its routines changes data, writes into an argument that could
be a table's LOB, or acts outside the call (files, the network, jobs, queues, locks held past the call, other
sessions). When a package mixes such routines with harmless ones, its harmless routines are listed by name instead.
Names that are not routines of a package (its constants, types and exceptions, as Oracle's catalog lists the
package's routines) are not calls and need no listing.
"""
from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field

from .plsql import Site, call_sites, tokens, wrapped
from .sources import _closing, split_args, strip_comments

# Oracle-supplied packages whose every routine changes no data and acts nowhere outside the call
PURE_PACKAGES = {
    "standard": "the built-in functions of SQL and PL/SQL (UPPER, SUBSTR, TO_CHAR, NVL, ...)",
    "dbms_db_version": "constants naming the version",
    "dbms_assert": "checks of names and literals",
    "dbms_output": "the session's own output buffer, read only by the client",
    "dbms_random": "random values (a seed held by the session only)",
    "utl_raw": "RAW values: conversions, concatenation, comparison, bit operations",
    "utl_encode": "base64, uuencode and quoted-printable encoding",
    "utl_i18n": "conversion of text between character sets, escaping",
    "utl_url": "escaping and unescaping of URLs (no network access)",
    "utl_match": "similarity of strings (edit distance, Jaro-Winkler)",
    "utl_lms": "formatting of messages",
    "utl_call_stack": "reading the call stack and the error stack",
}
# Oracle-supplied packages that mix harmless routines with others: only these routines are known to change no data
PURE_ROUTINES = {
    "dbms_standard": {"raise_application_error", "inserting", "updating", "deleting"},
    "dbms_utility": {"format_error_stack", "format_error_backtrace", "format_call_stack", "get_time", "get_cpu_time",
                     "get_hash_value", "get_endianness", "port_string", "comma_to_table", "table_to_comma",
                     "name_tokenize", "canonicalize"},
    # reading a LOB, and temporary LOBs; not WRITE, WRITEAPPEND, APPEND, COPY, ERASE, TRIM, CONVERTTO..., LOADFROM...,
    # OPEN or FILE...: they write into a LOB that can be a table's, or read files of the server
    "dbms_lob": {"getlength", "get_storage_limit", "getchunksize", "substr", "instr", "compare", "isopen",
                 "istemporary", "read", "createtemporary", "freetemporary"},
    # hashes, MACs and random values; not ENCRYPT and DECRYPT, whose procedure forms write into a LOB argument
    "dbms_crypto": {"hash", "mac", "randombytes", "randominteger", "randomnumber"},
    "dbms_session": {"unique_session_id", "is_role_enabled", "sleep"},
    "dbms_lock": {"sleep"},
    "dbms_application_info": {"read_module", "read_client_info"},
}
# Oracle-supplied standalone functions that public synonyms name and that SQL itself defines as its own functions
PURE_STANDALONE = {"xmlagg": "SQL's XMLAGG aggregate", "collect": "SQL's COLLECT aggregate",
                   "sys_xmlagg": "SQL's SYS_XMLAGG aggregate"}
# Oracle-supplied packages whose calls act outside the call or its transaction (jobs, files, the network, pipes,
# alerts, queues, locks, statistics, sessions): named as changing data rather than as unknown
EFFECT_PACKAGES = ("dbms_scheduler", "dbms_job", "dbms_ijob", "utl_file", "utl_http", "utl_smtp", "utl_tcp",
                   "utl_mail", "dbms_pipe", "dbms_alert", "dbms_aq", "dbms_aqadm", "dbms_lock", "dbms_stats",
                   "dbms_mview", "dbms_snapshot", "dbms_refresh", "dbms_ddl", "dbms_redefinition", "dbms_session",
                   "dbms_transaction", "dbms_flashback", "dbms_xa")
# dynamic SQL: named by `sources.direct_reasons` as dynamic SQL, not here
DYNAMIC_PACKAGES = ("dbms_sql",)
# when the catalog could not say which packages Oracle supplies: names that Oracle's packages carry
SUPPLIED_NAME = re.compile(r"^(?:dbms|utl|owa|ctx|sdo|apex|ord|wpg|sem|xdb|lbac|dbms\$|kupc\$|kupf\$|kupw\$)_|"
                           r"^(?:htp|htf|owa)$")
MAINTAINED = {"sys", "system", "xdb", "mdsys", "ctxsys", "ordsys", "wmsys", "lbacsys", "dvsys", "olapsys",
              "gsmadmin_internal", "audsys", "outln", "dbsnmp", "appqossys", "ojvmsys", "dvf", "remote_scheduler_agent"}


@dataclass
class Supplied:
    """What the source's catalog says of code outside the application (Oracle): `Engine.catalog` fills it."""
    known: bool = False  # read from the catalog (else the names above are used)
    users: set = field(default_factory=set)  # users Oracle maintains (lower case)
    others: set = field(default_factory=set)  # other users of the database, not read (lower case)
    packages: dict = field(default_factory=dict)  # Oracle-supplied package name (lower) -> owner
    standalone: dict = field(default_factory=dict)  # public synonym (lower) -> owner.object, maintained functions
    public: dict = field(default_factory=dict)  # public synonym (lower) -> (owner, object, type, db link) of code
    routines: dict = field(default_factory=dict)  # Oracle-supplied package (lower) -> its routine names (lower)


# Oracle-supplied object types none of whose methods changes data or acts outside the call; any other type of Oracle's
# with methods is not known (DBURITYPE reads a view through a text, HTTPURITYPE sends a request)
PURE_TYPES = frozenset((
    "xmltype anydata anytype anydataset sdo_geometry json_element_t json_object_t json_array_t json_scalar_t "
    "json_key_list xmlgenformattype").split())
# what a unit may depend on without running code through it (a table's rows, a stored result, a name)
_NO_CODE = ("TABLE", "MATERIALIZED VIEW", "SEQUENCE", "CLUSTER", "INDEX", "NON-EXISTENT", "EDITION", "XML SCHEMA", "CONTEXT",
            "DIRECTORY")
# of Oracle's own: a package is judged by the routine that the text calls (`Resolver`), and an operator is SQL's
_OF_ORACLE = ("PACKAGE", "PACKAGE BODY", "TYPE", "VIEW", "SYNONYM", "OPERATOR", "INDEXTYPE", "DOMAIN", "LANGUAGE")
# code whose text no catalog view of the tool shows
_NOT_READ = ("OPERATOR", "INDEXTYPE", "LIBRARY", "JAVA CLASS", "JAVA SOURCE", "JAVA RESOURCE", "ASSEMBLY",
             "MLE MODULE", "MLE ENVIRONMENT")
_CODE = ("FUNCTION", "PROCEDURE", "PACKAGE", "TYPE")  # code that a unit's text may name, followed (`Unread.uses`)
_UNKNOWN = "what it does is unknown"
# names before a '(' that are no operator of the application's: SQL's own functions, which come before an operator of
# the same name (asked of Oracle 23.26 for each), and the words of PL/SQL
_SQL_OWN = frozenset((
    "abs add_months avg cast ceil chr coalesce concat count decode floor greatest initcap instr last_day least length listagg lnnvl "
    "lower lpad ltrim max min mod months_between nullif numtodsinterval nvl nvl2 power regexp_count regexp_instr regexp_like "
    "regexp_replace regexp_substr replace round rpad rtrim sign sqrt substr sum sys_context to_char to_clob to_date to_number "
    "to_timestamp translate trim trunc upper char column else exists for from group having in insert into is like minus "
    "not number on or order raise_application_error select set table then union update user values varchar varchar2 where with "
    "and as between by all if elsif while when return using case updating extend next prior").split())
_SQL_WORD = re.compile(r"\b(?:select|insert|update|delete|merge|open)\b", re.I)
_GRANTS = "GRANT DEBUG ANY PROCEDURE ON SCHEMA %s, or GRANT READ ON SYS.DBA_OBJECTS,"


_LOB_WRITES = frozenset("write writeappend append copy erase trim converttoclob converttoblob".split())
# what an own LOB may be handed to: these fill no variable of the caller
_LOB_READS = frozenset("values if elsif while when and or not in return nvl length lengthb substr instr to_char upper lower "
                       "put_line".split())
_LOB_VALUES = frozenset("null empty_clob empty_blob to_clob to_nclob".split())


@functools.lru_cache(maxsize=256)
def _own_lobs(text: str) -> set:
    """The LOB variables of a routine that no table's LOB can stand in: declared here, given only texts, and handed to
    nothing but DBMS_LOB and functions that read. Default deny: any other use of the name takes it out."""
    t = tokens(text)
    lobs, out = ("clob", "nclob", "blob"), set()
    for i, x in enumerate(t[:-2]):
        if x.kind == "w" and t[i + 1].v in lobs and t[i + 2].v in (";", ":=", "default"):
            out.add(x.v)
    into, calls = False, [""]
    for i, x in enumerate(t[:-1]):
        nxt = t[i + 1].v
        if x.kind == "p" and x.v == "(":
            before = [y.v for y in t[max(0, i - 3):i]]
            calls.append("" if not i or t[i - 1].kind == "p" else "dbms_lob" if before[:2] == ["dbms_lob", "."] else before[-1])
        elif x.kind == "p" and x.v == ")":
            calls = calls[:-1] or [""]
        elif x.kind == "p" and x.v == ";" or x.v in ("from", "values", "select", "using", "where"):
            into = False
        elif x.v == "into":
            into = True
        elif x.v in ("function", "procedure") and t[i + 1].v in _LOB_READS:
            return set()
        if x.v not in out or x.kind not in ("w", "q"):
            continue
        value = nxt in lobs and 2 or nxt in (":=", "default") and 1  # a declaration, an assignment
        if value and i + value < len(t) and t[i + value].v in (":=", "default"):
            end = next((j for j in range(i, len(t)) if t[j].v == ";"), len(t))
            given = t[i + value + 1:end]
            depth, joined = 0, False
            for y in given:
                depth += (y.v == "(") - (y.v == ")") if y.kind == "p" else 0
                joined = joined or y.v == "|" and not depth  # a || b is a new value
            safe = not any(y.kind in ("w", "q") and (y.v == "case" if joined else y.v not in _LOB_VALUES) for y in given)
        else:
            safe = not nxt in (":=", "default", "in", "out") and not (nxt in lobs and t[i + 2:i + 3] and t[i + 2].v != ";")
        if not safe or into or t[max(0, i - 1)].v in (".", ":") or calls[-1] not in _LOB_READS | {"", "dbms_lob"}:
            out.discard(x.v)
    return out


@dataclass
class Unread:
    """What the code of the schemas read depends on, from ALL_DEPENDENCIES, and what of it the account can read (names
    as Oracle holds them, in upper case unless quoted). Default deny: what cannot be seen is not taken for nothing."""
    read: set = field(default_factory=set)  # the schemas read
    maintained: set = field(default_factory=set)  # the users Oracle maintains
    whole: set = field(default_factory=set)  # the schemas of which this account sees every object and text
    refs: dict = field(default_factory=dict)  # (owner, name, type) -> [(owner, name, type, database link)]
    objects: dict = field(default_factory=dict)  # (owner, name) -> {type: status} of the objects the account sees
    synonyms: dict = field(default_factory=dict)  # (owner, name) -> (owner, name, database link)
    methods: dict = field(default_factory=dict)  # (owner, type name) -> the number of its methods
    texts: dict = field(default_factory=dict)  # (owner, name, type) -> its text, as far as the account sees it
    indexes: dict = field(default_factory=dict)  # (schema, table), lower case -> [(index, its expression)] that call code
    errors: set = field(default_factory=set)  # (owner, name, type) of what did not compile, by ALL_ERRORS
    _named: dict = field(default_factory=dict)

    def why(self, owner: str, name: str, typ: str, link: str = "", hops: int = 0) -> str:
        """'' when what a unit depends on is readable, holds no code, or is Oracle's own (`Resolver` judges that);
        else the reason it makes the unit left out."""
        shown = "%s.%s" % (owner, name)
        if link:
            return "uses %s over the database link %s: %s" % (shown, link, _UNKNOWN)
        if typ == "TABLE" and owner in self.read and (owner, name) not in self.objects:
            return "reads the table %s, which this account cannot see: whether its rows are the same on both sides, " \
                   "and what its columns run, is unknown" % shown
        if typ == "TYPE" and owner in self.maintained and self.methods.get((owner, name), 1) and \
                name.lower() not in PURE_TYPES:
            return "uses %s, an Oracle-supplied object type that is not on the list of those known to change no data: " \
                   "%s" % (shown, _UNKNOWN)
        if owner in self.maintained and typ in ("FUNCTION", "PROCEDURE") and name.lower() not in PURE_STANDALONE:
            return "calls %s, an Oracle-supplied routine that is not on the list of built-ins known to change no data: %s" % (
                shown, _UNKNOWN)
        if typ in _NO_CODE or owner in self.maintained and typ in _OF_ORACLE:
            return ""
        if typ == "SYNONYM":
            return self._synonym(owner, name, shown, hops)
        if typ in _NOT_READ:
            return "uses %s (%s), whose code this version does not read: %s" % (shown, typ.lower(), _UNKNOWN)
        if typ == "TYPE" and self.methods.get((owner, name)) == 0:
            return ""  # a collection, or an object type without methods: no code
        if typ not in _CODE + ("VIEW",):  # an analytic view, a property graph, a kind of a later version
            return "uses %s (%s), which may run code that this version does not read: %s" % (shown, typ.lower(), _UNKNOWN)
        if owner not in self.read:
            return "uses %s, a %s of a schema that is not read: %s" % (shown, typ.lower(), _UNKNOWN)
        if typ in ("FUNCTION", "PROCEDURE", "VIEW"):
            return self._text(owner, name, typ, "the %s %s" % (typ.lower(), shown))
        if typ in ("PACKAGE", "TYPE"):
            what = "the body of the %s %s" % (typ.lower(), shown)
            if typ not in self.objects.get((owner, name), {}):
                return "calls %s, which this account cannot see: %s" % (shown, _UNKNOWN)
            if (owner, name, typ + " BODY") in self.texts or typ + " BODY" in self.objects[(owner, name)]:
                return self._text(owner, name, typ + " BODY", what)
            if owner in self.whole:
                return ""  # there is no body
            return "calls %s, of which this account cannot see whether it has a body, nor its text: %s" % (
                shown, _UNKNOWN)
        return _UNKNOWN

    def _text(self, owner: str, name: str, typ: str, what: str) -> str:
        if not self.texts.get((owner, name, typ), "").strip():
            return "calls or reads %s, whose text this account cannot see: %s" % (what, _UNKNOWN)
        valid = self.objects.get((owner, name), {}).get(typ, "VALID") == "VALID"
        if typ == "TRIGGER" and valid and (owner, name, typ) not in self.refs and owner in self.whole:
            # DEBUG ANY PROCEDURE shows neither what a trigger uses nor an operator: the names called in its SQL are asked
            odd = self._may_be_operators(owner, name)
            return "" if not odd else "calls or reads %s, which uses %s: an operator of the application's own, if it is one, " \
                "is not shown to this account (GRANT READ ON SYS.DBA_OBJECTS shows it): %s" % (what, ", ".join(odd[:3]).upper(), _UNKNOWN)
        if owner in self.whole and (valid or (owner, name, typ) not in self.errors):
            return ""
        if not valid:  # its dependencies are not complete
            return "calls or reads %s, which is not valid, so that what it uses cannot be told: %s" % (what, _UNKNOWN)
        if (owner, name, typ) not in self.refs:
            return "calls or reads %s, of which this account cannot see what it uses (%s shows it): %s" % (
                what, _GRANTS % owner, _UNKNOWN)
        return ""

    def _may_be_operators(self, owner: str, name: str) -> list[str]:
        """The names a trigger's text calls that are neither SQL's own functions nor objects of the schema seen here."""
        text = self.texts[(owner, name, "TRIGGER")]
        head, *body = re.split(r"(?i)\b(?=declare\b|begin\b|compound\b)", strip_comments(text), maxsplit=1)
        if not re.search(r"(?i)\bwhen\b", head) and not _SQL_WORD.search("".join(body) or head):  # PL/SQL takes no operator
            return []
        # one schema gives a name once to an operator, a table, a routine ..; an index or a trigger may have it as well
        return sorted({".".join(s.parts) for s in call_sites(text) if s.next == "(" and s.parts[-1] not in _SQL_OWN and not (
            set(self.objects.get((owner, s.parts[0].upper()), {})) - {"INDEX", "TRIGGER", "OPERATOR"} or len(s.parts) > 1 and (
                s.parts[0].upper() in self.maintained or s.parts[0] in PURE_PACKAGES or s.parts[0] in PURE_ROUTINES or
                s.parts[0] in EFFECT_PACKAGES))})

    def _synonym(self, owner: str, name: str, shown: str, hops: int) -> str:
        to = self.synonyms.get((owner, name))
        if to is None or hops > 9:
            return "uses the synonym %s, of which this account cannot see what it leads to: %s" % (shown, _UNKNOWN)
        if to[0] in self.maintained and not to[2]:
            return ""
        types = self.objects.get((to[0], to[1]), {})
        if not types and not to[2]:
            return "uses %s.%s through the synonym %s, which this account cannot see: %s" % (to[0], to[1], shown,
                                                                                            _UNKNOWN)
        for t in sorted(types) or ["?"]:
            w = self.why(to[0], to[1], t, to[2], hops + 1)
            if w:
                return w
        return ""

    def add_named(self, key: tuple, found: dict) -> None:
        """What a unit uses of which ALL_DEPENDENCIES shows this account nothing (the body of a package or type, a
        type's specification, a trigger), by the names in its text; found: (owner, name) -> the types of the object of
        that name, by DBA_OBJECTS, which names every object. A name in its own schema comes before a public synonym;
        a variable of an object's name counts as the object. What a named object holds without the text naming it (the
        type of a column) is that of the object itself."""
        got = self.refs.setdefault(key, [])
        for s in call_sites(self.texts[key]):
            up = tuple(p.upper() for p in s.parts)
            for own, name in [(key[0].upper(), up[0])] + ([up[:2]] if len(up) > 1 else []) + [("PUBLIC", up[0])]:
                types = found.get((own, name), ())
                got += [(own, n, t, "") for n, t in sorted(types) if t != "SEQUENCE" and (own, n, t, "") not in got
                        and (own, n, t) != key]
                if types:
                    break
        for own, name, typ, _ in got:  # grows
            got += [r for r in self.refs.get((own, name, typ), []) if r[2] == "TYPE" and r not in got]

    def leads_to(self, name: str) -> tuple[str, str] | None:
        """The object of a schema read that a synonym (its lower-case name) leads to, lower case; None otherwise."""
        for k in sorted(self.synonyms):
            if k[1].lower() != name or k[0] not in self.read | {"PUBLIC"}:
                continue
            for _ in range(10):
                town, tname, link = self.synonyms[k]
                if link or town not in self.read:
                    break
                if (town, tname) not in self.synonyms or "SYNONYM" not in self.objects.get((town, tname), {}):
                    return town.lower(), tname.lower()
                k = (town, tname)
        return None

    def tables(self) -> dict[str, str]:
        """The tables that run code when they are read (a virtual column that calls a function, a column of an object
        type with methods, which a comparison calls): lower-case name -> that code, written as calls."""
        out: dict[str, str] = {}
        for (own, name, typ), refs in self.refs.items():
            calls = ["%s.%s();" % x[:2] for x in refs if typ == "TABLE" and x[0] not in self.maintained and
                     x[2] not in _NO_CODE]
            if calls:
                out[name.lower()] = out.get(name.lower(), "") + "\n".join(calls).lower()
        return out

    def names(self) -> dict[str, str]:
        """Lower-case name -> the reason, for every object the code read depends on that is not readable."""
        out: dict[str, str] = {}
        for refs in self.refs.values():
            for own, name, typ, link in refs:
                if name.lower() not in out:
                    w = self.why(own, name, typ, link)
                    if w:
                        out[name.lower()] = w
        return out

    def of_unit(self, name: str, types: tuple, text: str) -> list[str]:
        """The reasons of the units of a lower-case name that its text does not show by a name (`names` finds those):
        what is not known of the unit itself, and a dependency the text does not name (a type's method called on a
        column)."""
        out: list[str] = []
        said = {p for s in call_sites(text) for p in s.parts}
        if not said & {"nextval", "currval"}:
            out += ["a sequence (%s.%s, which its text does not show it use)" % k for k in sorted(
                {r[:2] for t in types for u in self.units_named().get((name, t), []) for r in self.refs.get(u, [])
                 if r[2] == "SEQUENCE"})]
        for t in types:
            for k in self.units_named().get((name, t), []) if t != "TYPE" else []:
                what = "the body of the %s" % t[:-5].lower() if t.endswith(" BODY") else "the %s" % t.lower()
                w = self._text(*k, "%s %s.%s" % (what, k[0], k[1]))
                out += [w] if w and w not in out else []
                for ref in self.refs.get(k, []):
                    w = self.why(*ref) if ref[1].lower() not in said else ""
                    out += [w] if w and w not in out else []
        return out

    def uses(self) -> dict[str, set]:
        """Lower-case name of a unit -> the names of the routines, packages and types it uses, by ALL_DEPENDENCIES: what
        its text calls, however it is written there."""
        out: dict[str, set] = {}
        for (own, name, typ), refs in self.refs.items():
            if typ in _UNIT_TYPES:
                got = {r[1].lower() for r in refs if r[2] not in _NO_CODE and not r[3] and r[0] in self.read}
                out.setdefault(name.lower(), set()).update(got)
        return out

    def unsaid(self, name: str, types: tuple, text: str, synonyms: dict) -> list[str]:
        """The routines, packages and types of the schemas read that the units of a name use and their text does not
        name (a type's method called on a column); synonyms: lower-case name -> the name it leads to."""
        said = {p for s in call_sites(text) for p in s.parts}
        said |= {synonyms[p] for p in said if p in synonyms}
        return sorted({r[1].lower() for t in types for k in self.units_named().get((name, t), [])
                       for r in self.refs.get(k, []) if r[2] not in _NO_CODE and not r[3] and r[0] in self.read} - said)

    def units_named(self) -> dict[tuple, list]:
        if not self._named:
            for k in sorted(self.texts):
                self._named.setdefault((k[1].lower(), k[2]), []).append(k)
        return self._named


def _up(parts: tuple | list) -> str:
    return ".".join(parts).upper()


# what an XPath or XQuery may call without reaching an address; any other name before "(" gives a reason
_XPATH = set("text node comment element attribute processing-instruction count sum avg min max string number boolean not true false position "
             "last contains starts-with ends-with matches concat substring substring-before substring-after string-length string-join "
             "normalize-space translate upper-case lower-case name local-name namespace-uri floor ceiling round abs data exists empty "
             "distinct-values if in return and or then else where satisfies".split())
_XML_READS = re.compile(r"(?i)(?<![\w$#])((?:[\w$#]+\s*|\)\s*|\"\s*)\.\s*)?\"?(xmltransform|transform|xmlquery|xmltable|xmlexists|existsnode|extract|extractvalue)"
                        r"\"?\s*\(")


def _by_address(text: str, own: set = frozenset()) -> list[str]:
    """An XPath, XQuery or stylesheet reads a table or a view, and what that view runs, by its address. A stylesheet may stand in
    a table: whatever runs one gives a reason; whatever runs an XPath or XQuery gives one too, unless that is one plain text
    that calls nothing but `_XPATH` (own: the names of the application's packages, whose own routines of these names are none)."""
    t = strip_comments(text or "")
    if re.search(r"(?i)oradb", t):
        return ["holds an address (oradb) by which an XPath or XQuery reads a table or a view: %s" % _UNKNOWN]
    for m in _XML_READS.finditer(t):
        before, name = (m.group(1) or "").strip(' ."\n\t').lower(), m.group(2).lower()
        if before in own and not re.search(r'(?i)(?<![\w$#])%s"?(?!["\s]*\.)(?![\w$#])' % re.escape(before), t) or \
                name == "transform" and not m.group(1):
            continue
        args = split_args(t[m.end():_closing(t, m.end())])
        if name == "extract" and not m.group(1) and len(args) == 1:
            continue  # EXTRACT(YEAR FROM d)
        if name.endswith("transform"):
            return ["runs a stylesheet, which may read any table or view by its address: %s" % _UNKNOWN]
        if name[:3] == "xml":  # the grammar takes texts only
            paths = re.findall(r"'(?:[^']|'')*'", " ".join(args))
        else:
            paths = args[0 if m.group(1) else 1:][:1]
        if not paths or any(not re.fullmatch(r"\s*'(?:[^']|'')*'\s*", x) or "(:" in x or
                            set(re.findall(r"([\w.:-]+)\s*\(", x.lower())) - _XPATH for x in paths):
            return ["runs an XPath or XQuery that is not one plain text of harmless calls and may read any table or view by its "
                    "address: %s" % _UNKNOWN]
    return []


class Resolver:
    """Whether a name an Oracle text uses reaches code outside the application, and what is known of it."""

    def __init__(self, sup: Supplied | None, read: set, synonyms: dict, app_names: set,
                 other_schemas: set = frozenset(), allow: dict | None = None):
        self.sup = sup or Supplied()
        # further routines known to change data only through the transaction (phase 3: `writes.EFFECTS_ALLOWED`,
        # for routines compared by their effects inside a rolled-back transaction); none for the functions of phase 1
        self.allow = allow or {}
        self.read = {s.lower() for s in read}
        self.users = (self.sup.users or MAINTAINED) - self.read
        self.others = ({s.lower() for s in other_schemas} | self.sup.others) - self.read - self.users
        self.synonyms = synonyms  # private synonyms: name lower -> (owner, object) or ('@link', object)
        self.app = app_names  # names of the application's packages and standalone units (lower)
        self.unread: Unread | None = None  # what the account that reads the catalog cannot see (`resolver_for`)
        self.hidden: dict[str, str] = {}  # its names (`Unread.names`) -> the reason
        self.views: dict[str, str] = {}  # the views whose reading runs code that must not run (`resolver_for`)
        # the schemas read whose name a unit or a synonym of the application has too: Oracle takes that one first in S.R
        self.shadowed = {s for s in self.read if s in app_names or s in synonyms}

    def is_supplied_package(self, name: str) -> bool:
        if name in self.app:
            return False
        if name in self.sup.packages:
            return True
        if self.sup.known:  # the catalog lists every Oracle-supplied package this user can call
            return False
        return bool(SUPPLIED_NAME.match(name)) or name in PURE_PACKAGES or name in PURE_ROUTINES or \
            name in EFFECT_PACKAGES

    def supplied(self, pkg: str, routine: str | None, shown: str) -> str:
        """'' when the call of an Oracle-supplied package's routine is known to change no data, else the reason."""
        if pkg in DYNAMIC_PACKAGES:  # by its own name: `sources.DYNAMIC` says it
            return "" if pkg in shown.lower() else "dynamic SQL (calls %s, which is %s)" % (shown, pkg.upper())
        if pkg in PURE_PACKAGES:
            return ""
        if routine is None:
            return ""  # the package's name alone (in %TYPE, a qualified type): not a call
        listed = PURE_ROUTINES.get(pkg, set())
        if routine in listed or routine in self.allow.get(pkg, set()):
            return ""
        known = self.sup.routines.get(pkg)
        if known is not None and routine not in known:
            return ""  # a constant, type or exception of the package: not a call
        if pkg in EFFECT_PACKAGES:
            return "calls %s, an Oracle package whose calls act outside the call" % pkg.upper()
        return ("calls %s, a routine of the Oracle-supplied package %s that is not on the list of built-ins known "
                "to change no data: what it does is unknown" % (shown, ("%s.%s" % (self.sup.packages[pkg], pkg)
                                                                       if pkg in self.sup.packages else pkg).upper()))

    def standalone(self, name: str, target: str, shown: str) -> str:
        if name in PURE_STANDALONE:
            return ""
        return ("calls %s, the Oracle-supplied routine %s, which is not on the list of built-ins known to change no "
                "data: what it does is unknown" % (shown, target.upper()))

    def _to(self, owner: str, obj: str, typ: str, rest: tuple, shown: str, via: str, nxt: str) -> str | None:
        """A name that a synonym (private or public) points to."""
        o, n = owner.lower(), obj.lower()
        if o.startswith("@"):
            return "uses %s through %s, which points over the database link %s: what it does is unknown" % (
                shown, via, o[1:].upper())
        if o in self.read:
            return None  # the application's own object: followed by the caller
        if o in self.users:
            if rest:  # SYNONYM.ROUTINE: the synonym names a package
                return self.supplied(n, rest[0], shown)
            if nxt in ("(", ";") and typ != "PACKAGE":  # SYNONYM(...): a standalone routine
                return self.standalone(n, "%s.%s" % (o, n), shown)
            return None  # a table or view Oracle supplies, read
        return "calls %s through %s (%s.%s), which is not read: what it does is unknown" % (shown, via, owner, obj)

    def outside(self, site: Site) -> str | None:
        """What `_outside` says of a name; when it gives no reason, that of an object the account cannot see, or of a
        view whose reading runs code that must not run, under that name."""
        if len(site.parts) > 1 and site.parts[0] in self.shadowed:
            return self._shadow(site.parts[0], _up(site.parts))
        why = self._outside(site)
        if why or not (self.hidden or self.views):
            return why
        parts = site.parts
        name = parts[1] if len(parts) > 1 and parts[0] in self.read else parts[0]
        return self.hidden.get(name) or self.views.get(name) or why

    def _shadow(self, schema: str, shown: str) -> str:
        return "calls or reads %s: %s is the name of a schema and of a package, type or synonym of the application, which Oracle takes " \
            "first: %s" % (shown, schema.upper(), _UNKNOWN)

    def _outside(self, site: Site) -> str | None:
        """For a name the text uses: None when it does not reach outside the application (or is no object at
        all: a variable, a column, a keyword), '' when it reaches Oracle-supplied code known to change no data, else
        the reason it makes the function left out."""
        parts, nxt = site.parts, site.next
        shown = _up(parts)
        if site.link:
            return "uses %s@%s over a database link: what it does is unknown" % (shown, site.link.upper())
        a = parts[0]
        if a in self.read and len(parts) > 1 and parts[1] in self.synonyms and parts[1] not in self.app:  # OWNER.SYNONYM
            owner, obj = self.synonyms[parts[1]][:2]
            return self._to(owner, obj, "", parts[2:], shown, "the synonym %s" % parts[1].upper(), nxt)
        if a in self.app or (a in self.read and len(parts) > 1):
            return None
        if a in self.synonyms:
            owner, obj = self.synonyms[a][:2]
            return self._to(owner, obj, "", parts[1:], shown, "the synonym %s" % a.upper(), nxt)
        if len(parts) == 1:
            if a in self.sup.standalone and nxt in ("(", ";"):
                return self.standalone(a, self.sup.standalone[a], shown)
            if a in self.sup.public:  # with or without a parenthesis
                owner, obj, typ, link = self.sup.public[a]
                if link and nxt in ("(", ";"):
                    return self._to("@" + link, obj, typ, (), shown, "the public synonym %s" % a.upper(), nxt)
                if typ in ("FUNCTION", "PROCEDURE") and owner.lower() not in self.users:
                    return self._to(owner, obj, typ, (), shown, "the public synonym %s" % a.upper(), nxt)
            return None
        b = parts[1]
        if a in self.users:
            if self.is_supplied_package(b) or b in self.sup.packages:
                return self.supplied(b, parts[2] if len(parts) > 2 else None, shown)
            if len(parts) == 2 and nxt in ("(", ";"):
                return self.standalone(b, "%s.%s" % (a, b), shown)
            if len(parts) > 2 and nxt in ("(", ";"):
                return self.supplied(b, parts[2], shown)
            return None  # a table or view of SYS (DUAL), read
        if self.is_supplied_package(a):
            return self.supplied(a, b, shown)
        if a in self.sup.public:
            owner, obj, typ, link = self.sup.public[a]
            if link:
                return self._to("@" + link, obj, typ, parts[1:], shown, "the public synonym %s" % a.upper(), nxt)
            if typ == "PACKAGE":
                if owner.lower() in self.users:
                    return self.supplied(obj.lower(), b, shown)
                return self._to(owner, obj, typ, parts[1:], shown, "the public synonym %s" % a.upper(), nxt)
        if a in self.others:
            return "calls %s in the schema %s, which is not read: what it does is unknown" % (shown, a.upper())
        return None

    def unnamed(self, name: str, text: str, types: tuple = ()) -> list[str]:
        """The reasons of a unit that its text does not show (`Unread.of_unit`), and that of a call by its schema's name."""
        owners = {k[0].lower() for t in types or _UNIT_TYPES for k in self.unread.units_named().get((name, t), [])} if self.unread and \
            self.shadowed else set()
        return [self._shadow(o, "%s.%s" % (o, name)) for o in sorted(owners & self.shadowed)] + _by_address(text, self.app) + (
            self.unread.of_unit(name, types or _UNIT_TYPES + ("VIEW",), text) if self.unread is not None else [])

    def lob(self, site: Site, text: str) -> str:
        """The reason of a call in this text that writes into a LOB it is handed, unless that is one of `_own_lobs`:
        the routines of DBMS_LOB, and j.TO_CLOB(c), j.GET_CLOB(key, c) of Oracle's JSON types."""
        parts, given = site.parts, ()
        if parts[-1] in _LOB_WRITES and parts[-2:-1] != ("standard",) and site.args and self.outside(site) == "":
            given = site.args[:1]
        elif re.fullmatch(r"(?:to|get)_(?:clob|nclob|blob)", parts[-1]) and (
                parts[0] not in self.app | self.read or re.search(r"(?i)json_\w+_t\b", text)):
            given = site.args[:1] if parts[-1].startswith("to") else site.args[1:2]
        if not given or given[0] in _own_lobs(text) and "dbms_lob" not in self.app:
            return ""
        return ("calls %s on a LOB that can be a table's: what it changes there is not followed (a CLOB or BLOB variable of the "
                "routine that only DBMS_LOB.CREATETEMPORARY or a text fills would be)" % _up(parts))

    def reasons(self, text: str) -> list[str]:
        """The reasons a text gives (each once, in order): calls outside the application that are not known to
        change no data, database links, and a wrapped text."""
        out: list[str] = []
        if wrapped(text):
            out.append("the text is wrapped: what it does is unknown")
        out += _by_address(text, self.app)
        for s in call_sites(text):
            r = self.outside(s)
            r = self.lob(s, text) or r
            if r and r not in out:
                out.append(r)
        return out


def resolver_for(cat: object, other_schemas: set = frozenset(), allow: dict | None = None,
                 views: dict | None = None) -> Resolver:
    """A Resolver for an Oracle catalog (`engines.base.Catalog`). views: the views whose reading runs code that must
    not run (`packages.views_that_run` when not given)."""
    app = {k[1] for k in getattr(cat, "packages", {})} | set(getattr(cat, "units", {}))
    rv = Resolver(getattr(cat, "supplied", None), set(getattr(cat, "schemas", [])), getattr(cat, "synonyms", {}),
                  app, other_schemas, allow)
    rv.unread = getattr(cat, "unread", None)
    if rv.unread is not None:
        rv.hidden = rv.unread.names()
    for (_, low), pk in getattr(cat, "packages", {}).items():
        if pk.name != pk.name.upper() and (low in rv.sup.packages or low in PURE_PACKAGES or low in PURE_ROUTINES or
                                           low in EFFECT_PACKAGES or SUPPLIED_NAME.match(low)):
            rv.hidden[low] = "names %s, a package of Oracle's or %s.\"%s\" of the application: %s" % (
                low.upper(), pk.schema, pk.name, _UNKNOWN)
    rv.hidden.update({k: "%s: %s" % (w, _UNKNOWN) for k, w in getattr(cat, "unsure", {}).items()})
    if views is None and getattr(cat, "views", None):
        from .packages import views_that_run
        views = views_that_run(cat)
    rv.views = views or {}
    return rv


_UNIT_TYPES = ("FUNCTION", "PROCEDURE", "PACKAGE", "PACKAGE BODY", "TYPE", "TYPE BODY")


def unit_reasons(cat: object, other_schemas: set = frozenset(), rv: Resolver | None = None) -> dict[str, list[str]]:
    """Per standalone unit of an Oracle catalog (lower-case name -> text): the reasons its own text gives, and those
    of what it depends on without naming it."""
    rv = rv or resolver_for(cat, other_schemas)
    # what is unknown under the unit's own name is said by its callers
    return {n: [x for x in rv.reasons(t) if x != rv.hidden.get(n)] + rv.unnamed(n, t)
            for n, t in getattr(cat, "units", {}).items()}
