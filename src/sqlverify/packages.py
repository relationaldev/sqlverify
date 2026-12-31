"""Oracle package routines: which public functions can be compared, and their counterparts on the target.

Every routine a package specification declares (Oracle's catalog: ALL_PROCEDURES, ALL_ARGUMENTS) is accounted for:
either it is compared, or it is listed as left out with one reason, in this order:
  1. a procedure (compared by its effects, `effects`, only with --compare-effects);
  2. a pipelined table function (it returns rows, not one value);
  3. an OUT or IN OUT parameter;
  4. a PL/SQL-only type as a parameter or the result (a record, a collection declared in a package, a cursor; BOOLEAN
     only on a server whose SQL cannot pass it, before Oracle 23ai), a collection or object of a schema-level SQL
     type (CREATE TYPE: not one value), or another type the comparison does not pass as one value;
  5. the package does not compile on the source, or has no body;
  6. no counterpart on the target, or an overload that cannot be paired (or called) without doubt;
  7. the counterpart does not return a single value;
  8. it changes data or runs dynamic SQL, read from its own text in the package body and from every routine it
     reaches: routines of the same package (private ones too), routines of other packages, standalone functions and
     procedures, the initialisation of every package reached (the initialisers of its declarations and its
     initialisation block); code outside the application is denied unless known to change no data (`builtins`:
     an Oracle-supplied routine not on its lists, a schema that is not read, a synonym to either, a database link, a
     wrapped or unreadable body make the routine left out, because what it does is unknown);
  9. it reads the engine's own catalog (the same reading).
Routines the body defines that the specification does not declare are listed as private to the package body. A
package whose specification does not compile has no routine in Oracle's catalog: the routines its text declares are
listed as left out (or the package itself, when none can be read).

Counterparts. A package function's counterpart is looked up under the naming convention of its package: a schema
per package (`package.function`), `package$function`, `package_function` or `package__function` in the target
schema. Unless `--package-naming` names one, the convention of each package is detected from the target: the one
under which most of its routine names have a function; when two conventions find the same number, the package's
routines are left out (choose one with --package-naming). A `[package_functions]` pair of the mapping file is used
before any convention. Overloads (routines of one name) are paired by the number of their parameters, then by the
kinds of their parameters (number, text, date, boolean); a pairing that is not certain is not made. A routine whose
call could also match another overload through parameters with defaults is left out on either side. A target
function that two source routines would pair with is given to neither.

Package state. A function that reads or sets a variable of a package (its own or another's, in the specification
or the body; constants are not variables) is compared like any other, and its record says so. Before each of its
calls on the source the session's package state is reset (`Engine.reset_package_state`), so that every call starts
from the packages' initial state, as every call on PostgreSQL starts in a new transaction.
"""
from __future__ import annotations

import collections
import re
from dataclasses import dataclass, field
from typing import Any

from .engines.base import Catalog, Function, Package
from .functions import ORA_SCALAR, FnPair, _single_value, change_reason, target_reasons
from .kinds import kind
from .naming import CONVENTIONS, Mapping, convention_name, split_name
from .builtins import Resolver, resolver_for, unit_reasons
from .plsql import BodyModel, Routine, Site, SpecModel, assigned, call_sites, calls_in, package_constants, \
    parse_body, parse_spec, tokens, without_defaults, wrapped
from .sources import Units, catalog_closure, catalogs_named, closure, direct_reasons, shortened, synonyms_of, words

PLSQL_ONLY = {"BOOLEAN": "BOOLEAN", "PL/SQL BOOLEAN": "BOOLEAN", "PL/SQL RECORD": "a record",
              "TABLE": "a collection", "VARRAY": "a collection", "PL/SQL TABLE": "a collection",
              "PL/SQL INDEX TABLE": "a collection", "REF CURSOR": "a cursor"}
SQL_COLLECTION = {"TABLE": "collection", "VARRAY": "collection"}  # of a schema-level SQL type (CREATE TYPE)
re_type = re.compile(r"^\s*([A-Z/ ]+?)\s*\((.+)\)\s*$")  # 'TABLE (PKG.NUM_TAB)': the data type and the type named
REASON_PROCEDURE = "a procedure (procedures are compared by their effects only with --compare-effects, " \
    "--source-is-a-copy and --target-is-a-copy)"
REASON_PRIVATE = "private to the package body (not declared in the specification)"
REASON_NO_COUNTERPART = "no counterpart on the target"
REASON_DOUBT = "an overload that cannot be paired without doubt"


@dataclass
class PkgModel:
    pkg: Package
    spec: SpecModel
    body: BodyModel
    texts: dict  # routine name (lower) -> list of body texts (every definition of the name, public or private)
    own: dict  # subprogram id -> (specification declaration, body text)
    private: list  # [Routine]
    variables: set
    spec_variables: set
    problem: str = ""


def _sig(r: Routine) -> str:
    """A routine's name and parameter list, as tokens: the specification and the body must agree on them."""
    t = tokens(r.text)
    out, depth = [], 0
    for x in t[1:]:
        if x.v == "(" and x.kind == "p":
            depth += 1
        elif x.v == ")" and x.kind == "p":
            depth -= 1
            if depth == 0:
                out.append(")")
                break
        elif depth == 0 and len(out) >= 1:
            break
        out.append(x.v)
    return " ".join(out)


def model(pk: Package) -> PkgModel:
    spec = parse_spec(pk.spec)
    if wrapped(pk.body):
        body = BodyModel(problem="the package body is wrapped")
    else:
        body = parse_body(pk.body) if pk.body else BodyModel(problem="no body")
    texts: dict[str, list[str]] = collections.defaultdict(list)
    for r in body.routines:
        texts[r.name].append(r.text)
    own: dict[Any, tuple[str, str]] = {}
    seen: collections.Counter = collections.Counter()
    by_sig: dict[str, list[Routine]] = collections.defaultdict(list)
    for r in body.routines:
        by_sig[_sig(r)].append(r)
    used: set[int] = set()
    spec_by_name: dict[str, list[Routine]] = collections.defaultdict(list)
    for d in spec.routines:
        spec_by_name[d.name].append(d)
    for fn in pk.routines:
        n = fn.name.lower()
        k = seen[n]
        seen[n] += 1
        decls = spec_by_name.get(n, [])
        if k >= len(decls):
            continue
        d = decls[k]
        body_r = next((r for r in by_sig.get(_sig(d), []) if id(r) not in used), None)
        if body_r is None:  # the body's header written differently: the k-th definition of the name
            same = [r for r in body.routines if r.name == n and id(r) not in used and len(r.params) == len(d.params)]
            body_r = same[0] if same else None
        if body_r is not None:
            used.add(id(body_r))
        own[getattr(fn, "subprogram_id", id(fn))] = (d.text, body_r.text if body_r else "")
    declared = {_sig(d) for d in spec.routines}
    # a specification that could not be read cannot tell what is private
    private = [] if spec.problem else [r for r in body.routines if id(r) not in used and _sig(r) not in declared]
    return PkgModel(pk, spec, body, texts, own, private, set(spec.variables) | set(body.variables),
                    set(spec.variables), spec.problem or body.problem)


