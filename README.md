# sqlverify

[![tests](https://github.com/relationaldev/sqlverify/actions/workflows/tests.yml/badge.svg)](https://github.com/relationaldev/sqlverify/actions/workflows/tests.yml)

> **Security notice (2026-12-31): update to 0.4.2.** Versions up to 0.4.1 can call code that acts outside the database or
> that no rollback takes back, on both copies, where the database holds something unusual (an own cast of an array, an
> own operator in an Oracle trigger, a view log with a trigger, a rule that writes), and can call a run clean that is not.
> Versions up to 0.4.0 do more harm: they can write and commit on a database they were told only to read, and print or
> store a password typed in the wrong place. Which code writes is told from its text, and that can miss. So the tool reads the
> catalogs only, and compares nothing, until you state with `--source-is-a-copy` and `--target-is-a-copy` that both
> databases are copies. Never state it of production, and read the list of objects left out before you rely on "Clean
> for sign-off". The notice and the full list, with what to do meanwhile:
> [`docs/KNOWN_ISSUES.md`](https://github.com/relationaldev/sqlverify/blob/main/docs/KNOWN_ISSUES.md).

When an application moves from one database engine to another, its views and stored functions are rewritten, by
hand or by a conversion tool, and are then trusted because they compile and the screens look right. They can still
return other values than before: Oracle reads an empty string as NULL, keeps more digits in a division and counts
days before 1582 in another calendar, and two sets of scripts maintained by hand drift apart. sqlverify finds these
differences by running every view and scalar function of the application on both engines, over the same rows, and
comparing what comes back. It also verifies a PostgreSQL major-version upgrade the same way, the old server against
the new one (16, 17 and 18 checked; Upgrades: PostgreSQL to PostgreSQL).

ADempiere, an open-source ERP application, keeps its views and functions as two sets of scripts, one for Oracle and
one for PostgreSQL, maintained by hand since 2006. On its demonstration data, 23 of the 132 views that return rows
differ between PostgreSQL and Oracle (19 in their values, 3 in how many rows they return, 1 in its column names),
and 17 of its 47 comparable functions return a different value
for at least one call; [`examples/adempiere`](https://github.com/relationaldev/sqlverify/blob/main/examples/adempiere/README.md)
reproduces this with one command on a machine with Docker, in about 5 minutes once the two container images are
present.

Two entries of that run's `report.md`:

```text
### c_invoice_linetax_v (view): DIFFERENT
1 rows differ (1 on the source only, 1 on the target only).
Cause (from the cause table, `oracle-number-division-digits`): NUMBER division keeps up to 38 significant digits (Oracle).
| row | column | source | target |
| 1 | DISCOUNT | 5.01539815222173339199296084469863616366 | 5.015398152221733392 |

### rv_c_invoiceline (view): DIFFERENT
25 rows differ (25 on the source only, 25 on the target only).
Cause (from the cause table, `oracle-empty-string-null-function-result`): a function returns NULL on Oracle and '' on PostgreSQL.
| row | column | source | target |
| 1 | PRODUCTATTRIBUTE | NULL | '' |
```

What it is and what it is not:

- **Views are verified**: the whole output of each view is read on both sides and compared row by row, as multisets,
  by rules written down in this README. A view that returns no row on the data you have tells nothing, and is
  reported so (`CANNOT TELL`).
- **Functions are tested, never certified**: each function is called with arguments from your data, the constants
  its source compares with, NULL, and values chosen by type (at least 40 calls where its parameters allow), and every
  call is listed in the report. A difference found is certain; "no difference" is not a proof. In the checks of this
  tool, a checker that made more calls kept finding more functions that differ
  ([`docs/FINDINGS.md`](https://github.com/relationaldev/sqlverify/blob/main/docs/FINDINGS.md)).
- It does not translate or create anything. Without the two options `--source-is-a-copy` and `--target-is-a-copy` it
  reads the catalogs and nothing else: no view, no function, no row of a table, on neither side. It then says what it
  would compare, and the command to go on with (Two copies, or the catalogs only, below).
- **Run it on two copies.** Once you have stated that both are copies, it reads the views and calls the functions. It
  looks in the texts for code that writes, commits, or acts outside the database, and leaves out what holds it and what
  it cannot read; each call runs in a transaction that is rolled back. This reading can miss such code. A copy is a
  server that may be changed or lost, cut off from mail, database links, jobs and other systems, never production. It
  writes the target's tables when asked to copy the rows first (`--copy-rows`). It names a likely cause where its
  cause table knows one ([`docs/CAUSES.md`](https://github.com/relationaldev/sqlverify/blob/main/docs/CAUSES.md)); many
  differences get none.
- **A third option for code that changes data.** Procedures, functions that change data and triggers are compared by
  what they do only with `--compare-effects`, which needs the two statements above. Then they are called on both sides,
  the source included (for a trigger: the same statements are run on its table on both sides), each call inside a
  transaction that is rolled back. Without the two statements the option stops the run (exit code 2) before anything
  connects. A routine is not called when the tool finds in what it reaches that it could end or leave that transaction
  (COMMIT, ROLLBACK, an autonomous transaction, DDL), run dynamic SQL or act outside the database; after every call the
  tool checks that its transaction is still the one in force and stops the whole run (exit code 2) if it is not. What a
  rollback does not undo, sequences, moves: the report lists every sequence that moved and that the account may see. See Procedures and functions that change data, and Triggers, below.

A sample report, from the Quickstart below, is in
[`docs/sample-report/`](https://github.com/relationaldev/sqlverify/blob/main/docs/sample-report/report.md). How the tool
was checked, including the checks it did not pass, is in
[`docs/HOW_IT_WAS_CHECKED.md`](https://github.com/relationaldev/sqlverify/blob/main/docs/HOW_IT_WAS_CHECKED.md).

## Install

Python 3.12 or later (`pyproject.toml` requires 3.12; this version was run on 3.13). In the commands below `python3`
must be such a Python: check with `python3 --version`, and if it is older, use the name of a newer one instead (for
example `python3.13`). The package is on the Python Package Index (https://pypi.org/project/sqlverify/):

```sh
python3 -m venv ~/sqlverify-venv
. ~/sqlverify-venv/bin/activate
pip install "sqlverify[postgres,oracle,mssql]"
sqlverify --version
```

The last line prints `sqlverify 0.4.2`. The virtual environment is made in `~/sqlverify-venv`. In the brackets, name
only the drivers you need: `[postgres,mssql]` is enough for the quickstart below, `[postgres,oracle]` for the two
examples, and `db2` adds ibm_db. In a new shell, activate the environment again with
`. ~/sqlverify-venv/bin/activate`.

The drivers are psycopg (PostgreSQL), python-oracledb in thin mode (Oracle; no Oracle client libraries needed) and
pymssql (SQL Server); ibm_db (Db2) downloads IBM's client driver when it installs.

These lines work as written in zsh (the macOS default) and in bash. Keep the double quotes around the package and its
brackets: zsh would otherwise read the brackets as a file pattern and stop with "no matches found". The lines carry no
comments, because an interactive zsh passes a `#` and the words after it to the command. No command block in this
README carries a comment, for the same reason.

The examples (`examples/`) and the tests (`tests/`) are not part of the installed package. They are in the repository
(and in the source archive on the package index); the examples below use a clone of it, named by `SQLVERIFY_HOME`:

```sh
git clone https://github.com/relationaldev/sqlverify.git "$HOME/sqlverify"
export SQLVERIFY_HOME="$HOME/sqlverify"
```

To run the tests, see `CONTRIBUTING.md`.

## Quickstart: AdventureWorks, SQL Server to PostgreSQL, in local containers

This runs Microsoft's AdventureWorks sample (SQL Server) against a community port of it to PostgreSQL. You need
Docker (the two containers used at most 1,788 MiB of memory together in the last run of these steps, sampled every
3 seconds with `docker stats`), Python 3.12 or later, `git`, `curl` and `openssl`. Every command below runs in
the folder `~/sqlverify-aw` made in step 1: the inputs, the install log and the report go there. On an
Apple-silicon Mac SQL Server runs under emulation (`--platform linux/amd64`), which works.

**1. The two inputs.** Microsoft's backup and the PostgreSQL port by Lorin Thwaits (MIT licence; the version this
quickstart was written against is commit `b474991`):

```sh
mkdir -p ~/sqlverify-aw && cd ~/sqlverify-aw
curl -L -o AdventureWorks2014.bak \
  https://github.com/Microsoft/sql-server-samples/releases/download/adventureworks/AdventureWorks2014.bak
git clone https://github.com/lorint/AdventureWorks-for-Postgres.git port
git -C port checkout b474991
```

**2. Names, ports and passwords for this session.** The ports are bound to 127.0.0.1 only; pick free ones. `P` is
the prefix of the container names.

```sh
export P=sqlverify-aw
export MSSQL_PORT=14330 PG_PORT=54320
export SQLVERIFY_SOURCE_PASSWORD="Aw_$(openssl rand -hex 10)"
export SQLVERIFY_TARGET_PASSWORD="$(openssl rand -hex 12)"
```

**3. SQL Server 2022 with AdventureWorks restored.**

```sh
docker run -d --name $P-mssql --platform linux/amd64 -e ACCEPT_EULA=Y -e MSSQL_PID=Developer \
  -e MSSQL_SA_PASSWORD="$SQLVERIFY_SOURCE_PASSWORD" -p 127.0.0.1:$MSSQL_PORT:1433 \
  -v $P-mssql-data:/var/opt/mssql -v "$PWD":/bak:ro mcr.microsoft.com/mssql/server:2022-latest
```

The first line below waits until the server accepts connections, which can take from a few seconds to more than a
minute (less than 7 seconds, the restore included, on an Apple-silicon Mac, under emulation, in the last run of these
steps); the second restores the
backup.

```sh
until docker exec $P-mssql /opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa \
      -P "$SQLVERIFY_SOURCE_PASSWORD" -Q "SELECT 1" >/dev/null 2>&1; do sleep 5; done
docker exec $P-mssql /opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa -P "$SQLVERIFY_SOURCE_PASSWORD" -Q \
  "RESTORE DATABASE AdventureWorks FROM DISK = '/bak/AdventureWorks2014.bak' WITH
   MOVE 'AdventureWorks2014_Data' TO '/var/opt/mssql/data/aw.mdf',
   MOVE 'AdventureWorks2014_Log' TO '/var/opt/mssql/data/aw_log.ldf', RECOVERY"
```

Running `sqlverify` with `--source "mssql://sa@..."` connects as the server's administrator, which is simplest
for a local sample. In this comparison the verifier only reads the source.

**4. PostgreSQL 17 with the port's tables and views.** The port's `install.sql` loads CSV files that this
quickstart does not make; its `\copy` steps fail with "No such file or directory" and its tables stay empty. That
is expected: step 6 copies SQL Server's rows into them.

```sh
docker run -d --name $P-pg -e POSTGRES_PASSWORD="$SQLVERIFY_TARGET_PASSWORD" -p 127.0.0.1:$PG_PORT:5432 \
  -v $P-pg-data:/var/lib/postgresql/data -v "$PWD/port":/port:ro postgres:17.12
until docker exec $P-pg pg_isready -U postgres >/dev/null 2>&1; do sleep 2; done; sleep 3
docker exec $P-pg psql -U postgres -c \
  "CREATE DATABASE adventureworks TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'"
docker exec -w /port $P-pg psql -U postgres -d adventureworks -q -f install.sql > install.log 2>&1
grep -c -i error install.log
```

The last line counts the lines of `install.log` that hold "error". Expected: dozens of "No such file or directory"
lines for the CSV files, and one foreign key error that the missing rows cause (68 in the last run of these steps: 67
and 1). `grep -i error install.log` shows
them.

**5. Install sqlverify** with the lines in Install above, in this same shell (the drivers `[postgres,mssql]`
are enough here); if you have followed Install already in this shell, the environment is active and this step is
done. The environment goes to `~/sqlverify-venv`, outside `~/sqlverify-aw`. Then come back to
`~/sqlverify-aw`:

```sh
cd ~/sqlverify-aw
```

**6. Run it.** One command: copy the rows, check them, compare the 20 views. The two options at its end state that
both databases are copies: these containers hold nothing but the sample.

```sh
S=person,humanresources,production,purchasing,sales
sqlverify --source "mssql://sa@127.0.0.1:$MSSQL_PORT/AdventureWorks?schema=$S" \
          --target "postgresql://postgres@127.0.0.1:$PG_PORT/adventureworks?schema=$S" \
          --copy-rows --out aw-report --source-is-a-copy --target-is-a-copy
echo "exit code $?"
```

The run takes about 40 seconds on a laptop (copying and checking the rows included). It writes
`~/sqlverify-aw/aw-report/report.md` and `~/sqlverify-aw/aw-report/report.json`, and prints these two lines (see Use
below for what the counts mean):

```text
sqlverify: Not clean for sign-off; 1 object was left out and is not covered: 20 views compared; 9 differ (7 with a named cause); 0 undefined on this data, 0 cannot tell; 1 left out; exit code 1; reports in aw-report
exit code 1
```

That is 20 views compared: 11 the same (`SAME ON n`), 7 that differ (`DIFFERENT`) and 2 of different shape
(`SHAPE`); 1 view is left out because it exists only on the target (`sales.vsalespersonsalesbyfiscalyearsdata`, a view
only the port has); exit code 1, because the port differs from SQL Server in 9 views. AdventureWorks has no scalar
function under the same name in these schemas on both, so only views are compared.

**7. Clean up.** The containers and their volumes (in the shell of step 2, where `P` is set; in a new shell, run
step 2's first line again before this one):

```sh
docker rm -f -v $P-mssql $P-pg && docker volume rm $P-mssql-data $P-pg-data
```

If you do not keep the environment:

```sh
deactivate
rm -rf ~/sqlverify-venv
```

## Reproduce the ADempiere result

`examples/adempiere/run_example.py` downloads ADempiere from its own public repository at a pinned commit (the
seed dumps and the application's scripts of functions, procedures and views for both engines; ADempiere is GPL-2.0
and none of it ships with this package), starts Oracle Database Free and PostgreSQL 17 in two local containers,
loads the application on both, runs `sqlverify --copy-rows --source-is-a-copy --target-is-a-copy`
on its views and functions, prints a summary and compares
every verdict with `examples/adempiere/expected.json`. It removes its containers and their volumes at the end.

Oracle Database Free is licensed by Oracle under its own terms; the script starts nothing until you state that you
accept them, with `--accept-oracle-license`. With the environment of Install active (it needs the drivers
`[postgres,oracle]`) and `SQLVERIFY_HOME` naming the clone of the repository (Install):

```sh
python3 "$SQLVERIFY_HOME/examples/adempiere/run_example.py" --workdir ~/sqlverify-adempiere --accept-oracle-license
```

What it needs and what it prints are in
[`examples/adempiere/README.md`](https://github.com/relationaldev/sqlverify/blob/main/examples/adempiere/README.md).

## Oracle packages under three naming conventions: the planted example

`examples/planted-orders/` is a small orders-and-invoices application written for this tool: on Oracle, 6 tables,
4 views, 5 standalone functions and 6 packages with 45 public functions; and its port to PostgreSQL in three
databases, one per naming convention of package functions (a schema per package; `package$function`; another schema
name, `package__function` and six objects renamed outright, paired by `mapping_renamed.toml`). Every difference
between the two sides was planted on purpose and is recorded in an answer key, `KEY.json`. `run_example.py` starts
Oracle Database Free and PostgreSQL 17 in two local containers, loads everything, runs sqlverify on each of the three
databases, scores each run against the key and compares every verdict with `expected.json` (with the same Oracle
licence flag as above):

```sh
python3 "$SQLVERIFY_HOME/examples/planted-orders/run_example.py" --workdir ~/sqlverify-planted --accept-oracle-license
```

What it shows, and what the tool does not find there, is in
[`examples/planted-orders/README.md`](https://github.com/relationaldev/sqlverify/blob/main/examples/planted-orders/README.md).

## What it reports

You have one application in two databases: the source (the engine you migrate from) and the target (the engine you
migrate to). sqlverify lists the views and the scalar functions that exist under the same name in both (or under
the names a mapping file pairs, and, for the functions of Oracle packages, under the names a conversion tool gives
them: see Oracle packages and names that differ, below), runs each on both over the same rows, and gives every
object one verdict:

| verdict | meaning |
|---|---|
| `SAME ON n` | a view: every one of its n rows agreed |
| `NO DIFFERENCE IN n CALLS` | a function, or a routine compared by its effects, its outputs or its rows (the entry's `compared_by` says which; procedures and functions that change data only with `--compare-effects`): no difference was found in the n calls made (each returned the same value on both sides, or, for a routine compared by its effects, had the same OUT values, result, returned rows and rows inserted, updated and deleted, or raised an error on both). The report lists every call. The function or routine is not shown to be the same: other arguments may still differ |
| `DIFFERENT` | both ran, with the same number of rows and columns, and at least one value differs |
| `SHAPE` | both ran, and the number of rows, the number of columns, the column names, or a column type that cannot hold the same value (a number against a text) differ |
| `ERROR ON ONE SIDE` | one side raised an error where the other returned a result: a view read, or, for a function, a procedure or a trigger's statement, at least one call or statement that failed on one side only while none differed otherwise. A call after which one server closed the connection twice (the second time in a new session) counts as an error on that side |
| `UNDEFINED ON THIS DATA` | one side's own result changed when run again, or when run with another plan, on the same rows (the clock, a random value, an order the text leaves open). For a view, the columns that changed are set aside and named, and the other columns agree; when they do not, the view is `DIFFERENT` (or `SHAPE`) instead, with the set-aside columns named |
| `CANNOT TELL` | nothing to compare, with the reason: both sides failed (for a routine: every call failed on both sides, and the reason gives the commonest error of each side; for a trigger's table and event: every statement failed on both sides, and the run is not clean for sign-off, except for a partition whose triggers are the server's copies of those that its parent table compares), the calls or the read ran out of time, neither side returned a row, no call could be made (every argument tuple holds a value that does not fit a parameter), both sides returned more than 100000 rows, the source's result is longer than its SQL returns, or (a trigger's table) the table has no row. Neither a difference nor an agreement |
| `NO DIFFERENCE IN n STATEMENTS` | a table and an event (insert, update or delete) compared by its triggers (only with `--compare-effects`): no difference was found in the n statements run on both sides (the same rows changed, in that table and in every table the triggers write, and the same errors). The triggers are not shown to do the same: other rows and values may still differ |
| `ONE SIDE ONLY` | a table and an event whose triggers exist on one side only (none of the other side fires on the event; only with `--compare-effects`): a difference by itself, whatever the statements showed, which the entry also gives |
| `NO ERROR ON ONE SIDE IN n CALLS` | such a routine whose calls showed nothing but whether they raised an error: no call changed a row or handed back a value or rows, on either side, so only errors were compared, and none was raised on one side only. Weaker than `NO DIFFERENCE IN n CALLS`: what the routine does otherwise was not observed (the package variables it sets, named in its reason, are not compared). Counted with the objects with no difference found |
| `DIFFERENT EFFECTS` | such a routine: at least one call did something else on the two sides (an OUT value, returned rows, a changed row, a row written on one side only, a write to another table); such a table and event: at least one statement did, or failed on both sides with errors of different classes ("a different error", Triggers below). Calls that failed on one side only are counted in its reason too |

For every object that differs, is undefined or cannot be told, the report gives the evidence (the rows found on one side only, or the calls
and the two results) and, where its cause table knows one, a likely cause. For a routine compared by its effects,
outputs or rows, and for a trigger's table and event, only the five rules of the cause table that read such evidence
apply: a text of multi-byte characters refused by a size counted in bytes on Oracle and taken by a size counted in
characters on PostgreSQL (`oracle-byte-length-multibyte-text`), a number rounded to a declared scale on one side
only (`port-numeric-scale-rounds-one-side`), a number beyond what Oracle's `NUMBER` holds
(`oracle-number-range-edges`), the digits of a division shown by a number of long decimals
(`oracle-number-division-digits`), and a key checked row by row on PostgreSQL (`pg-unique-key-checked-row-by-row`);
see `docs/CAUSES.md`.

Views are verified: the whole output of each view is compared, row by row. Functions are tested, never certified:
every call made is listed, the optional model mode (below) looks harder, and a function with no difference in its
calls can still differ on arguments no one tried.

Engines: Oracle, SQL Server and PostgreSQL, as source or target, and Db2 as a source. What was run:

- on real estates (three open-source applications with their demonstration data): Oracle AI Database 26ai Free to
  PostgreSQL 17.12 on two estates, and SQL Server 2022 to PostgreSQL 17.12 on one;
- only on a small example of its own: Db2 12.1 as a source, to PostgreSQL;
- Oracle packages and the mapping file, Oracle AI Database 26ai Free to PostgreSQL 17.12, on two estates: four
  open-source PL/SQL libraries converted by Ora2Pg 25.0 at its default settings (a schema per package; see
  `docs/FINDINGS.md`), and the planted estate of `examples/planted-orders/`, an application written for the purpose
  whose port is under three naming conventions (a schema per package, `package$function`, and another schema with
  `package__function` and renames given by a mapping file); and on the small examples of the tests;
- PostgreSQL to PostgreSQL (upgrade mode), 16.16, 17.12 and 18.7, each pair of versions, on two estates: a test
  application written for the purpose with differences planted in it, and three open-source PostgreSQL libraries
  (Pagila 3.1.0, temporal_tables, pgmq); see `docs/HOW_IT_WAS_CHECKED.md`;
- PostgreSQL as a source with another engine as the target, and Oracle or SQL Server as a target, are implemented but
  were not run on any estate or example.

## What it does not do

- It does not translate anything and does not create objects. Both databases must already hold the migrated views
  and functions.
- It compares only what runs on the rows you have. A view that returns no row tells nothing (`CANNOT TELL`); a
  function is called with arguments taken from your data, the constants its own source compares its parameters
  with, and values chosen by the parameter's type (see How functions are called), not with every possible argument.
- Functions: without `--compare-effects`, only functions in whose source, on both sides, the tool finds nothing that
  changes data: scalar functions called from SQL, functions that only PL/SQL can call (an OUT or IN OUT
  parameter, a cursor, a BOOLEAN on an Oracle server without SQL BOOLEAN) and functions that return rows (table
  functions; see Procedures and functions that change data). Functions
  that write (INSERT, UPDATE, DELETE, MERGE, COMMIT, sequences, DDL) or run dynamic SQL are left out and listed;
  with `--compare-effects`, those that only INSERT, UPDATE, DELETE, MERGE or take a sequence
  value are compared by their effects.
  On an Oracle source the rule is default deny: a function that reaches, directly or through any routine it calls,
  code whose effect the verifier cannot read (an Oracle-supplied routine that is not on the list in Oracle-supplied
  code below, a schema that is not read, a database link, a wrapped body) is left out and listed with the routine
  and its package named. Leaving a function out is the safe choice: it is not called. On a PostgreSQL target,
  routines whose effect outlives a rollback (`dblink`, `lo_import` and `lo_export`, session-level advisory locks,
  `pg_terminate_backend` and the like) leave a function out too, and so does code that is not read: a routine of a
  schema that the target URL does not name, a routine written in another language than SQL and PL/pgSQL, a routine of
  an extension or of PostgreSQL itself that is neither on the list of harmless routines nor declared to change
  nothing (`IMMUTABLE`, `STABLE`; of an extension that counts for its compiled code only, the rest is judged by its text). When your functions use helpers in a schema of their own, name it too
  (`?schema=app,util`): its routines are then read and followed. A view of the target that reaches such code, takes a
  sequence's value or leaves the transaction is not read. A function that reads a foreign table is left out, since the
  read reaches another server. What the reader cannot place leaves the function out, with
  the place named: a statement or a called name of PostgreSQL that it does not know, a character outside ASCII that is
  no letter in the code of the other engines. On a PostgreSQL source (upgrade mode) every call and
  read runs in a read-only transaction that is rolled back, and the rule is default deny again: what a read-only
  transaction does not stop, and any PostgreSQL-supplied routine not on the list, leaves a function or view out
  (Upgrades: PostgreSQL to PostgreSQL).
  Functions that read the engine's own catalog (Oracle's dictionary views such as `USER_CONSTRAINTS` or `V$SESSION`,
  PostgreSQL's catalog relations such as `pg_class` and the views of `information_schema`, SQL Server's `sys` and
  `INFORMATION_SCHEMA`, Db2's `SYSCAT` and `SYSIBM`) are left out as not comparable, with the catalog named: two
  engines never hold their catalogs alike. A name merely qualified with `pg_catalog` (`OPERATOR(pg_catalog.||)`,
  `pg_catalog.upper`) reads no catalog.
  Stored procedures and triggers are compared only with `--compare-effects`.
- Packages: only Oracle packages are read, and of them only the routines their specifications declare are
  compared. Their procedures are compared only with `--compare-effects`; their private routines (defined in
  the body only), functions that take or return a record or a collection declared in a package, and functions that
  take a collection or object of a SQL type created with `CREATE TYPE` (not one value) are listed with the reason,
  not compared. Db2 modules and the routines of other engines' packages are not read.
- Names: a pair of objects is found by the same name, by a rule for the functions of Oracle packages, or by a pair
  the mapping file gives. Columns are not mapped: a column renamed on the target still makes its table's stored
  columns differ and its view `SHAPE`.
- It cannot promise that nothing is written. What it may call is decided from the texts, and a rule read from a text
  can be wrong; what an autonomous transaction, a job, a message or another server received, no rollback takes back.
  This is why nothing but the catalogs is read before you state that both databases are copies. It means to change no
  data on the source without `--compare-effects`, and on the target only with `--copy-rows`, and only in a PostgreSQL
  target (copying into Oracle or SQL Server is not in this version). An account that may read the application's tables
  and execute its functions but not change them (no INSERT, UPDATE, DELETE or other write privilege on them) limits the
  harm further, but not that of a function that runs with its owner's rights. On Oracle such an account does not see the text of the helpers, package bodies and types
  behind the functions it may execute: a function that uses one is left out with that reason, and to have them read
  the account needs `GRANT DEBUG ANY PROCEDURE ON SCHEMA app TO account` (Oracle Database 23ai and later; before that
  the system privilege `DEBUG ANY PROCEDURE`, which holds for every schema). An account with `DEBUG` on single
  packages and types needs `GRANT READ ON SYS.DBA_OBJECTS TO account` besides: Oracle does not show it what their
  bodies use. With `--compare-effects` an account with `DEBUG ANY PROCEDURE` needs it too where a trigger's SQL calls a
  function (Oracle does not say whether the name is an operator of the application), and `GRANT READ` on
  `SYS.DBA_TRIGGERS` and `SYS.DBA_IND_EXPRESSIONS` where a table carries a materialized view log (on
  `SYS.DBA_MVIEW_LOGS` when it cannot see the log), and on `SYS.DBA_SOURCE_AE` where the database has more than one
  edition: without them the routines that write these tables are left out.
- With `--compare-effects` it writes on both sides, inside transactions it rolls back. Every call is rolled back and guarded, but a sequence moves for good, and a routine whose text the rules misread
  could do what a rollback does not undo (see Known limits).
- A change of type whose values agree (Oracle `NUMBER` against PostgreSQL `integer`) is a note, not a verdict.
- The undefined-result test changes plans with session settings and query hints; it does not reorder rows on disk,
  so a result that depends only on the physical order of rows can go unnoticed.
- Causes are matched by rules on the evidence and the two object texts. A named cause is a likely explanation,
  not a proof; many differences (two scripts that simply say different things) get no cause.
- Every row of a view is read into memory on both sides. Views of many millions of rows need memory to match.
- No cloud service is used, unless you turn on the model mode with the Anthropic API proposer (below). It runs on a
  laptop against local containers or any server it can reach.
- An acceptance file changes what counts, never what is compared: an accepted object is still compared, keeps its
  evidence and is listed in its own section. A tolerance rule changes no strict reading: both readings are reported.
  There are four rules and no others (no absolute tolerance, no case-insensitive text, no rule per column); they
  apply to the results of views and functions only, not to the check of the tables (Same rows first) and not to the
  test of whether one side's own result changes between two reads.
- It keeps no history of its own: the comparison with the last run reads the `report.json` you give it, and nothing
  else.

## Use

The passwords are read from the environment, never from the URL. Replace the text in the single quotes with each
password; the single quotes make a shell take a `!`, a `$` or a blank in a password as written (a single quote
inside a password is written `'\''`). In a URL a sign such as `@`, `:`, `/` or a blank inside a name is written as
`%40`, `%3A`, `%2F` or `%20`. Write every option in full: a shortened name is refused.

```sh
export SQLVERIFY_SOURCE_PASSWORD='the source password'
export SQLVERIFY_TARGET_PASSWORD='the target password'
sqlverify --source "oracle://APP@127.0.0.1:1521/FREEPDB1" \
          --target "postgresql://app@127.0.0.1:5432/app?schema=app" \
          --out report/ --source-is-a-copy --target-is-a-copy
```

Give the last two options only when they are true. Without them the same command reads the catalogs of both databases
and says what it would compare (Two copies, or the catalogs only, below).

URLs: `oracle://USER@HOST:PORT/SERVICE`, `mssql://USER@HOST:PORT/DATABASE`, `postgresql://USER@HOST:PORT/DATABASE`,
`db2://USER@HOST:PORT/DATABASE`. `postgres://` and `sqlserver://` are accepted as other spellings. The reports name
each side by its engine, not by the spelling you typed: a target given as `postgresql://app@...` is written
`postgres://app@...` in `report.md` and `report.json` (the password never appears).
Add `?schema=a,b` to choose the schemas (default: Oracle the user's own schema; SQL Server and PostgreSQL every
schema that holds a table, view or function). When both sides name more than one schema, objects are paired by
schema and name; otherwise by name alone. Names are compared ignoring case. Keep a URL that holds `?` in double
quotes, as above: zsh would otherwise read the `?` as a file pattern.

| option | what |
|---|---|
| `--source URL`, `--target URL` | the two databases (both required); a PostgreSQL source with a PostgreSQL target is an upgrade comparison (Upgrades: PostgreSQL to PostgreSQL, below) |
| `--source-is-a-copy`, `--target-is-a-copy` | state that the source, and that the target, is a copy: a server that may be changed or lost, cut off from mail, database links, jobs and other systems, never production. Without both, only the catalogs are read, nothing is compared, and the exit code is 2 (Two copies, or the catalogs only, below) |
| `--out DIR` | where `report.md` and `report.json` are written (required; made if missing) |
| `--copy-rows` | first empty the target's tables and copy every table's rows from the source (PostgreSQL target only); needs the two statements that both sides are copies; stops before it changes anything when a table to be copied has a trigger set to `ENABLE ALWAYS`, or when another table inherits from one that is to be copied |
| `--objects views,functions` | what to compare: `views`, `functions`, `procedures`, `triggers` (default views and functions; with `--compare-effects` also procedures and triggers, which need it) |
| `--only REGEX`, `--exclude REGEX` | choose objects by name (repeatable) |
| `--call-timeout 30`, `--statement-timeout 120` | seconds per call (of a function, procedure or trigger statement) and per view read; a routine 3 of whose calls reach the call timeout gets no further call (When calls keep running out of time, below); on a PostgreSQL side, source or target, with any other engine, `--statement-timeout` is also the session's `statement_timeout` |
| `--plan-only` | connect, read both catalogs, pair the objects and make sure of the rows; compare nothing and call nothing; `report.md`, which lists every pair (source object, target object, how it was found; a standalone procedure with whether it would be compared, which needs `--compare-effects`), the objects left without a counterpart and the mapping file's entries, is printed and the exit code is 0. It reads every row of the tables both sides hold, and needs no other option |
| `--mapping FILE` | a mapping file (TOML) of names that differ between the two sides (see Names that differ, below) |
| `--package-naming auto` | how the target names the functions of Oracle packages: `schema`, `dollar`, `underscore`, `double-underscore`, or `auto` (default: detected per package) |
| `--time-zone UTC` | the session time zone set on both sides before anything is read or called: `UTC` (default), an offset (`+05:30`; a negative one written with an equals sign, `--time-zone=-05:00`, so that it is not taken for an option) or a region name (`Europe/Paris`) that both engines know; recorded in both reports |
| `--accept FILE` | an acceptance file (TOML): the differences accepted, each with a reason and who accepted it, and the tolerance rules (see Accepting differences and signing off); with `--plan-only` the file is only checked |
| `--previous REPORT` | the `report.json` of an earlier run: the report gains the section Since the last run |
| `--exit-on-new` | the exit code is 1 only for a difference that is new or changed since the previous report (`--previous` or `--recheck`) and is not accepted |
| `--recheck REPORT` | run only the objects that were not in agreement in that `report.json`; it is also the previous report unless `--previous` names another |
| `--write-acceptance FILE` | after the run, write an acceptance file with one entry per difference not accepted, each with an empty reason; FILE must not exist |
| `--compare-effects` | also compare procedures, functions that change data and triggers, by their effects: every call or statement runs on both sides inside a transaction that is rolled back (needs `--source-is-a-copy` and `--target-is-a-copy`; see Procedures and functions that change data, and Triggers) |
| `--effects-max-rows 100000` | with `--compare-effects`: a table of more than this many rows is not read before and after each call, and every routine that can write it is left out, with the reason |
| `--source-password-env`, `--target-password-env` | other environment variable names for the passwords |
| `--verbose`, `-v` | log messages at level INFO on standard error |
| `--version` | prints `sqlverify 0.4.2` and stops |

The options of the model mode are listed in Model mode below.

When the run ends, one line is printed, for example:

```text
sqlverify: 12 views, 3 functions compared; 2 differ (1 with a named cause); 1 undefined on this data, 1 cannot tell; 0 left out; exit code 1; reports in out
```

When objects were left out, the result says nothing about them, and the line begins with that: `sqlverify: Clean for
sign-off for the 12 objects compared; 23 objects were left out and are not covered: 12 views compared; ...`. The report's
sign-off summary begins with the same sentence, and `exit_code_meaning` in `report.json` gives the number too. Neither
`clean` nor the exit code changes by it.

"compared" counts the objects run on both sides. "differ" counts the objects `DIFFERENT`, `SHAPE`, `ERROR ON ONE
SIDE`, `DIFFERENT EFFECTS` or `ONE SIDE ONLY` (the ones that make the exit code 1), and "with a named cause" how many of them have a cause from the cause
table. The objects `UNDEFINED ON THIS DATA` and `CANNOT TELL` are counted apart: they are neither differences nor
agreements. "left out" counts the objects listed in the report's Left out section. After the count of objects that
differ come, when not zero, how many of them differ only in calls at the edges of the number types and how many only
in calls that pass an empty string (When numbers reach the edges of the number types; Text, NULL and the empty
string), for example `37 differ (20 with a named cause; 3 only at number edges; 1 only with an empty string)`; the
report's Result says the same.

With `--accept` the line also says how many of the objects that differ are accepted and how many are not, and, when
the file states tolerance rules, how many objects agree only under them; with `--previous` or `--recheck`, how many
objects are new, changed and fixed since the last run (see Since the last run, below):

```text
sqlverify: Not clean for sign-off; 1 object was left out and is not covered: 16 views, 8 functions compared; 10 differ (1 with a named cause); 2 accepted, 8 not accepted; 7 agree only under the rules; since the last run: 2 new, 3 changed, 2 fixed; 3 undefined on this data, 0 cannot tell; 1 left out; exit code 1; reports in run2
```

Exit codes:

| exit code | without `--exit-on-new` | with `--exit-on-new` |
|---|---|---|
| **0** | something was compared (a table's rows or an object; an object that `CANNOT TELL` is not compared, nor is an empty table) and no object differs (`DIFFERENT`, `SHAPE`, `ERROR ON ONE SIDE`, `DIFFERENT EFFECTS` or `ONE SIDE ONLY`, under the tolerance rules in force) unless an entry of the acceptance file accepts it | something was compared, and no object that differs and is not accepted is NEW, CHANGED or APPEARED since the previous report |
| **1** | at least one object differs and no entry accepts it | at least one object differs, is not accepted, and is NEW, CHANGED or APPEARED since the previous report |
| **2** | nothing was compared (the reports are written and say so; always so without `--source-is-a-copy` and `--target-is-a-copy`), or the run could not be made: a connection failed, the two URLs lead to one database and read the same schema in it, a wrong argument or combination of options (`--compare-effects` or `--copy-rows` without `--source-is-a-copy` and `--target-is-a-copy`), the guard stopped the run (a routine left the transaction the tool opened), an acceptance file, mapping file or previous report that cannot be used, an unexpected error | the same |

Without `--accept` no object is accepted and no rule is in force, so the exit code is that of version 0.1.0: 1 when
an object differs. `UNDEFINED ON THIS DATA` and `CANNOT TELL` never make the exit code 1; read them in the report.
A `--recheck` of a report in which nothing is left to recheck runs no object and ends with 0; it says so, and it is not
clean for sign-off.
An entry of the acceptance file that no longer fits (below) accepts nothing.

### Two copies, or the catalogs only

Without **both** `--source-is-a-copy` and `--target-is-a-copy` the tool reads the catalogs of the two databases and
nothing else: no view, no function and no row of a table, on neither side. It pairs the objects, reads their texts,
writes the two reports, and prints

- how many objects of each kind it would compare, and of how many tables it would read the rows for that;
- how many it would leave out, each with its reason in the report;
- that nothing was compared, which of the two statements is missing, and the exact command to go on with.

Such a run is not clean for sign-off and ends with exit code 2.

The two options are statements about your databases that the tool cannot check. **A copy** is a server that may be
changed or lost, cut off from mail, database links, jobs and other systems, never production. State it of each side only
when it is true of it.

Why this is asked: once both are stated, views are read and functions are called, some of them many times. Before that
the tool reads their texts, and the texts of what they reach, and looks for what would act beyond the call: statements
that change rows, `COMMIT`, autonomous transactions, DDL, sequences, dynamic SQL, routines that act outside the
database, code it cannot see or does not know, and on PostgreSQL code that runs without a call by its name. What holds
one of these, or cannot be read, is left out with the reason. This reading can miss: SQL and its procedural languages
have more forms than any reader of texts knows, and `docs/KNOWN_ISSUES.md` lists those known to be missed. On a copy that is cut
off, what was missed does no harm. In production it could.

What remains without the two statements: connecting is itself an event of the server. A trigger `AFTER LOGON` (Oracle) or
an event trigger on `login` (PostgreSQL 17 and later) runs then, as for any client; and a trigger `AFTER SERVERERROR`
(Oracle) runs when the server refuses the tool a catalog view. `--plan-only` is not such a run: it reads the rows of the
tables that both sides hold, and with them row policies and virtual columns, but no view and no function.

### Same rows first

A comparison means something only over the same rows. Before comparing, sqlverify checks every table present on
both sides: the row count and a checksum of all rows (read through the drivers, exact numbers by value, a date as
its midnight), over the columns both hold. A table whose stored columns differ, or whose rows differ, is listed,
and every view and function that reads it (through other views and functions, from the engines' dependency
catalogs and the functions' texts) is left out with that reason. With `--copy-rows` the rows are first copied from
the source (triggers and foreign keys not fired while loading), then checked the same way. For that the target account
must be a superuser or, on PostgreSQL 15 and later, hold `SET` on the parameter `session_replication_role`.

### How functions are called

A function is compared when it exists on both sides with the same number of parameters, returns one value, and its
source on both sides holds nothing the tool knows to change data. Its argument tuples come from the places the application calls it (views and
other code, with column arguments), else from columns whose names match the parameters' names (at most 50 tuples).
Then each parameter is given, in turn, these values:

- up to three of its values from those tuples, and for a date the earliest and the latest value of its column (else
  of every date column of the tables held identically);
- every constant that the function's source, on either side, compares the parameter with (`p = 'Y'`, `p IN (...)`,
  `p > 0`, `CASE p WHEN ...`, `DECODE(p, ...)`, also through `NVL(p, ...)` or `UPPER(p)`); a number also one below and
  one above;
- on an Oracle source, a package constant takes the place of a literal in these rules and in the derived calls below:
  a constant whose declared value is one literal (a text, a number, or a `DATE` or `TIMESTAMP` literal; not an
  expression) of the function's own package, named unqualified, or of any package read, named `PACKAGE.NAME`, is read
  as that literal. `IF p_direction IN (g_dir_west, g_dir_south)` gives the constants' values as `IN ('W', 'S')` would.
  The same bounds apply as to literals (at most 12 values a parameter, at most 6 pieces of text a function). The
  constants beyond these 12, and every other literal of the two texts that a parameter can take (a text may compare
  it through a variable, a nested call or an array), are tried after all other calls (The limits of one routine);
- NULL;
- by its type: a number 1, 0, -1, 0.5, 1000000, 2147483647 and 123.4567890123456789012345678 (and 999999937 for a
  name ending in "id"); a text an empty string, a single blank, its first value followed by three blanks, a string
  of 300 characters and `NOWHERE-ID`; a date 2021-06-15 13:45:30 (a time of day), 2021-06-15 (midnight), 2021-01-31
  (a month end), 2024-02-29, 1850-06-15 and 2999-12-31 23:59:59; a boolean true and false (and NULL);
- when the target parameter is an integer type narrower than the source parameter's type (a `NUMBER` that became
  `bigint` or `integer`, a `bigint` that became `integer`), the smallest and the largest value of the target's type
  (for `bigint` -9223372036854775808 and 9223372036854775807): two values per such parameter, which fit both sides.
  An integer type that holds the same values on both sides (`PLS_INTEGER` and `integer`) gets none;
- when the function's text, on either side, hands a text parameter (a `VARCHAR2`, `CLOB`, `text`, ...) to an XML
  parser or constructor (`XMLTYPE(p)`, `XMLTYPE.CREATEXML(p)`, `XMLPARSE(DOCUMENT p)` or `CONTENT p`, `p::xml`,
  `CAST(p AS xml)` or `AS XMLTYPE`, `xml_is_well_formed(p)`; `sources.xml_parsed`), three small well-formed
  documents, in this order: `<a/>`, `<a>1</a>` and `<r k="v"><a>1</a><b>2</b></r>` (a root with two children and an
  attribute; `functions.XML_DOCS`). Without them such a function is called only with values that are not XML, fails on
  both sides on every call, and cannot be told. They are fixed values of the tool; the function's notes name the
  parameters;
- for a number, within the derived calls below: numbers inside the ranges its texts compare it with, at one decimal
  more than a declared scale, and with 20 and 30 decimals (When numbers have a scale); and numbers at the edges of the
  engines' number types (When numbers reach the edges of the number types).

Then, beyond the limits below, further calls are derived, in a fixed order, each derived source with calls of its own
(the derived sources, below: the values built around the texts' literals and the days of the data here; text at
declared or boundary lengths; numbers inside ranges, at a declared scale or with long decimals; numbers at the edges
of the number types): for a function at most 60 calls a source (`functions.MAX_PER_SOURCE_FUNCTION`, the bound the
sources shared before each had its own), never taken from another source:

- for a text parameter, from the function's own text on either side: every string literal it uses to search, split,
  compare or replace (an argument of `INSTR`, `SUBSTR`, `REPLACE`, `TRANSLATE`, a `REGEXP_` function, `STRPOS`,
  `POSITION`, `SPLIT_PART`, `TRIM` and the like, next to a comparison or `LIKE`, or in a concatenation; a `LIKE`
  pattern gives the pieces between its wildcards, a regular expression those between its metacharacters), at most
  6 pieces of 1 to 20 characters. Each piece is passed alone, at the start, at the end, in the middle and twice (for
  `'@'`: `'@'`, `'a@'`, `'@a'`, `'a@b'`, `'a@b@c'`). When the text wraps one text parameter in literals and searches
  with the result (`INSTR(p_text, '<' || p_tag || '>')`), pairs are called in which the other text parameter holds
  the first one's value so wrapped (`'b'` and `'<b>no</b>'`, `'<b>'`, `'x<b>y'`);
- for a date parameter, days of the data: the earliest and the latest above and up to 4 more (from its matched
  column, else one from each date column of the tables held identically, those the function's texts name first, in
  a fixed pseudo-random order), each as it stands and at midnight; when every one of them is at midnight, also the
  first at 12:30:00.

No call passes an argument that does not fit its parameter on either side as it is: a fraction or a number out of
range for an integer type (PostgreSQL `smallint`, `integer`, `bigint`; Oracle `PLS_INTEGER`, `BINARY_INTEGER`,
`NATURAL`, `POSITIVE`, `SIMPLE_INTEGER`: a fraction given to one arrives as a whole number), a text that is not a number for a numeric
type, or any value that PostgreSQL's own `CAST` refuses for another type (tried once on the target, rolled back). Such
a call is not made: it is listed with the outcome `not_fit`, is not counted as a difference, and the function is
judged on the calls whose arguments fit both sides. A narrowing by the port, a value the source parameter takes and
the target parameter refuses, is reported once per parameter, in the report's section Arguments that do not fit a
parameter (for example: the source parameter takes `NUMBER`, the target parameter takes `bigint`, so a fraction
cannot be passed to the target). A value that neither side takes (a fraction or 2147483648 for a `BINARY_INTEGER` that
became `integer`: both hold the same whole numbers), or that only the source refuses, is no narrowing: its calls are
listed as not made, and no note is written.

A date or timestamp argument is passed only when both engines, given the literal the verifier writes for their
parameter, hand back the same instant (each engine is asked once per type and value, in a rolled-back statement).
Oracle's calendar has no 5 to 14 October 1582 and reads 1582-10-10 as 1582-10-15; an Oracle `DATE` keeps no fraction
of a second; a PostgreSQL `date` keeps no time of day. Such a call is not made either (outcome `not_fit`): the two
functions would not receive the same value. The last is a narrowing by the port (an Oracle `DATE` that became a
PostgreSQL `date` takes no time of day) and is reported as one; the others are not.

No call passes a number of more than 38 significant digits: Oracle would receive it rounded and PostgreSQL exact, so
the two engines would be called with different values. Such a call is not made, and the function's notes say how many.
A number beyond what a parameter's type holds on either side (on Oracle 1E126 or more, or below 1E-130 other than
zero) is not passed either: outcome `not_fit`, "more than the source's number type holds" or "less than the source's
number type holds" (When numbers reach the edges of the number types).

When these values make at most 200 combinations, every combination is called. Otherwise each parameter takes each
of its values while the others keep the values of the first tuple (and of the next tuples while fewer than 40 calls
are made), plus the calls in which every parameter takes the same kind of value at once (all NULL, all empty strings
and zeros, ...). While a function has fewer than 40 calls, each parameter in turn takes further values of its type
(more numbers, texts and dates of the same sorts). A function gets at least 40 calls where its parameters allow (a
function without parameters gets one), and at most 240, plus at most 60 from each of the five derived sources (above:
at most 540 calls in all); calls not made because
an argument does not fit are not counted in these limits. Every call runs
inside a transaction that is rolled back right after the fetch, with a time limit, and is made twice; a function
whose result changes between the two calls is `UNDEFINED ON THIS DATA`, unless a call shows a stable difference: both
of its reads show an error on the same one side only, or NULL on the same one side only, the other side returning a
value (not NULL) both times, whatever that value is. Such a call is a difference (error on one side, or a value that
differs) whatever else varies, and the function is `ERROR ON ONE SIDE` or `DIFFERENT` on those calls alone, its
reason ending with a note that its values are otherwise not repeatable (`not_repeatable` in `report.json`; each
such call carries `stable_difference`). The calls whose values merely changed are not counted either way. The second call of each tuple is made after
the first pass over all of the function's tuples; for a function whose text reaches a clock or a random value (see
Objects that reach a clock or a random value, below) the second pass starts more than one second after the first
ended. A call in which one side fails because its
character result is longer than its SQL returns, while the other side returns that longer value, is made again on
that side, both reads, from a PL/SQL block of the tool's own, where a `VARCHAR2` result of up to 32767 bytes comes
back, and then compared (the call is marked `through_plsql` in `report.json`, and its statement is the block): Oracle,
called from SQL, raises ORA-06502 at the function's `RETURN` for a `VARCHAR2` of more than 4000 bytes (32767 under
`MAX_STRING_SIZE = EXTENDED`, read on connecting). The verifier tells this from an overflow inside the function by
the line of Oracle's error stack: only an error raised at a line of the function's own text that holds `RETURN`
counts. Only when the block fails the same way (a result of more than 32767 bytes) is the call set aside (outcome
`too_long`) and not compared. A function judged on its other calls says how many were set aside; when no other call
can be judged it is `CANNOT TELL`, with the reason "the source's result is longer than its SQL returns". The report lists every call
made, for every function, with both results. After the calls every table is checked again on both sides, and the report says whether
any changed.

### When calls keep running out of time

Every call has the time limit `--call-timeout` (30 seconds by default); a call that reaches it is not a result and is
not counted either way (outcome `limit`). A routine whose calls are slow for some arguments (a loop over a large
"window" value) would otherwise wait out the limit on every such call, on both sides, and hold up the run. So when the
calls of one routine have run out of time 3 times (`timeouts.TIMEOUTS_TO_STOP`, a constant, not an option), on either
side, counted together, no further call is made to that routine in the run: neither the calls left in the first pass,
nor the second runs, nor the calls through PL/SQL, nor the calls the model mode proposes (a function stopped is not
sent to the proposer). This holds for functions, for procedures and functions compared by their effects, outputs or
rows (cursor routines and table functions among them), and for the statements of a table and event compared by its
triggers. A call that ran out of time on one side and was then not made on the other has the outcome `limit`. Only a
time limit counts: a lost connection is a limit too, and does not.

The calls not made are listed with the outcome `not_made_time_limit` (each side shown as not called), counted in the
routine's record (`calls_not_made_time_limit` in `report.json`: the calls not made, the calls that ran out of time,
the second runs not made, the limit and why) and in its reason, for example "10 calls: 10 returned the same value on
both sides, 0 raised an error on both sides; 2 more reached the time limit and are not counted; 28 more were not made:
3 calls ran out of time (--call-timeout 2 s), so no further call was made; the second runs of 20 made once were not
made either". The verdict rests on the calls that were made, as without the stop; the calls made only once were not
read a second time, so a value that changes between two reads may not be seen. When no call could be compared because
the calls ran out of time, the routine is `CANNOT TELL`, with the reason "the calls ran out of time: 2 reached the time
limit on one side or both (--call-timeout 30 s) and 38 more were not made". The verbose log line of the routine ends
with `stopped=after 3 time limits, 38 calls not made`, and the run's summary counts the routines stopped
(`summary.routines_stopped_time_limit`, `summary.calls_not_made_time_limit`, and a line under Result in `report.md`).

The calls of a routine are made in turns over the sources of their values (from the data, the data's days, built
around a literal of the texts, the fixed values of the tool; `functions.in_turns`), one of each source at a time, and
listed in the order they were built; the statements of a table and event in turns over their kinds. So the first
calls made, before any stop, are spread over the sources: slow values of one source (the tool's large numbers, say)
cannot use up the 3 time limits before the values of the data are tried. A timed-out call leaves the session usable
for the next one (on Oracle, python-oracledb's thin mode interrupts the call and keeps the session; on PostgreSQL the
statement is cancelled and the transaction rolled back), and, compared by its effects, leaves nothing behind: the run
is rolled back and the guard checks its transaction as for any call.

### When the server closes the connection

When a call ends because one server closed the connection (an internal error that ends the session, a terminated
session), the engine opens a new session, as before, and the tool makes that same call once more on that side in it
(the server rolled the dead session's transaction back, so nothing of the lost call remains; compared by its effects,
the guard and the rollback hold as for any call). Closed again: the call failed on that side, with the error "the
server closed the connection during the call, twice (the second time in a new session): " and the driver's message;
it counts as any error does (`ERROR ON ONE SIDE` when the other side completed the call or failed otherwise, an error
on both sides when both lost the connection twice) and is in the evidence. When the second try completes, its result
is used and the call's note says that the first try lost its connection. This holds for every kind of call: functions,
the calls through PL/SQL, routines compared by their effects, outputs or rows, and trigger statements. A lost
connection is never a time limit (When calls keep running out of time). When a new session cannot be opened, the run
stops with exit code 2, as before.

### When text is long

Some differences show only with long or multi-byte text: Oracle fails when a text built in PL/SQL passes 32767
bytes, and a variable declared `VARCHAR2(2000)` under byte length semantics refuses 1001 two-byte characters that a
PostgreSQL port accepts. So a text parameter, of a function or of a routine compared by its effects, also takes text
at the lengths its source declares (`lengths`, origin *text at a declared or boundary length*): for each size N
declared for a character type in the routine's source (its parameters' types, the columns behind `table.column%TYPE`,
its local variables, the variables of its package) and for each character column of the tables it can write, read
from both catalogs (on Oracle counted in bytes unless the column was declared in `CHAR`, `CHAR_USED`; on PostgreSQL
in characters), at most 6 sizes (those of the columns the routine writes first, then those of its own text, then the
others, each the smallest first): N one-byte characters, then, when the source counts lengths in bytes (Oracle's
`NLS_LENGTH_SEMANTICS` BYTE, or a declaration in `BYTE`) in a multi-byte character set (AL32UTF8), floor(N/2) + 1
two-byte characters, then N + 1 one-byte characters; and after every size the boundaries 4000 and 4001, 32767 and
32768 one-byte characters and 16384 two-byte characters. Each value is tried in each text parameter before the next
value. These calls are a derived source of their own, with calls of their own on top of the others: at most 12 a
routine compared by its effects (`functions.MAX_PER_SOURCE`), at most 60 a function; a value that does not fit counts
against nothing, the next value takes its place. A value the call path cannot carry is not made (outcome `not_fit`): on
Oracle a text of more bytes than SQL takes (4000, or 32767 under `MAX_STRING_SIZE = EXTENDED`) for a call from SQL, or
more than 32767 bytes for a call from a PL/SQL block (a CLOB parameter takes any length). A long text is written as a
literal in pieces joined by `||`. Every report shows such a value in short form, `'a' x 32767` (or `'é' x 1001`), never
written out in full, in the arguments, the results and the statements alike. The values at the declared sizes come
before the general boundaries, so that they are tried first: a procedure with a number and a text parameter writing
one `VARCHAR2(10 BYTE)` column, run on the tests' fixture, listed 8 such calls: 6 made (10 one-byte characters, 6
two-byte characters, 11 one-byte characters, then 4000, 4001 and 32767) and 2 not made, the call path not carrying them
(32768 one-byte and 16384 two-byte characters); and a procedure writing a `VARCHAR2(200 BYTE)` column, with every
derived source active, made 101 two-byte characters, which fail on Oracle only. The statements run to compare a table's triggers take the sizes of the table's character columns the same
way (at most 3 columns). On PostgreSQL a text is cast to its type without the length (`varchar`, `bpchar`), since an
explicit cast to `varchar(10)` cuts a longer text where the column would refuse it.

### When numbers have a scale

A rate that the code accepts only strictly between two literals (greater than 0, less than 0.5), kept in a `NUMBER` on
the source and in a `numeric(5,2)` on the target, is rounded on one side only when it has three decimals. So a numeric
parameter, of a function or of a routine compared by its effects, also takes (`scales`, origin *a number inside a
compared range or at a declared scale*): between each pair of adjacent numeric literals that the texts of either side
compare it with or bound it by, values strictly inside, the midpoint and values with 1, 3 and 5 decimals (0.25, 0.2,
0.186 and 0.18568 between 0 and 0.5); and, for each scale s declared for a numeric type in either side's texts or in the
columns the routine writes (those declared on one side only first, at most 3), values with s + 1 decimals whose last
digit is 4 and 5, rounding down and up (0.194 and 0.195 for a scale of 2), inside those ranges when there are any, else
next to a value from the data (or 1). After these come long decimals: values with 20 and 30 decimals, within 38
significant digits, strictly inside each of those ranges, or, without one, next to a value from the data (or 1):
1.37135791357913579136 and 1.371357913579135791357913579136 next to 1. A division by such a number keeps 38
significant digits on Oracle and, on PostgreSQL, as many decimals as its operands carry (at least 16), often fewer
digits; for a routine compared by its
effects such a call names the cause `oracle-number-division-digits` when its two results agree to 12 significant
digits and differ beyond (`docs/CAUSES.md`). They are a derived source of their own, with calls of their own (at most
12 a routine compared by its effects, 60 a function), never taken from another source.

### When numbers reach the edges of the number types

Oracle's `NUMBER` holds numbers from 1E-130 to just under 1E126 in magnitude (the largest is 38 nines times 10^88,
9.9999999999999999999999999999999999999E125); PostgreSQL's `numeric` holds far more. A routine that computes past
Oracle's limit fails there with numeric overflow (ORA-01426) in SQL, gets an infinity in PL/SQL arithmetic (read back
as 1E126), or reads zero below 1E-130, where PostgreSQL keeps the value. So a numeric parameter, of a function or of a
routine compared by its effects, also takes (`functions.NUMBER_EDGES`, origin *a number at the edges of the engines'
number types*), in this order, each positive and then negative, the parameters in turns: the largest number `NUMBER`
holds, 1E-130, 1E40, 1E125, 1E39, 1E38 and 1E-40, after 1E126 and 1E-131 (not made where a side's type cannot hold
them, below, and then taking no call). They are a derived source of their own, with calls of their own (at most 12 a
routine compared by its effects, 60 a function), never taken from another source. Oracle is given such a number in exponent form (`1E125`, `-1E-130`), as it reads one; written in
digits, 0.000...1 with 131 decimals is misread by Oracle's parser as -9E-129, and the tool never writes it so.

A value that the parameter's type on either side cannot hold is no value of the routine's domain: the call is not
made, on any call path (from SQL, from a PL/SQL block, a routine compared by its effects, a trigger's statement), and
is listed with the outcome `not_fit` and the reason "more than the source's number type holds (NUMBER holds magnitudes
below 1E126)" or "less than the source's number type holds (NUMBER holds no magnitude below 1E-130 but zero)" (or the
target's, for a PostgreSQL `numeric` past its own limits). So for an Oracle `NUMBER` (or `FLOAT`, or any Oracle number
type but `BINARY_DOUBLE` and `BINARY_FLOAT`) against a PostgreSQL `numeric`, 1E126 and 1E-131 and their negatives are never
passed; the others are. A parameter that cannot take a value for another reason is not called with it either: an
integer type (`PLS_INTEGER`, `bigint`: outside its range, or a fraction), a PostgreSQL `real`, an Oracle
`BINARY_DOUBLE` or `BINARY_FLOAT` (the tool writes numbers as `NUMBER` literals). A trigger's table gets at most 2
statements a table and event (`functions.MAX_EDGES_PER_TABLE_EVENT`) that write such a number into a numeric column
that is not a key, the columns the triggers read first, the positive values first, each only where both sides'
columns hold it as written (within Oracle's range, no more whole digits and no more decimals than either declares).

A difference these numbers then show is one of the routine itself: it computes past what one engine's type holds. It
shows in almost any routine that multiplies or divides a number, whether the application ever meets such a number or
not. So that it does not hide the rest:

- an object where, in the calls made (or statements run), every call not in agreement passes such a number is flagged
  `differs_only_at_number_edges`; its reason says "in the calls made, only calls that pass a number at the edges of
  the engines' number types differ", `summary.differ_only_at_number_edges` counts such objects that differ, and the
  summary line, the report's Result, the sign-off summary and its line of each object not accepted show it. The flag is
  a statement about the calls made: values never tried may still differ;
- the cause `oracle-number-range-edges` is named when a call with such a number shows Oracle's side passing its limit:
  numeric overflow on the source only, an infinity on the source against another number, or zero on the source
  against a number below 1E-130 on the target (`docs/CAUSES.md`);
- the tolerance rule `number_edges_set_aside` (Tolerance rules), off unless the acceptance file turns it on, sets such
  calls and statements aside when they are not in agreement: the verdict rests on the other calls.

### Unusual values

Some differences show only for values that neither the data nor the tool's fixed values hold: the quarter of a
negative interval, `to_number(text, 'RN')`, the decomposition of a character assigned in a recent version of
Unicode. So a parameter, of a function or of a routine compared by its effects, also takes (`unusual`, origin *an
unusual value for what the text does with it*), by what the texts of either side do with it:

- an `interval` parameter on a PostgreSQL source: negative intervals and mixes of signs (`-1 days`, `-1 mons`,
  `-1 mons +15 days`, `1 mons -40 days`, `-3 days +02:00:00`, `-01:30:00`, `-1 years -2 mons`, `-4 mons`, `-13 mons`,
  `-15 days`); an Oracle interval is written otherwise and does not get them;
- a text parameter that a text passes as the format of `to_number`, `to_char`, `to_date` or `to_timestamp` (any
  engine): documented format patterns (`RN`, `FMRN`, `TZ`, `OF`, `TZH:TZM`, `IYYY-IW-ID`, `Q`, `J`, `9.99EEEE`,
  `S9999.99`, `FM9990.00MI`, `DDDTH`);
- a text parameter that a text passes to `normalize`, `is_normalized`, `upper`, `lower`, `initcap`, `casefold`,
  `unicode_assigned`, a `REGEXP_` function, a regular-expression match or `SIMILAR TO` (any engine): texts holding
  characters assigned in Unicode 16.0 (U+105C9, U+10D70, U+10D50, U+1C8A, U+A7CB, and U+105C9 between two letters)
  and 15.1 (U+2EBF0).

They are a source of their own, made after every other source, with at most 12 calls a routine
(`unusual.MAX_UNUSUAL`), never taken from another source; the bounds and the order of the other sources are as they
were. A value that does not fit a parameter counts against nothing.

On a PostgreSQL source two more sources follow, each with a budget of its own and taking no call from any other:

- an array parameter (`jsonb[]`, `text[]`, `bigint[]`, ...) takes arrays of one, two and three elements (origin *an
  array of one, two or three elements, of values its element type gets (or keys of the data)*, source `array value`,
  at most 6 calls a routine, `functions.MAX_ARRAY_CALLS`): for an array of integers first the smallest keys of the
  data (an integer column of a table held identically named as the parameter is, `p_ids` and `ID`, else a one-column
  integer key), then values its element type gets (1, 0, -1; the typical text `Y`, an empty one, a blank; dates; true
  and false; for `json` and `jsonb` the documents `{}`, `{"a": 1}`, `[1, 2]`; for an enum its labels); before, such a
  parameter got only NULL and the data's arrays;
- a parameter of an enum type takes each label of the type, in order, then NULL (origin *a label of the parameter's
  enum type*, source `enum label`, at most 12 calls a routine, `functions.MAX_ENUM_CALLS`).

### When a view's result changes between two reads

When a view's two results differ, each side is read again, and run with other plans. A side is read again only after
more than one whole second has passed since its first read ended, so that a clock of whole seconds (Oracle's
`SYSDATE`) has moved, whichever engine's clock is coarser. If a side's own result changes,
the columns whose values changed (the clock, a random value) are set aside and named, and the other columns are
compared over every row. A difference in them makes the view `DIFFERENT` (`SHAPE` if the row counts differ), and the
reason names the columns set aside; when they agree, the view is `UNDEFINED ON THIS DATA`.

#### Objects that reach a clock or a random value

A view whose two results agree is not read again, with one exception: when its text, or the text of any function,
procedure, package or view it names (followed through everything those name in turn), names a clock or a random
value, each side is read again more than one second after its first read ended, as above. Otherwise such a view would
be `SAME ON n` on a run where both sides happened to read the same second and `UNDEFINED ON THIS DATA` on the next.
The same texts decide when a function's second calls wait (How functions are called, above). The names looked for
(`clock.CLOCK`, as words in any case, outside comments and string literals): Oracle `SYSDATE`, `SYSTIMESTAMP`,
`CURRENT_DATE`, `CURRENT_TIMESTAMP`, `LOCALTIMESTAMP`, `DBMS_RANDOM`, `SYS_GUID`, `DBMS_CRYPTO`'s `RANDOMNUMBER`,
`RANDOMINTEGER` and `RANDOMBYTES`, `DBMS_UTILITY`'s `GET_TIME` and `GET_CPU_TIME`; PostgreSQL `now`, `clock_timestamp`,
`statement_timestamp`, `transaction_timestamp`, `timeofday`, `random`, `random_normal`, `gen_random_uuid`, the
`uuid_generate_` functions, `current_time`, `localtime`, `txid_current`, `pg_current_xact_id`, pgcrypto's
`gen_random_bytes`, `uuidv4` and `uuidv7`, and the special date inputs `'now'`, `'today'`, `'tomorrow'` and
`'yesterday'` written as string literals (the only literals looked at); both engines' `CURRENT_DATE`,
`CURRENT_TIMESTAMP` and `LOCALTIMESTAMP` are on the list once; SQL Server `GETDATE`,
`GETUTCDATE`, `SYSDATETIME`, `SYSUTCDATETIME`, `SYSDATETIMEOFFSET`, `NEWID`, `NEWSEQUENTIALID`, `RAND`,
`CRYPT_GEN_RANDOM`; Db2 `CURRENT DATE`, `CURRENT TIME`, `CURRENT TIMESTAMP` and `GENERATE_UNIQUE`. A name found
only costs one more read; the verdict is `UNDEFINED ON THIS DATA` only when a result did change and, for a
function, no call shows a stable difference (How functions are called, above).

What a text reaches is read routine by routine. On an Oracle source, a function or view reaches a clock when its own
text names one, or a routine it calls does (followed through the routines of its own package, the routines of other
packages, standalone functions and procedures, synonyms, and the views it names, each in turn): a package with one
routine that calls `DBMS_RANDOM` does not make its other routines, or their callers, reach a clock. The
initialisation of a package (the initialisers of its declarations and its initialisation block) counts only for a
routine that reads a variable of that package on its way; which variable the initialisation sets from the clock is not
told apart, so any variable of that package read counts. A variable of a package that a routine sets from the clock
is not followed (Known limits). A package body that could not be split into routines is read whole for each of its
routines: a name anywhere in it then counts. The object's note says what was found: read routine by routine, it
names the routines (and initialisations and views) whose own text holds the name, at most three, never a routine
that only calls one; for a body read whole it says that the name occurs somewhere in the body of package X, which
could not be read routine by routine, and names no routine of that package. A default of a parameter is never
evaluated by the verifier, which passes every parameter of the function it calls (on both sides, in the model mode
too): the defaults in the function's own header (`p_at DATE := SYSDATE`, `DEFAULT SYSDATE`) do not count. A default
in the header of a routine it calls counts, since that call may leave the parameter out. On PostgreSQL the text read
is the function's body, which holds no default. On PostgreSQL each function has its own text, read the same way through the functions it
names; an overload of the same name does not count.

A function that reaches a clock and fails on one side every time (or returns NULL on one side every time) is
therefore reported as differing on every run, not as undefined on one run and differing on the next: the stable
difference is decided only from outcomes that both reads, more than one second apart, show the same way, on the same
arguments in the same order on every run (Repeatable runs, below), and never from the values that change.

Two reads a second apart do not catch every clock: a value of the current minute, or a one-time code that changes
every 30 seconds, is the same in both reads of most runs and another on the next run. So an object whose text
reaches a name on the list (directly or through what it names, on either side) is **variable by nature**
(`variable_by_nature` in `report.json`), whatever its two reads showed:

- its verdict in a run is what its calls or reads show (it may be `DIFFERENT` on the values of one run), and its reason
  ends with a note: its values depend on the clock or on chance;
- its fingerprint (Since the last run, below) holds only what is stable, never its values: for a function, its calls
  whose two reads show the same one-sided outcome (an error on the same one side, or NULL on the same one side, the
  other side returning a value both times); for a view, the side that fails and the first line of its error, and
  nothing of its rows;
- in Since the last run it is compared by that stable part alone: the same stable part is UNCHANGED whatever the two
  verdicts (a move between agreeing, differing in its values and undefined is a move of its values alone: never NEW,
  FIXED or CHANGED); another stable part is CHANGED, never NEW or FIXED, since such an outcome may itself depend on
  the clock or on chance (an error raised only on some days).

The price: a difference in the values of such an object is reported in the run that finds it, but a repair that
changes those values, or a new difference in them, is not seen by Since the last run or `--exit-on-new`. Read its
verdict in each run. A name on the list that is not a clock (a column called `now`) makes an object variable by
nature too.

### Oracle packages

With an Oracle source, every routine that a package specification declares is accounted for in the report: each
function is compared, under the same rules as a standalone function, or listed as left out with one reason; the
routines that only the package body defines are listed as private to the package body. Oracle's own catalog
(`ALL_PROCEDURES`, `ALL_ARGUMENTS`) says which routines are public and gives their parameters, types, modes and
defaults; the texts are read from `ALL_SOURCE`. A procedure, a pipelined table function, a function with an OUT or IN
OUT parameter, one that takes or returns a cursor or (where SQL cannot pass it) a BOOLEAN, and one that changes data
are compared by Procedures and functions that change data, below (a procedure, and a function that changes data,
only with `--compare-effects`; otherwise each is left out with the reason it had before).
A function is otherwise left out, with the first reason that holds, when it takes or returns a PL/SQL-only type (a
record or a collection declared in a package), a collection or object of a schema-level SQL type (created with `CREATE TYPE`,
listed in Oracle's type catalog: the reason names it so) or another type that is not one value of SQL, its package does not compile or has no body, it has no
counterpart on the target, it is an overload that cannot be paired or called without doubt, its counterpart does not
return one value, it changes data or runs dynamic SQL, it reaches code whose effect is unknown, or it reads the
engine's own catalog. A package whose specification does not compile has no routine in Oracle's catalog: the
routines its text declares are listed, each left out with that reason (or the package itself, when its text declares
none that can be read).

BOOLEAN is a type of SQL from Oracle 23ai on. Whether the source passes it is tried once, when the verifier connects
(`SELECT TRUE FROM dual`). Where it does, a function that takes or returns BOOLEAN, in a package or standalone, is
compared like any other: a BOOLEAN parameter is given TRUE, FALSE and NULL, and a BOOLEAN result is compared with the
target's boolean. Where it does not (Oracle 19c and earlier), the function is left out, with a reason that names the
server's version.

Whether a function changes data is read from its own text in the package body and from everything it reaches:
routines of the same package (private ones too), routines of other packages, standalone functions and procedures,
the initialisation of every package reached (the initial values of its declarations and its initialisation block),
and the code outside the application it calls (Oracle-supplied code below). `PRAGMA AUTONOMOUS_TRANSACTION` counts as
a change of data.

#### Oracle-supplied code: default deny

A function is compared only when everything it reaches is the application's own readable code or Oracle-supplied
code known to change no data and to act nowhere outside the call. It is left out, with the routine and the package
named, when it reaches (directly or through any routine it reaches, in a package or standalone):

- a routine of an Oracle-supplied package (owned by a user Oracle maintains: `SYS`, `XDB`, `MDSYS`, `CTXSYS`, ...)
  that is not on the list below, called by its name, its owner's name or a synonym (`DBMS_XMLSTORE.INSERTXML`, which
  inserts rows into a table it is given, is not on it);
- an Oracle-supplied standalone function or procedure that a public synonym names (`SDO_...`, `ORA_...`), except
  `XMLAGG`, `COLLECT` and `SYS_XMLAGG`, which SQL itself defines;
- code of a schema that is not read, directly or through a private or public synonym;
- anything over a database link (`NAME@LINK`), a wrapped unit, or a package body the verifier may not read;
- anything else the account cannot see, by `ALL_DEPENDENCIES` and by the names in the text: a function, procedure,
  view, type or table, or what a synonym leads to;
- a package or type whose body the account can read but of which `ALL_DEPENDENCIES` shows it nothing, as it is with
  privileges on single objects. With `GRANT READ ON SYS.DBA_OBJECTS` the names in the body are looked up there, and only
  a body that names something the account cannot see leaves its callers out; `DEBUG ANY PROCEDURE` on the schema shows
  the dependencies themselves. The reason names both grants. The same holds for a trigger;
- a unit that uses a body which did not compile (`ALL_ERRORS`);
- a view, or a table with a virtual column or a column of an object type, whose reading runs code that commits on its
  own, moves a sequence, runs dynamic SQL, acts outside the call or cannot be read (such a view or table is not read
  itself either);
- code in another language (C, Java, JavaScript), an operator, a request through `HTTPURITYPE` or `URIFACTORY`, or
  a view read through a text with `DBURITYPE`;
- an Oracle-supplied object type with methods other than `XMLTYPE`, `ANYDATA`, `ANYTYPE`, `ANYDATASET`, `SDO_GEOMETRY`
  and the `JSON_..._T` types.

What a unit uses is read from its text and from `ALL_DEPENDENCIES` together, so that a name written in quotes, with
letters of any language, or like a word of another engine's grammar is followed.

Oracle packages that act outside the call (`DBMS_SCHEDULER`, `DBMS_JOB`, `UTL_FILE`, `UTL_HTTP`, `DBMS_PIPE` and the
others in `builtins.EFFECT_PACKAGES`) are named as changing data; the others not on the list as unknown. The list
(`src/sqlverify/builtins.py`):

| Oracle-supplied package | known to change no data |
|---|---|
| `STANDARD` (the built-in functions of SQL and PL/SQL), `DBMS_DB_VERSION`, `DBMS_ASSERT`, `DBMS_OUTPUT` (the session's own buffer), `DBMS_RANDOM`, `UTL_RAW`, `UTL_ENCODE`, `UTL_I18N`, `UTL_URL` (escaping, no network), `UTL_MATCH`, `UTL_LMS`, `UTL_CALL_STACK` | every routine |
| `DBMS_STANDARD` | `RAISE_APPLICATION_ERROR`, `INSERTING`, `UPDATING`, `DELETING` |
| `DBMS_UTILITY` | `FORMAT_ERROR_STACK`, `FORMAT_ERROR_BACKTRACE`, `FORMAT_CALL_STACK`, `GET_TIME`, `GET_CPU_TIME`, `GET_HASH_VALUE`, `GET_ENDIANNESS`, `PORT_STRING`, `COMMA_TO_TABLE`, `TABLE_TO_COMMA`, `NAME_TOKENIZE`, `CANONICALIZE` |
| `DBMS_LOB` | reading: `GETLENGTH`, `GET_STORAGE_LIMIT`, `GETCHUNKSIZE`, `SUBSTR`, `INSTR`, `COMPARE`, `ISOPEN`, `ISTEMPORARY`, `READ`; temporary LOBs: `CREATETEMPORARY`, `FREETEMPORARY` |
| `DBMS_CRYPTO` | `HASH`, `MAC`, `RANDOMBYTES`, `RANDOMINTEGER`, `RANDOMNUMBER` |
| `DBMS_SESSION` | `UNIQUE_SESSION_ID`, `IS_ROLE_ENABLED`, `SLEEP` |
| `DBMS_LOCK` | `SLEEP` |
| `DBMS_APPLICATION_INFO` | `READ_MODULE`, `READ_CLIENT_INFO` |

How the list was decided: a package is listed whole only when none of its routines changes data, writes into an
argument that could be a table's LOB, or acts outside the call (files, the network, jobs, queues, locks held past
the call, other sessions, the session's visible settings). When a package mixes such routines with harmless ones,
only the harmless routines are listed: `DBMS_LOB.WRITE`, `WRITEAPPEND`, `APPEND`, `COPY`, `ERASE`, `TRIM` and
`CONVERTTOCLOB` are not, because the LOB they write into can be a table's; `DBMS_CRYPTO.ENCRYPT` and `DECRYPT` are
not, because their procedure forms write into a LOB argument; `DBMS_APPLICATION_INFO.SET_MODULE` is not, because it
changes what other sessions see. A name of a package on the list that is not one of its routines (a constant such as
`DBMS_LOB.LOBMAXSIZE`, a type, an exception), as Oracle's catalog lists the package's routines, is no call. When the
catalog of Oracle-supplied code cannot be read, the names of Oracle's packages (`DBMS_`, `UTL_`, `OWA_`, `CTX_`,
`SDO_`, ...) are used, and a constant of a package not listed whole leaves the function out.

A package function is called on Oracle as `"OWNER"."PACKAGE"."FUNCTION"(...)`, with every parameter given (also
those with defaults); the NULL arguments of an overloaded function are typed (`CAST(NULL AS NUMBER)`,
`CAST(NULL AS BOOLEAN)`), so that the call names one overload. A function that reads or sets a package variable (of its own package or another, in the
specification or the body; constants are not variables) is compared like any other, and the report says that it
depends on package state and on which variables. Before each of its calls on Oracle the session's package state is
reset (`DBMS_SESSION.RESET_PACKAGE`, which writes nothing), so that every call starts from the packages' initial
state, as every call on PostgreSQL starts in a new transaction that is then rolled back.

Counterparts. Conversion tools give a package function another name on PostgreSQL. sqlverify looks for it under the
convention of its package, detected from the target: the one under which most of the package's routine names have
a function (`--package-naming` names one for every package instead):

| convention | the counterpart of `PKG.F` |
|---|---|
| `schema` | `pkg.f`: a schema per package (Ora2Pg's default); on a PostgreSQL target such a schema is read even when the target URL does not name it, for the package functions only |
| `dollar` | `pkg$f` in the target schema (the AWS conversion tools) |
| `underscore` | `pkg_f` in the target schema |
| `double-underscore` | `pkg__f` in the target schema |

When two conventions find as many names, the package's functions are left out (choose one with
`--package-naming`). Functions of one name (overloads) are paired by the number of their parameters, then by the
kinds of their parameters (number, text, date, boolean); when that does not pair them without doubt they are left
out, never paired by a guess. An overload whose call could also reach another overload through parameters with
defaults is left out, on either side. A target function that two source functions would pair with is given to
neither, and one already paired with a standalone function is not a package function's counterpart. The report
names each package function `package.function` (an overloaded one with its parameter types, as
`pkg.label(number)`), gives the target it was paired with and how it was found, and counts per package.

### Names that differ: the mapping file

When a pair is not found by its name, write it in a mapping file and pass it with `--mapping`. The file is TOML; every
key is a source name, every value the target name it pairs with; names are compared ignoring case, and a name may
carry its schema (`APP.ITEMS`):

```text
[schemas]
APP = "shop"

[tables]
ITEMS = "stock_items"

[views]
V_ITEMS = "items_v"

[functions]
F_DOUBLE = "twice_it"

[package_functions]
"PKG_PRICE.NET" = "net_price_of"
```

`[schemas]` gives the target schema of a source schema (owner): when the target URL names no schema, the target
schemas are those the file gives; when both sides hold more than one schema, the source's objects are looked for in
the schema the file gives. `[tables]`, `[views]`, `[functions]` (standalone functions) and `[package_functions]`
(written `PACKAGE.FUNCTION` or `OWNER.PACKAGE.FUNCTION`) pair two names before any rule; a pair applies to every
overload of the name. A package function's target written `schema.name` is looked for in that schema on a PostgreSQL
target even when the target URL does not name it. A table paired by the file is checked (row counts and checksums) and copied (`--copy-rows`)
through the pair. An entry that matches nothing, on either side, or a short name that matches more than one object,
is not applied: it is printed on standard error and listed in the report with the reason. A file that is not TOML,
or names an unknown table, stops the run (exit code 2).

Check the pairing before comparing anything: `--plan-only` connects, reads the two catalogs and writes every pair,
with how it was found (same name; same name, schema mapped; mapping file; a naming convention, detected or given),
the objects found on one side only with the nearest name on the other side, and the mapping file's entries. It calls
no function.

```sh
sqlverify --source "oracle://APP@127.0.0.1:1521/FREEPDB1" --target "postgresql://app@127.0.0.1:5432/app" \
          --mapping mapping.toml --plan-only --out plan/
```

## Procedures and functions that change data

Until version 0.3.0 sqlverify called only code that changes no data. Comparing what a procedure does means running it,
and running it writes. So this part runs only when asked for, on two copies, and every call is rolled back and guarded.

### The door: three options, all required

The tool's messages, its help text and `report.json` (the field `door`) call these three options together "the door".

```sh
sqlverify --source "oracle://APP@127.0.0.1:1521/FREEPDB1" --target "postgresql://app@127.0.0.1:5432/app?schema=app" \
          --compare-effects --source-is-a-copy --target-is-a-copy --out effects/
```

`--compare-effects` asks for the comparison by effects; `--source-is-a-copy` and `--target-is-a-copy` state that both
databases are copies that may be written to (Two copies, or the catalogs only, above). `--compare-effects` without both
statements (and `--effects-max-rows`, `--objects procedures` or `--objects triggers` without `--compare-effects`) stops
the run before anything connects, with exit code 2 and the reason. With the two statements but without
`--compare-effects`, procedures are not called, no statement is run on a trigger's table,
functions found to change data stay left out with their reason, and on a PostgreSQL source the session stays read
only. Every standalone procedure is still listed in `left_out`, under the name a run with the door gives it, with the
reason `a procedure: compared only with --compare-effects, --source-is-a-copy and --target-is-a-copy, which were not all
given` (one without a counterpart keeps that reason first); package procedures are listed as left out, as before. On Oracle and
PostgreSQL every table's triggers are listed too, by table and event as a run with the door names them
(`orders:insert`), with the reason `the statements that fire the triggers of this table and event are compared only
with --compare-effects, --source-is-a-copy and --target-is-a-copy, which were not all given`; an entry the door would
leave out keeps its own reason first. Only the catalogs are read for these lists; no verdict and no finding changes. When reading the
triggers' catalog fails, the triggers are not listed and `could_not` says why; the rest of the run is as it was. With them,
`--objects` takes `procedures` and `triggers` too, and is `views,functions,procedures,triggers` unless you name
fewer.

Why an option of its own: comparing what a routine does means running it on the source as well as on the target, and
every such call writes, inside a transaction that is then rolled back. The statements say that a routine whose text the
rules misread, or a sequence that moves for good, does no harm to a database anyone depends on; `--compare-effects` asks
for the comparison. None is assumed from the others.

### Which routines, and which are not called

Routines are paired as functions are: standalone ones by name and the `[functions]` table of the mapping file
(which pairs standalone procedures too), those of Oracle packages under the package's naming convention and
`[package_functions]`. A procedure on one side may be a function on the other (converters turn a procedure with OUT
parameters into a function with OUT parameters, or into a function whose result is its one OUT parameter): the pair
is made and the record says so (`pairing_note`). Parameters are mapped by name (without prefixes such as `p_`), else
by position when both sides have as many; an OUT parameter may be ported as an IN OUT one (given NULL). A function
with OUT parameters ported with one more OUT parameter for its result is paired so too.

Two more ports are read when the parameters do not correspond one for one (`effects.port_shapes`), each said in the
record's `pairing_note` and in the report ("Paired: ..."): a `REF CURSOR` (an OUT parameter, or a function's result)
may be the rows a set-returning function returns (`RETURNS TABLE` or `SETOF`), when the other parameters correspond
and the target has no OUT parameter: the cursor's rows are compared with the function's rows; and two or more OUT
parameters of a procedure (none a cursor) may be the columns of the one row a set-returning function returns, when
the other parameters correspond and the target names as many columns: each OUT value is compared with the column of
its name (without prefixes such as `p_`), else of its position; a call that returns no row gives NULL for each, one
that returns several rows differs. A target that fits two ways, or two targets of the name that fit, are never paired
on a guess: the routine is left out with that reason.

`--plan-only` lists the standalone procedures paired, each with whether it would be compared (with the door)
or not (without them); its plan summary counts them. Procedures found on one side only are listed in Unmatched
objects, with the nearest name, in a run with the door and with `--plan-only` (without it a run
reports what it reported before, and pairs no standalone procedure).

What each routine reaches is read from texts: its own, every unit it calls (to any depth; for a routine of an Oracle
package, the package routines and initialisations it reaches), the triggers of every table it can write and what
they call, on Oracle the functions of their indexes, and the tables that a foreign key with `ON DELETE` or `ON UPDATE`
`CASCADE`, `SET NULL` or `SET DEFAULT` makes it write. When that table is in a schema that is not read, or (on Oracle)
may exist without the account seeing it, a routine that deletes from (or updates) the table it refers to is not called:
on Oracle `GRANT READ ON SYS.DBA_CONSTRAINTS TO account` shows every such table; without it, the owner of a table is
only in doubt when another schema was granted `REFERENCES` on it, and any other account always. Oracle shows an account
the triggers of the tables granted to it one by one; of a table that it reads by `SELECT ANY TABLE` or `READ ANY TABLE`
it shows none and does not say so: what writes such a table is not called until `GRANT READ ON SYS.DBA_TRIGGERS TO
account` shows them. This reading can miss (Two copies, or the catalogs only, above). A routine is **not called, whatever the options**, and is listed with the text that holds the
reason, when the tool finds that anything it reaches (`writes.forbidden`):

- can end or leave the transaction: `COMMIT`, `ROLLBACK` (`ROLLBACK TO` a savepoint stays inside it and is allowed),
  `PRAGMA AUTONOMOUS_TRANSACTION` (a trigger's too);
- runs DDL (`CREATE`, `ALTER`, `DROP`, `TRUNCATE`, `GRANT`, `REVOKE`, `RENAME`, `COMMENT ON`, `ANALYZE`: on Oracle
  each commits) or `ALTER SESSION` (a setting the rollback does not undo), or writes with `LOG ERRORS` (Oracle keeps the
  rows of the error table);
- runs dynamic SQL: when its text is built at run time, what it runs cannot be read; when it is a fixed literal of
  the source (`EXECUTE IMMEDIATE 'TRUNCATE TABLE t'`), the reason quotes it (shortened) and the routine is left out
  all the same, since the tool does not read a statement given as text;
- acts outside the database: on Oracle by the default deny of Oracle-supplied code (`DBMS_SCHEDULER`, `DBMS_JOB`,
  `UTL_FILE`, `UTL_HTTP`, `UTL_SMTP`, `UTL_MAIL`, `DBMS_AQ`, `DBMS_PIPE` and every routine not on the list of
  Oracle-supplied code, with one addition for this comparison only: the writing routines of `DBMS_LOB`, `WRITE`,
  `WRITEAPPEND`, `APPEND`, `COPY`, `ERASE`, `TRIM`, `CONVERTTOCLOB`, `CONVERTTOBLOB`, `OPEN`, `CLOSE`, which change a LOB
  only through the transaction, `writes.EFFECTS_ALLOWED`; but a routine that takes a LOB from a table, changes or locks
  rows, and hands a LOB to one of these or to another routine that may write into it (a LOB as `OUT` or `IN OUT` in
  `ALL_ARGUMENTS`; `j.TO_CLOB(c)`) is left out, because that changes the table's LOB, which the comparison would not
  show: `src/sqlverify/lobs.py`); on PostgreSQL `dblink`, the server's files, session-level advisory locks, actions on
  other sessions, and `COPY` to or from a file or a program.

A routine is also left out, with the reason, when it writes a name the catalog cannot place as a table of the
schemas read (a view without an `INSTEAD OF` trigger, a table of another schema, a name over a database link: the
tool cannot tell which rows it changes; the same for a write in a form in which no table's name is found, such as
`UPDATE (SELECT ...) SET`, `UPDATE t PARTITION (p) SET` or `UPDATE ONLY (t) SET`; on PostgreSQL an automatically updatable view, one that
`pg_relation_is_updatable` reports updatable, with no rule of its own and exactly one relation in its definition, is
resolved to that relation, through such views to a table, and the routine is compared by its effects on that table,
the record noting `writes through the view S.V, an automatically updatable view of the table S.T`), writes a table of more than `--effects-max-rows` rows (default 100000; the
rows are counted once), reads or writes a table whose rows are not the same on both sides (Same rows first), has a
parameter of a type a PL/SQL block cannot hold and hand back (a record, a collection, an object), or has no
counterpart or a doubtful one. Comparing by effects is implemented for Oracle and PostgreSQL only.

### How a routine is called and what is compared

On Oracle every routine is called from a PL/SQL block of the tool's own: IN arguments written as literals and given
by name, each OUT or IN OUT parameter a local variable (an IN OUT one starting with its value) handed back after the
call through a bind variable, a function's result likewise, a BOOLEAN handed back as 1 or 0, a `REF CURSOR` fetched at
once (with a bound: Rows without end, below). Before each call the session's package state is reset (`DBMS_SESSION.RESET_PACKAGE`). On PostgreSQL a procedure
is called with `CALL` (an OUT parameter given as a typed NULL), a function with `SELECT * FROM f(...)` (its OUT
parameters, its columns or its one value); a `refcursor` among the results is fetched (`FETCH 100001`, never
`FETCH ALL`) inside the transaction, and a set-returning function's rows are read as rows.

For each call, on each side, the tool compares: the OUT and IN OUT values, the result, the rows of each cursor (an
Oracle cursor against a PostgreSQL `refcursor` or set-returning function), the error when one side fails, and the
rows the call inserted, updated and deleted in every table its texts can write. Changed rows are captured by reading
each such table whole inside the call's transaction before the call (once: every call is rolled back, so the rows
before are the same each time) and again after it: a table with a primary key is compared by key (a key only after
is an inserted row, only before a deleted one, in both with other values an updated one, compared by its values
after), a table without one as a multiset of whole rows (an update shows as one row deleted and one inserted). The
two sides' changed rows are then compared per table, as a view's rows are (multisets, values across types, the float
tolerance and, with an acceptance file, the tolerance rules), each row with its kind of change; the columns compared
are those both tables hold, by name. A row written on one side only, a different value, a write to a table that the
other side does not write: each is a difference, shown with the call, the table, the row (its key among its values),
the column and both values.

Arguments come from the same places as for functions (How functions are called): the data, the constants of the
texts, NULL and the values by type, over the IN and IN OUT parameters; a parameter also matches a primary key
column named after it (`p_order` and `ORDER_ID`) or the one-column primary key of a table named after it
(`p_customer` and `CUSTOMERS.ID`), so that its values are keys that exist. A parameter that no column name matches
also matches a column that the routine's own text, on either side, compares it with or sets from it (`col = p`,
`TRUNC(col) = TRUNC(p_day)`, `e.col = p_day::date`, and `<>`, `<`, `>`, `<=`, `>=`, `LIKE`; a column of a table the same
text names; `functions.compared_columns`): it then takes that column's values, and for a date its earliest and latest
day and days of it as they stand and at midnight, as a function's parameter named after the column would. A routine
compared by its effects gets at most 40 calls from the data and the tool's fixed values (and the constants its texts
compare a parameter with; `effects.MAX_EFFECT_CALLS`), taken in turns over those sources, one of each at a time; and
each derived source makes at most 12 calls of its own on top (`functions.MAX_PER_SOURCE`): the values built around
the texts' literals, the days of the data, text at declared or boundary lengths, numbers inside ranges, at a scale or
with long decimals, numbers at the edges of the number types; and the unusual values (Unusual values, above) at most
12 of their own. No source takes a call from another, and a value that does not fit (`not_fit`) counts against
nothing: at most 100 calls a routine from the data, the fixed values and the derived sources
(`effects.MAX_ROUTINE_CALLS`) and 12 unusual values, 112 in all (`effects.MAX_ROUTINE_CALLS_ALL`), each made twice on
each side, so at most 448 runs of the routine, each with the reading of the tables it writes. The others
(below) every call a function would get. The calls are
made in that same turn order (When calls keep running out of time, above).

**Where the values come from.** Every call, of a function or of a routine compared by its effects, outputs or rows,
is labelled with the source of its arguments (`values_from` in `report.json`, and per routine `calls_by_origin`). A call
whose arguments come from several sources takes the first of them in the order length, unusual value, number, number
at the edges, fixed value, literal, data at midnight, data:

| label | the values |
|---|---|
| *from the data* | call sites and columns matching the parameter's name; a key column named after it, or a column its texts compare it with; the earliest and the latest date; a day of the data as it stands |
| *from the data at midnight or another time of day* | a day of the data moved to midnight, or to 12:30:00 |
| *built around a literal of the function's text* | a constant the texts compare the parameter with (a number also one below and one above), a package constant read as its literal, a value built around a piece of text the texts search for, split at or replace |
| *text at a declared or boundary length* | N and N + 1 one-byte characters, floor(N/2) + 1 two-byte characters, and the boundaries (When text is long, above) |
| *a number inside a compared range, at a declared scale or with long decimals* | values inside the ranges the texts compare the parameter with, at one decimal more than a declared scale, and with 20 and 30 decimals (When numbers have a scale, above) |
| *an unusual value for what the text does with it* | negative intervals, documented format patterns, texts with characters of recent Unicode versions (Unusual values, above) |
| *an array of one, two or three elements, of values its element type gets (or keys of the data)* | a PostgreSQL array parameter's arrays (Unusual values, above) |
| *a label of the parameter's enum type* | a PostgreSQL enum parameter's labels and NULL (Unusual values, above) |
| *a number at the edges of the engines' number types* | the largest number Oracle's `NUMBER` holds, 1E-130, 1E40, 1E125, 1E39, 1E38, 1E-40 and their negatives; 1E126 and 1E-131, listed as not made where a side's type cannot hold them (When numbers reach the edges of the number types, above) |
| *a fixed value of the tool* | NULL, the values by type, further values of a kind, the edges of a narrower integer type, the small XML documents |
| *proposed* | a call the model mode's proposer gave (functions only) |
| *no arguments* | the one call of a function without parameters |

A trigger's statement is labelled with its kind instead (`update itself`, `update one column`, `insert`, `delete`,
`update a column the triggers read`, `insert a value the triggers read`, `update a column at its declared size`,
`insert a column at its declared size`, `update a column to a number at the edges of the number types`, `insert a
number at the edges of the number types`, `update several rows at once`, `update a key column over several rows`), and
its own label says which value it writes and where that value comes from.

**The limits of one routine**, all constants of the tool except the two options named:

| limit | value |
|---|---|
| calls of a function compared by its values | at least 40 where its parameters allow (one without parameters gets one), at most 240, plus at most 60 from each of the five derived sources (`functions.MAX_PER_SOURCE_FUNCTION`) and at most 12 unusual values (`unusual.MAX_UNUSUAL`): at most 552 (How functions are called); on a PostgreSQL source at most 6 arrays and 12 enum labels on top (Unusual values) |
| calls of a routine compared by its effects | at most 40 from the data and the fixed values, in turns (`effects.MAX_EFFECT_CALLS`), plus at most 12 from each of the five derived sources (`functions.MAX_PER_SOURCE`) (at most 100, `effects.MAX_ROUTINE_CALLS`), and at most 12 unusual values on top (`unusual.MAX_UNUSUAL`): at most 112 (`effects.MAX_ROUTINE_CALLS_ALL`), each made twice on each side; on a PostgreSQL source at most 6 arrays and 12 enum labels on top (Unusual values) |
| constants beyond 12 that the texts compare a parameter with, and every other literal of the texts that it can take | tried on top, after all other calls and the same ones on both sides: at most 240 calls (`functions.MAX_CONSTANT_CALLS`), and no more once one side has spent 2.5 seconds on their first calls (`functions.CONSTANT_SECONDS`; each is made twice). Constants left are named in the report with their number, and the run is not clean for sign-off |
| statements of a trigger's table and event | at most 80 (`triggers.MAX_STATEMENTS`), plus at most 12 at the declared sizes of character columns and 2 numbers at the edges: at most 94 |
| runs of each call or statement | two on each side; the second pass starts more than a second after the first always for a routine compared by its effects and a trigger's statement, and for a function only when its texts reach a clock |
| time limit of one call or statement | `--call-timeout`, 30 seconds by default (for a routine that returns rows, held by the wall clock over all its fetches) |
| time limits before the routine is stopped | 3, counted over both sides (`timeouts.TIMEOUTS_TO_STOP`); the calls left are not made |
| rows held of one call | 100000 (`engines.base.MAX_CALL_ROWS`), fetched in batches of 2000 |
| rows of a table read before and after a call | `--effects-max-rows`, 100000 by default; a larger table leaves its writers out |
| a connection the server closes | the call is made once more in a new session; closed twice, it is an error on that side |

A call never made is not counted among the calls of a reason: "1 of 38 calls differ" counts the calls made, and the
reason says how many more were not made, because an argument does not fit its parameter or because the routine was
stopped.

### Values that differ by nature

Every call is made twice on each side, each run in its own rolled-back transaction, the second pass more than a
second after the first (`effects.PASS_GAP_S`). A sequence does not roll back, so the second run takes later numbers;
a clock moves. What changes between the two runs of the same call on one side (a column of changed rows, an OUT
value, a column of returned rows) is set aside, for every call and on both sides, and named in the record
(`by_nature`, with why) and in the reason. So are, even when two close runs show the same value: the columns that a
text feeds from a clock, a random value or a sequence's next value (`INSERT ... VALUES` and `UPDATE ... SET` by
position, `:NEW.c :=` in a trigger, an OUT parameter assigned one), the columns whose default does, and identity
columns (`writes.fed_by_nature`). A call whose two runs on one side differ otherwise (an error once, another number of
changed rows) is not repeatable and is not counted, except an error on the same one side in both runs.

### The guard, and what a rollback does not undo

Each call runs in a transaction opened for it. On Oracle the session first refuses COMMIT and ROLLBACK inside PL/SQL
(`ALTER SESSION DISABLE COMMIT IN PROCEDURE`: a routine that tries fails with ORA-00034, which is then its result);
the transaction is made to exist and its id read (`DBMS_TRANSACTION.LOCAL_TRANSACTION_ID(TRUE)`). On PostgreSQL the
transaction is made writable (`SET TRANSACTION READ WRITE`) and its id read (`pg_current_xact_id()`); a procedure's
COMMIT fails inside a transaction the client opened, and each call runs after a savepoint, so that a call that fails
undoes only its own work, as on Oracle. After every call, before the rows are read again and the transaction rolled
back, the tool reads the id of the transaction in force (`LOCAL_TRANSACTION_ID(FALSE)`,
`pg_current_xact_id_if_assigned()`). When it is not the id it opened (the routine committed or rolled back
although its text was read as not doing so), the whole run stops at once with exit code 2, naming the routine and
the side, and the sequences that moved so far: the damage is that one call. The tests force such a call on each
engine (`tests/test_effects_live.py`).

A rollback does not move a sequence back. The report lists every sequence that moved during the run and that the
account may see, with the routines whose calls moved it (`effects.sequences_moved` in `report.json`, the section Sequences that moved in
`report.md`): on PostgreSQL a sequence whose last value changed (`pg_sequences.last_value`, which no reading moves);
on Oracle a sequence from which the tool's session took a value: its `CURRVAL`, read without taking a value, became
defined or changed (`effects.sequence_moved`). Oracle's high-water mark `LAST_NUMBER`, which moves in steps of the
sequence's cache and may move without any value taken (another session, the cache aged out), decides only when the
session that took values was lost (its connection broke, and its `CURRVAL` went with it; a call that reaches the
time limit does not end the session in python-oracledb's thin mode); such an entry says so
(`read_by`). After all calls every table held identically is read again on both sides, as after the function
calls.

### Functions that change no data: through PL/SQL, and by their rows

Two kinds of function need neither option, because they change no data (read from their texts by the rules of the
functions above):

- a function that SQL cannot call (an OUT or IN OUT parameter, a `REF CURSOR`, a BOOLEAN where the server's SQL has
  none) is called from the PL/SQL block above, inside a transaction rolled back, and compared by its OUT values,
  result and cursor rows. A function that SQL can call is called from SQL as before; only a result longer than SQL
  returns is called again through PL/SQL (How functions are called).
- a function that returns rows (an Oracle pipelined function, or one returning a collection of a SQL type, read
  with `SELECT * FROM TABLE(f(...))`; a PostgreSQL set-returning function, `SELECT * FROM f(...)`) is compared by its
  rows for each call, like a view with arguments.

#### Rows without end

A routine that returns rows may return as many as its argument says (a pipelined function called with 2147483647).
The tool never reads such rows without bound: of one call it holds at most 100000 rows (`engines.base.MAX_CALL_ROWS`, a
constant). It asks the server for no more than 100001 (`SELECT * FROM TABLE(f(...)) FETCH FIRST 100001 ROWS ONLY` on
Oracle, which stops a pipelined function once that many rows are made; `SELECT * FROM f(...) LIMIT 100001` on
PostgreSQL; `FETCH 100001` from a `refcursor`), fetches them in batches of 2000 (an Oracle cursor handed back the same
way, closed when the read stops; on PostgreSQL through a cursor of the server), and holds all the fetches of the call
to `--call-timeout` by the wall clock, checked between batches: a call whose rows are still coming then has reached
the time limit, like any other, and counts toward the stop after 3 (When calls keep running out of time). A PL/pgSQL
function makes all its rows on the server before the first comes back: the statement time limit stops it.

A side that returns more than 100000 rows is shown as "more than 100000 rows". When both sides do, the call is not
compared: its outcome is `too_many_rows`, the record counts such calls (`calls_too_many_rows`: calls, `max_rows`, why),
the reason says "n more not compared: both sides returned more than 100000 rows" (`CANNOT TELL` when no other call can
be compared), and the run's summary counts them (`summary.calls_not_compared_too_many_rows`, a line under Result). When
only one side does, the call differs in the number of rows, with both counts as evidence: "the number of returned rows
(return): source more than 100000 rows, target 30 rows". The verbose log line of the routine ends with
`too_many_rows=n calls (both sides more than 100000 rows)` or `more_rows_one_side=n calls`. The tables read before and
after a call compared by its effects are read with the bound `--effects-max-rows` the same way: a table that a call made
grow past it is not read, and the call reaches a limit and is not counted. SQL Server and Db2 table functions are not
compared (the comparison by effects, outputs and rows is implemented for Oracle and PostgreSQL only).

Their verdicts are those of functions (`NO DIFFERENCE IN n CALLS`, `DIFFERENT`, ...); a procedure and a function that
changes data get `NO DIFFERENCE IN n CALLS` (compared by its effects, as its entry says) or `DIFFERENT EFFECTS`. Such a function is variable by nature as any
function is (Objects that reach a clock or a random value): on an Oracle source read routine by routine through its
package and what it calls, on the target by the functions its text names.

### In the report and the sign-off

`report.md` gains the section Procedures and functions compared by their effects, outputs or rows (every call of
each, with a summary of each side's run), the sequences that moved, and a column for procedures in the table of
verdicts; a routine that differs is shown among the Objects that differ with how it was compared, the tables read,
what was set aside and up to three calls with each difference. In `report.json` such a record has `compared_by`
(`effects`, `outputs` or `rows`), `params` and `target_params` with their modes, `outputs_compared`,
`tables_written`, `by_nature`, `pairing_note`, `sequences_moved`, `package_state_written` (the package variables it
sets, per side: on Oracle a variable of a package specification or body assigned by it or by the package routines
it reaches; on PostgreSQL a custom setting it sets with `set_config` or `SET`), `narrowed` (the parameters the port
narrowed, as for functions), `differs_only_with_empty_string` (as for functions), `differs_only_at_number_edges`
(When numbers reach the edges of the number types), `package_state_read` (the package
variables it reads that it does not set and that no declaration gives an initial value, so that only another routine,
an initialising one, sets them, per side; its notes and reason then say that it was called in a fresh session state,
so its behaviour after a set-up call was not compared; `summary.reads_state_set_elsewhere` counts such routines and
functions), and its calls; `effects` holds the run's count
and the sequences that moved. The acceptance file takes `kind = "procedure"`; Since the last run, `--recheck`,
`--exit-on-new`, fingerprints (over the calls that differ, by what was compared) and the sign-off summary treat these
records as any other object. Without the door the report is that of the version before, with the functions
of the section above added.

## Triggers

Triggers are compared only with `--compare-effects` (`--objects` takes `triggers`; with that option
it is in the default), by what they do: the same statements are run on their table on both sides, each
inside a transaction that is rolled back, guarded after every statement as a routine's call is, and what changed is
compared (`src/sqlverify/triggers.py`). Without it no statement is run.

**One entry per table and event, never per trigger name.** The unit compared is a table and an event, named
`table:event` in lower case (`orders:update`, kind `trigger`): that is the name the report prints, and the name an
acceptance entry gives (`object = "orders:update"` with `kind = "trigger"`), as do Since the last run, `--recheck`
and the fingerprints. One Oracle trigger for three events may be three PostgreSQL triggers on one function, or one:
the comparison is by table and event, so it is the same either way. In each entry the triggers of each side that fire
on the event are listed and paired by timing (BEFORE, AFTER, or COMPOUND for an Oracle compound trigger), level (ROW,
STATEMENT) and, for an update, the columns of `UPDATE OF`; when what is left is one trigger on each side, they are
paired with a note that their timing or level differs; anything else is listed as without a counterpart. Several
triggers of the same timing and level on a side are compared together, not paired one by one. When the triggers of a
table and event exist on one side only (none of the other side fires on the event: a trigger not ported, or ported
elsewhere), the entry is a difference of its own kind, `ONE SIDE ONLY`, whatever the statements showed: the
statements tried may simply not reach what the trigger does. It counts among the objects that differ (and in the exit
code), can be accepted in an acceptance file like any difference, has a fingerprint (the side, the triggers and the
statements not in agreement) and takes part in Since the last run; its reason names the triggers and gives what the
statements showed, and its statements are listed. When both sides have triggers on the event but one side has more
that find no counterpart of the same timing and level, the entry is judged by the effects as before, and its reason
says so. A disabled trigger does
not fire and is listed as disabled.

**Not run.** The statements of an event are not run when the tool finds that a trigger they fire, or anything that trigger reaches
(the units it calls, the triggers of the tables it writes, the tables a foreign key with an action changes), can end
or leave the transaction (COMMIT, ROLLBACK, an autonomous transaction), runs DDL or dynamic SQL, or acts outside the
database: the same rules and the same reading as for routines (Which routines, and which are not called, above).
The entry is left out with the text that holds the reason; the other events of the same table, whose triggers reach
no such thing, still run. An event whose triggers write a name the catalog cannot place is left out too.

**The tables an entry writes** (`tables_written`, and the tables whose rows are read before and after each
statement) are those its event can reach: the table, the tables the triggers firing on that event write (and the
units they call), and, for each table written, the tables a foreign key with an action changes for the event that
wrote it: a delete reaches `ON DELETE CASCADE` (a delete of the referring rows) and `ON DELETE SET NULL` or `SET
DEFAULT` (an update), an update reaches `ON UPDATE` actions (an update), an insert reaches none; on a table reached
so, only the triggers of that event fire. An `INSERT` entry no longer lists the tables only a delete or an update of
its table reaches.

**The statements**, built from a sample of 3 rows of the table on the source (`triggers.SAMPLE_ROWS`), and the same in
meaning on both sides (the tables are held identically, Same rows first). The rows are chosen among the first 50 in the
order of the primary key (of every column that can be written as a literal, when it has none;
`triggers.CANDIDATE_ROWS`) for variety in the columns the triggers read: the first row, then each time the earliest
row that adds the most that the sample lacks (a column NULL or not, a value not yet seen); without such columns, the
first 3 rows.

A row trigger is a function of the row: the columns that the row-level triggers of the event read or set, on either
side (`:NEW.c`, `:OLD.c` and the names of a `REFERENCING` clause on Oracle, `NEW.c` and `OLD.c` on PostgreSQL, in their
texts and `WHEN` conditions, and the columns of `UPDATE OF`; `triggers.row_columns`), are fed as a function's
parameters are. Each such column (at most 6, `triggers.MAX_TRIGGER_COLUMNS`) takes at most 12 values
(`triggers.MAX_VALUES_PER_COLUMN`), in this order: the tool's fixed kinds of value for its type (NULL; a text: a single
blank, a value of the column with leading blanks, with trailing blanks, in lower, upper and mixed case; a number: zero,
a negative and the largest whole number the column holds; a date: an ordinary day with and without a time of day, 29
February and the last second of a year; a boolean: true and false), the literals the triggers' texts compare it with
or search for (a named package constant read as its literal), and up to 3 values of other rows of the table. A value
is tried only when both sides' columns take it: NULL only where neither side declares the column NOT NULL, a text no
longer than either side allows, a number with no more whole digits and, for a column without decimals, a whole one, a
time of day only where neither side is a date without one (a statement refused alike on both sides is agreement all the
same). An empty string is not tried where Oracle is one side: Oracle stores it as NULL, so the statement itself would
differ before any trigger ran. A key column, and for an insert a column the engine supplies, is not varied.

| event | statements |
|---|---|
| update | (a) each sampled row set to its own values (`SET c = c` for every column both sides hold, except identity and generated columns): an update that changes nothing; (b) one column of the first sampled row set to another value that exists in that column (the smallest other value on the source), one statement per column an `UPDATE OF` trigger of either side names and for the first 3 other columns that can be written as a literal (`triggers.OTHER_COLUMNS`), at most 10 in all (`triggers.MAX_COLUMN_UPDATES`) |
| insert | (c) for each sampled row, one `INSERT ... VALUES` that copies it (a single-row insert, as an application makes one: on Oracle a row trigger that reads its own table fails for `INSERT ... SELECT`), with its primary key changed to a value not in use (a number above the largest, a text with a suffix, a later day); a large object or a floating value is copied by a scalar subquery from the row. A column that a sequence, an identity, a clock, a default or a trigger fills by nature on either side is left out of the statement, as an application leaves it: the engine supplies it, and a side that does not shows NULL or fails |
| update | (m) the first column of (b) set to its value in all the sampled rows in one statement (`update several rows at once`); (k) when the table has a primary or unique key with a numeric column and two rows that share the rest of the key: that column (the key's last numeric one) shifted by one, `SET c = c + 1`, over the two rows with the largest numbers of that rest, two one apart first (`update a key column over several rows`). After it no two rows share a key, so where the key is checked at the end of the statement (Oracle) it runs; PostgreSQL checks a key that is not deferrable row by row and fails with a duplicate key when the first row meets the second's old value (cause `pg-unique-key-checked-row-by-row`) |
| delete | (d) each sampled row deleted |
| update, insert | (v, w) for each column the triggers read or set, in turns across the columns, one statement per value above: the first sampled row's column set to it (update), or a copy of the first sampled row with the column given it (insert); and, the same way, up to 3 character columns of the table at their declared sizes (When text is long, above) and at most 2 numbers at the edges of the number types in a numeric column that is not a key (When numbers reach the edges of the number types, above) |

At most 80 statements for a table and event (`triggers.MAX_STATEMENTS`): for an update 3 of (a), at most 10 of (b), at
most 2 of (m) and (k), then the values of the columns the triggers read (v); for an insert 3 of (c), then those of (w);
those values cut at 80, the columns in turns; 3 for a delete. The character columns at their declared sizes (at most
12 statements, `functions.MAX_PER_SOURCE`) and the numbers at the edges of the number types (at most 2) have
statements of their own on top, never taken from the columns' values: at most 94 for a table and event. Each runs twice on each side (the second pass more
than a second after the first), in turns over the kinds of statement; after 3 statements of a table and event ran out
of time none of its further statements is run (When calls keep running out of time). Each entry says how many statements were run and how many of them varied a column
the triggers read (`statements_run`, `statements_varied`, `columns_read` in `report.json`). A table with no row gets
no statement (`CANNOT TELL`).

**What is compared**: the rows the statement changed in its table and in every table its triggers (and what they
reach) can write, read before and after inside the transaction, as for a routine: inserted, updated and deleted rows,
compared under the rules of view rows (and the tolerance rules, with an acceptance file); and the errors. A statement
that fails on both sides is agreement, unless the two errors are of classes the tool tells apart and that differ (a
unique, foreign key, not null or check constraint, or an error raised by the code: Oracle ORA-20000 to ORA-20999,
PostgreSQL `RAISE EXCEPTION`), or both were raised by the code with other messages: then it differs ("a different
error"). A statement that fails on one side only is `ERROR ON ONE SIDE`.

**Values by nature** (a clock, a random value, a sequence, an identity: from the triggers' texts, the columns'
defaults and identity columns, the key the engine supplies, and what changed between the two runs of one side; and,
for triggers only, the session's login, `USER`, `SYS_CONTEXT`, `current_user` and the like, `writes.SESSION`, since
the two sides are reached by two different logins) are not dropped but reduced to what is stable: in an inserted row, a value or NULL; in an updated row, changed or its
unchanged value. A stamp written on one side only, or an audit row with a sequence key on one side only, is still a
difference; the stamp's value is not compared. The record names these columns (`by_nature`).

**In the report**: the section Triggers lists every table and event with the triggers of each side that take part,
how they pair, what is one-sided, and every statement with both outcomes; one that differs is among the Objects that
differ with the statements and exactly what differs (the table, the row, the column, both values, or the two errors);
the table of verdicts has a column for triggers; the sequences that moved are listed with the entries that moved
them; the sign-off summary, the acceptance file, Since the last run, `--recheck` and the fingerprints treat each
entry as any object. What is left out is listed in Left out and in the section.

**Compared or not**:

| kind | compared? |
|---|---|
| `INSTEAD OF` triggers on views | no: left out and listed (no statement of the tool writes a view) |
| Oracle compound triggers | yes: by the effects of the statements of each event they fire on (timing `COMPOUND`) |
| DDL and system triggers (Oracle triggers on a schema or the database, PostgreSQL event triggers) | no: left out and listed |
| statement-level triggers with transition tables (PostgreSQL `REFERENCING ... TABLE`) | yes: by the effects of the statements (the transition tables hold the rows of the one statement) |
| the order in which several triggers of the same table, timing and event fire (Oracle `FOLLOWS`, PostgreSQL by name) | not as such: only the end effects of each statement are compared, so an order that changes them shows there |
| triggers on `TRUNCATE` | no: left out and listed (the tool never runs `TRUNCATE`) |

## Upgrades: PostgreSQL to PostgreSQL

A PostgreSQL source with a PostgreSQL target is an upgrade comparison: one major version against another (16 against
18, say), the same code and the same rows on both, for example a copy restored on the new server or the cluster
after `pg_upgrade` beside the old one. Everything compared between engines is compared here too: views, functions by
value and by rows through the same call paths, and, with `--compare-effects`, procedures, functions that
change data and triggers by their effects. The verdicts, the exit codes, the reports and the sign-off are the same;
the report's head says that the run is an upgrade comparison and names both versions:

```text
**Upgrade comparison: PostgreSQL 16 (source) against PostgreSQL 18 (target); source and target are the same engine, one major version against another, the same code and rows**
```

`report.json` holds the same under `upgrade` (`source_major`, `target_major`, and both servers' `server_version_num`
as `source_version_num` and `target_version_num`).

```sh
export SQLVERIFY_SOURCE_PASSWORD='the old server password'
export SQLVERIFY_TARGET_PASSWORD='the new server password'
sqlverify --source "postgresql://app@127.0.0.1:5416/app?schema=app" \
          --target "postgresql://app@127.0.0.1:5418/app?schema=app" \
          --out upgrade-report/ --source-is-a-copy --target-is-a-copy
```

With `--compare-effects` besides (both copies are written to, each call rolled back):

```sh
sqlverify --source "postgresql://app@127.0.0.1:5416/app?schema=app" \
          --target "postgresql://app@127.0.0.1:5418/app?schema=app" \
          --compare-effects --source-is-a-copy --target-is-a-copy --out upgrade-effects/
```

**Pairing.** Objects pair by the same schema and name; a function or procedure also by the same argument types
(`format_type` of each parameter), overload by overload: each pair of overloads is compared on its own and named
with its types, `f_fmt(integer)` and `f_fmt(text)`. A source overload with no target function of the same argument
types is left out with the types of both sides. The mapping file applies as between engines; `--package-naming` does
not (PostgreSQL has no packages). A trigger function (`RETURNS trigger`) is never called alone: it is compared through
its triggers, with `--compare-effects`; one that no trigger on a table of the compared schemas fires is listed as `a trigger
function that no trigger of the compared schemas uses: never called alone and compared through no trigger, so it is
not compared` (an event trigger's function: `an event trigger function: never called alone; event triggers (DDL) are
not compared`, or, when no event trigger of the database uses it, `an event trigger function that no event trigger of
the database uses: never called alone, so it is not compared`). The constructors that `CREATE TYPE ... AS RANGE` makes for the range type and its multirange type
(`floatrange(...)`, `floatmultirange(...)`, read from `pg_depend`) are listed as `made by the server for the range
type ... (a constructor that CREATE TYPE ... AS RANGE makes): not code of the application; not compared`. A function
with a `VARIADIC` parameter is called with that parameter's array after `VARIADIC` (`f(VARIADIC CAST('{"a","b"}' AS
text[]))`, the same as `f('a', 'b')`), with arrays of one, two and three elements (Unusual values), NULL and the
data's. An aggregate (`CREATE AGGREGATE`, `prokind` `a`) or a window function (`prokind` `w`)
of the schemas read is not compared: each is listed as left out, `an aggregate (CREATE AGGREGATE): computed over rows,
never called with values alone; this version does not compare aggregates` (and `a window function: ...`), with `; not
on the target` when the target has none of that name; its state and final functions are ordinary functions, compared
as such. Every routine the catalog holds is so either compared or listed.

**Types of the database.** A column or result of a type the database defines (an enum, a composite, a range, an
array of these, or a type of an extension such as `citext`) is named by its schema-qualified name, `upg.rating`, read
from `pg_type`, never by its object identifier, which differs between two servers; two such columns of one name
compare their values. An enum is named with its labels in order, `upg.rating (enum: 'low', 'mid', 'high')`: two enums
of one name whose labels differ, in their set or their order, are a difference, `SHAPE` for a view or a function
(`enum types whose labels differ: r (the enum type upg.rating has other labels: source 'low', 'mid', 'high'; target
'low', 'mid', 'high', 'top')`) and a difference of the call for a routine compared by its effects. A column of a
domain is reported by the server as the domain's base type. A PostgreSQL target of an Oracle, Db2 or SQL Server run
names its types the same way.

**Functions that change data.** In PostgreSQL a function is the usual way to write a procedure: it changes data
and returns `void`, `SETOF ...` or `TABLE(...)`, or has OUT parameters. With `--compare-effects` such a
function is compared by its effects, as a procedure is, and by what it returns as well: its rows (at most 100,000 of
a call, as every routine's) or its OUT values. It is left out only for another reason (dynamic SQL, the default deny,
the reasons of the effects listed above), and then that reason is given, as for a function of one value
(`dynamic SQL: ...`, `not called on a PostgreSQL source (default deny): ...`), not the shape of what it returns.
Without it what is found to change data is not called, on either side; a function that changes data, whatever
it returns, is listed as `changes data: source: INSERT; target: INSERT; compared by its effects only with
--compare-effects, --source-is-a-copy and --target-is-a-copy, which were not all given`. One whose texts give another
reason gets that reason, with and without `--compare-effects`: DDL (`never called: ... DDL (its own text)`), dynamic SQL, the default deny (a
session-level advisory lock among them), a read of the catalog; `does not return a single value` is given only when
nothing else keeps it from being compared. A function of one value whose own text both changes rows and runs DDL or
holds `COMMIT` is listed without that option as `changes data: source: INSERT; COMMIT; DDL; ...`, and with them as
`never called: ... COMMIT (its own text) ... DDL (its own text)`; it is called in neither run.

**What the source's role needs.** The same as an Oracle source: to read the catalog (`pg_proc`, `pg_class`,
`pg_attribute`, `pg_namespace`, `pg_type`, `pg_enum`, `pg_views`, `pg_matviews`, `pg_rewrite`, `pg_trigger`,
`pg_event_trigger`, `pg_constraint`, `pg_attrdef`, `pg_sequences`, `pg_depend`, `pg_inherits`, `pg_language`,
`pg_extension`, `pg_foreign_table`, `pg_foreign_server`, `pg_settings`, `pg_database`: objects, argument types, defaults, overloads, OUT parameters,
return types, set-returning functions, procedures, triggers with their table, timing, events and level), to read the
routines' texts (`prosrc`, from which it decides what may be called), to read the tables' rows (values from the data)
and to execute the routines; to set the session's time zone. With `--compare-effects` it must also be able to write the tables
the routines write (every call rolled back).

### What is and is not called on the source and the target

This section is about a run on two stated copies. Without `--compare-effects` both sides run read only, and what is
found to change data is not called on either side. A function
(whatever it returns: one value, `void`, `SETOF`, `TABLE`, OUT parameters; overloaded or not) whose own text, the
text of another overload of its name, or the text of any application routine it reaches (to any depth) changes data,
runs DDL or dynamic SQL, or falls under the default deny below, is called neither on the source nor on the target: it
is listed as left out with its reason, and where the only obstacle is that it changes rows, the reason says that it
is compared by its effects only with the door. When unsure, it is left out and
listed. A function that only reads, and returns one value, rows or OUT values, is compared as before.

Without `--compare-effects` every statement the tool sends to either side runs in a transaction declared `READ ONLY` (`BEGIN;
SET TRANSACTION READ ONLY`) and rolled back: every call, every view read, every catalog read and every read of a
table's rows, and the two reads made when the tool connects (the session's time zone, the server's version); both
sessions also have `default_transaction_read_only = on` (the target's report entry says so under `read_only`). Only
the tool's own session settings (`SET` and `RESET`: the session's time zone, date style, time limit, search path and
the planner settings it uses to read a view under another plan) run as they are. So each server itself refuses a
write to a table, and a sequence cannot move (`nextval` is refused in a read-only transaction). A call or view read
that a server refuses for that reason (SQLSTATE 25006, `read_only_sql_transaction`: an `INSERT` through a view that
calls a writing function, a `SELECT ... FOR UPDATE`) is not a difference: the object is listed as left out with the
reason `writes data: the source refused a write in the call's read-only transaction (...)` (or `the target refused`)
and the server's message; no further call of it is made on either side, and it is never retried without `READ ONLY`.
With `--copy-rows` the target's tables are written as asked, before anything is compared; its session is read only
again right after. With `--compare-effects` the target runs as between engines.

A read-only transaction does not stop everything: a routine can still take a value from a sequence, send a
notification, take a session-level advisory lock, sleep, set a setting for the whole session, or call routines that
act outside the transaction. So a function or view whose text, or the text of any application routine it reaches (to
any depth), is found to hold one of the following is left out and listed with the reason, not called or read. The rule is
default deny, in the style of the list for Oracle-supplied code (Oracle-supplied code: default deny): every routine of
`pg_catalog` a text calls must be on a list of PostgreSQL-supplied routines known to change no data, to act nowhere
outside the transaction and to leave nothing behind its rollback (`src/sqlverify/pg_builtins.py`, `PURE`: 418 names,
by what they are for: text (the hash functions `hashtext` and `hashtextextended` among them), numbers, formatting,
dates and times, arrays, JSON, aggregates, window functions, ranges, full-text search, XML, network addresses, casts,
read-only inquiries such as `has_table_privilege`, `unicode_assigned` and `pg_walfile_name`, and transaction-level
advisory locks). A name that is no routine at all (a keyword, a type's modifier, an alias) is not a call. A routine
that takes a transaction-level advisory lock (`pg_advisory_xact_lock` and the like) is called, and its record says
so: the lock ends with the call's rolled-back transaction, and a call that waits for a lock another session holds
runs out of time (`--call-timeout`).

#### What runs without a call by its name

On either side, a PostgreSQL database runs code that no text calls. The tool asks the catalog where that is so and
reads the code behind it like any other: the check and the default of a domain, a cast, an operator, an operator class
and a range type that the application defines, a parameter's default, a row policy, and a view of a schema that the URL
does not name. When that code takes a sequence's value, acts outside the call (`dblink`, a file, another session), runs
dynamic SQL or is not read, every function and view that may reach it is left out, with the place in the reason: `runs
code through the check of the type app.order_no: calls util.log_it, code of a schema that is not read: what it does is
unknown`. A function or view may reach a type when it names the type, or a table, a view or a routine that holds it; an
operator when its sign stands in the text. Name the schema of your helpers in the URL to have their code read. With
`--compare-effects` a table is not written when a rule of it writes, or when one of its defaults, checks, indexes, rules, column types or trigger
conditions leads to such code, or a trigger function of it is not written in PL/pgSQL; `--copy-rows` does not copy into it, and a table with such a
row policy is not read. A routine that runs a query given to it as text (`query_to_xml`, `ts_stat`, `crosstab`) or that
reads a view or a type named in a text (`table_to_xml`, `pg_input_is_valid`) is not called. Nor is one whose text may set `extra_float_digits`. An ordinary domain, operator
or default changes nothing. Where an object of PostgreSQL's own was changed or runs code of somebody else (a replaced
function, a check or a default set on a type of `information_schema`, an own operator made the negator of one of
PostgreSQL's), any query may run that code: the run ends before anything is read or called, with exit code 2 and the names. So it
ends when a function was added to `pg_catalog` under a name that SQL calls without writing it: `btrim` for `TRIM(x)`, `timezone` for
`AT TIME ZONE`, `like_escape` for `LIKE ... ESCAPE`. It ends too when a function or an aggregate was added there under a name that
the tool calls itself (`count(text)`), or an operator or a cast over the types of the catalogs' own columns (`name`, `oid`). A database that holds the old script of implicit casts to
text (`pg_catalog.text(integer)` ..) is left out whole; made `WITH INOUT AS IMPLICIT` on both copies, such casts run no function
and are compared (known issues).

Which application routines a text calls (`sources.Units`) is read where a routine's name stands in call position:
followed by `(`. On PostgreSQL every name of a routine of the application before a `(` counts, whatever stands around it
(also `AS t(a, b)` when a routine is named `t`, and `SUBSTRING(` or `VALUES (` when one has that name), except the table of `INSERT INTO t (...)` and the columns of `ON CONFLICT
(...) DO`; `"create"(x)`, quoted, is a call; a routine that takes one argument, called as `x.f` or `(expression).f`, counts too. When two schemas read hold routines of one
name, each is read apart (`schema.name` in a reason): a qualified call reaches that schema's, an unqualified one those
of the schemas of its search path that hold it (the routine's own `SET search_path`, else the schemas read and
`public`). On Oracle, SQL Server and Db2, where a routine may be called without parentheses, a unit's name anywhere
in a text is a call, except a word of the grammar in its place (`DELETE FROM`, `CREATE TABLE`). In PostgreSQL text a
dollar-quoted string (`$$...$$`, `$tag$...$tag$`) is a literal like any other, whatever it holds (a quote, another
tag); the body of a `CREATE FUNCTION` or a `DO` block written in one is read as code. Other engines have no dollar
quotes: in Oracle text `$$name` is an inquiry directive, and every branch of conditional compilation (`$if ... $then
... $else ... $end`) is read as code.

| what the text holds | the reason in the report |
|---|---|
| `nextval`, `setval` | `a sequence` |
| `pg_notify`, the `NOTIFY` statement | `sends a notification (pg_notify), which acts outside the call`; `sends a notification (NOTIFY), which acts outside the call` |
| session-level advisory locks (`pg_advisory_lock`, `pg_try_advisory_lock`, their `_shared` and unlock forms) | `a session-level advisory lock, held after the rollback, which acts outside the call` |
| `pg_terminate_backend`, `pg_cancel_backend`, `pg_reload_conf` and the like | `an action on other sessions or on the server, which acts outside the call` |
| `dblink` and its family | `a call to another database (dblink), which acts outside the call` |
| `lo_import`, `lo_export`, `pg_file_write` | `a file of the server (lo_import, lo_export, pg_file_write), which acts outside the call` |
| a foreign table (`postgres_fdw` or another foreign-data wrapper) | `reads or writes the foreign table S.T (server X), which reaches another server` |
| `COPY ... TO` or `FROM` a file or a program | `COPY (to or from a file or a program of the server), which acts outside the call` |
| `pg_sleep` with more than 1 second or a time not written as a number; `pg_sleep_for`, `pg_sleep_until` | `sleeps (pg_sleep) for more than 1 second or for a time not written as a number`; `sleeps (pg_sleep_for): ...` |
| `set_config` whose third argument is not written `true` | `sets a setting for the whole session (set_config with is_local not written true), which outlives the call` |
| `SET` without `LOCAL`, `RESET`, `DISCARD`, `LOAD` | `sets the session's configuration (SET without LOCAL, RESET, DISCARD or LOAD), which outlives the call` |
| `pg_read_file`, `pg_ls_dir`, `pg_stat_file` and the like | `reads the files of the server (pg_read_file), which act outside the call` |
| large objects (`lo_get`, `lo_create`, `lo_put`, ...) | `a large object (lo_get), stored outside the tables read` |
| `setseed`; `txid_current`, `pg_current_xact_id`; `pg_stat_reset` and its family | `sets the session's random seed (setseed), ...`; `assigns a transaction id (...)`; `resets the server's statistics (...)` |
| any other routine of `pg_catalog` | `calls X, a PostgreSQL-supplied routine that is not on the list of routines known to change no data and to act nowhere outside the call` |
| a routine of an extension | `calls X of the extension E, whose code is not read` |
| a routine of a schema that is not read | `calls S.X, code of a schema that is not read` |
| a name before a `(` that is no routine of the database, no word of the grammar, no alias and no cursor | `calls X, which is no routine of the database that the catalog shows and no word this version knows: what it does is unknown` |
| a statement whose first word is none of SQL's or PL/pgSQL's that this version knows; a `DO` block given as a quoted string | `holds a statement that begins with X, which this version does not read: what it does is unknown`; `runs a DO block whose text is not read ...` |
| a routine in another language than SQL and PL/pgSQL | `is written in the language L, which is not read: what it does is unknown` |
| dynamic SQL (`EXECUTE`) | `dynamic SQL` (as between engines) |
| `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `TRUNCATE`, `COMMIT`, `ROLLBACK`, DDL | `changes data: ...` (as between engines) |

A function left out for one of these reasons alone is listed as `not called on a PostgreSQL source (default deny):
source: ...`, a view as `not read on a PostgreSQL source (default deny): ...`, and one that reaches an application
routine with such a reason as `calls f (...)`. A routine that reads a relation of the catalog (`pg_class`,
`pg_proc`, a view of `information_schema` and the like, or a function such as `pg_get_viewdef`) stays left out in
upgrade mode, not compared: `not comparable: reads PostgreSQL's own catalog, which two servers do not hold alike (the
identifiers of the objects, and from one major version to another the catalog's columns and PostgreSQL's own
objects): source: pg_attribute, pg_class; target: ...`. A name merely qualified with `pg_catalog` (an operator such
as `OPERATOR(pg_catalog.||)`, a function such as `pg_catalog.upper`, a type such as `pg_catalog.text`) reads no
catalog and is no reason, in upgrade mode or between engines. The target's texts are read as those of every PostgreSQL
target (What it does and does not do, above): what is not read leaves a function out, what the rollback undoes does
not.

With `--compare-effects` the same list applies to the routines compared by their effects and to the routines their triggers
reach, except the sequences, whose moves are reported (Values that differ by nature; Sequences that moved).

**Errors on both sides.** With the same engine on both sides the SQLSTATE of an error is comparable: a call, a
view read or a trigger's statement that fails on both sides with different SQLSTATEs is a difference (a function or
view `DIFFERENT`, a routine compared by its effects or a trigger's statement `DIFFERENT EFFECTS`), with both errors
as evidence and the reason naming both SQLSTATEs (`SQLSTATE XX000 on the source, 10608 on the target`); the messages'
text is not compared, and two errors with the same SQLSTATE count as agreement, as before. An error of class 08 (a
lost connection), 53 (insufficient resources) or 57 (a statement time limit) on either side is never such a
difference. Between two engines this does not apply.

**The guard.** Each call with `--compare-effects` runs in a transaction the tool opens (`BEGIN`, `SET TRANSACTION READ
WRITE`, then a savepoint). Inside a transaction block that the client opened, PostgreSQL refuses `COMMIT` and
`ROLLBACK` in a procedure: the procedure fails with SQLSTATE 2D000, `invalid transaction termination`, and nothing is
committed (a function can never commit). That is how a commit is prevented. It is also how it is detected: on a
PostgreSQL source a call refused with 2D000 stops the whole run at once with exit code 2, naming the routine and the
side (`the guard stopped the run: procedure p_commits(...) on the source tried to end the transaction the tool
opened ...`), as the guard stops a run on Oracle. The transaction id is then checked after every call as on every
engine (`pg_current_xact_id_if_assigned()`). A routine whose text holds `COMMIT` or `ROLLBACK` is left out before any
call; the stop happens only when the reading of the text missed one (`tests/test_upgrade_live.py` forces it).

### Limits on the source

The limits are those of every source: `--call-timeout` per call (`SET LOCAL statement_timeout` in the call's
transaction), a routine 3 of whose calls reach it gets no further call, `--statement-timeout` per view read and per
statement, at most 100,000 rows held per call (read through a cursor of the server, in batches), a connection lost
during a call (the session is opened again, read-only again, and the call is made once more). The named causes of
upgrade runs are in [docs/UPGRADE_CAUSES.md](docs/UPGRADE_CAUSES.md): 115 documented changes between PostgreSQL major
versions taken from the whole release notes of 17.0 and 18.0 (46 of 17, 69 of 18), changes of behaviour and things new
in the newer version (an error on the source only), each reproduced on 16.16, 17.12 and 18.7 and named only when the
evidence shows it; each names the release-note item it rests on, which the report prints under the cause.

## Accepting differences and signing off

A migration is signed off by people. After the first run some differences are bugs to fix and some are known and
acceptable. An acceptance file records the second kind, one entry per object with a reason and who accepted it; it
also states the tolerance rules. Each run can be compared with the last one, and each report of a run opens with a
sign-off summary (a `--plan-only` report opens with a plan summary instead: what a run would compare and what has no
counterpart; nothing was compared or called, so there is nothing to sign). Nothing here changes how an object is
compared or called: the acceptance file, its rules and the comparison with an earlier report change what counts and
what the report says, not the calls (`--recheck` chooses which objects run). Without these options the workflow
changes a run in two ways: an object that reaches a clock or a random value (see Repeatable runs, below) is read or
called again more than one second later and its reason gains a note that its values depend on the clock or on chance,
and the report gains the sign-off summary at its top. What else version 0.2.0 changes in a run with the options of
0.1.0 is listed in `CHANGELOG.md`.

### The path, run by run

The commands assume the passwords are set as in Use, above.

**1. First run, and the start of an acceptance file.** `--write-acceptance` writes, after the run, one entry per
object that differs, each with an empty reason and an empty `by`. The file is never overwritten: name a new one.
Each entry is pre-filled with the object's name as the report prints it, its `kind` (`view` or `function`) and, for a
view `DIFFERENT` at that run, `columns` set to the columns that differed in that run; a comment above it gives the
verdict and the reason. For example:

```toml
# DIFFERENT: 3 rows differ (3 on the source only, 3 on the target only)
[[accept]]
object = "c_invoice_v"
kind = "view"
columns = ["DISCOUNT", "TOTAL"]
reason = ""
by = ""
# until = 2027-12-31
```

```sh
sqlverify --source "oracle://APP@127.0.0.1:1521/FREEPDB1" --target "postgresql://app@127.0.0.1:5432/app?schema=app" \
          --out run1/ --write-acceptance accept.toml --source-is-a-copy --target-is-a-copy
```

Each entry also holds a `fingerprint` of the code accepted (below). A table and event of which every statement was refused
on both sides, by a check of the application's own for example, gets an entry too: such a run is not clean, because
what the triggers do was not compared. Most often the check asks for the account that the tool logs in with: give it its
row in the application's own user table on both copies, or make a row that the check lets through, and run again. Where
that is not possible, accept the entry.

**2. Reasons.** Open `accept.toml`. Delete each entry you do not accept (its object keeps counting), and write a
`reason` and a `by` in each entry you keep; give it an `until` date, and turn on the tolerance rules you want in
`[rules]`. Whether an entry names columns is your choice: the pre-filled `columns` accept a view only while it differs
in those columns alone (a new column that differs is then not accepted and counts); delete the line to accept any
difference of the view, or shorten the list to accept fewer columns. A file in which any entry still has an empty reason or `by` stops the run with
exit code 2 and names every such entry. An entry whose object agrees once you turn a rule on is reported as `no
longer differs` (Entries that no longer fit, below): delete it. Given with `--accept`, `--write-acceptance` instead starts from that file: its
rules and every entry as they are, with a fingerprint where one that applied had none (each with a comment saying whether it applied and, if not, why), then an entry for
each difference no entry accepts; an object whose entry no longer fits gets no second entry. Above a function's
entry, comments give where the arguments of its calls that found the difference come from, whether, in the calls
made, only calls that pass an empty string differ (the rule `empty_string_as_null` does not cover what a function
received), and how many of its calls were not compared; the functions `CANNOT TELL` because their result is too long are listed at the
end, in a comment, without an entry: they do not differ, so there is nothing to accept.

**3. The accepted run, compared with the first.**

```sh
sqlverify --source "oracle://APP@127.0.0.1:1521/FREEPDB1" --target "postgresql://app@127.0.0.1:5432/app?schema=app" \
          --accept accept.toml --previous run1/report.json --out run2/ \
          --source-is-a-copy --target-is-a-copy
```

**4. Fix, then recheck.** After a fix on the target, `--recheck` runs only the objects that were not in agreement
in the report given (rows are still checked, and copied with `--copy-rows`), and compares with that report:

```sh
sqlverify --source "oracle://APP@127.0.0.1:1521/FREEPDB1" --target "postgresql://app@127.0.0.1:5432/app?schema=app" \
          --accept accept.toml --recheck run2/report.json --out run3/ \
          --source-is-a-copy --target-is-a-copy
```

**5. The run for sign-off**: a full run (a recheck is never clean for sign-off: it runs only some objects), compared
with the last full one. "The last full run" is the most recent run made without `--recheck`, `--only`, `--exclude`
and with `--objects` naming views and functions (run2 in this example; run3 was a recheck). Compared with a recheck's
report instead, every object the recheck did not run would be NOT RUN BEFORE rather than compared. `report.md` opens
with the sign-off summary.

```sh
sqlverify --source "oracle://APP@127.0.0.1:1521/FREEPDB1" --target "postgresql://app@127.0.0.1:5432/app?schema=app" \
          --accept accept.toml --previous run2/report.json --out signoff/ \
          --source-is-a-copy --target-is-a-copy
```

In a build pipeline, `--exit-on-new` with `--previous` (or `--recheck`) makes the exit code 1 only for a difference
that is new or changed since the previous report and not accepted (see the table of exit codes in Use).

### The acceptance file

TOML, passed with `--accept FILE`. It holds a table `[rules]` (optional) and one `[[accept]]` table per accepted
object, and nothing else. A complete example:

```toml
[rules]
significant_digits = 15
trailing_blanks = true
empty_string_as_null = true
timestamps_to_the_second = true
number_edges_set_aside = true

[[accept]]
object = "c_invoice_linetax_v"
columns = ["discount"]
reason = "Oracle keeps 40 digits of the division; the invoice prints 2"
by = "the database administrator"
until = 2027-03-31

[[accept]]
object = "pkg_price.label(number)"
kind = "function"
reason = "the port formats the label; the screens show the same text"
by = "the application owner"

[[accept]]
object = "rv_c_invoiceline"
reason = "known: a function returns NULL on Oracle and '' on PostgreSQL"
by = "the database administrator"
```

| key | in an `[[accept]]` table |
|---|---|
| `object` | required: the object's name exactly as the report prints it in the heading of the object (`### c_invoice_v (view): DIFFERENT`), which is lower case and without its schema: a view or function as `c_invoice_v`; when both sides are read in more than one schema, the report prints `schema.name` (`app.c_invoice_v`) and the entry must too; a function of an Oracle package as `package.function` (`pkg_price.net`); one of several overloads with its parameter types as the report prints it (`pkg_price.label(number)`). Case and blanks are ignored when an entry is matched (`PKG_Price.Label( NUMBER )` names the same object) |
| `kind` | `view`, `function`, `procedure` or `trigger` (a table and an event, `orders:update`); needed only when two objects of other kinds share the name (otherwise the entry names more than one object and accepts nothing) |
| `columns` | views only: a list of column names, compared ignoring case (`["discount"]` and `["DISCOUNT"]` are the same). The entry then accepts the view only when it is `DIFFERENT` and every column that differs is in the list; a difference in any other column, a `SHAPE` or an `ERROR ON ONE SIDE` is not accepted and counts. Without `columns` the entry accepts any difference of the object |
| `cannot_tell` | `trigger` only: the entry accepts a table and event of which every statement was refused on both sides (`CANNOT TELL`: the triggers were not compared). It holds the start of that reason, as `--write-acceptance` writes it, and needs a `fingerprint`. No other `CANNOT TELL` can be accepted |
| `fingerprint` | 16 characters that `--write-acceptance` writes: they stand for the code that was accepted, on both sides, with its attributes (the object's own definition, for a PostgreSQL view its options too, for a table and event the triggers of the table and their functions, and the code of the schemas read that these name). When that code changes, the entry does not fit any more and the object counts again. An entry without one (a file written before 0.4.2) goes on accepting its object whatever its code becomes; one line of the report and on the screen says how many entries do |
| `reason` | required, not empty: why the difference is accepted |
| `by` | required, not empty: who accepted it |
| `until` | a date (`2027-03-31`, or the text `"2027-03-31"`): the last day the entry holds. From the next day, by the date (UTC) on which the run started, it has lapsed and accepts nothing |

Rules for the file, each of which stops the run before any connection with exit code 2 and a message naming the
entry: it must be valid TOML in UTF-8; it may hold only `[rules]` and `[[accept]]`; an entry may hold only the keys
above, with values of the types above; `reason` and `by` must be present and not empty (every entry that lacks one is
named in the message); two entries may not name the same object; in `[rules]`, `significant_digits` is a whole number
from 1 to 100 and the other four are `true` or `false`.

An accepted object is still compared, called and reported like any other. It is listed in the report's section
Accepted differences with its entry and its evidence, and it does not count towards exit code 1.

### Tolerance rules

Each rule is off unless `[rules]` turns it on. A rule is applied only when two values are compared (a view's values,
a function's two results), and only to a pair of values that differ under the strict rules of What the comparison
does, exactly. Every compared object is then read twice: strictly, and under the rules in force. The report gives both
readings for every object and counts, per rule, the value pairs that differ strictly and agree under that rule. The
reading under the rules decides the exit code and the sections; the strict one is kept beside it (`strict` in
`report.json`).

A value pair agrees under the rules when it agrees under ONE of them alone: rules are never chained. A pair that
differs in any other way stays a difference whatever rules are on.

| rule | two values agree when | still a difference |
|---|---|---|
| `significant_digits = N` | both are numbers (exact or floating, on both sides) and, each rounded to N significant digits, they are equal. Rounding is to the nearest, a tie away from zero: at 5 digits `1.23455` is `1.2346` and `-1.23455` is `-1.2346` | two whole numbers (`1234567` against `1234568` differ at any N: the rule is for the digits of results, not for counts and keys); another sign (`-1.5` against `1.5`); zero against anything but zero (`0` against `0.000000001`); another power of ten (`1.5E10` against `1.5E11`); `1.23455` against `1.2345` at 5 digits (rounding, not cutting) |
| `trailing_blanks` | both are texts and they are equal once the blanks at their ends are removed (`'A1    '` against `'A1'`; a single blank against `''`) | a blank at the start or inside (`' A1'`, `'A 1'`); a tab, a line end or a no-break space at the end; another case; a blank against NULL |
| `empty_string_as_null` | one is NULL and the other the empty text `''` | NULL against a blank `' '` or any other text, even with `trailing_blanks` on |
| `timestamps_to_the_second` | both are timestamps (with or without a zone, or dates) or both times of day, and either they fall in the same whole second once each fraction is dropped (`10:00:00.7` against `10:00:00`: a fraction cut, as Oracle's `CAST(... AS DATE)` does), or one is a whole second and the other, rounded to the nearest second with half a second rounded up, is that second (`10:00:00.7` against `10:00:01`, `23:59:59.6` against `00:00:00` of the next day: a fraction rounded, as PostgreSQL's `timestamp(0)` does) | two values more than a fraction apart (an hour, a day); `10:00:00.4` against `10:00:01`; a timestamp against a text |

For a view, the rows that differ strictly are matched again under the rules: a source row and a target row match when
every pair of their values agrees strictly or under a rule. A rule never changes a row count, a column's name or a
type that cannot hold the same value: a view of another shape stays `SHAPE`. The columns that still differ, the rows
found on one side only and the pairs shown as evidence are those of the reading under the rules; the strict evidence
is kept too. For a function, a call whose two results differ strictly and agree under a rule counts as the same in
the reading under the rules, and is marked with the rule in the list of calls (its outcome stays the strict one). An
object `UNDEFINED ON THIS DATA` stays undefined whatever the rules: they are not applied to the test of whether one
side's own result changes. An object whose strict reading differs and whose reading under the rules does not is listed
in the section Objects that agree only under the rules in force. A rule never touches a call that was not compared: a
call set aside because one side's result is too long (`too_long`) or not made because an argument does not fit
(`not_fit`) is the same in both readings. `empty_string_as_null` is not the flag for functions where, in the calls
made, only calls that pass an empty string differ (see Text, NULL and the empty string).

One rule reads calls, not value pairs:

| rule | what it does | what it leaves |
|---|---|---|
| `number_edges_set_aside` | a call of a function or of a routine compared by its effects, outputs or rows, or a statement on a trigger's table, that passes a number at the edges of the engines' number types (the values labelled `a number at the edges of the engines' number types`, How functions are called) and is not in agreement (a value or an effect differs, or it failed on one side only) is set aside in the reading under the rules: neither a difference nor an agreement. The verdict rests on the other calls, and its reason says how many were set aside (`set_aside_under` on each such call in `report.json`; counted under the rule in `agree_only_under`). An object every judged call of which was set aside is `CANNOT TELL` | a call with such a number that agrees (it still counts as one); a call that differs and passes no such number; views (no such number is passed to them). It is the rule for objects flagged `differs_only_at_number_edges` (Known limits): the differences of the engines' own number types, which almost any routine that stores a number shows, set aside so that they do not hide the rest |

### Entries that no longer fit

An entry is never applied by a guess, and never ignored. An entry that does not accept its object now is listed in
the report's section Acceptance entries that no longer fit, in `report.json` (`no_longer_fit`, each with `kind` and
`detail`) and on standard error, with one of these kinds:

| kind | when |
|---|---|
| `no longer differs` | the object is compared and does not differ now (under the rules in force): the entry is no longer needed |
| `object does not exist` | no view or function of that name (and kind) was compared, and none is left out by name except as present on one side only |
| `not for these texts` | the code of the object is another now than the `fingerprint` of the entry stands for, or the entry has `cannot_tell` and no fingerprint: read the object again; the message gives the fingerprint to write |
| `routine now has a verdict` | the entry has `cannot_tell`, and the statements were compared in this run |
| `CANNOT TELL for another reason` | the entry has `cannot_tell`, and its reason is not the start of the reason of this run |
| `lapsed` | the run started after the entry's `until` date; the object counts again |
| `differs outside the accepted scope` | the entry names columns, and the view also differs in another column, differs by rows on one side only (no column differs), or is `SHAPE` or `ERROR ON ONE SIDE`: the object counts, the difference outside the columns is reported |
| `names more than one object` | a view and a function share the name and the entry gives no `kind` |
| `object left out in this run` | the object exists on both sides but is left out (for example: it reads a table whose rows differ); the reason is given |

When two kinds hold (a lapsed entry whose object no longer differs), `kind` is the first that holds in this order:
names more than one object; object does not exist or object left out in this run; lapsed; no longer differs or
differs outside the accepted scope. The others are listed under `also`. An entry whose object was not run because of
`--recheck`, `--only`, `--exclude` or `--objects` (an entry without `kind` when only views or only functions are
compared) neither fits nor fails: it is listed as such in `acceptance.entries` and below the table.

### Since the last run

With `--previous REPORT` (or `--recheck REPORT`), the report gains the section Since the last run, worked out from the
earlier `report.json` alone. Each object is in one of five states in each run, from its reading under the rules in
force in that run:

| state | the object's reading |
|---|---|
| differs | `DIFFERENT`, `SHAPE` or `ERROR ON ONE SIDE` |
| agrees only under the rules | it agrees under the rules in force, and its strict reading differs |
| agrees | `SAME ON n` or `NO DIFFERENCE IN n CALLS`, strictly |
| undefined | `UNDEFINED ON THIS DATA` |
| cannot tell | `CANNOT TELL` |

| category | meaning |
|---|---|
| NEW | it differs now; before, it agreed (strictly or only under the rules) or could not be told |
| FIXED | it differed before; now it agrees (strictly or only under the rules) |
| CHANGED | it differed before and differs now, in another way: another verdict (`DIFFERENT` before, `SHAPE` now); or, for a view `DIFFERENT` both times, another set of columns that differ (names compared ignoring case); or the same verdict with other evidence: its fingerprint (below) is not what it was, that is, for a function, a call not in agreement now that was in agreement or not made before, a call not in agreement before that agrees or is not made now, or a call not in agreement in both runs with another outcome or other results; for a view, other rows on one side only (other rows, or the same rows with other values), or another row count or other column types. Also: agreement under the rules gained (it agreed strictly before, and agrees only under the rules now) or lost (the reverse); a function moving from or to a difference only through calls one run did not compare (below); and every other change to or from undefined or cannot tell not listed in NEW |
| UNCHANGED | the same state, and, when it differs, the same verdict and (a `DIFFERENT` view) the same columns |
| APPEARED | compared now and not before (for example: the view was created on the target, or was left out before) |
| DISAPPEARED | compared before and not now; the detail says why when it is left out now |
| NOT RUN NOW, NOT RUN BEFORE | paired on both sides but not run in one of the two runs (`--recheck`, `--only`, `--exclude`, `--objects`): never counted as APPEARED or DISAPPEARED. Every object listed as not run now (`not_selected`) is NOT RUN NOW, also when the previous report did not compare it (it was left out there, or is not in it), so the section counts as many as the sign-off summary's "not run"; an object of the previous report of a kind not compared now (`--objects`) is NOT RUN NOW too, and the summary names those apart |

An object variable by nature (Objects that reach a clock or a random value, above) is compared by its stable part
alone: the rules of this paragraph and the next do not apply to it. Any other object undefined on this data in
either run is never NEW or FIXED: undefined both times is UNCHANGED, and undefined in one run only is CHANGED. An object that differs both times with the same verdict (and, a view, the same
columns) is UNCHANGED only when its fingerprint is the same; otherwise it is CHANGED, and the detail says why, for
example "the same verdict (DIFFERENT), other evidence: 3 calls differ that agreed before; 2 calls that differed before
now differ otherwise (another outcome or other values)", or, for a view, "12 rows on one side only that were not
before; 12 rows on one side only before that are not now". A repair that turns a NULL into a 0 where the source
gives 80 is therefore CHANGED, and so counts with `--exit-on-new` when no acceptance entry covers the object. An
entry without `columns` (or with the columns that still differ) keeps accepting it: such an object does not count
with `--exit-on-new`, and the sign-off summary lists it among the accepted objects new, changed or appeared since the
last run (`accepted_changed_since_last_run`), which an administrator should review before signing: each is a
difference that an entry accepted as it was before.

The fingerprint (`fingerprint` in `report.json`, with `sha256`, the number of `items` and what they are; under
`strict` for the strict reading) is recorded on every object whose reading differs, for the strict reading and for
the reading under the rules in force, and Since the last run compares the fingerprints of the readings that decide
the verdicts. It is computed over everything the object found, not over the evidence the report shows: for a
function, every call not in agreement in that reading (outcome `differs`, `error_source`, `error_target` or
`not_comparable`; a call that agrees under a rule is in agreement in the reading under the rules; for a function
whose values are not repeatable, only the calls with a stable one-sided outcome; never a call proposed by the model
mode), each as its arguments, its outcome and its two results (a value as the comparison reads it, an error by the
first line of its message; for a call with a stable one-sided outcome, only the side that fails or returns NULL and
its result, since the other side's value moves); for a view, every row found on one side only (its side and the whole row, over the
columns compared), the columns that differ, the row counts and the names and types of the columns of both sides; for
a view that fails on one side, the side and the first line of its error. The items are written as canonical JSON and
sorted before they are hashed (SHA-256), so the fingerprint does not depend on the order in which rows were returned
or calls made, and two runs on unchanged databases give the same one (for an object variable by nature, because
it holds only its stable part). A view also keeps a 16-character hash of each
row on one side only (`fingerprint.rows`, up to 20000 rows; beyond that only the fingerprint, and the detail says the
rows are not what they were without counting them; a view variable by nature keeps none). Objects `UNDEFINED ON THIS DATA` or `CANNOT TELL`, being
variable by nature or without anything found, have none. A previous report written by an earlier version has no
fingerprints: an object that differs in both runs with the same verdict is then UNCHANGED as before, and the section
says above its table that such a change cannot be seen for it. When the rules in force differ between the two runs, or the endpoints differ,
the section says so above its table: a reading may have changed with the rules.

A function is never NEW or FIXED by calls that one of the two runs did not compare: calls set aside because one
side's result is longer than its SQL returns (`too_long`), or not made because an argument does not fit its parameter
(`not_fit`) or because earlier calls of the routine ran out of time (`not_made_time_limit`). The calls of the two runs are matched by their arguments. A function that differed before is CHANGED,
not FIXED, when a call that found the difference then (differs, error on one side, not comparable) was set aside or
not made now: an earlier version that reported an Oracle ORA-06502 at the `RETURN` as `ERROR ON ONE SIDE`, or called a
date Oracle reads as another day, is not fixed by this version's setting that call aside. A function that differs
now is CHANGED, not NEW, when every call that finds the difference was set aside or not made before. A function
`CANNOT TELL` because every call it could judge was set aside as too long is in the state cannot tell like any
other: from a difference it is CHANGED (never FIXED), the detail saying so, and to a difference it is NEW only when
a call that finds the difference now was compared before. With `--exit-on-new`, CHANGED counts as NEW does, so none
of this hides a difference from the exit code. When the previous report lists no calls for a function, a move from
a difference is CHANGED whenever calls were set aside or not made now. The detail of a function that differs now
gives where the arguments of its calls that find the difference come from (`values_from`), and says when, in the
calls made, only calls that pass an empty string differ.

`--exit-on-new` counts every object that differs now, is not accepted, and is NEW, CHANGED or APPEARED: a
same-verdict change of evidence (CHANGED) stops the pipeline as a new difference does.

A report written by version 0.1.0 is read too: it has no strict reading (so it holds no
object that agrees only under the rules), no rules, and no list of objects not run (an object it lacks counts as
APPEARED). A file that is not JSON, is not a `report.json` of sqlverify, was written by `--plan-only`, or holds an
object without a name, a kind (`view`, `function`, `procedure` or `trigger`) or a verdict this version knows, stops the run with exit code 2.

### Recheck

`--recheck REPORT` runs only the objects whose verdict in that report is not `SAME ON n` or `NO DIFFERENCE IN n CALLS`
(the objects that differ, accepted or not, and those undefined or that cannot be told; an object that agreed only
under the rules agreed). Every other object paired on both sides is listed as not run (`not_selected` in
`report.json`, and NOT RUN NOW in Since the last run); objects left out in that report, and objects not in it at all,
are not run, and are listed in both places too. The check of the tables (and `--copy-rows`) is made as in any run. Unless `--previous` names another
report, the recheck is compared with the report it rechecks. A recheck is never clean for sign-off. The objects to
run are chosen by name from the report: `--recheck` may be given a report made against another target database (a
copy, the next environment); nothing stops it, and Since the last run then says above its table that the target
differs ("the target differs: before ..., now ..."), and the source likewise. Read its categories with that in mind. A function
`CANNOT TELL` because its result is too long is run again; a function `NO DIFFERENCE IN n CALLS` with calls set aside
as too long or not made is an agreement and is not, and the list of objects not run gives how many of its calls were
not compared (running it again would set them aside again).

### The sign-off summary

The first section of `report.md`, and `signoff` in `report.json`:

- whether the run is clean for sign-off, and if not, why: it is clean when something was compared, no object differs
  that is not accepted,
  every object paired on both sides was run (no `--recheck`, `--only` or `--exclude`, and `--objects` naming both
  views and functions), no table changed during the function calls, every constant was tried, on no table and event
  every statement was refused on both sides (unless an entry accepts that), and the Oracle source has no row policy;
- the counts: differences not accepted (in `report.md` the first 30 by name, then "and N more, not named here:
  report.json lists them all (signoff.not_accepted)"; `report.json` lists every one), accepted, and of the accepted
  objects those NEW, CHANGED or APPEARED since the last run (`accepted_changed_since_last_run`, each with its category
  and detail; the first 30 named in `report.md`): an entry keeps accepting an object whose difference changed, so an
  administrator should review each of them before signing; objects that agree only under a rule and the value
  pairs per rule, the rules in force, new, changed, fixed, appeared and differing, and disappeared since the last run,
  undefined, cannot tell, the objects variable by nature (`variable_by_nature`, and of them those that differ and
  are not accepted: their verdicts follow their values, see Objects that reach a clock or a random value), left out,
  not run (with how many are NOT RUN NOW in Since the last run), and acceptance
  entries that no longer fit; the exit code and what it means for the options in force (`exit_code_meaning`: with
  `--exit-on-new` and exit code 0, "nothing new or changed since the previous report differs that is not accepted",
  then how many differences not accepted remain and their categories); of the
  functions that differ and are not accepted, those where, in the calls made, only calls that pass an empty string
  differ (`differ_only_with_empty_string`, each marked in the list) and their calls that found the difference by where their
  arguments come from (`differing_calls_by_origin`, the `values_from` labels); of the objects that differ and are not
  accepted, those where, in the calls made or statements run, only those that pass a number at the edges of the
  engines' number types differ (`differ_only_at_number_edges`, each marked in the list); the functions `CANNOT TELL` because
  every call they could judge was set aside as too long (`cannot_tell_too_long`, counted within cannot tell); the
  function calls set aside as too long and not made because an argument does not fit; the objects in which floating
  values were compared and those in which some value pair agreed only at the built-in float tolerance
  (`objects_with_float_values_compared`, `objects_agreeing_only_at_float_tolerance`; Numbers, below);
- the record an audit needs: the sqlverify version, both endpoints (user, host, port, database and schemas as given;
  never a password), the schemas actually read on each side (`record.source.schemas`, the source schema or owner;
  `record.target.schemas`, the application schemas, and `record.target.package_schemas`, the schemas named after
  Oracle packages that were read), both engines' versions, the start and end time (UTC), the path as it was given
  on the command line and the SHA-256 of the acceptance file (`record.acceptance_file.path`, with its file name under
  `file`), of the mapping file (`record.mapping_file.file`) and of the previous report (`record.previous_report.path`),
  and the rows held identically (rows, and tables held identically of the tables on both sides; a PostgreSQL
  partition's rows, or an inheriting table's, are counted once, in their parent's count when the parent is held
  identically).

Undefined objects, objects that cannot be told and objects left out do not make a run unclean: they are counted in
the summary, to be read before signing. When objects were left out, the summary's first sentence says so with their
number: `Clean for sign-off for the 12 objects compared; 23 objects were left out and are not covered.`

### Repeatable runs

Two runs on unchanged databases with the same options make the same calls with the same arguments and put every
object in UNCHANGED; every object that is not variable by nature gets the same verdict and the same evidence in both.
The values of an object variable by nature may differ between the two runs, and with them its verdict (a code of the
current 30 seconds that the port computes wrongly is `DIFFERENT` when both reads fall in one window, and `UNDEFINED ON
THIS DATA` when they fall in two): Since the last run compares only its stable part, which is the same, so it is
UNCHANGED too. What makes this so: every set of values read from the data is read in a fixed order (`ORDER BY` every
column, or a hash of the values); the rows left over by a comparison are sorted before they are matched and shown; an
object that reaches a clock or a random value is read or called again after more than one second (Objects that reach
a clock or a random value), so that a clock of seconds is seen to move on every run; and such an object is variable by
nature, compared between runs by its stable part alone.
On the test estates of this tool, runs under two different hash seeds of Python (`PYTHONHASHSEED`, which orders
Python's sets) were compared call by call and object by object, and were the same. The run's start
and end times and the seconds each object took change from run to run; they are a record, not a result. Two things
are not repeatable by nature and are not made so: the model mode (a proposer may propose other calls each time), and
an entry's `until` date, which is compared with the day the run started. What can still vary between two runs: a call
or a read that reaches a time limit on one run and not on the other (`--call-timeout`, `--statement-timeout`), and
with it, for a routine stopped after 3 calls ran out of time, which of its calls were made; a view
whose result depends on the order of rows or on the plan, when a read again or another plan shows it on one run and
not on the other; and an object that reaches a clock by a name not on the list (Known limits).

## What the comparison does, exactly

Every value is first put in one form by the engine's adapter (`src/sqlverify/values.py` and
`src/sqlverify/engines/`), then two values are compared by the rules below (`src/sqlverify/compare.py`). The same
rules hold for the rows of views and for the results of function calls. The check of the tables (Same rows first)
compares the same forms exactly: it has no tolerance for floating values, and in it an exact number never equals a
floating one and a date never equals a text.

### Numbers

- **Exact numbers** (Oracle `NUMBER`, PostgreSQL `numeric` and the integer types, SQL Server `decimal`, `numeric`,
  `money` and the integer types, Db2 `DECIMAL` and `DECFLOAT`) are read as exact decimals and compared by value, not
  by their text: `0.30` equals `0.3`, and an integer column against a `NUMBER` column that holds the same values
  agrees (a change of type, given as a note).
- They are compared to every digit, with no tolerance and no rounding to a fixed number of digits, up to 100
  significant digits; a value of more than 100 significant digits is rounded to 100 (half to even) before it is
  compared (`values.dec_text`, `values._WIDE`).
- The digits compared are those the drivers deliver: python-oracledb up to 40 significant digits of an Oracle
  `NUMBER` (38 for certain), psycopg every digit of a PostgreSQL `numeric`; a SQL Server `decimal` holds at most 38.
  So a result that one engine carries to more digits than the other is `DIFFERENT`, even when the two agree as far
  as the shorter one goes. Example from the test estates: a quotient that Oracle keeps to 40 significant digits and
  PostgreSQL rounds to 20 agrees in its first 19 digits and is reported as a difference. The report shows both values in
  full, so such a difference can be read off.
- **Binary floating values** (PostgreSQL `real` and `double precision`, Oracle `BINARY_FLOAT` and `BINARY_DOUBLE`,
  SQL Server `real` and `float`, Db2 `REAL` and `DOUBLE`) are compared at a relative tolerance of 1e-9
  (`compare.REL_TOL`, with no absolute tolerance): 1.0 equals 1.0000000005 and does not equal 1.000000002, and 0
  equals only 0. A 32-bit type is rounded to 32 bits when it is read (`values.f32`). An exact number against a
  floating one is turned into a 64-bit float and compared at the same tolerance. NaN equals NaN, and an infinity
  equals the infinity of the same sign.
- This built-in tolerance governs every reading, with or without tolerance rules, and the rule `significant_digits`
  never makes it stricter: the rule applies only to a pair that already differs strictly, and a floating pair within
  1e-9 does not. A pair of a float and a number that agrees at 1e-9 (about 9 significant digits) therefore agrees
  even when `significant_digits = 15` is set; it is not changed silently, it is shown: every object in which value
  pairs were compared as floating values carries `float_tolerance` in `report.json` (the pairs compared, how many
  agreed only because of the tolerance, that is, were not equal as 64-bit floats, and, with `significant_digits` in
  force, how many of those would differ at that many digits) and a note in `report.md` ("Note: 12 value pairs compared
  as 64-bit floating values at the built-in relative tolerance 1e-09; 3 of them agreed only because of that
  tolerance (2 of those would differ at significant_digits = 15; the built-in tolerance governs)", in the table of
  objects with no difference found as in the sections of objects that differ), and the sign-off summary counts such
  objects. Without rules the comparison of floating values is that of 0.1.0.
- In a view, rows are first matched exactly; a row left over is matched at the tolerance only with a row whose
  numbers round to the same 6 significant digits (`compare.multiset_diff`). Two values within the tolerance that
  round to different 6-digit values (1.2345649999999 against 1.2345650000001) are therefore reported as differing.
- The check of the tables has no tolerance: a floating value must be equal exactly on both sides.

### Text, NULL and the empty string

- Text is compared exactly, character for character (`compare.values_equal`). Case counts (`a` is not `A`); blanks
  count, leading and trailing (`'a'` is not `'a '`, so a value read with trailing blanks, as from a `CHAR(n)` column,
  differs from the same text without them); line endings count (a carriage return and line feed is not a line feed
  alone). No Unicode normalisation is applied. The engines' collations play no part in the comparison (they still
  decide what the views and functions compute); Oracle sessions run with `NLS_SORT` and `NLS_COMP` set to `BINARY`.
- NULL equals only NULL. NULL and the empty string are two different values: `''` on one side and NULL on the other
  is a difference, in views, in function results and in the check of the tables.
- Oracle stores an empty string as NULL (in Oracle, `''` is NULL); PostgreSQL and SQL Server keep `''`. So a function
  called with an empty-string argument receives NULL on Oracle and `''` on the other engine, and some functions
  differ only on such calls; a text that is `''` on PostgreSQL is NULL on Oracle. When the cause table's rule matches
  (a value NULL on one side and `''` on the other, or a differing call that passes `''`), the report names this
  cause.
- Two different things concern the empty string, and the verifier keeps them apart. The flag
  `differs_only_with_empty_string` is about an argument: a function that differs where, in the calls made, only
  calls that pass `''` differ, by their values or by an error on one side (what the function received differed:
  NULL on Oracle); values never tried may still differ. The tolerance rule `empty_string_as_null` (Tolerance rules,
  above) is about returned values: a result NULL on one side and `''` on the other. The rule covers a flagged
  function only where its two results are NULL and `''` (a function that returns what it received); a function that
  returns, say, the length of its argument (NULL against 0) or a text built from it still differs under the rule and
  stays flagged. Each reading carries its own flag: the record's flag goes with the verdict (the reading under the
  rules), the strict reading's is under `strict` in `report.json`; with rules in force the summary counts both.
- A text column against a date or time column is compared as text: the date or time written
  `YYYY-MM-DD HH:MM:SS` (a date at its midnight, a fraction without trailing zeros) against the text as the other
  engine returned it.
- A boolean equals only a boolean of the same value (SQL Server `bit` is read as a boolean); a boolean column against
  a number column is a pair of types that cannot hold the same value (`SHAPE`). Binary values are compared byte for
  byte.

### How dates and times are compared

Dates and times are compared as instants, never as their texts. Every session the verifier opens runs at the same
session time zone on both sides: UTC unless `--time-zone` names another (Oracle `ALTER SESSION SET TIME_ZONE`,
PostgreSQL `SET TimeZone`, or `SET TIME ZONE INTERVAL '-05:00' HOUR TO MINUTE` for an offset; SQL Server and Db2 have
no session time zone). A function's result can depend on it (a timestamp turned into an epoch is 0 at UTC and 18000
at -05:00 for 1970-01-01 00:00:00), so both sides see the same zone, and `report.md` (the line "session time zone")
and `report.json` (`settings.time_zone`, and `session` under `source` and `target`, as each server reports it)
record it. Oracle's `SYSDATE` and `SYSTIMESTAMP` follow the server's clock, not the session: the report gives the
source's clock offset and its database time zone too. Values are read in the session's zone and compared at UTC.
Then:

- a value with a zone (PostgreSQL `timestamptz`, SQL Server `datetimeoffset`, Oracle `TIMESTAMP WITH LOCAL TIME
  ZONE`) is its instant, written at UTC;
- a value without a zone (Oracle `DATE` and `TIMESTAMP`, PostgreSQL `timestamp`, SQL Server `datetime`, `datetime2`
  and `smalldatetime`, Db2 `TIMESTAMP`) is read as a time at UTC;
- a date without a time (PostgreSQL, SQL Server and Db2 `date`) is the timestamp at its midnight;
- two values are equal when they are the same instant to the microsecond (the drivers deliver no finer fraction:
  SQL Server `datetime2(7)` and Oracle `TIMESTAMP(9)` arrive cut to microseconds);
- a time of day (`time`, `time with time zone`) has no date and is compared as written; an interval as its months
  and microseconds.

| source type | target type | compared as |
|---|---|---|
| Oracle `DATE`, `TIMESTAMP(n)` | PostgreSQL `timestamp` | the same wall time |
| Oracle `DATE`, `TIMESTAMP(n)` | PostgreSQL `timestamptz` | Oracle's value as a time at UTC against PostgreSQL's instant at UTC: `DATE '2008-09-01'` equals `'2008-09-01 00:00:00+00'` |
| Oracle `DATE` | PostgreSQL `date` | the date's midnight; an Oracle value with a time of day differs |
| Oracle `TIMESTAMP WITH LOCAL TIME ZONE` | PostgreSQL `timestamptz` | both instants at UTC |
| Oracle `TIMESTAMP WITH TIME ZONE` | any | **a limit**: python-oracledb in thin mode returns the wall time in the value's own zone without the zone, so it is read as a time at UTC. A value stored at another offset is compared at the wrong instant and can be reported `DIFFERENT`; a value at a named region (`America/New_York`) cannot be read in thin mode at all (DPY-3022), and the read fails |
| SQL Server `datetime`, `datetime2`, `smalldatetime` | PostgreSQL `timestamp` | the same wall time |
| SQL Server `datetime`, `datetime2`, `smalldatetime` | PostgreSQL `timestamptz` | SQL Server's value as a time at UTC against PostgreSQL's instant |
| SQL Server `datetimeoffset` | PostgreSQL `timestamptz` | both instants at UTC (`10:00 +05:30` equals `04:30+00`) |
| SQL Server `date` | PostgreSQL `date` or `timestamp` | the date's midnight |
| Db2 `TIMESTAMP`, `DATE` | PostgreSQL | as Oracle `TIMESTAMP` and SQL Server `date` above |
| PostgreSQL | Oracle | the same rules with the sides exchanged |

The same rule is used for the rows of tables (Same rows first), for views and for function results. In the report's
evidence for a view, a value with a zone is shown in this compared form (its UTC time, tagged `TS:`); a function's
call results keep the value as read (its UTC time, tagged `TSZ:`).

### Rows and their order

- A view's rows are compared as multisets (`compare.multiset_diff`): the order in which the engines return them is
  ignored, and a row that occurs twice on one side must occur twice on the other. An `ORDER BY` in a view is
  therefore never checked. The checksum of a table does not depend on the order of its rows either.
- Columns are paired by position; their names must agree, ignoring case, or the view is `SHAPE`.
- The columns that differ are those whose values differ among the rows found on one side only. When those rows are
  rows on one side only and nothing else, the view names no differing column (`differing_columns` is empty) and its
  reason says "rows on one side only: N on the source, M on the target": that is when one side has no row left over
  (rows the other side lacks: `SHAPE` by its row count), or, for a view of two columns or more, when no row left over
  on one side holds in any column a value (other than NULL) that a row left over on the other side holds there, so
  that no row can be another with some values changed. `--write-acceptance` gives such a view no `columns`, and an
  entry with `columns` does not accept it (the kind `differs outside the accepted scope`); an entry without `columns`
  does. A view of one column with a row left over on each side is read as a value that changed.
- A function call must return one row of one value; any other result counts as an error on that side.

## Reading the report

`report.md` has, in order:

1. **Sign-off summary** (see The sign-off summary, in Accepting differences and signing off): clean for sign-off or
   not, for how many objects compared and how many left out, and why, the counts, and the record of the run with the SHA-256 of the files used.
2. The run's settings, among them the session time zone and what each server reports, the tolerance rules in force
   (`none` without them), the acceptance file and the previous report.
3. **Result**: the exit code and what it means for the options in force, a table of verdicts for views and functions (the readings under the rules in force)
   with the count left out, and the counts of objects that differ, of those undefined or that cannot be told (counted
   apart), and of those with no difference. Three counts follow the table of verdicts when they are not zero: the
   functions that differ where, in the calls made, only calls that pass an empty string differ (Oracle reads `''` as
   NULL, so the function received NULL there and `''` on the other side: a likely triage first, though values never
   tried may still differ; with tolerance rules, in both readings), the objects that differ where, in the calls made
   or statements run, only those that pass a number at the edges of the engines' number types differ (When numbers
   reach the edges of the number types; with tolerance rules, in both readings), and the
   calls set aside because one side's result is longer than its SQL returns (with the functions `CANNOT TELL` for
   that reason alone). A third line, when not zero: the routines stopped early because their calls ran out of time,
   and the calls not made (When calls keep running out of time); and the calls of routines that return rows not
   compared because both sides returned more than 100000 rows (Rows without end). Then, when a call was not made because an argument does not fit its parameter, **Arguments
   that do not fit a parameter**: per function and parameter, the two types, what cannot be passed, and how many
   calls were not made.
4. **Rows**: whether rows were copied, how many tables are held identically, and every table that is not (with
   the reason: only on one side, columns differ, rows differ, read or copy failed). After function calls, whether
   any table changed.
5. **Since the last run** (with `--previous` or `--recheck`): the counts per category, any note (other rules, other
   endpoints, an earlier version's report), then every object of either run with its category, its verdict before and
   now, and the detail; NEW and CHANGED first. The detail of a function that differs now says where the arguments of
   its calls that find the difference come from, and whether, in the calls made, only calls that pass an empty
   string differ.
6. **Objects that differ** (with `--accept`: **Objects that differ and are not accepted**), most serious first. For
   each: the verdict and its reason; with tolerance rules, both readings and the value pairs that agree only under
   each rule; the cause named from the cause table with the rule that matched (or "No cause named"); for a view whose
   result changes between reads, the columns set aside; then the evidence. For a view: the row counts, the counts of
   rows found on one side only, the columns that differ, and up to three rows paired column by column (source value,
   target value; text in quotes, `NULL` for NULL). For a function: its parameters and return types, the tuples called
   by how they were built (`data`: from call sites or matching columns; `grid`: every combination of the values
   tried; `edge`: one parameter changed from a data tuple; `aligned`: every parameter at the same kind of value;
   `derived`: from the function's text or the days of the data), the calls made by where their arguments come from,
   the call outcomes, and up to three calls with both results, the source call as text and the target call below the
   table. Where a call's arguments come from is one of: *from the data* (call sites, matching columns, the earliest
   and latest dates, a day of the data as it stands); *from the data at midnight or another time of day* (a day of
   the data moved to midnight or to 12:30:00); *built around a literal of the function's text* (a constant the text
   compares the parameter with, one below or above it, a value built around a piece of text it searches for, pieces
   of its patterns included: the text between the wildcards of a `LIKE` pattern or between the metacharacters of a
   regular expression, such as `0-9` from `'[0-9]+'`); *a fixed value of the tool* (NULL, the values by type, the
   further values, the edges of an integer type, the small XML documents); *text at a declared or boundary length*
   (When text is long, below); *a number inside a compared range or at a declared scale* (When numbers have a scale,
   below). A call with arguments of several origins takes the first of these in the order length, number, fixed value,
   literal, data at midnight, data.
   The reason of a `DIFFERENT` function counts its differing calls by these origins; a function where, in the calls
   made, only calls that pass an empty string differ (by value or by an error on one side) says so.
7. With `--accept`: **Accepted differences**, each object as above with the entry that accepts it (its reason, who
   accepted it, its columns and date), then **Acceptance entries that no longer fit**, each with its kind and detail.
8. With tolerance rules: **Objects that agree only under the rules in force**, each with both readings and its strict
   evidence (what the rules covered).
9. **Objects undefined on this data or that cannot be told**, as in 6.
10. **Objects with no difference found**, with any change of type whose values agree.
11. **Left out**, with the reason for each object (only on one side, invalid, reads a table whose rows differ,
   changes data, dynamic SQL, reads the engine's own catalog: not comparable, more than one schema holds the
   name, ...; for the routines of Oracle packages, the reasons in Oracle packages above).
12. **Packages** (an Oracle source with packages): per package, the naming convention found on the target and the
   counts of public functions, public procedures, private routines, compared, differing, without a difference found
   and left out; then every routine: `package.function`, its target, how the target was found, its verdict or the
   reason it is left out, and the package variables it reads or sets.
13. **Unmatched objects**: the tables, views, functions and package functions found on one side only (and, with the
   door or `--plan-only`, the standalone procedures), each with the most similar name among the
   unmatched objects of the other side when one is close (to complete a mapping file).
14. **Mapping file** (with `--mapping`): every entry, applied or the reason it was not.
15. With procedures or the functions of Procedures and functions that change data: **Procedures and functions
   compared by their effects, outputs or rows**, with the sequences that moved (with the door) and every call
   of each routine; with the door, **Triggers**: every table and event compared, the triggers that take part,
   every statement, and the triggers left out.
16. **Function calls made**: for every function, whatever its verdict, every call with how it was built, its
   arguments, both results, the outcome (`same`, `differs`, `not_comparable`, `error_source`, `error_target`,
   `error_both`, `limit`, `not_fit`, `too_long`, `not_made_time_limit`; for routines that return rows also
   `too_many_rows`) and where its arguments come from; a call that differs strictly and
   agrees under a rule is marked with the rule, as in `differs (agrees under trailing_blanks)`.

With `--model-mode` a section **Model mode** comes before Function calls made (see Model mode below).

`report.json` holds everything: the settings, the engines' versions, every table's state, and for every object its
verdict, reason, ways it differs, evidence, the definedness probes that were run, the causes and timings; for every
function every call made (`calls`: the arguments, the two statements, the two results, the outcome). It also holds
every pair with how it was found (`pairing.objects`), the parameters the port narrowed (`narrowed_parameters`, and
`narrowed` in each function's record; the calls not made have the outcome `not_fit`), each call's origin
(`values_from`; per function `calls_by_origin`, and `by_origin` in the way `changed value`, whose `from_the_data` and
`edge_values` count the calls from the data and with fixed values of the tool), the flag
`differs_only_with_empty_string` with the count `summary.differ_only_with_empty_string`, the flag
`differs_only_at_number_edges` with the count `summary.differ_only_at_number_edges` (each call set aside under the
rule `number_edges_set_aside` carries `set_aside_under`), the calls set aside as too
long (`calls_set_aside` in a function's record, `summary.calls_set_aside_too_long`), the calls not made because a
routine's calls ran out of time (`calls_not_made_time_limit` in its record, `summary.routines_stopped_time_limit` and
`summary.calls_not_made_time_limit`), the calls of routines that return rows not compared because both sides returned
more rows than are read (`calls_too_many_rows` in its record, `summary.calls_not_compared_too_many_rows`), the session
time zone
(`settings.time_zone`, `source.session`, `target.session`), the objects without a counterpart (`unmatched`), the packages
(`packages`: `naming`, `per_package`, `routines`) and the mapping file's entries (`mapping`); a package function's
record carries `package`, `paired_by` and, when it has any, `package_state`. The sign-off adds: `signoff` (the
summary, with `record`), `rules_in_force` (an empty list without rules), and in every object `strict` (the strict
reading: `verdict`, `verdict_text`, `reason`, and its `ways` and `evidence` when they differ from the reading under the
rules) and `agree_only_under` (per rule in force, the value pairs that agree only under it; empty without rules); a
call that agrees only under a rule carries `agrees_under`. With `--accept`: `acceptance` (the file's name, SHA-256,
rules, and every entry with its `status`), `no_longer_fit`, `accepted` on each accepted object, and `accepted` and
`differ_not_accepted` in `summary`. With `--previous` or `--recheck`: `since_last_run` (`previous`, `counts`, `notes`,
and `objects`, each with `category`, `before`, `now` and `detail`). Objects paired on both sides but not run are in
`not_selected`, each with why. The verdict of an object is the reading under the rules in force; without rules it is
the strict reading, as in version 0.1.0. Values
are in a canonical form: `null`, numbers, `{"dec": "1.5"}` for exact decimals, `"TS:2020-01-01 10:00:00"`
for timestamps, `"TSZ:2020-01-01 10:00:00"` for a timestamp with a zone at UTC, `"D:2020-01-01"` for dates, `"HEX:00ff"` for binary, plain strings for text.

The cause table (`src/sqlverify/data/causes.json`) is a small read-only list of differences between engines named
by earlier executed tests; each entry has an id, a name, a description, the engine pairs it was seen on and the rule
that can name it.

## Model mode

An optional mode, off unless `--model-mode` is given. Without it sqlverify calls no model and sends nothing anywhere.
With it, after the calls described above, every function with parameters and no difference so far (`NO DIFFERENCE IN
n CALLS`, and `CANNOT TELL`) is given to a proposer (a function without parameters is not sent: its one call is
already made), which reads the function's source on both engines and proposes further
argument lists that could expose a difference. sqlverify runs them like any other call. The engines decide: a
difference is reported only when both engines were called and returned different results. The proposer's reasoning
is recorded beside each call and proves nothing.

Measured: an independent checker examined the 50 functions that this mode still reported with no difference on the
two estates that have functions (ADempiere and Openbravo, Oracle to PostgreSQL), reading their sources and making
12,458 calls of its own, and found 0 of the 50 to differ. Before the mode, a checker working the same way found 7 of
60 functions reported with no difference to differ under the strict rule (NULL against an empty string is a
difference), and 3 under the looser rule.

How the mode was measured: the measurements were made with AI agents running `claude-opus-5-5` acting as the
proposers through the file exchange. The built-in Anthropic API proposer was tested against a stand-in, and was run
once against the real API on a small sample (see Known limits).

The limit of that figure: of the 50 functions, the checker's calls exercised 24; 12 return NULL for every call because
the tables they read are empty in the demonstration data, 10 return one constant, and 4 have no parameters. For the
functions of these three groups a finding of no difference says little.

### What leaves the machine

For every function sent, the task file holds:

- the function's source on both engines (the whole text of the function, as each catalog stores it; for a function
  of an Oracle package, its declaration in the specification and its own text in the package body, not the rest
  of the package);
- its parameter names and types and its return type on both;
- every call already made, with its arguments (among them values read from your tables, and constants from the
  sources) and its outcome, and, unless `--omit-outcome-values` is given, both results.

With `--proposer files` (the default) the task files stay in a folder on this machine (`--exchange-dir`); whoever or
whatever you let read them (an agent, a person, your own command) decides where they go next. With `--proposer
anthropic` each task file is sent to the Anthropic API (one request per function per round), with the prompt in
`src/sqlverify/data/proposer_prompt.md`. No password, no connection address and no table rows other than the call
arguments above are written into a task file. The proposer command does not receive the two password variables in its
environment.

### How to turn it on

```sh
sqlverify --source "oracle://APP@127.0.0.1:1521/FREEPDB1" --target "postgresql://app@127.0.0.1:5432/app?schema=app" --out report/ --source-is-a-copy --target-is-a-copy --model-mode --proposer anthropic
```

The Anthropic API proposer needs the SDK: install the package with the extra `model` (for example
`"${SQLVERIFY_HOME}[postgres,oracle,model]"` in place of the brackets in Install). It uses your own key: the SDK reads
`ANTHROPIC_API_KEY` (or its other credential sources) from the environment; sqlverify never reads, prints or stores
it. The model is `claude-opus-5-5` unless `--model` names another, with
adaptive thinking at effort `high` (`--model-effort`). On a refusal the API's server-side fallback answers with
another model unless `--model-fallbacks none` is given; the model that answered is recorded with every call it
proposed.

```sh
sqlverify --source "oracle://APP@127.0.0.1:1521/FREEPDB1" --target "postgresql://app@127.0.0.1:5432/app?schema=app" --out report/ --source-is-a-copy --target-is-a-copy --model-mode --proposer-command "my-proposer --fast"
```

With the file exchange, `--proposer-command` names a command run in each round's folder between writing the task files
and reading the proposal files (its environment holds `SQLVERIFY_ROUND` and `SQLVERIFY_ROUND_DIR`; `--proposer-wait`
is its time limit in seconds). Without a command sqlverify prints the folder and waits (up to `--proposer-wait`
seconds, default 3600) for a file named `DONE` in it: an agent or a person writes the proposal files, then `DONE`.
`--proposer-name` is the name recorded with every call the proposer made.

| option | what |
|---|---|
| `--model-mode` | turns the mode on |
| `--proposer files` or `anthropic` | the file exchange (default) or the Anthropic API |
| `--proposer-command CMD`, `--proposer-wait SECONDS`, `--proposer-name NAME` | the file exchange |
| `--model NAME`, `--model-effort LEVEL`, `--model-fallbacks default` or `none` | the Anthropic API |
| `--exchange-dir DIR` | the folder of task and proposal files (default `OUT/exchange`) |
| `--model-rounds 1` or `2`, `--max-proposals N` | rounds per function (default 2) and proposed calls per function over all rounds (default and most 60) |
| `--omit-outcome-values` | the task files give the calls' outcomes without the results' values |

Each round, every function still without a difference gets a task file; the second round sees the first round's
calls and outcomes. At most 60 proposed calls a function are made, over both rounds.

### The file exchange

One folder per round, `round-1/` and `round-2/`, under the exchange folder. sqlverify writes `INSTRUCTIONS.md` (the
prompt template's instructions) and one `<task_id>.task.json` per function; the proposer writes one
`<task_id>.proposal.json` per function into the same folder. sqlverify also writes `rejected.json` (every rejected
proposal with its reason) and, for a command, `proposer.log`.

A task file is one JSON object: `format` (`sqlverify-task/1`), `task_id`, `function`, `round`,
`proposals_allowed`, `outcome_values_included`, `source` and `target` (each: `engine`, `schema`, `name`, `returns`,
`parameters` as a list of `name`, `type` and `kind`, and `source_text`; and `package` for a function of an Oracle
package), and `calls_made` (each: `arguments`, `from`,
`source_result`, `target_result`, `outcome`, and `reasoning` for a proposed call).

A proposal file is one JSON object:

```json
{"task_id": "f0001_c_divide",
 "proposals": [
   {"arguments": ["1", "3"], "reasoning": "one line: why this could differ"},
   {"arguments": ["10", null], "reasoning": "a NULL divisor"}
 ]}
```

`arguments` holds one value per parameter, in order: a number as a string holding a decimal (`"12.5"`; a JSON number
is also accepted), at most 38 significant digits (a number of more than 38 is rejected with that reason: the two
engines cannot both hold it) and 60 characters, whole and in range for an integer type; a text as a
JSON string of at most 1000 characters and 4000 bytes, without NUL and not beginning with `TS:`, `TSZ:`, `D:`, `T:`,
`I:`, `HEX:` or `MONEY-TEXT:`; a date as `"YYYY-MM-DD"` or `"YYYY-MM-DD HH:MM:SS"` (years 0001 to 9999; a fraction of a second, up to six digits, except for an
Oracle `DATE`, which holds whole seconds); a boolean as
`true` or `false`; `null` for NULL. A parameter of another kind takes `null` only. When the two sides give a
parameter different kinds, the value must be valid for both.

A proposal is values only. sqlverify checks every value against the parameter's type on both sides and builds the
call itself, with its own quoting, for the function of the task. It rejects and logs: a file that is not JSON, holds
another task's id or names another function; a proposal with any key other than `arguments` and `reasoning` (SQL text
under any name), arguments that are not a list (SQL text in place of the values), the wrong number of arguments, a value
that does not parse as its type, an over-long value, a call already made, and proposals beyond the number allowed. A
text value is a value: whatever it holds is passed as one quoted literal. Every call runs in a transaction rolled back
right after the fetch; functions that change data stay left out; after all calls every table is read again on both
sides and the report says whether any changed.

The report marks every call with where it came from (`from`: the data, the fixed value kinds, or the proposer with
its name and, for the API, the model's), and gives per function the proposed calls made, those rejected with the
reasons, and those that found a difference, in the section Model mode of `report.md` and under `model_mode` in
`report.json`.

## Known limits

- **Functions are tested, never certified.** A function with no difference in its calls can still differ on an
  argument no call tried. Measured (see Model mode): after the model mode, an independent checker found 0 of 50
  such functions to differ in 12,458 calls of its own; before the mode, 7 of 60 under the strict rule and 3 under the
  looser rule.
- **The demonstration data left functions unexercised.** Of those 50 functions, the checker's calls exercised 24; 12
  return NULL for every call because the tables they read are empty in the demonstration data of the test estates,
  10 return one constant, and 4 have no parameters. For these a finding of no difference says little.
- **A column set aside can hide a real difference.** When a view's result changes between two reads, the columns
  that changed are set aside and not compared. A real difference in such a column (a day count that is a fraction on
  one engine and a whole number on the other) is then not reported; the column is named in the reason.
- **A package variable fed from the clock is not followed.** A routine that only reads a package variable is variable
  by nature when the package's initialisation reaches a clock (any variable of that package read counts), but not when
  another routine sets the variable from the clock (`g_stamp := SYSTIMESTAMP` in a procedure called earlier in the same
  session): every call starts from the initial package state, so on the source such a value comes from the
  initialisation, but a port that keeps state otherwise is not read for it.
- **Clocks and random values are found by their names.** A function's second calls wait more than a second, and a
  view whose two results agree is read again, only when its text (or what it names) names a clock or a random value
  on the list in Objects that reach a clock or a random value. One that reaches the clock another way (a name not on
  the list, dynamic SQL, a synonym, code of a schema not read) is read and called as before: a function's second call
  of each tuple then follows the first pass without a wait, and for a function with few tuples the two calls can fall
  within one whole second, so it may be found undefined on one run and not on another; it is not variable by nature,
  so its values go into its fingerprint and a move of them between runs is CHANGED. A clock of whole days
  (`TRUNC(SYSDATE)`, `CURRENT_DATE`) does not move between the two reads: such an object agrees on a given day and can
  differ from one day to the next (being variable by nature when its name is on the list, never NEW or CHANGED by
  that alone).
- **Tolerance rules: rounding at a boundary.** Under `significant_digits`, a value that one engine rounded to fewer
  digits before it was returned can round to the other side of a boundary from the other engine's value
  (`0.12344999999999999999` against `0.12345000000000000000` differ at 4 digits: `0.1234` against `0.1235`). Choose N
  smaller than the digits both engines carry, and read the strict evidence.
- **Tolerance rules: rows of large views.** The rows of a view that differ strictly are matched again under the rules
  in passes: first within groups of rows whose values share a key under the rules (a number rounded to N digits,
  a text without its end blanks, a timestamp cut, then rounded, to the second), then, for the rows still left over,
  within groups of rows that agree on every column no rule touches (so that each column may agree under its own rule,
  and a float that agrees only at the built-in tolerance is never lost by its key). Within a group the matching is
  exact (the best pairing); in a group of more than 40,000 row pairs rows are matched one by one in key order, each
  against at most 500 candidates, and a row left unmatched by that is reported as differing. A pass keeps the pairs
  it made: a row paired in an early pass with a row that a later pass would have needed can leave a pair unmatched.
- **An entry without columns accepts any difference of its object.** A view accepted whole, or a function, stays
  accepted when it starts to differ in another way (`DIFFERENT` becoming `SHAPE`). The comparison with the last run
  shows such a change as CHANGED, and the sign-off summary lists it among the accepted objects new or changed since
the last run; name `columns` in a view's entry to make the acceptance narrower.
- **Catalog readers are recognised from a list of names.** A function is left out as reading an engine's own catalog
  only when its source names a catalog on that list (`sources.CATALOG`). A catalog reached through another name, a
  synonym, dynamic SQL, or a view of the application that imitates a catalog is not recognised.
- **Functions left out.** Functions that change data, run dynamic SQL, exist on one side only (or with another
  number of parameters), do not compile on the source, or do not return one value are left out and listed. Whether a
  function changes data or runs dynamic SQL is read from its source text by rules, not by running it.
- **Effects: a column set aside can hide a real difference.** A column, OUT value or returned column that changes
  between two runs of the same call, or that a text, a default or an identity feeds from a clock, a random value or a
  sequence, is not compared at all (Values that differ by nature): a port that computes such a column wrongly (a
  timestamp an hour off, the wrong sequence) is not reported. The record names every column set aside.
- **Effects: which tables are read is decided from the texts.** A routine's writes are found by rules over its texts
  and what they reach (INSERT, UPDATE, DELETE, MERGE; triggers; foreign keys with an action). A write the rules do not
  see (through a name that looks like a variable, a synonym of another kind than an Oracle private synonym of a
  table) is not captured; a name the catalog cannot place leaves the routine out. Only the tables of the schemas
  read are compared, by the columns both sides hold.
- **Effects: the guard sees the tool's own transaction.** It finds a COMMIT or a ROLLBACK that ended the transaction
  it opened. Work committed elsewhere (an autonomous transaction, a database link, a job, a file) is out of its
  sight: such routines are left out when their texts name these things, so a text the rules misread could
  still do what a rollback does not undo. This is why both sides must be stated to be copies.
- **Effects: sequences on Oracle.** A sequence is reported as moved when the tool's own session took a value from
  it: its `CURRVAL` became defined or changed, read without taking a value. That is exact for the values the tool's
  session took. What remains inexact: Oracle offers its sessions no reading of a sequence's next value that does not
  take one, so when the session is lost (its connection broke) its `CURRVAL` goes with it, and a value taken before that
  is then known only if the high-water mark `LAST_NUMBER` moved, which moves in steps of the sequence's cache (the
  entry says it was read so, `read_by`); a value taken in that call itself, after the last reading, is seen only that
  way. A sequence whose `CURRVAL` the session may not read is judged by `LAST_NUMBER` too (and says so). A
  `LAST_NUMBER` that moves while `CURRVAL` does not (another session, or the cache aged out of the shared pool) is not
  listed. Sequences of schemas that are not read are not looked at, and one that the account has no right on (Oracle
  shows it none) is not listed, also when the default of a column moved it.
- **Effects: the cost.** Each call runs four times (twice on each side), and each run reads every table the routine
  can write, after the call (and once before, for the first call). Tables of more than `--effects-max-rows` rows
  leave their writers out; a routine gets at most 112 calls (40 from the data and the fixed values, 12 from each of
  the five derived sources, 12 unusual values), 448 runs, and none after 3 of its calls ran out of time.
- **Views are read whole.** A view's rows are all held in memory on both sides (no bound like that of a routine's
  rows, Rows without end); `--statement-timeout` stops a long read, on PostgreSQL by the server's statement time limit,
  on Oracle by each round trip to the server and by the wall clock over all the fetches of the read.
