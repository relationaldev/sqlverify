#!/usr/bin/env python3
"""Reproduce a finding of sqlverify on ADempiere, an open-source ERP application whose project has kept its database
schema for both Oracle and PostgreSQL by hand for about twenty years.

One command, on a machine with Docker:

1. downloads, from ADempiere's own public repository at a pinned commit, the two seed dumps (Oracle `exp` format and
   PostgreSQL plain SQL) and the application's own scripts of functions, procedures and views for both engines, into
   the working folder you name (nothing of ADempiere is part of this package: it is GPL-2.0 and downloaded at run time;
   every file is checked against the Git object id the repository gives for it);
2. starts Oracle Database Free and PostgreSQL 17 in two local containers (ports bound to 127.0.0.1 only);
3. loads the seed dumps (Oracle with `imp`, PostgreSQL with `psql`, both inside the containers), drops the functions
   and views the dumps carry, and creates the application's own functions and views from its scripts, per engine;
4. runs `sqlverify --copy-rows --source-is-a-copy --target-is-a-copy` on views and functions: it copies Oracle's rows
   into the PostgreSQL tables, checks that every table holds the same rows on both, and compares every view and
   function present on both;
5. prints a short summary and compares the verdicts with `expected.json` beside this script (object names, verdicts
   and cause ids only);
6. removes the containers and their volumes (unless `--keep` is given).

Nothing downloaded is executed on this machine: the dumps and scripts are read only by the database engines inside
the throwaway containers (mounted read-only), or sent to them as statement text.

Oracle Database Free is licensed by Oracle under its own terms. This script does not start it unless you say that you
accept them, with `--accept-oracle-license` or the environment variable SQLVERIFY_ACCEPT_ORACLE_LICENSE=yes.

Needs: Python 3.12 or later with sqlverify installed with its `postgres` and `oracle` extras; Docker. The passwords
of the two containers are made at random for each run, kept in memory and in the containers' environment only.

Exit codes: 0 every verdict as expected; 1 the run finished and at least one verdict differs from expected.json;
2 the run could not be made.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

REPO = "adempiere/adempiere"
COMMIT = "a38062c9319707c826518040104c9a438e364e91"  # branch develop, 2026-10-31
ORACLE_IMAGE = "container-registry.oracle.com/database/free:latest"
PG_IMAGE = "postgres:17.12"
SCHEMA = "adempiere"
HERE = os.path.dirname(os.path.abspath(__file__))
EXPECTED = os.path.join(HERE, "expected.json")

# the files of the repository that are used: the two seeds and the scripts of functions, procedures and views
WANTED_FILES = ("data/seed/Adempiere.jar", "data/seed/Adempiere_pg.jar", "db/ddlutils/oracle/init.sql",
                "db/ddlutils/postgresql/operators.sql")
WANTED_DIRS = ("db/ddlutils/oracle/functions/", "db/ddlutils/oracle/procedures/", "db/ddlutils/oracle/views/",
               "db/ddlutils/postgresql/functions/", "db/ddlutils/postgresql/views/")
LICENCE_MESSAGE = """\
This example starts Oracle Database Free ({image}) in a local container.
Oracle Database Free is licensed by Oracle under its own terms (the Oracle Free Use Terms and Conditions, shown on
the image's page at container-registry.oracle.com). Read them; if you accept them, run the command again with
--accept-oracle-license, or with the environment variable SQLVERIFY_ACCEPT_ORACLE_LICENSE=yes. Nothing was started."""


class Failed(Exception):
    """A step could not be made (exit code 2)."""


# ---------------------------------------------------------------- output and commands

class Log:
    """Progress lines on standard output, and the same lines with every step's detail in WORKDIR/logs/run.log."""

    def __init__(self, workdir: str) -> None:
        self.dir = os.path.join(workdir, "logs")
        os.makedirs(self.dir, exist_ok=True)
        self.f = open(os.path.join(self.dir, "run.log"), "a", encoding="utf-8")
        self.t0 = time.time()
        self.steps: list[dict] = []

    def say(self, msg: str) -> None:
        line = "[%5.0f s] %s" % (time.time() - self.t0, msg)
        print(line, flush=True)
        self.f.write(line + "\n")
        self.f.flush()

    def detail(self, name: str, text: str) -> str:
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path


def sh(args: list[str], check: bool = True, timeout: int = 3600, inp: str | None = None,
       env: dict | None = None) -> str:
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=inp, env=env,
                       errors="replace")
    if check and p.returncode != 0:
        raise Failed("%s failed (exit %d): %s" % (" ".join(args[:4]), p.returncode, (p.stderr or p.stdout)[-1500:]))
    return p.stdout + p.stderr


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ---------------------------------------------------------------- 1. download

def _get(url: str, timeout: int = 300) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "sqlverify-example", "Accept": "*/*"})
    last: Exception | None = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 429) and "api.github.com" in url:
                raise Failed("GitHub's API refused the request (%d): its limit for requests without a sign-in is 60 "
                             "an hour; wait and run again (files already downloaded are kept)" % e.code) from e
            last = e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
        time.sleep(2 * (attempt + 1))
    raise Failed("cannot download %s: %s" % (url, last))


