"""One run over an estate: connect, read both catalogs, make sure the rows are the same, compare every view and
function present on both sides, name causes, and return the run record that the reports are written from."""
from __future__ import annotations

import collections
import datetime as dt
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from . import (__version__, causes, clock, functions, lengths, naming, packages, pg_builtins, rows, scales, timeouts,
               tolerance, views)
from .endpoint import Endpoint
from .engines import Catalog, Engine, connect
from .engines.base import log
from .match import Pairing, pair
from .plsql import without_defaults
from .sources import words
from .verdicts import AGREES, CANNOT, DIFFERS, NO_ERROR_ONE_SIDE, SAME, UNDECIDED, UNDEFINED


@dataclass
class Settings:
    objects: tuple = ("views", "functions")
    copy_rows: bool = False
    only: list = field(default_factory=list)  # regular expressions on object names (match keys)
    exclude: list = field(default_factory=list)
    call_timeout_s: int = 30
    statement_timeout_s: int = 120
    plan_only: bool = False
    model: Any = None  # model_mode.ModelSettings when the model mode is on; None (the default) leaves it off
    mapping: Any = None  # naming.Mapping when a mapping file is given
    package_naming: str = "auto"  # auto (detected per package) or one of naming.CONVENTIONS
    time_zone: str = "UTC"  # the session time zone set on both sides (endpoint.check_time_zone)
    acceptance: Any = None  # acceptance.Acceptance (--accept): accepted differences and the tolerance rules
    previous: Any = None  # history.Previous (--previous, or the report given to --recheck): the last run's report
    recheck: Any = None  # history.Previous (--recheck): only the objects not in agreement in it are run
    exit_on_new: bool = False  # --exit-on-new: the exit code counts only differences new or changed since previous
    # the gate (`copies`): the user's statement that each side is a copy (COPY_MEANS); without both, catalogs only
    source_is_a_copy: bool = False
    target_is_a_copy: bool = False
    command: str = ""  # the command line of a run without both statements, with both added (cli.go_on_command)
    # phase 3, the door: True only with --compare-effects and both statements (cli checks that they are given).
    # Without it no routine whose text is seen to change data is called, on either side, as before this phase.
    effects: bool = False
    effects_max_rows: int = 100_000  # --effects-max-rows: tables larger than this are not read (their writers left out)

    @property
    def copies(self) -> bool:
        """THE GATE: whether anything but the catalogs may be read. What code does is told from its text, and that can
        miss; so no view is read, no function called and no row of a table read or copied before the user has stated
        that both databases are copies. `_run` asks once, before its first statement that is not a catalog read.
        --plan-only reads the tables' rows without it, and copies none."""
        return self.source_is_a_copy and self.target_is_a_copy

    @property
    def smap(self) -> dict:
        """The schema names the mapping file gives."""
        return self.mapping.schemas if self.mapping is not None else {}

    @property
    def rules(self) -> tolerance.Rules | None:
        return self.acceptance.rules if self.acceptance is not None and self.acceptance.rules.active else None


# what --source-is-a-copy and --target-is-a-copy state (the options' help, the messages, the README)
COPY_MEANS = "a server that may be changed or lost, cut off from mail, database links, jobs and other systems, " \
    "never production"


class CannotRun(Exception):
    """The run could not be made (exit code 2)."""


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _selected(name: str, s: Settings) -> bool:
    if s.only and not any(re.search(p, name, re.I) for p in s.only):
        return False
    return not any(re.search(p, name, re.I) for p in s.exclude)


def _chosen(kind: str, name: str, s: Settings, res: dict) -> bool:
    """Whether an object paired on both sides is run: --only and --exclude, then --recheck (only the objects not in
    agreement in the report given). An object not run is listed in res["not_selected"] with why."""
    why = ""
    if not _selected(name, s):
        why = "--only or --exclude"
    elif s.recheck is not None and not s.recheck.to_recheck(kind, name):
        why = "--recheck: %s in the report rechecked" % s.recheck.why_not(kind, name)
    if why and not any(x["kind"] == kind and x["name"] == name for x in res.get("not_selected", [])):
        res.setdefault("not_selected", []).append({"kind": kind, "name": name, "why": why})
    return not why


def _func_tables(cat: Catalog, engine: str = "") -> dict:
    """Tables a function reads, by the words of its source (for engines whose catalog does not record it)."""
    by_name = collections.defaultdict(set)
    for k in cat.tables:
        by_name[k[1]].add(k)
    out = {}
    for f in cat.functions:
        ws = words(f.source, engine)
        out[f.key] = {k for w in ws for k in by_name.get(w, ())}
    return out


def run(src_ep: Endpoint, tgt_ep: Endpoint, s: Settings) -> dict[str, Any]:
    t_start = time.time()
    res: dict[str, Any] = {"tool": {"name": "sqlverify", "version": __version__}, "started": _now(),
                           "settings": {"objects": list(s.objects), "copy_rows": s.copy_rows, "only": s.only,
                                        "exclude": s.exclude, "call_timeout_s": s.call_timeout_s,
                                        "statement_timeout_s": s.statement_timeout_s,
                                        "time_zone": s.time_zone},
                           "objects": [], "left_out": [], "could_not": []}
    if s.model is not None:
        res["settings"]["model_mode"] = s.model.describe()
    if s.mapping is not None:
        res["settings"]["mapping"] = s.mapping.path
    if s.package_naming != "auto":
        res["settings"]["package_naming"] = s.package_naming
    if s.acceptance is not None:
        res["settings"]["acceptance"] = s.acceptance.describe()
    res["rules_in_force"] = s.rules.describe() if s.rules is not None else []
    if s.recheck is not None:
        res["settings"]["recheck"] = s.recheck.describe()
    if s.previous is not None:
        res["settings"]["previous"] = s.previous.describe()
    if s.exit_on_new:
        res["settings"]["exit_on_new"] = True
    if s.effects and not s.copies:
        raise CannotRun("comparing by effects needs both databases to be copies; nothing was run")
    if s.copies:
        res["settings"]["copies"] = {"source_is_a_copy": True, "target_is_a_copy": True}
    if s.effects:
        res["settings"]["compare_effects"] = {"source_is_a_copy": True, "max_rows": s.effects_max_rows}
    src_ep.time_zone = tgt_ep.time_zone = s.time_zone
    if src_ep.engine == "postgres" and tgt_ep.engine == "postgres":
        # upgrade mode: the source's reads at connecting run in a transaction declared READ ONLY and rolled back; so
        # do the target's without the door (`_run`: the target's session is then read only as the source's is)
        src_ep.read_only_source = True
        tgt_ep.read_only_target = not s.effects
    try:
        src = connect(src_ep)
    except Exception as e:
        raise CannotRun("cannot connect to the source: %s" % e) from e
    try:
        tgt = connect(tgt_ep)
    except Exception as e:
        src.close()
        raise CannotRun("cannot connect to the target: %s" % e) from e
    try:
        _run(src, tgt, src_ep, tgt_ep, s, res)
    finally:
        src.close()
        tgt.close()
    res["finished"] = _now()
    res["seconds"] = round(time.time() - t_start, 1)
    catalogs = res.pop("_catalogs", None)
    if not res.get("plan_only"):
        from . import fingerprint, signoff
        if catalogs is not None:
            fingerprint.sign(res["objects"], *catalogs)
        signoff.finish(res, s)
    return res


REFUSED = "writes data: the %s refused a write in the call's read-only transaction (%s)"


def _refused(src: Engine, tgt: Engine | None = None) -> str:
    """The reason of being left out when the PostgreSQL source, or in upgrade mode without the door the PostgreSQL
    target, refused a write in a read-only transaction since the last time this was asked (`PostgresEngine.
    refusals`, SQLSTATE 25006), else ''; the side named is the first that refused (the source when both did). The
    refusal is never retried without READ ONLY: the object is listed as left out, "writes data", is not a
    difference, and no further call of it is made on either side (`functions.refused`)."""
    why = ""
    for side, eng in (("source", src), ("target", tgt)):
        got = getattr(eng, "refusals", None) if eng is not None else None
        if got:
            why = why or REFUSED % (side, got[0][:200])
            del got[:]
    return why


def rows_held_identically(states: dict, tp: Pairing, scat: Catalog) -> int:
    """The rows of the tables held identically, each row once: a table whose rows a parent held identically holds too
    (a partition, a table that INHERITS: `PostgresEngine.catalog`'s `parents`, followed to the top) is not counted
    again (its rows are in its parent's count)."""
    parents = getattr(scat, "parents", None) or {}
    same = {m for m, x in states.items() if x.status == rows.IDENTICAL}
    total = 0
    for m in same:
        k = tp.pairs.get(m, (None, None))[0]
        seen: set = set()
        counted_above = False
        while k in parents and k not in seen:
            seen.add(k)
            k = parents[k]
            if tp.index_s.get(k) in same:
                counted_above = True
                break
        if not counted_above:
            total += states[m].rows[0]
    return total


