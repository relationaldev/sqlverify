"""Kinds of parameters and columns, as the function check needs them: number, text, date (dates and timestamps),
boolean, or other."""
from __future__ import annotations

from .compare import type_family

_ORA_NUMBER = ("NUMBER", "INTEGER", "FLOAT", "BINARY_INTEGER", "PLS_INTEGER", "BINARY_DOUBLE", "BINARY_FLOAT",
               "NATURAL", "POSITIVE", "SMALLINT", "DECIMAL", "NUMERIC", "REAL", "DOUBLE PRECISION", "SIMPLE_INTEGER")
_ORA_TEXT = ("VARCHAR2", "VARCHAR", "CHAR", "NCHAR", "NVARCHAR2", "CLOB", "NCLOB", "LONG", "STRING")


def kind(type_name: str, engine: str = "") -> str:
    t = (type_name or "").strip()
    u = t.upper().split("(")[0].strip()
    if engine == "oracle":
        if u in _ORA_NUMBER:
            return "number"
        if u == "DATE" or u.startswith("TIMESTAMP"):
            return "date"
        if u in ("BOOLEAN", "PL/SQL BOOLEAN"):
            return "boolean"
        if u in _ORA_TEXT or u.startswith(_ORA_TEXT):
            return "text"
        return "other"
    f = type_family(t)
    if f in ("exact", "float"):
        return "number"
    if f in ("date", "timestamp", "timestamptz"):
        return "date"
    if f == "boolean":
        return "boolean"
    if f == "text":
        return "text"
    return "other"


def is_integer_type(type_name: str) -> bool:
    t = (type_name or "").lower().strip()
    return t in ("integer", "int", "int4", "int2", "int8", "bigint", "smallint", "tinyint", "pls_integer",
                 "binary_integer", "pg_catalog.int4", "pg_catalog.int8", "pg_catalog.int2")
