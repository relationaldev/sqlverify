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
import re
import urllib.parse
import zoneinfo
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
    time_zone: str = "UTC"  # the session time zone set on connecting (`check_time_zone`)
    read_only_source: bool = False  # upgrade mode: a PostgreSQL source, whose reads at connecting are read only
    # upgrade mode without the door (--compare-effects and --source-is-a-copy): the PostgreSQL target too
    read_only_target: bool = False

    def describe(self) -> str:
        """The endpoint without its password, for reports."""
        sch = "?schema=" + ",".join(self.schemas) if self.schemas else ""
        return "%s://%s@%s:%d/%s%s" % (self.engine, self.user, self.host, self.port, self.database, sch)


OFFSET = re.compile(r"^[+-](\d\d):([0-5]\d)$")


def check_time_zone(zone: str) -> str:
    """The session time zone as given: UTC, an offset (+05:30, -05:00) or a region name (Europe/Paris), which must be
    one Python's zoneinfo knows (each engine must know it too: a zone an engine refuses stops the run). Raises
    ValueError."""
    z = (zone or "").strip()
    if z.upper() == "UTC":
        return "UTC"
    m = OFFSET.match(z)
    if m:
        if int(m.group(1)) > 14:
            raise ValueError("the time zone offset %s is out of range (-14:00 to +14:00)" % z)
        return z
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+)*", z):
        raise ValueError("--time-zone takes UTC, an offset such as +05:30, or a region name such as Europe/Paris; "
                         "not %r" % zone)
    try:
        zoneinfo.ZoneInfo(z)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError("unknown time zone %r (%s)" % (zone, e)) from e
    return z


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
