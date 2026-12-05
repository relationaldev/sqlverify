"""Where a database is: parsed from a URL such as

    postgresql://USER@HOST:PORT/DATABASE?schema=a,b
    oracle://USER@HOST:PORT/SERVICE?schema=OWNER
    mssql://USER@HOST:PORT/DATABASE?schema=dbo,sales
    db2://USER@HOST:PORT/DATABASE?schema=SCHEMA

The password is never part of the URL in normal use: it is read from an environment variable (by default
SQLVERIFY_SOURCE_PASSWORD or SQLVERIFY_TARGET_PASSWORD).
"""
from __future__ import annotations

import os
import urllib.parse
from dataclasses import dataclass, field

SCHEMES = {"postgresql": "postgres", "postgres": "postgres", "oracle": "oracle", "mssql": "mssql",
           "sqlserver": "mssql", "db2": "db2"}
DEFAULT_PORTS = {"postgres": 5432, "oracle": 1521, "mssql": 1433, "db2": 50000}


@dataclass
class Endpoint:
    engine: str
    host: str
    port: int
    user: str
    password: str = field(repr=False, default="")
    database: str = ""  # PostgreSQL, SQL Server and Db2: the database; Oracle: the service name
    schemas: list[str] = field(default_factory=list)

    def describe(self) -> str:
        """The endpoint without its password, for reports."""
        sch = "?schema=" + ",".join(self.schemas) if self.schemas else ""
        return "%s://%s@%s:%d/%s%s" % (self.engine, self.user, self.host, self.port, self.database, sch)


def parse(url: str, password_env: str) -> Endpoint:
    u = urllib.parse.urlsplit(url)
    if u.scheme not in SCHEMES:
        raise ValueError("unknown engine in %r; use one of %s" % (url, ", ".join(sorted(SCHEMES))))
    engine = SCHEMES[u.scheme]
    q = urllib.parse.parse_qs(u.query)
    schemas = [s for part in q.get("schema", []) for s in part.split(",") if s]
    password = urllib.parse.unquote(u.password) if u.password else os.environ.get(password_env, "")
    if not u.username:
        raise ValueError("the URL %r names no user" % url.split("@")[-1])
    return Endpoint(engine=engine, host=u.hostname or "127.0.0.1", port=u.port or DEFAULT_PORTS[engine],
                    user=urllib.parse.unquote(u.username), password=password,
                    database=urllib.parse.unquote(u.path.lstrip("/")), schemas=schemas)