def _tree(sha: str, recursive: bool = False) -> list[dict]:
    url = "https://api.github.com/repos/%s/git/trees/%s%s" % (REPO, sha, "?recursive=1" if recursive else "")
    data = json.loads(_get(url, timeout=60))
    if data.get("truncated"):
        raise Failed("the repository's file list came back truncated: %s" % url)
    return data["tree"]


def _child(entries: list[dict], name: str) -> str:
    for e in entries:
        if e["path"] == name and e["type"] == "tree":
            return e["sha"]
    raise Failed("the repository at %s has no folder %s" % (COMMIT[:7], name))


def file_list() -> dict[str, str]:
    """{path: git blob id} of the files used, from GitHub's API (5 requests)."""
    root = _tree(COMMIT)
    out = {}
    for top, sub in (("data", "seed"), ("db", "ddlutils")):
        t = _tree(_child(_tree(_child(root, top)), sub), recursive=True)
        base = "%s/%s/" % (top, sub)
        for e in t:
            p = base + e["path"]
            if e["type"] == "blob" and (p in WANTED_FILES or any(p.startswith(d) and "/" not in p[len(d):]
                                                                  for d in WANTED_DIRS)):
                out[p] = e["sha"]
    missing = [p for p in WANTED_FILES if p not in out]
    if missing:
        raise Failed("the repository at %s lacks %s" % (COMMIT[:7], missing))
    return out


def git_blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def download(src_dir: str, log: Log) -> dict:
    """Every file used, into src_dir at its repository path, each checked against its Git object id. A file already
    there with the right id is not downloaded again."""
    files = file_list()
    todo = []
    for p, sha in sorted(files.items()):
        dest = os.path.join(src_dir, *p.split("/"))
        if os.path.exists(dest):
            with open(dest, "rb") as f:
                if git_blob_id(f.read()) == sha:
                    continue
        todo.append((p, sha, dest))
    log.say("ADempiere at commit %s: %d files used, %d to download" % (COMMIT[:7], len(files), len(todo)))

    def fetch(item: tuple) -> int:
        p, sha, dest = item
        data = _get("https://raw.githubusercontent.com/%s/%s/%s" % (REPO, COMMIT, urllib.parse.quote(p)))
        if git_blob_id(data) != sha:
            raise Failed("%s: the downloaded bytes do not match the repository's object id" % p)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest + ".part", "wb") as f:
            f.write(data)
        os.replace(dest + ".part", dest)
        return len(data)

    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        n = sum(ex.map(fetch, todo))
    return {"files": len(files), "downloaded": len(todo), "bytes_downloaded": n}


def extract_seeds(src_dir: str, work: str) -> dict[str, str]:
    """The two dumps out of their jar files, into WORKDIR/seed_ora and WORKDIR/seed_pg (one member each, by name)."""
    out = {}
    for jar, member, sub in (("Adempiere.jar", "Adempiere.dmp", "seed_ora"),
                             ("Adempiere_pg.jar", "Adempiere_pg.dmp", "seed_pg")):
        d = os.path.join(work, sub)
        os.makedirs(d, exist_ok=True)
        dest = os.path.join(d, member)
        with zipfile.ZipFile(os.path.join(src_dir, "data", "seed", jar)) as z:
            info = z.getinfo(member)
            if not (os.path.exists(dest) and os.path.getsize(dest) == info.file_size):
                with z.open(info) as r, open(dest + ".part", "wb") as w:
                    shutil.copyfileobj(r, w, 1 << 20)
                os.replace(dest + ".part", dest)
        out[sub] = d
    return out


# ---------------------------------------------------------------- 2. containers

