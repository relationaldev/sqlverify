"""Engine adapters. `connect(endpoint)` returns an opened adapter for the endpoint's engine."""
from __future__ import annotations

from ..endpoint import Endpoint
from .base import Catalog, Column, Engine, Function, Param, Result, Table, View

DRIVERS = {"postgres": "psycopg", "oracle": "oracledb", "mssql": "pymssql", "db2": "ibm_db"}


def connect(ep: Endpoint) -> Engine:
    try:
        if ep.engine == "postgres":
            from .postgres import PostgresEngine as cls
        elif ep.engine == "oracle":
            from .oracle import OracleEngine as cls  # type: ignore[assignment]
        elif ep.engine == "mssql":
            from .mssql import MSSQLEngine as cls  # type: ignore[assignment]
        elif ep.engine == "db2":
            from .db2 import Db2Engine as cls  # type: ignore[assignment]
        else:
            raise ValueError("unknown engine %s" % ep.engine)
        eng = cls(ep)
        eng.open()
    except ImportError as e:
        raise ConnectionError("the %s adapter needs the driver %s: pip install 'sqlverify[%s]' (%s)" % (
            ep.engine, DRIVERS.get(ep.engine, "?"), ep.engine, e)) from e
    return eng


__all__ = ["Catalog", "Column", "Engine", "Function", "Param", "Result", "Table", "View", "connect"]