class Reach:
    """What a package routine reaches: routines of packages, the initialisations of packages, standalone units; and
    the reasons found on the way (data changes, dynamic SQL, catalogs, calls whose effect is unknown)."""

    def __init__(self, scat: Catalog, models: dict, other_schemas: set, views: dict | None = None):
        self.scat = scat
        self.models = models  # package key -> PkgModel
        self.read = {s.lower() for s in scat.schemas}
        self.by_name: dict[str, list] = collections.defaultdict(list)
        for k in models:
            self.by_name[k[1]].append(k)
        self.pkg_names = set(self.by_name)
        self.seen = None if scat.unread is None else {(o.lower(), n.lower()) for o, n in scat.unread.objects}
        refs = scat.unread.refs if scat.unread is not None else {}
        self.used = {(r[0].lower(), r[1].lower()) for rows in refs.values() for r in rows}  # also what the account cannot see
        self.listed = {(o.lower(), n.lower(), t) for o, n, t in refs}  # the units of which the catalog says what they use
        self.at: tuple = ()  # the node that `edges` reads
        self.units = {n: t for n, t in scat.units.items() if n not in self.pkg_names}
        # code outside the application: Oracle-supplied packages, other schemas, synonyms, database links
        self.outside: Resolver = resolver_for(scat, other_schemas, views=views)
        self.unit_change = closure(scat, "oracle", extra=unit_reasons(scat, other_schemas, self.outside))
        self.unit_catalog = catalog_closure(scat, "oracle")
        self.synonyms = synonyms_of(scat)
        self.cache: dict = {}
        self.facts: dict = {}  # node -> (data-change reasons, catalogs, words, variables read, variables set)

    def fact(self, n: tuple) -> tuple:
        if n in self.facts:
            return self.facts[n]
        text = self.node_text(n)
        if n[0] == "unit":
            rs, cs = list(self.unit_change.get(n[1], [])), list(self.unit_catalog.get(n[1], []))
        else:
            rs, cs = direct_reasons(text, "oracle"), catalogs_named(text, "oracle")
            pk = self.models[n[1]].pkg
            ck = ("unnamed", n[1])  # of the package as a whole: read once, not for each of its routines
            if ck not in self.cache:
                self.cache[ck] = self.outside.unnamed(n[1][1], pk.spec + "\n" + pk.body, ("PACKAGE", "PACKAGE BODY"))
            rs += self.cache[ck]
            if n[0] in ("r", "init", "own") and wrapped(pk.body):
                rs.append("the package body of %s is wrapped: what it does is unknown" % pk.name)
            elif n[0] == "r" and pk.body_status and not pk.body.strip():
                rs.append("the package body of %s cannot be read (no access to its source): what it does is "
                          "unknown" % pk.name)
        r_, s_ = self._state(n[1], text) if n[0] in ("own", "r") else (set(), set())
        self.facts[n] = (rs, cs, words(text), r_, s_)
        return self.facts[n]

    def routine_names(self, key: tuple) -> set:
        """The names that are routines of a package: declared in its specification (and in Oracle's catalog) or
        defined in its body; when the body could not be split into routines, also every name its text writes after
        FUNCTION or PROCEDURE. Any other name (a keyword, a type, a variable, the package's own name) is not a call
        of the package, however the body was read."""
        ck = ("names", key)
        if ck not in self.cache:
            m = self.models[key]
            names = {fn.name.lower() for fn in m.pkg.routines} | {r.name for r in m.spec.routines} | \
                {r.name for r in m.body.routines + m.body.forwards}
            if m.body.problem and m.pkg.body.strip():
                t = tokens(m.pkg.body)
                names |= {t[i + 1].v for i in range(len(t) - 1)
                          if t[i].kind == "w" and t[i].v in ("function", "procedure") and t[i + 1].kind in ("w", "q")}
            self.cache[ck] = names
        return self.cache[ck]

    def whole_body(self, key: tuple) -> bool:
        """True when a routine of this package is judged by the whole body: the body could not be split into
        routines (a problem of the specification alone does not make the body unreadable)."""
        return bool(self.models[key].body.problem)

    def package(self, name: str, near: tuple | None) -> tuple | None:
        ks = self.by_name.get(name, [])
        if near and (near[0], name) in self.models:
            return (near[0], name)
        return ks[0] if len(ks) == 1 else None

    def node_text(self, node: tuple) -> str:
        kind_, a = node[0], node[1]
        if kind_ == "own":
            return node[3]
        if kind_ == "r":
            m = self.models[a]
            return "\n".join(m.texts.get(node[2], [])) if not self.whole_body(a) else m.pkg.body
        if kind_ == "init":
            m = self.models[a]
            if self.whole_body(a):  # the initialisation could not be told apart: the whole body is read for it
                return m.pkg.body + "\n" + m.spec.decl_text
            return m.body.init_text + "\n" + m.spec.decl_text
        return self.units.get(a, "")

    def edges(self, node: tuple) -> list:
        """The nodes a node calls or reads, and the reasons (texts) of calls whose effect is outside the reach."""
        if node in self.cache:
            return self.cache[node]
        cur = node[1] if node[0] in ("own", "r", "init") else None
        self.at = node
        out: list = []
        if cur is not None and node[0] != "init":
            out.append(("init", cur))
        sites = call_sites(self.node_text(node))
        found = [x.parts for x in sites]
        done = set()
        out += [x for x in [self.outside.lob(self.node_text(node))] if x]
        for site in sites:
            key = (site.parts, site.next if len(site.parts) == 1 else "", site.link)
            if key in done:
                continue
            done.add(key)
            # a routine's own name in its header and after its END is not a call (of another overload)
            if node[0] == "own" and site.parts == (node[2],) and found.count(site.parts) <= 2 and not site.link:
                continue
            for e in self._resolve(site, cur):
                if e not in out:
                    out.append(e)
        for e in self._unsaid(node):
            if e not in out:
                out.append(e)
        self.cache[node] = out
        return out

    def _unsaid(self, node: tuple) -> list:
        """What the catalog says a package or a view uses and its text does not name (`Unread.unsaid`): of a package,
        which of its routines uses it is not known, so each does."""
        if self.scat.unread is None or node[0] == "unit":
            return []
        if node[1] is None:
            names = self.scat.unread.unsaid(node[2], ("VIEW",), node[3], self.synonyms)
        else:
            ck = ("unsaid", node[1])
            if ck not in self.cache:
                pk = self.models[node[1]].pkg
                self.cache[ck] = self.scat.unread.unsaid(node[1][1], ("PACKAGE", "PACKAGE BODY"), pk.spec + "\n" + pk.body,
                                                         self.synonyms)
            names = self.cache[ck]
        out: list = [("unit", n) for n in names if n in self.units]
        return out + [x for n in names for k in self.by_name.get(n, []) if k != node[1]
                      for x in [("init", k)] + [("r", k, y) for y in sorted(self.routine_names(k))]]

    def _pkg_call(self, key: tuple, rest: tuple) -> list:
        out: list = [("init", key)]
        if rest and rest[0] in self.routine_names(key):
            out.append(("r", key, rest[0]))
        return out

    def _resolve(self, site: Site, cur: tuple | None) -> list:
        """The nodes a name leads to, and the reason of a name that must not be followed (`Resolver.outside`)."""
        out = self._nodes(site, cur)
        why = self.outside.outside(site)
        return out + [why] if why and why not in out else out

    def _nodes(self, site: Site, cur: tuple | None) -> list:
        parts = site.parts
        a = parts[0]
        if site.link:
            return [self.outside.outside(site)]
        if len(parts) == 1:
            if cur is not None and a in self.routine_names(cur):
                return [("r", cur, a)]
            if a in self.units:
                return [("unit", a)]
            if a in self.scat.synonyms:
                return self._synonym(a, site)
        else:
            b = parts[1]
            if a in self.read:
                if (a, b) in self.models:
                    return self._pkg_call((a, b), parts[2:])
                if b in self.scat.synonyms and b not in self.units:
                    return self._synonym(b, Site(parts[1:], site.next))
                return [("unit", b)] if b in self.units else self._no_unit(a, b, len(parts) == 2 and site.next != "(")
            key = self.package(a, cur)
            if key is not None:
                return self._pkg_call(key, parts[1:])
            if a in self.pkg_names:  # a package name found in more than one schema: every one of them
                return [x for k in self.by_name[a] for x in self._pkg_call(k, parts[1:])]
            if a in self.scat.synonyms:
                return self._synonym(a, site)
            if self.units.get(a, "").lstrip()[:4].upper() == "TYPE":  # a static method of an object type: ty.g()
                return [("unit", a)]
        if a in self.outside.sup.public and self.outside.sup.public[a][0].lower() in self.read:
            return self._synonym(a, site)  # a public synonym of the application's own code
        why = self.outside.outside(site)
        return [why] if why else []

    def _no_unit(self, a: str, b: str, column: bool = False) -> list:
        """A name of a schema read that is no unit: nothing for an object that holds no code or whose reason is said
        elsewhere (`Resolver.outside`), else that it is not seen. column: it may be the column of a table, an alias or a
        record named like the schema; it is, where the catalog lists what the unit uses and no such object."""
        if column and (a, b) not in self.used and self.at[0] in ("own", "r", "init"):
            keys = [(*k, "VIEW") for k in self.scat.views if k[1] == self.at[2]] if self.at[1] is None else [
                (*self.at[1], t) for t in ("PACKAGE", "PACKAGE BODY") if t == "PACKAGE" or self.models[self.at[1]].pkg.body]
            if keys and self.listed.issuperset(keys):
                return []
        return [] if self.seen is None or (a, b) in self.seen else [
            "names %s.%s, which this account cannot see: what it does is unknown" % (a.upper(), b.upper())]

    def _synonym(self, a: str, site: Site) -> list:
        town, tname = (self.scat.synonyms.get(a) or self.outside.sup.public[a])[:2]
        tk = (town.lower(), tname.lower())
        if tk in self.models:
            return self._pkg_call(tk, site.parts[1:])
        if tk[0] in self.read and tk[1] in self.units:
            return [("unit", tk[1])]
        if tk[0] in self.read:
            return self._no_unit(*tk)
        why = self.outside.outside(site)
        return [why] if why else []

    def reach(self, start: tuple) -> tuple[list, list]:
        """(nodes reached, in the order found, the start first; reasons of calls outside the reach)."""
        seen, order, extra = {start}, [start], []
        i = 0
        while i < len(order):
            n = order[i]
            i += 1
            if n[0] == "unit":
                continue  # a standalone unit's own reach is read by sources.closure
            for e in self.edges(n):
                if isinstance(e, str):
                    if e not in extra:
                        extra.append(e)
                elif e not in seen:
                    seen.add(e)
                    order.append(e)
        return order, extra

    def label(self, n: tuple) -> str:
        whole = " (read as the whole package body, which could not be split into routines)" \
            if n[0] in ("r", "init") and self.whole_body(n[1]) else ""
        if n[0] == "r":
            return "%s.%s%s" % (self.models[n[1]].pkg.name, n[2].upper(), whole)
        if n[0] == "init":
            return "the initialisation of package %s%s" % (self.models[n[1]].pkg.name, whole)
        return n[1].upper()

    def judge(self, start: tuple) -> dict:
        """For a routine (an 'own' node): reasons it changes data or runs dynamic SQL, catalogs it reads, the package
        variables it reads and sets, and the words of every text reached (for the tables it reads)."""
        order, extra = self.reach(start)
        rs0, cs0, _, _, _ = self.fact(start)
        change, cats = list(rs0), list(cs0)
        reads, sets, ws = set(), set(), set()
        for n in order:
            rs, cs, w, r_, s_ = self.fact(n)
            ws |= w
            if n != start:
                if rs:
                    change.append("%s%s (%s)" % ("" if n[0] == "init" else "calls ", self.label(n),
                                                 shortened("; ".join(sorted(set(rs))), 200)))
                if cs:
                    cats.append("%s%s (%s)" % ("" if n[0] == "init" else "calls ", self.label(n),
                                               "; ".join(sorted(set(cs)))[:200]))
            reads |= r_  # the initialisation sets the initial state: it is not a use of it (no state read there)
            sets |= s_
        change += extra
        return {"change": change, "catalog": cats, "reads": sorted(reads), "sets": sorted(sets), "words": ws}

    def _state(self, key: tuple, text: str) -> tuple[set, set]:
        """Package variables a text of package `key` names: (read or set, set), as PACKAGE.VARIABLE."""
        m = self.models[key]
        named, setv = set(), set()
        for parts in calls_in(text):
            if len(parts) == 1 and parts[0] in m.variables:
                named.add("%s.%s" % (m.pkg.name, parts[0].upper()))
            elif len(parts) >= 2:
                k2 = self.package(parts[0], key)
                if k2 is not None and parts[1] in self.models[k2].spec_variables:
                    named.add("%s.%s" % (self.models[k2].pkg.name, parts[1].upper()))
        for name in assigned(text):
            if "." in name:
                p, v = name.split(".", 1)
                k2 = self.package(p, key)
                if k2 is not None and v in self.models[k2].spec_variables:
                    setv.add("%s.%s" % (self.models[k2].pkg.name, v.upper()))
            elif name in m.variables:
                setv.add("%s.%s" % (m.pkg.name, name.upper()))
        return named, setv