def _view_denial(src: Engine, tgt: Engine, scat: Catalog) -> Any:
    """Upgrade mode: a function giving the reasons a view of the PostgreSQL source must not be read (`pg_builtins`);
    None otherwise."""
    if not functions.is_upgrade(src, tgt):
        return None
    from .sources import Units, closure
    units = Units(scat, "postgres")
    ucl = closure(units, "postgres", pg_builtins.unit_reasons(scat))
    return lambda text: pg_builtins.view_reasons(text, scat, ucl, units)


def _cause_table(src: Engine, tgt: Engine) -> tuple[str, list]:
    """The engine pair as the cause table names it, and the table: in upgrade mode with the causes of the changes
    between the two major versions (`causes.upgrade_causes`)."""
    pair_name, table = "%s>%s" % (src.engine, tgt.engine), causes.load()
    if functions.is_upgrade(src, tgt):
        table = table + causes.upgrade_causes(getattr(src, "major", 0), getattr(tgt, "major", 0),
                                              getattr(src.ep, "time_zone", "UTC"))
    return pair_name, table


def _subset(cat: Catalog, schemas: list[str]) -> Catalog:
    """A PostgreSQL catalog restricted to some of its schemas (units and sources made as the adapter makes them)."""
    keep = {x.lower() for x in schemas}
    out = Catalog(schemas=list(schemas), outside_routines=cat.outside_routines, steady_routines=cat.steady_routines,
                  foreign_tables=cat.foreign_tables, hidden=cat.hidden, whole=cat)
    out.tables = {k: v for k, v in cat.tables.items() if k[0] in keep}
    out.views = {k: v for k, v in cat.views.items() if k[0] in keep}
    out.functions = [f for f in cat.functions if f.schema.lower() in keep]
    out.view_deps = {k: v for k, v in cat.view_deps.items() if k[0] in keep}
    out.func_deps = {k: v for k, v in cat.func_deps.items() if k[0] in keep}
    for f in out.functions:
        out.units[f.name.lower()] = out.units.get(f.name.lower(), "") + "\n;\n" + (f.source or "")
        out.sources.append((f.name.lower(), "FUNCTION", f.source or ""))
    return out


def _target_schemas(src: Engine, tgt: Engine, tgt_ep: Endpoint, s_schemas: list[str], s: Settings) -> list[str]:
    """The target URL's schemas; else the target schemas the mapping file gives the source schemas; else the
    adapter's default."""
    if tgt_ep.schemas:
        return list(tgt_ep.schemas)
    smap = s.mapping.schemas if s.mapping is not None else {}
    mapped: list[str] = []
    for x in s_schemas:
        t = smap.get(x.lower())
        if t and t not in mapped:
            mapped.append(t)
    return mapped or tgt.default_schemas()


def _read_target(tgt: Engine, main: list[str], pkg_schemas: list[str]) -> tuple[Catalog, Catalog]:
    """(the catalog of the target schemas, the catalog of those and the schemas named after packages)."""
    if not pkg_schemas:
        c = tgt.catalog(main)
        return c, c
    whole = tgt.catalog(main + pkg_schemas)
    return _subset(whole, main), whole


def _qual(obj: Any) -> str:
    return "%s.%s" % (obj.schema, obj.name)


DOOR_OPEN = "compared by its effects (--compare-effects, --source-is-a-copy and --target-is-a-copy are given)"
DOOR_SHUT = "not compared: procedures are compared only with --compare-effects, --source-is-a-copy and " \
    "--target-is-a-copy"


def _pair_list(tp: Pairing, vp: Pairing, fpp: Pairing | None, scat: Catalog, tcat: Catalog,
               psel: packages.Selection | None, procs: dict | None = None) -> list[dict]:
    """Every pair made, with how it was found: source object, target object, how. procs (--plan-only): the standalone
    procedures paired, each with the door's state."""
    out = []
    for kind_, p, sd, td in (("table", tp, scat.tables, tcat.tables), ("view", vp, scat.views, tcat.views)):
        for m, (sk, tk) in sorted(p.pairs.items()):
            out.append({"kind": kind_, "name": m, "source": _qual(sd[sk]), "target": _qual(td[tk]), "how": p.how[m]})
    if fpp is not None:
        sf = {f.key: f for f in scat.functions}
        tf = {f.key: f for f in tcat.functions}
        for m, (sk, tk) in sorted(fpp.pairs.items()):
            out.append({"kind": "function", "name": m, "source": _qual(sf[sk]), "target": _qual(tf[tk]),
                        "how": fpp.how[m]})
    if procs is not None and procs.get("pairs"):
        for m, sp, tr, how in procs["pairs"]:
            out.append({"kind": "procedure", "name": m, "source": _qual(sp), "target": "%s (a %s)" % (_qual(tr), tr.kind),
                        "how": "%s; %s" % (how or "same name", DOOR_OPEN if procs["door"] else DOOR_SHUT)})
    if psel is not None:
        for r in psel.rows:
            if r.get("target"):
                out.append({"kind": "package " + r["kind"], "name": r["name"],
                            "source": "%s(%s)" % (r["source"], ", ".join(r.get("source_parameters", []))),
                            "target": "%s(%s)" % (r["target"], ", ".join(r.get("target_parameters", []))),
                            "how": r["paired_by"]})
    return out


def _unmatched(tp: Pairing, vp: Pairing, fpp: Pairing | None, tcat_all: Catalog,
               psel: packages.Selection | None, procs: dict | None = None) -> dict:
    """Objects without a counterpart, on both sides, each with the nearest name on the other side (if any). procs
    (procedures were paired: --plan-only, or a run with the door): the standalone procedures without a counterpart on
    each side, and the target routines that phase 3 paired (they have a counterpart)."""
    src_only: list[dict] = []
    tgt_only: list[dict] = []
    for kind_, p in (("table", tp), ("view", vp)):
        for m in p.source_only:
            src_only.append({"kind": kind_, "name": m, "nearest": naming.nearest(m, p.target_only)})
        for m in p.target_only:
            tgt_only.append({"kind": kind_, "name": m, "nearest": naming.nearest(m, p.source_only)})
    if fpp is not None:
        taken = {tk for _, tk in fpp.pairs.values()}
        claimed = {(x[0], x[1]) for x in psel.claimed} if psel is not None else set()
        t_taken = (procs or {}).get("t_taken", set())
        t_free = sorted({"%s.%s" % (f.schema, f.name) for f in tcat_all.functions if f.kind == "function"
                         and f.key not in taken and f.key not in claimed and f.key not in t_taken})
        s_free = list(fpp.source_only)
        for m in fpp.source_only:
            src_only.append({"kind": "function", "name": m, "nearest": naming.nearest(m, t_free)})
        for d, forms in (psel.unmatched if psel is not None else []):
            src_only.append({"kind": "package function", "name": d, "nearest": naming.nearest(d, t_free, forms)})
            s_free.append(d)
        for t in t_free:
            tgt_only.append({"kind": "function", "name": t, "nearest": naming.nearest(t, s_free)})
        if procs is not None:
            t_procs, s_procs = list(procs.get("target_only", [])), list(procs.get("source_only", []))
            for m in s_procs:
                src_only.append({"kind": "procedure", "name": m, "nearest": naming.nearest(m, t_procs + t_free)})
            for m in t_procs:
                tgt_only.append({"kind": "procedure", "name": m, "nearest": naming.nearest(m, s_procs + s_free)})
    return {"source_only": src_only, "target_only": tgt_only}


def _package_summary(psel: packages.Selection, res: dict) -> dict:
    """Per package: its convention and counts; every routine with its target, how it was paired, and its verdict
    or the reason it is left out; with --plan-only, the routines that a run would compare; in a run, a routine not
    run says why (--only, --exclude or --recheck, as `not_selected` gives it)."""
    recs = {o["name"]: o for o in res["objects"] if o.get("package")}
    not_run = {x["name"]: x["why"] for x in res.get("not_selected", []) if x.get("kind") == "function"}
    per: dict[str, collections.Counter] = {}
    routines = []
    for row in psel.rows:
        r = dict(row)
        c = per.setdefault(r["package"], collections.Counter())
        c["private" if r.get("private") else "public " + r["kind"] + "s"] += 1
        o = recs.get(r["name"])
        if o is not None:
            r["verdict"] = o["verdict_text"]
            c["compared"] += 1
            c["differ" if o["verdict"] in DIFFERS else "undefined or cannot tell" if o["verdict"] in UNDECIDED
              else "no difference found"] += 1
        elif r.get("left_out"):
            if not r.get("private"):
                c["left out"] += 1
        elif res.get("plan_only") or res.get("catalogs_only"):
            r["plan"] = "paired: compared in a run (%s, nothing was compared)" % (
                "plan only" if res.get("plan_only") else "only the catalogs were read")
            c["to be compared"] += 1
        else:
            # paired and eligible, yet not run: the reason is the one recorded when it was not chosen
            r["not_run"] = not_run.get(r["name"], "not run in this run")
            c["not selected"] += 1
        routines.append(r)
    return {"naming": psel.packages, "per_package": {k: dict(v) for k, v in sorted(per.items())},
            "routines": routines}


