"""One run over an estate: connect, read both catalogs, make sure the rows are the same, compare every view and
function present on both sides, name causes, and return the run record that the reports are written from."""
from __future__ import annotations

import collections
import datetime as dt
import re
import time
from dataclasses import dataclass, field
from typing import Any

from . import __version__, causes, clock, functions, naming, packages, rows, tolerance, views
from .endpoint import Endpoint
from .engines import Catalog, Engine, connect
from .engines.base import log
from .match import Pairing, pair
from .plsql import without_defaults
from .sources import words
from .verdicts import AGREES, CANNOT, DIFFERS, SAME, UNDECIDED, UNDEFINED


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

    @property
    def rules(self) -> tolerance.Rules | None:
        return self.acceptance.rules if self.acceptance is not None and self.acceptance.rules.active else None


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


def _func_tables(cat: Catalog) -> dict:
    """Tables a function reads, by the words of its source (for engines whose catalog does not record it)."""
    by_name = collections.defaultdict(set)
    for k in cat.tables:
        by_name[k[1]].add(k)
    out = {}
    for f in cat.functions:
        ws = words(f.source)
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
    src_ep.time_zone = tgt_ep.time_zone = s.time_zone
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
    if not res.get("plan_only"):
        from . import signoff
        signoff.finish(res, s)
    return res


def _subset(cat: Catalog, schemas: list[str]) -> Catalog:
    """A PostgreSQL catalog restricted to some of its schemas (units and sources made as the adapter makes them)."""
    keep = {x.lower() for x in schemas}
    out = Catalog(schemas=list(schemas))
    out.tables = {k: v for k, v in cat.tables.items() if k[0] in keep}
    out.views = {k: v for k, v in cat.views.items() if k[0] in keep}
    out.functions = [f for f in cat.functions if f.schema.lower() in keep]
    out.view_deps = {k: v for k, v in cat.view_deps.items() if k[0] in keep}
    out.func_deps = {k: v for k, v in cat.func_deps.items() if k[0] in keep}
    for f in out.functions:
        out.units[f.name.lower()] = out.units.get(f.name.lower(), "") + "\n" + (f.source or "")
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


def _pair_list(tp: Pairing, vp: Pairing, fpp: Pairing | None, scat: Catalog, tcat: Catalog,
               psel: packages.Selection | None) -> list[dict]:
    """Every pair made, with how it was found: source object, target object, how."""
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
    if psel is not None:
        for r in psel.rows:
            if r.get("target"):
                out.append({"kind": "package " + r["kind"], "name": r["name"],
                            "source": "%s(%s)" % (r["source"], ", ".join(r.get("source_parameters", []))),
                            "target": "%s(%s)" % (r["target"], ", ".join(r.get("target_parameters", []))),
                            "how": r["paired_by"]})
    return out


def _unmatched(tp: Pairing, vp: Pairing, fpp: Pairing | None, tcat_all: Catalog,
               psel: packages.Selection | None) -> dict:
    """Objects without a counterpart, on both sides, each with the nearest name on the other side (if any)."""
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
        t_free = sorted({"%s.%s" % (f.schema, f.name) for f in tcat_all.functions if f.kind == "function"
                         and f.key not in taken and f.key not in claimed})
        s_free = list(fpp.source_only)
        for m in fpp.source_only:
            src_only.append({"kind": "function", "name": m, "nearest": naming.nearest(m, t_free)})
        for d, forms in (psel.unmatched if psel is not None else []):
            src_only.append({"kind": "package function", "name": d, "nearest": naming.nearest(d, t_free, forms)})
            s_free.append(d)
        for t in t_free:
            tgt_only.append({"kind": "function", "name": t, "nearest": naming.nearest(t, s_free)})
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
        elif res.get("plan_only"):
            r["plan"] = "paired: compared in a run (plan only, nothing was compared)"
            c["to be compared"] += 1
        else:
            # paired and eligible, yet not run: the reason is the one recorded when it was not chosen
            r["not_run"] = not_run.get(r["name"], "not run in this run")
            c["not selected"] += 1
        routines.append(r)
    return {"naming": psel.packages, "per_package": {k: dict(v) for k, v in sorted(per.items())},
            "routines": routines}