class Containers:
    def __init__(self, prefix: str, oracle_image: str, pg_image: str) -> None:
        self.ora, self.pg = prefix + "-ora", prefix + "-pg"
        self.volumes = [self.ora + "-data", self.pg + "-data"]
        self.oracle_image, self.pg_image = oracle_image, pg_image
        # random passwords: in this process's memory and in the containers' environment only
        self.ora_pw = "Sv" + secrets.token_hex(10)
        self.pg_pw = secrets.token_hex(12)
        self.ora_port = self.pg_port = 0
        self.created: list[str] = []

    def refuse_if_present(self) -> None:
        for n in (self.ora, self.pg):
            if sh(["docker", "ps", "-a", "-q", "--filter", "name=^%s$" % n], check=False).strip():
                raise Failed("a container named %s exists already; this script does not touch containers it did not "
                             "create: remove it, or choose another --prefix" % n)
        for v in self.volumes:
            if sh(["docker", "volume", "ls", "-q", "--filter", "name=^%s$" % v], check=False).strip():
                raise Failed("a volume named %s exists already; remove it, or choose another --prefix" % v)

    def _env(self) -> dict:
        env = dict(os.environ)
        env["ORACLE_PWD"], env["POSTGRES_PASSWORD"] = self.ora_pw, self.pg_pw
        return env

    def start(self, seeds: dict, ddl: str, log: Log) -> None:
        self.ora_port, self.pg_port = free_port(), free_port()
        # the passwords reach docker through its environment (-e NAME without a value), not its command line
        self.created.append(self.ora)
        sh(["docker", "run", "-d", "--name", self.ora, "--memory", "5g", "--shm-size", "1g",
            "--security-opt", "no-new-privileges", "-e", "ORACLE_PWD", "-e", "ENABLE_ARCHIVELOG=false",
            "-e", "ENABLE_FORCE_LOGGING=false", "-p", "127.0.0.1:%d:1521" % self.ora_port,
            "-v", "%s:/opt/oracle/oradata" % self.volumes[0], "-v", "%s:/seed:ro" % seeds["seed_ora"],
            self.oracle_image], env=self._env(), timeout=3600)
        self.created.append(self.pg)
        sh(["docker", "run", "-d", "--name", self.pg, "--memory", "4g", "--shm-size", "1g",
            "--security-opt", "no-new-privileges", "-e", "POSTGRES_PASSWORD",
            "-e", "POSTGRES_INITDB_ARGS=--encoding=UTF8 --lc-collate=C --lc-ctype=C.UTF-8",
            "-p", "127.0.0.1:%d:5432" % self.pg_port, "-v", "%s:/var/lib/postgresql/data" % self.volumes[1],
            "-v", "%s:/seed:ro" % seeds["seed_pg"], "-v", "%s:/ddl:ro" % ddl, self.pg_image,
            "-c", "max_connections=100", "-c", "shared_buffers=512MB", "-c", "work_mem=32MB",
            "-c", "maintenance_work_mem=256MB", "-c", "fsync=off", "-c", "full_page_writes=off"],
           env=self._env(), timeout=3600)
        log.say("containers %s (127.0.0.1:%d) and %s (127.0.0.1:%d) started" % (
            self.ora, self.ora_port, self.pg, self.pg_port))

    def wait_pg(self) -> None:
        for _ in range(180):
            if "accepting" in sh(["docker", "exec", self.pg, "pg_isready", "-U", "postgres"], check=False) and \
                    "database system is ready to accept connections" in sh(["docker", "logs", self.pg], check=False):
                return
            time.sleep(2)
        raise Failed("PostgreSQL did not become ready in 6 minutes")

    def wait_oracle(self) -> None:
        t0 = time.time()
        while time.time() - t0 < 2400:
            logs = sh(["docker", "logs", self.ora], check=False)
            if "DATABASE IS READY TO USE" in logs:
                return
            if "DATABASE SETUP WAS NOT SUCCESSFUL" in logs or not sh(
                    ["docker", "ps", "-q", "--filter", "name=^%s$" % self.ora], check=False).strip():
                raise Failed("Oracle did not start: %s" % logs[-800:])
            time.sleep(5)
        raise Failed("Oracle did not become ready in 40 minutes")

    def psql(self, sql: str, db: str = SCHEMA, timeout: int = 3600) -> str:
        return sh(["docker", "exec", "-i", self.pg, "psql", "-U", "postgres", "-d", db, "-X", "-q",
                   "-v", "ON_ERROR_STOP=0"], inp=sql, timeout=timeout, check=False)

    def psql_rows(self, sql: str) -> list[list[str]]:
        out = sh(["docker", "exec", self.pg, "psql", "-U", "postgres", "-d", SCHEMA, "-X", "-At", "-F", "\t",
                  "-c", sql])
        return [l.split("\t") for l in out.splitlines() if l.strip()]

    def sizes(self) -> dict:
        def kb(name: str, path: str) -> int | None:
            out = sh(["docker", "exec", name, "du", "-sk", path], check=False).split()
            return int(out[0]) if out and out[0].isdigit() else None
        return {"oracle_data_mb": round((kb(self.ora, "/opt/oracle/oradata") or 0) / 1024),
                "postgres_data_mb": round((kb(self.pg, "/var/lib/postgresql/data") or 0) / 1024)}

    def remove(self, log: Log) -> None:
        for n in self.created:
            sh(["docker", "rm", "-f", "-v", n], check=False)
        for v in self.volumes:
            sh(["docker", "volume", "rm", "-f", v], check=False)
        if self.created:
            log.say("containers %s and their volumes removed" % ", ".join(self.created))


class MemorySampler(threading.Thread):
    """The containers' memory use, sampled with `docker stats` every 10 seconds; keeps the peak of each and of both."""

    UNITS = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "kB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3}

    def __init__(self, names: list[str]) -> None:
        super().__init__(daemon=True)
        self.names, self.peak, self.peak_total = names, {n: 0 for n in names}, 0
        self.stop = threading.Event()

    def run(self) -> None:
        while not self.stop.is_set():
            out = sh(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}}"] + self.names,
                     check=False, timeout=60)
            total = 0
            for line in out.splitlines():
                m = re.match(r"(\S+) ([\d.]+)([A-Za-z]+) /", line)
                if m and m.group(1) in self.peak:
                    b = int(float(m.group(2)) * self.UNITS.get(m.group(3), 1))
                    self.peak[m.group(1)] = max(self.peak[m.group(1)], b)
                    total += b
            self.peak_total = max(self.peak_total, total)
            self.stop.wait(10)

    def result(self) -> dict:
        return {"peak_mb": {n: round(b / 1024 ** 2) for n, b in self.peak.items()},
                "peak_both_mb": round(self.peak_total / 1024 ** 2)}