def apply_statement_timeouts(src: Engine, tgt: Engine) -> None:
    """The session's statement time limit, set at connecting, made to follow --statement-timeout on every side that
    sets one (a PostgreSQL side, whatever the other engine: `PostgresEngine.apply_statement_timeout`)."""
    for eng in (src, tgt):
        if hasattr(eng, "apply_statement_timeout"):
            eng.apply_statement_timeout()  # type: ignore[attr-defined]


def _run(src: Engine, tgt: Engine, src_ep: Endpoint, tgt_ep: Endpoint, s: Settings, res: dict) -> None:
    for side, eng in (("source", src), ("target", tgt)):
        if getattr(eng, "changed", None):  # `PostgresEngine._changed`
            raise CannotRun("on the %s, PostgreSQL's own functions, operators, types or relations were changed, or run code of "
                            "somebody else: %s. Any query may run it, so nothing was read or called on either side%s" % (
                                side, "; ".join(eng.changed), " (a cast that only converts to text can be made WITH INOUT)" * (
                                    " to text" in str(eng.changed))))  # type: ignore[attr-defined]
    for eng in (src, tgt):
        if hasattr(eng, "statement_timeout_s"):
            eng.statement_timeout_s = s.statement_timeout_s  # type: ignore[attr-defined]
    apply_statement_timeouts(src, tgt)
    res["source"] = {"endpoint": src_ep.describe(), "engine": src.engine, "version": src.version,
                     "read_only": src.make_read_only(), "session": src.session}
    res["target"] = {"endpoint": tgt_ep.describe(), "engine": tgt.engine, "version": tgt.version,
                     "session": tgt.session}
    if functions.is_upgrade(src, tgt) and not s.effects:
        # upgrade mode without the door: the target's session is read only as the source's is (the same code path):
        # every call and read in a transaction declared READ ONLY and rolled back, a write refused by the server
        res["target"]["read_only"] = tgt.make_read_only("target")  # type: ignore[call-arg]
    if functions.is_upgrade(src, tgt):
        res["upgrade"] = {"engine": "postgres", "source_major": getattr(src, "major", 0),
                          "target_major": getattr(tgt, "major", 0),
                          "source_version_num": getattr(src, "version_num", 0),
                          "target_version_num": getattr(tgt, "version_num", 0)}
    s_schemas = src_ep.schemas or src.default_schemas()
    t_schemas = _target_schemas(src, tgt, tgt_ep, s_schemas, s) if s_schemas else []
    if not s_schemas or not t_schemas:
        raise CannotRun("no schema with objects on the %s" % ("source" if not s_schemas else "target"))
    both = sorted({x.lower() for x in s_schemas} & {x.lower() for x in t_schemas})
    if both and tgt.same_database(src):  # before anything is read, called or copied
        raise CannotRun("the source and the target are one and the same database, and the schema %s is read on both "
                        "sides: every object would be compared with itself%s; nothing was run" % (
                            ", ".join(both), ", and --copy-rows would empty the tables it copies from"
                            if s.copy_rows else ""))
    t0 = time.time()
    scat = src.catalog(s_schemas)
    # a schema per package (Ora2Pg): the target's schemas named after a source package hold its functions; they are
    # read for the package functions only, never paired with the source's tables, views or standalone functions
    # (and the schemas the mapping file names for package functions)
    main, pkg_schemas = list(t_schemas), []
    # the schemas a conversion tool gives the packages: read for package functions and package procedures alike
    if src.engine == "oracle" and scat.packages and tgt.engine == "postgres" and \
            ("functions" in s.objects or "procedures" in s.objects):
        pnames = {k[1] for k in scat.packages} if s.package_naming in ("auto", "schema") else set()
        named = set()
        if s.mapping is not None:
            for e in s.mapping.section("package_functions"):
                parts = naming.split_name(e.target)
                if len(parts) == 2:
                    named.add(parts[0])
        main = [x for x in t_schemas if x.lower() not in pnames] or list(t_schemas)
        if pnames or named:
            low = {x.lower() for x in main}
            pkg_schemas = [x for x in tgt.schema_names() if (x.lower() in pnames or x.lower() in named)
                           and x.lower() not in low]
    tcat, tcat_all = _read_target(tgt, main, pkg_schemas)
    res["source"]["schemas"], res["target"]["schemas"] = scat.schemas, tcat.schemas
    if pkg_schemas:
        res["target"]["package_schemas"] = pkg_schemas
    res["catalog_seconds"] = round(time.time() - t0, 1)
    mapping, smap = s.mapping, s.smap
    ex_t = ex_v = ex_f = None
    if mapping is not None:
        sl, tl = {x.lower() for x in scat.schemas}, {x.lower() for x in tcat.schemas}
        for e in mapping.section("schemas"):
            a, b = naming.split_name(e.source)[0], naming.split_name(e.target)[0]
            why = (["source: %s is not among the source schemas read" % e.source] if a not in sl else []) + \
                  (["target: %s is not among the target schemas read" % e.target] if b not in tl else [])
            e.status = "; ".join(why) or "applied"
        ex_t = naming.resolve(mapping.section("tables"), list(scat.tables), list(tcat.tables))
        ex_v = naming.resolve(mapping.section("views"), list(scat.views), list(tcat.views))
        ex_f = naming.resolve(mapping.section("functions"),
                              sorted({f.key for f in scat.functions if f.kind == "function"}),
                              sorted({f.key for f in tcat.functions if f.kind == "function"}))
    tp = pair(list(scat.tables), list(tcat.tables), scat.schemas, tcat.schemas, smap, ex_t)
    vp = pair(list(scat.views), list(tcat.views), scat.schemas, tcat.schemas, smap, ex_v)
    res["pairing"] = {"by": "schema and name" if tp.by_schema else "name",
                      "tables": {"on_both": len(tp.pairs), "source_only": tp.source_only,
                                 "target_only": tp.target_only, "ambiguous": tp.ambiguous},
                      "views": {"on_both": len(vp.pairs), "source_only": vp.source_only,
                                "target_only": vp.target_only, "ambiguous": vp.ambiguous}}
    other: list = []

    def s_other() -> set:
        """The source's schema names (read once, only when it has packages): code outside the application."""
        if not other:
            other.append(set(src.schema_names()) if scat.packages else set())
        return other[0]

    def select_functions() -> tuple:
        fout: dict = {}
        fe, fl, fc = functions.select(src, tgt, scat, tcat, smap, ex_f, fout)
        claimed_groups = {tk for _, tk in fout["pairing"].pairs.values()}
        psel = packages.select(src.engine, tgt.engine, scat, tcat_all, main, pkg_schemas, claimed_groups,
                               s.package_naming, mapping, s_other(),
                               smap, src.boolean_note, s.effects and "procedures" in s.objects)
        return fe, fl, fc, fout["pairing"], psel

    def finish_mapping() -> None:
        if mapping is not None:
            res["mapping"] = {"file": mapping.path, "entries": [e.as_dict() for e in mapping.entries],
                              "not_applied": len(mapping.unmatched())}

    routines = "functions" in s.objects or "procedures" in s.objects
    # ---- THE GATE (`Settings.copies`): every statement up to here reads the catalogs, or is about the session itself;
    # what follows reads rows and views and calls functions. This is the one place that decides
    if not s.copies and (s.copy_rows or not s.plan_only):
        _catalogs_only(src, tgt, scat, tcat, tcat_all, s, res, tp, vp, select_functions, s_other)
        finish_mapping()
        _summarise(res)
        return
    # ---- same rows
    t0 = time.time()
    copy_states = {}
    if s.copy_rows:
        if tgt.engine != "postgres":
            raise CannotRun("copying rows is implemented for a PostgreSQL target only")
        ro_target = getattr(tgt, "read_only_target", False)
        if ro_target:  # --copy-rows writes the target's tables, as asked: the session is read only again after it
            tgt.read_only = False  # type: ignore[attr-defined]
            tgt.run("SET default_transaction_read_only = off")
        try:
            copy_states = rows.copy_tables(src, tgt, scat, tcat, tp)
        finally:
            if ro_target:
                tgt.make_read_only("target")  # type: ignore[call-arg]
        tcat, tcat_all = _read_target(tgt, main, pkg_schemas)  # unchanged structure; read again for a clean state
    if scat.policies_unseen:
        res["policies_unseen"] = scat.policies_unseen
    if scat.policies:
        res["row_policies"] = scat.policies
    res["_catalogs"] = ((scat,), (tcat, tcat_all))  # taken out again when the run ends
    states = rows.verify_tables(src, tgt, scat, tcat, tp)
    for m, cs in copy_states.items():
        if m in states:
            states[m].copied = cs.copied
            if cs.status == "copy failed":
                states[m].note = (states[m].note + "; " if states[m].note else "") + "copy failed: " + cs.note
    res["rows"] = {"mode": "copied from the source, then verified" if s.copy_rows else "verified",
                   "seconds": round(time.time() - t0, 1),
                   "summary": dict(collections.Counter(x.status for x in states.values())),
                   "rows_held_identically": rows_held_identically(states, tp, scat),
                   "tables": [x.as_dict() for _, x in sorted(states.items())]}
    ok_tables = {m for m, x in states.items() if x.status == rows.IDENTICAL}

    if s.plan_only:
        res["plan_only"] = True  # set first: the package summary below says what a run would do
        fpp = psel = None
        if routines:
            _, fl, fc, fpp, psel = select_functions()
            res["pairing"]["functions"] = {**fc, "left_out": len(fl)}
            if psel.rows:
                res["pairing"]["package_routines"] = {"public": sum(not r.get("private") for r in psel.rows),
                                                      "paired": sum(bool(r.get("target")) for r in psel.rows),
                                                      "private": sum(bool(r.get("private")) for r in psel.rows)}
                res["packages"] = _package_summary(psel, res)
            res["pairing"]["procedures"], pp = _plan_procedures(src, tgt, scat, tcat, fpp, psel, smap, mapping, s)
            procs = {"pairs": pp["pairs"], "source_only": [x["name"] for x in pp["left_out"]
                                                           if x["reason"] == "no counterpart on the target"],
                     "target_only": pp["target_only"], "door": bool(s.effects)}
        else:
            procs = None
        res["pairing"]["objects"] = _pair_list(tp, vp, fpp, scat, tcat_all, psel, procs)
        res["unmatched"] = _unmatched(tp, vp, fpp, tcat_all, psel, procs)
        finish_mapping()
        return
    s_ftab, t_ftab = _func_tables(scat, src.engine), _func_tables(tcat_all, tgt.engine)

    def bad_tables(skey: tuple | None, tkey: tuple | None, extra: set = frozenset()) -> list[str]:
        read = set(extra)
        if skey:
            read |= {("s", k) for k in rows.tables_read(skey, scat.view_deps, scat.func_deps, s_ftab)}
        if tkey:
            read |= {("t", k) for k in rows.tables_read(tkey, tcat.view_deps, tcat.func_deps, t_ftab)}
        bad = set()
        for side, k in read:
            cat = scat if side == "s" else tcat
            if k not in cat.tables:
                continue
            m = (tp.index_s if side == "s" else tp.index_t).get(k, "?")
            if m not in ok_tables:
                bad.add("%s (%s)" % (m, states[m].status if m in states else "?"))
        return sorted(bad)

    pair_name, table = _cause_table(src, tgt)
    fpp = psel = None
    procs3: dict | None = None  # with the door: the standalone procedures without a counterpart (Unmatched objects)
    p3: dict = {}  # the run of phase 3 (its capturers and sequences), shared with the triggers
    # ---- views
    t0 = time.time()
    if "views" in s.objects:
        for m, sk, tk, by_clock in _views_to_read(src, tgt, scat, tcat, tcat_all, vp, s, res, bad_tables, s_other):
            sv, tv = scat.views[sk], tcat.views[tk]
            _refused(src, tgt)
            rec = views.compare_view(src, tgt, sv, tv, s.rules, by_clock)
            refused = _refused(src, tgt)
            if refused:
                res["left_out"].append({"kind": "view", "name": m, "reason": refused})
                continue
            tolerance.mark_strict(rec)
            rec["name"] = m
            if vp.how.get(m, "same name") != "same name":
                rec["paired_by"] = vp.how[m]
            ctx = {"source_text": sv.text, "target_text": tv.text, "target_units": set(tcat.units)}
            _name(rec, ctx, pair_name, table)
            res["objects"].append(rec)
            log.info("view=%s verdict=%s rows=%s seconds=%.1f", m, rec["verdict_text"], rec.get("rows"),
                     rec["seconds"])
    res["views_seconds"] = round(time.time() - t0, 1)
    # ---- functions
    t0 = time.time()
    called = 0
    if routines:
        eligible, left, counts, fpp, psel = select_functions()
        if "functions" not in s.objects:  # --objects procedures (with the door): the package procedures left out
            eligible = []
            psel.eligible = []
            res["left_out"] += [x for x in psel.left_out if x["kind"] == "procedure"]
        else:
            res["functions"] = counts
            for m, why in sorted(left.items()):
                res["left_out"].append({"kind": "function", "name": m, "reason": why})
            res["left_out"] += psel.left_out  # package procedures too, as before this phase
        cache: dict = {}
        identical_src = {k for k in scat.tables if tp.index_s.get(k) in ok_tables}
        mm: dict = {"fps": {}, "recs": {}, "kept": {}, "ctx": {}}  # filled only when the model mode is on
        s_cu = clock.reaching(scat, src.engine)[1] if src.engine != "oracle" else set()
        t_cu = clock.reaching(tcat_all, tgt.engine)[1]
        for fp in eligible + psel.eligible:
            if not _chosen("function", fp.name, s, res):
                continue
            fp.rules = s.rules
            _clock_function(fp, src, scat, s_cu, s_other(), tcat_all, t_cu, tgt.engine)
            extra = {("t", k) for k in t_ftab.get(fp.tgt.key, set())}
            if fp.package:  # a package routine: the tables named by the texts it reaches
                extra |= {("s", k) for k in fp.src_tables or set()}
                bad = bad_tables(None, fp.tgt.key, extra)
            else:
                extra |= {("s", k) for k in s_ftab.get(fp.src.key, set())}
                bad = bad_tables(fp.src.key, fp.tgt.key, extra)
            if bad:
                rec_lo = {"kind": "function", "name": fp.name, "reason": "reads tables whose rows are not the same "
                          "on both sides: %s" % ", ".join(bad[:10])}
                if fp.package:
                    rec_lo.update(package=fp.package, source=fp.src.qualified, target=fp.tgt.qualified,
                                  paired_by=fp.paired_by)
                    for r in psel.rows:
                        if r["name"] == fp.name:
                            r["left_out"] = rec_lo["reason"]
                res["left_out"].append(rec_lo)
                continue
            tup = functions.build_tuples(src, scat, identical_src, fp, cache, tgt)
            from . import effects as _fx
            read = {"source": _fx.state_read_unset(src.engine, [("its own text", fp.src.source)], scat,
                                                    fp.package, list(fp.state or [])),
                    "target": _fx.state_read_unset(tgt.engine, [("its own text", fp.tgt.source)], tcat_all)}
            fp.state_read = read if read["source"] or read["target"] else {}
            keep: dict | None = {} if s.model is not None else None
            _refused(src, tgt)
            rec = functions.check_function(src, tgt, fp, tup, s.call_timeout_s, keep)
            refused = _refused(src, tgt)
            if refused:
                res["left_out"].append({"kind": "function", "name": fp.name, "reason": refused})
                continue
            tolerance.mark_strict(rec)
            rec["name"] = fp.name
            if not fp.package and fpp.how.get(fp.name, "same name") != "same name":
                rec["paired_by"] = fpp.how[fp.name]
            ctx = {"source_text": _with_config(fp.src.source, fp.src), "target_text": _with_config(fp.tgt.source, fp.tgt),
                   "target_units": set(tcat.units)}
            ctx.update(_cause_context(src, scat, [fp.src.source, getattr(fp.src, "unit_text", "") or ""],
                                      [fp.tgt.source], [], []))
            _name(rec, ctx, pair_name, table)
            res["objects"].append(rec)
            called += 1
            log.info("function=%s verdict=%s outcomes=%s seconds=%.1f%s", fp.name, rec["verdict_text"],
                     rec["outcomes"], rec["seconds"], timeouts.log_text(rec))
            if keep is not None:
                mm["fps"][fp.name], mm["recs"][fp.name], mm["kept"][fp.name] = fp, rec, keep
                mm["ctx"][fp.name] = ctx
        if called and s.model is not None:
            from . import model_mode
            t1 = time.time()

            def rename(rec: dict, fp: functions.FnPair) -> None:
                rec.pop("causes", None)
                _name(rec, mm["ctx"][fp.name], pair_name, table)
            res["model_mode"] = model_mode.run(src, tgt, mm["fps"], mm["recs"], mm["kept"], s.model,
                                               s.call_timeout_s, rename)
            res["model_mode"]["seconds"] = round(time.time() - t1, 1)
        # ---- phase 3: procedures, functions that change data, functions only PL/SQL can call, table functions
        n3, plan3 = _phase3(src, tgt, scat, tcat, tcat_all, s, res, left, fpp, psel, smap, mapping, tp, cache,
                            identical_src, bad_tables, s_other, p3)
        called += n3
        if s.effects and "procedures" in s.objects:  # procedures were paired: those without a counterpart
            procs3 = {"source_only": plan3.proc_source_only, "target_only": plan3.proc_target_only,
                      "t_taken": {rp.tgt.fn.key for rp in plan3.pairs}}
        elif not s.effects:  # without the door: every procedure listed, by the name a door run gives it
            _procedures_without_door(src, tgt, scat, tcat, fpp, psel, smap, mapping, s, res)
    # ---- phase 3: triggers, by the effects of statements run on their tables (with the door only)
    if s.effects and "triggers" in s.objects:
        called += _triggers_phase(src, tgt, scat, tcat, tcat_all, s, res, tp, ok_tables, bad_tables, p3)
    elif not s.effects:  # without the door: every table's triggers listed, as a door run names them
        _triggers_without_door(src, tgt, scat, tcat, tcat_all, s, res, tp, ok_tables)
    if called:
        t1 = time.time()
        after = rows.verify_tables(src, tgt, scat, tcat, tp, only=ok_tables)
        changed = sorted(m for m in ok_tables if after[m].sums != states[m].sums)
        res["tables_after_calls"] = {"tables": len(ok_tables), "changed": changed,
                                     "seconds": round(time.time() - t1, 1)}
        if changed:
            res["could_not"].append("tables changed during the function calls: %s" % ", ".join(changed[:20]))
    if routines and psel.rows:
        res["packages"] = _package_summary(psel, res)
    res["functions_seconds"] = round(time.time() - t0, 1)
    res["pairing"]["objects"] = _pair_list(tp, vp, fpp, scat, tcat_all, psel)
    res["unmatched"] = _unmatched(tp, vp, fpp, tcat_all, psel, procs3)
    finish_mapping()
    _summarise(res)