- **Package variables are not compared.** What a routine compared by its effects leaves in a package variable (or, on
  PostgreSQL, in a custom setting) is not read on either side. The record names the variables it sets
  (`package_state_written`), and a routine whose calls showed nothing else is `NO ERROR ON ONE SIDE IN n CALLS`, never
  `NO DIFFERENCE IN n CALLS`.
- **Errors are compared by whether one is raised.** For a routine, a call that fails on both sides agrees, whatever
  the two messages say; a call that fails on one side only is a difference. (For triggers, errors of different
  classes differ, Triggers above.)
- **What a set-up call would change is not compared.** A routine that reads a package variable only another routine
  sets (`package_state_read`) is compared as it behaves before that set-up call, never after it; the record says so.
- **Each routine is called in a fresh state.** Every call starts from the packages' initial state (on Oracle the
  package state is reset before each call; on PostgreSQL each call is a new transaction), so a routine that needs a
  set-up call first (a document builder that must be opened) fails on both sides; its reason gives the commonest error
  of each side and says so when every call fails with the same error. There is no way to run a set-up call first.
- **Effects: what was run.** The comparison by effects was run only from Oracle AI Database 26ai Free to PostgreSQL
  17.12: on the fixtures of the tests (`tests/fixtures/oracle_effects.sql` and its port), on an order-handling
  application written for the checks and ported by hand, and on the four libraries converted by Ora2Pg of
  `docs/FINDINGS.md`, none of whose compared procedures writes a table (`docs/HOW_IT_WAS_CHECKED.md`); and in
  upgrade mode, PostgreSQL 16.16, 17.12 and 18.7, on the two estates of 0.4.0. PostgreSQL as a source with another
  target, and Oracle as a target, are implemented but were not run. A table function that changes data is left out,
  except in upgrade mode (Upgrades: PostgreSQL to PostgreSQL).