def views_that_run(scat: Catalog) -> dict[str, str]:
    """The views of an Oracle source, and the tables whose columns run code (lower-case name, and the synonyms that
    lead to them), whose reading runs code that must not run, with the reason: a routine they call, read routine by
    routine to any depth and through other views, commits on its own, moves a sequence, runs dynamic SQL, acts outside
    the call, or cannot be read. Kept with the catalog once found."""
    known = getattr(scat, "views_that_run", None)
    if known is not None:
        return known
    texts: dict[str, str] = {}
    for k, v in scat.views.items():
        texts[k[1]] = texts.get(k[1], "") + "\n" + (getattr(v, "text", "") or "")
    tables = scat.unread.tables() if scat.unread is not None else {}  # their columns run code too
    tables = {n: t for n, t in tables.items() if n not in texts}
    texts.update(tables)
    models = {k: model(pk) for k, pk in scat.packages.items()}
    synonyms = synonyms_of(scat)
    bad: dict[str, str] = {}
    while texts:  # again when a view was found that another one may read
        reach = Reach(scat, models, set(), bad)
        found: dict[str, str] = {}
        for n, t in sorted(texts.items()):
            order, extra = reach.reach(("own", None, n, t))
            rs = direct_reasons(t, "oracle") + extra + reach.outside.unnamed(n, t, ("VIEW",))
            for node in order[1:]:
                own = sorted(set(reach.fact(node)[0]))
                rs += ["calls %s (%s)" % (reach.label(node), shortened("; ".join(own), 200))] if own else []
            if rs:
                found[n] = "reads the %s %s, which runs code that must not run: %s" % (
                    "table" if n in tables else "view", n.upper(), shortened("; ".join(rs), 300))
        found.update({s: found[n] for s, n in synonyms.items() if n in found and s not in texts})
        if set(found) == set(bad):
            break
        bad = found
    scat.views_that_run = bad  # type: ignore[attr-defined]
    return bad


