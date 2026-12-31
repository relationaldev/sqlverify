"""Same rows on both sides: verified per table by row count and checksum, or copied from the source first.

A table pair is compared over the columns both sides hold (names ignoring case). Its stored columns must agree: a
column one side stores and the other lacks makes the pair "columns differ" (a column the source computes and the
target lacks is not data and is ignored; one the source computes and the target stores is compared). The checksum is
the sum, modulo 2^256, of the SHA-256 of every row in comparison form (exact numbers by value, a date as the timestamp
at its midnight), so it does not depend on row order. Every value is read through the adapters, never cast in SQL.

Copying (only into a PostgreSQL target): every target table of a pair whose stored columns agree is emptied in one
TRUNCATE (with DELETE when a table that is not copied references one of them by a foreign key), then filled with COPY from the source's rows, triggers and foreign keys not fired
(session_replication_role = replica); materialized views of the target schemas are refreshed and the copied tables
analysed. Then every table is verified as above.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Any

from .compare import normalize, row_key, type_family
from .engines.base import Catalog, Column, Engine, Table, log
from .match import Pairing

IDENTICAL = "identical"


@dataclass
class TableState:
    name: str
    source: tuple | None = None
    target: tuple | None = None
    status: str = ""
    columns: list = field(default_factory=list)  # common column names (source spelling)
    note: str = ""
    rows: list = field(default_factory=list)  # [source count, target count]
    seconds: float = 0.0
    copied: int | None = None
    sums: list = field(default_factory=list)  # [(count, checksum) source, (count, checksum) target]

    def as_dict(self) -> dict[str, Any]:
        d = {"table": self.name, "status": self.status, "rows": self.rows, "seconds": round(self.seconds, 2)}
        if self.note:
            d["note"] = self.note
        if self.copied is not None:
            d["rows_copied"] = self.copied
        return d


def _columns(st: Table, tt: Table) -> tuple[list[Column], list[Column], str]:
    """(source columns, target columns) both hold, in one order, and a note on the stored columns that differ."""
    tmap = {c.name.lower(): c for c in tt.columns}
    smap = {c.name.lower(): c for c in st.columns}
    common = sorted(set(smap) & set(tmap))
    s_only = [smap[c].name for c in sorted(set(smap) - set(tmap)) if not smap[c].computed]
    t_only = [tmap[c].name for c in sorted(set(tmap) - set(smap)) if not tmap[c].computed]
    note = ""
    if s_only or t_only:
        note = "stored columns differ: source only %s; target only %s" % (s_only, t_only)
    return [smap[c] for c in common], [tmap[c] for c in common], note


def _not_read(src: Engine, scat: Catalog, key: tuple) -> str:
    """Why a table is not read: a column of it (Oracle), a row policy or an operator of a type (PostgreSQL) runs code
    that must not run ('' otherwise)."""
    if src.engine == "postgres":
        from .pg_builtins import table_runs
        why = table_runs(scat, key)
        return "not read: %s" % why if why else ""
    if src.engine != "oracle":
        return ""
    from .packages import views_that_run
    why = views_that_run(scat).get(key[1], "")
    return "not read: %s" % why.split(", which ", 1)[-1] if why else ""


def writes_run(tcat: Catalog, key: tuple) -> str:
    """Why no row is written into a table of a PostgreSQL target: a place of it runs code that must not run."""
    from .pg_builtins import Resolver
    return "; ".join(Resolver(tcat, target=True).on_write(key))


def checksum(eng: Engine, t: Table, cols: list[Column], as_text: set[str]) -> tuple[int, str]:
    sql = eng.select_columns(t.schema, t.name, cols, as_text)
    total, n = 0, 0
    for row in eng.stream(sql):
        h = hashlib.sha256(row_key([normalize(v) for v in row]).encode("utf-8")).digest()
        total = (total + int.from_bytes(h, "big")) % (1 << 256)
        n += 1
    return n, "%064x" % total


def _as_text(sc: list[Column], tc: list[Column]) -> tuple[set, set]:
    """Columns read through their text form: a SQL Server CLR value held as text on the other side."""
    s_txt = {s.name for s, t in zip(sc, tc) if type_family(t.type) == "text"}
    t_txt = {t.name for s, t in zip(sc, tc) if type_family(s.type) == "text"}
    return s_txt, t_txt


def verify_tables(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, tp: Pairing,
                  only: set | None = None) -> dict[str, TableState]:
    """Every table pair verified (or only those named in `only`)."""
    out: dict[str, TableState] = {}
    if only is not None:
        tp = Pairing(tp.by_schema, {m: v for m, v in tp.pairs.items() if m in only})
    for m in tp.source_only:
        out[m] = TableState(m, status="source only")
    for m in tp.target_only:
        out[m] = TableState(m, status="target only")
    for m in tp.ambiguous:
        out[m] = TableState(m, status="ambiguous name")
    for m, (sk, tk) in sorted(tp.pairs.items()):
        t0 = time.time()
        st, tt = scat.tables[sk], tcat.tables[tk]
        sc, tc, note = _columns(st, tt)
        ts = TableState(m, sk, tk, columns=[c.name for c in sc], note=note)
        out[m] = ts
        if note:
            ts.status = "columns differ"
            continue
        ts.note = _not_read(src, scat, sk) or _not_read(tgt, tcat, tk)
        if ts.note:
            ts.status = "read failed"
            continue
        s_txt, t_txt = _as_text(sc, tc)
        try:
            a = checksum(src, st, sc, s_txt)
            b = checksum(tgt, tt, tc, t_txt)
        except Exception as e:  # recorded: the table cannot be verified, its dependants are left out
            ts.status = "read failed"
            ts.note = "%s: %s" % (type(e).__name__, " ".join(str(e).split())[:300])
            log.warning("table %s: %s", m, ts.note)
            continue
        ts.rows = [a[0], b[0]]
        ts.sums = [a, b]
        ts.status = IDENTICAL if a == b else "rows differ"
        ts.seconds = time.time() - t0
    return out


def copy_tables(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, tp: Pairing) -> dict[str, TableState]:
    """Copy the source's rows into the target's tables (PostgreSQL target only). Returns the copy's states; the
    caller verifies every table afterwards."""
    if tgt.engine != "postgres":
        raise ValueError("copying rows is implemented for a PostgreSQL target only")
    conn = tgt.conn  # type: ignore[attr-defined]
    plan = []
    out: dict[str, TableState] = {}
    for m, (sk, tk) in sorted(tp.pairs.items()):
        st, tt = scat.tables[sk], tcat.tables[tk]
        sc, tc, note = _columns(st, tt)
        if note:
            out[m] = TableState(m, sk, tk, status="columns differ", note=note)
            continue
        note = _not_read(src, scat, sk)
        if note:
            out[m] = TableState(m, sk, tk, status="read failed", note=note)
            continue
        ran = writes_run(tcat, tk)  # a CHECK, an index or a type of the target's table
        if ran:
            out[m] = TableState(m, sk, tk, status="copy failed", note="not copied: %s" % ran)
            continue
        tc_stored = [(s, t) for s, t in zip(sc, tc) if not t.computed]
        plan.append((m, st, tt, [s for s, _ in tc_stored], [t for _, t in tc_stored]))
    if plan:  # nothing has been changed yet
        r = tgt.run("SELECT i.inhparent::regclass::text, i.inhrelid::regclass::text FROM pg_inherits i JOIN pg_class k ON "
                    "k.oid = i.inhrelid JOIN pg_class c ON c.oid = i.inhparent JOIN pg_namespace n ON n.oid = c.relnamespace WHERE "
                    "NOT k.relispartition AND k.relkind IN ('r', 'f') AND (n.nspname, c.relname) IN (%s) ORDER BY 1, 2" % ", ".join(
                        "(%s, %s)" % (tgt.string_literal(tt.schema), tgt.string_literal(tt.name)) for _, _, tt, _, _ in plan))
        if r.error or r.rows:
            raise ValueError("--copy-rows: %s; nothing was changed" % (r.error or (
                "from the target's table %s the table %s inherits, whose rows would be deleted with it; copy the rows yourself"
                % tuple(r.rows[0]))))
        r = tgt.run("WITH RECURSIVE t(oid) AS (SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = "
                    "c.relnamespace WHERE (n.nspname, c.relname) IN (%s) UNION SELECT i.inhrelid FROM pg_inherits i "
                    "JOIN t ON t.oid = i.inhparent) SELECT 'trigger ' || g.tgname, g.tgrelid::regclass::text FROM pg_trigger g "
                    "JOIN t ON t.oid = g.tgrelid WHERE g.tgenabled IN ('A', 'R') UNION ALL SELECT 'rule ' || w.rulename, "
                    "w.ev_class::regclass::text FROM pg_rewrite w JOIN t ON t.oid = w.ev_class WHERE w.ev_enabled IN ('A', 'R') "
                    "ORDER BY 2, 1" % ", ".join(
                        "(%s, %s)" % (tgt.string_literal(tt.schema), tgt.string_literal(tt.name))
                        for _, _, tt, _, _ in plan))
        if r.error or r.rows:
            raise ValueError("--copy-rows: %s; nothing was changed" % (r.error or (
                "the %s on the target's table %s is set to ENABLE ALWAYS or ENABLE REPLICA and would fire for the rows copied; "
                "disable it during the copy, or copy the rows yourself" % tuple(r.rows[0]))))
    r = tgt.run("SELECT schemaname, matviewname FROM pg_matviews WHERE schemaname IN (%s)" % ", ".join(
        tgt.string_literal(s) for s in tcat.schemas))
    if r.error:
        raise ValueError("--copy-rows: %s; nothing was changed" % r.error)
    ev = tgt.run("SELECT evtname, evtevent FROM pg_event_trigger WHERE evtenabled IN ('O', 'A') AND (evttags IS NULL OR "
                 "'REFRESH MATERIALIZED VIEW' = ANY (evttags)) AND evtevent IN ('ddl_command_start', 'ddl_command_end') ORDER BY 1")
    if ev.error or r.rows and ev.rows:
        raise ValueError("--copy-rows: %s; nothing was changed" % (ev.error or (
            "the event trigger %s (%s) of the target would fire when a materialized view is refreshed; disable it during the copy, or "
            "copy the rows yourself" % tuple(ev.rows[0]))))
    from .pg_builtins import stored_that_run
    stored, runs, kept = r.rows, stored_that_run(tcat), set()
    for sch, mv in stored:
        why = runs.get((sch.lower(), mv.lower())) or writes_run(tcat, (sch.lower(), mv.lower()))
        if why:
            kept.add((sch, mv))
            log.warning("--copy-rows: the materialized view %s.%s will not be refreshed, since it runs code that must not run: "
                        "%s", sch, mv, why[:300])
    try:
        conn.execute("SET session_replication_role = replica")
    except Exception as e:  # noqa: BLE001 (the right is missing)
        raise ValueError("--copy-rows: this account may not set session_replication_role, which keeps the target's triggers from firing "
                         "(%s): connect as a superuser or, on PostgreSQL 15 and later, GRANT SET ON PARAMETER session_replication_role TO "
                         "the account; nothing was changed" % str(e).strip().split("\n")[0]) from e
    path = tgt.application_path()  # type: ignore[attr-defined]  # a CHECK, a default or a type of the tables runs under it
    path.__enter__()
    try:
        if plan:
            names = [tgt.qname(tt.schema, tt.name) for _, _, tt, _, _ in plan]
            try:
                conn.execute("TRUNCATE %s" % ", ".join(names))
            except Exception as e:  # noqa: BLE001 (checked: only a foreign key from a table not copied is handled)
                # 0A000: a table that is not copied (its columns differ, or it exists on the target only) references
                # one of these by a foreign key, so TRUNCATE refuses; DELETE empties only the tables copied
                # (foreign keys are not checked under session_replication_role = replica)
                if getattr(getattr(e, "diag", None), "sqlstate", None) != "0A000" and \
                        getattr(e, "sqlstate", None) != "0A000":
                    raise
                log.warning("TRUNCATE refused (%s); the tables are emptied with DELETE",
                            " ".join(str(e).split())[:200])
                for n in names:
                    conn.execute("DELETE FROM %s" % n)
        for m, st, tt, scols, tcols in plan:
            t0 = time.time()
            ts = TableState(m, st.key, tt.key)
            out[m] = ts
            s_txt, _ = _as_text(scols, tcols)
            n = 0
            try:
                with conn.cursor() as cur:
                    with cur.copy("COPY %s (%s) FROM STDIN" % (tgt.qname(tt.schema, tt.name), ", ".join(
                            tgt.quote(c.name) for c in tcols))) as cp:
                        for row in src.raw_stream(src.select_columns(st.schema, st.name, scols, s_txt)):
                            cp.write_row(row)
                            n += 1
                ts.copied = n
                ts.status = "copied"
            except Exception as e:  # recorded: the table stays empty on the target and will not verify
                ts.status = "copy failed"
                ts.note = "%s: %s" % (type(e).__name__, " ".join(str(e).split())[:300])
                log.warning("copy %s: %s", m, ts.note)
            ts.seconds = time.time() - t0
            log.info("copied table=%s rows=%s seconds=%.1f", m, n, ts.seconds)
    finally:
        path.__exit__(None, None, None)
        conn.execute("SET session_replication_role = origin")
    for sch, mv in stored:
        if (sch, mv) in kept:
            continue
        rr = tgt.run("REFRESH MATERIALIZED VIEW %s" % tgt.qname(sch, mv))
        if rr.error:
            log.warning("refresh %s.%s: %s", sch, mv, rr.error)
    for m, st, tt, _, _ in plan:
        tgt.run("ANALYZE %s" % tgt.qname(tt.schema, tt.name))
    return out


def tables_read(key: tuple, deps: dict, func_deps: dict, func_tables: dict, seen: set | None = None) -> set:
    """Every table key an object reads, through views and functions, from one catalog's dependencies."""
    seen = seen if seen is not None else set()
    out = set()
    for ref in deps.get(key, set()) | func_deps.get(key, set()):
        if ref in seen:
            continue
        seen.add(ref)
        if ref[0] == "function":
            sch, _, name = ref[1].partition(".")
            out |= func_tables.get((sch, name), set())
            out |= tables_read((sch, name), deps, func_deps, func_tables, seen)
        else:
            out.add(ref)
            out |= tables_read(ref, deps, func_deps, func_tables, seen)
    return out