- **An agreement is only as good as the values tried.** `NO DIFFERENCE IN n CALLS`, `NO ERROR ON ONE SIDE IN n CALLS`
  and `NO DIFFERENCE IN n STATEMENTS` say that no difference was found in the calls made, not that the routine or
  the triggers are the same. Three independent checkers, each making calls of its own after reading the code, broke
  such entries every time: 6 of 10 on the converted libraries, then 8 of 21 and 10 of 16 on the test application
  (a rate with three decimals, multi-byte text at a column's size, numbers at the edges of the number types, a percent
  of many decimals divided, a key renumbered over several rows; `docs/HOW_IT_WAS_CHECKED.md`). Each class they used
  was then added, and what was added after the third check has not been checked by a checker. Expect a reader of the
  code to find values the tool did not try.
- **Numbers of more than 38 significant digits are not passed.** Oracle's `NUMBER` keeps 38; such a value would reach
  Oracle rounded and PostgreSQL exact, so the call is not made (the notes say how many). Nor is a number beyond what
  a side's type holds (1E126 or 1E-131 for an Oracle `NUMBER`): it is no value of the routine's domain (`not_fit`).
  The numbers at the edges that both sides hold (the largest `NUMBER`, 1E125, 1E-130, 1E38 to 1E40, 1E-40) are passed,
  and a routine that computes past Oracle's limit with them differs (flagged `differs_only_at_number_edges` when that
  is all that differs). A difference that only a number of more than 38 significant digits, or one beyond a side's
  type, shows is not found.
