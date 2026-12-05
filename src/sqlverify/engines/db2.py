"""Db2 for Linux, UNIX and Windows adapter (ibm_db), as a source.

Session: client code page 1208 (UTF-8), autocommit, a query timeout. Column types come from the driver's
description (DECIMAL with its precision and scale, a SMALLINT of precision 1 as BOOLEAN). DECIMAL and DECFLOAT are
read as exact decimals, REAL at 32 bits.
"""
from __future__ import annotations

import datetime as dt
import decimal
import os
import re
from collections.abc import Iterator
from typing import Any

from ..kinds import kind
from ..values import canon, dec_text, f32, plain_text
from .base import Catalog, Column, Engine, Function, Param, Result, Table, View, log

os.environ.setdefault("DB2CODEPAGE", "1208")
LOST = ("SQL30081N", "SQL1224N", "SQL30108N", "SQLSTATE=08001", "SQLSTATE=40003")


def _err(e: Exception) -> str:
    msg = " ".join(str(e).split())
    m = re.search(r"\b(SQL\d+[NWC])\b", msg)
    return "%s: %s" % (m.group(1) if m else type(e).__name__, msg[:400])


def type_name(ft: str, prec: int, scale: int) -> str:
    ft = str(ft).lower()
    if ft == "int":
        return {1: "boolean", 5: "smallint"}.get(prec, "integer")
    if ft in ("bigint", "smallint"):
        return ft
    if ft == "real":
        return {7: "real", 15: "double"}.get(prec, "decfloat(%d)" % prec)
    if ft == "decimal":
        return "decimal(%d,%d)" % (prec, scale)
    if ft == "string":
        return "varchar(%d)" % prec
    if ft == "timestamp":
        return "timestamp(%d)" % scale
    return ft


def db2_canon(v: Any, typ: str) -> Any:
    if v is None:
        return None
    if typ.startswith(("decimal", "decfloat")) and not isinstance(v, float):
        try:
            d = decimal.Decimal(str(v))
        except decimal.InvalidOperation:
            return str(v)
        if d.is_nan():
            return "NaN"
        if d.is_infinite():
            return "Inf" if d > 0 else "-Inf"
        return {"dec": dec_text(d)}
    if typ == "real" and isinstance(v, float):
        return canon(f32(v))
    if typ == "boolean":
        return bool(v)
    if isinstance(v, dt.time):
        return "T:" + v.isoformat(timespec="microseconds").rstrip("0").rstrip(".")
    return canon(v)