def _catalogs_only(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, tcat_all: Catalog, s: Settings, res: dict,
                   tp: Pairing, vp: Pairing, select_functions: Any, s_other: Any) -> None:
    """A run without the statement that both sides are copies: what a run with it would compare and what it would
    leave out, told from the catalogs by the code that such a run uses. Nothing is compared. Whether the tables hold
    the same rows is not known here: a run also leaves out what reads or writes a table whose rows differ."""
    from . import signoff
    would: list[dict] = []
    res["catalogs_only"] = {
        "not_stated": [o for o, given in (("--source-is-a-copy", s.source_is_a_copy),
                                          ("--target-is-a-copy", s.target_is_a_copy)) if not given],
        "a_copy_is": COPY_MEANS, "tables_to_read": len(tp.pairs), "would_compare": would, "go_on_with": s.command}
    res["rows"] = {"mode": signoff.ROWS_NOT_READ, "seconds": 0.0, "summary": {}, "rows_held_identically": None,
                   "tables": []}

    def no_rows_known(*_: Any) -> list[str]:
        return []
    fpp = psel = None
    if "views" in s.objects:
        would += [{"kind": "view", "name": v[0]} for v in _views_to_read(src, tgt, scat, tcat, tcat_all, vp, s, res,
                                                                         no_rows_known, s_other)]
    if "functions" in s.objects:
        eligible, left, res["functions"], fpp, psel = select_functions()
        res["left_out"] += [{"kind": "function", "name": m, "reason": why} for m, why in sorted(left.items())]
        res["left_out"] += psel.left_out
        plan, want = _phase3_plan(src, tgt, scat, tcat, tcat_all, s, res, left, fpp, psel, s.smap, s.mapping)
        would += [{"kind": kind_, "name": name} for kind_, name in
                  [("function", fp.name) for fp in eligible + psel.eligible] +
                  [(rp.kind, rp.name) for rp in plan.pairs if want.get(rp.kind)] if _chosen(kind_, name, s, res)]
        _procedures_without_door(src, tgt, scat, tcat, fpp, psel, s.smap, s.mapping, s, res)
        if psel.rows:
            res["packages"] = _package_summary(psel, res)
    _triggers_without_door(src, tgt, scat, tcat, tcat_all, s, res, tp, set(tp.pairs))
    res["pairing"]["objects"] = _pair_list(tp, vp, fpp, scat, tcat_all, psel)
    res["unmatched"] = _unmatched(tp, vp, fpp, tcat_all, psel)


