"""PostgreSQL adapter (psycopg 3).

Session: TimeZone as given (UTC unless --time-zone names another), DateStyle ISO, IntervalStyle postgres, lc_monetary 'C', a statement timeout, no prepared
statements. Dates, timestamps, times, intervals, JSON, XML, UUID and money are read as the server's text and put in
canonical form here (psycopg's own conversions fail on infinity and years beyond 9999 and fold interval months into
days). money is read as an exact decimal: under lc_monetary 'C' the server prints it as '$1,500,000.00' or
'-$1.25', which `values.parse_money` reads back exactly.
"""
from __future__ import annotations

import contextlib
import decimal
import re
import time
from collections.abc import Iterator
from typing import Any

from ..values import canon, f32, interval_text, parse_money, plain_text, ts_text
from ..pg_builtins import _RUNS_TEXT
from ..sources import ADDED, NOT_READ, QUALIFIED, WRITTEN, _PG_IDENT, _search_path, clean, path_unknown, paths_set
from .base import (MAX_CALL_ROWS, Catalog, Column, Engine, Function, Hidden, Param, Result, Table, TableFacts, Trigger, View,
                   fetch_bounded, log)

TEXT_TYPES = ("date", "timestamp", "timestamptz", "time", "timetz", "interval", "json", "jsonb", "uuid", "money",
              "xml", "inet", "cidr", "macaddr", "int4range", "int8range", "numrange", "daterange", "tsrange",
              "tstzrange")
SYSTEM_SCHEMAS = ("pg_catalog", "information_schema", "pg_toast")
# the tool's own session settings (plan variants): run as they are, never inside a rolled-back transaction
_SESSION_STATEMENT = re.compile(r"(?is)^\s*(?:SET|RESET)\s")
_QUERY = re.compile(r"(?is)^\s*(?:SELECT|WITH)\s")  # the others of the tool (REFRESH, ANALYZE) run code of the application
TOOL_PATH = "pg_catalog, pg_temp"  # the search_path of the tool's own statements
READ_ONLY_REFUSED = "ReadOnlySqlTransaction"  # psycopg's name of SQLSTATE 25006 (read_only_sql_transaction)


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


FIRST_OID = 16384  # the first object id that PostgreSQL gives to an object of the database's users
# the operators that the grammar uses without their symbol
_UNWRITTEN = ("=", "<>", "<", "<=", ">", ">=", "~~", "!~~", "~~*", "!~~*", "~", "!~", "~*", "!~*")


def _expr(text: str | None, calls: str | None) -> str:
    """An expression of the catalog and the calls of its functions as one text to read."""
    return "select (%s); %s" % (text or "", calls or "")


def _oids(oids: list) -> str:
    return "ARRAY[%s]::int8[]" % ", ".join(str(int(o)) for o in oids)


def _above(key: tuple, up: dict) -> set:
    """A table and those it is a partition or a child of, to any depth."""
    order = [key]
    for k in order:  # grows while it is read
        order += [x for x in up.get(k, ()) if x not in order]
    return set(order)


_RULE_WRITES = re.compile(r"(?is)\bdo\s+(?:also\s+|instead\s+)?.*\b(?:insert|update|delete|merge|notify)\b")


def _made(alias: str) -> str:
    """The condition for a trigger that somebody made. PostgreSQL up to 14 marks as internal, like the triggers of a foreign
    key, also the copy that it makes of a partitioned table's row trigger for each partition: it depends on that trigger."""
    return ("(NOT {0}.tgisinternal OR EXISTS (SELECT 1 FROM pg_depend up WHERE up.classid = 'pg_trigger'::regclass AND "
            "up.objid = {0}.oid AND up.refclassid = 'pg_trigger'::regclass) AND NOT EXISTS (SELECT 1 FROM pg_constraint fk "
            "WHERE fk.oid = {0}.tgconstraint AND fk.contype <> 't'))").format(alias)


# what PostgreSQL's own objects (OID below FIRST_OID) run of somebody else's. Asked before every other query, for each of
# them may run it; the query itself calls no function and negates no operator, and its literals are quoted, so that each takes the
# type of what it is compared with and no operator of somebody else's fits better. Casts between two of PostgreSQL's own types are
# not asked for: they are followed (`PostgresEngine._hidden`), and conversions to PostgreSQL have them.
_CHANGED = """SELECT d.classid, d.objid, d.objsubid, d.refclassid, d.refobjid FROM pg_catalog.pg_depend d
        WHERE d.objid < '{o}' AND d.objid > '0' AND d.refobjid >= '{o}' AND d.refclassid <> '3079' AND d.refclassid <> '2615'
        AND NOT (d.refclassid IN ('3600', '3601') AND (EXISTS (SELECT 1 FROM pg_catalog.pg_depend e WHERE e.classid = d.refclassid
            AND e.objid = d.refobjid AND e.deptype = 'e') OR EXISTS (SELECT 1 FROM pg_catalog.pg_ts_dict y WHERE d.refclassid = '3600'
            AND y.oid = d.refobjid AND (y.dicttemplate < '{o}' OR EXISTS (SELECT 1 FROM pg_catalog.pg_depend e WHERE
                e.classid = '3764' AND e.objid = y.dicttemplate AND e.deptype = 'e')))))
    UNION ALL SELECT '2617', o.oid, 0, '2617', x.op FROM pg_catalog.pg_operator o CROSS JOIN LATERAL (VALUES (o.oprcom), (o.oprnegate)) x(op)
        WHERE o.oid < '{o}' AND x.op >= '{o}' AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend e WHERE e.classid = '2617'
            AND e.objid = x.op AND e.deptype = 'e')
    UNION ALL SELECT '2753', a.amopfamily, 0, '2617', a.amopopr FROM pg_catalog.pg_amop a WHERE a.amopfamily < '{o}'
        AND a.amopopr >= '{o}' AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend e WHERE e.classid = '2617' AND e.objid = a.amopopr
                                    AND e.deptype = 'e')
    UNION ALL SELECT '1247', k.contypid, 0, '2606', k.oid FROM pg_catalog.pg_constraint k WHERE k.oid >= '{o}' AND k.contypid < '{o}'
        AND k.contypid > '0'
    UNION ALL SELECT '1259', k.conrelid, 0, '2606', k.oid FROM pg_catalog.pg_constraint k WHERE k.oid >= '{o}' AND k.conrelid < '{o}'
        AND k.conrelid > '0' AND k.contype IN ('c', 'x')
    UNION ALL SELECT '1247', y.oid, 0, '0', '0' FROM pg_catalog.pg_type y WHERE y.oid < '{o}' AND (y.typdefault IS NOT NULL OR
        y.typdefaultbin IS NOT NULL) AND (y.typname <> 'time_stamp' OR y.typdefault IS NULL OR y.typdefault <> 'CURRENT_TIMESTAMP(2)')
    UNION ALL SELECT '0', '0', 0, '1255', p.oid FROM pg_catalog.pg_proc p WHERE p.oid >= '{o}' AND p.pronamespace = '11' AND (p.proname IN (
        'timezone', 'btrim', 'ltrim', 'rtrim', 'like_escape', 'similar_escape', 'similar_to_escape', 'pg_collation_for', 'is_normalized',
        'overlaps', 'date_part', 'extract', 'normalize', 'position', 'substring', 'overlay', 'xmlexists', 'json_object')
        OR p.proname IN ({f}) AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend e WHERE e.classid = '1255' AND e.objid = p.oid
            AND e.deptype = 'e'))
    UNION ALL SELECT '0', '0', 0, '2617', o.oid FROM pg_catalog.pg_operator o WHERE o.oid >= '{o}' AND o.oprnamespace = '11' AND
        (o.oprleft IN ({t}) OR o.oprright IN ({t})) AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend e WHERE e.classid = '2617'
            AND e.objid = o.oid AND e.deptype = 'e')
    UNION ALL SELECT '0', '0', 0, '2605', k.oid FROM pg_catalog.pg_cast k WHERE k.oid >= '{o}' AND k.castfunc >= '{o}'
        AND k.castsource IN ({t})
    UNION ALL SELECT '0', '0', 0, '2620', t.oid FROM pg_catalog.pg_trigger t WHERE t.oid >= '{o}' AND t.tgrelid < '{o}'
    UNION ALL SELECT '0', '0', 0, '2604', a.oid FROM pg_catalog.pg_attrdef a WHERE a.oid >= '{o}' AND a.adrelid < '{o}'
    UNION ALL SELECT '0', '0', 0, '3256', p.oid FROM pg_catalog.pg_policy p WHERE p.oid >= '{o}' AND p.polrelid < '{o}'
    UNION ALL SELECT '0', '0', 0, '2618', r.oid FROM pg_catalog.pg_rewrite r WHERE r.oid >= '{o}' AND r.ev_class < '{o}'
    UNION ALL SELECT '1259', h.inhparent, 0, '1259', h.inhrelid FROM pg_catalog.pg_inherits h WHERE h.inhrelid >= '{o}' AND h.inhparent < '{o}'
    UNION ALL SELECT '1259', i.indrelid, 0, '1259', i.indexrelid FROM pg_catalog.pg_index i WHERE i.indexrelid >= '{o}'
        AND i.indrelid < '{o}' AND (i.indexprs IS NOT NULL OR i.indpred IS NOT NULL OR i.indclass[0] >= '{o}')"""
# (added to pg_catalog: the functions that SQL calls without their name, AT TIME ZONE, TRIM, LIKE .. ESCAPE, IS NORMALIZED ..; those named
# like one that a statement of the tool's calls; an operator or a cast over the types of the catalogs' own columns)
# these types: "char", name, int2vector, regproc, oid, oidvector, pg_node_tree, arrays of the first ones, the other reg.. types, "any" ..
_CATALOG_TYPES = ", ".join("'%d'" % n for n in (18, 19, 22, 24, 26, 30, 194, 1002, 1003, 1028, 2202, 2203, 2204, 2205, 2206, 2276, 2277,
                                                2283, 4089, 4096))