- **A difference that only numbers at the edges make stays a difference.** Such an object differs, flagged and
  counted apart; whether the application ever stores such a number is not known to the verifier. The rule
  `number_edges_set_aside` sets these calls aside when asked; without it they count.
- **Five rules of the cause table read routines and triggers.** For a routine compared by its effects, outputs or
  rows, and for a trigger's table and event, a cause is named only by the rules for bytes against characters, for a
  scale declared on one side only, for numbers beyond Oracle's `NUMBER`, for the digits of a division (only for a call
  with a number of 20 or 30 decimals) and for a key checked row by row; the other causes are not looked for there, so
  such an entry often has none.
- **Triggers: a sample, not every row.** Each table and event is tried with a bounded set of statements on 3 rows
  (Triggers, above): the columns the triggers read take a fixed set of values and the literals of their texts, but a
  trigger whose effect depends on another column, on a value none of these reaches, on several columns at once, or
  on rows of other tables can differ and not be seen; statements over several rows are two only (one update of the
  sampled rows at once, one shift of a numeric key over two rows), and a key without a numeric column gets no shift
  (a deferrable key is checked at the end of the statement on PostgreSQL too, so its shift agrees); a column the texts reach only through a variable, a routine or
  dynamic SQL is not seen as read. An empty string is not tried with Oracle on one side. Like functions, triggers are
  tested, never certified.
