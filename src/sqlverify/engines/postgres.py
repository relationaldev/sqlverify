"""PostgreSQL adapter (psycopg 3).

Session: TimeZone as given (UTC unless --time-zone names another), DateStyle ISO, IntervalStyle postgres, lc_monetary 'C', a statement timeout, no prepared
statements. Dates, timestamps, times, intervals, JSON, XML, UUID and money are read as the server's text and put in
canonical form here (psycopg's own conversions fail on infinity and years beyond 9999 and fold interval months into
days). money is read as an exact decimal: under lc_monetary 'C' the server prints it as '$1,500,000.00' or
'-$1.25', which `values.parse_money` reads back exactly.
"""
from __future__ import annotations

import decimal
import re
import time
from collections.abc import Iterator
from typing import Any

from ..values import canon, f32, interval_text, parse_money, plain_text, ts_text
from .base import Catalog, Column, Engine, Function, Param, Result, Table, View, log

TEXT_TYPES = ("date", "timestamp", "timestamptz", "time", "timetz", "interval", "json", "jsonb", "uuid", "money",
              "xml", "inet", "cidr", "macaddr", "int4range", "int8range", "numrange", "daterange", "tsrange",
              "tstzrange")
SYSTEM_SCHEMAS = ("pg_catalog", "information_schema", "pg_toast")


def pg_canon(v: Any, typ: str) -> Any:
    if v is None:
        return None
    t = str(typ).lower().strip()
    if isinstance(v, list):
        base = t[:-2] if t.endswith("[]") else t
        return [pg_canon(x, base) for x in v]
    if isinstance(v, str):
        if t == "date":
            return "D:" + v
        if t.startswith("timestamp"):
            if "with time zone" in t or t.startswith("timestamptz"):
                m = re.match(r"^(.*?)([+-]\d\d(?::\d\d){0,2})$", v)
                if m and re.fullmatch(r"[+-]00(:00){0,2}", m.group(2)):
                    return "TSZ:" + ts_text(m.group(1))[3:]
                return "TSZ:" + v
            return ts_text(v)
        if t.startswith("time"):
            if "with time zone" in t or t.startswith("timetz"):
                return "T:" + v
            return "T:" + (v.rstrip("0").rstrip(".") if "." in v else v)
        if t.startswith("interval"):
            return interval_text(v)
        if t == "money":
            return parse_money(v)
        return v
    if isinstance(v, float) and t in ("real", "float4"):
        return canon(f32(v))
    return canon(v)