# every function that a statement of the tool's calls by name: a new one belongs here (the tests hold the list against the source
# and against what a run sends)
OWN_CALLS = tuple("""array_agg array_to_string bool_and bool_or concat_ws count current_database current_schemas current_setting format_type
    hashtextextended lower max md5 min now pg_advisory_xact_lock pg_backend_pid pg_control_system pg_current_xact_id pg_current_xact_id_if_assigned
    pg_describe_object pg_get_catalog_foreign_keys pg_get_expr pg_get_function_sqlbody pg_get_ruledef pg_get_statisticsobjdef_expressions
    pg_get_triggerdef pg_get_viewdef pg_is_in_recovery pg_relation_is_updatable quote_ident quote_literal quote_nullable record_out
    regexp_matches string_agg substring sum textin unnest version""".split())
# the functions of PostgreSQL's own (14 to 18) whose body is a text; the others are 'internal', C, or hold no text
_TEXT_BODIES = {"quote_literal": "select pg_catalog.quote_literal($1::pg_catalog.text)",
                "quote_nullable": "select pg_catalog.quote_nullable($1::pg_catalog.text)",
                "textanycat": "select $1 operator(pg_catalog.||) $2::pg_catalog.text",
                "anytextcat": "select $1::pg_catalog.text operator(pg_catalog.||) $2"}
# the views of PostgreSQL's own (14 to 18) whose text runs a function that may act or run a text: none of those shipped does
_VIEWS_THAT_RUN = """SELECT DISTINCT 2618, x.oid, 0, 0, 0 FROM (SELECT r.oid, pg_catalog.regexp_matches(r.ev_action::text,
        ':(?:funcid|opfuncid|aggfnoid|winfnoid) ([0-9]+)', 'g') AS f FROM pg_catalog.pg_rewrite r WHERE r.oid < '{o}') x
    JOIN pg_catalog.pg_proc p ON p.oid::text = x.f[1] WHERE p.provolatile = 'v' AND p.proname !~
        '^(set_config|pg_(hba_file_rules|ident_file_mappings|lock_status|prepared_xact|sequence_last_value))$|^pg_stat_get_'
        AND p.proname !~ '^pg_(show_|get_(aios|backend_memory_contexts|shmem_allocations|wait_events))'
        OR p.proname ~ '_to_xml|^pg_input_'"""


