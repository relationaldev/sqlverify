"""SQL Server adapter (pymssql, TDS 7.4).

Session: the ANSI settings of SQL Server Management Studio (SET_OPTIONS), us_english, DATEFIRST 7, DATEFORMAT mdy.
Column types come from sp_describe_first_result_set (the driver's own description names only broad families).
BIT is read as a boolean, MONEY and SMALLMONEY as exact decimals, UNIQUEIDENTIFIER as lower-case text, FLOAT as a
64-bit float (reported as double precision), REAL at 32 bits. hierarchyid, geography and geometry values are read
through their text form (the driver cannot read them).
"""
from __future__ import annotations

import datetime as dt
import decimal
import re
import uuid
from collections.abc import Iterator
from typing import Any

from ..kinds import kind
from ..values import canon, dec_text, f32, plain_text, ts_text
from .base import Catalog, Column, Engine, Function, Param, Result, Table, View, log

SET_OPTIONS = ("SET ANSI_NULLS ON; SET ANSI_WARNINGS ON; SET ANSI_PADDING ON; SET ARITHABORT ON; "
               "SET CONCAT_NULL_YIELDS_NULL ON; SET QUOTED_IDENTIFIER ON; SET NUMERIC_ROUNDABORT OFF; "
               "SET ANSI_NULL_DFLT_ON ON; SET LANGUAGE us_english; SET DATEFIRST 7; SET DATEFORMAT mdy; "
               "SET IMPLICIT_TRANSACTIONS OFF")
LOST = ("DBPROCESS is dead", "Adaptive Server connection failed", "Connection reset", "not connected",
        "Write to the server failed", "Read from the server failed", "20047", "20006")
CLR_TYPES = ("hierarchyid", "geography", "geometry")


def _err(e: Exception) -> str:
    args = getattr(e, "args", ())
    if args and isinstance(args[0], int):
        raw = args[1] if len(args) > 1 else b""
        msg = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        msg = re.sub(r"DB-Lib error message \d+, severity \d+:.*", "", msg, flags=re.S).strip()
        return "Msg %s: %s" % (args[0], " ".join(msg.split())[:400])
    return "%s: %s" % (type(e).__name__, " ".join(str(e).split())[:400])


def _base(t: str) -> str:
    return re.split(r"[ (]", str(t).lower().strip(), maxsplit=1)[0]


def reported(t: str) -> str:
    b = _base(t)
    if b == "float":
        m = re.search(r"\((\d+)\)", t)
        return "real" if m and int(m.group(1)) <= 24 else "double precision"
    return t


def ms_canon(v: Any, typ: str) -> Any:
    if v is None:
        return None
    b = _base(typ)
    if b == "bit" or isinstance(v, bool):
        return bool(v)
    if isinstance(v, uuid.UUID):
        return str(v)
    if b == "uniqueidentifier" and isinstance(v, (bytes, bytearray)) and len(v) == 16:
        return str(uuid.UUID(bytes_le=bytes(v)))
    if b == "uniqueidentifier" and isinstance(v, str):
        return v.lower()
    if isinstance(v, decimal.Decimal):
        return "NaN" if v.is_nan() else {"dec": dec_text(v)}
    if b == "real":
        return canon(f32(float(v)))
    if b == "datetimeoffset" and isinstance(v, dt.datetime) and v.tzinfo is None:
        return "TSZ:" + canon(v)[3:]
    if b == "date" and isinstance(v, dt.datetime):
        return canon(v.date())
    if b in ("datetime", "datetime2", "smalldatetime") and isinstance(v, str):
        return ts_text(v)
    if b == "time" and isinstance(v, str):
        s = v.strip()
        return "T:" + (s.rstrip("0").rstrip(".") if "." in s else s)
    if b == "date" and isinstance(v, str):
        return "D:" + v.strip()
    return canon(v)


