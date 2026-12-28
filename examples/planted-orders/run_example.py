#!/usr/bin/env python3
"""Run sqlverify on the planted estate: a small orders-and-invoices application on Oracle with 6 packages, and its
port to PostgreSQL under three naming conventions, where every difference was planted on purpose and is recorded in
KEY.json beside this script.

One command, on a machine with Docker:

1. starts Oracle Database Free and PostgreSQL 17 in two local containers named PREFIX-ora and PREFIX-pg (ports picked
   free on 127.0.0.1 and bound to that address only), with throwaway passwords made at random for this run and kept
   in this process's memory and in the containers' environment only;
2. loads the application: on Oracle the user ORDAPP with `oracle/*.sql` and `data/ora_data.sql`; on PostgreSQL three
   databases, one per naming convention (`pg_schema_per_package/`, `pg_dollar/`, `pg_renamed/`, with their rows);
3. runs sqlverify on each of the three databases (the third with `mapping_renamed.toml`), each against the same
   Oracle schema;
4. scores each run against KEY.json (pairing, and each class of the key) and compares every verdict with
   `expected.json`;
5. checks that no table or sequence changed on either side, and removes the containers (unless `--keep` is given).

Oracle Database Free is licensed by Oracle under its own terms. This script does not start it unless you say that you
accept them, with `--accept-oracle-license` or the environment variable SQLVERIFY_ACCEPT_ORACLE_LICENSE=yes.

Needs: Python 3.12 or later with sqlverify installed with its `postgres` and `oracle` extras; Docker.

Exit codes: 0 every verdict as in expected.json; 1 the run finished and at least one verdict differs from
expected.json; 2 the run could not be made.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time

ORACLE_IMAGE = "container-registry.oracle.com/database/free:latest"
PG_IMAGE = "postgres:17.12"
HERE = os.path.dirname(os.path.abspath(__file__))
EXPECTED = os.path.join(HERE, "expected.json")
KEY = os.path.join(HERE, "KEY.json")
ORACLE_FILES = ["oracle/01_tables.sql", "oracle/02_views_functions.sql", "oracle/10_pkg_cust.sql",
                "oracle/11_pkg_prod.sql", "oracle/12_pkg_ord.sql", "oracle/13_pkg_inv.sql", "oracle/14_pkg_fmt.sql",
                "oracle/15_pkg_admin.sql", "data/ora_data.sql"]
# database: (folder of its SQL, its rows, the target URL's schema, extra sqlverify options)
DATABASES = {
    "pg_schema_per_package": ("pg_schema_per_package", "data/pg_data.sql", "ordapp", []),
    "pg_dollar": ("pg_dollar", "data/pg_data.sql", "ordapp", []),
    "pg_renamed": ("pg_renamed", "data/pg_renamed_data.sql", "sales_core",
                   ["--mapping", os.path.join(HERE, "mapping_renamed.toml")]),
}
TABLES = ["customers", "products", "orders", "order_lines", "invoices", "audit_log"]
RENAMED_TABLES = {"customers": "clients", "invoices": "bills"}
SEQUENCES = ["audit_seq", "invoice_no_seq"]
DIFFER = {"DIFFERENT", "SHAPE", "ERROR ON ONE SIDE"}
LICENCE_MESSAGE = """\
This example starts Oracle Database Free ({image}) in a local container.
Oracle Database Free is licensed by Oracle under its own terms (the Oracle Free Use Terms and Conditions, shown on
the image's page at container-registry.oracle.com). Read them; if you accept them, run the command again with
--accept-oracle-license, or with the environment variable SQLVERIFY_ACCEPT_ORACLE_LICENSE=yes. Nothing was started."""


class Failed(Exception):
    """A step could not be made (exit code 2)."""


def say(msg: str) -> None:
    print(msg, flush=True)


def sh(args: list[str], check: bool = True, timeout: int = 1800, inp: str | None = None,
       env: dict | None = None) -> str:
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=inp, env=env, errors="replace")
    if check and p.returncode != 0:
        raise Failed("%s failed (exit %d): %s" % (" ".join(args[:5]), p.returncode, (p.stdout + p.stderr)[-1500:]))
    return p.stdout + p.stderr


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def read(rel: str) -> str:
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


# ---------------------------------------------------------------- containers

class Containers:
    def __init__(self, prefix: str, oracle_image: str, pg_image: str) -> None:
        self.ora, self.pg = prefix + "-ora", prefix + "-pg"
        self.oracle_image, self.pg_image = oracle_image, pg_image
        # throwaway passwords, made at random for this run: in this process's memory and the containers' environment
        self.ora_pw = "Po" + secrets.token_hex(10)
        self.pg_pw = secrets.token_hex(12)
        self.ora_port = self.pg_port = 0
        self.created: list[str] = []

    def refuse_if_present(self) -> None:
        for n in (self.ora, self.pg):
            if sh(["docker", "ps", "-a", "-q", "--filter", "name=^%s$" % n], check=False).strip():
                raise Failed("a container named %s exists already; this script does not touch containers it did not "
                             "create: remove it, or choose another --prefix" % n)

    def start(self) -> None:
        self.ora_port, self.pg_port = free_port(), free_port()
        env = dict(os.environ)
        env["ORACLE_PWD"], env["POSTGRES_PASSWORD"] = self.ora_pw, self.pg_pw
        # the passwords reach docker through its environment (-e NAME without a value), not its command line
        self.created.append(self.ora)
        sh(["docker", "run", "-d", "--name", self.ora, "--memory", "4g", "--security-opt", "no-new-privileges",
            "-e", "ORACLE_PWD", "-p", "127.0.0.1:%d:1521" % self.ora_port, self.oracle_image], env=env)
        self.created.append(self.pg)
        sh(["docker", "run", "-d", "--name", self.pg, "--memory", "2g", "--security-opt", "no-new-privileges",
            "-e", "POSTGRES_PASSWORD", "-p", "127.0.0.1:%d:5432" % self.pg_port, self.pg_image], env=env)
        say("containers %s (127.0.0.1:%d) and %s (127.0.0.1:%d) started" % (self.ora, self.ora_port, self.pg,
                                                                            self.pg_port))

    def wait(self) -> None:
        for _ in range(180):
            if "accepting" in sh(["docker", "exec", self.pg, "pg_isready", "-U", "postgres"], check=False) and \
                    "database system is ready to accept connections" in sh(["docker", "logs", self.pg], check=False):
                break
            time.sleep(2)
        else:
            raise Failed("PostgreSQL did not become ready in 6 minutes")
        t0 = time.time()
        while time.time() - t0 < 2400:
            logs = sh(["docker", "logs", self.ora], check=False)
            if "DATABASE IS READY TO USE" in logs:
                return
            if "DATABASE SETUP WAS NOT SUCCESSFUL" in logs:
                raise Failed("Oracle did not start: %s" % logs[-800:])
            time.sleep(5)
        raise Failed("Oracle did not become ready in 40 minutes")

    def remove(self) -> None:
        for n in self.created:
            sh(["docker", "rm", "-f", "-v", n], check=False)
        if self.created:
            say("containers %s removed (with their volumes)" % ", ".join(self.created))


# ---------------------------------------------------------------- loading

def ora_connect(c: Containers, user: str):  # noqa: ANN201 (a python-oracledb connection)
    import oracledb
    last: Exception | None = None
    for _ in range(60):
        try:
            con = oracledb.connect(user=user, password=c.ora_pw, dsn="127.0.0.1:%d/FREEPDB1" % c.ora_port)
            con.autocommit = True
            return con
        except oracledb.Error as e:  # the listener may not have registered the service yet
            last = e
            time.sleep(5)
    raise Failed("cannot connect to Oracle as %s: %s" % (user, last))


def load_oracle(c: Containers) -> None:
    """The user ORDAPP (its password is the container's throwaway ORACLE_PWD), then every Oracle file through SQL*Plus
    inside the container, stopping at the first error; every object must compile."""
    import oracledb
    adm = ora_connect(c, "system")
    cur = adm.cursor()
    try:
        cur.execute("DROP USER ordapp CASCADE")
    except oracledb.DatabaseError as e:
        if "ORA-01918" not in str(e):  # ORA-01918: the user does not exist
            raise
    cur.execute('CREATE USER ordapp IDENTIFIED BY "%s" QUOTA UNLIMITED ON users' % c.ora_pw)
    cur.execute("GRANT CREATE SESSION, CREATE TABLE, CREATE VIEW, CREATE PROCEDURE, CREATE SEQUENCE TO ordapp")
    adm.close()
    login = 'sqlplus -s -L "ordapp/${ORACLE_PWD}@//localhost:1521/FREEPDB1"'
    for rel in ORACLE_FILES:
        script = "SET DEFINE OFF\nSET FEEDBACK OFF\nWHENEVER SQLERROR EXIT FAILURE\n" + read(rel) + "\nEXIT\n"
        out = sh(["docker", "exec", "-i", c.ora, "bash", "-c", login], inp=script, check=False)
        if "ORA-" in out or "SP2-" in out or "compilation errors" in out:
            raise Failed("Oracle: %s: %s" % (rel, out[-1500:]))
    con = ora_connect(c, "ordapp")
    cur = con.cursor()
    cur.execute("SELECT object_type || ' ' || object_name FROM user_objects WHERE status <> 'VALID'")
    bad = [r[0] for r in cur.fetchall()]
    con.close()
    if bad:
        raise Failed("Oracle: objects that do not compile: %s" % bad)
    say("Oracle: user ORDAPP loaded (%d files), every object valid" % len(ORACLE_FILES))


def load_postgres(c: Containers) -> None:
    for db, (folder, data, _, _) in DATABASES.items():
        sh(["docker", "exec", c.pg, "psql", "-U", "postgres", "-X", "-q", "-c", "CREATE DATABASE %s" % db])
        files = sorted("%s/%s" % (folder, n) for n in os.listdir(os.path.join(HERE, folder)) if n.endswith(".sql"))
        for rel in files + [data]:
            out = sh(["docker", "exec", "-i", c.pg, "psql", "-U", "postgres", "-d", db, "-X", "-q", "-v",
                      "ON_ERROR_STOP=1"], inp=read(rel), check=False)
            if "ERROR" in out:
                raise Failed("PostgreSQL: %s, %s: %s" % (db, rel, out[-1500:]))
        say("PostgreSQL: database %s loaded (%d files)" % (db, len(files) + 1))


def snapshot(c: Containers) -> dict:
    """Row count and a hash of every row of every table, and the sequences, on Oracle and in each database."""
    out: dict = {}
    con = ora_connect(c, "ordapp")
    cur = con.cursor()
    for t in TABLES:
        cur.execute("SELECT COUNT(*), SUM(ORA_HASH(JSON_OBJECT(*))) FROM %s t" % t)
        out["oracle." + t] = [str(v) for v in cur.fetchone()]
    for s in SEQUENCES:
        cur.execute("SELECT last_number FROM user_sequences WHERE sequence_name = :s", s=s.upper())
        out["oracle." + s] = str(cur.fetchone()[0])
    con.close()
    for db, (_, _, schema, _) in DATABASES.items():
        q = []
        for t in TABLES:
            name = RENAMED_TABLES.get(t, t) if db == "pg_renamed" else t
            q.append("SELECT '%s', COUNT(*)::text || ' ' || COALESCE(md5(string_agg(md5(x::text), ',' ORDER BY "
                     "md5(x::text))), '-') FROM %s.%s x" % (name, schema, name))
        for s in SEQUENCES:
            q.append("SELECT '%s', last_value::text || ' ' || is_called::text FROM %s.%s" % (s, schema, s))
        rows = sh(["docker", "exec", c.pg, "psql", "-U", "postgres", "-d", db, "-X", "-At", "-F", "\t", "-c",
                   " UNION ALL ".join(q)])
        for line in rows.splitlines():
            if "\t" in line:
                k, v = line.split("\t", 1)
                out["%s.%s" % (db, k)] = v
    return out


# ---------------------------------------------------------------- the runs

def run_sqlverify(c: Containers, db: str, out: str) -> tuple[int, str]:
    _, _, schema, extra = DATABASES[db]
    cmd = [sys.executable, "-m", "sqlverify", "--source", "oracle://ORDAPP@127.0.0.1:%d/FREEPDB1" % c.ora_port,
           "--target", "postgresql://postgres@127.0.0.1:%d/%s?schema=%s" % (c.pg_port, db, schema)] + extra + \
        ["--out", out, "--source-is-a-copy", "--target-is-a-copy"]  # the two containers this script started
    env = dict(os.environ)
    env["SQLVERIFY_SOURCE_PASSWORD"], env["SQLVERIFY_TARGET_PASSWORD"] = c.ora_pw, c.pg_pw
    p = subprocess.run(cmd, capture_output=True, text=True, env=env)
    with open(os.path.join(out, "stderr.txt"), "w", encoding="utf-8") as f:
        f.write(p.stderr)
    if p.returncode not in (0, 1):
        raise Failed("sqlverify could not run on %s (exit %d): %s" % (db, p.returncode, p.stderr[-1500:]))
    return p.returncode, p.stdout.strip()


def _sig(text: str | None) -> str | None:
    """A parameter list, upper case without blanks: '(VARCHAR2, VARCHAR2)' and 'f(varchar2, varchar2)' alike."""
    if not text:
        return None
    m = re.search(r"\((.*)\)", text)
    return re.sub(r"\s+", "", m.group(1).upper()) if m else None


def _same_target(got: str | None, want: str) -> bool:
    g, w = (got or "").lower().replace('"', ""), want.lower()
    return g == w or g.endswith("." + w) or w.endswith("." + g)


def score(res: dict, db: str) -> dict:
    """The run against KEY.json: pairing (tables, views, standalone and package functions with a counterpart), and
    what the run said of each class of the key."""
    with open(KEY, encoding="utf-8") as f:
        key = json.load(f)["objects"]
    tables = {(x.get("source") or "").upper(): x.get("target") for x in res["pairing"]["objects"]
              if x.get("kind") == "table"}
    wrong, paired, have = [], 0, 0
    classes: dict = collections.defaultdict(lambda: collections.defaultdict(list))
    for k in key:
        kind, cls, src, want = k["kind"], k["class"], k["source_name"].upper(), k["target_names"][db]
        label = src.split(".", 1)[1] + (k.get("overload") or "")
        if kind == "table":
            have += 1
            got = tables.get(src)
            if got and _same_target(got, want):
                paired += 1
            else:
                wrong.append((label, got, want))
            continue
        if kind not in ("view", "function", "package function", "package procedure", "private function",
                        "private procedure"):
            continue
        found = [o for o in res["objects"] if (o.get("source") or "").upper() == src]
        if len(found) > 1 and _sig(k.get("overload")):
            found = [o for o in found if _sig(o["name"]) == _sig(k["overload"])]
        left = [o for o in res["left_out"] if (o.get("source") or "").upper() == src]
        o = (found or left or [None])[0]
        public = kind in ("view", "function", "package function")
        if public and want:
            have += 1
        if o is not None and public:
            got = o.get("target")
            if want and got and _same_target(got, want):
                paired += 1
            elif got and (not want or not _same_target(got, want)):
                wrong.append((label, got, want))
        if o is None:
            outcome = "not in the report"
        elif found:
            outcome = "differs" if o["verdict"] in DIFFER else o["verdict"]
        else:
            outcome = "left out: " + o["reason"]
        classes["%s %s" % (cls, kind)][outcome].append(label)
    return {"wrong_pairs": wrong, "paired": paired, "with_counterpart": have,
            "classes": {c: {o: sorted(v) for o, v in sorted(d.items())} for c, d in sorted(classes.items())}}


def verdict_list(res: dict) -> dict:
    objs = [{"kind": o["kind"], "name": o["name"], "target": o.get("target"), "verdict": o["verdict"],
             "causes": sorted({c["id"] for c in o.get("causes") or []})}
            for o in sorted(res["objects"], key=lambda o: (o["kind"], o["name"]))]
    left = sorted(({"kind": x["kind"], "name": x["name"], "reason": x["reason"]} for x in res["left_out"]),
                  key=lambda x: (x["kind"], x["name"]))
    return {"objects": objs, "left_out": left}


def compare_expected(got: dict) -> tuple[int, int, list[str]]:
    if not os.path.exists(EXPECTED):
        return 0, 0, ["expected.json is missing beside this script: nothing to compare with"]
    with open(EXPECTED, encoding="utf-8") as f:
        exp = json.load(f)["databases"]
    same, total, notes = 0, 0, []
    for db in DATABASES:
        e_obj = {(o["kind"], o["name"]): o for o in exp[db]["objects"]}
        g_obj = {(o["kind"], o["name"]): o for o in got[db]["objects"]}
        total += len(e_obj)
        for k in sorted(set(e_obj) | set(g_obj)):
            e, g = e_obj.get(k), g_obj.get(k)
            if e is None:
                notes.append("%s: %s %s: compared in this run (%s), not in expected.json" % (db, k[0], k[1],
                                                                                             g["verdict"]))
            elif g is None:
                notes.append("%s: %s %s: expected %s, not compared in this run" % (db, k[0], k[1], e["verdict"]))
            elif (e["verdict"], e["target"]) != (g["verdict"], g["target"]):
                notes.append("%s: %s %s: expected %s (%s), got %s (%s)" % (db, k[0], k[1], e["verdict"], e["target"],
                                                                         g["verdict"], g["target"]))
            else:
                same += 1
                if e["causes"] != g["causes"]:
                    notes.append("%s: %s %s: verdict as expected; causes expected %s, got %s" % (
                        db, k[0], k[1], e["causes"] or "none", g["causes"] or "none"))
        e_left = {(x["kind"], x["name"], x["reason"]) for x in exp[db]["left_out"]}
        g_left = {(x["kind"], x["name"], x["reason"]) for x in got[db]["left_out"]}
        for k in sorted(e_left ^ g_left):
            notes.append("%s: %s %s left out (%s) in %s only" % (db, k[0], k[1], k[2],
                                                                "expected.json" if k in e_left else "this run"))
    return same, total, notes


def print_score(db: str, s: dict) -> None:
    say("%s: %d wrong pairs; %d of %d objects with a counterpart paired" % (db, len(s["wrong_pairs"]), s["paired"],
                                                                          s["with_counterpart"]))
    for w in s["wrong_pairs"]:
        say("  wrong pair: %s paired with %s, the key says %s" % w)
    for cls, outcomes in s["classes"].items():
        say("  key class %s: %s" % (cls, "; ".join("%s %d" % (o, len(v)) for o, v in outcomes.items())))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run sqlverify on the planted estate (Oracle packages, three PostgreSQL "
                                             "naming conventions) and score it against its answer key.")
    ap.add_argument("--workdir", required=True, help="folder for the three reports and the run's summary (made if "
                    "missing)")
    ap.add_argument("--accept-oracle-license", action="store_true",
                    help="you have read and accept the licence terms of Oracle Database Free")
    ap.add_argument("--prefix", default="sqlverify-po", help="prefix of the container names (default %(default)s)")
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
    t0 = time.time()
    say("sqlverify %s; working folder %s" % (sqlverify.__version__, work))
    c = Containers(a.prefix, a.oracle_image, a.pg_image)
    summary: dict = {"sqlverify": sqlverify.__version__, "seconds": {}}
    code = 2
    try:
        c.refuse_if_present()
        c.start()
        say("waiting for both servers (Oracle's first start takes a minute or more)")
        c.wait()
        summary["seconds"]["start"] = round(time.time() - t0)
        load_oracle(c)
        load_postgres(c)
        summary["seconds"]["load"] = round(time.time() - t0) - summary["seconds"]["start"]
        before = snapshot(c)
        got, scores, lines = {}, {}, {}
        for db in DATABASES:
            out = os.path.join(work, db)
            t1 = time.time()
            rc, line = run_sqlverify(c, db, out)
            summary["seconds"]["sqlverify " + db] = round(time.time() - t1, 1)
            say(line)
            with open(os.path.join(out, "report.json"), encoding="utf-8") as f:
                res = json.load(f)
            got[db], scores[db], lines[db] = verdict_list(res), score(res, db), line
            got[db]["exit_code"] = rc
            got[db]["tables_after_calls"] = res.get("tables_after_calls")
        after = snapshot(c)
        changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        say("")
        say("source: %s" % res["source"]["version"].split(" - ")[0])
        say("target: %s" % res["target"]["version"].split(";")[0])
        for db in DATABASES:
            print_score(db, scores[db])
        say("tables and sequences changed by the runs (%d checked): %s" % (len(before), changed or "none"))
        summary.update(scores=scores, summary_lines=lines, changed=changed)
        if a.write_expected:
            exp = {"about": "The verdicts of examples/planted-orders/run_example.py, per PostgreSQL database: object "
                            "names, their targets, verdicts, cause ids and the reasons of objects left out.",
                   "sqlverify": sqlverify.__version__, "source": res["source"]["version"],
                   "target": res["target"]["version"],
                   "databases": {db: {"summary_line": re.sub(r"reports in .*$", "reports in %s" % db, lines[db]),
                                      **{k: v for k, v in got[db].items() if k != "tables_after_calls"},
                                      "score": scores[db]} for db in DATABASES}}
            with open(a.write_expected, "w", encoding="utf-8") as f:
                json.dump(exp, f, indent=1)
                f.write("\n")
            say("expected verdicts written to %s" % a.write_expected)
        same, total, notes = compare_expected(got)
        summary["comparison"] = {"as_expected": same, "expected": total, "notes": notes}
        say("against expected.json: %d of %d verdicts as expected" % (same, total))
        for n in notes:
            say("  " + n)
        code = 0 if total and same == total and not [n for n in notes if "verdict as expected" not in n] else 1
        if changed:
            say("a table or sequence changed during the runs")
            code = max(code, 1)
    except Failed as e:
        say("could not run: %s" % e)
    except KeyboardInterrupt:
        say("interrupted")
    finally:
        if a.keep and c.created:
            say("--keep: %s are left running. Their throwaway passwords are in their environment; to run sqlverify "
                "on them by hand:" % " and ".join(c.created))
            say('  export SQLVERIFY_SOURCE_PASSWORD="$(docker exec %s printenv ORACLE_PWD)"' % c.ora)
            say('  export SQLVERIFY_TARGET_PASSWORD="$(docker exec %s printenv POSTGRES_PASSWORD)"' % c.pg)
            for db, (_, _, schema, extra) in DATABASES.items():
                say('  sqlverify --source "oracle://ORDAPP@127.0.0.1:%d/FREEPDB1" --target '
                    '"postgresql://postgres@127.0.0.1:%d/%s?schema=%s"%s --out %s --source-is-a-copy --target-is-a-copy' % (
                        c.ora_port, c.pg_port, db, schema, (' %s "%s"' % tuple(extra)) if extra else "",
                        db))
            say("remove them with: docker rm -f -v %s" % " ".join(c.created))
        else:
            c.remove()
        summary["total_seconds"] = round(time.time() - t0)
        say("total %d s" % summary["total_seconds"])
        with open(os.path.join(work, "run_summary.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=1)
    return code


if __name__ == "__main__":
    sys.exit(main())
