"""The engine interface every adapter implements, and the catalog records it returns."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("sqlverify")

# The rows of one call of a routine that returns rows (a table or pipelined function, a set-returning function, a
# cursor it hands back) that the tool holds at most: the server is asked for no more than MAX_CALL_ROWS + 1 rows where
# it allows it (FETCH FIRST), the rows are fetched in batches of FETCH_BATCH, and a call that returns more is "more
# than MAX_CALL_ROWS rows" (Result.too_many), its rows not kept. All the fetches of one call together are held to the
# call's time limit by the wall clock, checked between batches.
MAX_CALL_ROWS = 100_000
FETCH_BATCH = 2000


def fetch_bounded(fetch: Callable[[int], list], convert: Callable[[list], list], max_rows: int,
                  deadline: float | None) -> tuple[list, int, bool]:
    """Fetch rows in batches (fetch(n): at most n more rows, [] at the end), each converted (convert: the batch in
    canonical form): (rows, too_many, out_of_time). More than max_rows rows: ([], max_rows, False), no row kept and
    no further fetch. The wall clock past deadline (time.time()), checked between batches: (rows so far, 0, True)."""
    rows: list = []
    while True:
        batch = fetch(min(FETCH_BATCH, max_rows + 1 - len(rows)))
        if not batch:
            return rows, 0, False
        rows.extend(convert(batch))
        if len(rows) > max_rows:
            return [], max_rows, False
        if deadline is not None and time.time() > deadline:
            return rows, 0, True


def more_rows_text(n: int) -> str:
    """How a side that returned more rows than the tool reads is shown: 'more than 100000 rows'."""
    return "more than %d rows" % n


@dataclass
class Result:
    columns: list = field(default_factory=list)  # [(name, type as this tool names it)]
    rows: list = field(default_factory=list)  # canonical values
    error: str = ""
    limit: str = ""  # a time limit or a lost connection: never a result of the object
    too_many: int = 0  # read with a bound (`run_rows_rolled_back`): more than this many rows came; rows left empty

    @property
    def ok(self) -> bool:
        return not self.error


@dataclass
class Column:
    name: str
    type: str
    computed: bool = False


@dataclass
class Table:
    schema: str
    name: str
    columns: list[Column] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, str]:
        return (self.schema.lower(), self.name.lower())


@dataclass
class View:
    schema: str
    name: str
    text: str = ""
    kind: str = "view"
    valid: bool = True
    status: str = ""
    options: str = ""  # PostgreSQL: security_invoker, security_barrier .. (`fingerprint.sign`)

    @property
    def key(self) -> tuple[str, str]:
        return (self.schema.lower(), self.name.lower())


@dataclass
class Param:
    name: str
    type: str  # as the catalog names it (shown in reports)
    mode: str = "IN"
    cast_type: str = ""  # PostgreSQL: the type a literal is cast to (keeps the full value of a bpchar argument)
    has_default: bool = False  # the parameter has a default value (Oracle DEFAULT, PostgreSQL pronargdefaults)


@dataclass
class Function:
    schema: str
    name: str
    params: list[Param]
    returns: str
    source: str = ""
    language: str = ""
    valid: bool = True
    returns_set: bool = False
    overload: str = ""  # an engine-specific id of the overload (Oracle overload number, PostgreSQL oid)
    kind: str = "function"
    package: str = ""  # Oracle: the package that declares the routine ('' for a standalone function)
    config: list = field(default_factory=list)  # PostgreSQL: the routine's own settings (SET clause, proconfig)
    header: str = ""  # PostgreSQL: volatility, STRICT, SECURITY DEFINER, PARALLEL, LEAKPROOF, the parameters' defaults

    @property
    def key(self) -> tuple[str, str]:
        return (self.schema.lower(), self.name.lower())

    @property
    def qualified(self) -> str:
        """schema.name, or schema.package.name for a routine of a package, as the catalog writes them."""
        return ".".join(x for x in (self.schema, self.package, self.name) if x)


@dataclass
class Package:
    """An Oracle package: its specification and body texts, their states, and its public routines (from the
    catalog: ALL_PROCEDURES and ALL_ARGUMENTS), each a Function with `package` set and kind function or procedure."""
    schema: str
    name: str
    spec: str = ""
    body: str = ""
    spec_status: str = "VALID"
    body_status: str = ""  # '' when the package has no body
    routines: list = field(default_factory=list)  # [Function], in the order of the specification
    pipelined: set = field(default_factory=set)  # subprogram ids of pipelined table functions

    @property
    def key(self) -> tuple[str, str]:
        return (self.schema.lower(), self.name.lower())


@dataclass
class Trigger:
    """A trigger on a table (phase 3: what a write to the table also runs). `text` is what the trigger runs: on
    Oracle its own text (ALL_SOURCE, type TRIGGER), on PostgreSQL the text of its trigger function (`function`)."""
    schema: str
    name: str
    table: tuple  # (schema, name) lower case of the table it is on
    timing: str = ""  # BEFORE, AFTER, INSTEAD OF (as the catalog gives it)
    events: str = ""  # INSERT, UPDATE, DELETE, TRUNCATE (as the catalog gives them, joined by ' OR ')
    level: str = ""  # ROW or STATEMENT
    enabled: bool = True
    text: str = ""
    function: str = ""  # PostgreSQL: the trigger function's name (lower case)
    columns: list = field(default_factory=list)  # the columns of UPDATE OF (empty: any update)
    when: str = ""  # its WHEN condition, as the catalog gives it ('' without one)
    transition: str = ""  # PostgreSQL: its transition tables (REFERENCING OLD TABLE / NEW TABLE), '' without
    parent: tuple = ()  # PostgreSQL: the partitioned table whose trigger the server copied for this partition


@dataclass
class TableFacts:
    """What phase 3 reads of a table besides its columns: its primary key, the foreign keys that point at it with an
    action (a write to it changes rows of the referring table), and the columns whose value a default, an identity or a
    generation gives (with that expression, lower case)."""
    primary_key: list = field(default_factory=list)  # column names, in key order
    referred_by: list = field(default_factory=list)  # [(referring table key, delete rule, update rule)]
    unseen_triggers: str = ""  # why a trigger of this table may exist without being seen
    unseen_parts: str = ""  # why a table partitioned by reference to this one may exist without being seen (Oracle)
    unseen_children: str = ""  # why a table that a foreign key makes refer to this one may exist without being seen
    server_writes: str = ""  # why a write to it runs code on a table that the server writes by itself, or may (Oracle)
    defaults: dict = field(default_factory=dict)  # column name (lower) -> default expression (lower case)
    identity: set = field(default_factory=set)  # column names (lower) of identity (or serial) columns
    generated: set = field(default_factory=set)  # column names (lower) of virtual or generated columns (not written)
    not_null: set = field(default_factory=set)  # column names (lower) declared NOT NULL (the values tried for triggers)
    unique_keys: list = field(default_factory=list)  # [[column names, in key order]] of its unique constraints


@dataclass
class Hidden:
    """PostgreSQL: a place of the database that runs code no text calls by its name (`PostgresEngine._hidden`): a
    domain's CHECK, a user-defined cast, an operator, an operator class, a range type's function, a parameter's default,
    a row policy, a view of a schema not read, and, of a table that is written, a default, a CHECK, an index, a rule.
    text: its expression and the calls of its functions; a text reaches it when it names one of `names`, uses the operator
    `symbol`, or is that of one of `routines`; always: any text may reach it. table: of a table's own places, the tables
    whose reading (when = "read") or writing (when = "write") runs it."""
    what: str
    text: str
    names: set = field(default_factory=set)
    symbol: str = ""
    routines: set = field(default_factory=set)  # {(schema, name)}, lower case
    always: bool = False
    tables: set = field(default_factory=set)  # {(schema, name)}, lower case
    when: str = ""
    # of a view of a schema not read: (schema, name). `names` holds schema.name; the name alone reaches it only where the
    # schema is on a search path (`pg_builtins._runs`)
    view: tuple = ()
    body: bool = False  # `text` is a routine's whole text (a trigger's), not an expression of the catalog
    not_read: str = ""  # why the text says nothing of what it runs
    # of an operator of an extension that no path leads to (`PostgresEngine._paths_set`): only a text that names its schema uses it
    schema: str = ""


@dataclass
class Catalog:
    schemas: list[str]
    tables: dict = field(default_factory=dict)  # key -> Table
    views: dict = field(default_factory=dict)  # key -> View
    functions: list = field(default_factory=list)  # [Function] (overloads are separate entries)
    units: dict = field(default_factory=dict)  # lower-case name -> source text of every function, procedure, package
    view_deps: dict = field(default_factory=dict)  # view key -> set of keys it reads directly (tables, views)
    func_deps: dict = field(default_factory=dict)  # (schema, name) of a function -> set of keys it reads
    sources: list = field(default_factory=list)  # [(name, unit type, text)]: functions, procedures, packages, triggers
    packages: dict = field(default_factory=dict)  # Oracle: (schema, name) lower case -> Package
    unsure: dict = field(default_factory=dict)  # Oracle: a name, lower case, that two objects have -> the reason
    synonyms: dict = field(default_factory=dict)  # Oracle: private synonym name lower -> (owner, object name); the
    # owner is '@' + the link for a synonym over a database link
    supplied: Any = None  # Oracle: builtins.Supplied, what the catalog says of code outside the application
    policies_unseen: str = ""  # Oracle: the query for a user who can see the policies that this account cannot
    policies: list = field(default_factory=list)  # Oracle: the tables with a row policy or a handler of an audit policy, named
    unread: Any = None  # Oracle: builtins.Unread, what the code depends on and the account cannot read
    # PostgreSQL (`PostgresEngine._outside`, `pg_builtins`): the routines outside the schemas read, by name -> [(schema,
    # extension)], None when they are not known; (schema, name) of those declared to change nothing
    outside_routines: dict | None = None
    schemas_by_case: set = field(default_factory=set)  # PostgreSQL: names, lower case, that two schemas have, one of them read
    role_schemas: set = field(default_factory=set)  # PostgreSQL: the schemas that have the name of a role
    session_path: list = field(default_factory=list)  # PostgreSQL: the schemas of the session's search_path, as the server says
    # PostgreSQL: the schemas, lower case, that a search_path in force while a text runs may name (`PostgresEngine._paths_set`); None: any
    path_schemas: set | None = None
    # PostgreSQL: names of tables and views, lower case, that two hold but for upper and lower case -> the one read, '' if both are
    by_case: dict = field(default_factory=dict)
    # (schema, name) of such a routine -> how x.name can call it: "row" (x may be a row), "value", "" (not at all)
    outside_fields: dict = field(default_factory=dict)
    steady_routines: set = field(default_factory=set)
    # PostgreSQL: (schema, name) of the routines of an extension with an overload in SQL or PL/pgSQL -> the texts of these; those
    # declared VOLATILE, which only other code of an extension may call; those harmless by their texts (`pg_builtins.harmless_code`)
    extension_code: dict = field(default_factory=dict)
    extension_volatile: set = field(default_factory=set)
    harmless_code: set = field(default_factory=set)
    foreign_tables: dict = field(default_factory=dict)
    hidden: list = field(default_factory=list)  # PostgreSQL: [Hidden], what runs code without a call by its name
    above: dict = field(default_factory=dict)  # PostgreSQL: a partition or a table that inherits -> the tables above it
    runs_when_read: Any = None  # what runs code that must not run: views and `hidden` places, once found
    whole: Any = None  # the catalog this one is a part of (the target's schemas without those named after packages)
    # phase 3 (read by `Engine.effects_catalog`, only when routines are compared by their effects)
    triggers: list = field(default_factory=list)  # [Trigger]
    facts: dict = field(default_factory=dict)  # table key -> TableFacts
    sequences: list = field(default_factory=list)  # [(schema, name)] of the schemas read
    other_triggers: list = field(default_factory=list)  # DDL and system triggers: [{"name", "what"}] (not compared)
    # PostgreSQL: an automatically updatable view (no INSTEAD OF trigger, no rule) -> the one relation it reads, where
    # a write through the view lands (a table, or another such view)
    updatable_views: dict = field(default_factory=dict)
    effects_read: bool = False  # whether effects_catalog has filled the three above


class TransactionEscaped(Exception):
    """A routine called inside a transaction the tool opened ended or left that transaction (a COMMIT or a ROLLBACK
    the reading of its text did not find): the run stops at once (exit code 2)."""


class Engine:
    """One connection to one database of one engine."""

    engine = ""
    dialect = ""  # sqlglot's dialect name
    # None when SQL on this server can pass and return BOOLEAN values; else why not (Oracle before 23ai)
    boolean_note: str | None = None

    def __init__(self, endpoint: Any):
        self.ep = endpoint
        self.version = ""
        # the session's time zone as the server reports it, set by the adapters that have one
        self.session: dict = {"session_time_zone": None, "note": "this engine has no session time zone"}

    # ---- life cycle
    def open(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def make_read_only(self) -> str:
        """Ask the engine to refuse writes in this session where it can; returns what was done."""
        return "no session-level read-only setting on this engine (every call is rolled back)"

    def runs_unread(self, sql: str) -> str:
        """Why a statement of the tool's own on the user's tables must not run ('' when it may): what it names runs code
        that must not run (PostgreSQL)."""
        return ""

    # one row that names the database this session is in, the same from every address that leads to it ('' : not known)
    identity_sql = ""

    def same_database(self, other: "Engine") -> bool:
        """Whether the session of `other` is in the same database as this one, whatever the two URLs say."""
        if self.engine != other.engine or not self.identity_sql:
            return False
        a, b = self.run(self.identity_sql), other.run(self.identity_sql)
        return a.ok and b.ok and bool(a.rows) and a.rows == b.rows

    # ---- running
    def run(self, sql: str) -> Result:
        """One statement in autocommit; the whole result fetched."""
        raise NotImplementedError

    def op(self, symbol: str) -> str:
        """An operator of the engine's own in a text that runs where the application's names are found too."""
        return symbol

    def fn(self, name: str) -> str:
        """The same for a function."""
        return name

    def read(self, sql: str) -> Result:
        """One read of a view, or of rows by a condition that holds literals of the application's types."""
        return self.run(sql)

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        """One statement inside a transaction that is rolled back right after the fetch."""
        raise NotImplementedError

    def run_rows_rolled_back(self, sql: str, timeout_s: int, max_rows: int = MAX_CALL_ROWS) -> Result:
        """The rows a routine returns, as `run_rolled_back` reads them, but fetched in batches, never more than
        max_rows of them held (more: Result.too_many = max_rows, no row kept), and all the fetches together held to
        timeout_s by the wall clock (over it: a time limit). Only the engines that compare routines by their rows
        (`supports_effects`) implement it."""
        raise NotImplementedError

    def stream(self, sql: str, batch: int = 5000) -> Iterator[list]:
        """Rows of a statement in canonical form, without holding them all."""
        raise NotImplementedError

    def raw_stream(self, sql: str, batch: int = 5000) -> Iterator[list]:
        """Rows as the driver returns them (for copying)."""
        raise NotImplementedError

    # ---- names
    def default_schemas(self) -> list[str]:
        raise NotImplementedError

    def schema_names(self) -> list[str]:
        """Every schema of the database that is not the engine's own (to find a schema per package); [] where the
        adapter does not list them."""
        return []

    def reset_package_state(self) -> None:
        """Start the next call from the packages' initial state (Oracle); nothing on other engines."""
        return None

    def quote(self, name: str) -> str:
        return '"%s"' % name.replace('"', '""')

    def qname(self, schema: str, name: str) -> str:
        return "%s.%s" % (self.quote(schema), self.quote(name))

    def string_literal(self, s: str) -> str:
        return "'" + s.replace("'", "''") + "'"

    # ---- catalog
    def catalog(self, schemas: list[str]) -> Catalog:
        raise NotImplementedError

    # ---- reading a view
    def select_all(self, schema: str, name: str) -> str:
        return "SELECT * FROM %s" % self.qname(schema, name)

    def select_columns(self, schema: str, name: str, cols: list[Column], as_text: set | None = None) -> str:
        """Every given column; those named in as_text are read through their text form where the engine needs
        that (SQL Server hierarchyid, geography, geometry)."""
        return "SELECT %s FROM %s" % (", ".join(self.read_expr(c, c.name in (as_text or set())) for c in cols),
                                      self.qname(schema, name))

    def read_expr(self, col: Column, as_text: bool = False) -> str:
        return self.quote(col.name)

    def plan_variants(self) -> list[tuple[str, list[str], str, list[str]]]:
        """Ways to run the same statement with another plan, without writing anything: (label, session statements
        before, text appended to the statement, session statements after)."""
        return []

    # ---- calling a function
    def call_sql(self, fn: Function, args: list) -> str:
        raise NotImplementedError

    def literal(self, value: Any, param: Param) -> str:
        raise NotImplementedError

    def fits(self, value: Any, param: Param) -> str:
        """'' when the value can be given to the parameter as it is; else what kind of value cannot be ('a
        fraction', 'outside the range of bigint', ...). A value that does not fit is never passed: the call is not
        made, and the report says so apart from the calls made."""
        return ""

    # ---- phase 3: calls compared by their effects (Oracle and PostgreSQL adapters only)
    supports_effects = False  # the adapter implements the methods below

    def effects_catalog(self, cat: Catalog) -> None:
        """Fill cat.triggers, cat.facts and cat.sequences (read once, when effects are compared)."""
        raise NotImplementedError

    def effects_begin(self, timeout_s: int, write: bool = True) -> str:
        """Open a transaction for one call and return its identifier (the transaction is made to exist: Oracle's
        local transaction id, PostgreSQL's transaction id). write: False when the door is closed (a call that
        changes no data): the transaction stays as the session makes it."""
        raise NotImplementedError

    def effects_txid(self) -> str | None:
        """The identifier of the transaction in force now (None when none is)."""
        raise NotImplementedError

    def effects_exec(self, sql: str) -> Result:
        """One statement inside the open transaction. A statement that fails leaves the transaction open and
        undoes only its own work (Oracle: statement-level rollback; PostgreSQL: a savepoint taken before it)."""
        raise NotImplementedError

    def effects_rollback(self) -> None:
        """Roll the transaction back and return to autocommit."""
        raise NotImplementedError

    def sequence_values(self, cat: Catalog) -> dict:
        """'schema.name' -> what this side can tell of the sequence now (see the adapters), for the report of the
        sequences that moved (a rollback does not move a sequence back)."""
        return {}
