"""One run over an estate: connect, read both catalogs, make sure the rows are the same, compare every view and
function present on both sides, name causes, and return the run record that the reports are written from."""
from __future__ import annotations

import collections
import datetime as dt
import re
import time
from dataclasses import dataclass, field
from typing import Any

from . import __version__, causes, functions, rows, views
from .endpoint import Endpoint
from .engines import Catalog, Engine, connect
from .engines.base import log
from .match import match_key, pair
from .sources import words
from .verdicts import AGREES, CANNOT, DIFFERS, SAME, UNDEFINED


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


class CannotRun(Exception):
    """The run could not be made (exit code 2)."""


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _selected(name: str, s: Settings) -> bool:
    if s.only and not any(re.search(p, name, re.I) for p in s.only):
        return False
    return not any(re.search(p, name, re.I) for p in s.exclude)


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
                                        "statement_timeout_s": s.statement_timeout_s},
                           "objects": [], "left_out": [], "could_not": []}
    if s.model is not None:
        res["settings"]["model_mode"] = s.model.describe()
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
    return res


def _run(src: Engine, tgt: Engine, src_ep: Endpoint, tgt_ep: Endpoint, s: Settings, res: dict) -> None:
    for eng in (src, tgt):
        if hasattr(eng, "statement_timeout_s"):
            eng.statement_timeout_s = s.statement_timeout_s  # type: ignore[attr-defined]
    res["source"] = {"endpoint": src_ep.describe(), "engine": src.engine, "version": src.version,
                     "read_only": src.make_read_only()}
    res["target"] = {"endpoint": tgt_ep.describe(), "engine": tgt.engine, "version": tgt.version}
    s_schemas = src_ep.schemas or src.default_schemas()
    t_schemas = tgt_ep.schemas or tgt.default_schemas()
    if not s_schemas or not t_schemas:
        raise CannotRun("no schema with objects on the %s" % ("source" if not s_schemas else "target"))
    t0 = time.time()
    scat, tcat = src.catalog(s_schemas), tgt.catalog(t_schemas)
    res["source"]["schemas"], res["target"]["schemas"] = scat.schemas, tcat.schemas
    res["catalog_seconds"] = round(time.time() - t0, 1)
    tp = pair(list(scat.tables), list(tcat.tables), scat.schemas, tcat.schemas)
    vp = pair(list(scat.views), list(tcat.views), scat.schemas, tcat.schemas)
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
        tcat = tgt.catalog(t_schemas)  # unchanged structure; read again for a clean state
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
    if s.plan_only:
        fe, fl, fc = functions.select(src, tgt, scat, tcat)
        res["pairing"]["functions"] = {**fc, "left_out": len(fl)}
        res["plan_only"] = True
        return
    s_ftab, t_ftab = _func_tables(scat), _func_tables(tcat)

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
            m = match_key(k, tp.by_schema)
            if m not in ok_tables:
                bad.add("%s (%s)" % (m, states[m].status if m in states else "?"))
        return sorted(bad)

    table = causes.load()
    pair_name = "%s>%s" % (src.engine, tgt.engine)
    # ---- views
    t0 = time.time()
    if "views" in s.objects:
        for m in vp.source_only:
            res["left_out"].append({"kind": "view", "name": m, "reason": "only on the source"})
        for m in vp.target_only:
            res["left_out"].append({"kind": "view", "name": m, "reason": "only on the target"})
        for m in vp.ambiguous:
            res["left_out"].append({"kind": "view", "name": m, "reason": "the name occurs in more than one schema"})
        for m, (sk, tk) in sorted(vp.pairs.items()):
            if not _selected(m, s):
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
            rec = views.compare_view(src, tgt, sv, tv)
            rec["name"] = m
            ctx = {"source_text": sv.text, "target_text": tv.text, "target_units": set(tcat.units)}
            _name(rec, ctx, pair_name, table)
            res["objects"].append(rec)
            log.info("view=%s verdict=%s rows=%s seconds=%.1f", m, rec["verdict_text"], rec.get("rows"),
                     rec["seconds"])
    res["views_seconds"] = round(time.time() - t0, 1)
    # ---- functions
    t0 = time.time()
    if "functions" in s.objects:
        eligible, left, counts = functions.select(src, tgt, scat, tcat)
        res["functions"] = counts
        for m, why in sorted(left.items()):
            res["left_out"].append({"kind": "function", "name": m, "reason": why})
        cache: dict = {}
        identical_src = {k for k in scat.tables if match_key(k, tp.by_schema) in ok_tables}
        called = 0
        mm: dict = {"fps": {}, "recs": {}, "kept": {}, "ctx": {}}  # filled only when the model mode is on
        for fp in eligible:
            if not _selected(fp.name, s):
                continue
            extra = {("s", k) for k in s_ftab.get(fp.src.key, set())} | {("t", k) for k in
                                                                         t_ftab.get(fp.tgt.key, set())}
            bad = bad_tables(fp.src.key, fp.tgt.key, extra)
            if bad:
                res["left_out"].append({"kind": "function", "name": fp.name, "reason": "reads tables whose rows are "
                                        "not the same on both sides: %s" % ", ".join(bad[:10])})
                continue
            tup = functions.build_tuples(src, scat, identical_src, fp, cache)
            keep: dict | None = {} if s.model is not None else None
            rec = functions.check_function(src, tgt, fp, tup, s.call_timeout_s, keep)
            rec["name"] = fp.name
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
    res["functions_seconds"] = round(time.time() - t0, 1)
    _summarise(res)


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
    res["exit_code"] = 1 if res["summary"]["differ"] else 0