# ---------------------------------------------------------------- 3. load

def load_pg(c: Containers, log: Log) -> None:
    c.psql("CREATE DATABASE %s TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';" % SCHEMA,
           db="postgres")
    c.psql("CREATE ROLE adempiere;", db="postgres")  # the dump and the scripts name this role
    out = sh(["docker", "exec", c.pg, "psql", "-U", "postgres", "-d", SCHEMA, "-X", "-q", "-f",
              "/seed/Adempiere_pg.dmp"], timeout=7200, check=False)
    errs = [l for l in out.splitlines() if "ERROR" in l]
    log.detail("load_postgres.log", out[-200000:])
    log.say("PostgreSQL: seed dump loaded; %d error lines" % len(errs))


def ora_connect(c: Containers, user: str, password: str):  # noqa: ANN201 (python-oracledb connection)
    import oracledb
    last: Exception | None = None
    for _ in range(60):
        try:
            con = oracledb.connect(user=user, password=password, dsn="127.0.0.1:%d/FREEPDB1" % c.ora_port)
            con.autocommit = True
            con.call_timeout = 600_000
            return con
        except oracledb.Error as e:  # the listener may not have registered the service yet
            last = e
            time.sleep(5)
    raise Failed("cannot connect to Oracle as %s: %s" % (user, last))


def load_oracle(c: Containers, log: Log) -> None:
    import oracledb
    adm = ora_connect(c, "system", c.ora_pw)
    cur = adm.cursor()
    try:
        cur.execute("DROP USER adempiere CASCADE")
    except oracledb.DatabaseError as e:
        if "ORA-01918" not in str(e):  # ORA-01918: the user does not exist
            raise
    cur.execute('CREATE USER adempiere IDENTIFIED BY "%s" QUOTA UNLIMITED ON USERS' % c.ora_pw)
    cur.execute("GRANT CONNECT, RESOURCE, CREATE VIEW, CREATE SYNONYM, CREATE SEQUENCE, CREATE PROCEDURE, "
                "CREATE TRIGGER, CREATE TYPE, CREATE MATERIALIZED VIEW TO adempiere")
    cur.execute("ALTER USER adempiere DEFAULT TABLESPACE users")
    adm.close()
    # imp reads the password from a parameter file that the container's shell writes from its own environment into
    # the container's /tmp and removes after the import
    cmd = ("printf 'userid=system/%s@//localhost:1521/FREEPDB1\\nfile=/seed/Adempiere.dmp\\nfromuser=reference\\n"
           "touser=adempiere\\nlog=/tmp/imp.log\\nignore=y\\ngrants=n\\nstatistics=none\\nbuffer=10000000\\n' "
           "\"$ORACLE_PWD\" > /tmp/imp.par && imp parfile=/tmp/imp.par; rm -f /tmp/imp.par; cat /tmp/imp.log")
    out = sh(["docker", "exec", c.ora, "bash", "-c", cmd], timeout=7200, check=False)
    log.detail("load_oracle_imp.log", out[-400000:])
    last = [l for l in out.splitlines() if l.startswith("Import terminated")]
    if not last:
        raise Failed("Oracle's imp did not finish; see logs/load_oracle_imp.log")
    log.say("Oracle: seed dump imported (%s)" % last[-1].strip())


# ---- the application's scripts

_PLSQL = re.compile(r"(?is)^\s*create\s+(or\s+replace\s+)?(editionable\s+)?(function|procedure|package|trigger|type)\b")


def _strip_comments_head(chunk: str) -> str:
    while True:
        m = re.match(r"(?s)^\s*/\*.*?\*/", chunk)
        if not m:
            break
        chunk = chunk[m.end():]
    lines = chunk.splitlines()
    while lines and (not lines[0].strip() or lines[0].strip().startswith("--")):
        lines.pop(0)
    return "\n".join(lines)