def _views_to_read(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, tcat_all: Catalog, vp: Pairing, s: Settings,
                   res: dict, bad_tables: Any, s_other: Any) -> Iterator[tuple]:
    """The views to read, one after the other: (name, source key, target key, whether it reaches a clock or a random
    value); every other view goes into left_out with its reason. No statement is run."""
    for m in vp.source_only:
        res["left_out"].append({"kind": "view", "name": m, "reason": "only on the source"})
    for m in vp.target_only:
        res["left_out"].append({"kind": "view", "name": m, "reason": "only on the target"})
    for m in vp.ambiguous:
        res["left_out"].append({"kind": "view", "name": m, "reason": "the name occurs in more than one schema"})
    s_clock_views = _clock_views(src, scat, s_other())
    t_clock_views = clock.reaching(tcat, tgt.engine)[0]
    v_deny = _view_denial(src, tgt, scat)
    views_run = packages.views_that_run(scat) if src.engine == "oracle" else {}
    t_views_run = pg_builtins.views_that_run(tcat_all) if tgt.engine == "postgres" else {}
    for m, (sk, tk) in sorted(vp.pairs.items()):
        if not _chosen("view", m, s, res):
            continue
        sv, tv = scat.views[sk], tcat.views[tk]
        if not sv.valid or not tv.valid:
            res["left_out"].append({"kind": "view", "name": m, "reason": "not valid on the %s (%s)" % (
                "source" if not sv.valid else "target", sv.status if not sv.valid else tv.status)})
            continue
        bad = bad_tables(sk, tk)
        if bad:
            res["left_out"].append({"kind": "view", "name": m, "reason": "reads tables whose rows are not the "
                                    "same on both sides: %s" % ", ".join(bad[:10])})
            continue
        ran = views_run.get(sk[1])
        if ran:
            res["left_out"].append({"kind": "view", "name": m, "reason": "not read: reading it runs code on "
                                    "the source that must not run: %s" % ran.split("must not run: ", 1)[-1]})
            continue
        why = v_deny(sv.text) if v_deny is not None else []
        if why:
            res["left_out"].append({"kind": "view", "name": m, "reason": "not read on a PostgreSQL source "
                                    "(default deny): %s" % "; ".join(why)})
            continue
        ran = t_views_run.get(tk[1])
        if ran:
            res["left_out"].append({"kind": "view", "name": m, "reason": "not read: reading it runs code on "
                                    "the target that must not run: %s" % ran.split("must not run: ", 1)[-1]})
            continue
        yield m, sk, tk, sk in s_clock_views or tk in t_clock_views


def _phase3_plan(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, tcat_all: Catalog, s: Settings, res: dict,
                 left: dict, fpp: Pairing, psel: packages.Selection, smap: dict, mapping: Any) -> tuple[Any, dict]:
    """The selection of phase 3 (`effects.select`), its reasons in left_out: (the plan, the kinds asked for). No
    statement is run."""
    from . import effects
    plan = effects.select(src, tgt, scat, tcat, tcat_all, left, fpp, psel, bool(s.effects), smap, mapping,
                          getattr(psel, "reach", None))
    want = {"function": "functions" in s.objects, "procedure": "procedures" in s.objects}
    # the objects this phase now compares, or leaves out for another reason, lose their reason of phase 1
    gone = {n for n in plan.replaced}
    res["left_out"] = [x for x in res["left_out"] if not (x["name"] in gone and x["kind"] in ("function",
                                                                                              "procedure"))]
    for r in psel.rows:
        if r["name"] in gone:
            r.pop("left_out", None)
    for x in plan.left_out:
        if want.get(x["kind"], False):
            res["left_out"].append(x)
            for r in psel.rows:
                if r["name"] == x["name"]:
                    r["left_out"] = x["reason"]
    return plan, want


