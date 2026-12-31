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
import sys
import time
from collections.abc import Iterator
from typing import Any

from ..kinds import kind
from ..values import canon, dec_text, f32, plain_text
from .base import (MAX_CALL_ROWS, Catalog, Column, Engine, Function, Package, Param, Result, Table, TableFacts, Trigger,
                   View, fetch_bounded, log)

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
    call_timeout_s = 120  # the session's time limit between calls (each round trip to the server)
    statement_timeout_s = 120  # --statement-timeout: a read by `run` (a view's rows), all its fetches together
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
        self._commit_disabled = False  # a new session: COMMIT in PL/SQL is allowed again until effects_begin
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
        rz = self.run("SELECT SESSIONTIMEZONE, DBTIMEZONE, TO_CHAR(SYSTIMESTAMP, 'TZH:TZM') FROM sys.dual")
        if rz.ok and rz.rows:
            self.session = {"session_time_zone": rz.rows[0][0], "database_time_zone": rz.rows[0][1],
                            "clock_offset": rz.rows[0][2],
                            "note": "SESSIONTIMEZONE was set; SYSDATE and SYSTIMESTAMP follow the server's clock "
                                    "(offset %s), not the session" % rz.rows[0][2]}
        r = self.run("SELECT banner_full FROM sys.v_$version")
        banner = " ".join(str(r.rows[0][0]).split()) if r.ok and r.rows else "Oracle"
        rv = self.run("SELECT version_full FROM sys.product_component_version WHERE product LIKE 'Oracle%'")
        self.release = str(rv.rows[0][0]) if rv.ok and rv.rows else ""
        # BOOLEAN is a type of SQL from Oracle 23ai on: tried once, with the server's own answer deciding
        rb = self.run("SELECT TRUE FROM sys.dual")
        self.boolean_note = None if rb.ok else (
            "SQL passes BOOLEAN only from Oracle 23ai on, and this server (%s) refused it (%s)" % (
                self.release or banner, (rb.error or "")[:80]))
        # the longest character value SQL returns: 4000 bytes, or 32767 under MAX_STRING_SIZE = EXTENDED (RPAD
        # stops at the limit, so no privilege is needed to read it)
        rl = self.run("SELECT LENGTHB(RPAD('x', 32767, 'x')) FROM sys.dual")
        if rl.ok and rl.rows:
            self.sql_text_limit = int(plain_text(rl.rows[0][0]))
        r2 = self.run("SELECT parameter, value FROM sys.nls_database_parameters WHERE parameter IN "
                      "('NLS_CHARACTERSET', 'NLS_DATE_FORMAT', 'NLS_LENGTH_SEMANTICS') ORDER BY 1")
        self.version = "%s; %s" % (banner, ", ".join("%s %s" % (a, b) for a, b in r2.rows) if r2.ok else "")
        params = dict(r2.rows) if r2.ok else {}
        # how undeclared lengths are counted, and whether a character can take more than one byte (`lengths`)
        self.length_semantics = str(params.get("NLS_LENGTH_SEMANTICS") or "BYTE").upper()
        self.multibyte = str(params.get("NLS_CHARACTERSET") or "").upper() in ("AL32UTF8", "UTF8")

    def make_read_only(self) -> str:
        # SET TRANSACTION READ ONLY is not used: it refuses to read a table whose definition changed after the
        # transaction's snapshot (ORA-01466). Every call and call-site read is rolled back instead.
        return "every function call and call-site read runs in a transaction rolled back right after the fetch"

    def close(self) -> None:
        con = getattr(self, "con", None)
        if con is not None:
            self.con = None
            try:
                con.close()
            except Exception as e:  # a connection the server already closed: nothing left to close
                log.debug("close: %s", e)

    # ---- running
    def _execute(self, sql: str, max_rows: int | None = None, deadline: float | None = None,
                 timeout_s: int = 0, what: str = "call") -> Result:
        """One statement. With max_rows (`run_rows_rolled_back`): its rows fetched in batches, at most max_rows held
        (`fetch_bounded`). With deadline: the fetches held to it by the wall clock (over it: the time limit
        timeout_s, of the call or of the read)."""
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
            if max_rows is None and deadline is None:
                rows = [[ora_canon(v, cols[j][1]) for j, v in enumerate(r)] for r in cur.fetchall()]
                return Result(cols, rows)
            rows, many, late = fetch_bounded(
                cur.fetchmany, lambda b: [[ora_canon(v, cols[j][1]) for j, v in enumerate(r)] for r in b],
                max_rows if max_rows is not None else sys.maxsize, deadline)
            if late:
                return Result(cols, error="the rows were still coming after %d s" % timeout_s,
                              limit="time limit (%d s, all the fetches of the %s)" % (timeout_s, what))
            return Result(cols, rows, too_many=many)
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
        """One statement outside any call (a view's rows, a catalog read), held to --statement-timeout: each round
        trip to the server, and all the fetches together by the wall clock. A time limit keeps the session (python-
        oracledb's thin mode interrupts the call); a lost connection is opened again and the statement run again."""
        self.con.call_timeout = self.statement_timeout_s * 1000
        try:
            r = self._execute(sql, deadline=time.time() + self.statement_timeout_s,
                              timeout_s=self.statement_timeout_s, what="read")
        finally:
            if self.con is not None:
                try:
                    self.con.call_timeout = self.call_timeout_s * 1000
                except Exception as e:  # a broken connection: reopened below
                    log.debug("call_timeout: %s", e)
        if r.limit.startswith("connection lost"):
            self.close()
            self.open()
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
        except Exception as e:  # the connection broke (a call that reached its time limit does not end the session
            # in thin mode: python-oracledb interrupts the call and keeps the session; a lost connection does): reopened
            log.warning("rollback failed, reconnecting: %s", e)
            self.close()
            self.open()
        return r

    def run_rows_rolled_back(self, sql: str, timeout_s: int, max_rows: int = MAX_CALL_ROWS) -> Result:
        """`run_rolled_back` for the rows a routine returns: fetched in batches, at most max_rows held, the fetches
        held to timeout_s by the wall clock (each round trip to the server is held to it too, `call_timeout`). The
        cursor is closed when the read stops, which ends a pipelined function's work."""
        self.con.autocommit = False
        self.con.call_timeout = timeout_s * 1000
        r = self._execute(sql, max_rows, time.time() + timeout_s, timeout_s)
        try:
            self.con.rollback()
            self.con.autocommit = True
            self.con.call_timeout = self.call_timeout_s * 1000
        except Exception as e:  # the connection broke: reopened for the next call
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
        r = self.run("SELECT username FROM sys.all_users WHERE oracle_maintained = 'N' ORDER BY 1")
        return [x[0] for x in r.rows] if r.ok else []

    def _in(self, schemas: list[str]) -> str:
        return "(%s)" % ", ".join(self.string_literal(s.upper() if s == s.lower() else s) for s in schemas)

    identity_sql = "SELECT SYS_CONTEXT('USERENV', 'SERVER_HOST'), SYS_CONTEXT('USERENV', 'DB_UNIQUE_NAME'), " \
                   "SYS_CONTEXT('USERENV', 'CON_NAME') FROM sys.dual"

    def catalog(self, schemas: list[str]) -> Catalog:
        schemas = [s.upper() if s == s.lower() else s for s in schemas]
        cat = Catalog(schemas=schemas)
        sin = self._in(schemas)
        r = self.run("SELECT c.owner, c.table_name, c.column_name, c.data_type, c.data_length, c.data_precision, "
                     "c.data_scale, c.char_used, c.virtual_column, c.char_length FROM sys.all_tab_cols c JOIN sys.all_tables t ON "
                     "t.owner = c.owner AND t.table_name = c.table_name WHERE c.owner IN %s AND c.hidden_column = 'NO' "
                     "AND t.dropped = 'NO' ORDER BY c.owner, c.table_name, c.column_id" % sin)
        _need(r)
        for own, tab, col, dtp, ln, pr, sc, cu, virt, cl in r.rows:
            ln, pr, sc, cl = (_i(x) for x in (ln, pr, sc, cl))
            if dtp in ("VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR", "RAW"):
                # a size counted in characters (CHAR_USED 'C', and the national types) is its CHAR_LENGTH; in bytes,
                # its DATA_LENGTH
                n = cl if (cu == "C" or dtp in ("NVARCHAR2", "NCHAR")) and cl else ln
                typ = "%s(%d%s)" % (dtp, n or 0, " CHAR" if cu == "C" and dtp in ("VARCHAR2", "CHAR") else "")
            elif dtp == "NUMBER" and pr is not None:
                typ = "NUMBER(%d,%d)" % (pr, sc or 0)
            elif dtp == "NUMBER" and sc == 0:
                typ = "NUMBER(38,0)"
            else:
                typ = dtp
            t = cat.tables.setdefault((own.lower(), tab.lower()), Table(own, tab))
            t.columns.append(Column(col, typ, virt == "YES"))
        r = self.run("SELECT v.owner, v.view_name, v.text, o.status FROM sys.all_views v JOIN sys.all_objects o ON "
                     "o.owner = v.owner AND o.object_name = v.view_name AND o.object_type = 'VIEW' "
                     "WHERE v.owner IN %s" % sin)
        _need(r)
        for own, name, text, status in r.rows:
            cat.views[(own.lower(), name.lower())] = View(own, name, text or "", "view", status == "VALID", status)
        r = self.run("SELECT owner, name, type, referenced_owner, referenced_name, referenced_type FROM "
                     "sys.all_dependencies WHERE owner IN %s AND referenced_owner IN %s AND type IN ('VIEW', "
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
        r = self.run("SELECT owner, object_name, object_type, status FROM sys.all_objects WHERE owner IN %s AND "
                     "object_type IN ('FUNCTION', 'PROCEDURE')" % sin)
        _need(r)
        status = {(o, n, t): s for o, n, t, s in r.rows}
        r = self.run("SELECT owner, name, type, text FROM sys.all_source WHERE owner IN %s AND type IN ('FUNCTION', "
                     "'PROCEDURE', 'PACKAGE BODY', 'TYPE', 'TYPE BODY', 'TRIGGER') "
                     "ORDER BY owner, name, type, line" % sin)
        _need(r)
        src: dict[tuple[str, str, str], list[str]] = {}
        for own, name, typ, text in r.rows:
            src.setdefault((own, name, typ), []).append(text or "")
        for (own, name, typ), lines in src.items():
            if not typ.startswith("TYPE"):
                cat.sources.append((name.lower(), typ, "".join(lines)))
            elif (own, name, "TYPE BODY") not in src and not _METHODS.search("".join(lines)):
                continue  # a type without methods holds no code
            if typ != "TRIGGER":
                cat.units[name.lower()] = cat.units.get(name.lower(), "") + "\n" + "".join(lines)
        r = self.run("SELECT owner, object_name, NVL(overload, '0'), position, argument_name, data_type, in_out "
                     "FROM sys.all_arguments WHERE owner IN %s AND package_name IS NULL AND data_level = 0 "
                     "ORDER BY owner, object_name, overload, sequence" % sin)
        _need(r)
        sigs: dict[tuple[str, str, str], list] = {}
        for own, name, ov, pos, an, dtp, io in r.rows:
            sigs.setdefault((own, name, ov), []).append((_i(pos), an, dtp, io))
        # standalone pipelined table functions (phase 3: compared by their rows)
        rp = self.run("SELECT owner, object_name FROM sys.all_procedures WHERE owner IN %s AND object_type = 'FUNCTION' "
                      "AND pipelined = 'YES'" % sin)
        piped = {(o, n) for o, n in rp.rows} if rp.ok else set()
        for (own, name, typ), st in status.items():
            if typ not in ("FUNCTION", "PROCEDURE"):
                continue
            overloads = [(k, v) for k, v in sigs.items() if k[0] == own and k[1] == name] or [((own, name, "0"), [])]
            for (o, n, ov), args in overloads:
                ret = [a for a in args if a[0] == 0]
                # a procedure without parameters has one row without a name or a type
                params = [Param((a[1] or "").lower(), a[2] or "", a[3] or "IN") for a in args if a[0] and a[0] > 0
                          and (typ == "FUNCTION" or a[1] is not None or a[2] is not None)]
                fn = Function(own, name, params, ret[0][2] if ret and typ == "FUNCTION" else "", "".join(
                    src.get((own, name, typ), [])), "plsql", st == "VALID", False, ov,
                    "function" if typ == "FUNCTION" else "procedure")
                if (own, name) in piped:
                    fn.pipelined = True  # type: ignore[attr-defined]
                cat.functions.append(fn)
        self._packages(cat, sin, src)
        self._outside(cat, sin)
        self._unread(cat, sin, src)
        return cat

    def _outside(self, cat: Catalog, sin: str) -> None:
        """What the catalog says of code outside the application: private synonyms (a synonym over a database link
        is kept as '@LINK'), the users Oracle maintains and the other users, the Oracle-supplied packages, public
        synonyms of code, and the routines of the Oracle-supplied packages the application's texts name
        (`builtins.Supplied`). When a query fails, the names in `builtins` are used instead (and more is left
        out)."""
        from ..builtins import UNNOTED, Supplied
        from ..plsql import calls_in
        r = self.run("SELECT synonym_name, table_owner, table_name, db_link FROM sys.all_synonyms WHERE owner IN %s" % sin)
        _need(r)
        for syn, town, tname, link in r.rows:
            to = ("@" + link if link else town or "", tname or "")
            if cat.synonyms.get(syn.lower(), to) != to:  # each of two schemas read has one: which is meant is not known
                cat.unsure[syn.lower()] = ("uses the synonym %s, which leads to %s.%s in one of the schemas read and to %s.%s in "
                                           "another" % (syn, *cat.synonyms[syn.lower()], *to))
            if link:
                cat.synonyms[syn.lower()] = ("@" + link, tname or "")
            elif town and tname:
                cat.synonyms[syn.lower()] = (town, tname)
        r = self.run("SELECT object_owner || '.' || object_name, statstype_schema || '.' || statstype_name FROM sys.all_associations "
                     "WHERE statstype_name IS NOT NULL AND object_owner IN %s AND statstype_schema NOT IN (SELECT username FROM "
                     "sys.all_users WHERE oracle_maintained = 'Y')" % sin)
        _need(r)
        if r.rows:
            raise RuntimeError("the statistics of %s are computed by the type %s (ASSOCIATE STATISTICS), whose code runs when a "
                               "statement is planned and is not read: nothing was read or called on either side" % tuple(r.rows[0]))
        for view, cols in (("policies", "object_owner || '.' || object_name || ' (' || pf_owner || '.' || function || ')' FROM sys.%s WHERE enable "
                            "= 'YES' AND object_owner IN "), ("audit_policies", "object_schema || '.' || object_name || ' (' || pf_schema || '.' "
                                                              "|| pf_function || ')' FROM sys.%s WHERE enabled = 'YES' AND pf_function IS NOT "
                                                              "NULL AND object_schema IN ")):
            r = self.run("SELECT " + cols % ("all_" + view) + sin + " ORDER BY 1")
            cat.policies += [x[0] for x in r.rows] if r.ok else []
            if not r.ok:  # the second view is for few accounts
                cat.policies_unseen += "; " * bool(cat.policies_unseen) + "SELECT " + cols % ("dba_" + view) + sin
        for name in UNNOTED - set(cat.units) - set(cat.synonyms):
            r = self.run("SELECT COUNT(*) FROM sys.dba_objects WHERE object_name = %s" % self.string_literal(name.upper()))
            if not r.ok or _i(r.rows[0][0]):
                cat.unsure[name] = ("calls %s, by which Oracle runs a function of the application where it has one, which "
                                    "this account cannot tell" % name.upper())
        sup = Supplied()
        cat.supplied = sup
        read = {s.lower() for s in cat.schemas}
        r1 = self.run("SELECT username, oracle_maintained FROM sys.all_users")
        r2 = self.run("SELECT owner, object_name FROM sys.all_objects WHERE object_type = 'PACKAGE' AND "
                      "oracle_maintained = 'Y'")
        r3 = self.run("SELECT s.synonym_name, s.table_owner, s.table_name, s.db_link, o.object_type, "
                      "o.oracle_maintained FROM sys.all_synonyms s LEFT JOIN sys.all_objects o ON o.owner = s.table_owner "
                      "AND o.object_name = s.table_name AND o.object_type IN ('PACKAGE', 'FUNCTION', 'PROCEDURE') "
                      "WHERE s.owner = 'PUBLIC' AND (s.db_link IS NOT NULL OR o.object_type IS NOT NULL)")
        r = self.run("SELECT s.synonym_name FROM sys.all_synonyms s WHERE s.owner = 'PUBLIC' AND s.synonym_name IN %s AND NOT EXISTS (SELECT "
                     "1 FROM sys.all_objects o WHERE o.owner = s.table_owner AND o.object_name = s.table_name AND o.object_type IN "
                     "('TABLE', 'VIEW', 'SEQUENCE'))" % sin)
        _need(r)
        sup.over = {x[0].lower() for x in r.rows}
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
            r = self.run("SELECT object_name, procedure_name FROM sys.all_procedures WHERE object_type = 'PACKAGE' AND "
                         "procedure_name IS NOT NULL AND object_name IN (%s) AND owner IN (SELECT username FROM "
                         "sys.all_users WHERE oracle_maintained = 'Y')" % ", ".join(
                             self.string_literal(n.upper()) for n in chunk))
            if not r.ok:
                log.warning("the routines of Oracle-supplied packages could not be read: %s", r.error[:200])
                return
            # only a package whose routines were listed: a name not among them is a constant, type or exception
            for pkg, proc in r.rows:
                sup.routines.setdefault(pkg.lower(), set()).add(proc.lower())
        sup.known = True
        self._lob_writers(sup)

    def _lob_writers(self, sup: Any) -> None:
        """Of Oracle's own code that the tool lets run: what takes a LOB, or what may hold one, as OUT or IN OUT (`lobs`)."""
        from ..builtins import PURE_PACKAGES, PURE_ROUTINES, PURE_TYPES
        from ..lobs import PLAIN
        run = sorted({*PURE_PACKAGES, *PURE_ROUTINES} - {"dbms_db_version"})  # that one holds constants
        plain = "data_type NOT IN (%s) AND data_type NOT LIKE 'TIME%%' AND data_type NOT LIKE 'INTERVAL%%'" % ", ".join(
            self.string_literal(x) for x in PLAIN)
        r = self.run("SELECT package_name, MAX(CASE WHEN in_out <> 'IN' AND position > 0 AND %s THEN object_name END) FROM sys.all_arguments "
                     "WHERE owner = 'SYS' AND package_name IN (%s) GROUP BY package_name, object_name" % (plain, ", ".join(
                         self.string_literal(x.upper()) for x in run)))
        _need(r)
        sup.lob_out = {x[1].lower() for x in r.rows if x[1]}
        sup.lob_unseen = set(run) - {x[0].lower() for x in r.rows}
        r = self.run("SELECT DISTINCT method_name FROM sys.all_method_params WHERE type_name IN (%s) AND param_mode <> 'IN' AND param_name "
                     "<> 'SELF' AND %s" % (", ".join(self.string_literal(x.upper()) for x in sorted(PURE_TYPES)), plain.replace(
                         "data_type", "param_type_name")))
        _need(r)
        sup.lob_out |= {x[0].lower() for x in r.rows}

    def _unread(self, cat: Catalog, sin: str, src: dict) -> None:
        """What the code of the schemas read depends on and this account cannot read (`builtins.Unread`): an Oracle
        account sees the text of a helper only when a grant shows it, but every row of ALL_DEPENDENCIES of a function
        it may execute, also those that name an object it cannot see. Each query must succeed: without them nothing
        would tell a helper that cannot be seen from no helper."""
        from ..builtins import MAINTAINED, Unread
        un = Unread(read={s.upper() for s in cat.schemas},
                    maintained={u.upper() for u in (cat.supplied.users or MAINTAINED)})
        r = self.run("SELECT owner, name, type, referenced_owner, referenced_name, referenced_type, "
                     "referenced_link_name FROM sys.all_dependencies WHERE owner IN %s" % sin)
        _need(r)
        for own, name, typ, rown, rname, rtyp, link in r.rows:
            un.refs.setdefault((own, name, typ), []).append((rown or "", rname or "", rtyp or "", link or ""))
        r = self.run("SELECT owner, object_name, object_type, status FROM sys.all_objects WHERE owner IN %s" % sin)
        _need(r)
        for own, name, typ, st in r.rows:
            un.objects.setdefault((own, name), {})[typ] = st
        # the code a virtual column calls has no row in ALL_DEPENDENCIES; its expression names it as "OWNER"."NAME"(
        r = self.run("SELECT owner, table_name, data_default FROM sys.all_tab_cols WHERE owner IN %s AND virtual_column = "
                     "'YES' AND user_generated = 'YES'" % sin)
        _need(r)
        code = [(own, name, "TABLE", text) for own, name, text in r.rows]
        # the function an index computes runs with every row that is written
        r = self.run("SELECT table_owner, table_name, index_owner, index_name, column_expression FROM "
                     "sys.all_ind_expressions WHERE table_owner IN %s ORDER BY 1, 2, 3, 4, column_position" % sin)
        _need(r)
        for town, tab, own, name, text in r.rows:
            code.append((own, name, "INDEX", text))
            un.indexes.setdefault((town.lower(), tab.lower()), []).append(("%s.%s" % (own, name), text or ""))
        for own, name, kind_of, text in code:
            for to in re.findall(r'"([^"]+)"\."([^"]+)"(?=\s*[(.])', text or ""):
                typ = [t for t in ("PACKAGE", "TYPE", "OPERATOR") if t in un.objects.get(to, {})] or ["FUNCTION"]
                un.refs.setdefault((own, name, kind_of), []).append((*to, typ[0], ""))
        r = self.run("SELECT owner, type_name, methods FROM sys.all_types WHERE owner IS NOT NULL")
        _need(r)
        un.methods = {(own, name): _i(m) or 0 for own, name, m in r.rows}
        # a body that is not seen is known not to exist in the account's own schema, and with DEBUG ANY PROCEDURE
        r = self.run("SELECT USER FROM sys.dual")
        _need(r)
        un.whole.add(r.rows[0][0])
        r = self.run("SELECT COUNT(*) FROM sys.session_privs WHERE privilege = 'DEBUG ANY PROCEDURE'")
        if r.ok and _i(r.rows[0][0]):
            un.whole |= un.read
        r = self.run("SELECT schema FROM sys.session_schema_privs WHERE privilege = 'DEBUG ANY PROCEDURE'")
        if r.ok:  # a view of Oracle 23ai and later
            un.whole |= {x[0] for x in r.rows}
        un.texts = {k: "".join(v) for k, v in src.items()}
        un.texts.update({(v.schema, v.name, "VIEW"): v.text for v in cat.views.values()})
        r = self.run("SELECT DISTINCT owner, name, type FROM sys.all_errors WHERE owner IN %s AND attribute = 'ERROR'" % sin)
        _need(r)
        un.errors = {tuple(x) for x in r.rows}
        self._bodies(un)
        # the synonyms the code names (one may lead to another), and what each leads to
        todo = {x[1] for rs in un.refs.values() for x in rs if x[2] == "SYNONYM" and x[0] not in un.maintained}
        done: set = set()
        while todo - done:
            names = sorted(todo - done)
            done |= todo
            for i in range(0, len(names), 500):
                nin = ", ".join(self.string_literal(n) for n in names[i:i + 500])
                r = self.run("SELECT owner, synonym_name, table_owner, table_name, db_link FROM sys.all_synonyms WHERE "
                             "synonym_name IN (%s)" % nin)
                _need(r)
                for own, syn, town, tname, link in r.rows:
                    un.synonyms[(own, syn)] = (town or "", tname or "", link or "")
                far = sorted({un.synonyms[k][1] for k in un.synonyms if k[1] in names[i:i + 500]})
                for j in range(0, len(far), 500):
                    r = self.run("SELECT owner, object_name, object_type, status FROM sys.all_objects WHERE object_name "
                                 "IN (%s)" % ", ".join(self.string_literal(n) for n in far[j:j + 500]))
                    _need(r)
                    for own, name, typ, st in r.rows:
                        un.objects.setdefault((own, name), {})[typ] = st
            todo |= {t[1] for t in un.synonyms.values() if "SYNONYM" in un.objects.get((t[0], t[1]), {})}
        # code of Oracle's that this account may not execute is in no list of what it sees; the code read may use it
        for rs in un.refs.values():
            for own, name, typ, _ in rs:
                if own in un.maintained and typ == "PACKAGE":
                    cat.supplied.packages.setdefault(name.lower(), own)
        for (own, syn), (town, tname, link) in un.synonyms.items():
            if own == "PUBLIC" and town in un.maintained and not link and (town, tname) not in un.objects:
                cat.supplied.packages.setdefault(syn.lower(), town)
                cat.supplied.standalone.setdefault(syn.lower(), "%s.%s" % (town, tname))
        cat.unread = un

    def _bodies(self, un: Any) -> None:
        """What the bodies of packages and types, the specifications of types, and triggers use where ALL_DEPENDENCIES
        lists nothing of them to this account: the names in their texts, asked of DBA_OBJECTS (`Unread.add_named`).
        Without that view they stay without an entry, which leaves out what uses them."""
        from ..plsql import call_sites
        keys = [k for k in sorted(un.texts) if k[2] in ("PACKAGE BODY", "TYPE", "TYPE BODY", "TRIGGER") and
                k not in un.refs and (k[0] not in un.whole or k[2] == "TRIGGER")]
        if not keys or not self.run("SELECT COUNT(*) FROM sys.dba_objects WHERE ROWNUM < 2").ok:
            return
        names = sorted({p.upper() for k in keys for s in call_sites(un.texts[k]) for p in s.parts[:2]})
        found: dict[tuple, set] = {}
        for i in range(0, len(names), 500):
            r = self.run("SELECT DISTINCT owner, object_name, object_type FROM sys.dba_objects WHERE UPPER(object_name) "
                         "IN (%s) AND object_type NOT LIKE '% BODY' AND object_type NOT LIKE '% PARTITION'".replace(
                             "%s", ", ".join(self.string_literal(n) for n in names[i:i + 500])))
            _need(r)
            for own, name, typ in r.rows:
                found.setdefault((own.upper(), name.upper()), set()).add((name, typ))
        for k in keys:
            un.add_named(k, found)

    def _packages(self, cat: Catalog, sin: str, src: dict) -> None:
        """The packages of the schemas: texts, states, public routines and their arguments, all from the catalog
        (ALL_OBJECTS, ALL_SOURCE, ALL_PROCEDURES, ALL_ARGUMENTS), and the private synonyms (ALL_SYNONYMS)."""
        from ..plsql import parse_spec
        r = self.run("SELECT owner, object_name, object_type, status FROM sys.all_objects WHERE owner IN %s AND "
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
        r = self.run("SELECT owner, name, text FROM sys.all_source WHERE owner IN %s AND type = 'PACKAGE' "
                     "ORDER BY owner, name, line" % sin)
        _need(r)
        spec: dict[tuple[str, str], list[str]] = {}
        for own, name, text in r.rows:
            spec.setdefault((own, name), []).append(text or "")
        for pk in cat.packages.values():
            pk.spec = "".join(spec.get((pk.schema, pk.name), []))
            pk.body = "".join(src.get((pk.schema, pk.name, "PACKAGE BODY"), []))
            # the initialisers of the specification's variables run on the package's first use, as the body's do
            first = parse_spec(pk.spec).decl_text if pk.spec else ""
            if first.strip():
                cat.units[pk.name.lower()] = cat.units.get(pk.name.lower(), "") + "\n" + first
        r = self.run("SELECT owner, object_name, procedure_name, subprogram_id, overload, pipelined FROM "
                     "sys.all_procedures WHERE owner IN %s AND object_type = 'PACKAGE' AND procedure_name IS NOT NULL "
                     "ORDER BY owner, object_name, subprogram_id" % sin)
        _need(r)
        subs = [(own, pkg, name, _i(sid), ov or "", pip == "YES") for own, pkg, name, sid, ov, pip in r.rows]
        r = self.run("SELECT owner, package_name, subprogram_id, position, argument_name, data_type, in_out, "
                     "defaulted, type_owner, type_name, type_subname FROM sys.all_arguments WHERE owner IN %s AND "
                     "package_name IS NOT NULL AND data_level = 0 ORDER BY owner, package_name, subprogram_id, "
                     "sequence" % sin)
        _need(r)
        args: dict[tuple[str, str, int | None], list] = {}
        for own, pkg, sid, pos, an, dtp, io, dflt, tow, tn, tsn in r.rows:
            args.setdefault((own, pkg, _i(sid)), []).append((_i(pos), an, dtp, io, dflt, tn, tsn))
        # the schema-level SQL types (CREATE TYPE, in the type catalog) that package routines take or return
        rt = self.run("SELECT DISTINCT a.type_name FROM sys.all_arguments a JOIN sys.all_types t ON t.owner = a.type_owner "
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
            return exponent_literal(s) or s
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
        return self._text_literal(s, param)

    TEXT_PIECE = 1000  # characters of one piece of a long text literal (at most 4000 bytes: Oracle's literal limit)

    def _text_literal(self, s: str, param: Param) -> str:
        """A text as a literal: a long one in pieces joined by || (a literal holds at most 4000 bytes), each piece
        TO_CLOB for a CLOB parameter (so that SQL carries it whole)."""
        if len(s) <= self.TEXT_PIECE:
            return self.string_literal(s)
        lob = param.type.upper().split("(")[0].strip() in ("CLOB", "NCLOB")
        pieces = [self.string_literal(s[i:i + self.TEXT_PIECE]) for i in range(0, len(s), self.TEXT_PIECE)]
        return "(%s)" % " || ".join(("TO_CLOB(%s)" % p) if lob else p for p in pieces)

    def carries(self, value: Any, param: Param, path: str) -> str:
        """'' when the call path carries the value to the parameter, else why not: a text of more bytes than Oracle's
        SQL returns and takes (`sql_text_limit`: 4000, or 32767 under MAX_STRING_SIZE = EXTENDED) on a call from SQL,
        or than PL/SQL holds (32767) on a call from a PL/SQL block. A CLOB parameter takes any length."""
        if not isinstance(value, str) or kind(param.type, "oracle") != "text" or \
                param.type.upper().split("(")[0].strip() in ("CLOB", "NCLOB"):
            return ""
        n = len(value.encode("utf-8"))
        limit = self.sql_text_limit if path == "sql" else 32767
        if n <= limit:
            return ""
        return "a text of %d bytes, more than %s carries (%d bytes)" % (
            n, "Oracle's SQL" if path == "sql" else "a PL/SQL block", limit)

    def fits(self, value: Any, param: Param) -> str:
        """Whether a value reaches the parameter unchanged: Oracle rounds a fraction given to an integer subtype
        (PLS_INTEGER, BINARY_INTEGER, NATURAL, POSITIVE, SIMPLE_INTEGER, INTEGER) and refuses a value outside its
        range; a BOOLEAN parameter takes only TRUE, FALSE or NULL."""
        if value is None:
            return ""
        u = param.type.upper().split("(")[0].strip()
        if u in ("BOOLEAN", "PL/SQL BOOLEAN"):
            return "" if isinstance(value, bool) else "not a BOOLEAN"
        why = number_range(value, param.type) if u not in ORA_INT_RANGE else ""  # an integer subtype: its range below
        if why:
            return why
        if u in ("BINARY_DOUBLE", "BINARY_FLOAT"):  # FLOAT, REAL and DOUBLE PRECISION are NUMBER types on Oracle
            d = _plain_number(value)
            if d is not None and d != 0 and not decimal.Decimal("1e-130") <= d.copy_abs() < decimal.Decimal("1e126"):
                # the verifier writes a number as a NUMBER literal: beyond NUMBER's range it never reaches the type
                return "a number beyond what a NUMBER literal holds (%s)" % u
            return ""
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
        r = self.run("BEGIN SYS.DBMS_SESSION.RESET_PACKAGE; END;")
        if not r.ok:
            log.warning("SYS.DBMS_SESSION.RESET_PACKAGE failed: %s", r.error)

    # ---- phase 3: calls through PL/SQL, and calls compared by their effects
    supports_effects = True
    # True only in the tests that force a routine to commit despite the rules (to show the guard stops the run)
    allow_commit_in_procedure = False

    def effects_catalog(self, cat: Catalog) -> None:
        """Triggers (ALL_TRIGGERS, their texts from ALL_SOURCE), primary keys and the foreign keys that point at a
        table with an action (ALL_CONSTRAINTS), column defaults and identity columns (ALL_TAB_COLUMNS), sequences
        (ALL_SEQUENCES) of the schemas read."""
        sin = self._in(cat.schemas)
        r = self.run("SELECT owner, name, text FROM sys.all_source WHERE owner IN %s AND type = 'TRIGGER' "
                     "ORDER BY owner, name, line" % sin)
        _need(r)
        texts: dict[tuple, list[str]] = {}
        for own, name, text in r.rows:
            texts.setdefault((own, name), []).append(text or "")
        # the columns of UPDATE OF (ALL_TRIGGER_COLS, COLUMN_LIST = 'YES')
        r = self.run("SELECT trigger_owner, trigger_name, column_name FROM sys.all_trigger_cols WHERE table_owner IN %s "
                     "AND column_list = 'YES' ORDER BY trigger_owner, trigger_name, column_name" % sin)
        _need(r)
        upd_of: dict[tuple, list] = {}
        for own, name, col in r.rows:
            upd_of.setdefault((own, name), []).append(col)
        ask = ("SELECT owner, trigger_name, table_owner, table_name, trigger_type, triggering_event, status, when_clause "
               "FROM %s WHERE table_owner IN %s AND base_object_type IN ('TABLE', 'VIEW') ORDER BY owner, trigger_name")
        r = self.run(ask % ("sys.dba_triggers", sin))
        if not r.ok:
            r = self.run(ask % ("sys.all_triggers", sin))
            self._unseen_triggers(cat, sin)
        _need(r)
        for own, name, town, tname, ttype, event, status, when in r.rows:
            ttype = (ttype or "").upper()
            timing = "INSTEAD OF" if ttype.startswith("INSTEAD") else ttype.split(" ")[0]
            level = "ROW" if "EACH ROW" in ttype or timing == "INSTEAD OF" else "STATEMENT"
            cat.triggers.append(Trigger(own, name, ((town or "").lower(), (tname or "").lower()), timing,
                                        " OR ".join(x.strip() for x in (event or "").split(" OR ")), level,
                                        status == "ENABLED", "".join(texts.get((own, name), [])),
                                        columns=upd_of.get((own, name), []), when=(when or "").strip()))
        # DDL and system triggers (on a schema or the database): listed, never compared
        r = self.run("SELECT owner, trigger_name, base_object_type, triggering_event FROM sys.all_triggers WHERE owner IN "
                     "%s AND base_object_type NOT IN ('TABLE', 'VIEW') ORDER BY owner, trigger_name" % sin)
        _need(r)
        for own, name, base, event in r.rows:
            cat.other_triggers.append({"name": "%s.%s" % (own, name), "what": "a trigger on the %s, on %s" % (
                (base or "?").strip().lower(), " OR ".join(x.strip() for x in (event or "").split(" OR ")))})
        r = self.run("SELECT c.owner, c.table_name, cc.column_name FROM sys.all_constraints c JOIN sys.all_cons_columns cc ON "
                     "cc.owner = c.owner AND cc.constraint_name = c.constraint_name WHERE c.constraint_type = 'P' AND "
                     "c.owner IN %s ORDER BY c.owner, c.table_name, cc.position" % sin)
        _need(r)
        for own, tab, col in r.rows:
            cat.facts.setdefault((own.lower(), tab.lower()), TableFacts()).primary_key.append(col)
        r = self.run("SELECT c.owner, c.table_name, c.constraint_name, cc.column_name FROM sys.all_constraints c JOIN "
                     "sys.all_cons_columns cc ON cc.owner = c.owner AND cc.constraint_name = c.constraint_name WHERE "
                     "c.constraint_type = 'U' AND c.owner IN %s ORDER BY c.owner, c.table_name, c.constraint_name, "
                     "cc.position" % sin)
        if r.ok:  # unique keys (the statements over several rows of a trigger's table, `triggers.statements`)
            uk: dict = {}
            for own, tab, con, col in r.rows:
                uk.setdefault((own.lower(), tab.lower(), con), []).append(col)
            for (own, tab, _), cols in uk.items():
                cat.facts.setdefault((own, tab), TableFacts()).unique_keys.append(cols)
        # the tables that refer to these, in every schema: ALL_CONSTRAINTS shows those the account may read
        ask = ("SELECT c.owner, c.table_name, p.owner, p.table_name, c.delete_rule FROM %s c JOIN %s p ON p.owner = "
               "c.r_owner AND p.constraint_name = c.r_constraint_name WHERE c.constraint_type = 'R' AND p.owner IN %s")
        r = self.run(ask % ("sys.dba_constraints", "sys.dba_constraints", sin))
        if not r.ok:
            r = self.run(ask % ("sys.all_constraints", "sys.all_constraints", sin))
            _need(r)
            self._unseen_children(cat, sin)
        for own, tab, pown, ptab, rule in r.rows:
            cat.facts.setdefault((pown.lower(), ptab.lower()), TableFacts()).referred_by.append(
                ((own.lower(), tab.lower()), rule or "NO ACTION", "NO ACTION"))
        r = self.run("SELECT owner, table_name, column_name, data_default, identity_column FROM sys.all_tab_columns "
                     "WHERE owner IN %s AND (default_length > 0 OR identity_column = 'YES')" % sin)
        _need(r)
        for own, tab, col, dflt, ident in r.rows:
            f = cat.facts.setdefault((own.lower(), tab.lower()), TableFacts())
            if dflt:
                f.defaults[col.lower()] = str(dflt).strip().lower()
            if ident == "YES":
                f.identity.add(col.lower())
        r = self.run("SELECT owner, table_name, column_name FROM sys.all_tab_columns WHERE owner IN %s AND nullable = 'N'"
                     % sin)
        if r.ok:
            for own, tab, col in r.rows:
                cat.facts.setdefault((own.lower(), tab.lower()), TableFacts()).not_null.add(col.lower())
        r = self.run("SELECT owner, table_name, column_name FROM sys.all_tab_cols WHERE owner IN %s AND virtual_column = "
                     "'YES' AND hidden_column = 'NO'" % sin)
        if r.ok:
            for own, tab, col in r.rows:
                cat.facts.setdefault((own.lower(), tab.lower()), TableFacts()).generated.add(col.lower())
        r = self.run("SELECT sequence_owner, sequence_name FROM sys.all_sequences WHERE sequence_owner IN %s "
                     "ORDER BY 1, 2" % sin)
        _need(r)
        cat.sequences = [(o, n) for o, n in r.rows]
        self._server_writes(cat, sin)
        cat.effects_read = True

    def _server_writes(self, cat: Catalog, sin: str) -> None:
        """The tables that the server writes by itself with a table of these schemas: its materialized view log, the log
        of an updatable materialized view, a view refreshed on statement, the storage of a nested table, the tables of an
        index, a child partitioned by reference (its rows move with the parent's). Where a trigger, an index on a function
        or a column with code hangs on one, or the account cannot see whether one does, what writes the table is left out
        (`TableFacts.server_writes`). Where code hangs on a table that is none a routine writes by name, and the catalog
        does not say with which it is written, what writes any table is left out."""
        def ask(sql: str, need: bool = True) -> tuple[list, bool]:
            r = self.run(sql.replace("{v}", "sys.dba"))
            if r.ok:
                return r.rows, True
            r = self.run(sql.replace("{v}", "sys.all"))
            if need or "ORA-00904" not in r.error and "ORA-00942" not in r.error:  # an earlier version has no such column or view
                _need(r)
            return (r.rows if r.ok else []), False
        by: dict[tuple, dict] = {}  # table -> {the table the server writes with it: what that is}
        for own, tab, log_table in ask("SELECT log_owner, master, log_table FROM {v}_mview_logs WHERE log_owner IN %s" % sin)[0]:
            by.setdefault((own, tab), {})[(own, log_table)] = "its materialized view log"
        for own, tab, log_table in ask("SELECT owner, mview_name, update_log FROM {v}_mviews WHERE owner IN %s AND update_log IS "
                                       "NOT NULL" % sin)[0]:
            by.setdefault((own, tab), {})[(own, log_table)] = "the log of the updatable materialized view"
        logged = set(by)  # the tables whose log the account sees
        for town, tab, own, name in ask(
                "SELECT d.detailobj_owner, d.detailobj_name, m.owner, m.container_name FROM {v}_mviews m JOIN {v}_mview_detail_"
                "relations d ON d.owner = m.owner AND d.mview_name = m.mview_name WHERE m.refresh_mode = 'STATEMENT' AND "
                "d.detailobj_owner IN %s" % sin, need=False)[0]:
            by.setdefault((town, tab), {})[(own, name)] = "a materialized view refreshed on statement"
        for town, tab, own, name in ask(
                "SELECT i.table_owner, i.table_name, i.owner, NVL(t.table_name, 'VECTOR$' || i.index_name || '$%%') FROM {v}_indexes i "
                "LEFT JOIN {v}_tables t ON t.owner = i.owner AND t.table_name LIKE 'VECTOR$' || i.index_name || '$%%' WHERE i.index_type = 'VECTOR' AND "
                "i.table_owner IN %s" % sin)[0]:
            by.setdefault((town, tab), {})[(own, name)] = "a table of its vector index"
        for own, tab, name in ask("SELECT owner, parent_table_name, table_name FROM {v}_nested_tables WHERE owner IN %s" % sin)[0]:
            by.setdefault((own, tab), {})[(own, name)] = "the storage of its nested table"
        for town, tab, own, name in ask(  # a text index, an XML index: its path table too
                "SELECT i.table_owner, i.table_name, i.owner, NVL(s.secondary_object_name, i.index_name) FROM {v}_indexes i LEFT JOIN "
                "{v}_secondary_objects s ON i.owner = s.index_owner AND i.index_name = s.index_name WHERE i.ityp_name IS NOT NULL AND "
                "i.table_owner IN %s" % sin)[0]:
            by.setdefault((town, tab), {})[(own, name)] = "a table of its index"
        for town, tab, name in ask(  # Oracle 23 and later
                "SELECT t.owner, t.table_name, 'SYS_RESERVJRNL_' || o.object_id FROM {v}_tables t JOIN {v}_objects o ON o.owner = "
                "t.owner AND o.object_name = t.table_name AND o.object_type = 'TABLE' WHERE t.has_reservable_column = 'YES' AND "
                "t.owner IN %s" % sin, need=False)[0]:
            by.setdefault((town, tab), {})[(town, name)] = "the journal of its reservable columns"
        for town, tab, name in ask("SELECT owner, table_name, 'DT$_' || table_name FROM {v}_tab_cols WHERE column_name LIKE 'CDRTS$%%' "
                                   "AND owner IN %s" % sin)[0]:
            by.setdefault((town, tab), {})[(town, name)] = "its table of deleted rows for automatic conflict resolution"
        kids, all_kids = ask("SELECT p.owner, p.table_name, c.owner, c.table_name FROM {v}_part_tables t JOIN {v}_constraints c ON c.owner = "
                   "t.owner AND c.constraint_name = t.ref_ptn_constraint_name JOIN {v}_constraints p ON p.owner = c.r_owner AND "
                   "p.constraint_name = c.r_constraint_name WHERE t.partitioning_type = 'REFERENCE' AND p.owner IN %s" % sin)
        for town, tab, own, name in kids:
            by.setdefault((town, tab), {})[(own, name)] = "a table partitioned by reference to it"
        # a child that is not shown moves with the rows of a partitioned table: whatever refers to that table may be one
        for own, tab in [] if all_kids else ask("SELECT owner, table_name FROM {v}_part_tables WHERE owner IN %s" % sin)[0]:
            f = cat.facts.get((own.lower(), tab.lower()))
            if f and (f.unseen_children or any(child not in cat.tables for child, _, _ in f.referred_by)):
                f.unseen_parts = ("changes %s.%s, a partitioned table: whether a table partitioned by reference to it moves with its rows, "
                                  "and what hangs on that one, is unknown to this account (GRANT READ ON SYS.DBA_PART_TABLES and "
                                  "SYS.DBA_CONSTRAINTS shows it)" % (own, tab))
        user = self.run("SELECT USER FROM sys.dual")
        _need(user)
        rows, all_triggers = ask("SELECT table_owner, table_name FROM {v}_triggers WHERE base_object_type = 'TABLE' AND "
                                 "status = 'ENABLED'")
        fires = {tuple(x) for x in rows}
        rows, all_indexes = ask("SELECT table_owner, table_name, column_expression FROM {v}_ind_expressions")
        calls = {(own, tab) for own, tab, text in rows if re.search(r'"[^"]+"\."[^"]+"\s*[(.]', text or "")}
        columns = {tuple(x) for x in ask(  # a virtual column, a CHECK, a default
            "SELECT owner, name FROM {v}_dependencies WHERE type = 'TABLE' AND referenced_type IN ('FUNCTION', 'PACKAGE', 'OPERATOR') "
            "AND owner IN %s AND referenced_owner NOT IN (SELECT username FROM sys.all_users WHERE oracle_maintained = 'Y')" % sin)[0]}
        found: set = set()

        def same(k: tuple, x: tuple) -> bool:  # NAME$%: of the tables of another schema's index only the beginning is known
            return k == x or k[1].endswith("$%") and k[0] == x[0] and x[1].startswith(k[1][:-1])
        for (own, tab), first in by.items():
            seen: dict = {}
            todo = dict(first)
            while todo:  # a table written so may have a log of its own
                k = next(iter(todo))
                seen[k] = todo.pop(k)
                todo.update({x: w for y in by if same(k, y) for x, w in by[y].items() if x not in seen})
            found |= {x for x in fires | calls | columns if any(same(k, x) for k in seen)}
            for k, what in seen.items():
                hangs = "an index on a function" if any(same(k, x) for x in calls) else "a trigger" if any(
                    same(k, x) for x in fires) and k not in {x[2:] for x in map(tuple, kids)} else \
                    "a column with code" if k in columns else ""
                if hangs or k[0] != user.rows[0][0] and not (all_triggers and all_indexes):
                    cat.facts.setdefault((own.lower(), tab.lower()), TableFacts()).server_writes = (
                        "writes %s.%s, and with it the server writes %s.%s (%s), %s" % (own, tab, *k, what, (
                            "which has %s: that code is not read" % hangs) if hangs else "of which this account cannot see what "
                            "hangs on it (GRANT READ ON SYS.DBA_TRIGGERS and SYS.DBA_IND_EXPRESSIONS shows it)"))
                    break
        # tables no routine writes by name, or whose name says that it may be so
        odd = {tuple(x) for x in ask("SELECT owner, table_name FROM {v}_all_tables WHERE owner IN %s AND (nested = 'YES' OR secondary = "
                                     "'Y' OR iot_type IN ('IOT_OVERFLOW', 'IOT_MAPPING'))" % sin)[0]}
        odd |= {k for k in fires | calls | columns if k[0] in cat.schemas and re.match(
            r"\w*\$_|(?:DR|AW|DM|CR|SYS|BIN|VECTOR)\$|SYS_\w*\$", k[1])}  # as Oracle names its own: LOG$T is a table like any other
        odd |= {tuple(x) for x in ask("SELECT table_owner, table_name FROM {v}_xml_out_of_line_tables", need=False)[0]}
        # one that the account is not shown: DBA_OBJECTS alone says whether it is of that kind
        rows, all_objects = ask("SELECT owner, object_name FROM {v}_objects WHERE secondary = 'Y' AND owner IN %s" % sin)
        odd |= {tuple(x) for x in rows}
        if not all_objects:
            odd |= {k for k in fires | calls | columns if k[0] in cat.schemas} - {
                tuple(x) for x in ask("SELECT owner, table_name FROM {v}_all_tables WHERE owner IN %s" % sin)[0]}
        internal = self.run("SELECT DISTINCT table_name, internal_trigger_type FROM sys.all_internal_triggers")
        _need(internal)
        found |= {k for tab, _ in internal.rows for k in odd if k[1] == "MLOG$_" + tab}  # a log not shown: its table is told below
        for k in sorted((fires | calls | columns) & odd - found)[:1]:
            for key, t in cat.tables.items():
                cat.facts.setdefault(key, TableFacts()).server_writes = (
                    "writes %s.%s: code hangs on the table %s.%s (%s), which the server writes by itself, and the catalog does not say "
                    "with which table" % (t.schema, t.name, *k, "a trigger" if k in fires else "an index on a function" if k in calls
                                          else "a column with code"))
        from ..plsql import tokens
        for own, tab, name, town, tname in ask(
                "SELECT table_owner, table_name, index_name, ityp_owner, ityp_name FROM {v}_indexes WHERE ityp_name IS NOT NULL AND "
                "table_owner IN %s AND ityp_owner NOT IN (SELECT username FROM sys.all_users WHERE oracle_maintained = 'Y')" % sin)[0]:
            cat.facts.setdefault((own.lower(), tab.lower()), TableFacts()).server_writes = (
                "writes %s.%s, and with it runs the routines of the index type %s.%s (index %s), which are not read" % (
                    own, tab, town, tname, name))
        # a crossedition trigger of a later edition fires here, and the views of this edition do not show it
        rows, seen_all = ask("SELECT owner, name, text FROM {v}_source_ae WHERE type = 'TRIGGER' AND edition_name <> SYS_CONTEXT("
                             "'USERENV', 'CURRENT_EDITION_NAME') ORDER BY owner, name, edition_name, line")
        texts: dict = {}
        for own, name, line in rows:
            texts[(own, name)] = texts.get((own, name), "") + (line or "")
        crossing = {k: {x.v.upper() for x in tokens(t)} for k, t in texts.items() if re.search(r"(?i)\bcrossedition\b", t)}
        editions = self.run("SELECT edition_name FROM sys.all_editions")
        _need(editions)
        blind = not seen_all and len(editions.rows) > 1
        for key, t in cat.tables.items():
            by_name = [k for k, words in crossing.items() if t.name.upper() in words]
            if by_name or blind and t.schema != user.rows[0][0]:
                cat.facts.setdefault(key, TableFacts()).server_writes = "writes %s.%s, %s" % (t.schema, t.name, (
                    "and the crossedition trigger %s.%s of another edition fires with it: its code is not read" % by_name[0]
                    if by_name else "and this account cannot see whether a crossedition trigger of another edition fires with it "
                    "(GRANT READ ON SYS.DBA_SOURCE_AE shows it)"))
        # a log this account does not see: Oracle names the tables whose writes it follows, without their owner
        for tab, kind in internal.rows:
            for key, t in cat.tables.items():
                if t.name == tab and (t.schema, t.name) not in logged:
                    cat.facts.setdefault(key, TableFacts()).server_writes = (
                        "writes %s.%s, and with it the server writes a table that this account cannot see (%s): what hangs on it "
                        "is unknown (GRANT READ ON SYS.DBA_MVIEW_LOGS, SYS.DBA_TRIGGERS and SYS.DBA_IND_EXPRESSIONS shows it)" % (
                            t.schema, t.name, (kind or "").lower()))

    def _unseen_triggers(self, cat: Catalog, sin: str) -> None:
        """Without DBA_TRIGGERS, ALL_TRIGGERS shows an account that is not the owner the triggers of the tables granted
        to it one by one (or to its roles); of a table that it reads by READ ANY TABLE or SELECT ANY TABLE it shows
        none, and does not say that it leaves them out."""
        r = self.run("SELECT USER FROM sys.dual")
        _need(r)
        user = r.rows[0][0]
        r = self.run("SELECT privilege FROM sys.session_privs WHERE privilege = 'CREATE ANY TRIGGER'")
        _need(r)
        if r.rows:  # shown every trigger
            return
        r = self.run("SELECT DISTINCT table_schema, table_name FROM sys.all_tab_privs WHERE table_schema IN %s AND privilege "
                     "IN ('SELECT', 'READ')" % sin)
        _need(r)
        granted = {(o.lower(), t.lower()) for o, t in r.rows}
        for key, t in cat.tables.items():
            if t.schema != user and key not in granted:
                cat.facts.setdefault(key, TableFacts()).unseen_triggers = (
                    "writes %s.%s: whether the table has a trigger, and what it does, is unknown to this account (GRANT "
                    "READ ON SYS.DBA_TRIGGERS shows it)" % (t.schema, t.name))

    def _unseen_children(self, cat: Catalog, sin: str) -> None:
        """Without DBA_CONSTRAINTS, a table that refers to one read may exist unseen: to an account that is not the
        owner, any; to the owner, one of a schema that was granted REFERENCES."""
        r = self.run("SELECT USER FROM sys.dual")
        _need(r)
        user = r.rows[0][0]
        r = self.run("SELECT DISTINCT table_schema, table_name FROM sys.all_tab_privs WHERE table_schema IN %s AND privilege = "
                     "'REFERENCES'" % sin)
        _need(r)
        granted = {(o.lower(), t.lower()) for o, t in r.rows}
        for key, t in cat.tables.items():
            if t.schema != user or key in granted:
                cat.facts.setdefault(key, TableFacts()).unseen_children = (
                    "deletes from %s.%s: whether a foreign key makes that change a table which this account cannot see is "
                    "unknown (GRANT READ ON SYS.DBA_CONSTRAINTS shows it)" % (t.schema, t.name))

    def _plsql(self, block: str, binds: dict) -> None:
        cur = self.con.cursor()
        try:
            cur.execute(block, binds)
        finally:
            cur.close()

    def _txid(self, create: bool) -> str | None:
        import oracledb
        cur = self.con.cursor()
        try:
            v = cur.var(oracledb.DB_TYPE_VARCHAR, 200)
            cur.execute("BEGIN :t := SYS.DBMS_TRANSACTION.LOCAL_TRANSACTION_ID(%s); END;" % ("TRUE" if create else
                                                                                        "FALSE"), t=v)
            return v.getvalue()
        finally:
            cur.close()

    def effects_begin(self, timeout_s: int, write: bool = True) -> str:
        """COMMIT and ROLLBACK in PL/SQL are refused for the whole session (ALTER SESSION DISABLE COMMIT IN
        PROCEDURE: a routine that tries raises ORA-00034), then a transaction is made to exist and its local id read
        (DBMS_TRANSACTION.LOCAL_TRANSACTION_ID(TRUE))."""
        if self.con is None:
            self.open()
        if not getattr(self, "_commit_disabled", False) and not self.allow_commit_in_procedure:
            cur = self.con.cursor()
            try:
                cur.execute("ALTER SESSION DISABLE COMMIT IN PROCEDURE")
            finally:
                cur.close()
            self._commit_disabled = True
        self.con.autocommit = False
        self.con.call_timeout = timeout_s * 1000
        return self._txid(True) or ""

    def effects_txid(self) -> str | None:
        return self._txid(False)

    def effects_exec(self, sql: str, max_rows: int | None = None) -> Result:
        return self._execute(sql, max_rows)

    def effects_rollback(self) -> None:
        try:
            self.con.rollback()
            self.con.autocommit = True
            self.con.call_timeout = self.call_timeout_s * 1000
        except Exception as e:  # the connection broke (the server rolled back; a call that reached its time limit
            # does not end the session in thin mode, a lost connection does): reopened
            log.warning("rollback failed, reconnecting: %s", e)
            self.close()
            self.open()

    def sequence_values(self, cat: Catalog) -> dict:
        """'OWNER.NAME' -> {"last_number": ALL_SEQUENCES.LAST_NUMBER (the high-water mark written to disk, which a
        cached sequence passes in steps of its cache), "currval": the value this session last took from it, or None
        when this session never did (ORA-08002), or '?' when it could not be read}. Read by a PL/SQL block of the
        tool's own (SELECT ... CURRVAL for each sequence, which takes no value; nothing else)."""
        import oracledb
        if not cat.schemas:
            return {}
        block = ("DECLARE r CLOB; v NUMBER; BEGIN SYS.DBMS_LOB.CREATETEMPORARY(r, TRUE); "
                 "FOR s IN (SELECT sequence_owner o, sequence_name n, last_number l FROM sys.all_sequences "
                 "WHERE sequence_owner IN %s ORDER BY 1, 2) LOOP BEGIN "
                 "EXECUTE IMMEDIATE 'SELECT \"' || s.o || '\".\"' || s.n || '\".CURRVAL FROM sys.dual' INTO v; "
                 "SYS.DBMS_LOB.APPEND(r, s.o || '.' || s.n || '|' || TO_CHAR(s.l) || '|' || TO_CHAR(v) || CHR(10)); "
                 "EXCEPTION WHEN OTHERS THEN IF SQLCODE = -8002 THEN "
                 "SYS.DBMS_LOB.APPEND(r, s.o || '.' || s.n || '|' || TO_CHAR(s.l) || '|' || CHR(10)); "
                 "ELSE SYS.DBMS_LOB.APPEND(r, s.o || '.' || s.n || '|' || TO_CHAR(s.l) || '|?' || CHR(10)); END IF; END; "
                 "END LOOP; :r := r; END;" % self._in(cat.schemas))
        cur = self.con.cursor()
        try:
            out = cur.var(oracledb.DB_TYPE_CLOB)
            cur.execute(block, r=out)
            v = out.getvalue()
            text = v.read() if hasattr(v, "read") else (v or "")
        except Exception as e:  # reported by the caller as "could not be read"
            log.warning("the sequences could not be read: %s", _err(e))
            return {}
        finally:
            cur.close()
        res = {}
        for line in text.splitlines():
            if not line.strip():
                continue
            name, last, cur_v = (line.split("|") + ["", ""])[:3]
            res[name] = {"last_number": last, "currval": cur_v or None}
        return res

    def call_block(self, fn: Function, params: list, values: list, returns: str) -> tuple[str, dict]:
        """Call a routine from a PL/SQL block of the tool's own, inside the transaction in force (or an autocommit
        statement when none is): (the block as text, the outcome). The outcome is {"kind": "value", "outputs":
        {name: {"value", "type"} or {"columns", "rows"}}} (the function's result under the name "return"), or
        {"kind": "error" or "limit", ...}. IN values are written as literals; OUT and IN OUT values come back
        through bind variables; a BOOLEAN through a number; a REF CURSOR is fetched at once."""
        block, outs = plsql_block(self, fn, params, values, returns)
        cur = self.con.cursor()
        binds = {}
        # a cursor handed back is read as a table function's rows are: at most MAX_CALL_ROWS, the call's fetches held
        # to its time limit (the one in force on the session) by the wall clock
        limit_s = int((self.con.call_timeout or 0) / 1000)
        deadline = time.time() + limit_s if limit_s else None
        try:
            for b, _, t in outs:
                binds[b] = cur.var(_BIND_TYPES[t][0], _BIND_TYPES[t][1]) if _BIND_TYPES[t][1] else \
                    cur.var(_BIND_TYPES[t][0])
            cur.execute(block, binds)
            got: dict = {}
            for b, name, t in outs:
                v = binds[b].getvalue()
                if t == "cursor":
                    if v is None:
                        got[name] = {"columns": [], "rows": [], "note": "the cursor was not opened"}
                        continue
                    cols = [(d.name, type_name(d)) for d in v.description]
                    try:
                        rows, many, late = fetch_bounded(
                            v.fetchmany, lambda b: [[ora_canon(x, cols[j][1]) for j, x in enumerate(r_)] for r_ in b],
                            MAX_CALL_ROWS, deadline)
                    finally:
                        v.close()  # stops the work behind the cursor (a pipelined function) when the read stops
                    if late:
                        return block, {"kind": "limit", "limit": "time limit (%d s, all the fetches of the call)" %
                                       limit_s}
                    got[name] = {"columns": cols, "rows": rows}
                    if many:
                        got[name]["too_many"] = many
                    continue
                if hasattr(v, "read"):
                    v = v.read()
                if t == "boolean":
                    v = None if v is None else bool(int(v))
                got[name] = {"value": ora_canon(v, _BIND_TYPES[t][2]) if t != "boolean" else v,
                             "type": _BIND_TYPES[t][2]}
            return block, {"kind": "value", "outputs": got}
        except Exception as e:  # an engine error is a result of the call
            msg = _err(e)
            if any(k in msg for k in TIMEOUT):
                return block, {"kind": "limit", "limit": "time limit"}
            if any(k in msg for k in LOST):
                return block, {"kind": "limit", "limit": "connection lost: " + msg[:200]}
            return block, {"kind": "error", "error": msg}
        finally:
            try:
                cur.close()
            except Exception as e:  # a cursor of a broken connection
                log.debug("cursor close: %s", e)

    def call_block_rolled_back(self, fn: Function, params: list, values: list, returns: str,
                               timeout_s: int) -> tuple[str, dict]:
        """`call_block` inside a transaction that is rolled back right after (a function that changes no data,
        called from PL/SQL because SQL cannot hand back its result)."""
        if self.con is None:
            self.open()
        self.con.autocommit = False
        self.con.call_timeout = timeout_s * 1000
        try:
            return self.call_block(fn, params, values, returns)
        finally:
            try:
                self.con.rollback()
                self.con.autocommit = True
                self.con.call_timeout = self.call_timeout_s * 1000
            except Exception as e:  # the connection broke (a call that reached its time limit does not end the session
            # in thin mode: python-oracledb interrupts the call and keeps the session; a lost connection does): reopened
                log.warning("rollback failed, reconnecting: %s", e)
                self.close()
                self.open()

    def rows_call_sql(self, fn: Function, args: list, limit: int | None = None) -> str:
        """A table function read as rows: SELECT * FROM TABLE(...); with limit, FETCH FIRST limit ROWS ONLY, which
        stops a pipelined function once that many rows are made (it raises NO_DATA_NEEDED inside it)."""
        inner = self.call_sql(fn, args)
        m = re.match(r"(?s)^SELECT (.*) FROM dual$", inner)
        sql = "SELECT * FROM TABLE(%s)" % (m.group(1) if m else inner)
        return sql + (" FETCH FIRST %d ROWS ONLY" % limit if limit else "")


def _bind_kinds() -> dict:
    """Bind variable kind -> (python-oracledb type, size or 0, the type name its value is reported under)."""
    try:
        import oracledb
    except ImportError:  # the offline tests build blocks without the driver
        return {k: (None, 0, t) for k, t in (("number", "number"), ("double", "binary_double"),
                                             ("float", "binary_float"), ("text", "varchar2"), ("clob", "clob"),
                                             ("date", "timestamp(0)"), ("timestamp", "timestamp(6)"),
                                             ("timestamp_tz", "timestamp with time zone"),
                                             ("timestamp_ltz", "timestamp with time zone"), ("raw", "blob"),
                                             ("blob", "blob"), ("boolean", "boolean"), ("cursor", "cursor"))}
    return {"number": (decimal.Decimal, 0, "number"), "double": (oracledb.DB_TYPE_BINARY_DOUBLE, 0,
                                                                         "binary_double"),
            "float": (oracledb.DB_TYPE_BINARY_FLOAT, 0, "binary_float"),
            "text": (oracledb.DB_TYPE_VARCHAR, 32767, "varchar2"), "clob": (oracledb.DB_TYPE_CLOB, 0, "clob"),
            "date": (oracledb.DB_TYPE_DATE, 0, "timestamp(0)"), "timestamp": (oracledb.DB_TYPE_TIMESTAMP, 0,
                                                                               "timestamp(6)"),
            "timestamp_tz": (oracledb.DB_TYPE_TIMESTAMP_TZ, 0, "timestamp with time zone"),
            "timestamp_ltz": (oracledb.DB_TYPE_TIMESTAMP_LTZ, 0, "timestamp with time zone"),
            "raw": (oracledb.DB_TYPE_RAW, 32767, "blob"), "blob": (oracledb.DB_TYPE_BLOB, 0, "blob"),
            "boolean": (oracledb.DB_TYPE_NUMBER, 0, "boolean"), "cursor": (oracledb.DB_TYPE_CURSOR, 0, "cursor")}


_BIND_TYPES = _bind_kinds()
# a parameter's or result's type (as Oracle's catalog names it) -> (the local variable's declared type, bind kind)
PLSQL_LOCAL = {"NUMBER": ("NUMBER", "number"), "INTEGER": ("NUMBER", "number"), "FLOAT": ("NUMBER", "number"),
               "DECIMAL": ("NUMBER", "number"), "NUMERIC": ("NUMBER", "number"), "SMALLINT": ("NUMBER", "number"),
               "BINARY_INTEGER": ("NUMBER", "number"), "PLS_INTEGER": ("NUMBER", "number"),
               "NATURAL": ("NUMBER", "number"), "POSITIVE": ("NUMBER", "number"),
               "SIMPLE_INTEGER": ("NUMBER", "number"), "BINARY_DOUBLE": ("BINARY_DOUBLE", "double"),
               "BINARY_FLOAT": ("BINARY_FLOAT", "float"), "VARCHAR2": ("VARCHAR2(32767)", "text"),
               "VARCHAR": ("VARCHAR2(32767)", "text"), "STRING": ("VARCHAR2(32767)", "text"),
               "CHAR": ("VARCHAR2(32767)", "text"), "LONG": ("VARCHAR2(32767)", "text"),
               "NVARCHAR2": ("NVARCHAR2(16383)", "text"), "NCHAR": ("NVARCHAR2(16383)", "text"),
               "CLOB": ("CLOB", "clob"), "NCLOB": ("NCLOB", "clob"), "DATE": ("DATE", "date"),
               "TIMESTAMP": ("TIMESTAMP(9)", "timestamp"),
               "TIMESTAMP WITH TIME ZONE": ("TIMESTAMP(9) WITH TIME ZONE", "timestamp_tz"),
               "TIMESTAMP WITH LOCAL TIME ZONE": ("TIMESTAMP(9) WITH LOCAL TIME ZONE", "timestamp_ltz"),
               "RAW": ("RAW(32767)", "raw"), "BLOB": ("BLOB", "blob"), "BOOLEAN": ("BOOLEAN", "boolean"),
               "PL/SQL BOOLEAN": ("BOOLEAN", "boolean"), "REF CURSOR": ("SYS_REFCURSOR", "cursor")}


def plsql_type(type_name: str) -> tuple[str, str] | None:
    """(the declared type of a local variable, the bind kind) for a parameter or result type, or None for a type a
    PL/SQL block of the tool cannot hold and hand back (a record, a collection, an object)."""
    u = (type_name or "").upper().strip()
    if u.startswith("REF CURSOR"):
        return PLSQL_LOCAL["REF CURSOR"]
    return PLSQL_LOCAL.get(u.split("(")[0].strip())


NUMBER_MAX = decimal.Decimal("1e126")  # Oracle's NUMBER holds magnitudes below this
NUMBER_MIN = decimal.Decimal("1e-130")  # and none below this but zero


def number_range(value: Any, type_: str) -> str:
    """'' unless the value is a number that an Oracle number type (NUMBER, FLOAT, INTEGER, DECIMAL and the like; not
    BINARY_DOUBLE or BINARY_FLOAT) cannot hold: a magnitude of 1E126 or more, or one below 1E-130 other than zero. Such a
    value is no value of the parameter's or the column's domain: Oracle refuses it (ORA-01426, PLS-00569) or reads 0."""
    u = (type_ or "").upper().split("(")[0].strip()
    if u in ("BINARY_DOUBLE", "BINARY_FLOAT") or kind(type_ or "", "oracle") != "number":
        return ""
    d = _plain_number(value)
    if d is None and isinstance(value, int) and not isinstance(value, bool):
        d = decimal.Decimal(value)
    if d is None or d == 0:
        return ""
    if d.copy_abs() >= NUMBER_MAX:  # copy_abs: abs() would round to the context's 28 digits
        return "more than this side's number type holds (%s holds magnitudes below 1E126)" % u
    if d.copy_abs() < NUMBER_MIN:
        return "less than this side's number type holds (%s holds no magnitude below 1E-130 but zero)" % u
    return ""


def _plain_number(v: Any) -> decimal.Decimal | None:
    if not (isinstance(v, dict) and "dec" in v):
        return None
    try:
        d = decimal.Decimal(v["dec"])
    except decimal.InvalidOperation:
        return None
    return d if d.is_finite() else None


def exponent_literal(s: str) -> str:
    """A number of at most 38 significant digits whose power of ten is beyond 38 either way, written as Oracle reads it
    as the number it is: mantissa E exponent ('1E126', '-1E-131'); '' for any other number, written as its digits.
    Oracle misreads a literal of more than 130 decimals written in digits (0.000...1 with 131 decimals is read as
    -9E-129), and reads '1E-131' as 0 (below what its NUMBER holds) and '1E126' as an overflow (ORA-01426), as it reads
    such a number given by an application."""
    try:
        d = decimal.Decimal(s)
    except decimal.InvalidOperation:
        return ""
    if not d.is_finite() or d == 0 or not (d.adjusted() > 38 or d.adjusted() < -38):
        return ""
    t = d.normalize(decimal.Context(prec=1000)).as_tuple()
    if len(t.digits) > 38:
        return ""
    mant = "".join(str(x) for x in t.digits)
    mant = mant[0] + ("." + mant[1:] if len(mant) > 1 else "")
    return "%s%sE%d" % ("-" if t.sign else "", mant, d.adjusted())


def plsql_block(eng: Any, fn: Function, params: list, values: list, returns: str) -> tuple[str, list]:
    """The PL/SQL block that calls a routine (`OracleEngine.call_block`): (text, [(bind name, output name, bind
    kind)]). params: every parameter of the routine in order, each with its mode (IN, OUT, IN/OUT); values: one per
    parameter (that of an OUT parameter is not used). Arguments are given by name. An IN OUT or OUT parameter
    receives a local variable (an IN OUT one starts with the literal of its value), handed back after the call
    through a bind variable; a function's result goes to a local variable too ("return"). Raises ValueError for a
    type that cannot be held (`plsql_type`)."""
    name = eng.qname(fn.schema, fn.name)
    if fn.package:
        name = "%s.%s" % (eng.quote(fn.schema), eng.qname(fn.package, fn.name))
    decl, after, args, outs = [], [], [], []
    for i, (p, v) in enumerate(zip(params, values)):
        mode = (p.mode or "IN").upper()
        plain = re.fullmatch(r"[^\W\d][\w$#]*", p.name or "")  # a name that needs no quotes (größe too: as written)
        arg_name = (p.name.upper() if p.name.isascii() else p.name) if plain and p.name[0] != "_" else \
            eng.quote(p.name or "")
        if mode == "IN":
            if v is None:
                lit = "NULL"  # by name, a NULL names one overload; PL/SQL takes no CAST(NULL AS VARCHAR2(n))
            else:
                lit = eng.literal(v, p)
            args.append("%s => %s" % (arg_name, lit))
            continue
        pt = plsql_type(p.type)
        if pt is None:
            raise ValueError("parameter %s: %s cannot be held in a PL/SQL block of the tool" % (p.name, p.type))
        local = "v%d" % (i + 1)
        init = ""
        if mode in ("IN/OUT", "IN OUT", "INOUT") and pt[1] != "cursor":
            init = " := %s" % ("NULL" if v is None else eng.literal(v, p))
        decl.append("%s %s%s;" % (local, pt[0], init))
        args.append("%s => %s" % (arg_name, local))
        b = "o%d" % (i + 1)
        outs.append((b, (p.name or "$%d" % (i + 1)).lower(), pt[1]))
        after.append(_bind_back(b, local, pt[1]))
    call = "%s(%s)" % (name, ", ".join(args)) if args else name
    if returns:
        rt = plsql_type(returns)
        if rt is None:
            raise ValueError("the result: %s cannot be held in a PL/SQL block of the tool" % returns)
        decl.append("vr %s;" % rt[0])
        call = "vr := " + call
        outs.append(("r", "return", rt[1]))
        after.append(_bind_back("r", "vr", rt[1]))
    text = "DECLARE\n  %s\nBEGIN\n  %s;\n  %s\nEND;" % ("\n  ".join(decl) or "x NUMBER;", call,
                                                     "\n  ".join(after) or "NULL;")
    return text, outs


def _bind_back(bind: str, local: str, kind_: str) -> str:
    if kind_ == "boolean":
        return ":%s := CASE WHEN %s THEN 1 WHEN NOT %s THEN 0 END;" % (bind, local, local)
    return ":%s := %s;" % (bind, local)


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


# a type specification that declares methods, or takes them over from its supertype
_METHODS = re.compile(r"(?i)\b(?:member|static|constructor|under)\b")


def _need(r: Result) -> None:
    if not r.ok:
        raise RuntimeError("catalog query failed: %s" % r.error)
