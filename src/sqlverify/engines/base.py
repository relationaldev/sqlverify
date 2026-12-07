"""The engine interface every adapter implements, and the catalog records it returns."""
from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("sqlverify")


@dataclass
class Result:
    columns: list = field(default_factory=list)  # [(name, type as this tool names it)]
    rows: list = field(default_factory=list)  # canonical values
    error: str = ""
    limit: str = ""  # a time limit or a lost connection: never a result of the object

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
    synonyms: dict = field(default_factory=dict)  # Oracle: private synonym name lower -> (owner, object name); the
    # owner is '@' + the link for a synonym over a database link
    supplied: Any = None  # Oracle: builtins.Supplied, what the catalog says of code outside the application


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

    # ---- running
    def run(self, sql: str) -> Result:
        """One statement in autocommit; the whole result fetched."""
        raise NotImplementedError

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        """One statement inside a transaction that is rolled back right after the fetch."""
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
