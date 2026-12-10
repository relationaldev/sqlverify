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
is left out, with the routine and the package named. Leaving a function out is the safe choice: it is listed, never
called.

The lists. A package is listed whole only when none of its routines changes data, writes into an argument that could
be a table's LOB, or acts outside the call (files, the network, jobs, queues, locks held past the call, other
sessions). When a package mixes such routines with harmless ones, its harmless routines are listed by name instead.
Names that are not routines of a package (its constants, types and exceptions, as Oracle's catalog lists the
package's routines) are not calls and need no listing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .plsql import Site, call_sites, wrapped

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


def _up(parts: tuple | list) -> str:
    return ".".join(parts).upper()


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
        if pkg in DYNAMIC_PACKAGES or pkg in PURE_PACKAGES:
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
        """For a name the text uses: None when it does not reach outside the application (or is no object at
        all: a variable, a column, a keyword), '' when it reaches Oracle-supplied code known to change no data, else
        the reason it makes the function left out."""
        parts, nxt = site.parts, site.next
        shown = _up(parts)
        if site.link:
            return "uses %s@%s over a database link: what it does is unknown" % (shown, site.link.upper())
        a = parts[0]
        if a in self.app or (a in self.read and len(parts) > 1):
            return None
        if a in self.synonyms:
            owner, obj = self.synonyms[a][:2]
            return self._to(owner, obj, "", parts[1:], shown, "the synonym %s" % a.upper(), nxt)
        if len(parts) == 1:
            if a in self.sup.standalone and nxt in ("(", ";"):
                return self.standalone(a, self.sup.standalone[a], shown)
            if a in self.sup.public and nxt in ("(", ";"):
                owner, obj, typ, link = self.sup.public[a]
                if link:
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

    def reasons(self, text: str) -> list[str]:
        """The reasons a text gives (each once, in order): calls outside the application that are not known to
        change no data, database links, and a wrapped text."""
        out: list[str] = []
        if wrapped(text):
            out.append("the text is wrapped: what it does is unknown")
        for s in call_sites(text):
            r = self.outside(s)
            if r and r not in out:
                out.append(r)
        return out


def resolver_for(cat: object, other_schemas: set = frozenset(), allow: dict | None = None) -> Resolver:
    """A Resolver for an Oracle catalog (`engines.base.Catalog`)."""
    app = {k[1] for k in getattr(cat, "packages", {})} | set(getattr(cat, "units", {}))
    return Resolver(getattr(cat, "supplied", None), set(getattr(cat, "schemas", [])), getattr(cat, "synonyms", {}),
                    app, other_schemas, allow)


def unit_reasons(cat: object, other_schemas: set = frozenset()) -> dict[str, list[str]]:
    """Per standalone unit of an Oracle catalog (lower-case name -> text): the reasons its own text gives."""
    rv = resolver_for(cat, other_schemas)
    return {n: rv.reasons(t) for n, t in getattr(cat, "units", {}).items()}
