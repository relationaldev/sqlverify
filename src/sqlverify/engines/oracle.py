"""Oracle adapter (python-oracledb in thin mode: no Oracle client libraries).

Session: TIME_ZONE 'UTC', NLS_SORT and NLS_COMP BINARY; other NLS settings are the database's (they are recorded).
NUMBER is fetched as an exact decimal (up to 40 digits kept), LOBs as text and bytes. Oracle DATE holds a time of
day to the second, so it is reported as timestamp(0). Text bytes that are not valid in the database character set
are kept as \\xHH, never dropped.
"""
from __future__ import annotations

import datetime as dt
import decimal
import re
from collections.abc import Iterator
from typing import Any

from ..kinds import kind
from ..values import canon, dec_text, f32, plain_text
from .base import Catalog, Column, Engine, Function, Param, Result, Table, View, log

LOST = ("DPY-4011", "DPY-1001", "DPY-4005", "ORA-03113", "ORA-03114", "ORA-03135", "ORA-01012", "ORA-00028",
        "DPI-1080", "DPY-6005")
TIMEOUT = ("DPY-4024", "ORA-01013")


def _err(e: Exception) -> str:
    msg = str(e)
    m = re.search(r"\b((?:ORA|DPY|DPI|PLS)-\d+)", msg)
    body = re.sub(r"\s*Help: https?://\S+", "", msg)
    return "%s: %s" % (m.group(1) if m else type(e).__name__, " ".join(body.split())[:400])


def type_name(d: Any) -> str:
    n = d.type_code.name if hasattr(d.type_code, "name") else str(d.type_code)
    n = n.replace("DB_TYPE_", "")
    if n == "NUMBER":
        if d.precision and d.scale is not None and d.scale != -127:
            return "number(%d,%d)" % (d.precision, d.scale)
        return "number"
    if n == "DATE":
        return "timestamp(0)"
    if n == "TIMESTAMP":
        return "timestamp(%d)" % (d.scale if d.scale is not None else 6)
    if n in ("TIMESTAMP_TZ", "TIMESTAMP_LTZ"):
        return "timestamp with time zone"
    if n == "VARCHAR":
        return "varchar2(%d)" % (d.display_size or d.internal_size or 0)
    if n == "NVARCHAR":
        return "nvarchar2(%d)" % (d.display_size or 0)
    if n in ("CHAR", "NCHAR"):
        return "%s(%d)" % (n.lower(), d.display_size or 0)
    if n in ("CLOB", "NCLOB", "LONG"):
        return "clob"
    if n in ("BLOB", "LONG_RAW", "RAW"):
        return "blob"
    if n == "BINARY_DOUBLE":
        return "binary_double"
    if n == "BINARY_FLOAT":
        return "binary_float"
    if n == "INTERVAL_DS":
        return "interval day to second"
    if n == "INTERVAL_YM":
        return "interval year to month"
    if n in ("ROWID", "UROWID"):
        return "rowid"
    return n.lower()


def ora_canon(v: Any, typ: str) -> Any:
    if v is None:
        return None
    if isinstance(v, decimal.Decimal):
        if v.is_nan():
            return "NaN"
        if v.is_infinite():
            return "Inf" if v > 0 else "-Inf"
        return {"dec": dec_text(v)}
    if typ == "binary_float" and isinstance(v, float):
        return canon(f32(v))
    if isinstance(v, dt.timedelta):
        return "I:0mon %dus" % ((v.days * 86400 + v.seconds) * 1_000_000 + v.microseconds)
    if typ == "interval year to month" and hasattr(v, "years"):
        return "I:%dmon 0us" % (v.years * 12 + v.months)
    return canon(v)