- **Triggers: what is set aside.** A column a clock, a random value, a sequence or an identity fills is compared only
  as set or changed: a stamp an hour off, or a key from another sequence, is not seen. Two errors on both sides are
  the same failure unless their classes, or the messages the code raised, differ: two different constraint errors of
  a class the tool does not tell apart agree.
- **Triggers: what is not compared.** `INSTEAD OF` triggers on views, DDL and system triggers and triggers on
  `TRUNCATE` are left out and listed; the order of several triggers of one event is seen only through the end effects
  (Triggers, above). Comparing triggers was run only from Oracle AI Database 26ai Free to PostgreSQL 17.12: on the
  fixtures of the tests (`tests/fixtures/oracle_triggers.sql` and its port), on the order-handling application of the
  checks, and on the four converted libraries, whose 2 tables and events with a trigger hold no row.
- **The Anthropic API proposer was run against the real API once, on a small sample.** On 2026-12-05, sqlverify
  0.1.0 installed from PyPI was run with `--model-mode --proposer anthropic` (model `claude-opus-5-5`) on five
  ADempiere functions that had shown no difference in the ordinary run (Oracle to PostgreSQL). The model proposed 282
  calls; 271 were made and 11 refused (8 dates that did not parse, 3 repeats of a call already made). The five
  requests took 90 seconds and used 70,018 input and 33,800 output tokens. All five functions gained at least one
  differing call: 60 of the 271 proposed calls differed. Of the 60, 38 pass a date before 15 October 1582, 5 pass or
  produce a number that needs more than 38 digits, 5 pass a date in December 9999 (an error on Oracle, a year 10000 on
  PostgreSQL), 9 differ in the digits of a division, and 3 pass no date, so the result depends on the day of the run;
  the cause of those 3 was not traced. So 48 of the 60 come from values a business application is unlikely to pass.
  This run was not examined by an independent checker. The other figures in Model mode come from the file exchange,
  with AI agents as the proposers (see How the mode was measured, in Model mode).
