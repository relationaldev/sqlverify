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


class Engine:
    """One connection to one database of one engine."""

    engine = ""
    dialect = ""  # sqlglot's dialect name

    def __init__(self, endpoint: Any):
        self.ep = endpoint
        self.version = ""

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
