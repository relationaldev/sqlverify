"""Running something that writes, inside a transaction that is rolled back, and capturing the rows it changed.

This is the one place where the tool lets a statement or a routine change data, and only with the two options of
the door (`--compare-effects`). It serves the routines compared by their effects
(`effects`) and is meant to serve any other statement run the same way (the statements run against a table to
compare its triggers): `Capturer.run` takes any action, `Capturer.run_statement` one SQL statement.

One run, on one side (`Capturer.run`):
  1. a transaction is opened and its identifier read (`Engine.effects_begin`; on Oracle COMMIT and ROLLBACK inside
     PL/SQL are refused for the session first: ORA-00034);
  2. the candidate tables are read whole, inside that transaction (the first time only: every run is rolled back,
     so a table holds the same rows before every run; the rows read are kept, `before`);
  3. the action runs (a call, a statement): its own failure undoes only its own work and is a result, not a fault;
  4. THE GUARD: on a PostgreSQL source (upgrade mode) a call the server refused with SQLSTATE 2D000 (a COMMIT or a
     ROLLBACK inside a procedure, which PostgreSQL refuses in a transaction block the client opened) raises
     TransactionEscaped at once, as an escape would; then, on every engine, the identifier of the transaction in
     force is read again (`Engine.effects_txid`); when it is not the one opened in step 1 (a COMMIT or a ROLLBACK ended it, or a new one began), TransactionEscaped is raised at once,
     naming what ran and on which side: the run stops (exit code 2) and the damage is that one run;
  5. the candidate tables are read again, inside the transaction, and compared with step 2 (`diff`);
  6. the transaction is rolled back, whatever happened.

Changed rows (`diff`): a table with a primary key is compared by its key: a key only after is an inserted row, only
before a deleted row, in both with other values an updated row (its row before and after). A table without a primary
key is compared as a multiset of whole rows: a row only after is inserted, only before deleted (an update shows as one
deleted and one inserted row). Values are compared in their canonical form, exactly.

A table is read only when it holds at most `max_rows` rows (`Capturer.count`, read once): the caller leaves out
whatever would write a larger one. Reading is the cost: every run reads every candidate table once after the action.
"""
from __future__ import annotations

import collections
import json
import time
from dataclasses import dataclass, field
from typing import Callable

from .compare import row_key
from .engines.base import Engine, Result, TransactionEscaped

# psycopg's name of SQLSTATE 2D000 (invalid_transaction_termination): a COMMIT or ROLLBACK refused inside a procedure
TRANSACTION_ENDED = "InvalidTransactionTermination"

DEFAULT_MAX_ROWS = 100_000  # rows of a table that is read before and after each run (`--effects-max-rows`)


@dataclass
class TableSpec:
    """A table whose rows a run may change: its key in the catalog, its qualified name and its primary key."""
    key: tuple  # (schema, name) lower case
    schema: str
    name: str
    primary_key: list = field(default_factory=list)  # column names, in key order


@dataclass
class TableChanges:
    columns: list  # [(name, type)] as the read returned them
    inserted: list = field(default_factory=list)  # rows
    deleted: list = field(default_factory=list)  # rows
    updated: list = field(default_factory=list)  # [(row before, row after)]
    by_key: bool = False  # compared by the primary key (else as a multiset of whole rows)

    @property
    def empty(self) -> bool:
        return not (self.inserted or self.deleted or self.updated)

    def counts(self) -> dict:
        return {"inserted": len(self.inserted), "updated": len(self.updated), "deleted": len(self.deleted)}


@dataclass
class Captured:
    """One run: the statement as sent, its outcome ({"kind": "value", ...}, or "error" or "limit"), and the rows
    it changed per table key (only tables with a change)."""
    statement: str
    outcome: dict
    changes: dict = field(default_factory=dict)
    txid: str = ""
    seconds: float = 0.0
    # of the tables changed: {(a partition whose rows changed, whether it holds as many as before)} (`Capturer.above`)
    partitions: set = field(default_factory=set)


def _norm_rows(rows: list) -> list:
    return [list(r) for r in rows]