- **Package texts are read by rules.** A package function's own text, the routines it calls and the package
  variables it uses are found by splitting the package body into its routines (`src/sqlverify/plsql.py`: blocks,
  CASE ... END, comments, literals and conditional compilation are counted), not by Oracle's compiler. Calls are
  found by name: an unqualified name is a routine of the same package, else a standalone unit; `PKG.F` a routine of a
  package read. A call through a variable of an object type, or into a type body, is not followed. A local variable
  named like a package variable is counted as the package variable (the note on package state can be too wide).
  When a body cannot be split, each of its functions is judged by the whole body, and so is the package's
  initialisation (it cannot be told apart), which leaves out more; the reason says the whole body was read. Only the
  names of the package's routines (declared in its specification, defined in its body, or written after `FUNCTION` or
  `PROCEDURE` in it) are taken as its calls, never a keyword, a type or a variable.
- **Oracle-supplied code is judged by a list.** A function that reaches an Oracle-supplied routine off the list (see
  Oracle-supplied code: default deny) is left out even when that routine changes nothing; the list is short on
  purpose. Calls are found by name: a method of an object type (`v.getClobVal()`) and a type's constructor are not
  followed, and a local collection named like a public synonym of an Oracle-supplied function leaves a function out.
- **BOOLEAN before Oracle 23ai.** Where the source's SQL cannot pass BOOLEAN, a function that takes or returns one,
  in a package or standalone, is called from a PL/SQL block (a BOOLEAN result handed back as 1 or 0 and read as a
  boolean). This was checked only by building the blocks offline: the test server was Oracle 26ai, whose SQL passes
  BOOLEAN.