class OracleEngine(Engine):
    engine = "oracle"
    dialect = "oracle"
    call_timeout_s = 120

    def open(self) -> None:
        import oracledb
        oracledb.defaults.fetch_decimals = True
        oracledb.defaults.fetch_lobs = False
        ep = self.ep
        try:
            self.con = oracledb.connect(user=ep.user, password=ep.password,
                                        dsn="%s:%d/%s" % (ep.host, ep.port, ep.database or "FREEPDB1"))
        except Exception as e:
            raise ConnectionError("Oracle %s: %s" % (ep.describe(), _err(e))) from e
        text_types = (oracledb.DB_TYPE_VARCHAR, oracledb.DB_TYPE_CHAR, oracledb.DB_TYPE_NVARCHAR,
                      oracledb.DB_TYPE_NCHAR, oracledb.DB_TYPE_LONG)

        def handler(cursor: Any, metadata: Any) -> Any:
            if metadata.type_code in text_types:
                return cursor.var(metadata.type_code, size=max(metadata.internal_size or 0, 1) * 4,
                                  arraysize=cursor.arraysize, encoding_errors="backslashreplace")
            return None
        self.con.outputtypehandler = handler
        self.con.autocommit = True
        self.con.call_timeout = self.call_timeout_s * 1000
        cur = self.con.cursor()
        for st in ("ALTER SESSION SET TIME_ZONE = 'UTC'", "ALTER SESSION SET NLS_SORT = 'BINARY'",
                   "ALTER SESSION SET NLS_COMP = 'BINARY'"):
            cur.execute(st)
        cur.close()
        r = self.run("SELECT banner_full FROM v$version")
        banner = " ".join(str(r.rows[0][0]).split()) if r.ok and r.rows else "Oracle"
        r2 = self.run("SELECT parameter, value FROM nls_database_parameters WHERE parameter IN "
                      "('NLS_CHARACTERSET', 'NLS_DATE_FORMAT', 'NLS_LENGTH_SEMANTICS') ORDER BY 1")
        self.version = "%s; %s" % (banner, ", ".join("%s %s" % (a, b) for a, b in r2.rows) if r2.ok else "")

    def make_read_only(self) -> str:
        # SET TRANSACTION READ ONLY is not used: it refuses to read a table whose definition changed after the
        # transaction's snapshot (ORA-01466). Every call and call-site read is rolled back instead.
        return "every function call and call-site read runs in a transaction rolled back right after the fetch"

    def close(self) -> None:
        con = getattr(self, "con", None)
        if con is not None:
            con.close()
            self.con = None

    # ---- running
    def _execute(self, sql: str) -> Result:
        sql = sql.strip()
        if not re.match(r"(?is)^(begin|declare)\b", sql):
            sql = sql.rstrip(";").rstrip()
        cur = None
        try:
            cur = self.con.cursor()
            cur.arraysize = 2000
            cur.execute(sql)
            if cur.description is None:
                return Result()
            cols = [(d.name, type_name(d)) for d in cur.description]
            rows = [[ora_canon(v, cols[j][1]) for j, v in enumerate(r)] for r in cur.fetchall()]
            return Result(cols, rows)
        except Exception as e:  # an engine error is a result of the statement
            msg = _err(e)
            limit = ""
            if any(k in msg for k in TIMEOUT):
                limit = "time limit"
            elif any(k in msg for k in LOST):
                limit = "connection lost: " + msg[:200]
            return Result(error=msg, limit=limit)
        finally:
            if cur is not None:
                try:
                    cur.close()
                except Exception as e:  # a cursor of a broken connection
                    log.debug("cursor close: %s", e)

    def run(self, sql: str) -> Result:
        r = self._execute(sql)
        if r.limit.startswith("connection lost") or r.limit == "time limit":
            self.close()
            self.open()
            if r.limit.startswith("connection lost"):
                r = self._execute(sql)
        return r

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        self.con.autocommit = False
        self.con.call_timeout = timeout_s * 1000
        r = self._execute(sql)
        try:
            self.con.rollback()
            self.con.autocommit = True
            self.con.call_timeout = self.call_timeout_s * 1000
        except Exception as e:  # the connection broke (a call timeout ends it): reopened
            log.warning("rollback failed, reconnecting: %s", e)
            self.close()
            self.open()
        return r

    def stream(self, sql: str, batch: int = 5000) -> Iterator[list]:
        cur = self.con.cursor()
        cur.arraysize = batch
        cur.prefetchrows = batch + 1
        try:
            cur.execute(sql)
            types = [type_name(d) for d in cur.description]
            while True:
                rows = cur.fetchmany()
                if not rows:
                    break
                for r in rows:
                    yield [ora_canon(v, t) for v, t in zip(r, types)]
        finally:
            cur.close()

    def raw_stream(self, sql: str, batch: int = 5000) -> Iterator[list]:
        cur = self.con.cursor()
        cur.arraysize = batch
        try:
            cur.execute(sql)
            while True:
                rows = cur.fetchmany()
                if not rows:
                    break
                for r in rows:
                    yield list(r)
        finally:
            cur.close()

    # ---- names
    def default_schemas(self) -> list[str]:
        return [self.ep.user.upper()]

    def _in(self, schemas: list[str]) -> str:
        return "(%s)" % ", ".join(self.string_literal(s.upper() if s == s.lower() else s) for s in schemas)

    def catalog(self, schemas: list[str]) -> Catalog:
        schemas = [s.upper() if s == s.lower() else s for s in schemas]
        cat = Catalog(schemas=schemas)
        sin = self._in(schemas)
        r = self.run("SELECT c.owner, c.table_name, c.column_name, c.data_type, c.data_length, c.data_precision, "
                     "c.data_scale, c.char_used, c.virtual_column FROM all_tab_cols c JOIN all_tables t ON "
                     "t.owner = c.owner AND t.table_name = c.table_name WHERE c.owner IN %s AND c.hidden_column = 'NO' "
                     "AND t.dropped = 'NO' ORDER BY c.owner, c.table_name, c.column_id" % sin)
        _need(r)
        for own, tab, col, dtp, ln, pr, sc, cu, virt in r.rows:
            ln, pr, sc = (_i(x) for x in (ln, pr, sc))
            if dtp in ("VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR", "RAW"):
                typ = "%s(%d%s)" % (dtp, ln or 0, " CHAR" if cu == "C" and dtp in ("VARCHAR2", "CHAR") else "")
            elif dtp == "NUMBER" and pr is not None:
                typ = "NUMBER(%d,%d)" % (pr, sc or 0)
            elif dtp == "NUMBER" and sc == 0:
                typ = "NUMBER(38,0)"
            else:
                typ = dtp
            t = cat.tables.setdefault((own.lower(), tab.lower()), Table(own, tab))
            t.columns.append(Column(col, typ, virt == "YES"))
        r = self.run("SELECT v.owner, v.view_name, v.text, o.status FROM all_views v JOIN all_objects o ON "
                     "o.owner = v.owner AND o.object_name = v.view_name AND o.object_type = 'VIEW' "
                     "WHERE v.owner IN %s" % sin)
        _need(r)
        for own, name, text, status in r.rows:
            cat.views[(own.lower(), name.lower())] = View(own, name, text or "", "view", status == "VALID", status)
        r = self.run("SELECT owner, name, type, referenced_owner, referenced_name, referenced_type FROM "
                     "all_dependencies WHERE owner IN %s AND referenced_owner IN %s AND type IN ('VIEW', "
                     "'FUNCTION', 'PROCEDURE', 'PACKAGE BODY', 'TRIGGER')" % (sin, sin))
        _need(r)
        for own, name, typ, rown, rname, rtyp in r.rows:
            ref: tuple[str, str]
            if rtyp in ("TABLE", "VIEW", "MATERIALIZED VIEW"):
                ref = (rown.lower(), rname.lower())
            elif rtyp in ("FUNCTION", "PROCEDURE", "PACKAGE"):
                ref = ("function", "%s.%s" % (rown.lower(), rname.lower()))
            else:
                continue
            if typ == "VIEW":
                cat.view_deps.setdefault((own.lower(), name.lower()), set()).add(ref)
            else:
                cat.func_deps.setdefault((own.lower(), name.lower()), set()).add(ref)
        r = self.run("SELECT owner, object_name, object_type, status FROM all_objects WHERE owner IN %s AND "
                     "object_type IN ('FUNCTION', 'PROCEDURE')" % sin)
        _need(r)
        status = {(o, n, t): s for o, n, t, s in r.rows}
        r = self.run("SELECT owner, name, type, text FROM all_source WHERE owner IN %s AND type IN ('FUNCTION', "
                     "'PROCEDURE', 'PACKAGE BODY', 'TRIGGER') ORDER BY owner, name, type, line" % sin)
        _need(r)
        src: dict[tuple[str, str, str], list[str]] = {}
        for own, name, typ, text in r.rows:
            src.setdefault((own, name, typ), []).append(text or "")
        for (own, name, typ), lines in src.items():
            cat.sources.append((name.lower(), typ, "".join(lines)))
            if typ != "TRIGGER":
                cat.units[name.lower()] = cat.units.get(name.lower(), "") + "\n" + "".join(lines)
        r = self.run("SELECT owner, object_name, NVL(overload, '0'), position, argument_name, data_type, in_out "
                     "FROM all_arguments WHERE owner IN %s AND package_name IS NULL AND data_level = 0 "
                     "ORDER BY owner, object_name, overload, sequence" % sin)
        _need(r)
        sigs: dict[tuple[str, str, str], list] = {}
        for own, name, ov, pos, an, dtp, io in r.rows:
            sigs.setdefault((own, name, ov), []).append((_i(pos), an, dtp, io))
        for (own, name, typ), st in status.items():
            if typ != "FUNCTION":
                continue
            overloads = [(k, v) for k, v in sigs.items() if k[0] == own and k[1] == name] or [((own, name, "0"), [])]
            for (o, n, ov), args in overloads:
                ret = [a for a in args if a[0] == 0]
                params = [Param((a[1] or "").lower(), a[2] or "", a[3] or "IN") for a in args if a[0] and a[0] > 0]
                cat.functions.append(Function(own, name, params, ret[0][2] if ret else "", "".join(
                    src.get((own, name, "FUNCTION"), [])), "plsql", st == "VALID", False, ov))
        return cat

    # ---- reading
    def plan_variants(self) -> list[tuple[str, list[str], str, list[str]]]:
        reset = ["ALTER SESSION SET optimizer_index_cost_adj = 100", "ALTER SESSION SET optimizer_mode = ALL_ROWS"]
        return [("full scans favoured (optimizer_index_cost_adj 10000)",
                 ["ALTER SESSION SET optimizer_index_cost_adj = 10000"], "", reset),
                ("index access and first rows favoured (optimizer_index_cost_adj 1, FIRST_ROWS_1)",
                 ["ALTER SESSION SET optimizer_index_cost_adj = 1", "ALTER SESSION SET optimizer_mode = FIRST_ROWS_1"],
                 "", reset)]

    # ---- calls
    def literal(self, value: Any, param: Param) -> str:
        if value is None:
            return "NULL"
        k = kind(param.type, "oracle")
        s = plain_text(value)
        if k == "number" and re.fullmatch(r"-?\d+(\.\d+)?|-?\.\d+", s):
            return s
        if k == "date" and param.type.upper() == "DATE":
            if re.fullmatch(r"\d{4}-\d\d-\d\d", s):
                s += " 00:00:00"
            if re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d+)?", s):
                return "TO_DATE(%s, 'YYYY-MM-DD HH24:MI:SS')" % self.string_literal(s.split(".")[0])
        if k == "date" and re.fullmatch(r"\d{4}-\d\d-\d\d( \d\d:\d\d:\d\d(\.\d+)?)?", s):
            return "TO_TIMESTAMP(%s, 'YYYY-MM-DD HH24:MI:SS.FF')" % self.string_literal(
                s if " " in s else s + " 00:00:00")
        if k == "boolean" and s in ("true", "false"):
            return s.upper()
        return self.string_literal(s)

    def call_sql(self, fn: Function, args: list) -> str:
        if not fn.params:
            return "SELECT %s FROM dual" % self.qname(fn.schema, fn.name)
        return "SELECT %s(%s) FROM dual" % (self.qname(fn.schema, fn.name),
                                            ", ".join(self.literal(v, p) for v, p in zip(args, fn.params)))


def _i(x: Any) -> int | None:
    if x is None:
        return None
    if isinstance(x, dict):
        return int(decimal.Decimal(x["dec"]))
    return int(x)


def _need(r: Result) -> None:
    if not r.ok:
        raise RuntimeError("catalog query failed: %s" % r.error)