class Db2Engine(Engine):
    engine = "db2"
    dialect = "postgres"  # sqlglot has no Db2 dialect; call sites are read with PostgreSQL's parser
    timeout_s = 120

    def open(self) -> None:
        import ibm_db
        self.db = ibm_db
        ep = self.ep
        cs = "DATABASE=%s;HOSTNAME=%s;PORT=%d;PROTOCOL=TCPIP;UID=%s;PWD=%s;QueryTimeout=%d;" % (
            ep.database, ep.host, ep.port, ep.user, ep.password, self.timeout_s)
        try:
            self.con = ibm_db.connect(cs, "", "")
        except Exception as e:
            raise ConnectionError("Db2 %s: %s" % (ep.describe(), _err(e))) from e
        ibm_db.autocommit(self.con, ibm_db.SQL_AUTOCOMMIT_ON)
        si = ibm_db.server_info(self.con)
        self.version = "IBM Db2 %s, database %s" % (si.DBMS_VER, ep.database)

    def close(self) -> None:
        if getattr(self, "con", None) is not None:
            self.db.close(self.con)
            self.con = None

    def _execute(self, sql: str) -> Result:
        db = self.db
        try:
            st = db.exec_immediate(self.con, sql)
            n = db.num_fields(st)
            if not n:
                return Result()
            cols = [(db.field_name(st, i), type_name(db.field_type(st, i), db.field_precision(st, i),
                                                     db.field_scale(st, i))) for i in range(n)]
            rows = []
            r = db.fetch_tuple(st)
            while r:
                rows.append([db2_canon(v, cols[j][1]) for j, v in enumerate(r)])
                r = db.fetch_tuple(st)
            db.free_stmt(st)
            return Result(cols, rows)
        except Exception as e:  # an engine error is a result of the statement
            msg = _err(e)
            limit = "connection lost: " + msg[:200] if any(k in msg for k in LOST) else (
                "time limit" if "SQL0952N" in msg else "")
            return Result(error=msg, limit=limit)

    def run(self, sql: str) -> Result:
        r = self._execute(sql)
        if r.limit.startswith("connection lost"):
            self.open()
            r = self._execute(sql)
        return r

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        self.db.autocommit(self.con, self.db.SQL_AUTOCOMMIT_OFF)
        try:
            r = self._execute(sql)
        finally:
            try:
                self.db.rollback(self.con)
                self.db.autocommit(self.con, self.db.SQL_AUTOCOMMIT_ON)
            except Exception as e:  # the connection broke: reopened
                log.warning("rollback failed, reconnecting: %s", e)
                self.open()
        return r

    def stream(self, sql: str, batch: int = 5000) -> Iterator[list]:
        db = self.db
        st = db.exec_immediate(self.con, sql)
        types = [type_name(db.field_type(st, i), db.field_precision(st, i), db.field_scale(st, i))
                 for i in range(db.num_fields(st))]
        r = db.fetch_tuple(st)
        while r:
            yield [db2_canon(v, t) for v, t in zip(r, types)]
            r = db.fetch_tuple(st)
        db.free_stmt(st)

    def raw_stream(self, sql: str, batch: int = 5000) -> Iterator[list]:
        db = self.db
        st = db.exec_immediate(self.con, sql)
        r = db.fetch_tuple(st)
        while r:
            yield list(r)
            r = db.fetch_tuple(st)
        db.free_stmt(st)

    def default_schemas(self) -> list[str]:
        return [self.ep.user.upper()]

    def catalog(self, schemas: list[str]) -> Catalog:
        schemas = [s.upper() if s == s.lower() else s for s in schemas]
        cat = Catalog(schemas=schemas)
        sin = "(%s)" % ", ".join(self.string_literal(s) for s in schemas)
        r = self.run("SELECT c.tabschema, c.tabname, c.colname, c.typename, c.length, c.scale, c.generated FROM "
                     "syscat.columns c JOIN syscat.tables t ON t.tabschema = c.tabschema AND t.tabname = c.tabname "
                     "WHERE t.type = 'T' AND c.tabschema IN %s ORDER BY c.tabschema, c.tabname, c.colno" % sin)
        _need(r)
        for sch, tab, col, typ, ln, sc, gen in r.rows:
            typ = typ.strip()
            if typ in ("VARCHAR", "CHARACTER", "VARGRAPHIC", "GRAPHIC"):
                typ = "%s(%s)" % (typ, ln)
            elif typ == "DECIMAL":
                typ = "DECIMAL(%s,%s)" % (ln, sc)
            t = cat.tables.setdefault((sch.strip().lower(), tab.lower()), Table(sch.strip(), tab))
            t.columns.append(Column(col, typ, (gen or "").strip() == "A"))
        r = self.run("SELECT v.viewschema, v.viewname, v.text, v.valid FROM syscat.views v WHERE v.viewschema IN %s"
                     % sin)
        _need(r)
        for sch, name, text, valid in r.rows:
            cat.views[(sch.strip().lower(), name.lower())] = View(sch.strip(), name, text or "", "view",
                                                                  valid == "Y", valid)
        r = self.run("SELECT tabschema, tabname, bschema, bname, btype FROM syscat.tabdep WHERE tabschema IN %s" % sin)
        _need(r)
        for s, n, bs, bn, bt in r.rows:
            ref = ("function", "%s.%s" % (bs.strip().lower(), bn.lower())) if bt.strip() == "F" else \
                (bs.strip().lower(), bn.lower())
            cat.view_deps.setdefault((s.strip().lower(), n.lower()), set()).add(ref)
        r = self.run("SELECT routineschema, routinename, specificname, routinetype, text, valid, "
                     "COALESCE(functiontype, ' ') FROM syscat.routines WHERE routineschema IN %s" % sin)
        _need(r)
        routines = r.rows
        r = self.run("SELECT routineschema, specificname, ordinal, parmname, typename, rowtype, length, scale FROM "
                     "syscat.routineparms WHERE routineschema IN %s ORDER BY 1, 2, ordinal" % sin)
        _need(r)
        parms: dict[tuple, list] = {}
        for sch, spec, ordn, pn, tn, rt, ln, sc in r.rows:
            tn = tn.strip()
            if tn in ("VARCHAR", "CHARACTER", "VARGRAPHIC", "GRAPHIC"):
                tn = "%s(%s)" % (tn, ln)
            elif tn == "DECIMAL":
                tn = "DECIMAL(%s,%s)" % (ln, sc)
            parms.setdefault((sch.strip(), spec), []).append((ordn, pn, tn, rt))
        for sch, name, spec, rtype, text, valid, ftype in routines:
            cat.sources.append((name.lower(), "FUNCTION" if rtype == "F" else "PROCEDURE", text or ""))
            cat.units[name.lower()] = cat.units.get(name.lower(), "") + "\n" + (text or "")
            if rtype != "F":
                continue
            ps = parms.get((sch.strip(), spec), [])
            ret = [p for p in ps if p[3] in ("C", "R")]
            params = [Param((p[1] or "").lower(), p[2], "IN" if p[3] == "P" else "OUT") for p in ps
                      if p[3] in ("P", "O", "B")]
            cat.functions.append(Function(sch.strip(), name, params, ret[0][2] if ret else "", text or "", "sql",
                                          valid != "N", ftype.strip() == "T", spec))
        return cat

    def plan_variants(self) -> list[tuple[str, list[str], str, list[str]]]:
        return [("query optimization class 0", ["SET CURRENT QUERY OPTIMIZATION = 0"], "",
                 ["SET CURRENT QUERY OPTIMIZATION = 5"]),
                ("query optimization class 9", ["SET CURRENT QUERY OPTIMIZATION = 9"], "",
                 ["SET CURRENT QUERY OPTIMIZATION = 5"])]

    def literal(self, value: Any, param: Param) -> str:
        if value is None:
            return "CAST(NULL AS %s)" % param.type
        k = kind(param.type)
        s = plain_text(value)
        if k == "number" and re.fullmatch(r"-?\d+(\.\d+)?|-?\.\d+", s):
            return "CAST(%s AS %s)" % (s, param.type)
        return "CAST(%s AS %s)" % (self.string_literal(s), param.type)

    def call_sql(self, fn: Function, args: list) -> str:
        return "SELECT %s(%s) FROM sysibm.sysdummy1" % (self.qname(fn.schema, fn.name), ", ".join(
            self.literal(v, p) for v, p in zip(args, fn.params)))


def _need(r: Result) -> None:
    if not r.ok:
        raise RuntimeError("catalog query failed: %s" % r.error)