- **Results longer than PL/SQL returns are not compared.** Such a call is made again from PL/SQL (How functions are
  called), which hands back a `VARCHAR2` of at most 32767 bytes; a result longer than that is still set aside, and a
  function with no other call is `CANNOT TELL`. A call whose error stack does not name a line of the function's own
  text holding `RETURN` stays `ERROR ON ONE SIDE`.
- **Dates are checked on Oracle and PostgreSQL only.** That both sides receive the same instant is asked of the two
  servers when both are Oracle or PostgreSQL, for parameter types without a time zone; with SQL Server or Db2 on a
  side, or a `TIMESTAMP WITH TIME ZONE` or `timestamptz` parameter, a date is passed as written.
- **A difference that only an empty string makes stays a difference.** Such a function differs (the same
  call gives two results), flagged and counted apart; whether the application ever passes `''` is not known to the
  verifier. The flag is a statement about the calls made: in them, only calls that pass an empty string differ
  (values that differ or an error on one side); a value the verifier never tried may still differ.
- **Package constants are read by name.** A local variable named like a constant of the function's own package is
  read as that constant (its value tried, which costs calls but hides nothing); a constant reached through a synonym
  or another constant, or whose value is an expression, gives no value.
- **Edges of integer types: two values.** Only the smallest and the largest value of a narrower target integer type
  are passed, not values next to them, and only for parameters the catalog names with an integer type (an Oracle
  `INTEGER` parameter is listed as `NUMBER`).