class PostgresEngine(Engine):
    engine = "postgres"
    dialect = "postgres"
    statement_timeout_s = 120

    def string_literal(self, s: str) -> str:
        """Where standard_conforming_strings is off, a backslash in '...' would take the quote behind it for a character."""
        off = "\\" in s and hasattr(self, "conn") and self.conn.info.parameter_status("standard_conforming_strings") == "off"
        return "E" + super().string_literal(s.replace("\\", "\\\\")) if off else super().string_literal(s)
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
        # the path of the application, for its own code (`application_path`); every statement of the tool's own is read
        # by the server under PostgreSQL's names alone, so that no operator or function of the application is taken in it
        path = ", ".join(self.quote(s) for s in ep.schemas + ["public"]) if ep.schemas else \
            str(self.conn.execute("SHOW search_path").fetchone()[0])
        if not ep.schemas and re.search(r'(?i)(?<![\w"])"?pg_catalog"?(?![\w"])', path):
            path = "pg_catalog, " + path
        self._in_app, self.app_path = False, path
        self.conn.execute("SET search_path = %s" % TOOL_PATH)
        self._type_names: dict = {}  # result column types not known to psycopg, by object identifier (`_type_of`)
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
        if not hasattr(self, "changed"):
            self.changed = self._changed()
        if self.changed:
            return
        # the two reads at connecting: on a source of upgrade mode (ep.read_only_source, set before connecting, or a
        # session made read only), and on its target without the door (ep.read_only_target), inside a transaction
        # declared READ ONLY and rolled back, as every other statement
        read = self._read_only
        rz = read("SELECT pg_catalog.current_setting('TimeZone'), (SELECT reset_val FROM pg_settings WHERE "
                  "name = 'TimeZone')")
        if rz.ok and rz.rows:
            self.session = {"session_time_zone": rz.rows[0][0], "server_default_time_zone": rz.rows[0][1],
                            "note": "TimeZone was set for the session; now(), current_timestamp and the reading of "
                                    "timestamp with time zone follow it"}
        r = read("SELECT pg_catalog.version(), datcollate, pg_catalog.current_setting('server_version_num') FROM pg_database "
                     "WHERE datname = pg_catalog.current_database()")
        self.version = "%s; database collation %s" % (r.rows[0][0].split(" on ")[0], r.rows[0][1]) if r.ok else ""
        self.version_num = int(r.rows[0][2]) if r.ok and r.rows and str(r.rows[0][2]).isdigit() else 0
        self.major = self.version_num // 10000

    def _changed(self) -> list[str]:
        """What somebody hung on PostgreSQL's own functions, operators, types or relations, or changed of its functions:
        any query, the tool's own too, may run it, so nothing is asked of such a database (`runner.run`). A changed body
        is found from PostgreSQL 14 on, and where it is written in SQL or PL/pgSQL."""
        num = self.conn.info.server_version
        read = lambda sql: self.conn.execute(sql).fetchall()  # noqa: E731
        self.conn.execute("BEGIN")
        self.conn.execute("SET TRANSACTION READ ONLY")
        try:
            found = [tuple(r) for r in read(_CHANGED.format(o=FIRST_OID, t=_CATALOG_TYPES, f=", ".join("'%s'" % n for n in OWN_CALLS)))]
            bodies = read("SELECT p.oid, p.proname, p.prosrc FROM pg_catalog.pg_proc p WHERE p.oid < '%d' AND p.prosqlbody "
                          "IS NULL AND p.prolang <> '12' AND p.prolang <> '13'" % FIRST_OID) if num >= 140000 else []
            found += [(1255, o, 0, 0, 0) for o, name, src in bodies if name != "_pg_expandarray" and
                      (name not in _TEXT_BODIES or num < 190000 and " ".join((src or "").split()) != _TEXT_BODIES[name])]
            if not found and num >= 140000:  # every column of the catalogs that holds a function or an operator
                keys = {"pg_aggregate": "aggfnoid", "pg_range": "rngtypid"}
                cols = read("SELECT c.relname, k.fkcols[1], k.pktable::oid, c.oid FROM "
                            "pg_catalog.pg_get_catalog_foreign_keys() k JOIN pg_catalog.pg_class c ON c.oid = k.fktable::oid WHERE "
                            "k.pktable::oid IN ('1255', '2617') AND NOT k.is_array AND c.relname <> 'pg_statistic'")
                found = [tuple(r) for r in read(" UNION ALL ".join(
                    "SELECT '%d'::oid, x.%s::oid, 0, '%d'::oid, x.%s::oid FROM pg_catalog.%s x WHERE x.%s::oid < '%d' "
                    "AND x.%s::oid >= '%d'" % (1247 if t == "pg_range" else 1255 if t == "pg_aggregate" else cls, k, pk, col, t, k,
                                             FIRST_OID, col, FIRST_OID)
                    for t, col, pk, cls in cols for k in [keys.get(t, "oid")] if (t, col) != ("pg_aggregate", "aggfnoid")))]
            if not found and 140000 <= num < 190000:
                found = [tuple(r) for r in read(_VIEWS_THAT_RUN.format(o=FIRST_OID))]
            found, out = list(dict.fromkeys(found)), []
            for a, b, sub, c, d in found[:3]:
                if (1255, 3537) in [f[:2] for f in found]:  # the function that gives the names is itself changed
                    return ["pg_catalog.pg_describe_object"]
                own, other = read("SELECT %s, %s" % tuple(
                    "pg_catalog.pg_describe_object('%d'::oid, '%d'::oid, %d)" % x if x[0] else "''" for x in ((a, b, sub), (c, d, 0))))[0]
                out.append("%s uses %s" % (own, other) if own and other else other or "%s has a changed %s" % (
                    own, "default" if a == 1247 else "body"))
            return out + (["%d more" % (len(found) - 3)] if len(found) > 3 else [])
        finally:
            self.conn.execute("ROLLBACK")

    def make_read_only(self, side: str = "source") -> str:
        """The source's session (upgrade mode, a PostgreSQL source), and the target's in upgrade mode without the door
        (side "target", the same code path): default_transaction_read_only on, and every statement the tool sends
        outside the door (a call, a view read, a catalog read, a table's rows) runs in a transaction declared READ
        ONLY (SET TRANSACTION READ ONLY) and rolled back: the server refuses a write (SQLSTATE 25006, recorded in
        `refusals`). The tool's own session settings (SET, RESET) run as they are."""
        self.read_only = True
        self.read_only_target = side == "target"
        self.refusals: list[str] = []
        self.conn.execute("SET default_transaction_read_only = on")
        return "default_transaction_read_only = on; every call and read in a transaction declared READ ONLY and " \
               "rolled back"

    def apply_statement_timeout(self) -> None:
        """The session's statement time limit set to statement_timeout_s (--statement-timeout, given after
        connecting, on a source or a target of any run; a session opened again sets it at connecting)."""
        self.run("SET statement_timeout = '%ds'" % self.statement_timeout_s)

    def close(self) -> None:
        conn = getattr(self, "conn", None)
        if conn is not None:
            conn.close()
            self.conn = None

    # ---- running
    @contextlib.contextmanager
    def application_path(self) -> Iterator[None]:
        """What runs inside is of the application: under its search_path, which is taken back behind it. A text of the
        tool that runs here names its operators and functions with their schema (`op`, `fn`)."""
        if self._in_app:
            yield
            return
        self._set_path(True)
        try:
            yield
        finally:
            self._set_path(False)

    _in_app, app_path = False, '"$user", public'

    def _path_sql(self, app: bool) -> str:
        from psycopg import pq
        alone = self.conn.autocommit and self.conn.info.transaction_status == pq.TransactionStatus.IDLE
        return "SET %ssearch_path = %s" % ("" if alone else "LOCAL ", self.app_path if app else TOOL_PATH)

    def _set_path(self, app: bool) -> None:
        from psycopg import pq
        self._in_app = app
        if self.conn is None or self.conn.closed or self.conn.info.transaction_status == pq.TransactionStatus.INERROR:
            return  # the rollback that must follow gives the path of before it back
        self.conn.execute(self._path_sql(app))

    def op(self, symbol: str) -> str:
        return "OPERATOR(pg_catalog.%s)" % symbol

    def fn(self, name: str) -> str:
        return "pg_catalog.%s" % name

    def _own(self, sql: str) -> str:
        """A query of the tool's own, in the transaction in force: the server reads its names under PostgreSQL's alone
        (DECLARE) and runs it under the application's path (FETCH), which decides only how it writes the names of the
        application in what it returns, and what a view of the application calls."""
        return ("SET LOCAL search_path = %s; SET LOCAL cursor_tuple_fraction = 1; DECLARE sqlverify_own NO SCROLL CURSOR FOR %s\n; "
                "SET LOCAL cursor_tuple_fraction = DEFAULT; SET LOCAL search_path = %s; FETCH ALL FROM sqlverify_own; "
                "CLOSE sqlverify_own; SET LOCAL search_path = %s" % (
                    TOOL_PATH, sql, self.app_path, self.app_path if self._in_app else TOOL_PATH))

    def _execute(self, sql: str, max_rows: int | None = None, deadline: float | None = None, own: bool = False) -> Result:
        """One statement. With max_rows (`run_rows_rolled_back`, inside a transaction): read through a cursor of the
        server, in batches, at most max_rows held (`fetch_bounded`), the fetches held to deadline by the wall clock;
        each fetch is held to the statement time limit in force too."""
        try:
            if max_rows is not None:
                return self._execute_bounded(sql, max_rows, deadline)
            cur = self.conn.execute(self._own(sql) if own else sql)
            while own and cur.description is None and cur.nextset():
                pass
            if cur.description is None:
                return Result()
            cols = [(d.name, self._type_of(d)) for d in cur.description]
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
            if state == "25006" and getattr(self, "read_only", False):
                self.refusals.append(msg)  # the server refused a write in a read-only transaction
            return Result(error=msg, limit=limit)

    def _execute_bounded(self, sql: str, max_rows: int, deadline: float | None) -> Result:
        cur = self.conn.cursor(name="sqlverify_rows")  # a cursor of the server: rows come in batches
        try:
            cur.execute(sql)
            if cur.description is None:
                return Result()
            cols = [(d.name, self._type_of(d)) for d in cur.description]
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

    def _type_of(self, d: Any) -> str:
        """A result column's type as this tool names it: psycopg's name for a type it knows (PostgreSQL's own types);
        any other type (one of the database itself: an enum, a composite, a range, an array of these; or one of an
        extension) by its schema-qualified name, read from pg_type once per type, never by its object identifier,
        which differs between two servers; an enum with its labels in order (`compare.enum_parts`). A domain's
        column is reported by the server as its base type."""
        if self.conn.adapters.types.get(d.type_code) is not None:
            return d.type_display
        names = self.__dict__.setdefault("_type_names", {})
        if d.type_code not in names:
            names[d.type_code] = self._type_name(int(d.type_code))
        return names[d.type_code]

    def _type_name(self, oid: int) -> str:
        sql = """SELECT CASE WHEN n.nspname = 'pg_catalog' THEN pg_catalog.format_type(b.oid, NULL)
                    ELSE pg_catalog.quote_ident(n.nspname) || '.' || pg_catalog.quote_ident(b.typname) END
                    || CASE WHEN b.oid <> t.oid THEN '[]' ELSE '' END, b.typtype,
                ARRAY(SELECT e.enumlabel::text FROM pg_enum e WHERE e.enumtypid = b.oid ORDER BY e.enumsortorder)
            FROM pg_type t JOIN pg_type b ON b.oid = CASE WHEN t.typcategory = 'A' AND t.typelem <> 0
                                                          THEN t.typelem ELSE t.oid END
            JOIN pg_namespace n ON n.oid = b.typnamespace WHERE t.oid = %d""" % oid
        app = self._in_app
        try:
            with self.conn.transaction():  # a savepoint inside the call's transaction: a failure here leaves it open
                if app:
                    self._set_path(False)
                row = self.conn.execute(sql).fetchone()
                if app:
                    self._set_path(True)
        except Exception as e:  # the read failed: named as a type not read, never by its identifier
            self._in_app = app
            log.debug("type %d: %s", oid, e)
            return "a type whose name could not be read"
        if row is None:
            return "a type whose name could not be read"
        name, typtype, labels = row
        if typtype == "e":
            return "%s (enum: %s)" % (name, ", ".join(self.string_literal(x) for x in labels or []))
        return name

    def run(self, sql: str) -> Result:
        """A query of the tool's own (`_own`), a statement of the session (SET, RESET), or another (REFRESH, ANALYZE), which
        runs under the application's path."""
        own = bool(_QUERY.match(sql))
        if self._in_transaction():
            return self._execute(sql, own=own)

        def once() -> Result:
            if own or getattr(self, "read_only", False) and not _SESSION_STATEMENT.match(sql):
                return self._read_only(sql, own=own)
            if _SESSION_STATEMENT.match(sql):
                return self._execute(sql)
            with self.application_path():
                return self._execute(sql)
        r = once()
        if r.limit.startswith("connection lost"):
            if self.conn is None or self.conn.closed or self.conn.broken:
                self.open()
            r = once()
        return r

    def _in_transaction(self) -> bool:
        """Whether a transaction of the tool is open on the connection (a run of the door: `effects_begin`), in
        which a statement runs as part of it."""
        from psycopg import pq
        conn = getattr(self, "conn", None)
        return conn is not None and not conn.closed and conn.info.transaction_status != pq.TransactionStatus.IDLE

    def read(self, sql: str) -> Result:
        """One read of a view: as `run`, in a transaction that is rolled back on every side, so that what a function
        the view calls writes does not stay."""
        if self._in_transaction():
            with self.application_path():
                return self._execute(sql)
        r = self._read_only(sql, getattr(self, "read_only", False), own=False)
        return self._read_only(sql, True, own=False) if getattr(self, "read_only", False) and r.limit.startswith("connection lost") else r

    def _read_only(self, sql: str, declared: bool = True, own: bool = True) -> Result:
        """One statement in a transaction declared READ ONLY (not with declared False), rolled back whatever
        happened: the tool's own (`_own`), or with own False one of the application, under its path."""
        if self.conn.closed or self.conn.broken:
            self.open()
        self.conn.autocommit = False
        try:
            r = self._execute("SET TRANSACTION READ ONLY") if declared else Result()
            if r.ok and own:
                r = self._execute(sql, own=True)
            elif r.ok:
                self._set_path(True)
                r = self._execute(sql)
        finally:
            self._in_app = False  # the rollback gives the tool's path back
            try:
                self.conn.rollback()
                self.conn.autocommit = True
            except Exception as e:  # the connection broke: reopened for the next statement
                log.warning("rollback failed, reconnecting: %s", e)
                self.open()
        return r

    def run_rolled_back(self, sql: str, timeout_s: int, max_rows: int | None = None) -> Result:
        if self.conn.closed or self.conn.broken:
            self.open()
        self.conn.autocommit = False
        self.limit_in_force_s = timeout_s
        try:
            if getattr(self, "read_only", False):
                self.conn.execute("SET TRANSACTION READ ONLY")  # declared on the transaction itself
            self.conn.execute("SET LOCAL statement_timeout = '%ds'; %s" % (timeout_s, self._path_sql(True)))
            self._in_app = True
            r = self._execute(sql, max_rows, time.time() + timeout_s if max_rows is not None else None)
        finally:
            self._in_app = False  # the rollback gives the tool's path back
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
        """Rows through a cursor of the server, in a transaction that is rolled back at the end; on a read-only
        session (a PostgreSQL source) it is declared READ ONLY."""
        import psycopg
        ro = getattr(self, "read_only", False)
        with self.conn.transaction():
            if ro:
                self.conn.execute("SET TRANSACTION READ ONLY")
            with self.application_path(), self.conn.cursor(name="sqlverify_stream") as cur:
                cur.itersize = batch
                cur.execute(sql)
                types = None
                for row in cur:
                    if types is None:
                        types = [self._type_of(d) for d in cur.description]
                    yield [pg_canon(v, t) for v, t in zip(row, types)]
            raise psycopg.Rollback()

    def raw_stream(self, sql: str, batch: int = 5000) -> Iterator[list]:
        import psycopg
        ro = getattr(self, "read_only", False)
        with self.conn.transaction():
            if ro:
                self.conn.execute("SET TRANSACTION READ ONLY")
            with self.application_path(), self.conn.cursor(name="sqlverify_raw") as cur:
                cur.itersize = batch
                cur.execute(sql)
                for row in cur:
                    yield list(row)
            if ro:
                raise psycopg.Rollback()

    def same_database(self, other: Any) -> bool:
        """A lock taken in this session's transaction, seen or not by the other session in its own database: servers
        copied from one another have the same identifier, and one server has many addresses. A standby holds the
        database of its primary, with another server's locks: there the identifiers decide."""
        import secrets
        if other.engine != self.engine:
            return False
        key = secrets.randbits(62)
        with self.conn.transaction(force_rollback=True):
            self.conn.execute("SET TRANSACTION READ ONLY")
            self.conn.execute("SELECT pg_catalog.pg_advisory_xact_lock(bigint '%d')" % key)
            r = other.run("SELECT pg_catalog.count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
                          "WHERE d.datname = pg_catalog.current_database() AND l.locktype = 'advisory' AND l.classid::bigint = %d AND "
                          "l.objid::bigint = %d" % (key >> 32, key & 0xFFFFFFFF))
        _need(r)
        if r.rows[0][0]:
            return True
        ask = "SELECT (SELECT system_identifier FROM pg_catalog.pg_control_system()), d.oid::bigint, " \
              "pg_catalog.pg_is_in_recovery() FROM pg_database d WHERE d.datname = pg_catalog.current_database()"
        a, b = self.run(ask), other.run(ask)
        return a.ok and b.ok and a.rows[0][:2] == b.rows[0][:2] and bool(a.rows[0][2] or b.rows[0][2])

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
        r = self.run("SELECT n.nspname, c.relname, a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), "
                     "a.attgenerated <> '' FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                     "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
                     "WHERE c.relkind IN ('r', 'p') AND n.nspname IN %s ORDER BY 1, 2, a.attnum" % sin)
        _need(r)
        for sch, tab, col, typ, gen in r.rows:
            t = cat.tables.setdefault((sch.lower(), tab.lower()), Table(sch, tab))
            t.columns.append(Column(col, typ, bool(gen)))
        r = self.run("SELECT v.schemaname, v.viewname, v.definition, 'view', pg_catalog.array_to_string(k.reloptions, ', ') FROM pg_views v "
                     "JOIN pg_namespace m ON m.nspname = v.schemaname JOIN pg_class k ON k.relnamespace = m.oid AND k.relname = v.viewname "
                     "WHERE v.schemaname IN %s "
                     "UNION ALL SELECT schemaname, matviewname, definition, 'materialized view', '' FROM pg_matviews "
                     "WHERE schemaname IN %s" % (sin, sin))
        _need(r)
        for sch, name, text, kind, options in r.rows:
            cat.views[(sch.lower(), name.lower())] = View(sch, name, text or "", kind, options=options or "")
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
        r = self.run("""SELECT n.nspname, p.oid::int, p.proname, p.prokind, pg_catalog.format_type(p.prorettype, NULL),
                p.proretset, COALESCE(p.proargmodes::text[], '{}'), COALESCE(p.proargnames, '{}'),
                ARRAY(SELECT pg_catalog.format_type(u.t, NULL) FROM pg_catalog.unnest(p.proargtypes::oid[])
                      WITH ORDINALITY u(t, i)
                      ORDER BY u.i),
                ARRAY(SELECT pg_catalog.quote_ident(tn.nspname) || '.' || pg_catalog.quote_ident(tt.typname)
                      FROM pg_catalog.unnest(p.proargtypes::oid[]) WITH ORDINALITY u(t, i) JOIN pg_type tt ON tt.oid = u.t
                      JOIN pg_namespace tn ON tn.oid = tt.typnamespace ORDER BY u.i),
                p.prosrc, l.lanname, p.pronargdefaults,
                ARRAY(SELECT pg_catalog.format_type(u.t, NULL) FROM pg_catalog.unnest(COALESCE(p.proallargtypes, p.proargtypes::oid[]))
                      WITH ORDINALITY u(t, i) ORDER BY u.i),
                COALESCE(p.proconfig, '{}'),
                (SELECT pg_catalog.format_type(d.refobjid, NULL) || CASE t.typtype WHEN 'm' THEN ' m' ELSE ' r' END
                 FROM pg_depend d JOIN pg_type t ON t.oid = d.refobjid
                 WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.refclassid = 'pg_type'::regclass
                   AND d.deptype = 'i' ORDER BY 1 LIMIT 1)
            FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_language l ON l.oid = p.prolang
            WHERE n.nspname IN %s AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass
                AND d.objid = p.oid AND d.deptype = 'e')
            ORDER BY p.proname, p.oid""" % sin)
        _need(r)
        rs = self.run("SELECT pg_catalog.current_setting('standard_conforming_strings')")
        _need(rs)
        strings = self._strings = str(rs.rows[0][0]).lower()
        # a routine written with BEGIN ATOMIC or RETURN (PostgreSQL 14 and later) holds no text in prosrc
        rb = self.run("""SELECT p.oid::int, pg_catalog.pg_get_function_sqlbody(p.oid) FROM pg_proc p JOIN pg_namespace n
            ON n.oid = p.pronamespace WHERE n.nspname IN %s AND p.prosqlbody IS NOT NULL""" % sin)
        if not rb.ok and "prosqlbody" not in rb.error and "pg_get_function_sqlbody" not in rb.error:
            _need(rb)  # an older server has neither, and no such routine
        bodies = dict(rb.rows) if rb.ok else {}
        rh = self.run("""SELECT p.oid::int, pg_catalog.concat_ws(' ', p.provolatile, p.proisstrict, p.prosecdef, p.proparallel,
            p.proleakproof, pg_catalog.pg_get_expr(p.proargdefaults, 0)) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname IN %s""" % sin)
        _need(rh)
        heads = dict(rh.rows)
        for sch, oid, name, kind, ret, retset, modes, names, types, casts, src, lang, ndef, alltypes, conf, made in \
                r.rows:
            src = "" if kind == "a" else src or bodies.get(oid) or ""  # an aggregate has no text (`support`)
            modes = list(modes or [])
            names = list(names or [])
            # proargtypes holds the IN, INOUT and VARIADIC parameters; proargnames and proargmodes hold all
            in_names = [n for n, m in zip(names, modes) if m in ("i", "b", "v")] if modes else names
            params = []
            first_default = len(types) - int(ndef or 0)  # the last pronargdefaults input parameters have defaults
            in_modes = [m for m in modes if m in ("i", "b", "v")] if modes else []
            for i, (t, c) in enumerate(zip(types, casts)):
                params.append(Param(in_names[i] if i < len(in_names) and in_names[i] else "$%d" % (i + 1), t,
                                    "IN", c, i >= first_default))
                if i < len(in_modes) and in_modes[i] == "v":
                    params[-1].variadic = True  # type: ignore[attr-defined]  # passed as VARIADIC array (`_arg`)
            fn = Function(sch, name, params, ret, src or "", lang, True, bool(retset), str(oid),
                          {"f": "function", "p": "procedure", "a": "aggregate", "w": "window"}.get(kind, kind))
            fn.modes = modes  # type: ignore[attr-defined]
            fn.config = [str(x) for x in (conf or [])]
            fn.header = heads.get(oid, "")
            own = [x.partition("=")[2].strip().lower() for x in fn.config if x.lower().startswith("standard_conforming")]
            fn.backslash = (own[0] if own else strings) == "off"  # type: ignore[attr-defined]  # '\\'' in its strings
            if made:  # a routine the server made for a type (the constructors of CREATE TYPE ... AS RANGE)
                fn.made_for_type = (made[:-2], "multirange" if made.endswith(" m") else "range")  # type: ignore
            # every parameter with its mode, OUT and TABLE columns too (phase 3: calls with OUT parameters)
            mode_name = {"i": "IN", "o": "OUT", "b": "IN/OUT", "v": "IN", "t": "TABLE"}
            fn.all_params = [Param(names[i] if i < len(names) and names[i] else "$%d" % (i + 1), t,  # type: ignore
                                   mode_name.get(modes[i], "IN") if modes else "IN")
                             for i, t in enumerate(list(alltypes or []))]
            cat.functions.append(fn)
            cat.units[name.lower()] = cat.units.get(name.lower(), "") + "\n;\n" + (src or "")
            cat.sources.append((name.lower(), "FUNCTION", src or ""))
        # the functions an aggregate calls (but PostgreSQL's own that are declared to change nothing), as calls
        aggregates = {f.overload: f for f in cat.functions if f.kind == "aggregate"}
        if aggregates:
            r = self.run("""SELECT a.aggfnoid::oid::int,
                pg_catalog.string_agg(pg_catalog.quote_ident(n.nspname) || '.' || pg_catalog.quote_ident(p.proname)
                    || '()', ', ') FILTER (WHERE n.nspname <> 'pg_catalog' OR p.oid::int8 >= 16384 OR p.provolatile = 'v')
                FROM pg_aggregate a CROSS JOIN LATERAL pg_catalog.unnest(ARRAY[a.aggtransfn::oid, a.aggfinalfn::oid,
                    a.aggcombinefn::oid, a.aggserialfn::oid, a.aggdeserialfn::oid, a.aggmtransfn::oid,
                    a.aggminvtransfn::oid, a.aggmfinalfn::oid]) u(f) JOIN pg_proc p ON p.oid = u.f
                JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE a.aggfnoid::oid::int IN (%s) GROUP BY 1""" % ", ".join(sorted(aggregates)))
            _need(r)
            for oid, calls in r.rows:
                aggregates[str(oid)].support = calls or ""  # type: ignore[attr-defined]
        # the tables that hold their rows in another table of the schemas read too (a partition, a table that INHERITS):
        # a read of the parent holds the child's rows (the count of the rows held identically counts them once)
        r = self.run("""SELECT cn.nspname, c.relname, pn.nspname, p.relname FROM pg_inherits i
            JOIN pg_class c ON c.oid = i.inhrelid JOIN pg_namespace cn ON cn.oid = c.relnamespace
            JOIN pg_class p ON p.oid = i.inhparent JOIN pg_namespace pn ON pn.oid = p.relnamespace
            WHERE cn.nspname IN %s AND pn.nspname IN %s""" % (sin, sin))
        if r.ok:
            cat.parents = {(a.lower(), b.lower()): (c.lower(), d.lower()) for a, b, c, d in r.rows}  # type: ignore
        # the trigger functions that a trigger on a table of the schemas read fires, and those of the event triggers
        # (a trigger function no trigger uses is compared nowhere: `functions.trigger_function_reason`)
        r = self.run("""SELECT DISTINCT 't', pn.nspname, p.proname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
            JOIN pg_namespace cn ON cn.oid = c.relnamespace JOIN pg_proc p ON p.oid = t.tgfoid
            JOIN pg_namespace pn ON pn.oid = p.pronamespace WHERE %s AND cn.nspname IN %s
            UNION SELECT DISTINCT 'e', pn.nspname, p.proname FROM pg_event_trigger e JOIN pg_proc p ON p.oid = e.evtfoid
            JOIN pg_namespace pn ON pn.oid = p.pronamespace""" % (_made("t"), sin))
        if r.ok:
            cat.trigger_functions = {(s.lower(), n.lower()) for k, s, n in r.rows if k == "t"}  # type: ignore
            cat.event_trigger_functions = {(s.lower(), n.lower()) for k, s, n in r.rows if k == "e"}  # type: ignore
        self._outside(cat, sin)
        self._catalog = cat
        return cat

    def runs_unread(self, sql: str) -> str:
        from ..pg_builtins import hidden_reasons
        cat = getattr(self, "_catalog", None)
        return "; ".join(hidden_reasons(cat, sql)) if cat is not None else ""

    def _outside(self, cat: Catalog, sin: str) -> None:
        """Either side (`pg_builtins`): the routines outside the application (pg_catalog, extensions, schemas not read)
        by name, those whose every overload is PostgreSQL's or compiled code of an extension and declared to change nothing
        (IMMUTABLE or STABLE), and the foreign tables of the database."""
        r = self.run("""SELECT p.proname, CASE WHEN n.nspname = 'pg_catalog' AND e.oid IS NULL AND p.oid::int8 >= %d THEN %s ELSE
            n.nspname::text END, COALESCE(e.extname || CASE WHEN p.prolang NOT IN (12, 13) OR p.proargdefaults IS NOT NULL OR EXISTS (SELECT 1
              FROM pg_aggregate a JOIN pg_proc g ON g.oid IN (a.aggtransfn, a.aggfinalfn, a.aggcombinefn, a.aggserialfn,
              a.aggdeserialfn, a.aggmtransfn, a.aggminvtransfn, a.aggmfinalfn) WHERE a.aggfnoid = p.oid AND g.prolang NOT IN
              (12, 13)) THEN %s ELSE '' END, ''),
            pg_catalog.bool_and(p.provolatile <> 'v'),
            pg_catalog.max(CASE WHEN p.pronargs = 0 OR p.pronargs - p.pronargdefaults - (p.provariadic <> 0)::int > 1 THEN ''
              WHEN EXISTS (SELECT 1 FROM pg_type t WHERE t.oid = p.proargtypes[0] AND t.typtype IN ('c', 'd', 'p')) THEN 'row'
              ELSE 'value' END), pg_catalog.bool_or(EXISTS (SELECT 1 FROM pg_type t WHERE t.oid = p.proargtypes[0] AND t.typtype
              IN ('c', 'd', 'p')) AND p.pronargs - p.pronargdefaults - (p.provariadic <> 0)::int <= 1)
            FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            LEFT JOIN pg_depend d ON d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e'
                AND d.refclassid = 'pg_extension'::regclass
            LEFT JOIN pg_extension e ON e.oid = d.refobjid
            WHERE n.nspname NOT IN %s OR d.objid IS NOT NULL GROUP BY 1, 2, 3 ORDER BY 1, 2""" % (
                FIRST_OID, self.string_literal(ADDED), self.string_literal(WRITTEN), sin))
        _need(r)
        outside: dict[str, list[tuple[str, str]]] = {}
        unsteady: set = set()
        for name, sch, ext, steady, how, row in r.rows:
            key = (sch.lower(), name.lower())
            cat.outside_fields[key] = "row" if row else cat.outside_fields.get(key) or how
            outside.setdefault(name.lower(), []).append((sch.lower(), ext or ""))
            if steady and (ext or sch == "pg_catalog") and not ext.endswith(WRITTEN):
                cat.steady_routines.add((sch.lower(), name.lower()))
            else:
                unsteady.add((sch.lower(), name.lower()))
        cat.steady_routines -= unsteady
        cat.outside_routines = outside
        text = "p.prosrc" if 0 < self.major < 14 else "pg_catalog.concat_ws('', p.prosrc, pg_catalog.pg_get_function_sqlbody(p.oid))"
        # the default of a parameter runs with the call, also that of a compiled function
        r = self.run("""SELECT n.nspname, p.proname, pg_catalog.string_agg(pg_catalog.concat_ws(' \n;\n ', CASE WHEN p.prolang IN (12, 13)
                THEN '' ELSE %(t)s END, 'SELECT ' || pg_catalog.pg_get_expr(p.proargdefaults, 0)), ' \n;\n '),
                pg_catalog.bool_or(p.provolatile = 'v')
            FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_language l ON l.oid = p.prolang
            WHERE n.nspname <> 'pg_catalog' GROUP BY 1, 2 HAVING
            pg_catalog.bool_or(p.prolang NOT IN (12, 13) OR p.proargdefaults IS NOT NULL) AND pg_catalog.bool_and(
            p.prokind = 'f' AND p.proconfig IS NULL AND (p.prolang IN (12, 13) OR l.lanname IN ('sql', 'plpgsql')
            AND %(t)s <> '') AND EXISTS (SELECT 1 FROM pg_depend e WHERE e.classid = 'pg_proc'::regclass AND e.objid = p.oid
            AND e.deptype = 'e'))""" % {"t": text})
        _need(r)
        cat.extension_code = {(s.lower(), n.lower()): t for s, n, t, _ in r.rows if paths_set(t) == set() and not (
            "\\" in t and self._strings != "on")}
        cat.extension_volatile = {(s.lower(), n.lower()) for s, n, _, v in r.rows if v}
        r = self.run("""SELECT n.nspname, c.relname, s.srvname FROM pg_foreign_table ft JOIN pg_class c
            ON c.oid = ft.ftrelid JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_foreign_server s ON s.oid = ft.ftserver ORDER BY 1, 2""")
        _need(r)
        foreign: dict[str, str] = {}
        for sch, name, srv in r.rows:
            shown = "%s.%s (server %s)" % (sch, name, srv)
            foreign["%s.%s" % (sch.lower(), name.lower())] = shown
            foreign.setdefault(name.lower(), shown)
        cat.foreign_tables = foreign
        self._hidden(cat, sin)

    # the functions named by a query as calls, but those of PostgreSQL and the compiled ones of an extension declared to
    # change nothing and the constructors the server made for a range type; and those that run or read what a text names
    _CALLS = """(SELECT pg_catalog.string_agg('select ' || pg_catalog.quote_ident(fn.nspname) || '.' ||
        pg_catalog.quote_ident(f.proname) || '();', ' ')
        FROM pg_proc f JOIN pg_namespace fn ON fn.oid = f.pronamespace WHERE f.oid IN (%s) AND (f.provolatile = 'v' OR
        f.proname IN ('""" + "', '".join(sorted(_RUNS_TEXT)) + """') OR (fn.nspname <> 'pg_catalog' OR
        f.oid::int8 >= 16384) AND NOT EXISTS (SELECT 1 FROM pg_depend e WHERE e.classid = 'pg_proc'::regclass
        AND e.objid = f.oid AND e.deptype = 'e' AND f.prolang IN (12, 13))) AND NOT EXISTS (SELECT 1 FROM pg_depend i
        WHERE i.classid = 'pg_proc'::regclass AND i.objid = f.oid AND i.refclassid = 'pg_type'::regclass AND i.deptype = 'i'))"""
    # what an expression kept in the catalog uses: the functions, and those of the operators, of a row of pg_depend
    _USED = """SELECT u.refobjid FROM pg_depend u WHERE u.classid = '%s'::regclass AND u.objid = %s
        AND u.refclassid = 'pg_proc'::regclass UNION SELECT o.oprcode::oid FROM pg_depend u JOIN pg_operator o
        ON o.oid = u.refobjid WHERE u.classid = '%s'::regclass AND u.objid = %s
        AND u.refclassid = 'pg_operator'::regclass"""
    # what is not the server's own, by its schema, or by its object identifier where somebody added it there
    _OURS = "(%s.nspname NOT IN ('pg_catalog', 'information_schema') OR %s::int8 >= 16384) AND %s.nspname NOT LIKE 'pg\\_toast%%'"

    def _hidden(self, cat: Catalog, sin: str) -> None:
        """Either side: what runs code without a call by its name (`base.Hidden`), of every schema but PostgreSQL's own.
        Whether that code may run is decided where the texts are read (`pg_builtins.Resolver`)."""
        def rows(sql: str) -> list:
            r = self.run(sql)
            _need(r)
            return r.rows

        def ours(alias: str, oid: str = "c.oid") -> str:
            return self._OURS % (alias, oid, alias)

        def used(cls: str, oid: str) -> str:
            return self._CALLS % (self._USED % (cls, oid, cls, oid))
        cat.role_schemas = {n for n, in rows("SELECT n.nspname FROM pg_namespace n JOIN pg_roles r ON r.rolname = n.nspname")}
        cat.path_schemas = self._paths_set(cat, rows)

        def on_path(sch: str) -> bool:
            return cat.path_schemas is None or sch.lower() in cat.path_schemas or sch.startswith("pg_temp")
        out: list[Hidden] = []
        of_type: list[tuple[Hidden, list[int]]] = []  # what a value of a type runs, and the types
        for sch, name, oid, text, calls in rows("""SELECT n.nspname, t.typname, t.oid::int8,
                pg_catalog.pg_get_expr(k.conbin, 0), %s FROM pg_constraint k JOIN pg_type t ON t.oid = k.contypid
                JOIN pg_namespace n ON n.oid = t.typnamespace WHERE k.contypid <> 0 AND k.contype = 'c' AND %s
                ORDER BY 1, 2, k.conname""" % (used("pg_constraint", "k.oid"), ours("n", "t.oid"))):
            of_type.append((Hidden("the check of the type %s.%s" % (sch, name), _expr(text, calls)), [oid]))
        # a default of a domain is taken by a column or a variable of that type
        for sch, name, oid, text, calls in rows("""SELECT n.nspname, t.typname, t.oid::int8,
                pg_catalog.pg_get_expr(t.typdefaultbin, 0), %s FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
                WHERE t.typtype = 'd' AND t.typdefaultbin IS NOT NULL AND %s ORDER BY 1, 2""" % (
                    used("pg_type", "t.oid"), ours("n", "t.oid"))):
            of_type.append((Hidden("the default of the type %s.%s" % (sch, name), _expr(text, calls)), [oid]))
        for a, b, oa, ob, calls in rows("""SELECT * FROM (SELECT pg_catalog.format_type(c.castsource, NULL),
                pg_catalog.format_type(c.casttarget, NULL), c.castsource::int8, c.casttarget::int8, %s AS calls FROM pg_cast c
                WHERE c.castfunc <> 0) x WHERE calls IS NOT NULL ORDER BY 1, 2""" % (
                    self._CALLS % "c.castfunc::oid")):
            of_type.append((Hidden("the cast from %s to %s%s" % (a, b, " (one that only converts can be made WITH INOUT)" * (b == "text")), calls), [oa, ob]))
        fns = "o.oprcode::oid, o.oprrest::oid, o.oprjoin::oid" + "".join(  # the planner may take these two for it
            ", (SELECT x.oprcode::oid FROM pg_operator x WHERE x.oid = o.%s)" % k for k in ("oprcom", "oprnegate"))
        for sch, name, oa, ob, other, calls in rows("""SELECT * FROM (SELECT n.nspname, o.oprname, o.oprleft::int8,
                o.oprright::int8, EXISTS (SELECT 1 FROM pg_proc f WHERE f.oid IN (%s) AND (f.provolatile = 'v' OR f.oid::int8 >= %d AND
                NOT EXISTS (SELECT 1 FROM pg_depend e WHERE e.classid = 'pg_proc'::regclass AND e.objid = f.oid AND e.deptype = 'e'))),
                %s AS calls FROM pg_operator o JOIN pg_namespace n ON n.oid = o.oprnamespace) x
                WHERE calls IS NOT NULL ORDER BY 1, 2, 3, 4""" % (
                    fns, FIRST_OID, self._CALLS % fns)):
            h = Hidden("the operator %s.%s" % (sch, name), calls, symbol=name, schema="" if other or on_path(sch) else sch)
            if name in _UNWRITTEN:  # LIKE, IN, DISTINCT, ORDER BY, CASE x WHEN use it without its symbol
                of_type.append((h, [x for x in (oa, ob) if x]))
            else:
                out.append(h)
        for name, oa, ob, calls in rows("""SELECT * FROM (SELECT f.opfname, p.amproclefttype::int8,
                p.amprocrighttype::int8, %s AS calls FROM pg_amproc p JOIN pg_opfamily f ON f.oid = p.amprocfamily) x
                WHERE calls IS NOT NULL ORDER BY 1, 2, 3""" % (self._CALLS % "p.amproc::oid")):
            of_type.append((Hidden("the operator class of %s" % name, calls), [oa, ob]))
        for typ, oid, calls in rows("""SELECT * FROM (SELECT pg_catalog.format_type(g.rngtypid, NULL), g.rngtypid::int8,
                %s AS calls FROM pg_range g) x WHERE calls IS NOT NULL ORDER BY 1""" % (
                    self._CALLS % "g.rngcanonical::oid, g.rngsubdiff::oid")):
            of_type.append((Hidden("the range type %s" % typ, calls), [oid]))
        cat.schemas_by_case = {n for n, in rows("SELECT pg_catalog.lower(n.nspname) FROM pg_namespace n GROUP BY 1 HAVING "
                                               "pg_catalog.count(*) > 1 AND pg_catalog.bool_or(n.nspname IN %s)" % sin)}
        cat.by_case = {n: a if a == b else "" for n, a, b in rows("""SELECT pg_catalog.lower(c.relname), pg_catalog.min(c.relname::text)
            FILTER (WHERE n.nspname IN %s), pg_catalog.max(c.relname::text) FILTER (WHERE n.nspname IN %s) FROM pg_class c JOIN
            pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') GROUP BY 1 HAVING
            pg_catalog.count(DISTINCT c.relname) > 1 AND pg_catalog.bool_or(n.nspname IN %s)""" % (sin, sin, sin))}
        # the places of a table: of a partition or a child too, which a statement on the parent reaches
        up: dict[tuple, set] = {}
        for a, b, c, d in rows("""SELECT cn.nspname, c.relname, pn.nspname, p.relname FROM pg_inherits i
                JOIN pg_class c ON c.oid = i.inhrelid JOIN pg_namespace cn ON cn.oid = c.relnamespace
                JOIN pg_class p ON p.oid = i.inhparent JOIN pg_namespace pn ON pn.oid = p.relnamespace
                WHERE c.relkind IN ('r', 'p', 'f')"""):
            up.setdefault((a.lower(), b.lower()), set()).add((c.lower(), d.lower()))
        cat.above = {k: _above(k, up) - {k} for k in up}
        self._reached_by_type(of_type, rows)
        for h, _ in of_type:  # a write to the parent writes the partition's row, whose type its trigger may turn into another
            h.names |= {t for key in up if key[1] in h.names for _, t in _above(key, up)}
        out += [h for h, _ in of_type]
        for sch, name, text, calls in rows("""SELECT n.nspname, p.proname, pg_catalog.pg_get_expr(p.proargdefaults, 0), %s
                FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE p.proargdefaults IS NOT NULL
                AND n.nspname IN %s ORDER BY 1, 2, p.oid""" % (used("pg_proc", "p.oid"), sin)):
            out.append(Hidden("a parameter's default of %s.%s" % (sch, name), _expr(text, calls),
                              names={name.lower()}, routines={(sch.lower(), name.lower())}))
        for sch, name, text in rows("""SELECT n.nspname, c.relname, pg_catalog.pg_get_viewdef(c.oid) FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind = 'v' AND %s AND n.nspname NOT IN %s
                ORDER BY 1, 2""" % (ours("n"), sin)):
            out.append(Hidden("the view %s.%s" % (sch, name), text or "", names={"%s.%s" % (sch.lower(), name.lower())},
                              view=(sch.lower(), name.lower())))
        for key in [k for k in up if "%s.%s" % k in cat.foreign_tables]:
            for s, t in _above(key, up) - {key}:
                cat.foreign_tables.setdefault("%s.%s" % (s, t), cat.foreign_tables["%s.%s" % key])
                cat.foreign_tables.setdefault(t, cat.foreign_tables["%s.%s" % key])
        k_used = self._CALLS % (self._USED % (("pg_constraint", "x.oid") * 2) +
                                " UNION SELECT o.oprcode::oid FROM pg_operator o WHERE o.oid = ANY (x.conexclop || x.conpfeqop || x.conppeqop || "
                                "x.conffeqop)")
        kept = ("pg_partitioned_table x JOIN pg_class c ON c.oid IN (WITH RECURSIVE d(oid) AS (SELECT x.partrelid UNION SELECT "
                "i.inhrelid FROM pg_inherits i JOIN d ON i.inhparent = d.oid) SELECT d.oid FROM d)")  # a partition keeps the key
        for what, kind, name, text, calls, table, where in (
                ("the row policy %s of", "read", "x.polname", "pg_catalog.concat_ws(', ', "
                 "pg_catalog.pg_get_expr(x.polqual, x.polrelid), "
                 "pg_catalog.pg_get_expr(x.polwithcheck, x.polrelid))", used("pg_policy", "x.oid"),
                 "pg_policy x JOIN pg_class c ON c.oid = x.polrelid", "true"),
                ("the default of the column %s of", "write", "a.attname", "pg_catalog.pg_get_expr(x.adbin, x.adrelid)",
                 used("pg_attrdef", "x.oid"), "pg_attrdef x JOIN pg_class c ON c.oid = x.adrelid JOIN pg_attribute a "
                 "ON a.attrelid = c.oid AND a.attnum = x.adnum", "true"),
                ("the constraint %s of", "plan", "x.conname", "pg_catalog.pg_get_expr(x.conbin, x.conrelid)", k_used,
                 "pg_constraint x JOIN pg_class c ON c.oid IN (x.conrelid, x.confrelid)", "x.contype IN ('c', 'x', 'f')"),
                ("the index %s of", "plan", "i.relname", "pg_catalog.concat_ws(', ', "
                 "pg_catalog.pg_get_expr(x.indexprs, x.indrelid), "
                 "pg_catalog.pg_get_expr(x.indpred, x.indrelid))", used("pg_class", "x.indexrelid"), "pg_index x JOIN pg_class c "
                 "ON c.oid = x.indrelid JOIN pg_class i ON i.oid = x.indexrelid",
                 "x.indexprs IS NOT NULL OR x.indpred IS NOT NULL"),
                ("the partition key of", "plan", "''", "pg_catalog.pg_get_expr(x.partexprs, x.partrelid)",
                 used("pg_class", "c.oid"), kept,
                 "x.partexprs IS NOT NULL"),
                ("the operators of the partition key of", "read", "''", "''", self._CALLS % (
                    "SELECT o.oprcode::oid FROM pg_opclass k JOIN pg_amop m ON m.amopfamily = k.opcfamily JOIN pg_operator o "
                    "ON o.oid = m.amopopr WHERE k.oid = ANY (x.partclass)"),
                 kept, "EXISTS (SELECT 1 FROM "
                 "pg_catalog.unnest(x.partclass) k WHERE k::oid::int8 >= %d)" % FIRST_OID),
                ("the rule %s of", "write", "x.rulename", "pg_catalog.pg_get_ruledef(x.oid)", used("pg_rewrite", "x.oid"),
                 "pg_rewrite x JOIN pg_class c ON c.oid = x.ev_class", "x.ev_type <> '1'")):
            for sch, tab, nm, tx, cl in rows(
                    "SELECT n.nspname, c.relname, %s, %s, %s FROM %s JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE %s AND (%s) ORDER BY 1, 2, 3" % (name, text, calls, table, ours("n"), where)):
                key = (sch.lower(), tab.lower())
                # "plan": the planner may compute a call in it (of constants, or within an SQL function) for any statement
                when = "write" if kind == "write" else "read"
                out.append(Hidden("%s the table %s.%s" % (what.replace("%s", nm), sch, tab), _expr(tx, cl),
                                  names={t for _, t in _above(key, up)} if when == "read" else set(),
                                  tables=_above(key, up), when=when, not_read="it writes a table, and what that fires is "
                                  "not followed: " + NOT_READ if what[:8] == "the rule" and (
                                      _RULE_WRITES.search(tx or "") or sch not in cat.schemas and _above(key, up) - {key}) else ""))
        for sch, tab, nm, tx, cl in rows("""SELECT n.nspname, c.relname, x.stxname, pg_catalog.array_to_string(
                pg_catalog.pg_get_statisticsobjdef_expressions(x.oid), ', '), %s FROM pg_statistic_ext x JOIN pg_class c ON c.oid =
                x.stxrelid JOIN pg_namespace n ON n.oid = c.relnamespace WHERE x.stxexprs IS NOT NULL AND %s ORDER BY 1, 2, 3""" % (
                    used("pg_statistic_ext", "x.oid"), ours("n"))) if not 0 < self.major < 14 else []:
            of = _above((sch.lower(), tab.lower()), up)
            out.append(Hidden("the statistics %s of the table %s.%s" % (nm, sch, tab), _expr(tx, cl), when="read",
                              names={t for _, t in of}, tables=of))
        # triggers: a condition, a function whose text is not read, and those of a partition or a child, which a write to
        # the parent fires (the text of a trigger of the table itself: `effects.Reacher`)
        for sch, tab, name, fn, lang, src, conf, cond, calls in rows("""SELECT n.nspname, c.relname, g.tgname,
                pn.nspname || '.' || p.proname, CASE WHEN p.oid::int8 < 16384 THEN 'plpgsql' ELSE l.lanname END,
                CASE WHEN p.oid::int8 < 16384 THEN '' ELSE p.prosrc END, p.proconfig, CASE WHEN g.tgqual IS NULL THEN '' ELSE
                substring(pg_catalog.pg_get_triggerdef(g.oid) FROM ' WHEN \\((.*)\\) EXECUTE ') END, %s
                FROM pg_trigger g JOIN pg_class c ON c.oid = g.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_proc p ON p.oid = g.tgfoid JOIN pg_namespace pn ON pn.oid = p.pronamespace
                JOIN pg_language l ON l.oid = p.prolang WHERE %s AND g.tgenabled <> 'D' AND %s
                ORDER BY 1, 2, 3""" % (self._CALLS % (self._USED % (("pg_trigger", "g.oid") * 2) + " EXCEPT SELECT g.tgfoid::oid"),
                                       _made("g"), ours("n"))):
            key = (sch.lower(), tab.lower())
            where = "%s of the table %s.%s" % (name, sch, tab)
            if cond:
                out.append(Hidden("the condition of the trigger " + where, _expr(cond, calls), tables=_above(key, up),
                                  when="write"))
            if lang != "plpgsql":
                out.append(Hidden("the trigger " + where, "", tables=_above(key, up), when="write", not_read="its function "
                                  "%s is written in the language %s, which is not read: %s" % (fn, lang, NOT_READ)))
            elif path_unknown(Function("", fn, [], "", src or "", config=conf or []), cat.schemas, cat.role_schemas):
                out.append(Hidden("the trigger " + where, "", tables=_above(key, up), when="write", not_read="its function %s %s" % (
                    fn, path_unknown(Function("", fn, [], "", src or "", config=conf or []), cat.schemas, cat.role_schemas))))
            elif _above(key, up) - {key} and sch not in cat.schemas:
                out.append(Hidden("the trigger " + where, "", tables=_above(key, up), when="write", not_read="the table is a "
                                  "partition or a child of another and its schema is not read: " + NOT_READ))
            elif _above(key, up) - {key}:
                out.append(Hidden("the trigger " + where, src or "", tables=_above(key, up) - {key}, when="write", body=True))
        cat.hidden = out

    def _paths_set(self, cat: Catalog, rows: Any) -> set | None:
        """The schemas in which an operator or a function written without one may be found while any text runs that is
        not refused: those read, public, the session's path, and every path that a routine has or sets. A routine that
        belongs to an extension is compiled or is not read, but for the function of a trigger."""
        with self.application_path():
            cat.session_path = [n.lower() for n, in rows("SELECT pg_catalog.unnest(pg_catalog.current_schemas(false))::text")]
        if rows("""SELECT 1 FROM (SELECT ev_action FROM pg_rewrite WHERE oid::int8 >= %d UNION ALL SELECT ev_qual FROM pg_rewrite
                UNION ALL SELECT adbin FROM pg_attrdef UNION ALL SELECT conbin FROM pg_constraint UNION ALL SELECT polqual FROM pg_policy
                UNION ALL SELECT polwithcheck FROM pg_policy UNION ALL SELECT tgqual FROM pg_trigger UNION ALL SELECT typdefaultbin
                FROM pg_type UNION ALL SELECT proargdefaults FROM pg_proc%s) r(ev_action) WHERE r.ev_action::text ~ ':funcid 2078 ' LIMIT 1""" % (
                    FIRST_OID, "" if 0 < self.major < 14 else " UNION ALL SELECT prosqlbody FROM pg_proc")):
            return None  # set_config (its number in every version) outside the text of a routine: any path
        out = {"pg_catalog", "public", *cat.session_path, *(s.lower() for s in [*cat.schemas, *cat.role_schemas])}
        for conf, src in rows("""SELECT p.proconfig, p.prosrc FROM pg_proc p WHERE p.oid::int8 >= %d AND p.prolang NOT IN (12, 13)
                AND (p.proconfig IS NOT NULL OR p.prosrc ~* 'search_path|schema|reset|discard') AND (p.prorettype =
                'trigger'::regtype OR NOT EXISTS (SELECT 1 FROM pg_depend e WHERE e.classid = 'pg_proc'::regclass AND
                e.objid = p.oid AND e.deptype = 'e'))""" % FIRST_OID):
            said = paths_set(src)
            if said is None:
                return None
            out |= said | set(_search_path(Function("", "", [], "", "", config=conf or [])) or [])
        return out

    def _reached_by_type(self, of_type: list, rows: Any) -> None:
        """Where a value of a type may stand without the type's name: the names of the types, tables and views that hold
        it, to any depth, and the routines with a parameter or a result of any of them. A type of PostgreSQL's own is
        named nowhere for sure: any text may hold it."""
        seeds = sorted({o for _, oids in of_type for o in oids if o >= FIRST_OID})
        # a text makes an array of the values of a type, and a multirange of its ranges, and names neither
        made_of: dict[int, int] = {}
        new = list(seeds)
        while new:
            found = dict(rows("""SELECT t.oid::int8, t.typelem::int8 FROM pg_type t WHERE t.typlen = -1
                AND t.typelem::int8 >= %d AND t.oid::int8 = ANY(%s)%s""" % (FIRST_OID, _oids(new), "" if 0 < self.major < 14
                else """ UNION SELECT g.rngmultitypid::int8, g.rngtypid::int8 FROM pg_range g WHERE g.rngmultitypid::int8
                = ANY(%s)""" % _oids(new))))
            made_of.update(found)
            new = [o for o in dict.fromkeys(found.values()) if o not in seeds]
            seeds += new
        holds: dict[int, set] = {}  # a type -> the types that hold it directly
        seen, new = set(seeds), list(seeds)
        while new:
            found = rows("""SELECT t.oid::int8, t.typbasetype::int8 FROM pg_type t WHERE t.typbasetype::int8 = ANY(%(o)s)
                UNION SELECT t.oid::int8, t.typelem::int8 FROM pg_type t WHERE t.typelem::int8 = ANY(%(o)s)
                UNION SELECT c.reltype::int8, a.atttypid::int8 FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
                    WHERE a.atttypid::int8 = ANY(%(o)s) AND a.attnum > 0 AND c.reltype <> 0
                UNION SELECT g.rngtypid::int8, g.rngsubtype::int8 FROM pg_range g WHERE g.rngsubtype::int8 = ANY(%(o)s)
                %(multi)s""" % {"o": _oids(new), "multi": """UNION SELECT g.rngmultitypid::int8, g.rngtypid::int8
                    FROM pg_range g WHERE g.rngtypid::int8 = ANY(%s)""" % _oids(new) if not 0 < self.major < 14 else ""})
            new = []
            for holder, held in found:
                holds.setdefault(held, set()).add(holder)
                if holder not in seen:
                    seen.add(holder)
                    new.append(holder)
        if not seeds:
            named: dict[int, str] = {}
            users: list = []
        else:
            named = {o: n.lower() for o, n in rows("SELECT oid::int8, typname FROM pg_type WHERE oid::int8 = ANY(%s)" %
                                                   _oids(sorted(seen)))}
            users = rows("""SELECT x.t::int8, n.nspname, p.proname FROM pg_proc p JOIN pg_namespace n
                ON n.oid = p.pronamespace CROSS JOIN LATERAL (SELECT p.prorettype UNION SELECT pg_catalog.unnest(p.proargtypes::oid[])
                UNION SELECT pg_catalog.unnest(p.proallargtypes) UNION SELECT a.aggtranstype FROM pg_aggregate a
                WHERE a.aggfnoid = p.oid UNION SELECT a.aggmtranstype FROM pg_aggregate a WHERE a.aggfnoid = p.oid) x(t) WHERE x.t::int8 = ANY(%s)""" % _oids(sorted(seen)))
        for h, oids in of_type:
            own = [o for o in oids if o >= FIRST_OID]
            h.always = not own
            order = list(own)
            for o in order:  # grows while it is read
                order += [x for x in [*holds.get(o, ()), made_of.get(o, o)] if x not in order]
            h.names |= {named[o] for o in order if o in named}
            for t, sch, name in users:
                if t in order:
                    h.names.add(name.lower())
                    h.routines.add((sch.lower(), name.lower()))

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

    def _arg(self, value: Any, param: Param) -> str:
        """An argument of a call: the literal (`literal`), after VARIADIC for a VARIADIC parameter (its value is the
        array of the arguments it stands for: one element, several, none, or NULL)."""
        return ("VARIADIC " if getattr(param, "variadic", False) else "") + self.literal(value, param)

    def call_sql(self, fn: Function, args: list) -> str:
        return "SELECT %s(%s)" % (self.qname(fn.schema, fn.name),
                                  ", ".join(self._arg(v, p) for v, p in zip(args, fn.params)))

    # ---- phase 3: calls compared by their effects
    supports_effects = True

    def effects_catalog(self, cat: Catalog) -> None:
        """Triggers (pg_trigger, but the server's own; the text is their function's), primary keys and the foreign keys that
        point at a table with an action (pg_constraint), column defaults and identity or generated columns
        (pg_attrdef, pg_attribute), sequences (pg_sequences) of the schemas read."""
        sin = self._in(cat.schemas)
        r = self.run("""SELECT tn.nspname, t.tgname, cn.nspname, c.relname, t.tgtype, t.tgenabled <> 'D',
                pn.nspname, p.proname, p.prosrc,
                ARRAY(SELECT a.attname FROM pg_catalog.unnest(t.tgattr::int2[]) u(n) JOIN pg_attribute a
                      ON a.attrelid = t.tgrelid AND a.attnum = u.n ORDER BY a.attname),
                CASE WHEN t.tgqual IS NOT NULL THEN substring(pg_catalog.pg_get_triggerdef(t.oid) FROM ' WHEN \\((.*)\\) EXECUTE ')
                     ELSE '' END,
                pg_catalog.concat_ws(', ', 'OLD TABLE AS ' || t.tgoldtable, 'NEW TABLE AS ' || t.tgnewtable), p.proconfig,
                ARRAY(SELECT x.v FROM pg_depend up JOIN pg_trigger pt ON pt.oid = up.refobjid JOIN pg_class pc ON pc.oid =
                      pt.tgrelid JOIN pg_namespace pp ON pp.oid = pc.relnamespace CROSS JOIN LATERAL (VALUES (1,
                      pp.nspname::text), (2, pc.relname::text)) x(i, v) WHERE up.classid = 'pg_trigger'::regclass AND
                      up.objid = t.oid AND up.refclassid = 'pg_trigger'::regclass ORDER BY x.i)
            FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace cn ON cn.oid = c.relnamespace
            JOIN pg_proc p ON p.oid = t.tgfoid JOIN pg_namespace pn ON pn.oid = p.pronamespace
            JOIN pg_namespace tn ON tn.oid = c.relnamespace
            WHERE %s AND cn.nspname IN %s ORDER BY 3, 4, 2""" % (_made("t"), sin))
        _need(r)
        for sch, name, tsch, tname, tgtype, enabled, psch, pname, psrc, cols, when, trans, conf, parent in r.rows:
            tt = int(tgtype)
            timing = "INSTEAD OF" if tt & 64 else "BEFORE" if tt & 2 else "AFTER"
            events = [e for bit, e in ((4, "INSERT"), (16, "UPDATE"), (8, "DELETE"), (32, "TRUNCATE")) if tt & bit]
            cat.triggers.append(Trigger(sch, name, (tsch.lower(), tname.lower()), timing, " OR ".join(events),
                                        "ROW" if tt & 1 else "STATEMENT", bool(enabled), psrc or "",
                                        pname.lower(), columns=list(cols or []), when=when or "",
                                        transition=trans or "", parent=tuple(x.lower() for x in parent or ())))
            cat.triggers[-1].path = _search_path(Function("", pname, [], "", "", config=conf or []))  # type: ignore
        # the names of tables and views that more than one schema holds: a search_path decides (`effects.Reacher`)
        r = self.run("""SELECT c.relname, pg_catalog.array_agg(n.nspname::text) FROM pg_class c JOIN pg_namespace n ON n.oid =
            c.relnamespace WHERE c.relkind IN ('r', 'p', 'v', 'f') AND n.nspname <> 'information_schema' AND n.nspname
            NOT LIKE 'pg\\_%%' GROUP BY 1 HAVING pg_catalog.count(*) > 1 AND pg_catalog.bool_or(n.nspname IN %s)""" % sin)
        _need(r)
        cat.same_names = {n.lower(): {str(x).lower() for x in s} for n, s in r.rows}  # type: ignore[attr-defined]
        # event triggers (DDL): listed, never compared
        r = self.run("SELECT evtname, evtevent FROM pg_event_trigger ORDER BY 1")
        if r.ok:
            for name, event in r.rows:
                cat.other_triggers.append({"name": name, "what": "an event trigger of the database, on %s" % event})
        r = self.run("""SELECT n.nspname, c.relname, a.attname FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace JOIN LATERAL pg_catalog.unnest(k.conkey) WITH ORDINALITY u(attnum, i)
            ON true JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = u.attnum
            WHERE k.contype = 'p' AND n.nspname IN %s ORDER BY 1, 2, u.i""" % sin)
        _need(r)
        for sch, tab, col in r.rows:
            cat.facts.setdefault((sch.lower(), tab.lower()), TableFacts()).primary_key.append(col)
        r = self.run("""SELECT n.nspname, c.relname, k.conname, a.attname FROM pg_constraint k JOIN pg_class c
            ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace JOIN LATERAL pg_catalog.unnest(k.conkey) WITH
            ORDINALITY u(attnum, i) ON true JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = u.attnum
            WHERE k.contype = 'u' AND n.nspname IN %s ORDER BY 1, 2, 3, u.i""" % sin)
        if r.ok:  # unique keys (the statements over several rows of a trigger's table, `triggers.statements`)
            uk: dict = {}
            for sch, tab, con, col in r.rows:
                uk.setdefault((sch.lower(), tab.lower(), con), []).append(col)
            for (sch, tab, _), cols in uk.items():
                cat.facts.setdefault((sch, tab), TableFacts()).unique_keys.append(cols)
        rules = {"a": "NO ACTION", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
        # with the tables above the one referred to: a write to the parent changes the rows of a partition or a child
        r = self.run("""WITH RECURSIVE up AS (SELECT k.confrelid AS held, k.confrelid AS above FROM pg_constraint k WHERE
            k.contype = 'f' UNION SELECT up.held, i.inhparent FROM up JOIN pg_inherits i ON i.inhrelid = up.above)
            SELECT DISTINCT n.nspname, c.relname, pn.nspname, pc.relname, k.confdeltype, k.confupdtype
            FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN up ON up.held = k.confrelid
            JOIN pg_class pc ON pc.oid = up.above JOIN pg_namespace pn ON pn.oid = pc.relnamespace
            WHERE k.contype = 'f' AND (n.nspname IN %s OR pn.nspname IN %s)""" % (sin, sin))
        _need(r)
        for sch, tab, psch, ptab, dl, up in r.rows:
            cat.facts.setdefault((psch.lower(), ptab.lower()), TableFacts()).referred_by.append(
                ((sch.lower(), tab.lower()), rules.get(dl, dl), rules.get(up, up)))
        r = self.run("""SELECT n.nspname, c.relname, a.attname, pg_catalog.pg_get_expr(d.adbin, d.adrelid), a.attidentity <> '',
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
        # automatically updatable views (pg_relation_is_updatable without triggers, no rule but the view's own): a
        # write through one lands in the one relation it reads (`effects.Reacher`); a view that reads more than one
        # relation (a subquery, a join) is not resolved
        r = self.run("""SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind = 'v' AND n.nspname IN %s AND pg_catalog.pg_relation_is_updatable(c.oid::regclass, false) & 28 <> 0
              AND NOT EXISTS (SELECT 1 FROM pg_rewrite w WHERE w.ev_class = c.oid AND w.ev_type <> '1')""" % sin)
        if r.ok:
            for sch, name in r.rows:
                k = (sch.lower(), name.lower())
                rels = [d for d in cat.view_deps.get(k, set()) if d[0] != "function"]
                if len(rels) == 1:
                    cat.updatable_views[k] = rels[0]
        cat.effects_read = True

    def effects_begin(self, timeout_s: int, write: bool = True) -> str:
        """A transaction with a time limit and its identifier. write (the door open): it may write (SET TRANSACTION
        READ WRITE: the source's session is otherwise read only) and is identified by its transaction id
        (pg_catalog.pg_current_xact_id(), which makes one exist). Without write it stays as the session makes it (read only on
        the source) and is identified by the server process and the transaction's start time, pg_catalog.now()."""
        if self.conn.closed or self.conn.broken:
            self.open()
        self.conn.autocommit = False
        if write:
            self.conn.execute("SET TRANSACTION READ WRITE")
        elif getattr(self, "read_only", False):
            self.conn.execute("SET TRANSACTION READ ONLY")
        self.conn.execute("SET LOCAL statement_timeout = '%ds'" % timeout_s)
        self.limit_in_force_s = timeout_s
        self._guard_by_xid = write
        return self.effects_txid() if not write else \
            str(self.conn.execute("SELECT pg_catalog.pg_current_xact_id()").fetchone()[0])

    def effects_txid(self) -> str | None:
        if getattr(self, "_guard_by_xid", True):
            r = self.conn.execute("SELECT pg_catalog.pg_current_xact_id_if_assigned()").fetchone()
        else:
            r = self.conn.execute("SELECT pg_catalog.pg_backend_pid(), pg_catalog.now()").fetchone()
            return "%s/%s" % tuple(r)
        return None if r is None or r[0] is None else str(r[0])

    def effects_exec(self, sql: str, max_rows: int | None = None) -> Result:
        """One statement after a savepoint: when it fails, the transaction is rolled back to the savepoint and stays
        open (the failed statement's own work undone, as on Oracle). With max_rows, at most that many rows are held
        (`_execute`)."""
        self.conn.execute("SAVEPOINT sqlverify_call; " + self._path_sql(True))
        self._in_app = True
        r = self._execute(sql, max_rows)
        if r.error and not (self.conn.closed or self.conn.broken):
            self.conn.execute("ROLLBACK TO SAVEPOINT sqlverify_call")
            self._in_app = False
        else:
            self._set_path(False)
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
        r = self.run("SELECT schemaname, sequencename, last_value FROM pg_sequences WHERE schemaname IN %s "
                     "ORDER BY 1, 2" % self._in(cat.schemas))
        return {"%s.%s" % (a, b): {"last_value": None if c is None else str(c)} for a, b, c in r.rows} if r.ok else {}

    def call_effects(self, fn: Function, params: list, values: list) -> tuple[str, dict]:
        """Call a routine inside the open transaction: CALL for a procedure (an OUT parameter given as a typed
        NULL), SELECT * FROM f(...) for a function (its OUT parameters, its columns, or its one value under the name
        "return"). A refcursor among the results is fetched at once (FETCH ALL), within the transaction. Returns
        (the statement, the outcome as `OracleEngine.call_block` gives it)."""
        sql = self.effects_sql(fn, params, values)
        # the rows of a set-returning function: at most MAX_CALL_ROWS held (`_execute`), never read without bound
        r = self.effects_exec(sql, MAX_CALL_ROWS if fn.returns_set and fn.kind != "procedure" else None)
        if r.limit:
            return sql, {"kind": "limit", "limit": r.limit}
        if r.error:
            return sql, {"kind": "error", "error": r.error}
        return sql, {"kind": "value", "outputs": self._outputs(fn, params, r)}

    def effects_sql(self, fn: Function, params: list, values: list) -> str:
        if fn.kind == "procedure":
            args = []
            for p, v in zip(params, values):
                args.append("CAST(NULL AS %s)" % (p.cast_type or p.type) if p.mode == "OUT" else self._arg(v, p))
            return "CALL %s(%s)" % (self.qname(fn.schema, fn.name), ", ".join(args))
        args = [self._arg(v, p) for p, v in zip(params, values) if p.mode in ("IN", "IN/OUT")]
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
            if many:  # under "return" too: what a function of rows returns (`effects.plan_outputs`)
                got = {"columns": r.columns, "rows": r.rows}
                if r.too_many:
                    got["too_many"] = r.too_many
                return {"rows": got, "return": dict(got)}
            return {"return": {"value": None, "type": "void"}} if not r.rows else \
                {"rows": {"columns": r.columns, "rows": r.rows}}
        for (name, typ), v in zip(r.columns, r.rows[0]):
            key = (name or "").lower()
            if str(typ).lower() == "refcursor":
                if v is None:
                    out[key] = {"columns": [], "rows": [], "note": "the cursor was not opened"}
                    continue
                # at most MAX_CALL_ROWS + 1 rows are asked for (never FETCH ALL): more is "more than N rows"
                with self.application_path():  # the application's code runs while its cursor is fetched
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
                                           ", ".join(self._arg(v, p) for v, p in zip(args, fn.params)),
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
