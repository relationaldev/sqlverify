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


_SECRET = re.compile(r"(?i)(?:password|passwd|pwd|secret)\s*=\s*[^\s&;$]")
_LOGIN = re.compile(r"[^\s:@]+:[^\s@]+@[^\s@]|[^\s@]+@[^\s@]+@[^\s@]|[^\s/@]+/[^\s/@]+@(?://|[\w.\-]+:\d)")


def holds_password(value: str) -> bool:
    """Whether a text that is no database URL's place holds what looks like a password: USER:PASSWORD@HOST in any URL,
    USER/PASSWORD@//HOST, password=..."""
    return bool(_LOGIN.search(value) or _SECRET.search(value) or _SECRET.search(urllib.parse.unquote(value)))


PASSWORD_ENVS = ("SQLVERIFY_SOURCE_PASSWORD", "SQLVERIFY_TARGET_PASSWORD")


def env_shown(name: str) -> str:
    """How a message names the environment variable that holds a password: by its name only when a variable of that
    name is set, or it is one of the two defaults; else the value given may be the password itself."""
    if name in PASSWORD_ENVS or name in os.environ:
        return "the environment variable %s" % name
    return "the environment variable that --source-password-env or --target-password-env names (no variable of the " \
           "name given is set)"


def parse(url: str, password_env: str) -> Endpoint:
    # no message shows the URL or a part of it that could hold a password
    form = "; the URL is written %s://USER@HOST:PORT/DATABASE, and the password is read from %s"
    password_from = env_shown(password_env)
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError:  # its text quotes the part it refuses
        raise ValueError("the URL cannot be read (its host or its port is not one)" +
                         form % ("postgresql", password_from)) from None
    if u.scheme not in SCHEMES:
        named = " %r" % u.scheme if u.scheme and url[len(u.scheme):].startswith("://") else ""
        raise ValueError("unknown engine%s; use one of %s%s" % (named, ", ".join(sorted(SCHEMES)),
                                                                form % ("postgresql", password_from)))
    engine = SCHEMES[u.scheme]
    q = urllib.parse.parse_qs(u.query)
    schemas = [s for part in q.get("schema", []) for s in part.split(",") if s]
    password = urllib.parse.unquote(u.password) if u.password else os.environ.get(password_env, "")
    if u.username and re.search(r"[@;,=\s]", u.username):  # USER@PASSWORD@HOST: the user is shown in the reports
        raise ValueError("the user in the URL holds an @, a blank or another sign that stands for itself only when it "
                         "is written %40, %20 and so on (a password is never written there)" +
                         form % (u.scheme, password_from))
    if not u.username:
        raise ValueError("the URL names no user" + form % (u.scheme, password_from))
    parts = [urllib.parse.unquote(x or "") for x in (u.username, u.hostname, u.path)] + schemas
    if any(_SECRET.search(x) for x in parts) or re.search("[:/]", parts[0]):  # they are shown in the reports
        raise ValueError("a password stands in the user, host, database or schema of the URL" +
                         form % (u.scheme, password_from))
    return Endpoint(engine=engine, host=u.hostname or "127.0.0.1", port=port or DEFAULT_PORTS[engine],
                    user=urllib.parse.unquote(u.username), password=password,
                    database=urllib.parse.unquote(u.path.lstrip("/")), schemas=schemas)