- **Integer subtypes of NUMBER.** Oracle's catalog gives a parameter declared `INTEGER` as `NUMBER`, so a fraction
  given to it, which Oracle rounds, is passed; `PLS_INTEGER` and `BINARY_INTEGER` are seen and checked.
- **Package state is reset before each call on Oracle only.** On PostgreSQL every call starts in a new transaction
  and is rolled back, which also undoes a `set_config` without `is_local`; a port that keeps its state in another
  place that outlives a rollback is not reset.
- **Conventions are found per package, not per function.** A package whose functions are named under two
  conventions on the target pairs only those of the convention that finds more; the others are listed without a
  counterpart, with the nearest name, for the mapping file. The schema-per-package convention is looked for on a
  PostgreSQL target only.
- **The nearest name is a hint.** It is the most similar name (a difflib ratio of at least 0.6, or one name the
  start or the end of the other) among the objects of the other side that have no counterpart; it is never used to
  pair.
- **Numbers carried to different lengths differ.** Exact numbers are compared to every digit (see What the
  comparison does, exactly), so a result that agrees to 15 or more significant digits and differs beyond is
  reported as `DIFFERENT`.
- **Engines and versions.** Run on Oracle AI Database 26ai Free, SQL Server 2022 (Developer edition, 16.0.4325.4),
  PostgreSQL 17.12 and Db2 12.1, with Python 3.13; the application estates were Oracle to PostgreSQL (two) and SQL
  Server to PostgreSQL (one), and Oracle packages were run on two more estates, Oracle to PostgreSQL (four libraries
  converted by Ora2Pg, and the planted estate); Db2 only as a source, on a small example of its own. PostgreSQL as a
  source only in upgrade mode: 16.16, 17.12 and 18.7, each pair, on a planted test application and three open-source
  libraries; no managed service (RDS, Aurora) was run. Oracle or SQL Server as a target were not run. Oracle was reached only through python-oracledb in thin
  mode, with the limit on `TIMESTAMP WITH TIME ZONE` stated in How dates and times are compared.

- **Upgrades: the reading of the texts decides what is called.** On a PostgreSQL source the server refuses writes to
  tables, but what it does not refuse (a sequence, a notification, a session setting, a foreign table, an extension's
  code) is kept from being called only by reading the routines' texts (`pg_builtins`). A call is a name followed by
  `(`; what runs without a call by its name is read from the catalog (What runs without a call by its name). The code of
  a type, an operator class or an extension written in C is not read. A name that is a routine of both the application and `pg_catalog` is taken as the application's.
- **Upgrades: overloads and procedures.** Functions pair by name and argument types, overload by overload; procedures
  pair as between engines (by schema, name and parameters), not by their argument types. A function left out in phase
  1 under the name of one overload (`f(integer)`) is not taken up again by the comparison by effects.
- **Upgrades: errors on both sides are compared by their SQLSTATE only.** A call, view read or trigger statement that
  fails on both servers with different SQLSTATEs is a difference; the two messages' text is never compared, so two
  errors with the same SQLSTATE and different messages agree. An error of class 08 (connection), 53 (resources) or 57
  (a statement time limit, an operator's cancel) on either side is never such a difference.
- **Upgrades: the named causes.** 115 changes of PostgreSQL 17.0 and 18.0 are listed (docs/UPGRADE_CAUSES.md); a
  change between other major versions (before 17 or after 18), one the list does not hold, or one whose evidence two
  causes could equally explain, is reported without a cause. On the planted test application of the checks 12 of
  the 50 planted differences carried no cause: infinite intervals (8), a time zone abbreviation under a function's
  own `SET TimeZone` (2), `GROUPING SETS` reached through a function (2). The cause of infinite intervals,
  `pg17-interval-infinity`, is named only when the older server rejects the text `infinity` or `-infinity` as an
  interval ("invalid input syntax for type interval") and the newer one returns; an infinite interval reached
  another way, for example by subtracting infinite timestamps (on 16: "cannot subtract infinite timestamps"), gets
  no cause.
- **Upgrades: dynamic SQL is not called**, with or without `--compare-effects`: on the three open-source libraries of the
  checks, 27 of the 89 functions (pgmq builds its table names at run time). Aggregates and window functions are
  listed as left out, never compared.
- **Upgrades: a trigger function that no trigger uses is compared nowhere.** When the application creates the
  trigger at run time (pgmq does so for `pgmq.notify_queue_listeners`), the function is listed as used by no trigger
  and is not compared; the independent checker found a real difference in that function (it fails on 16 and works on
  17 and 18 with an infinite timestamp) which the report cannot show (`docs/FINDINGS.md`).
- **Upgrades: the reading of the texts.** Backslash-escaped strings (`E'…\'…'`) are not understood; `ON COMMIT DROP`
  is read as a `COMMIT` (the reason then names a `COMMIT` the text does not hold); a `jsonb` scalar
  parameter gets text values. Characters new in Unicode 16 are tried only for a text passed to the functions of
  Unusual values; on the planted test application 2 of 10 differences that need unusual values were not found, both
  needing such characters.
- **Upgrades: the target is read only in upgrade mode only.** On Oracle, Db2 and SQL Server sources the PostgreSQL
  target is not made read only without `--compare-effects`; only in an upgrade run are both sides read only. Oracle
  packages and their PostgreSQL targets still merge two schemas' routines of one name (which errs toward leaving
  out).
- **Upgrades: what was checked.** Only PostgreSQL 16.16, 17.12 and 18.7 were run, no managed service (RDS, Aurora).
  The planted marks were met only after the classes of the first build's failures were disclosed to the builder, and
  the build released was measured by the lead who ran the acceptance but not checked independently (an earlier
  build, the fourth of six, was; `docs/HOW_IT_WAS_CHECKED.md`). Three older upgrade live tests of the repository assume PostgreSQL 16
  against 18.

## Layout

| path | what |
|---|---|
| `src/sqlverify/cli.py`, `__main__.py` | the command line and exit codes (`python3 -m sqlverify` runs it too) |
| `src/sqlverify/endpoint.py` | the URLs of the two databases |
| `src/sqlverify/runner.py` | one run: catalogs, pairing, rows, views, functions, causes |
| `src/sqlverify/engines/` | one adapter per engine (connection, catalog, canonical values, calls) |
| `src/sqlverify/rows.py` | table checksums and copying rows |
| `src/sqlverify/views.py`, `functions.py` | the comparison of views, and the function calls |
| `src/sqlverify/scales.py` | numbers inside the ranges a routine's texts compare a parameter with, at one decimal more than the scales either side declares, and with 20 and 30 decimals |
| `src/sqlverify/lengths.py` | text at the lengths a routine's source declares and at the boundaries of the call paths, and the short form of long text in the reports |
| `src/sqlverify/timeouts.py` | a routine whose calls keep running out of time: the count of its time limits, the stop after 3, and the wording of the calls not made |
| `src/sqlverify/compare.py`, `values.py`, `kinds.py`, `verdicts.py` | canonical values, the comparison rules, the kinds of parameters and columns, and the verdicts |
| `src/sqlverify/sources.py` | reading sources: data changes, dynamic SQL, call sites |
| `src/sqlverify/plsql.py`, `packages.py` | Oracle packages: their texts split into routines; which public functions are compared, the reasons the others are left out, package state, and their counterparts under the naming conventions |
| `src/sqlverify/builtins.py` | code outside the application: the list of Oracle-supplied code known to change no data, and the default deny of everything else (other schemas, synonyms, database links) |
| `src/sqlverify/match.py`, `naming.py` | pairing by name, the mapping file, the naming conventions and the nearest name |
| `src/sqlverify/causes.py`, `data/causes.json` | the cause table and its rules |
| `src/sqlverify/pg_builtins.py` | upgrade mode: the list of PostgreSQL-supplied routines known to change no data, and the default deny on a PostgreSQL source of everything else (extensions, other schemas, foreign tables, what a read-only transaction does not stop) |
| `src/sqlverify/data/upgrade_causes.json` | the causes of differences between PostgreSQL major versions (upgrade mode), with the release notes they come from |
| `src/sqlverify/report.py` | the Markdown and JSON reports |
| `src/sqlverify/acceptance.py` | the acceptance file: reading and checking it, and applying its entries to a run (scope, entries that no longer fit) |
| `src/sqlverify/tolerance.py` | the tolerance rules: a value pair under each rule, rows of a view matched again under the rules, the two readings of an object |
| `src/sqlverify/history.py`, `fingerprint.py` | the previous report: reading it, what `--recheck` runs, and the categories of Since the last run; the fingerprints that compare an object's evidence between runs |
| `src/sqlverify/signoff.py` | after the comparisons: the acceptance file applied, the exit code, the sign-off summary, and the start of an acceptance file (`--write-acceptance`) |
| `src/sqlverify/clock.py` | the views and functions whose texts reach a clock or a random value |
| `src/sqlverify/effects.py` | procedures, functions that change data, functions only PL/SQL can call and functions that return rows: pairing, what is not called, calls on both sides, values by nature, verdicts |
| `src/sqlverify/capture.py` | one guarded run in a rolled-back transaction and the rows it changed (for routine calls, and for any statement: `Capturer.run_statement`) |
| `src/sqlverify/triggers.py` | triggers: the tables and events compared, the pairing of triggers by timing and level, what is never run, the statements, values by nature reduced to what is stable, errors by class, verdicts |
| `src/sqlverify/writes.py` | reading routine texts for effects: the tables written, what must not be called, the columns fed by a clock, a random value or a sequence |
| `src/sqlverify/model_mode.py`, `proposer_api.py`, `data/proposer_prompt.md` | the model mode: the file exchange, the checks of proposals, the Anthropic API proposer and its prompt |
| `docs/HOW_IT_WAS_CHECKED.md` | how the verifier was checked, and the evidence behind the measured figures in this README |
| `docs/FINDINGS.md` | what was measured on real applications: views and functions that differ after a migration |
| `docs/CAUSES.md` | every cause in the cause table, generated by `scripts/gen_causes_doc.py` |
| `docs/UPGRADE_CAUSES.md` | every cause of upgrade runs, and the changes tried and not listed, generated by the same script |
| `docs/sample-report/` | `report.md` and `report.json` of a run of the Quickstart |
| `examples/adempiere/` | the ADempiere example: `run_example.py`, its README and `expected.json` |
| `examples/planted-orders/` | the planted example: an Oracle application with packages, its PostgreSQL port under three naming conventions, its rows, the answer key `KEY.json`, `mapping_renamed.toml`, `run_example.py`, its README and `expected.json` |
| `.github/workflows/tests.yml` | the test suite on Python 3.12 and 3.13, with a PostgreSQL service for the live tests |
| `.github/workflows/publish.yml` | publishes a new version to the Python Package Index when the version in `pyproject.toml` changes on `main`, after the test suite |
| `tests/` | the test suite (see `CONTRIBUTING.md`): offline tests (`test_*_offline.py` and the others), which need no server; `test_live_postgres.py`, run against a PostgreSQL server named by `SQLVERIFY_TEST_PG`; fourteen `test_*_live.py` files run against an Oracle server (`SQLVERIFY_TEST_ORA`) and a PostgreSQL server; `test_readme.py`, which checks this README's command blocks and options; `fixtures/`, small example applications written for the tests (packages and their port under three naming conventions with a mapping file, `oracle_packages.sql`, `postgres_packages.sql`, `mapping_hand_port.toml`; the cases of the fix and polish rounds, `oracle_fixes.sql`, `oracle_polish.sql` and their ports; the sign-off workflow, `oracle_signoff.sql`, `postgres_signoff.sql` and its second state `postgres_signoff_b.sql`; the procedures and data-changing functions compared by their effects, `oracle_effects.sql` and `postgres_effects.sql`, loaded by `effects_fixtures.py`; the triggers, `oracle_triggers.sql` and `postgres_triggers.sql`, loaded by `triggers_fixtures.py`; and the shops of 0.1.0 for each engine) |

## Licence

Apache License, Version 2.0. The full text is in `LICENSE`. The copyright notice is in `NOTICE`; section 4(d) of the
licence asks that a redistribution, also of a work derived from this one, carry a readable copy of it.

The default install depends only on `sqlglot`. The database drivers are optional extras, separate packages each
under its own licence; check those licences before you redistribute them with anything built on this tool.