def _phase3(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, tcat_all: Catalog, s: Settings, res: dict,
            left: dict, fpp: Pairing, psel: packages.Selection, smap: dict, mapping: Any, tp: Pairing, cache: dict,
            identical_src: set, bad_tables: Any, s_other: Any = set, p3: dict | None = None) -> tuple[int, Any]:
    """The routines of phase 3 (`effects`): selected, called and judged; returns how many were compared, and the plan
    (`effects.Plan`); p3 receives the run (`effects.Run`), for the triggers. With the
    door open (s.effects) the catalogs' triggers, keys, defaults and sequences are read first, the sequences of both
    sides are read before and after every routine compared by its effects, and a routine that ends the transaction
    stops the run (CannotRun, exit code 2)."""
    from . import effects
    door = s.effects and src.supports_effects and tgt.supports_effects
    if door:
        for eng, cat in ((src, scat), (tgt, tcat_all)):
            if not cat.effects_read:
                eng.effects_catalog(cat)
        if tcat is not tcat_all:
            tcat.triggers, tcat.facts, tcat.sequences = tcat_all.triggers, tcat_all.facts, tcat_all.sequences
    plan, want = _phase3_plan(src, tgt, scat, tcat, tcat_all, s, res, left, fpp, psel, smap, mapping)

    def names(side: str, k: tuple) -> str:
        idx = tp.index_s if side == "source" else tp.index_t
        return idx.get(k) or "%s.%s" % k
    run = effects.Run(src, tgt, scat, tcat_all, s.call_timeout_s, s.effects_max_rows, door, names)
    pair_name, table = _cause_table(src, tgt)  # the cause table (`_name`)
    compared = 0
    started = False
    info: dict = {"door": bool(s.effects), "max_rows": s.effects_max_rows, "compared": 0, "runs": 0}
    s_cu = clock.reaching(scat, src.engine)[1] if src.engine != "oracle" else set()
    t_cu = clock.reaching(tcat_all, tgt.engine)[1]
    for rp in plan.pairs:
        if not want.get(rp.kind, False) or not _chosen(rp.kind, rp.name, s, res):
            continue
        lo = {"kind": rp.kind, "name": rp.name, "source": rp.src.fn.qualified, "target": rp.tgt.fn.qualified}
        if rp.package:
            lo.update(package=rp.package, paired_by=rp.paired_by)
        extra = {("s", t.key) for t in rp.src.tables} | {("t", t.key) for t in rp.tgt.tables}
        for side, sd in (("s", rp.src), ("t", rp.tgt)):
            ws: set = set()
            for _, text in sd.texts:
                ws |= words(text, (src if side == "s" else tgt).engine)
            cat = scat if side == "s" else tcat
            extra |= {(side, k) for k in cat.tables if k[1] in ws}
        bad = bad_tables(None, None, extra)
        if bad:
            res["left_out"].append(dict(lo, reason="reads or writes tables whose rows are not the same on both "
                                        "sides: %s" % ", ".join(bad[:10])))
            continue
        big = []
        for side, sd in (("source", rp.src), ("target", rp.tgt)):
            for spec in sd.tables:
                n = run.cap[side].count(spec)
                if n is None or n > s.effects_max_rows:
                    big.append("%s %s.%s (%s rows)" % (side, spec.schema, spec.name, "?" if n is None else n))
        if big:
            res["left_out"].append(dict(lo, reason="writes a table of more than %d rows (--effects-max-rows), whose "
                                        "changed rows are not read: %s" % (s.effects_max_rows, ", ".join(big[:6]))))
            continue
        if rp.mode != effects.EFFECTS:
            # variable by nature as a function is: the source read routine by routine on Oracle (packages.ClockReach),
            # the target by the units its text names; a routine compared by its effects sets its columns by nature
            # aside instead (effects.set_aside), and its values are then stable
            fpx = functions.FnPair(rp.name, rp.src.fn, rp.tgt.fn)
            fpx.package, fpx.clock_note = rp.package, rp.fp.clock_note
            _clock_function(fpx, src, scat, s_cu, s_other(), tcat_all, t_cu, tgt.engine)
            rp.volatile, rp.clock_note = fpx.volatile, fpx.clock_note
        if rp.mode == effects.EFFECTS and not started:
            run.sequences_start()
            started = True
        keys = {(k, c.lower()) for k, f in scat.facts.items() for c in f.primary_key} if \
            rp.mode == effects.EFFECTS else None
        # the own texts of both sides: a parameter compared there with a column gets that column's values
        # the columns of the tables it can write, both catalogs (`lengths`, `scales`)
        s_cols = scales.column_types(scat, [x.key for x in rp.src.tables])
        t_cols = scales.column_types(tcat_all, [x.key for x in rp.tgt.tables])
        wcols = [(c, src.engine) for c in s_cols] + [(c, tgt.engine) for c in t_cols]
        tup = functions.build_tuples(src, scat, identical_src, rp.fp, cache, tgt, keys,
                                     [t for _, t in rp.src.texts[:1] + rp.tgt.texts[:1]],
                                     [t for _, t in rp.src.texts], effects.call_path(rp),
                                     [t for _, t in rp.tgt.texts], wcols,
                                     functions.MAX_PER_SOURCE if rp.mode == effects.EFFECTS else
                                     functions.MAX_PER_SOURCE_FUNCTION)
        _refused(src, tgt)
        try:
            rec = effects.compare_routine(run, rp, tup, s.rules)
        except effects.TransactionEscaped as e:
            moved = run.sequences_moved() if started else []
            if started:
                run.sequences_after("(the routine stopped)")
                moved = run.sequences_moved()
            raise CannotRun("the guard stopped the run: %s. Sequences that moved during the run: %s" % (
                e, "; ".join("%s %s (before %s, now %s)" % (m["side"], m["sequence"], m["before"], m.get("after"))
                             for m in moved) or "none")) from e
        refused = _refused(src, tgt)  # a call without the door (outputs, rows) that a read-only side refused
        if refused:
            res["left_out"].append(dict(lo, reason=refused))
            continue
        rec["name"] = rp.name
        s_texts, t_texts = [t for _, t in rp.src.texts], [t for _, t in rp.tgt.texts]
        ctx = {"source_text": _with_config("\n".join(s_texts), rp.src.fn),
               "target_text": _with_config("\n".join(t_texts), rp.tgt.fn), "target_units": set(tcat.units)}
        ctx.update(_cause_context(src, scat, s_texts, t_texts, s_cols, t_cols))
        _name(rec, ctx, pair_name, table)
        if rp.mode == effects.EFFECTS:
            run.sequences_after(rp.name)
            moved = [m["sequence"] + " (" + m["side"] + ")" for m in run.sequences_moved() if rp.name in m["by"]]
            if moved:
                rec["sequences_moved"] = moved
        res["objects"].append(rec)
        compared += 1
        info["runs"] += rec.get("runs", 0)
        log.info("%s=%s verdict=%s outcomes=%s seconds=%.1f%s%s", rp.kind, rp.name, rec["verdict_text"],
                 rec["outcomes"], rec["seconds"], timeouts.log_text(rec), effects.rows_log_text(rec))
    info["compared"] = compared
    if started:
        info["sequences_moved"] = run.sequences_moved()
    if door or compared:
        res["effects"] = info
    if p3 is not None:
        p3.update(run=run, started=started, info=info)
    return compared, plan


def _plan_procedures(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, fpp: Pairing, psel: Any, smap: dict,
                     mapping: Any, s: Settings) -> tuple[dict, dict]:
    """--plan-only: the standalone procedures paired as a run with the door would pair them (`effects.
    pair_procedures`; the mapping file's entries are read, not marked), with the door's state: (the counts, the
    pairing)."""
    from . import effects
    claimed = {(x[0], x[1]) for x in psel.claimed} if psel is not None else set()
    pp = effects.pair_procedures(src.engine, tgt.engine, scat, tcat, fpp, smap, mapping, apply_mapping=False,
                                 claimed=claimed)
    return {"on_both": len(pp["pairs"]), "source_procedures": len({f.key for f in scat.functions
                                                                    if f.kind == "procedure"}),
            "source_only": sum(x["reason"] == "no counterpart on the target" for x in pp["left_out"]),
            "target_only": len(pp["target_only"]), "left_out": len(pp["left_out"]),
            "door": bool(s.effects)}, pp


NO_DOOR = "compared only with --compare-effects, --source-is-a-copy and --target-is-a-copy, which were not all given"


