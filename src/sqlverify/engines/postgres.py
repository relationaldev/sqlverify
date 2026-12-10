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
from .base import (MAX_CALL_ROWS, Catalog, Column, Engine, Function, Param, Result, Table, TableFacts, Trigger, View,
                   fetch_bounded, log)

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
    limit_in_force_s: int | None = None  # the time limit of the transaction in force (a call's), else the statement's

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
    def _execute(self, sql: str, max_rows: int | None = None, deadline: float | None = None) -> Result:
        """One statement. With max_rows (`run_rows_rolled_back`, inside a transaction): read through a cursor of the
        server, in batches, at most max_rows held (`fetch_bounded`), the fetches held to deadline by the wall clock;
        each fetch is held to the statement time limit in force too."""
        try:
            if max_rows is not None:
                return self._execute_bounded(sql, max_rows, deadline)
            cur = self.conn.execute(sql)
            if cur.description is None:
                return Result()
            cols = [(d.name, d.type_display) for d in cur.description]
            rows = [[pg_canon(v, t) for v, (_, t) in zip(r, cols)] for r in cur.fetchall()]
            return Result(cols, rows)
        except Exception as e:  # an engine error is a result of the statement
            msg = "%s: %s" % (type(e).__name__, " ".join(str(e).split())[:400])
            state = getattr(e, "sqlstate", "") or ""
            # the limit that applied: a call's (SET LOCAL statement_timeout in its transaction), else the statement's
            limit = "time limit (%d s)" % (self.limit_in_force_s or self.statement_timeout_s) if state == "57014" \
                else ""
            if self.conn.closed or self.conn.broken:
                limit = "connection lost: " + msg[:200]
            return Result(error=msg, limit=limit)

    def _execute_bounded(self, sql: str, max_rows: int, deadline: float | None) -> Result:
        cur = self.conn.cursor(name="sqlverify_rows")  # a cursor of the server: rows come in batches
        try:
            cur.execute(sql)
            if cur.description is None:
                return Result()
            cols = [(d.name, d.type_display) for d in cur.description]
            rows, many, late = fetch_bounded(cur.fetchmany, lambda b: [[pg_canon(v, t) for v, (_, t) in zip(r, cols)]
                                                                      for r in b], max_rows, deadline)
        finally:
            try:
                cur.close()  # ends the statement's work on the server when the read stops early
            except Exception as e:  # a failed transaction: the rollback that follows ends the cursor
                log.debug("cursor close: %s", e)
        if late:
            n = self.limit_in_force_s or self.statement_timeout_s
            return Result(cols, error="the rows were still coming after %d s" % n,
                          limit="time limit (%d s, all the fetches of the call)" % n)
        return Result(cols, rows, too_many=many)

    def run(self, sql: str) -> Result:
        r = self._execute(sql)
        if r.limit.startswith("connection lost"):
            self.open()
            r = self._execute(sql)
        return r

    def run_rolled_back(self, sql: str, timeout_s: int, max_rows: int | None = None) -> Result:
        if self.conn.closed or self.conn.broken:
            self.open()
        self.conn.autocommit = False
        self.limit_in_force_s = timeout_s
        try:
            self.conn.execute("SET LOCAL statement_timeout = '%ds'" % timeout_s)
            r = self._execute(sql, max_rows, time.time() + timeout_s if max_rows is not None else None)
        finally:
            self.limit_in_force_s = None
            try:
                self.conn.rollback()
                self.conn.autocommit = True
            except Exception as e:  # the connection broke: reopened for the next call
                log.warning("rollback failed, reconnecting: %s", e)
                self.open()
        return r

    def run_rows_rolled_back(self, sql: str, timeout_s: int, max_rows: int = MAX_CALL_ROWS) -> Result:
        """`run_rolled_back` for the rows a routine returns: through a cursor of the server, in batches, at most
        max_rows held, the fetches held to timeout_s by the wall clock and each by the statement time limit."""
        return self.run_rolled_back(sql, timeout_s, max_rows)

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
                p.prosrc, l.lanname, p.pronargdefaults,
                ARRAY(SELECT format_type(u.t, NULL) FROM unnest(COALESCE(p.proallargtypes, p.proargtypes::oid[]))
                      WITH ORDINALITY u(t, i) ORDER BY u.i)
            FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_language l ON l.oid = p.prolang
            WHERE n.nspname IN %s AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
            ORDER BY p.proname, p.oid""" % sin)
        _need(r)
        for sch, oid, name, kind, ret, retset, modes, names, types, casts, src, lang, ndef, alltypes in r.rows:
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
            # every parameter with its mode, OUT and TABLE columns too (phase 3: calls with OUT parameters)
            mode_name = {"i": "IN", "o": "OUT", "b": "IN/OUT", "v": "IN", "t": "TABLE"}
            fn.all_params = [Param(names[i] if i < len(names) and names[i] else "$%d" % (i + 1), t,  # type: ignore
                                   mode_name.get(modes[i], "IN") if modes else "IN")
                             for i, t in enumerate(list(alltypes or []))]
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
        """CAST(value AS the parameter's type). A character type with a length (a column's, in a statement run against a
        table) is cast without it: an explicit cast to varchar(n) or char(n) cuts a longer text silently, where the
        column itself refuses it, as it does for an application."""
        typ = param.cast_type or param.type
        typ = re.sub(r"(?i)^\s*(character varying|varchar)\s*\(\s*\d+\s*\)\s*$", r"\1", typ)
        typ = re.sub(r"(?i)^\s*(character|char|bpchar)\s*\(\s*\d+\s*\)\s*$", "bpchar", typ)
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
            if num is not None and num != 0 and num.adjusted() > 131071:
                return "more than this side's number type holds (numeric holds up to 131072 digits before the point)"
            if num is not None and num != 0 and num.as_tuple().exponent < -16383:
                return "less than this side's number type holds (numeric holds up to 16383 digits after the point)"
            return "" if num is not None else "not a number (numeric)"
        if base in ("float4", "real") and num is not None and num != 0 and \
                not decimal.Decimal("1.18e-38") <= abs(num) <= decimal.Decimal("3.4e38"):
            return "outside the range of real"  # the cast fails, or a subnormal loses digits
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

    # ---- phase 3: calls compared by their effects
    supports_effects = True

    def effects_catalog(self, cat: Catalog) -> None:
        """Triggers (pg_trigger, not internal; the text is their function's), primary keys and the foreign keys that
        point at a table with an action (pg_constraint), column defaults and identity or generated columns
        (pg_attrdef, pg_attribute), sequences (pg_sequences) of the schemas read."""
        sin = self._in(cat.schemas)
        r = self.run("""SELECT tn.nspname, t.tgname, cn.nspname, c.relname, t.tgtype, t.tgenabled <> 'D',
                pn.nspname, p.proname, p.prosrc,
                ARRAY(SELECT a.attname FROM unnest(t.tgattr::int2[]) u(n) JOIN pg_attribute a
                      ON a.attrelid = t.tgrelid AND a.attnum = u.n ORDER BY a.attname),
                CASE WHEN t.tgqual IS NOT NULL THEN substring(pg_get_triggerdef(t.oid) FROM ' WHEN \\((.*)\\) EXECUTE ')
                     ELSE '' END,
                concat_ws(', ', 'OLD TABLE AS ' || t.tgoldtable, 'NEW TABLE AS ' || t.tgnewtable)
            FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace cn ON cn.oid = c.relnamespace
            JOIN pg_proc p ON p.oid = t.tgfoid JOIN pg_namespace pn ON pn.oid = p.pronamespace
            JOIN pg_namespace tn ON tn.oid = c.relnamespace
            WHERE NOT t.tgisinternal AND cn.nspname IN %s ORDER BY 3, 4, 2""" % sin)
        _need(r)
        for sch, name, tsch, tname, tgtype, enabled, psch, pname, psrc, cols, when, trans in r.rows:
            tt = int(tgtype)
            timing = "INSTEAD OF" if tt & 64 else "BEFORE" if tt & 2 else "AFTER"
            events = [e for bit, e in ((4, "INSERT"), (16, "UPDATE"), (8, "DELETE"), (32, "TRUNCATE")) if tt & bit]
            cat.triggers.append(Trigger(sch, name, (tsch.lower(), tname.lower()), timing, " OR ".join(events),
                                        "ROW" if tt & 1 else "STATEMENT", bool(enabled), psrc or "",
                                        pname.lower(), columns=list(cols or []), when=when or "",
                                        transition=trans or ""))
        # event triggers (DDL): listed, never compared
        r = self.run("SELECT evtname, evtevent FROM pg_event_trigger ORDER BY 1")
        if r.ok:
            for name, event in r.rows:
                cat.other_triggers.append({"name": name, "what": "an event trigger of the database, on %s" % event})
        r = self.run("""SELECT n.nspname, c.relname, a.attname FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace JOIN LATERAL unnest(k.conkey) WITH ORDINALITY u(attnum, i)
            ON true JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = u.attnum
            WHERE k.contype = 'p' AND n.nspname IN %s ORDER BY 1, 2, u.i""" % sin)
        _need(r)
        for sch, tab, col in r.rows:
            cat.facts.setdefault((sch.lower(), tab.lower()), TableFacts()).primary_key.append(col)
        r = self.run("""SELECT n.nspname, c.relname, k.conname, a.attname FROM pg_constraint k JOIN pg_class c
            ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace JOIN LATERAL unnest(k.conkey) WITH
            ORDINALITY u(attnum, i) ON true JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = u.attnum
            WHERE k.contype = 'u' AND n.nspname IN %s ORDER BY 1, 2, 3, u.i""" % sin)
        if r.ok:  # unique keys (the statements over several rows of a trigger's table, `triggers.statements`)
            uk: dict = {}
            for sch, tab, con, col in r.rows:
                uk.setdefault((sch.lower(), tab.lower(), con), []).append(col)
            for (sch, tab, _), cols in uk.items():
                cat.facts.setdefault((sch, tab), TableFacts()).unique_keys.append(cols)
        rules = {"a": "NO ACTION", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
        r = self.run("""SELECT n.nspname, c.relname, pn.nspname, pc.relname, k.confdeltype, k.confupdtype
            FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_class pc ON pc.oid = k.confrelid JOIN pg_namespace pn ON pn.oid = pc.relnamespace
            WHERE k.contype = 'f' AND n.nspname IN %s""" % sin)
        _need(r)
        for sch, tab, psch, ptab, dl, up in r.rows:
            cat.facts.setdefault((psch.lower(), ptab.lower()), TableFacts()).referred_by.append(
                ((sch.lower(), tab.lower()), rules.get(dl, dl), rules.get(up, up)))
        r = self.run("""SELECT n.nspname, c.relname, a.attname, pg_get_expr(d.adbin, d.adrelid), a.attidentity <> '',
                a.attgenerated <> ''
            FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped AND n.nspname IN %s
              AND (d.adbin IS NOT NULL OR a.attidentity <> '')""" % sin)
        _need(r)
        for sch, tab, col, dflt, ident, gen in r.rows:
            f = cat.facts.setdefault((sch.lower(), tab.lower()), TableFacts())
            if dflt:
                f.defaults[col.lower()] = str(dflt).strip().lower()
            if ident or (dflt and "nextval(" in str(dflt).lower()):
                f.identity.add(col.lower())
            if gen:
                f.generated.add(col.lower())
        r = self.run("""SELECT n.nspname, c.relname, a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind IN ('r', 'p') AND a.attnum > 0
              AND NOT a.attisdropped AND a.attnotnull AND n.nspname IN %s""" % sin)
        if r.ok:
            for sch, tab, col in r.rows:
                cat.facts.setdefault((sch.lower(), tab.lower()), TableFacts()).not_null.add(col.lower())
        r = self.run("SELECT schemaname, sequencename FROM pg_sequences WHERE schemaname IN %s ORDER BY 1, 2" % sin)
        _need(r)
        cat.sequences = [(a, b) for a, b in r.rows]
        cat.effects_read = True

    def effects_begin(self, timeout_s: int, write: bool = True) -> str:
        """A transaction with a time limit and its identifier. write (the door open): it may write (SET TRANSACTION
        READ WRITE: the source's session is otherwise read only) and is identified by its transaction id
        (pg_current_xact_id(), which makes one exist). Without write it stays as the session makes it (read only on
        the source) and is identified by the server process and the transaction's start time, now()."""
        if self.conn.closed or self.conn.broken:
            self.open()
        self.conn.autocommit = False
        if write:
            self.conn.execute("SET TRANSACTION READ WRITE")
        self.conn.execute("SET LOCAL statement_timeout = '%ds'" % timeout_s)
        self.limit_in_force_s = timeout_s
        self._guard_by_xid = write
        return self.effects_txid() if not write else \
            str(self.conn.execute("SELECT pg_current_xact_id()::text").fetchone()[0])

    def effects_txid(self) -> str | None:
        if getattr(self, "_guard_by_xid", True):
            r = self.conn.execute("SELECT pg_current_xact_id_if_assigned()::text").fetchone()
        else:
            r = self.conn.execute("SELECT pg_backend_pid()::text || '/' || now()::text").fetchone()
        return None if r is None or r[0] is None else str(r[0])

    def effects_exec(self, sql: str, max_rows: int | None = None) -> Result:
        """One statement after a savepoint: when it fails, the transaction is rolled back to the savepoint and stays
        open (the failed statement's own work undone, as on Oracle). With max_rows, at most that many rows are held
        (`_execute`)."""
        self.conn.execute("SAVEPOINT sqlverify_call")
        r = self._execute(sql, max_rows)
        if r.error and not (self.conn.closed or self.conn.broken):
            self.conn.execute("ROLLBACK TO SAVEPOINT sqlverify_call")
        return r

    def effects_rollback(self) -> None:
        self.limit_in_force_s = None
        try:
            self.conn.rollback()
            self.conn.autocommit = True
        except Exception as e:  # the connection broke: reopened for the next call
            log.warning("rollback failed, reconnecting: %s", e)
            self.open()

    def sequence_values(self, cat: Catalog) -> dict:
        """'schema.name' -> {"last_value": the sequence's last value (pg_sequences; NULL before its first use)}. A
        sequence is not transactional: it shows every value taken, by any session, rolled back or not."""
        if not cat.schemas:
            return {}
        r = self.run("SELECT schemaname, sequencename, last_value::text FROM pg_sequences WHERE schemaname IN %s "
                     "ORDER BY 1, 2" % self._in(cat.schemas))
        return {"%s.%s" % (a, b): {"last_value": c} for a, b, c in r.rows} if r.ok else {}

    def call_effects(self, fn: Function, params: list, values: list) -> tuple[str, dict]:
        """Call a routine inside the open transaction: CALL for a procedure (an OUT parameter given as a typed
        NULL), SELECT * FROM f(...) for a function (its OUT parameters, its columns, or its one value under the name
        "return"). A refcursor among the results is fetched at once (FETCH ALL), within the transaction. Returns
        (the statement, the outcome as `OracleEngine.call_block` gives it)."""
        sql = self.effects_sql(fn, params, values)
        r = self.effects_exec(sql)
        if r.limit:
            return sql, {"kind": "limit", "limit": r.limit}
        if r.error:
            return sql, {"kind": "error", "error": r.error}
        return sql, {"kind": "value", "outputs": self._outputs(fn, params, r)}

    def effects_sql(self, fn: Function, params: list, values: list) -> str:
        if fn.kind == "procedure":
            args = []
            for p, v in zip(params, values):
                args.append("CAST(NULL AS %s)" % (p.cast_type or p.type) if p.mode == "OUT" else self.literal(v, p))
            return "CALL %s(%s)" % (self.qname(fn.schema, fn.name), ", ".join(args))
        args = [self.literal(v, p) for p, v in zip(params, values) if p.mode in ("IN", "IN/OUT")]
        outs = [p for p in getattr(fn, "all_params", []) if p.mode in ("OUT", "IN/OUT", "TABLE")]
        if outs or fn.returns_set or fn.returns.lower() == "record":
            return "SELECT * FROM %s(%s)" % (self.qname(fn.schema, fn.name), ", ".join(args))
        return "SELECT %s(%s) AS \"return\"" % (self.qname(fn.schema, fn.name), ", ".join(args))

    def _outputs(self, fn: Function, params: list, r: Result) -> dict:
        """The outputs of a call's result row: one per column (lower-case name); a refcursor fetched as rows. A
        set-returning function's rows are the output "rows"."""
        out: dict = {}
        many = fn.returns_set and fn.kind != "procedure"
        if many or len(r.rows) != 1:
            if many:
                return {"rows": {"columns": r.columns, "rows": r.rows}}
            return {"return": {"value": None, "type": "void"}} if not r.rows else \
                {"rows": {"columns": r.columns, "rows": r.rows}}
        for (name, typ), v in zip(r.columns, r.rows[0]):
            key = (name or "").lower()
            if str(typ).lower() == "refcursor":
                if v is None:
                    out[key] = {"columns": [], "rows": [], "note": "the cursor was not opened"}
                    continue
                # at most MAX_CALL_ROWS + 1 rows are asked for (never FETCH ALL): more is "more than N rows"
                f = self._execute("FETCH %d FROM %s" % (MAX_CALL_ROWS + 1, self.quote(str(v))))
                if f.ok and len(f.rows) > MAX_CALL_ROWS:
                    out[key] = {"columns": f.columns, "rows": [], "too_many": MAX_CALL_ROWS}
                    self._execute("CLOSE %s" % self.quote(str(v)))
                    continue
                out[key] = {"columns": f.columns, "rows": f.rows} if f.ok else {"error": f.error}
                continue
            out[key] = {"value": v, "type": typ}
        if fn.kind == "procedure" and not r.columns:
            return {}
        return out

    def rows_call_sql(self, fn: Function, args: list, limit: int | None = None) -> str:
        """A set-returning function read as rows; with limit, LIMIT limit (a PL/pgSQL function still makes all its
        rows on the server before the first comes back: the statement time limit stops it)."""
        return "SELECT * FROM %s(%s)%s" % (self.qname(fn.schema, fn.name),
                                           ", ".join(self.literal(v, p) for v, p in zip(args, fn.params)),
                                           " LIMIT %d" % limit if limit else "")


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