class ClockReach:
    """Which routines and views of an Oracle source reach a clock or a random value (`clock`), routine by routine.

    A routine reaches one when its own text names one, or a routine it calls does (followed through `Reach.edges`:
    routines of its package, routines of other packages, standalone functions and procedures, synonyms), or a view its
    text names does. The initialisation of a package (the initialisers of its declarations and its initialisation
    block) counts only for a routine that reads a variable of that package somewhere on its way: which variable the
    initialisation sets from the clock is not told apart. A variable that another routine sets from the clock is not
    followed. A package body that could not be split into routines is read whole for each of its routines (`Reach`):
    a clock anywhere in it then counts, and the note says so."""

    def __init__(self, scat: Catalog, other_schemas: set) -> None:
        self.scat = scat
        self.models = {k: model(pk) for k, pk in scat.packages.items()}
        self.reach = Reach(scat, self.models, {s.lower() for s in other_schemas})
        self.direct: dict = {}
        self.named: dict = {}  # node -> the package variables and the views its text names, read once
        self.vnames: dict[str, list] = collections.defaultdict(list)
        for k in scat.views:
            self.vnames[k[1]].append(k)
        self.view_memo: dict = {}

    def _hit(self, n: tuple) -> bool:
        if n not in self.direct:
            from . import clock
            self.direct[n] = clock.direct(self.reach.node_text(n))
        return self.direct[n]

    def _reads(self, n: tuple) -> set:
        """The package variables a node's text names, as PACKAGE.VARIABLE."""
        if ("reads", n) not in self.named:
            self.named["reads", n] = self._read_of(n)
        return self.named["reads", n]

    def _read_of(self, n: tuple) -> set:
        if n[0] in ("own", "r") and n[1] is not None:
            return set(self.reach.fact(n)[3])
        out = set()
        for parts in calls_in(self.reach.node_text(n)):
            if len(parts) >= 2:
                k2 = self.reach.package(parts[0], None)
                if k2 is not None and parts[1] in self.models[k2].spec_variables:
                    out.add("%s.%s" % (self.models[k2].pkg.name, parts[1].upper()))
        return out

    def _views_named(self, n: tuple) -> list:
        if ("views", n) not in self.named:
            self.named["views", n] = [k for w in words(self.reach.node_text(n)) for k in self.vnames.get(w, ())]
        return self.named["views", n]

    def walk(self, start: tuple, whole_start: bool = False,
             skip: frozenset = frozenset()) -> tuple[list[str], list[str]]:
        """(the routines, initialisations and views on the way from `start` whose own text names a clock or a random
        value, as labels; the packages whose body, read whole because it could not be split into routines, names one
        somewhere: no routine of theirs is named, since which one holds the name is not known). Every node reached is
        read; an initialisation only when a variable of its package is read. The object reaches a clock when either
        list is not empty."""
        seen, order, inits, reads = {start}, [start], [], set()

        def expand(i: int) -> None:
            while i < len(order):
                n = order[i]
                i += 1
                if n[0] != "init":
                    reads.update(self._reads(n))
                for e in self.reach.edges(n):
                    if isinstance(e, str) or e in seen or e in skip:
                        continue
                    seen.add(e)
                    if e[0] == "init":
                        inits.append(e)  # read only when a variable of its package is read (below)
                    else:
                        order.append(e)
        expand(0)
        counted: set = set()
        more = True
        while more:  # an initialisation counts when a variable of its package is read on the way (a fixed point)
            more = False
            for n in list(inits):
                if n not in counted and any(r.startswith(self.models[n[1]].pkg.name + ".") for r in reads):
                    counted.add(n)
                    order.append(n)
                    expand(len(order) - 1)  # and what it calls in turn
                    more = True
        labels: list[str] = []
        wholes: list[str] = []
        for n in order:
            views = [k for k in self._views_named(n) if self.view(k)]
            if not self._hit(n) and not views:
                continue
            if self._hit(n):
                whole = (n == start and whole_start) or (n[0] in ("r", "init") and self.reach.whole_body(n[1]))
                if whole:
                    name = self.models[n[1]].pkg.name
                    if name not in wholes:
                        wholes.append(name)
                else:
                    label = "its own text" if n == start else self.reach.label(n)
                    if label not in labels:
                        labels.append(label)
            for k in views:
                label = "the view %s" % k[1].upper()
                if label not in labels:
                    labels.append(label)
        return labels, wholes

    def view(self, key: tuple) -> bool:
        """A view of the source reaches a clock: its text, a routine it calls or a view it names does."""
        if key not in self.view_memo:
            self.view_memo[key] = False  # a view that names itself through others: no clock by that loop
            self.view_memo[key] = any(self.walk(("own", None, "", self.scat.views[key].text or "")))
        return self.view_memo[key]

    def text(self, text: str, name: str = "") -> tuple[list[str], list[str]]:
        """A standalone function's text: as `walk`. Give it without the defaults of its parameters
        (`plsql.without_defaults`): every parameter is passed. Its own name (in its header) is not a call of the
        unit of that name, whose text is its own with the defaults."""
        return self.walk(("own", None, "", text or ""), skip=frozenset({("unit", name.lower())}) if name else
                         frozenset())