def ora_statements(text: str) -> list[str]:
    """An Oracle script, read as SQL*Plus reads it, as statements: a line holding only '/' ends a chunk; a chunk that
    starts a PL/SQL unit is one statement; other chunks are split at a ';' that ends a line. SQL*Plus commands (SET,
    PROMPT, SHOW, EXIT, REM, SPOOL, WHENEVER) and COMMIT are dropped."""
    text = text.replace("\r\n", "\n").lstrip("\ufeff")
    out = []
    for chunk in re.split(r"(?m)^\s*/\s*$", text):
        c = _strip_comments_head(chunk).strip()
        if not c:
            continue
        if _PLSQL.match(c):
            out.append(c)
            continue
        # outside PL/SQL, comments go before the split: one may hold a ';' at a line end, or a ':NAME' that the
        # driver would read as a bind variable
        c = re.sub(r"(?s)/\*.*?\*/", " ", c)
        c = re.sub(r"(?m)^\s*--[^\n]*$", "", c)
        for part in re.split(r";[ \t]*(?:--[^\n]*)?$", c, flags=re.M):
            p = _strip_comments_head(part).strip()
            if not p or re.match(r"(?i)^(set|prompt|show|exit|rem|spool|whenever|commit)\b", p):
                continue
            out.append(p)
    return out


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def ora_exec_files(con, files: list[str], passes: int) -> dict:  # noqa: ANN001
    """Every statement of the files, run on Oracle as the application's user; statements that fail are tried again
    in later passes (an object may need one created later), while a pass makes progress. A PL/SQL unit created with
    compilation errors counts as failed. Returns {file: [errors of the last pass]}."""
    import oracledb
    cur = con.cursor()
    pending = [(f, i, st) for f in files for i, st in enumerate(ora_statements(_read(f)))]
    errors: dict = {}
    for _ in range(passes):
        again = []
        for f, i, st in pending:
            err = ""
            try:
                cur.execute(st)
            except oracledb.DatabaseError as e:
                err = " ".join(str(e).split())[:300]
            if not err and _PLSQL.match(st):
                m = re.search(r'(?is)(function|procedure|package|trigger|type)\s+(body\s+)?"?([\w$#]+)"?', st)
                if m:
                    cur.execute("SELECT line, text FROM user_errors WHERE name = :n AND attribute = 'ERROR' "
                                "ORDER BY sequence", n=m.group(3).upper())
                    rows = cur.fetchall()
                    if rows:
                        err = "compiled with errors: " + "; ".join("%s: %s" % (r[0], r[1].strip()) for r in rows[:3])
            if err and re.match(r"(?i)^\s*drop\s", st):  # a DROP of an object not there yet is not tried again
                errors.setdefault("(drop statements that failed)", []).append(
                    {"file": os.path.basename(f), "head": st[:80], "error": err[:160]})
                continue
            if err:
                again.append((f, i, st, err))
        progress = len(again) < len(pending)
        pending = [(f, i, st) for f, i, st, _ in again]
        errors = {k: v for k, v in errors.items() if k.startswith("(drop")}
        for f, i, st, e in again:
            errors.setdefault(os.path.basename(f), []).append({"statement": i, "head": st[:80], "error": e})
        if not again or not progress:
            break
    try:
        cur.execute("BEGIN DBMS_UTILITY.COMPILE_SCHEMA('ADEMPIERE', FALSE); END;")
    except oracledb.DatabaseError as e:
        errors["(compile schema)"] = [{"error": str(e)[:300]}]
    return errors


def pg_exec_files(c: Containers, ddl: str, files: list[str], passes: int) -> dict:
    """Each file run with psql inside the container (mounted read-only at /ddl), search_path adempiere; files with an
    error are run again in later passes while a pass makes progress. Returns {file: [error lines of the last pass]}."""
    pending = list(files)
    errors: dict = {}
    for _ in range(passes):
        again = {}
        for f in pending:
            rel = os.path.relpath(f, ddl).replace(os.sep, "/")
            out = sh(["docker", "exec", "-e", "PGOPTIONS=-c search_path=adempiere,public", c.pg, "psql", "-U",
                      "postgres", "-d", SCHEMA, "-X", "-q", "-v", "ON_ERROR_STOP=0", "-f", "/ddl/" + rel],
                     check=False, timeout=600)
            errs = [l for l in out.splitlines() if "ERROR" in l]
            if errs:
                again[f] = errs
        errors = {os.path.basename(f): e[:5] for f, e in again.items()}
        if not again or len(again) == len(pending):
            break
        pending = list(again)
    return errors


def _files(d: str, pattern: str = "") -> list[str]:
    return sorted(os.path.join(d, n) for n in os.listdir(d) if os.path.isfile(os.path.join(d, n)) and
                  n.endswith(pattern))