def diff(columns: list, before: list, after: list, primary_key: list) -> TableChanges:
    """The rows changed between two reads of one table (see the module text)."""
    names = [c[0].lower() for c in columns]
    pk = [names.index(c.lower()) for c in primary_key if c.lower() in names]
    out = TableChanges(columns=list(columns))
    if pk and len(pk) == len(primary_key):
        kb = {row_key([r[i] for i in pk]): r for r in before}
        ka = {row_key([r[i] for i in pk]): r for r in after}
        if len(kb) == len(before) and len(ka) == len(after):  # keys unique on both reads
            out.by_key = True
            for k in sorted(ka):
                if k not in kb:
                    out.inserted.append(ka[k])
                elif row_key(ka[k]) != row_key(kb[k]):
                    out.updated.append((kb[k], ka[k]))
            out.deleted = [kb[k] for k in sorted(kb) if k not in ka]
            return out
    cb = collections.Counter(row_key(r) for r in before)
    ca = collections.Counter(row_key(r) for r in after)
    out.inserted = [json.loads(k) for k, n in sorted((ca - cb).items()) for _ in range(n)]
    out.deleted = [json.loads(k) for k, n in sorted((cb - ca).items()) for _ in range(n)]
    return out


class Capturer:
    """Runs actions on one side, each in its own rolled-back transaction, guarded, with the rows they changed."""

    def __init__(self, eng: Engine, side: str, timeout_s: int, max_rows: int = DEFAULT_MAX_ROWS, write: bool = True):
        self.eng, self.side, self.timeout_s, self.max_rows = eng, side, timeout_s, max_rows
        self.write = write  # False when the door is closed: calls that change no data, no table read
        self.before: dict[tuple, Result] = {}
        self.sizes: dict[tuple, int | None] = {}
        self.runs = 0
        self.above: dict[tuple, set] = {}  # PostgreSQL: a partition, or a table that inherits -> the tables above it
        self._parts: dict[tuple, dict] = {}  # a table with partitions -> what each held before

    def _by_partition(self, spec: TableSpec) -> dict:
        """{partition: (its rows, a sum of their hashes)} of a table with partitions, inside the transaction of a run."""
        q, eq = "sqlverify_row", self.eng.op("=")
        r = self.eng.effects_exec(
            "SELECT n.nspname, c.relname, pg_catalog.count(*), pg_catalog.sum(pg_catalog.hashtextextended(pg_catalog.textin(pg_catalog.record_out(%s.*)), bigint '0')) FROM "
            "%s %s JOIN pg_catalog.pg_class c ON c.oid %s %s.tableoid JOIN pg_catalog.pg_namespace n ON n.oid %s c.relnamespace "
            "GROUP BY c.oid, n.nspname, c.relname" % (q, self.eng.qname(spec.schema, spec.name), q, eq, q, eq))
        return {(x[0].lower(), x[1].lower()): x[2:] for x in r.rows} if r.ok else {}

    def count(self, spec: TableSpec) -> int | None:
        """The table's row count (read once, outside any transaction of a run); None when it cannot be read."""
        if spec.key not in self.sizes:
            r = self.eng.run("SELECT COUNT(*) FROM %s" % self.eng.qname(spec.schema, spec.name))
            v = r.rows[0][0] if r.ok and r.rows else None
            self.sizes[spec.key] = None if v is None else int(v["dec"]) if isinstance(v, dict) else int(v)
        return self.sizes[spec.key]

    def _read(self, spec: TableSpec) -> Result:
        """The table's rows, never more than max_rows of them held: the server is asked for max_rows + 1 rows at
        most (FETCH FIRST), and a table that holds more (a call made it grow) is Result.too_many."""
        return self.eng.effects_exec("SELECT * FROM %s FETCH FIRST %d ROWS ONLY" % (
            self.eng.qname(spec.schema, spec.name), self.max_rows + 1), self.max_rows)

    def run(self, label: str, action: Callable[[], tuple[str, dict]], tables: list[TableSpec]) -> Captured:
        """One guarded run (see the module text). label names what runs, for the message of the guard."""
        t0 = time.time()
        self.runs += 1
        if tables and not self.write:
            raise ValueError("tables are read only for runs that may write (the door open)")
        txid = self.eng.effects_begin(self.timeout_s, self.write)
        try:
            for spec in tables:
                if spec.key not in self.before:
                    r = self._read(spec)
                    if not r.ok:
                        raise RuntimeError("the table %s.%s could not be read on the %s: %s" % (
                            spec.schema, spec.name, self.side, r.error[:200]))
                    if r.too_many:  # grown past --effects-max-rows since it was counted: not read, not called
                        return Captured("", {"kind": "limit", "limit": "the table %s.%s holds more than %d rows "
                                             "(--effects-max-rows): not read, the call not made" % (
                                                 spec.schema, spec.name, r.too_many)}, {}, txid, 0.0)
                    self.before[spec.key] = r
                    if any(spec.key in up for up in self.above.values()):
                        self._parts[spec.key] = self._by_partition(spec)
            statement, outcome = action()
            if outcome.get("kind") == "limit" and str(outcome.get("limit", "")).startswith("connection lost"):
                # the session ended: the server rolled its transaction back; nothing to read
                return Captured(statement, outcome, {}, txid, round(time.time() - t0, 3))
            if getattr(self.eng, "read_only", False) and outcome.get("kind") == "error" and \
                    TRANSACTION_ENDED in str(outcome.get("error", "")):
                # a PostgreSQL source (upgrade mode): the routine tried to commit or roll back inside the transaction
                # the tool opened, and the server refused it (SQLSTATE 2D000): the run stops as for an escape
                raise TransactionEscaped(
                    "%s on the %s tried to end the transaction the tool opened (a COMMIT or a ROLLBACK, which "
                    "PostgreSQL refuses inside a transaction block: %s): its text was read as not doing so; the run "
                    "stops here" % (label, self.side, str(outcome.get("error", ""))[:160]))
            now = self.eng.effects_txid()
            if now != txid:
                raise TransactionEscaped(
                    "%s on the %s ended or left the transaction the tool opened (transaction %s before the call, %s "
                    "after it): it committed or rolled back although its text was read as not doing so; the run "
                    "stops here" % (label, self.side, txid, now or "none"))
            changes: dict = {}
            moved: set = set()
            for spec in tables:
                r = self._read(spec)
                if not r.ok:
                    raise RuntimeError("the table %s.%s could not be read again on the %s: %s" % (
                        spec.schema, spec.name, self.side, r.error[:200]))
                if r.too_many:  # the call made the table grow past what is read: its changed rows cannot be told
                    return Captured(statement, {"kind": "limit", "limit": "the table %s.%s holds more than %d rows "
                                                "after the call (--effects-max-rows): its changed rows were not read"
                                                % (spec.schema, spec.name, r.too_many)}, {}, txid,
                                    round(time.time() - t0, 3))
                b = self.before[spec.key]
                ch = diff(r.columns, _norm_rows(b.rows), _norm_rows(r.rows), spec.primary_key)
                if not ch.empty:
                    changes[spec.key] = ch
                    if spec.key in self._parts:
                        was, now_ = self._parts[spec.key], self._by_partition(spec)
                        for k in {k for k in {*was, *now_} if was.get(k) != now_.get(k)}:
                            as_many = k in was and k in now_ and was[k][0] == now_[k][0]
                            moved |= {(x, as_many) for x in {k} | self.above.get(k, set())}
            return Captured(statement, outcome, changes, txid, round(time.time() - t0, 3), moved)
        finally:
            self.eng.effects_rollback()

    def run_statement(self, label: str, sql: str, tables: list[TableSpec]) -> Captured:
        """One SQL statement run the same way (a seam for statements that are not routine calls: an INSERT, UPDATE
        or DELETE that fires triggers). Its outcome is {"kind": "value", "outputs": {"rows": ...}} or an error."""
        def action() -> tuple[str, dict]:
            r = self.eng.effects_exec(sql)
            if r.limit:
                return sql, {"kind": "limit", "limit": r.limit}
            if r.error:
                return sql, {"kind": "error", "error": r.error}
            return sql, {"kind": "value", "outputs": {"rows": {"columns": r.columns, "rows": r.rows}}
                         if r.columns else {}}
        return self.run(label, action, tables)


__all__ = ["Capturer", "Captured", "TableChanges", "TableSpec", "diff", "DEFAULT_MAX_ROWS", "TransactionEscaped"]