class PostgresEngine(Engine):
    engine = "postgres"
    dialect = "postgres"
    statement_timeout_s = 120

    def open(self) -> None:
        import psycopg
        from psycopg.types.string import TextLoader
        ep = self.ep
        last: Exception | None = None
        for _ in range(3):
            try:
                self.conn = psycopg.connect(host=ep.host, port=ep.port, user=ep.user, password=ep.password,
                                            dbname=ep.database or "postgres", autocommit=True, connect_timeout=10,
                                            prepare_threshold=None)
                break
            except Exception as e:  # retried, then raised with the reason
                last = e
                time.sleep(2)
        else:
            raise ConnectionError("PostgreSQL %s: %s" % (ep.describe(), last))
        zone = getattr(ep, "time_zone", "UTC") or "UTC"
        # an offset is given as an interval: PostgreSQL reads a text '-05:00' as a POSIX zone, east and west exchanged
        tz = ("SET TIME ZONE INTERVAL %s HOUR TO MINUTE" % self.string_literal(zone) if zone[:1] in "+-" else
              "SET TimeZone = %s" % self.string_literal(zone))
        for st in (tz, "SET DateStyle = 'ISO, MDY'", "SET IntervalStyle = 'postgres'",
                   "SET extra_float_digits = 1", "SET lc_monetary = 'C'",
                   "SET statement_timeout = '%ds'" % self.statement_timeout_s):
            self.conn.execute(st)
        for tname in TEXT_TYPES:
            try:
                self.conn.adapters.register_loader(tname, TextLoader)
            except Exception as e:  # a type this server does not know: logged, not fatal
                log.debug("loader %s: %s", tname, e)
        if getattr(self, "read_only", False):
            self.conn.execute("SET default_transaction_read_only = on")
        if ep.schemas:
            self.conn.execute("SET search_path = %s" % ", ".join(self.quote(s) for s in ep.schemas + ["public"]))
        rz = self.run("SELECT current_setting('TimeZone'), (SELECT reset_val FROM pg_settings WHERE name = 'TimeZone')")
        if rz.ok and rz.rows:
            self.session = {"session_time_zone": rz.rows[0][0], "server_default_time_zone": rz.rows[0][1],
                            "note": "TimeZone was set for the session; now(), current_timestamp and the reading of "
                                    "timestamp with time zone follow it"}
        r = self.run("SELECT version(), datcollate FROM pg_database WHERE datname = current_database()")
        self.version = "%s; database collation %s" % (r.rows[0][0].split(" on ")[0], r.rows[0][1]) if r.ok else ""

    def make_read_only(self) -> str:
        self.read_only = True
        self.conn.execute("SET default_transaction_read_only = on")
        return "default_transaction_read_only = on"

    def close(self) -> None:
        conn = getattr(self, "conn", None)
        if conn is not None:
            conn.close()
            self.conn = None

    # ---- running
    def _execute(self, sql: str) -> Result:
        try:
            cur = self.conn.execute(sql)
            if cur.description is None:
                return Result()
            cols = [(d.name, d.type_display) for d in cur.description]
            rows = [[pg_canon(v, t) for v, (_, t) in zip(r, cols)] for r in cur.fetchall()]
            return Result(cols, rows)
        except Exception as e:  # an engine error is a result of the statement
            msg = "%s: %s" % (type(e).__name__, " ".join(str(e).split())[:400])
            state = getattr(e, "sqlstate", "") or ""
            limit = "time limit (%d s)" % self.statement_timeout_s if state == "57014" else ""
            if self.conn.closed or self.conn.broken:
                limit = "connection lost: " + msg[:200]
            return Result(error=msg, limit=limit)

    def run(self, sql: str) -> Result:
        r = self._execute(sql)
        if r.limit.startswith("connection lost"):
            self.open()
            r = self._execute(sql)
        return r

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        if self.conn.closed or self.conn.broken:
            self.open()
        self.conn.autocommit = False
        try:
            self.conn.execute("SET LOCAL statement_timeout = '%ds'" % timeout_s)
            r = self._execute(sql)
        finally:
            try:
                self.conn.rollback()
                self.conn.autocommit = True
            except Exception as e:  # the connection broke: reopened for the next call
                log.warning("rollback failed, reconnecting: %s", e)
                self.open()
        return r

    def stream(self, sql: str, batch: int = 5000) -> Iterator[list]:
        with self.conn.transaction():
            with self.conn.cursor(name="sqlverify_stream") as cur:
                cur.itersize = batch
                cur.execute(sql)
                types = None
                for row in cur:
                    if types is None:
                        types = [d.type_display for d in cur.description]
                    yield [pg_canon(v, t) for v, t in zip(row, types)]

    def raw_stream(self, sql: str, batch: int = 5000) -> Iterator[list]:
        with self.conn.transaction():
            with self.conn.cursor(name="sqlverify_raw") as cur:
                cur.itersize = batch
                cur.execute(sql)
                for row in cur:
                    yield list(row)

    # ---- names
    def default_schemas(self) -> list[str]:
        r = self.run("SELECT DISTINCT n.nspname FROM pg_namespace n JOIN pg_class c ON c.relnamespace = n.oid "
                     "WHERE c.relkind IN ('r', 'p', 'v', 'm') AND n.nspname NOT IN ('pg_catalog', "
                     "'information_schema', 'pg_toast') AND n.nspname NOT LIKE 'pg_temp%' ORDER BY 1")
        return [x[0] for x in r.rows]

    def schema_names(self) -> list[str]:
        r = self.run("SELECT nspname FROM pg_namespace WHERE nspname NOT IN ('pg_catalog', 'information_schema', "
                     "'pg_toast') AND nspname NOT LIKE 'pg_temp%' AND nspname NOT LIKE 'pg_toast_temp%' ORDER BY 1")
        return [x[0] for x in r.rows] if r.ok else []

    def _in(self, schemas: list[str]) -> str:
        return "(%s)" % ", ".join(self.string_literal(s) for s in schemas)

    # ---- catalog
    def catalog(self, schemas: list[str]) -> Catalog:
        cat = Catalog(schemas=schemas)
        sin = self._in(schemas)
        r = self.run("SELECT n.nspname, c.relname, a.attname, format_type(a.atttypid, a.atttypmod), "
                     "a.attgenerated <> '' FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                     "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
                     "WHERE c.relkind IN ('r', 'p') AND n.nspname IN %s ORDER BY 1, 2, a.attnum" % sin)
        _need(r)
        for sch, tab, col, typ, gen in r.rows:
            t = cat.tables.setdefault((sch.lower(), tab.lower()), Table(sch, tab))
            t.columns.append(Column(col, typ, bool(gen)))
        r = self.run("SELECT schemaname, viewname, definition, 'view' FROM pg_views WHERE schemaname IN %s "
                     "UNION ALL SELECT schemaname, matviewname, definition, 'materialized view' FROM pg_matviews "
                     "WHERE schemaname IN %s" % (sin, sin))
        _need(r)
        for sch, name, text, kind in r.rows:
            cat.views[(sch.lower(), name.lower())] = View(sch, name, text or "", kind)
        r = self.run("""SELECT DISTINCT vn.nspname, v.relname, rn.nspname, r.relname, r.relkind
            FROM pg_rewrite rw JOIN pg_class v ON v.oid = rw.ev_class JOIN pg_namespace vn ON vn.oid = v.relnamespace
            JOIN pg_depend d ON d.objid = rw.oid AND d.classid = 'pg_rewrite'::regclass
                 AND d.refclassid = 'pg_class'::regclass
            JOIN pg_class r ON r.oid = d.refobjid JOIN pg_namespace rn ON rn.oid = r.relnamespace
            WHERE d.refobjid <> v.oid AND v.relkind IN ('v', 'm') AND vn.nspname IN %s""" % sin)
        _need(r)
        for vs, vn, rs, rn, _ in r.rows:
            cat.view_deps.setdefault((vs.lower(), vn.lower()), set()).add((rs.lower(), rn.lower()))
        r = self.run("""SELECT DISTINCT vn.nspname, v.relname, pn.nspname, p.proname
            FROM pg_rewrite rw JOIN pg_class v ON v.oid = rw.ev_class JOIN pg_namespace vn ON vn.oid = v.relnamespace
            JOIN pg_depend d ON d.objid = rw.oid AND d.classid = 'pg_rewrite'::regclass
                 AND d.refclassid = 'pg_proc'::regclass
            JOIN pg_proc p ON p.oid = d.refobjid JOIN pg_namespace pn ON pn.oid = p.pronamespace
            WHERE vn.nspname IN %s AND pn.nspname IN %s""" % (sin, sin))
        _need(r)
        for vs, vn, ps, pn in r.rows:
            cat.view_deps.setdefault((vs.lower(), vn.lower()), set()).add(("function", "%s.%s" % (ps.lower(),
                                                                                                    pn.lower())))
        r = self.run("""SELECT n.nspname, p.oid::int, p.proname, p.prokind, format_type(p.prorettype, NULL),
                p.proretset, COALESCE(p.proargmodes::text[], '{}'), COALESCE(p.proargnames, '{}'),
                ARRAY(SELECT format_type(u.t, NULL) FROM unnest(p.proargtypes::oid[]) WITH ORDINALITY u(t, i)
                      ORDER BY u.i),
                ARRAY(SELECT quote_ident(tn.nspname) || '.' || quote_ident(tt.typname)
                      FROM unnest(p.proargtypes::oid[]) WITH ORDINALITY u(t, i) JOIN pg_type tt ON tt.oid = u.t
                      JOIN pg_namespace tn ON tn.oid = tt.typnamespace ORDER BY u.i),
                p.prosrc, l.lanname, p.pronargdefaults
            FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_language l ON l.oid = p.prolang
            WHERE n.nspname IN %s AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
            ORDER BY p.proname, p.oid""" % sin)
        _need(r)
        for sch, oid, name, kind, ret, retset, modes, names, types, casts, src, lang, ndef in r.rows:
            modes = list(modes or [])
            names = list(names or [])
            # proargtypes holds the IN, INOUT and VARIADIC parameters; proargnames and proargmodes hold all
            in_names = [n for n, m in zip(names, modes) if m in ("i", "b", "v")] if modes else names
            params = []
            first_default = len(types) - int(ndef or 0)  # the last pronargdefaults input parameters have defaults
            for i, (t, c) in enumerate(zip(types, casts)):
                params.append(Param(in_names[i] if i < len(in_names) and in_names[i] else "$%d" % (i + 1), t,
                                    "IN", c, i >= first_default))
            fn = Function(sch, name, params, ret, src or "", lang, True, bool(retset), str(oid),
                          {"f": "function", "p": "procedure", "a": "aggregate", "w": "window"}.get(kind, kind))
            fn.modes = modes  # type: ignore[attr-defined]
            cat.functions.append(fn)
            cat.units[name.lower()] = cat.units.get(name.lower(), "") + "\n" + (src or "")
            cat.sources.append((name.lower(), "FUNCTION", src or ""))
        return cat

    # ---- reading
    def plan_variants(self) -> list[tuple[str, list[str], str, list[str]]]:
        a = ["enable_hashjoin", "enable_hashagg", "enable_mergejoin", "max_parallel_workers_per_gather"]
        b = ["enable_nestloop", "enable_indexscan", "enable_bitmapscan", "enable_indexonlyscan"]
        return [("no hash or merge plans, no parallel workers",
                 ["SET enable_hashjoin = off", "SET enable_hashagg = off", "SET enable_mergejoin = off",
                  "SET max_parallel_workers_per_gather = 0"], "", ["RESET %s" % x for x in a]),
                ("no nested loops or index scans",
                 ["SET %s = off" % x for x in b], "", ["RESET %s" % x for x in b])]

    # ---- calls
    def literal(self, value: Any, param: Param) -> str:
        typ = param.cast_type or param.type
        if value is None:
            return "CAST(NULL AS %s)" % typ
        return "CAST(%s AS %s)" % (self.string_literal(plain_text(value)), typ)

    def fits(self, value: Any, param: Param) -> str:
        """Whether CAST(value AS the parameter's type) succeeds, so that no call fails on the verifier's own cast:
        decided by rule for the integer, numeric, floating, text and boolean types; tried once on the server (in a
        rolled-back statement, the result kept) for any other type."""
        if value is None:
            return ""
        typ = (param.cast_type or param.type).strip()
        base = re.sub(r"^pg_catalog\.", "", typ.lower()).strip('"')
        text = plain_text(value)
        num = _decimal(value)
        if base in INT_RANGE:
            name, lo, hi = INT_RANGE[base]
            if num is None:
                return "not a whole number (%s)" % name
            if num != num.to_integral_value():
                return "a fraction (%s holds whole numbers only)" % name
            if not lo <= num <= hi:
                return "outside the range of %s" % name
            if not re.fullmatch(r"\s*[+-]?\d+\s*", text):
                return "not written as a whole number (%s)" % name
            return ""
        if base in ("numeric", "decimal"):
            return "" if num is not None else "not a number (numeric)"
        if base in ("float8", "float4", "double precision", "real"):
            return "" if num is not None or isinstance(value, float) else "not a number (%s)" % base
        if base in ("text", "varchar", "character varying", "bpchar", "character", "name", "citext"):
            return ""
        if base in ("bool", "boolean") and isinstance(value, bool):
            return ""
        if base in ("date", "timestamp", "timestamptz", "timestamp without time zone", "timestamp with time zone") \
                and isinstance(value, str) and value.startswith(("TS:", "D:")) and re.match(r"\w+:\d{4}-", value):
            return ""  # a date or timestamp of years 1 to 9999, which every one of these types holds
        key = (typ, text)
        cache = self.__dict__.setdefault("_fits", {})
        if key not in cache:
            r = self.run_rolled_back("SELECT CAST(%s AS %s)" % (self.string_literal(text), typ), 10)
            cache[key] = "" if r.ok else "not a value of %s (%s)" % (param.type, (r.error or r.limit)[:120])
        return cache[key]

    def received(self, value: Any, param: Param) -> tuple | None:
        """For a date or timestamp value and a parameter of a date or timestamp type: what the parameter receives
        from CAST(literal AS its type), as the server hands it back ("value", canonical value), or ("error", text);
        asked once per type and literal, in a rolled-back statement. None for any other value or parameter. A date
        keeps no time of day."""
        from ..kinds import kind
        typ = (param.cast_type or param.type).strip()
        if not (isinstance(value, str) and value.startswith(("TS:", "D:", "TSZ:"))) or kind(typ, "postgres") != "date":
            return None
        key = (typ, plain_text(value))
        cache = self.__dict__.setdefault("_received", {})
        if key not in cache:
            r = self.run_rolled_back("SELECT %s" % self.literal(value, param), 10)
            cache[key] = ("value", r.rows[0][0]) if r.ok and r.rows else ("error", (r.error or r.limit)[:200])
        return cache[key]

    def call_sql(self, fn: Function, args: list) -> str:
        return "SELECT %s(%s)" % (self.qname(fn.schema, fn.name),
                                  ", ".join(self.literal(v, p) for v, p in zip(args, fn.params)))


INT_RANGE = {t: (n, -(2 ** (b - 1)), 2 ** (b - 1) - 1) for ts, n, b in (
    (("int2", "smallint"), "smallint", 16), (("int4", "integer", "int"), "integer", 32),
    (("int8", "bigint"), "bigint", 64)) for t in ts}


def _decimal(v: Any) -> decimal.Decimal | None:
    """A canonical value as a number, when it is one (an exact or floating number, or a text holding one)."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, dict) and "dec" in v:
        s = v["dec"]
    elif isinstance(v, (int, float)):
        s = repr(v)
    elif isinstance(v, str) and re.fullmatch(r"\s*[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?\s*", v):
        s = v.strip()
    else:
        return None
    try:
        d = decimal.Decimal(s)
    except decimal.InvalidOperation:
        return None
    return d if d.is_finite() else None


def _need(r: Result) -> None:
    if not r.ok:
        raise RuntimeError("catalog query failed: %s" % r.error)