def functions(c: Containers, ddl: str, log: Log) -> dict:
    """The functions and procedures the seed dumps carry are dropped (not those of a PostgreSQL extension); the
    application's own are created from its scripts: on Oracle oracle/init.sql, oracle/functions/ and
    oracle/procedures/; on PostgreSQL postgresql/functions/*.sql and postgresql/operators.sql."""
    con = ora_connect(c, "adempiere", c.ora_pw)
    cur = con.cursor()
    cur.execute("SELECT object_name, object_type FROM user_objects WHERE object_type IN ('FUNCTION', 'PROCEDURE')")
    for name, typ in cur.fetchall():
        try:
            cur.execute('DROP %s "%s"' % (typ, name))
        except Exception as e:  # recorded in the log, the run goes on
            log.say("Oracle: %s %s not dropped: %s" % (typ.lower(), name, str(e)[:120]))
    sigs = [r[0] for r in c.psql_rows(
        "SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname = 'adempiere' AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND "
        "d.deptype = 'e')")]
    c.psql("".join("DROP FUNCTION IF EXISTS %s CASCADE;\n" % s for s in sigs) +
           "DROP OPERATOR IF EXISTS adempiere.+ (timestamptz, numeric);\n"
           "DROP OPERATOR IF EXISTS adempiere.- (timestamptz, numeric);\n")
    ofiles = [os.path.join(ddl, "oracle", "init.sql")] + _files(os.path.join(ddl, "oracle", "functions")) + \
        _files(os.path.join(ddl, "oracle", "procedures"))
    pfiles = _files(os.path.join(ddl, "postgresql", "functions"), ".sql") + \
        [os.path.join(ddl, "postgresql", "operators.sql")]
    res = {"oracle_errors": ora_exec_files(con, ofiles, passes=4), "postgres_errors": pg_exec_files(c, ddl, pfiles, 4)}
    cur.execute("SELECT COUNT(*) FROM user_objects WHERE object_type IN ('FUNCTION', 'PROCEDURE') AND status = 'VALID'")
    ov = cur.fetchone()[0]
    con.close()
    pv = c.psql_rows("SELECT COUNT(DISTINCT p.proname) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                     "WHERE n.nspname = 'adempiere' AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid "
                     "AND d.deptype = 'e')")[0][0]
    log.detail("functions.json", json.dumps(res, indent=1))
    log.say("functions and procedures: %d Oracle scripts (%d with errors), %d valid; %d PostgreSQL scripts (%d with "
            "errors), %s present" % (len(ofiles), len([k for k in res["oracle_errors"] if not k.startswith("(")]),
                                     ov, len(pfiles), len(res["postgres_errors"]), pv))
    return res


def views(c: Containers, ddl: str, log: Log) -> dict:
    """The views the seed dumps carry are dropped; the application's own are created from its view scripts per engine,
    in several passes (a view may read another created later)."""
    con = ora_connect(c, "adempiere", c.ora_pw)
    cur = con.cursor()
    cur.execute("SELECT view_name FROM user_views")
    for (v,) in cur.fetchall():
        try:
            cur.execute('DROP VIEW "%s"' % v)
        except Exception as e:  # recorded in the log, the run goes on
            log.say("Oracle: view %s not dropped: %s" % (v, str(e)[:120]))
    pv = [r[0] for r in c.psql_rows("SELECT viewname FROM pg_views WHERE schemaname = 'adempiere'")]
    c.psql("".join('DROP VIEW IF EXISTS adempiere."%s" CASCADE;\n' % v for v in pv))
    ofiles = _files(os.path.join(ddl, "oracle", "views"))
    pfiles = _files(os.path.join(ddl, "postgresql", "views"))
    res = {"oracle_errors": ora_exec_files(con, ofiles, passes=6), "postgres_errors": pg_exec_files(c, ddl, pfiles, 6)}
    cur.execute("SELECT COUNT(*) FROM user_objects WHERE object_type = 'VIEW' AND status = 'VALID'")
    ov = cur.fetchone()[0]
    con.close()
    # a view script ends with ALTER ... OWNER TO adempiere; that role reads the schema's tables and views
    c.psql("GRANT USAGE ON SCHEMA adempiere TO adempiere;\nGRANT SELECT ON ALL TABLES IN SCHEMA adempiere TO "
           "adempiere;\n")
    n_pg = c.psql_rows("SELECT COUNT(*) FROM pg_views WHERE schemaname = 'adempiere'")[0][0]
    log.detail("views.json", json.dumps(res, indent=1))
    log.say("views: %d Oracle scripts, %d views valid; %d PostgreSQL scripts, %s views present" % (
        len(ofiles), ov, len(pfiles), n_pg))
    return res


# ---------------------------------------------------------------- 4. the run, 5. the summary and the comparison

def run_sqlverify(c: Containers, out: str, log: Log) -> int:
    cmd = [sys.executable, "-m", "sqlverify",
           "--source", "oracle://ADEMPIERE@127.0.0.1:%d/FREEPDB1" % c.ora_port,
           "--target", "postgresql://postgres@127.0.0.1:%d/%s?schema=%s" % (c.pg_port, SCHEMA, SCHEMA),
           "--copy-rows", "--out", out, "--verbose",
           "--source-is-a-copy", "--target-is-a-copy"]  # the two containers this script started
    log.say("running: sqlverify " + " ".join(cmd[3:]))
    env = dict(os.environ)
    env["SQLVERIFY_SOURCE_PASSWORD"], env["SQLVERIFY_TARGET_PASSWORD"] = c.ora_pw, c.pg_pw
    with open(os.path.join(log.dir, "sqlverify.log"), "w", encoding="utf-8") as err:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=err, text=True, env=env)
    for line in p.stdout.splitlines():
        log.say(line)
    if p.returncode not in (0, 1):
        raise Failed("sqlverify could not run (exit %d); see logs/sqlverify.log" % p.returncode)
    return p.returncode