def _procedures_without_door(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, fpp: Pairing, psel: Any,
                             smap: dict, mapping: Any, s: Settings, res: dict) -> None:
    """A run without the door: every standalone procedure of the source in left_out, by the name a run with the door
    gives it (`effects.pair_procedures`, the mapping file read, not marked), with a reason that names the two options;
    one without a counterpart keeps that reason first. Nothing is called; no finding changes."""
    from . import effects
    claimed = {(x[0], x[1]) for x in getattr(psel, "claimed", set()) or set()}
    pp = effects.pair_procedures(src.engine, tgt.engine, scat, tcat, fpp, smap, mapping, apply_mapping=False,
                                 claimed=claimed)
    listed = {x["name"] for x in res["left_out"] if x.get("kind") == "procedure"}
    for m, sf, tf, how in pp["pairs"]:
        if m in listed or not _chosen("procedure", m, s, res):
            continue
        res["left_out"].append({"kind": "procedure", "name": m, "source": sf.qualified, "target": tf.qualified,
                                "reason": "a procedure: %s" % NO_DOOR})
    for x in pp["left_out"]:
        if x["name"] in listed or not _selected(x["name"], s):
            continue
        res["left_out"].append(dict(x, reason="%s; a procedure is %s" % (x["reason"], NO_DOOR)))


def _triggers_without_door(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, tcat_all: Catalog, s: Settings,
                           res: dict, tp: Pairing, ok_tables: set) -> None:
    """A run without the door: every table's triggers in left_out, by table and event as a run with the door names
    them (`triggers.plan`), with a reason that names the two options (an entry the door would leave out keeps its
    reason first). The catalogs' triggers are read; no statement is run; no finding changes. Engines whose triggers
    the tool does not read (comparing by effects not implemented) list nothing, as before."""
    from . import triggers
    if not (getattr(src, "supports_effects", False) and getattr(tgt, "supports_effects", False)):
        return
    try:
        for eng, cat in ((src, scat), (tgt, tcat_all)):
            if not cat.effects_read:
                eng.effects_catalog(cat)
        if tcat is not tcat_all:
            tcat.triggers, tcat.facts, tcat.sequences = tcat_all.triggers, tcat_all.facts, tcat_all.sequences
            tcat.other_triggers = tcat_all.other_triggers
        plan = triggers.plan(src, tgt, scat, tcat, tp, ok_tables)
    except Exception as e:  # only a list: a failed catalog read must not cost the run its findings; reported
        log.warning("triggers not listed without the door: %s", e)
        res["could_not"].append("list the triggers without the door (%s): %s" % (NO_DOOR, str(e)[:300]))
        return
    for x in plan.left_out:
        if _selected(x["name"], s):
            res["left_out"].append(dict(x, reason="%s; triggers are %s" % (x["reason"], NO_DOOR)))
    for e in plan.entries:
        if not _chosen("trigger", e.name, s, res):
            continue
        res["left_out"].append({"kind": "trigger", "name": e.name, "source": "%s.%s" % e.skey,
                                "target": "%s.%s" % e.tkey,
                                "reason": "the statements that fire the triggers of this table and event are %s" %
                                          NO_DOOR})


TRIGGER_LIMITS = [
    "INSTEAD OF triggers on views: left out, listed (no statement of the tool writes a view)",
    "compound triggers (Oracle): compared, by the effects of the statements of each event they fire on (timing "
    "COMPOUND)",
    "DDL and system triggers (Oracle triggers on a schema or the database, PostgreSQL event triggers): left out, "
    "listed",
    "statement-level triggers with transition tables (PostgreSQL REFERENCING ... TABLE): compared, by the effects of "
    "the statements (the transition tables hold the rows of the one statement)",
    "the order in which several triggers of the same table, timing and event fire (Oracle FOLLOWS, PostgreSQL by "
    "name): not compared as such; only the end effects of each statement are compared, so an order that changes them "
    "is seen there",
]


def _triggers_phase(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, tcat_all: Catalog, s: Settings, res: dict,
                    tp: Pairing, ok_tables: set, bad_tables: Any, p3: dict) -> int:
    """The triggers (`triggers`): per table and event, the same statements on both sides, compared by their effects;
    returns how many tables and events were compared. Only with the door (s.effects). A statement that ends the
    transaction stops the run (CannotRun, exit code 2), as a routine does."""
    from . import effects, triggers
    info = {"sample_rows": triggers.SAMPLE_ROWS, "other_columns": triggers.OTHER_COLUMNS,
            "max_column_updates": triggers.MAX_COLUMN_UPDATES, "limits": TRIGGER_LIMITS, "compared": 0}
    res["triggers"] = info
    if not (src.supports_effects and tgt.supports_effects):
        res["left_out"].append({"kind": "trigger", "name": "*", "reason": effects.REASON_NOT_SUPPORTED})
        return 0
    for eng, cat in ((src, scat), (tgt, tcat_all)):
        if not cat.effects_read:
            eng.effects_catalog(cat)
    if tcat is not tcat_all:
        tcat.triggers, tcat.facts, tcat.sequences = tcat_all.triggers, tcat_all.facts, tcat_all.sequences
        tcat.other_triggers = tcat_all.other_triggers
    plan = triggers.plan(src, tgt, scat, tcat, tp, ok_tables)
    res["left_out"] += plan.left_out
    info["one_sided"] = plan.one_sided

    def names(side: str, k: tuple) -> str:
        idx = tp.index_s if side == "source" else tp.index_t
        return idx.get(k) or "%s.%s" % k
    run = p3.get("run") or effects.Run(src, tgt, scat, tcat_all, s.call_timeout_s, s.effects_max_rows, True, names)
    started = p3.get("started", False)
    pair_name, table = _cause_table(src, tgt)  # the cause table (`_name`)
    compared = 0
    for e in plan.entries:
        if not _chosen("trigger", e.name, s, res):
            continue
        lo = {"kind": "trigger", "name": e.name, "source": "%s.%s" % e.skey, "target": "%s.%s" % e.tkey}
        extra = {("s", t.key) for t in e.s_tables} | {("t", t.key) for t in e.t_tables}
        bad = bad_tables(None, None, extra)
        if bad:
            res["left_out"].append(dict(lo, reason="its statements write tables whose rows are not the same on both "
                                        "sides: %s" % ", ".join(bad[:10])))
            continue
        big = []
        for side, specs in (("source", e.s_tables), ("target", e.t_tables)):
            for spec in specs:
                n = run.cap[side].count(spec)
                if n is None or n > s.effects_max_rows:
                    big.append("%s %s.%s (%s rows)" % (side, spec.schema, spec.name, "?" if n is None else n))
        if big:
            res["left_out"].append(dict(lo, reason="writes a table of more than %d rows (--effects-max-rows), whose "
                                        "changed rows are not read: %s" % (s.effects_max_rows, ", ".join(big[:6]))))
            continue
        if not started:
            run.sequences_start()
            started = True
        try:
            rec = triggers.compare_entry(run, src, tgt, scat, tcat, e, s.rules)
        except effects.TransactionEscaped as ex:
            run.sequences_after("(the statement stopped)")
            raise CannotRun("the guard stopped the run: %s. Sequences that moved during the run: %s" % (
                ex, "; ".join("%s %s (before %s, now %s)" % (m["side"], m["sequence"], m["before"], m.get("after"))
                              for m in run.sequences_moved()) or "none")) from ex
        s_texts, t_texts = [t for _, t in e.s_texts], [t for _, t in e.t_texts]
        ctx = {"source_text": "\n".join(s_texts) + _trigger_configs(scat, e.s_trigs),
               "target_text": "\n".join(t_texts) + _trigger_configs(tcat_all, e.t_trigs),
               "target_units": set(tcat.units)}
        ctx.update(_cause_context(  # the trigger's table and every table its statements can write
            src, scat, s_texts, t_texts,
            scales.column_types(scat, list(dict.fromkeys([e.skey] + [t.key for t in e.s_tables]))),
            scales.column_types(tcat, list(dict.fromkeys([e.tkey] + [t.key for t in e.t_tables])))))
        _name(rec, ctx, pair_name, table)
        run.sequences_after(e.name)
        moved = [m["sequence"] + " (" + m["side"] + ")" for m in run.sequences_moved() if e.name in m["by"]]
        if moved:
            rec["sequences_moved"] = moved
        res["objects"].append(rec)
        compared += 1
        log.info("trigger=%s verdict=%s outcomes=%s seconds=%.1f%s", e.name, rec["verdict_text"], rec["outcomes"],
                 rec["seconds"], timeouts.log_text(rec))
    triggers.told_by_parents(res["objects"], plan.entries)
    info["compared"] = compared
    eff = res.setdefault("effects", {"door": True, "max_rows": s.effects_max_rows, "compared": 0, "runs": 0})
    if started:
        eff["sequences_moved"] = run.sequences_moved()
    return compared


