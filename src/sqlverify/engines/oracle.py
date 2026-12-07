"""Oracle adapter (python-oracledb in thin mode: no Oracle client libraries).

Session: TIME_ZONE as given (UTC unless --time-zone names another), NLS_SORT and NLS_COMP BINARY; other NLS settings are the database's (they are recorded).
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
from .base import Catalog, Column, Engine, Function, Package, Param, Result, Table, View, log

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
    empty_string_is_null = True  # Oracle reads '' as NULL
    sql_text_limit = 4000  # bytes of a character value SQL returns (MAX_STRING_SIZE; read on connecting)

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
        zone = getattr(ep, "time_zone", "UTC") or "UTC"
        for st in ("ALTER SESSION SET TIME_ZONE = %s" % self.string_literal(zone),
                   "ALTER SESSION SET NLS_SORT = 'BINARY'", "ALTER SESSION SET NLS_COMP = 'BINARY'"):
            try:
                cur.execute(st)
            except Exception as e:  # a zone this server does not know: the run cannot be made as asked
                raise ConnectionError("Oracle %s: %s: %s" % (ep.describe(), st, _err(e))) from e
        cur.close()
        rz = self.run("SELECT SESSIONTIMEZONE, DBTIMEZONE, TO_CHAR(SYSTIMESTAMP, 'TZH:TZM') FROM dual")
        if rz.ok and rz.rows:
            self.session = {"session_time_zone": rz.rows[0][0], "database_time_zone": rz.rows[0][1],
                            "clock_offset": rz.rows[0][2],
                            "note": "SESSIONTIMEZONE was set; SYSDATE and SYSTIMESTAMP follow the server's clock "
                                    "(offset %s), not the session" % rz.rows[0][2]}
        r = self.run("SELECT banner_full FROM v$version")
        banner = " ".join(str(r.rows[0][0]).split()) if r.ok and r.rows else "Oracle"
        rv = self.run("SELECT version_full FROM product_component_version WHERE product LIKE 'Oracle%'")
        self.release = str(rv.rows[0][0]) if rv.ok and rv.rows else ""
        # BOOLEAN is a type of SQL from Oracle 23ai on: tried once, with the server's own answer deciding
        rb = self.run("SELECT TRUE FROM dual")
        self.boolean_note = None if rb.ok else (
            "SQL passes BOOLEAN only from Oracle 23ai on, and this server (%s) refused it (%s)" % (
                self.release or banner, (rb.error or "")[:80]))
        # the longest character value SQL returns: 4000 bytes, or 32767 under MAX_STRING_SIZE = EXTENDED (RPAD
        # stops at the limit, so no privilege is needed to read it)
        rl = self.run("SELECT LENGTHB(RPAD('x', 32767, 'x')) FROM dual")
        if rl.ok and rl.rows:
            self.sql_text_limit = int(plain_text(rl.rows[0][0]))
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

    def schema_names(self) -> list[str]:
        """The database's users that Oracle does not maintain (the application's schemas)."""
        r = self.run("SELECT username FROM all_users WHERE oracle_maintained = 'N' ORDER BY 1")
        return [x[0] for x in r.rows] if r.ok else []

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
        self._packages(cat, sin, src)
        self._outside(cat, sin)
        return cat

    def _outside(self, cat: Catalog, sin: str) -> None:
        """What the catalog says of code outside the application: private synonyms (a synonym over a database link
        is kept as '@LINK'), the users Oracle maintains and the other users, the Oracle-supplied packages, public
        synonyms of code, and the routines of the Oracle-supplied packages the application's texts name
        (`builtins.Supplied`). When a query fails, the names in `builtins` are used instead (and more is left
        out)."""
        from ..builtins import Supplied
        from ..plsql import calls_in
        r = self.run("SELECT synonym_name, table_owner, table_name, db_link FROM all_synonyms WHERE owner IN %s" % sin)
        if r.ok:
            for syn, town, tname, link in r.rows:
                if link:
                    cat.synonyms[syn.lower()] = ("@" + link, tname or "")
                elif town and tname:
                    cat.synonyms[syn.lower()] = (town, tname)
        sup = Supplied()
        cat.supplied = sup
        read = {s.lower() for s in cat.schemas}
        r1 = self.run("SELECT username, oracle_maintained FROM all_users")
        r2 = self.run("SELECT owner, object_name FROM all_objects WHERE object_type = 'PACKAGE' AND "
                      "oracle_maintained = 'Y'")
        r3 = self.run("SELECT s.synonym_name, s.table_owner, s.table_name, s.db_link, o.object_type, "
                      "o.oracle_maintained FROM all_synonyms s LEFT JOIN all_objects o ON o.owner = s.table_owner "
                      "AND o.object_name = s.table_name AND o.object_type IN ('PACKAGE', 'FUNCTION', 'PROCEDURE') "
                      "WHERE s.owner = 'PUBLIC' AND (s.db_link IS NOT NULL OR o.object_type IS NOT NULL)")
        if not (r1.ok and r2.ok and r3.ok):
            log.warning("the catalog of Oracle-supplied code could not be read (%s); its names are used instead",
                        (r1.error or r2.error or r3.error)[:200])
            return
        for user, maintained in r1.rows:
            if maintained == "Y":
                sup.users.add(user.lower())
            elif user.lower() not in read:
                sup.others.add(user.lower())
        for own, name in r2.rows:
            sup.packages.setdefault(name.lower(), own)
        for syn, town, tname, link, typ, maintained in r3.rows:
            sup.public[syn.lower()] = (town or "", tname or "", typ or "", link or "")
            if maintained == "Y" and typ in ("FUNCTION", "PROCEDURE"):
                sup.standalone[syn.lower()] = "%s.%s" % (town, tname)
            elif maintained == "Y" and typ == "PACKAGE":
                sup.packages.setdefault(syn.lower(), town)
        named = sorted({p[0] for t in list(cat.units.values()) + [pk.spec for pk in cat.packages.values()]
                        for p in calls_in(t) if len(p) > 1 and p[0] in sup.packages} |
                       {p[1] for t in cat.units.values() for p in calls_in(t)
                        if len(p) > 2 and p[0] in sup.users and p[1] in sup.packages})
        for i in range(0, len(named), 500):
            chunk = named[i:i + 500]
            r = self.run("SELECT object_name, procedure_name FROM all_procedures WHERE object_type = 'PACKAGE' AND "
                         "procedure_name IS NOT NULL AND object_name IN (%s) AND owner IN (SELECT username FROM "
                         "all_users WHERE oracle_maintained = 'Y')" % ", ".join(
                             self.string_literal(n.upper()) for n in chunk))
            if not r.ok:
                log.warning("the routines of Oracle-supplied packages could not be read: %s", r.error[:200])
                return
            # only a package whose routines were listed: a name not among them is a constant, type or exception
            for pkg, proc in r.rows:
                sup.routines.setdefault(pkg.lower(), set()).add(proc.lower())
        sup.known = True

    def _packages(self, cat: Catalog, sin: str, src: dict) -> None:
        """The packages of the schemas: texts, states, public routines and their arguments, all from the catalog
        (ALL_OBJECTS, ALL_SOURCE, ALL_PROCEDURES, ALL_ARGUMENTS), and the private synonyms (ALL_SYNONYMS)."""
        r = self.run("SELECT owner, object_name, object_type, status FROM all_objects WHERE owner IN %s AND "
                     "object_type IN ('PACKAGE', 'PACKAGE BODY')" % sin)
        _need(r)
        for own, name, typ, st in r.rows:
            pk = cat.packages.setdefault((own.lower(), name.lower()), Package(own, name))
            if typ == "PACKAGE":
                pk.spec_status = st
            else:
                pk.body_status = st
        if not cat.packages:
            return
        r = self.run("SELECT owner, name, text FROM all_source WHERE owner IN %s AND type = 'PACKAGE' "
                     "ORDER BY owner, name, line" % sin)
        _need(r)
        spec: dict[tuple[str, str], list[str]] = {}
        for own, name, text in r.rows:
            spec.setdefault((own, name), []).append(text or "")
        for pk in cat.packages.values():
            pk.spec = "".join(spec.get((pk.schema, pk.name), []))
            pk.body = "".join(src.get((pk.schema, pk.name, "PACKAGE BODY"), []))
        r = self.run("SELECT owner, object_name, procedure_name, subprogram_id, overload, pipelined FROM "
                     "all_procedures WHERE owner IN %s AND object_type = 'PACKAGE' AND procedure_name IS NOT NULL "
                     "ORDER BY owner, object_name, subprogram_id" % sin)
        _need(r)
        subs = [(own, pkg, name, _i(sid), ov or "", pip == "YES") for own, pkg, name, sid, ov, pip in r.rows]
        r = self.run("SELECT owner, package_name, subprogram_id, position, argument_name, data_type, in_out, "
                     "defaulted, type_owner, type_name, type_subname FROM all_arguments WHERE owner IN %s AND "
                     "package_name IS NOT NULL AND data_level = 0 ORDER BY owner, package_name, subprogram_id, "
                     "sequence" % sin)
        _need(r)
        args: dict[tuple[str, str, int | None], list] = {}
        for own, pkg, sid, pos, an, dtp, io, dflt, tow, tn, tsn in r.rows:
            args.setdefault((own, pkg, _i(sid)), []).append((_i(pos), an, dtp, io, dflt, tn, tsn))
        # the schema-level SQL types (CREATE TYPE, in the type catalog) that package routines take or return
        rt = self.run("SELECT DISTINCT a.type_name FROM all_arguments a JOIN all_types t ON t.owner = a.type_owner "
                      "AND t.type_name = a.type_name WHERE a.owner IN %s AND a.package_name IS NOT NULL AND "
                      "a.type_subname IS NULL AND a.type_name IS NOT NULL" % sin)
        if rt.ok:
            cat.sql_types = {x[0].upper() for x in rt.rows}  # type: ignore[attr-defined]
        for own, pkg, name, sid, ov, pip in subs:
            pk = cat.packages.get((own.lower(), pkg.lower()))
            if pk is None:
                continue
            a = args.get((own, pkg, sid), [])
            ret = [x for x in a if x[0] == 0 and x[1] is None]
            params = []
            for pos, an, dtp, io, dflt, tn, tsn in a:
                if not pos or (an is None and dtp is None):
                    continue
                typ = dtp or ""
                if tn and dtp in ("PL/SQL RECORD", "TABLE", "VARRAY", "PL/SQL TABLE", "OBJECT", "REF CURSOR"):
                    typ = "%s (%s)" % (dtp, ".".join(x for x in (tn, tsn) if x))
                params.append(Param((an or "").lower(), typ, io or "IN", "", dflt == "Y"))
            rtype = ""
            if ret:
                rtype = ret[0][2] or ""
                if ret[0][5] and rtype in ("PL/SQL RECORD", "TABLE", "VARRAY", "PL/SQL TABLE", "OBJECT"):
                    rtype = "%s (%s)" % (rtype, ".".join(x for x in (ret[0][5], ret[0][6]) if x))
            fn = Function(own, name, params, rtype, "", "plsql", pk.spec_status == "VALID" and
                          pk.body_status == "VALID", False, ov, "function" if ret else "procedure", pk.name)
            fn.subprogram_id = sid  # type: ignore[attr-defined]
            pk.routines.append(fn)
            if pip:
                pk.pipelined.add(sid)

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

    def fits(self, value: Any, param: Param) -> str:
        """Whether a value reaches the parameter unchanged: Oracle rounds a fraction given to an integer subtype
        (PLS_INTEGER, BINARY_INTEGER, NATURAL, POSITIVE, SIMPLE_INTEGER, INTEGER) and refuses a value outside its
        range; a BOOLEAN parameter takes only TRUE, FALSE or NULL."""
        if value is None:
            return ""
        u = param.type.upper().split("(")[0].strip()
        if u in ("BOOLEAN", "PL/SQL BOOLEAN"):
            return "" if isinstance(value, bool) else "not a BOOLEAN"
        if u not in ORA_INT_RANGE:
            return ""
        lo, hi = ORA_INT_RANGE[u]
        try:
            d = decimal.Decimal(plain_text(value).strip())
        except decimal.InvalidOperation:
            return "not a number (%s)" % u
        if not d.is_finite():
            return "not a number (%s)" % u
        if d != d.to_integral_value():
            return "a fraction (%s holds whole numbers only; this side turns it into a whole number)" % u
        if (lo is not None and d < lo) or (hi is not None and d > hi):
            return "outside the range of %s" % u
        return ""

    def received(self, value: Any, param: Param) -> tuple | None:
        """For a date or timestamp value and a parameter of a date or timestamp type: what the parameter receives
        from the literal this verifier writes, as the server hands it back ("value", canonical value), or ("error",
        text) when the server refuses it; asked once per type and literal, in a rolled-back statement. None for any
        other value or parameter. Oracle's calendar has no 5 to 14 October 1582 (it reads 1582-10-10 as 1582-10-15),
        and a DATE keeps no fraction of a second."""
        if not (isinstance(value, str) and value.startswith(("TS:", "D:", "TSZ:"))) or \
                kind(param.type, "oracle") != "date":
            return None
        lit = self.literal(value, param)
        cache = self.__dict__.setdefault("_received", {})
        if lit not in cache:
            r = self.run_rolled_back("SELECT %s FROM dual" % lit, 10)
            cache[lit] = ("value", r.rows[0][0]) if r.ok and r.rows else ("error", (r.error or r.limit)[:200])
        return cache[lit]

    def return_too_long(self, error: str, fn: Function) -> int | None:
        """The bytes a character value returned to SQL may hold, when the error is Oracle's size error raised at a
        RETURN of the function itself (ORA-06502 "character string buffer too small", its first ORA-06512 frame
        naming the function's unit at a line holding RETURN) and the function returns a character type: called from
        SQL, Oracle refuses to return a longer value. None otherwise (an overflow inside the function is not this)."""
        if "ORA-06502" not in error or "buffer too small" not in error:
            return None
        if fn.returns.upper().split("(")[0].strip() not in ("VARCHAR2", "VARCHAR", "NVARCHAR2", "CHAR", "NCHAR",
                                                             "STRING"):
            return None
        m = re.search(r'ORA-06512: at "([^"]+)", line (\d+)', error)
        text = getattr(fn, "unit_text", "") or fn.source
        if not m or not text:
            return None
        unit = m.group(1).split(".")[-1]
        if unit.upper() != (fn.package or fn.name).upper():
            return None
        lines = text.split("\n")
        n = int(m.group(2))
        if not 0 < n <= len(lines) or not re.search(r"(?i)\breturn\b", lines[n - 1]):
            return None
        return self.sql_text_limit

    def call_sql(self, fn: Function, args: list) -> str:
        name = self.qname(fn.schema, fn.name)
        if fn.package:  # a routine of a package: "OWNER"."PACKAGE"."FUNCTION"
            name = "%s.%s" % (self.quote(fn.schema), self.qname(fn.package, fn.name))
        if not fn.params:
            return "SELECT %s FROM dual" % name
        # an overloaded routine of a package is given typed NULLs: a bare NULL matches every overload (PLS-00307)
        typed = bool(fn.package and fn.overload)
        return "SELECT %s(%s) FROM dual" % (name, ", ".join(
            self.typed_null(p) if typed and v is None else self.literal(v, p) for v, p in zip(args, fn.params)))

    def typed_null(self, param: Param) -> str:
        """NULL of the parameter's own type, so that the call names one overload."""
        u = param.type.upper().split("(")[0].strip()
        if u in ("VARCHAR2", "VARCHAR", "CHAR", "STRING"):
            return "CAST(NULL AS VARCHAR2(4000))"
        if u in ("NVARCHAR2", "NCHAR"):
            return "CAST(NULL AS NVARCHAR2(2000))"
        if u in ("CLOB", "NCLOB", "BLOB", "DATE", "NUMBER", "BINARY_DOUBLE", "BINARY_FLOAT", "BOOLEAN", "RAW"):
            return "CAST(NULL AS %s)" % ("RAW(2000)" if u == "RAW" else u)
        if u.startswith("TIMESTAMP"):
            return "CAST(NULL AS %s)" % param.type.upper()
        if u in ("BINARY_INTEGER", "PLS_INTEGER", "INTEGER", "FLOAT", "NATURAL", "POSITIVE", "SIMPLE_INTEGER"):
            return "CAST(NULL AS NUMBER)"
        return "NULL"

    def reset_package_state(self) -> None:
        """Every package of this session back to its initial state: the next call instantiates the packages again
        (their initialisation runs again). Writes nothing."""
        r = self.run("BEGIN DBMS_SESSION.RESET_PACKAGE; END;")
        if not r.ok:
            log.warning("DBMS_SESSION.RESET_PACKAGE failed: %s", r.error)


_PLS = 2 ** 31
ORA_INT_RANGE = {"PLS_INTEGER": (-_PLS, _PLS - 1), "BINARY_INTEGER": (-_PLS, _PLS - 1),
                 "SIMPLE_INTEGER": (-_PLS, _PLS - 1), "NATURAL": (0, _PLS - 1), "NATURALN": (0, _PLS - 1),
                 "POSITIVE": (1, _PLS - 1), "POSITIVEN": (1, _PLS - 1), "INTEGER": (None, None), "INT": (None, None),
                 "SMALLINT": (None, None)}


def _i(x: Any) -> int | None:
    if x is None:
        return None
    if isinstance(x, dict):
        return int(decimal.Decimal(x["dec"]))
    return int(x)


def _need(r: Result) -> None:
    if not r.ok:
        raise RuntimeError("catalog query failed: %s" % r.error)