def _run(src: Engine, tgt: Engine, src_ep: Endpoint, tgt_ep: Endpoint, s: Settings, res: dict) -> None:
    for eng in (src, tgt):
        if hasattr(eng, "statement_timeout_s"):
            eng.statement_timeout_s = s.statement_timeout_s  # type: ignore[attr-defined]
    res["source"] = {"endpoint": src_ep.describe(), "engine": src.engine, "version": src.version,
                     "read_only": src.make_read_only(), "session": src.session}
    res["target"] = {"endpoint": tgt_ep.describe(), "engine": tgt.engine, "version": tgt.version,
                     "session": tgt.session}
    s_schemas = src_ep.schemas or src.default_schemas()
    t_schemas = _target_schemas(src, tgt, tgt_ep, s_schemas, s) if s_schemas else []
    if not s_schemas or not t_schemas:
        raise CannotRun("no schema with objects on the %s" % ("source" if not s_schemas else "target"))
    t0 = time.time()
    scat = src.catalog(s_schemas)
    # a schema per package (Ora2Pg): the target's schemas named after a source package hold its functions; they are
    # read for the package functions only, never paired with the source's tables, views or standalone functions
    # (and the schemas the mapping file names for package functions)
    main, pkg_schemas = list(t_schemas), []
    if src.engine == "oracle" and scat.packages and tgt.engine == "postgres" and "functions" in s.objects:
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
    mapping = s.mapping
    smap = mapping.schemas if mapping is not None else {}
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
    # ---- same rows
    t0 = time.time()
    copy_states = {}
    if s.copy_rows:
        if tgt.engine != "postgres":
            raise CannotRun("copying rows is implemented for a PostgreSQL target only")
        copy_states = rows.copy_tables(src, tgt, scat, tcat, tp)
        tcat, tcat_all = _read_target(tgt, main, pkg_schemas)  # unchanged structure; read again for a clean state
    states = rows.verify_tables(src, tgt, scat, tcat, tp)
    for m, cs in copy_states.items():
        if m in states:
            states[m].copied = cs.copied
            if cs.status == "copy failed":
                states[m].note = (states[m].note + "; " if states[m].note else "") + "copy failed: " + cs.note
    res["rows"] = {"mode": "copied from the source, then verified" if s.copy_rows else "verified",
                   "seconds": round(time.time() - t0, 1),
                   "summary": dict(collections.Counter(x.status for x in states.values())),
                   "rows_held_identically": sum(x.rows[0] for x in states.values() if x.status == rows.IDENTICAL),
                   "tables": [x.as_dict() for _, x in sorted(states.items())]}
    ok_tables = {m for m, x in states.items() if x.status == rows.IDENTICAL}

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
                               smap, src.boolean_note)
        return fe, fl, fc, fout["pairing"], psel

    def finish_mapping() -> None:
        if mapping is not None:
            res["mapping"] = {"file": mapping.path, "entries": [e.as_dict() for e in mapping.entries],
                              "not_applied": len(mapping.unmatched())}

    if s.plan_only:
        res["plan_only"] = True  # set first: the package summary below says what a run would do
        fpp = psel = None
        if "functions" in s.objects:
            _, fl, fc, fpp, psel = select_functions()
            res["pairing"]["functions"] = {**fc, "left_out": len(fl)}
            if psel.rows:
                res["pairing"]["package_routines"] = {"public": sum(not r.get("private") for r in psel.rows),
                                                      "paired": sum(bool(r.get("target")) for r in psel.rows),
                                                      "private": sum(bool(r.get("private")) for r in psel.rows)}
                res["packages"] = _package_summary(psel, res)
        res["pairing"]["objects"] = _pair_list(tp, vp, fpp, scat, tcat_all, psel)
        res["unmatched"] = _unmatched(tp, vp, fpp, tcat_all, psel)
        finish_mapping()
        return
    s_ftab, t_ftab = _func_tables(scat), _func_tables(tcat_all)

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

    table = causes.load()
    pair_name = "%s>%s" % (src.engine, tgt.engine)
    fpp = psel = None
    # ---- views
    t0 = time.time()
    if "views" in s.objects:
        for m in vp.source_only:
            res["left_out"].append({"kind": "view", "name": m, "reason": "only on the source"})
        for m in vp.target_only:
            res["left_out"].append({"kind": "view", "name": m, "reason": "only on the target"})
        for m in vp.ambiguous:
            res["left_out"].append({"kind": "view", "name": m, "reason": "the name occurs in more than one schema"})
        s_clock_views = _clock_views(src, scat, s_other())
        t_clock_views = clock.reaching(tcat)[0]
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
            rec = views.compare_view(src, tgt, sv, tv, s.rules, sk in s_clock_views or tk in t_clock_views)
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
    if "functions" in s.objects:
        eligible, left, counts, fpp, psel = select_functions()
        res["functions"] = counts
        for m, why in sorted(left.items()):
            res["left_out"].append({"kind": "function", "name": m, "reason": why})
        res["left_out"] += psel.left_out
        cache: dict = {}
        identical_src = {k for k in scat.tables if tp.index_s.get(k) in ok_tables}
        called = 0
        mm: dict = {"fps": {}, "recs": {}, "kept": {}, "ctx": {}}  # filled only when the model mode is on
        s_cu = clock.reaching(scat)[1] if src.engine != "oracle" else set()
        t_cu = clock.reaching(tcat_all)[1]
        for fp in eligible + psel.eligible:
            if not _chosen("function", fp.name, s, res):
                continue
            fp.rules = s.rules
            _clock_function(fp, src, scat, s_cu, s_other(), tcat_all, t_cu)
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
            keep: dict | None = {} if s.model is not None else None
            rec = functions.check_function(src, tgt, fp, tup, s.call_timeout_s, keep)
            tolerance.mark_strict(rec)
            rec["name"] = fp.name
            if not fp.package and fpp.how.get(fp.name, "same name") != "same name":
                rec["paired_by"] = fpp.how[fp.name]
            ctx = {"source_text": fp.src.source, "target_text": fp.tgt.source, "target_units": set(tcat.units)}
            _name(rec, ctx, pair_name, table)
            res["objects"].append(rec)
            called += 1
            log.info("function=%s verdict=%s outcomes=%s seconds=%.1f", fp.name, rec["verdict_text"],
                     rec["outcomes"], rec["seconds"])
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
        if called:
            t1 = time.time()
            after = rows.verify_tables(src, tgt, scat, tcat, tp, only=ok_tables)
            changed = sorted(m for m in ok_tables if after[m].sums != states[m].sums)
            res["tables_after_calls"] = {"tables": len(ok_tables), "changed": changed,
                                         "seconds": round(time.time() - t1, 1)}
            if changed:
                res["could_not"].append("tables changed during the function calls: %s" % ", ".join(changed[:20]))
        if psel.rows:
            res["packages"] = _package_summary(psel, res)
    res["functions_seconds"] = round(time.time() - t0, 1)
    res["pairing"]["objects"] = _pair_list(tp, vp, fpp, scat, tcat_all, psel)
    res["unmatched"] = _unmatched(tp, vp, fpp, tcat_all, psel)
    finish_mapping()
    _summarise(res)