def _clock_views(src: Engine, scat: Catalog, other: set) -> set:
    """The source's views that reach a clock or a random value: on Oracle routine by routine through its packages
    (`packages.ClockReach`), elsewhere by the units their texts name (`clock.reaching`)."""
    if src.engine != "oracle":
        return clock.reaching(scat, src.engine)[0]
    cr = packages.clock_reach(scat, other)
    return {k for k in scat.views if cr.view(k)}


def _clock_function(fp: functions.FnPair, src: Engine, scat: Catalog, s_cu: set, other: set, tcat_all: Catalog,
                    t_cu: set, tgt_engine: str = "") -> None:
    """Whether a function is variable by nature (fp.volatile) and the note that says why (fp.clock_note): its source
    text reaches a clock or a random value, read routine by routine on Oracle (a package routine's reading is made when
    its package is read: `packages.select`), or its target text does (PostgreSQL: each function has its own text)."""
    own = without_defaults(fp.src.source)  # every parameter is passed: a default is never evaluated
    if fp.package:
        note = fp.clock_note
    elif src.engine == "oracle":
        note = packages.clock_note(*packages.clock_reach(scat, other).text(own, fp.src.name))
    else:
        note = clock.NOTE if clock.function_reaches(own, s_cu, scat.units, fp.src.name.lower(), src.engine) else ""
    tgt = clock.function_reaches(fp.tgt.source, t_cu, tcat_all.units, fp.tgt.name.lower(), tgt_engine)
    if tgt and not note:
        note = clock.NOTE + "; found in the target's text or a function it calls"
    fp.volatile, fp.clock_note = bool(note), note


def _cause_context(src: Engine, scat: Catalog, s_texts: list, t_texts: list, s_cols: list, t_cols: list) -> dict:
    """What the rules of the cause table read besides the two texts (`causes.r_byte_char_length`,
    `causes.r_scale_rounding`): the character sizes the source declares in its texts and columns, with how each is
    counted, whether the source counts an undeclared size in bytes in a multi-byte character set, and the numeric
    precisions and scales each side declares in its texts and the columns written."""
    return {"source_sizes": lengths.merge_sizes(lengths.column_sizes([(c, src.engine) for c in s_cols]),
                                                lengths.declared_sizes(s_texts[:1], scat),
                                                lengths.declared_sizes(s_texts[1:], scat)),
            "source_bytes_default": getattr(src, "length_semantics", "") == "BYTE" and
            bool(getattr(src, "multibyte", False)),
            "source_numeric": scales.declarations(s_texts + s_cols),
            "target_numeric": scales.declarations(t_texts + t_cols)}


def _trigger_configs(cat: Catalog, trigs: list) -> str:
    """The own settings of the trigger functions of a table's triggers (PostgreSQL), as `_with_config` adds them."""
    names = {getattr(t, "function", "") for t in trigs} - {""}
    return "".join(_with_config("", f) for f in cat.functions if f.name.lower() in names)


def _with_config(text: str, fn: Any) -> str:
    """A routine's text with its own settings (PostgreSQL's SET clause, proconfig: "SET TimeZone=Asia/Kolkata"), as
    the cause rules read it: a setting the routine runs under is part of its behaviour."""
    conf = getattr(fn, "config", None) or []
    return text + "".join("\nSET %s" % c for c in conf)


def _name(rec: dict, ctx: dict, pair_name: str, table: list) -> None:
    if rec["verdict"] not in AGREES:
        rec["causes"] = causes.name_causes(rec, ctx, pair_name, table)
    elif rec.get("type_changes"):
        tc = causes.name_causes(rec, ctx, pair_name, [c for c in table if c.get("rule") == "number_integer_type"])
        if tc:
            rec["type_change_cause"] = tc


def _summarise(res: dict) -> None:
    objs = res["objects"]
    by = collections.defaultdict(collections.Counter)
    for o in objs:
        by[o["kind"]][o["verdict"]] += 1
    not_same = [o for o in objs if o["verdict"] not in AGREES]
    differ = [o for o in objs if o["verdict"] in DIFFERS]
    res["summary"] = {
        "compared": dict(collections.Counter(o["kind"] for o in objs)),
        "verdicts": {k: dict(v) for k, v in by.items()},
        "differ": len(differ),
        "differ_with_cause": sum(bool(o.get("causes")) for o in differ),
        "undefined": sum(o["verdict"] == UNDEFINED for o in objs),
        "cannot_tell": sum(o["verdict"] == CANNOT for o in objs),
        "no_difference": sum(o["verdict"] in AGREES for o in objs),
        "not_same": len(not_same),
        "not_same_with_cause": sum(bool(o.get("causes")) for o in not_same),
        "same_with_type_change": sum(o["verdict"] == SAME and bool(o.get("type_changes")) for o in objs),
        "left_out": dict(collections.Counter(x["kind"] for x in res["left_out"])),
    }
    if res.get("rules_in_force"):  # only with tolerance rules (--accept with [rules])
        res["summary"]["agree_only_under_rules"] = sum(
            o["verdict"] not in DIFFERS and o.get("strict", {}).get("verdict") in DIFFERS for o in objs)
        per: collections.Counter = collections.Counter()
        for o in objs:
            per.update(o.get("agree_only_under") or {})
        res["summary"]["value_pairs_agreeing_only_under"] = {r["rule"]: per.get(r["rule"], 0)
                                                             for r in res["rules_in_force"]}
    # parameters the port narrowed: arguments that could not be given to them (calls not made, not differences)
    res["narrowed_parameters"] = [dict(x, function=o["name"]) for o in sorted(objs, key=lambda o: o["name"])
                                  for x in o.get("narrowed", [])]
    res["summary"]["calls_not_made_argument_does_not_fit"] = sum(o.get("outcomes", {}).get("not_fit", 0)
                                                                 for o in objs)
    # functions that differ where, in the calls made, only calls that pass an empty string differ (Oracle reads '' as
    # NULL): to triage at a glance.
    # Counted in the record's reading (under the rules in force, when there are any); with rules, the strict count too
    res["summary"]["differ_only_with_empty_string"] = sum(
        o["kind"] in ("function", "procedure") and o["verdict"] in DIFFERS and
        bool(o.get("differs_only_with_empty_string"))
        for o in objs)
    if res.get("rules_in_force"):
        res["summary"]["differ_only_with_empty_string_strict"] = sum(
            o["kind"] in ("function", "procedure") and (o.get("strict") or {}).get("verdict") in DIFFERS and
            bool((o.get("strict") or {}).get("differs_only_with_empty_string")) for o in objs)
    # objects that differ where, in the calls made (statements run), only those that pass a number at the edges of
    # the engines' number types differ (L2): engine differences in almost any routine that stores a number, counted
    # apart so that they do not drown the rest; in the record's reading, and with rules the strict count too
    res["summary"]["differ_only_at_number_edges"] = sum(
        o["verdict"] in DIFFERS and bool(o.get("differs_only_at_number_edges")) for o in objs)
    if res.get("rules_in_force"):
        res["summary"]["differ_only_at_number_edges_strict"] = sum(
            (o.get("strict") or {}).get("verdict") in DIFFERS and
            bool((o.get("strict") or {}).get("differs_only_at_number_edges")) for o in objs)
    res["summary"]["calls_set_aside_too_long"] = sum(o.get("outcomes", {}).get("too_long", 0) for o in objs)
    # routines (and tables and events) whose calls kept running out of time, stopped early (`timeouts`)
    res["summary"].update(timeouts.summary(objs))
    # calls of routines that return rows where both sides returned more rows than are read (`MAX_CALL_ROWS`)
    # routines compared by their effects that showed nothing but whether a call raised an error (H1)
    res["summary"]["no_error_one_side"] = sum(o["verdict"] == NO_ERROR_ONE_SIDE for o in objs)
    # routines that read package variables only another routine sets: compared in a fresh session state only (J3)
    res["summary"]["reads_state_set_elsewhere"] = sum(bool(o.get("package_state_read")) for o in objs)
    res["summary"]["calls_not_compared_too_many_rows"] = sum(o.get("outcomes", {}).get("too_many_rows", 0)
                                                             for o in objs)
    # functions CANNOT TELL because every call that could be judged was set aside as too long
    res["summary"]["cannot_tell_too_long"] = sum(functions.cannot_tell_too_long(o) for o in objs)
    res["exit_code"] = 1 if res["summary"]["differ"] else 0