def clock_reach(scat: Catalog, other_schemas: set) -> ClockReach:
    """The ClockReach of a source catalog, made once per catalog."""
    cr = getattr(scat, "_clock_reach", None)
    if cr is None:
        cr = ClockReach(scat, other_schemas)
        setattr(scat, "_clock_reach", cr)
    return cr


def clock_note(labels: list[str], wholes: list[str]) -> str:
    """The note of an object variable by nature: the routines, initialisations or views whose own text names a clock
    or a random value (at most 3 named), and the packages whose body, read whole, names one somewhere (no routine of
    them named). '' when there is neither."""
    from . import clock
    if not labels and not wholes:
        return ""
    parts = []
    if labels:
        parts.append("named in " + ", ".join(labels[:3]) + (
            " and %d more" % (len(labels) - 3) if len(labels) > 3 else ""))
    for p in wholes:
        parts.append("the name occurs somewhere in the body of package %s, which could not be read routine by "
                     "routine" % p)
    return clock.NOTE + "; " + "; ".join(parts)


def _base(t: str) -> str:
    return (t or "").split(" (")[0].strip().upper()


BOOLEAN_NOT_CHECKED = "whether SQL on the source can pass BOOLEAN was not checked"


def _sql_type(t: str, sql_types: set | frozenset) -> str:
    """The name of the schema-level SQL type (CREATE TYPE, listed in Oracle's type catalog) a parameter or result
    type names ('TABLE (NUM_LIST_T)'), or '' for a type declared in a package ('TABLE (PKG.NUM_TAB)') or another."""
    m = re_type.match(t or "")
    if not m:
        return ""
    name = m.group(2).strip().upper()
    # Oracle's catalog names a type declared in a package PACKAGE.TYPE, a schema-level type by its name alone; the
    # names of the type catalog confirm it when they were read
    return name if "." not in name and (not sql_types or name in sql_types) else ""


def property_reason(fn: Function, pipelined: bool, boolean_note: str | None = BOOLEAN_NOT_CHECKED,
                    sql_types: set | frozenset = frozenset()) -> str:
    """Reasons 1 to 4 of the module text, or ''. boolean_note: None when SQL on the source passes BOOLEAN (Oracle 23ai
    and later), else why not; BOOLEAN parameters and results are then a PL/SQL-only type. sql_types: the names (upper
    case) of the schema-level SQL types of the source (Oracle's ALL_TYPES): a collection or object of such a type is
    a SQL type, not a PL/SQL-only one, and is left out as not one value."""
    if fn.kind == "procedure":
        return REASON_PROCEDURE
    if pipelined:
        return "a pipelined table function (it returns rows, not one value)"
    outs = [p.name for p in fn.params if p.mode not in ("IN",)]
    if outs:
        return "an OUT or IN OUT parameter (%s)" % ", ".join(outs)
    for where, t in [("parameter %s" % p.name, p.type) for p in fn.params] + [("the result", fn.returns)]:
        b = _base(t)
        if b in ("BOOLEAN", "PL/SQL BOOLEAN"):
            if boolean_note is None:
                continue  # SQL passes BOOLEAN on this server: compared like any other type
            return "a PL/SQL-only type on this server: BOOLEAN (%s); %s" % (where, boolean_note)
        sql_name = _sql_type(t, sql_types)
        if sql_name and b in SQL_COLLECTION:
            return "a %s, not one value: %s is a SQL %s type created with CREATE TYPE (%s, %s)" % (
                SQL_COLLECTION[b], sql_name, SQL_COLLECTION[b], where, t)
        if b in PLSQL_ONLY:
            declared = " declared in a package" if "." in (re_type.match(t).group(2) if re_type.match(t) else "") \
                else ""
            return "a PL/SQL-only type: %s%s (%s, %s)" % (PLSQL_ONLY[b], declared, where, t)
    for where, t in [("parameter %s" % p.name, p.type) for p in fn.params] + [("the result", fn.returns)]:
        sql_name = _sql_type(t, sql_types)
        if sql_name and _base(t) == "OBJECT":
            return "an object, not one value: %s is a SQL object type created with CREATE TYPE (%s, %s)" % (
                sql_name, where, t)
        if _base(t) not in ORA_SCALAR or kind(_base(t), "oracle") == "other":
            return "a type the comparison does not pass as one value: %s (%s)" % (t or "none", where)
    return ""


def _validity(pk: Package, unread: Any = None) -> str:
    if pk.spec_status != "VALID":
        return "not valid on the source (the package specification does not compile there)"
    if not pk.body_status:
        return "the package has no body on the source" + (
            "" if unread is None or pk.schema in unread.whole else " that this account can see")
    if pk.body_status != "VALID":
        return "not valid on the source (the package body does not compile there)"
    return ""


@dataclass
class Selection:
    eligible: list = field(default_factory=list)  # [FnPair]
    left_out: list = field(default_factory=list)  # [{"kind", "name", "reason", "package", "target"?, ...}]
    rows: list = field(default_factory=list)  # one per public routine and private routine, for the report
    packages: dict = field(default_factory=dict)  # package -> {"convention", "found", "how"}
    claimed: set = field(default_factory=set)  # target identities paired
    unmatched: list = field(default_factory=list)  # [(name, [forms])] public routines without a counterpart
    entries_seen: bool = False
    # phase 3: every public routine paired with a target, with the reason it is left out here ('' when compared
    # here), for `effects.select`; and the reading of the package texts (`Reach`)
    paired: list = field(default_factory=list)
    reach: Any = None


def _ident(f: Function) -> tuple:
    return (f.schema.lower(), f.name.lower(), f.overload)


def _ssig(fn: Function) -> list[str]:
    ps = [p for p in fn.params if fn.kind == "procedure" or p.mode in ("IN", "IN/OUT")]
    return [kind(_base(p.type), "oracle") for p in ps]


def _tsig(fn: Function, engine: str) -> list[str]:
    return [kind(p.type, engine) for p in fn.params]


def _call_doubt(f: Function, same: list, sig: Any) -> bool:
    """True when a call of f with all its parameters could also match another routine of the same name that has
    more parameters, the extra ones with defaults, and parameters of the same kinds in front."""
    n = len(sig(f))
    for g in same:
        if g is f:
            continue
        gs = sig(g)
        required = len([p for p in g.params if not p.has_default])
        if len(gs) > n and required <= n and gs[:n] == sig(f):
            return True
    return False