def verdict_list(res: dict) -> dict:
    """The run reduced to object names, verdicts and cause ids."""
    objs = []
    for o in sorted(res["objects"], key=lambda o: (o["kind"], o["name"])):
        objs.append({"kind": o["kind"], "name": o["name"], "verdict": o["verdict"],
                     "causes": sorted({c["id"] for c in o.get("causes") or []})})
    left = sorted(({"kind": x["kind"], "name": x["name"]} for x in res["left_out"]),
                  key=lambda x: (x["kind"], x["name"]))
    return {"objects": objs, "left_out": left}


def summarise(res: dict) -> dict:
    by = collections.defaultdict(collections.Counter)
    for o in res["objects"]:
        by[o["kind"]][o["verdict"]] += 1
    views_ = [o for o in res["objects"] if o["kind"] == "view"]
    no_rows = [o for o in views_ if o["verdict"] == "CANNOT TELL"]
    with_rows = len(views_) - len(no_rows)
    differ_v = [o for o in views_ if o["verdict"] in ("DIFFERENT", "SHAPE", "ERROR ON ONE SIDE")]
    funcs = [o for o in res["objects"] if o["kind"] == "function"]
    differ_f = [o for o in funcs if o["verdict"] in ("DIFFERENT", "SHAPE", "ERROR ON ONE SIDE")]
    return {"views": dict(by["view"]), "functions": dict(by["function"]),
            "views_compared": len(views_), "views_cannot_tell": len(no_rows), "views_with_rows": with_rows,
            "views_that_differ": len(differ_v), "functions_compared": len(funcs),
            "functions_that_differ": len(differ_f),
            "left_out": dict(collections.Counter(x["kind"] for x in res["left_out"])),
            "tables_held_identically": res["rows"]["summary"].get("identical", 0),
            "rows_held_identically": res["rows"]["rows_held_identically"],
            "sqlverify_seconds": res.get("seconds")}