def _clock_views(src: Engine, scat: Catalog, other: set) -> set:
    """The source's views that reach a clock or a random value: on Oracle routine by routine through its packages
    (`packages.ClockReach`), elsewhere by the units their texts name (`clock.reaching`)."""
    if src.engine != "oracle":
        return clock.reaching(scat)[0]
    cr = packages.clock_reach(scat, other)
    return {k for k in scat.views if cr.view(k)}


def _clock_function(fp: functions.FnPair, src: Engine, scat: Catalog, s_cu: set, other: set, tcat_all: Catalog,
                    t_cu: set) -> None:
    """Whether a function is variable by nature (fp.volatile) and the note that says why (fp.clock_note): its source
    text reaches a clock or a random value, read routine by routine on Oracle (a package routine's reading is made when
    its package is read: `packages.select`), or its target text does (PostgreSQL: each function has its own text)."""
    own = without_defaults(fp.src.source)  # every parameter is passed: a default is never evaluated
    if fp.package:
        note = fp.clock_note
    elif src.engine == "oracle":
        note = packages.clock_note(*packages.clock_reach(scat, other).text(own, fp.src.name))
    else:
        note = clock.NOTE if clock.function_reaches(own, s_cu, scat.units, fp.src.name.lower()) else ""
    tgt = clock.function_reaches(fp.tgt.source, t_cu, tcat_all.units, fp.tgt.name.lower())
    if tgt and not note:
        note = clock.NOTE + "; found in the target's text or a function it calls"
    fp.volatile, fp.clock_note = bool(note), note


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
        o["kind"] == "function" and o["verdict"] in DIFFERS and bool(o.get("differs_only_with_empty_string"))
        for o in objs)
    if res.get("rules_in_force"):
        res["summary"]["differ_only_with_empty_string_strict"] = sum(
            o["kind"] == "function" and (o.get("strict") or {}).get("verdict") in DIFFERS and
            bool((o.get("strict") or {}).get("differs_only_with_empty_string")) for o in objs)
    res["summary"]["calls_set_aside_too_long"] = sum(o.get("outcomes", {}).get("too_long", 0) for o in objs)
    # functions CANNOT TELL because every call that could be judged was set aside as too long
    res["summary"]["cannot_tell_too_long"] = sum(functions.cannot_tell_too_long(o) for o in objs)
    res["exit_code"] = 1 if res["summary"]["differ"] else 0