def select(src_engine: str, tgt_engine: str, scat: Catalog, tcat: Catalog, main_schemas: list, pkg_schemas: list,
           claimed_groups: set, naming: str, mapping: Mapping | None, other_schemas: set,
           schema_map: dict | None = None, boolean_note: str | None = BOOLEAN_NOT_CHECKED,
           effects: bool = False) -> Selection:
    """Every public routine of every package of the source: compared (an FnPair) or left out with one reason.
    effects (phase 3, with the door open): a procedure may pair with a target procedure or with a function that has
    OUT parameters (or returns one value), counting every parameter of both."""
    sel = Selection()
    if src_engine != "oracle" or not scat.packages:
        return sel
    schema_map = schema_map or {}
    cr = clock_reach(scat, other_schemas)  # the models and the reach, shared with the reading of the clock
    models, reach = cr.models, cr.reach
    own_constants, qualified_constants = package_constants(scat.packages)  # read as literals (functions.literal_text)
    sel.reach = reach
    by_schema = len(scat.schemas) > 1 and len(main_schemas) > 1
    main = [s.lower() for s in main_schemas]
    pkg_set = {s.lower() for s in pkg_schemas}
    tindex: dict[tuple, list[Function]] = collections.defaultdict(list)
    for f in tcat.functions:
        if f.kind in ("function", "procedure") and f.key not in claimed_groups:
            tindex[f.key].append(f)
    # here a unit holds the routines of one name in every schema; what is not read is told schema by schema
    tcl, tcc = closure(tcat.units, tgt_engine), catalog_closure(tcat.units, tgt_engine)
    t_units = Units(tcat, tgt_engine)
    t_keyed = closure(t_units, tgt_engine, target_reasons(tcat, tgt_engine))

    def candidates(conv: str, pk: Package, rname: str) -> list[Function] | str:
        sch, nm = convention_name(conv, pk.name, rname)
        if sch is not None:
            return list(tindex.get((sch, nm), [])) if sch in pkg_set else []
        schemas = main
        if by_schema:
            schemas = [x for x in main if x == schema_map.get(pk.schema.lower(), pk.schema.lower())]
        found = [s for s in schemas if tindex.get((s, nm))]
        if len(found) > 1:
            return "found in more than one target schema (%s)" % ", ".join("%s.%s" % (s, nm) for s in found)
        return list(tindex[(found[0], nm)]) if found else []

    # the mapping file's [package_functions]: (package key, routine name) -> target functions
    explicit: dict[tuple, list[Function]] = {}
    if mapping is not None:
        all_keys = list(tindex)
        claimed_names = {k for k in claimed_groups}
        for e in mapping.section("package_functions"):
            sp, tp = split_name(e.source), split_name(e.target)
            pks = [k for k in models if k[1] == sp[-2] and (len(sp) == 2 or k[0] == sp[0])]
            names = {fn.name.lower() for k in pks for fn in models[k].pkg.routines}
            why = []
            if not pks:
                why.append("source: matches nothing (no package %s among the packages read)" % ".".join(sp[:-1]))
            elif len(pks) > 1:
                why.append("source: the package %s is in more than one schema: write OWNER.PACKAGE.FUNCTION" % sp[-2])
            elif sp[-1] not in names:
                why.append("source: matches nothing (%s declares no %s)" % (sp[-2], sp[-1]))
            hits = [k for k in all_keys if k[1] == tp[-1] and (len(tp) == 1 or k[0] == tp[0])]
            if not hits:
                taken = [k for k in claimed_names if k[1] == tp[-1] and (len(tp) == 1 or k[0] == tp[0])]
                why.append("target: matches nothing%s" % (
                    " (paired with a standalone function of the same name)" if taken else
                    " (%s is not among the functions read)" % ".".join(tp)))
            elif len(hits) > 1:
                why.append("target: matches more than one function (%s): write schema.name" % ", ".join(
                    "%s.%s" % h for h in sorted(hits)))
            if why:
                e.status = "; ".join(why)
                continue
            explicit[(pks[0], sp[-1])] = list(tindex[hits[0]])
            e.status = "applied"
    want = [naming] if naming != "auto" else list(CONVENTIONS)
    pairs: list[tuple] = []  # (pk key, fn, target fn or None, how, doubt reason)
    for key in sorted(models):
        m = models[key]
        pk = m.pkg
        names = sorted({fn.name.lower() for fn in pk.routines})
        found = {}
        for conv in want:
            found[conv] = sum(1 for n in names if (key, n) not in explicit and candidates(conv, pk, n))
        best = max(found.values()) if found else 0
        top = [c for c, v in found.items() if v == best and best > 0]
        conv_doubt = ""
        if naming != "auto":
            conv, how_conv = naming, "naming convention %s (given with --package-naming)" % CONVENTIONS[naming]
        elif len(top) == 1:
            conv, how_conv = top[0], "naming convention %s (detected from the target)" % CONVENTIONS[top[0]]
        else:
            conv, how_conv = None, ""
            if len(top) > 1:
                conv_doubt = "counterparts found under more than one naming convention (%s); choose one with " \
                             "--package-naming" % ", ".join("%s: %d" % (CONVENTIONS[c], found[c]) for c in top)
        sel.packages[(pk.schema + "." if by_schema else "") + pk.name] = {"schema": pk.schema, "convention": conv, "found_under": found,
                                 "how": how_conv or conv_doubt or "no counterpart found under any convention",
                                 "parsed": not m.problem, "parse_problem": m.problem,
                                 "specification_problem": m.spec.problem, "body_problem": m.body.problem}
        for n in names:
            S = [fn for fn in pk.routines if fn.name.lower() == n]
            if (key, n) in explicit:
                T, how = explicit[(key, n)], "mapping file"
            elif conv_doubt:
                for fn in S:
                    pairs.append((key, fn, None, "", conv_doubt))
                continue
            elif conv is None:
                T, how = [], ""
            else:
                T, how = candidates(conv, pk, n), how_conv
            if isinstance(T, str):
                for fn in S:
                    pairs.append((key, fn, None, "", "%s: the counterpart %s" % (REASON_DOUBT, T)))
                continue
            for fn, t, why in _pair_overloads(S, T, tgt_engine, effects):
                pairs.append((key, fn, t, how if t is not None else "", why))
    # a target function claimed twice is given to neither
    claims = collections.Counter(_ident(t) for _, _, t, _, _ in pairs if t is not None)
    for i, (key, fn, t, how, why) in enumerate(pairs):
        if t is not None and claims[_ident(t)] > 1:
            pairs[i] = (key, fn, None, "", "%s: the target %s would pair with more than one source routine" % (
                REASON_DOUBT, t.qualified))
    tables_by_name: dict[str, list] = collections.defaultdict(list)
    for k in scat.tables:
        tables_by_name[k[1]].append(k)
    names_used: collections.Counter = collections.Counter()
    displays = []
    for key, fn, t, how, why in pairs:
        d = _display(models[key].pkg, fn, by_schema)
        names_used[d] += 1
        displays.append(d)
    for (key, fn, t, how, why), d in zip(pairs, displays):
        m = models[key]
        pk = m.pkg
        if names_used[d] > 1:
            d = "%s#%s" % (d, fn.overload or getattr(fn, "subprogram_id", ""))
        sid = getattr(fn, "subprogram_id", id(fn))
        spec_line, body_text = m.own.get(sid, ("", ""))
        fn.source = _compose(pk, spec_line, body_text)
        row = {"name": d, "package": pk.name, "routine": fn.name, "kind": fn.kind, "source": fn.qualified,
               "target": t.qualified if t is not None else None, "paired_by": how or None,
               "source_parameters": [p.type for p in fn.params]}
        if t is not None:
            row["target_parameters"] = [p.type for p in t.params]
        reason = property_reason(fn, sid in pk.pipelined, boolean_note, getattr(scat, "sql_types", frozenset())) \
            or _validity(pk, scat.unread)
        if effects and reason == REASON_PROCEDURE:
            # the door is open: a procedure is compared unless its package is invalid or it has no counterpart
            reason = _validity(pk, scat.unread) or ((why or REASON_NO_COUNTERPART) if t is None else why) \
                or REASON_PROCEDURE
        if t is None and (not why or why.startswith("no counterpart")):
            sel.unmatched.append((d, [".".join(x for x in convention_name(c, pk.name, fn.name) if x)
                                      for c in CONVENTIONS]))
        if not reason and t is None:
            reason = why or REASON_NO_COUNTERPART
        elif not reason and t is not None and why:
            reason = why
        if t is not None:
            sel.claimed.add(_ident(t))
        if not reason and t is not None:
            sv = _single_value(t, tgt_engine)
            if sv:
                reason = "does not return a single value: target " + sv
        judged: dict = {}
        if not reason:
            if not body_text and not m.problem:
                reason = "its text was not found in the package body (no definition there matches its " \
                         "declaration)"
            else:
                judged = reach.judge(("own", key, fn.name.lower(), body_text or pk.body))
                tr, tc = tcl.get(t.name.lower(), []), tcc.get(t.name.lower(), [])
                tr = tr or t_keyed.get(t_units.key(t), [])
                rs, cs = judged["change"], judged["catalog"]
                if rs or tr:
                    reason = change_reason(rs, tr)
                    if not body_text and rs:
                        reason += " (its own text could not be told apart: the package body could not be split " \
                                  "into routines (%s), so the whole body was read)" % (m.body.problem or m.problem)
                elif cs or tc:
                    parts = (["source: " + ", ".join(cs)] if cs else []) + (["target: " + ", ".join(tc)] if tc
                                                                            else [])
                    reason = "not comparable: reads the engine's own catalog, which the two engines do not hold " \
                             "alike: " + "; ".join(parts)
        state = (["reads " + x for x in judged.get("reads", []) if x not in judged.get("sets", [])] +
                 ["sets " + x for x in judged.get("sets", [])])
        if t is not None and reason:
            fn.unit_text = pk.body  # type: ignore[attr-defined]
            fn.constants_own = own_constants.get(key, {})  # type: ignore[attr-defined]
            fn.constants_qualified = qualified_constants  # type: ignore[attr-defined]
            sel.paired.append({"name": d, "fn": fn, "target": t, "package": pk.name, "how": how, "key": key,
                               "body": body_text or pk.body, "pipelined": sid in pk.pipelined, "state": state,
                               "reason": reason,
                               # the routine-by-routine reading of the clock (`ClockReach`), for phase 3's routines
                               "clock_note": clock_note(*cr.walk(("own", key, fn.name.lower(), without_defaults(
                                   body_text) if body_text else pk.body), whole_start=not body_text))})
        if state:
            row["package_state"] = state
        if reason:
            row["left_out"] = reason
            rec = {"kind": "procedure" if fn.kind == "procedure" else "function", "name": d, "reason": reason,
                   "package": pk.name, "source": fn.qualified}
            if t is not None:
                rec["target"], rec["paired_by"] = t.qualified, how
            sel.left_out.append(rec)
        else:
            fp = FnPair(d, fn, t)
            fp.package, fp.paired_by = pk.name, how
            # a clock or a random value reached from this routine's own text, routine by routine (`ClockReach`)
            # its own header without the defaults of its parameters: the verifier passes every parameter
            fp.clock_note = clock_note(*cr.walk(("own", key, fn.name.lower(), without_defaults(body_text) if body_text
                                                 else pk.body), whole_start=not body_text))
            fn.unit_text = pk.body  # type: ignore[attr-defined]  # the lines Oracle's error stack counts
            fn.constants_own = own_constants.get(key, {})  # type: ignore[attr-defined]
            fn.constants_qualified = qualified_constants  # type: ignore[attr-defined]
            same = [f for f in pk.routines if f.name.lower() == fn.name.lower()]
            if len(same) > 1:
                fp.notes.append("overloads: %d public routines named %s.%s; paired by the number and kinds of "
                                "parameters" % (len(same), pk.name, fn.name))
            if any(p.has_default for p in fn.params):
                fp.notes.append("parameters with defaults (%s) are always passed" % ", ".join(
                    p.name for p in fn.params if p.has_default))
            if state:
                fp.state = state
                fp.reset_source_state = True
                fp.notes.append("depends on package state: %s; on the source every call started from the "
                                "packages' initial state (DBMS_SESSION.RESET_PACKAGE before it)" % "; ".join(state))
            fp.src_tables = {k for w in judged.get("words", set()) for k in tables_by_name.get(w, [])}
            sel.eligible.append(fp)
        sel.rows.append(row)
    # a package whose specification does not compile: Oracle's catalog lists none of its routines, so the routines its
    # text declares are listed (or the package itself, when its text declares none that can be read)
    for key in sorted(models):
        m = models[key]
        pk = m.pkg
        if pk.spec_status == "VALID" or pk.routines:
            continue
        why = "not valid on the source (the package specification does not compile there)"
        if m.spec.problem:
            why += "; its text: %s" % m.spec.problem
        base = "%s.%s" % ((pk.schema.lower() + "." if by_schema else "") + pk.name.lower(), "%s")
        decl = [r for r in m.spec.routines if r.name]
        counts = collections.Counter(r.name for r in decl)
        for r in decl:
            d = base % r.name + ("(%s)" % ", ".join(r.params) if counts[r.name] > 1 else "")
            reason = why + ("; read from the text of the specification, as Oracle's catalog lists no routine of it")
            rec = {"kind": r.kind, "name": d, "reason": reason, "package": pk.name,
                   "source": "%s.%s.%s" % (pk.schema, pk.name, r.name.upper())}
            sel.left_out.append(rec)
            sel.rows.append({"name": d, "package": pk.name, "routine": r.name.upper(), "kind": r.kind,
                             "source": rec["source"], "target": None, "paired_by": None, "left_out": reason,
                             "from_text": True})
        if not decl:
            reason = why + ("; no routine could be read from its text" if m.spec.problem or not m.spec.complete
                            else "; its text declares no routine")
            d = base % "*"
            sel.left_out.append({"kind": "package", "name": d, "reason": reason, "package": pk.name,
                                 "source": "%s.%s" % (pk.schema, pk.name)})
            sel.rows.append({"name": d, "package": pk.name, "routine": "*", "kind": "package",
                             "source": "%s.%s" % (pk.schema, pk.name), "target": None, "paired_by": None,
                             "left_out": reason, "from_text": True})
    for key in sorted(models):
        m = models[key]
        for r in m.private:
            d = "%s.%s" % ((m.pkg.schema.lower() + "." if by_schema else "") + m.pkg.name.lower(), r.name)
            rec = {"kind": r.kind, "name": d, "reason": REASON_PRIVATE, "package": m.pkg.name,
                   "source": "%s.%s.%s" % (m.pkg.schema, m.pkg.name, r.name.upper())}
            sel.left_out.append(rec)
            sel.rows.append({"name": d, "package": m.pkg.name, "routine": r.name.upper(), "kind": r.kind,
                             "source": rec["source"], "target": None, "paired_by": None, "left_out": REASON_PRIVATE,
                             "private": True})
    return sel