def compare_expected(got: dict, log: Log) -> tuple[int, int, list[str]]:
    with open(EXPECTED, encoding="utf-8") as f:
        exp = json.load(f)
    e_obj = {(o["kind"], o["name"]): o for o in exp["objects"]}
    g_obj = {(o["kind"], o["name"]): o for o in got["objects"]}
    notes, same = [], 0
    for k in sorted(set(e_obj) | set(g_obj)):
        e, g = e_obj.get(k), g_obj.get(k)
        if e is None:
            notes.append("%s %s: compared in this run (%s), not in expected.json" % (k[0], k[1], g["verdict"]))
        elif g is None:
            notes.append("%s %s: expected %s, not compared in this run" % (k[0], k[1], e["verdict"]))
        elif e["verdict"] != g["verdict"]:
            notes.append("%s %s: expected %s, got %s" % (k[0], k[1], e["verdict"], g["verdict"]))
        else:
            same += 1
            if e["causes"] != g["causes"]:
                notes.append("%s %s: verdict as expected; causes expected %s, got %s" % (
                    k[0], k[1], e["causes"] or "none", g["causes"] or "none"))
    e_left = {(x["kind"], x["name"]) for x in exp["left_out"]}
    g_left = {(x["kind"], x["name"]) for x in got["left_out"]}
    for k in sorted(e_left ^ g_left):
        notes.append("%s %s: left out in %s only" % (k[0], k[1], "expected.json" if k in e_left else "this run"))
    return same, len(e_obj), notes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Reproduce sqlverify's result on ADempiere (Oracle to PostgreSQL).")
    ap.add_argument("--workdir", required=True, help="folder for the download, the extracted dumps, the logs and "
                    "the report (made if missing; about 1 GB)")
    ap.add_argument("--accept-oracle-license", action="store_true",
                    help="you have read and accept the licence terms of Oracle Database Free")
    ap.add_argument("--prefix", default="sqlverify-ad", help="prefix of the container and volume names "
                    "(default %(default)s)")
    ap.add_argument("--keep", action="store_true", help="leave the two containers running at the end")
    ap.add_argument("--oracle-image", default=ORACLE_IMAGE, help="default %(default)s")
    ap.add_argument("--pg-image", default=PG_IMAGE, help="default %(default)s")
    ap.add_argument("--write-expected", metavar="PATH", help="for maintainers: write this run's verdicts to PATH")
    a = ap.parse_args(argv)

    accepted = a.accept_oracle_license or os.environ.get("SQLVERIFY_ACCEPT_ORACLE_LICENSE", "").lower() == "yes"
    if not accepted:
        print(LICENCE_MESSAGE.format(image=a.oracle_image), file=sys.stderr)
        return 2
    try:
        import oracledb  # noqa: F401
        import psycopg  # noqa: F401
        import sqlverify
    except ImportError as e:
        print("run_example: %s; install sqlverify with its extras: pip install \"sqlverify[postgres,oracle]\"" % e,
              file=sys.stderr)
        return 2
    if not shutil.which("docker") or "Server" not in sh(["docker", "version"], check=False):
        print("run_example: Docker is not installed or not running", file=sys.stderr)
        return 2

    work = os.path.abspath(os.path.expanduser(a.workdir))
    os.makedirs(work, exist_ok=True)
    log = Log(work)
    log.say("sqlverify %s; working folder %s" % (sqlverify.__version__, work))
    c = Containers(a.prefix, a.oracle_image, a.pg_image)
    sampler: MemorySampler | None = None
    timings: dict[str, float] = {}
    result: dict = {}

    def step(name: str, fn, *args):  # noqa: ANN001, ANN202
        t0 = time.time()
        r = fn(*args)
        timings[name] = round(time.time() - t0, 1)
        return r

    code = 2
    try:
        c.refuse_if_present()
        src_dir = os.path.join(work, "adempiere-%s" % COMMIT[:7])
        result["download"] = step("download", download, src_dir, log)
        seeds = step("extract", extract_seeds, src_dir, work)
        ddl = os.path.join(src_dir, "db", "ddlutils")
        step("start containers", c.start, seeds, ddl, log)
        sampler = MemorySampler([c.ora, c.pg])
        sampler.start()
        step("wait for PostgreSQL", c.wait_pg)
        step("load PostgreSQL", load_pg, c, log)
        log.say("waiting for Oracle to finish its first start (a minute or more)")
        step("wait for Oracle", c.wait_oracle)
        step("load Oracle", load_oracle, c, log)
        step("functions", functions, c, ddl, log)
        step("views", views, c, ddl, log)
        report_dir = os.path.join(work, "report")
        rc = step("sqlverify", run_sqlverify, c, report_dir, log)
        with open(os.path.join(report_dir, "report.json"), encoding="utf-8") as f:
            res = json.load(f)
        summ = summarise(res)
        got = verdict_list(res)
        result.update(summary=summ, sqlverify_exit_code=rc)
        result["disk"] = c.sizes()
        if a.write_expected:
            exp = {"about": "The verdicts of examples/adempiere/run_example.py: object names, verdicts and cause ids "
                            "only (no source text, no data rows).",
                   "adempiere_commit": COMMIT, "source": res["source"]["version"], "target": res["target"]["version"],
                   "sqlverify": sqlverify.__version__, "summary": summ, **got}
            with open(a.write_expected, "w", encoding="utf-8") as f:
                json.dump(exp, f, indent=1)
                f.write("\n")
            log.say("expected verdicts written to %s" % a.write_expected)
        same, total, notes = compare_expected(got, log)
        result["comparison"] = {"as_expected": same, "expected": total, "notes": notes}
        log.say("")
        log.say("ADempiere at commit %s; source: %s" % (COMMIT[:7], res["source"]["version"].split(" - ")[0]))
        log.say("target: %s" % res["target"]["version"].split(";")[0])
        log.say("tables held identically: %d (%d rows)" % (summ["tables_held_identically"],
                                                           summ["rows_held_identically"]))
        log.say("views compared: %d %s" % (summ["views_compared"], json.dumps(summ["views"], sort_keys=True)))
        log.say("views that return rows: %d; of these %d differ (DIFFERENT, SHAPE or ERROR ON ONE SIDE)" % (
            summ["views_with_rows"], summ["views_that_differ"]))
        log.say("functions compared: %d %s; %d differ on some call" % (
            summ["functions_compared"], json.dumps(summ["functions"], sort_keys=True), summ["functions_that_differ"]))
        log.say("left out: %s" % json.dumps(summ["left_out"], sort_keys=True))
        log.say("against expected.json: %d of %d verdicts as expected" % (same, total))
        for n in notes:
            log.say("  " + n)
        log.say("report: %s" % os.path.join(report_dir, "report.md"))
        code = 0 if same == total and not [n for n in notes if "verdict as expected" not in n] else 1
    except Failed as e:
        log.say("could not run: %s" % e)
    except KeyboardInterrupt:
        log.say("interrupted")
    finally:
        if sampler is not None:
            sampler.stop.set()
            sampler.join(timeout=30)
            result["memory"] = sampler.result()
        if a.keep and c.created:
            log.say("--keep: %s are left running; remove them with: docker rm -f -v %s && docker volume rm %s" % (
                ", ".join(c.created), " ".join(c.created), " ".join(c.volumes)))
        else:
            c.remove(log)
        result["seconds"] = timings
        result["total_seconds"] = round(time.time() - log.t0, 1)
        result["workdir_mb"] = round(sum(os.path.getsize(os.path.join(d, n)) for d, _, ns in os.walk(work)
                                         for n in ns) / 1024 ** 2)
        log.say("working folder: %d MB" % result["workdir_mb"])
        if "memory" in result:
            log.say("peak memory of the containers: %s MB" % result["memory"]["peak_both_mb"])
        if "disk" in result:
            log.say("database files: Oracle %d MB, PostgreSQL %d MB" % (result["disk"]["oracle_data_mb"],
                                                                         result["disk"]["postgres_data_mb"]))
        log.say("total %.0f s" % result["total_seconds"])
        with open(os.path.join(work, "run_summary.json"), "w", encoding="utf-8") as f:
            json.dump(result, f, indent=1)
    return code


if __name__ == "__main__":
    sys.exit(main())