class MSSQLEngine(Engine):
    engine = "mssql"
    dialect = "tsql"
    timeout_s = 120

    def open(self) -> None:
        import pymssql
        ep = self.ep
        try:
            self.con = pymssql.connect(server=ep.host, port=ep.port, user=ep.user, password=ep.password,
                                       database=ep.database or "master", charset="UTF-8", autocommit=True,
                                       login_timeout=30, timeout=self.timeout_s, tds_version="7.4")
        except Exception as e:
            raise ConnectionError("SQL Server %s: %s" % (ep.describe(), _err(e))) from e
        cur = self.con.cursor()
        cur.execute(SET_OPTIONS)
        cur.close()
        r = self.run("SELECT CAST(SERVERPROPERTY('ProductVersion') AS VARCHAR(40)), CAST(SERVERPROPERTY('Edition') "
                     "AS VARCHAR(100)), CAST(DATABASEPROPERTYEX(DB_NAME(), 'Collation') AS VARCHAR(100)), "
                     "(SELECT compatibility_level FROM sys.databases WHERE name = DB_NAME())")
        if r.ok and r.rows:
            pv, ed, coll, compat = r.rows[0]
            self.version = "Microsoft SQL Server %s, %s; database collation %s, compatibility level %s" % (
                pv, ed, coll, compat)

    def close(self) -> None:
        con = getattr(self, "con", None)
        if con is not None:
            con.close()
            self.con = None

    def quote(self, name: str) -> str:
        return "[%s]" % name.replace("]", "]]")

    def string_literal(self, s: str) -> str:
        return "N'" + s.replace("'", "''") + "'"

    identity_sql = "SELECT CAST(SERVERPROPERTY('ServerName') AS VARCHAR(256)), DB_NAME()"

    def describe(self, sql: str) -> list | None:
        cur = self.con.cursor()
        try:
            cur.execute("EXEC sp_describe_first_result_set @tsql = N'%s'" % sql.replace("'", "''"))
            rows = cur.fetchall()
            names = [d[0] for d in cur.description]
            out = []
            for r in rows:
                rec = dict(zip(names, r))
                if rec.get("is_hidden"):
                    continue
                out.append((rec.get("name") or "", (rec.get("system_type_name") or rec.get("user_type_name") or
                                                    "").lower()))
            return out
        except Exception as e:  # a statement the procedure cannot describe
            log.debug("describe failed: %s", e)
            return None
        finally:
            cur.close()

    # ---- running
    def _execute(self, sql: str) -> Result:
        sql = sql.strip().rstrip(";").strip()
        types = self.describe(sql) if re.match(r"(?is)^\s*(select|with)\b", sql) else None
        cur = None
        try:
            cur = self.con.cursor()
            cur.execute(sql)
            if cur.description is None:
                return Result()
            names = [d[0] for d in cur.description]
            if types is None or len(types) != len(names):
                types = [(n, "sql_variant") for n in names]
            cols = [(n or "", reported(t)) for n, (_, t) in zip(names, types)]
            rows = [[ms_canon(v, cols[j][1]) for j, v in enumerate(r)] for r in cur.fetchall()]
            return Result(cols, rows)
        except Exception as e:  # an engine error is a result of the statement
            msg = _err(e)
            limit = "connection lost: " + msg[:200] if any(k in msg for k in LOST) else ""
            if "timeout" in msg.lower() or "20003" in msg:
                limit = "time limit"
            return Result(error=msg, limit=limit)
        finally:
            if cur is not None:
                try:
                    cur.close()
                except Exception as e:  # a cursor of a broken connection
                    log.debug("cursor close: %s", e)

    def run(self, sql: str) -> Result:
        r = self._execute(sql)
        if r.limit:
            self.close()
            self.open()
            if r.limit.startswith("connection lost"):
                r = self._execute(sql)
        return r

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        self.con.autocommit(False)
        try:
            r = self._execute(sql)
        finally:
            try:
                self.con.rollback()
                self.con.autocommit(True)
            except Exception as e:  # the connection broke: reopened
                log.warning("rollback failed, reconnecting: %s", e)
                self.close()
                self.open()
        return r

    def stream(self, sql: str, batch: int = 5000) -> Iterator[list]:
        types = self.describe(sql) or []
        cur = self.con.cursor()
        try:
            cur.execute(sql)
            tl = [reported(t) for _, t in types] if len(types) == len(cur.description) else \
                ["sql_variant"] * len(cur.description)
            while True:
                rows = cur.fetchmany(batch)
                if not rows:
                    break
                for r in rows:
                    yield [ms_canon(v, t) for v, t in zip(r, tl)]
        finally:
            cur.close()

    def raw_stream(self, sql: str, batch: int = 5000) -> Iterator[list]:
        cur = self.con.cursor()
        try:
            cur.execute(sql)
            while True:
                rows = cur.fetchmany(batch)
                if not rows:
                    break
                for r in rows:
                    yield [str(v) if isinstance(v, uuid.UUID) else v for v in r]
        finally:
            cur.close()

    # ---- names
    def default_schemas(self) -> list[str]:
        r = self.run("SELECT DISTINCT s.name FROM sys.objects o JOIN sys.schemas s ON s.schema_id = o.schema_id "
                     "WHERE o.is_ms_shipped = 0 AND o.type IN ('U', 'V', 'FN') AND s.name NOT IN ('sys', "
                     "'INFORMATION_SCHEMA') ORDER BY 1")
        return [x[0] for x in r.rows]

    def read_expr(self, col: Column, as_text: bool = False) -> str:
        if _base(col.type) in CLR_TYPES and as_text:
            return "%s.ToString() AS %s" % (self.quote(col.name), self.quote(col.name))
        return self.quote(col.name)

    def catalog(self, schemas: list[str]) -> Catalog:
        cat = Catalog(schemas=schemas)
        sin = "(%s)" % ", ".join(self.string_literal(s) for s in schemas)
        r = self.run("SELECT s.name, t.name, c.name, TYPE_NAME(c.user_type_id), TYPE_NAME(c.system_type_id), "
                     "c.max_length, c.precision, c.scale, c.is_computed FROM sys.tables t JOIN sys.schemas s ON "
                     "s.schema_id = t.schema_id JOIN sys.columns c ON c.object_id = t.object_id WHERE "
                     "t.is_ms_shipped = 0 AND s.name IN %s ORDER BY s.name, t.name, c.column_id" % sin)
        _need(r)
        for sch, tab, col, ut, st, ml, pr, sc, comp in r.rows:
            typ = st or ut or ""
            if ut and ut.lower() in CLR_TYPES:
                typ = ut
            if typ in ("varchar", "char", "varbinary", "binary"):
                typ += "(%s)" % ("max" if ml == -1 else ml)
            elif typ in ("nvarchar", "nchar"):
                typ += "(%s)" % ("max" if ml == -1 else ml // 2)
            elif typ in ("decimal", "numeric"):
                typ += "(%s,%s)" % (pr, sc)
            t = cat.tables.setdefault((sch.lower(), tab.lower()), Table(sch, tab))
            t.columns.append(Column(col, typ, bool(comp)))
        r = self.run("SELECT s.name, v.name, m.definition FROM sys.views v JOIN sys.schemas s ON s.schema_id = "
                     "v.schema_id LEFT JOIN sys.sql_modules m ON m.object_id = v.object_id WHERE v.is_ms_shipped = 0 "
                     "AND s.name IN %s" % sin)
        _need(r)
        for sch, name, text in r.rows:
            cat.views[(sch.lower(), name.lower())] = View(sch, name, text or "")
        r = self.run("SELECT SCHEMA_NAME(o.schema_id), o.name, o.type, SCHEMA_NAME(r.schema_id), r.name, r.type FROM "
                     "sys.sql_expression_dependencies d JOIN sys.objects o ON o.object_id = d.referencing_id JOIN "
                     "sys.objects r ON r.object_id = d.referenced_id WHERE SCHEMA_NAME(o.schema_id) IN %s" % sin)
        _need(r)
        for os_, on, ot, rs, rn, rt in r.rows:
            rt = rt.strip()
            ref = ("function", "%s.%s" % (rs.lower(), rn.lower())) if rt in ("FN", "IF", "TF", "P") else \
                (rs.lower(), rn.lower())
            if ot.strip() == "V":
                cat.view_deps.setdefault((os_.lower(), on.lower()), set()).add(ref)
            else:
                cat.func_deps.setdefault((os_.lower(), on.lower()), set()).add(ref)
        r = self.run("SELECT SCHEMA_NAME(o.schema_id), o.name, o.type, m.definition FROM sys.objects o LEFT JOIN "
                     "sys.sql_modules m ON m.object_id = o.object_id WHERE o.is_ms_shipped = 0 AND o.type IN ('FN', "
                     "'IF', 'TF', 'P', 'TR') AND SCHEMA_NAME(o.schema_id) IN %s" % sin)
        _need(r)
        mods = {(a, b): (c.strip(), d or "") for a, b, c, d in r.rows}
        for (sch, name), (typ, text) in mods.items():
            cat.sources.append((name.lower(), {"FN": "FUNCTION", "P": "PROCEDURE", "TR": "TRIGGER"}.get(typ, typ),
                                text))
            if typ != "TR":
                cat.units[name.lower()] = cat.units.get(name.lower(), "") + "\n" + text
        r = self.run("SELECT SCHEMA_NAME(o.schema_id), o.name, p.parameter_id, p.name, TYPE_NAME(p.user_type_id), "
                     "p.max_length, p.precision, p.scale, p.is_output FROM sys.objects o JOIN sys.parameters p ON "
                     "p.object_id = o.object_id WHERE o.type = 'FN' AND SCHEMA_NAME(o.schema_id) IN %s ORDER BY 1, 2, "
                     "p.parameter_id" % sin)
        _need(r)
        sig: dict[tuple[str, str], list] = {}
        for sch, name, pid, pname, typ, ml, pr, sc, out in r.rows:
            if typ in ("varchar", "char", "varbinary", "binary"):
                typ += "(%s)" % ("max" if ml == -1 else ml)
            elif typ in ("nvarchar", "nchar"):
                typ += "(%s)" % ("max" if ml == -1 else ml // 2)
            elif typ in ("decimal", "numeric"):
                typ += "(%s,%s)" % (pr, sc)
            sig.setdefault((sch, name), []).append((pid, pname.lstrip("@"), typ, out))
        for (sch, name), (typ, text) in mods.items():
            if typ != "FN":
                continue
            ps = sig.get((sch, name), [])
            ret = [p for p in ps if p[0] == 0]
            params = [Param(p[1].lower(), p[2], "OUT" if p[3] else "IN") for p in ps if p[0] > 0]
            cat.functions.append(Function(sch, name, params, ret[0][2] if ret else "", text, "tsql"))
        return cat

    # ---- reading
    def plan_variants(self) -> list[tuple[str, list[str], str, list[str]]]:
        return [("hash joins and hash aggregation (OPTION)", [], " OPTION (HASH JOIN, HASH GROUP, MAXDOP 1)", []),
                ("loop joins and ordered aggregation (OPTION)", [], " OPTION (LOOP JOIN, ORDER GROUP, MAXDOP 1)", [])]

    # ---- calls
    def literal(self, value: Any, param: Param) -> str:
        if value is None:
            return "NULL"
        k = kind(param.type)
        s = plain_text(value)
        if k == "number" and re.fullmatch(r"-?\d+(\.\d+)?|-?\.\d+", s):
            return s
        if k == "date":
            return "'%s'" % s.replace(" ", "T") if re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d+)?", s) \
                else self.string_literal(s)
        if k == "boolean" and s in ("true", "false"):
            return "1" if s == "true" else "0"
        return self.string_literal(s)

    def call_sql(self, fn: Function, args: list) -> str:
        return "SELECT %s(%s)" % (self.qname(fn.schema, fn.name),
                                  ", ".join(self.literal(v, p) for v, p in zip(args, fn.params)))


def _need(r: Result) -> None:
    if not r.ok:
        raise RuntimeError("catalog query failed: %s" % r.error)