def _pair_procedure(s: Function, S: list[Function], T: list[Function], tgt_engine: str) -> tuple:
    """A package procedure and its counterpart (phase 3): the one target routine with as many parameters, all modes
    counted (or, for a target function returning one value, one parameter fewer: the result stands for the
    procedure's one OUT parameter); among several, the one whose parameter kinds agree; never a guess."""
    from .effects import all_params, port_shapes
    n = len(s.params)
    sig = [kind(_base(p.type), "oracle") for p in s.params]
    procs = [x for x in S if x.kind == "procedure" and len(x.params) == n]
    cands = [t for t in T if len(_tsig_all(t, tgt_engine)) == n]
    if not cands:
        cands = [t for t in T if t.kind == "function" and t.returns not in ("void", "record") and
                 len(_tsig_all(t, tgt_engine)) == n - 1 and sum(p.mode == "OUT" for p in s.params) == 1]
        # a REF CURSOR as the rows a set-returning function returns, OUT parameters as the columns of its row
        # (`effects.port_shapes`); a target that fits two ways, or two targets that fit, are a doubt
        sp = all_params(s, "oracle")
        shaped = [t for t in T if port_shapes(sp, "", t, tgt_engine)]
        if any(len(port_shapes(sp, "", t, tgt_engine)) > 1 for t in shaped):
            return s, None, "%s: the target can be read two ways (a cursor's rows, or OUT parameters as columns)" % (
                REASON_DOUBT)
        cands = [t for t in cands if t not in shaped] + shaped
        if len(cands) > 1:
            return s, None, "%s: %d target routines of this name fit its %d parameters in different ways" % (
                REASON_DOUBT, len(cands), n)
    if len(cands) > 1 or len(procs) > 1:
        exact = [t for t in cands if _tsig_all(t, tgt_engine) == sig]
        twins = [x for x in procs if [kind(_base(p.type), "oracle") for p in x.params] == sig]
        if len(exact) == 1 and len(twins) == 1:
            return s, exact[0], ""
        return s, None, "%s: %d source and %d target routines of this name with %d parameters" % (
            REASON_DOUBT, len(procs), len(cands), n)
    if not cands:
        return s, None, "no counterpart on the target with %d parameters (nor one that returns its cursor's rows or " \
                        "its OUT parameters as a row)" % n
    return s, cands[0], ""


def _display(pk: Package, fn: Function, by_schema: bool) -> str:
    base = "%s.%s" % (pk.name.lower(), fn.name.lower())
    if by_schema:
        base = "%s.%s" % (pk.schema.lower(), base)
    if sum(1 for f in pk.routines if f.name.lower() == fn.name.lower()) > 1:
        base += "(%s)" % ", ".join(_base(p.type).lower() for p in fn.params)
    return base


def _compose(pk: Package, spec_line: str, body_text: str) -> str:
    """The text of one package routine as the reports and the model mode use it: its declaration in the
    specification and its own text in the package body."""
    return "-- package %s.%s, specification:\n%s\n\n-- package body %s.%s:\n%s\n" % (
        pk.schema, pk.name, spec_line.strip(), pk.schema, pk.name, body_text.strip())


def _tsig_all(fn: Function, engine: str) -> list[str]:
    """The kinds of every parameter of a target routine, OUT ones too (phase 3)."""
    ps = [p for p in getattr(fn, "all_params", None) or fn.params if p.mode != "TABLE"]
    return [kind(p.type, engine) for p in ps]


def _pair_overloads(S: list[Function], T: list[Function], tgt_engine: str, effects: bool = False) -> list[tuple]:
    """[(source routine, target function or None, why not paired or '')]: by the number of parameters, then by
    their kinds; only a certain pairing is made. effects: a source procedure is paired over every parameter with a
    target procedure or function (see `select`)."""
    out = []
    if not T:
        return [(s, None, "") for s in S]
    for s in S:
        if effects and s.kind == "procedure":
            out.append(_pair_procedure(s, S, T, tgt_engine))
            continue
        Tk = [t for t in T if (t.kind == "procedure" or t.returns == "void") == (s.kind == "procedure")]
        n = len(_ssig(s))
        Sn = [x for x in S if len(_ssig(x)) == n and x.kind == s.kind]
        Tn = [t for t in Tk if len(t.params) == n]
        t_pick = None
        if len(Sn) == 1 and len(Tn) == 1:
            t_pick = Tn[0]
        else:
            matches = [t for t in Tn if _tsig(t, tgt_engine) == _ssig(s)]
            twins = [x for x in Sn if _ssig(x) == _ssig(s)]
            if len(matches) == 1 and len(twins) == 1 and \
                    len([x for x in Sn if _ssig(x) == _tsig(matches[0], tgt_engine)]) == 1:
                t_pick = matches[0]
        if t_pick is None:
            if Tn:
                out.append((s, None, "%s: %d source and %d target routines of this name with %d parameters" % (
                    REASON_DOUBT, len(Sn), len(Tn), n)))
            else:
                counts = sorted({len(t.params) for t in Tk})
                out.append((s, None, "no counterpart on the target with %d parameters (the target's %s take %s)" % (
                    n, T[0].name, counts) if Tk else ""))
            continue
        if _call_doubt(s, S, _ssig):
            out.append((s, None, "an overload that cannot be called without doubt: another overload of %s takes "
                                 "the same arguments through parameters with defaults (on the source)" % s.name))
            continue
        if _call_doubt(t_pick, Tk, lambda f: _tsig(f, tgt_engine)):
            out.append((s, None, "an overload that cannot be called without doubt: another function %s takes the "
                                 "same arguments through parameters with defaults (on the target)" % t_pick.name))
            continue
        out.append((s, t_pick, ""))
    return out
