# sqlverify

[![tests](https://github.com/relationaldev/sqlverify/actions/workflows/tests.yml/badge.svg)](https://github.com/relationaldev/sqlverify/actions/workflows/tests.yml)

When an application moves from one database engine to another, its views and stored functions are rewritten, by
hand or by a conversion tool, and are then trusted because they compile and the screens look right. They can still
return other values than before: Oracle reads an empty string as NULL, keeps more digits in a division and counts
days before 1582 in another calendar, and two sets of scripts maintained by hand drift apart. sqlverify finds these
differences by running every view and scalar function of the application on both engines, over the same rows, and
comparing what comes back.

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
- It does not translate or create anything. It never writes to the source, and writes to the target only when asked
  to copy the rows first (`--copy-rows`). It names a likely cause where its
  cause table knows one ([`docs/CAUSES.md`](https://github.com/relationaldev/sqlverify/blob/main/docs/CAUSES.md)); many
  differences get none.

A sample report, from the Quickstart below, is in
[`docs/sample-report/`](https://github.com/relationaldev/sqlverify/blob/main/docs/sample-report/report.md). How the tool
was checked, including the checks it did not pass, is in
[`docs/HOW_IT_WAS_CHECKED.md`](https://github.com/relationaldev/sqlverify/blob/main/docs/HOW_IT_WAS_CHECKED.md).

## Install

Python 3.12 or later (`pyproject.toml` requires 3.12; this version was run on 3.13). In the commands below `python3`
must be such a Python: check with `python3 --version`, and if it is older, use the name of a newer one instead (for
example `python3.13`). The package is not on a package index yet; it is installed from its repository.

```sh
git clone https://github.com/relationaldev/sqlverify.git "$HOME/sqlverify"
export SQLVERIFY_HOME="$HOME/sqlverify"
python3 -m venv ~/sqlverify-venv
. ~/sqlverify-venv/bin/activate
pip install "${SQLVERIFY_HOME}[postgres,oracle,mssql]"
sqlverify --version
```

The last line prints `sqlverify 0.1.0`. If you have the package folder already (the folder that holds this README
and `pyproject.toml`, for example from an unpacked source archive), leave out the first line and write that folder's
path in the second, in place of `$HOME/sqlverify`. The virtual environment is made outside the package folder, in
`~/sqlverify-venv`. pip, while it builds the package, leaves `build/` and `src/sqlverify.egg-info` in the package
folder; they can be deleted after the install. If you may not write into the package folder, copy it first (for
example `cp -R` to a folder of your own) and give the copy's path in the second line.

These lines work as written in zsh (the macOS default) and in bash. Keep the braces in `${SQLVERIFY_HOME}`: zsh
reads `$SQLVERIFY_HOME[...]` as a subscript and passes an empty path to pip. The lines carry no comments, because an
interactive zsh passes a `#` and the words after it to the command. No command block in this README carries a
comment, for the same reason.

In the brackets, name only the drivers you need: `[postgres,mssql]` is enough for the quickstart below,
`[postgres,oracle]` for the ADempiere example, and `db2` adds ibm_db. In a new shell, activate the environment again
with `. ~/sqlverify-venv/bin/activate`.

The drivers are psycopg (PostgreSQL), python-oracledb in thin mode (Oracle; no Oracle client libraries needed) and
pymssql (SQL Server); ibm_db (Db2) downloads IBM's client driver when it installs.
`pip install "${SQLVERIFY_HOME}[test]"` adds pytest for the tests in `tests/` (see `CONTRIBUTING.md`).

## Quickstart: AdventureWorks, SQL Server to PostgreSQL, in local containers

This runs Microsoft's AdventureWorks sample (SQL Server) against a community port of it to PostgreSQL. You need
Docker (the two containers used at most 1.7 GB of memory together in the last run of these steps, sampled every
few seconds with `docker stats`), Python 3.12 or later, `git`, `curl` and `openssl`. Every command below runs in
the folder `~/sqlverify-aw` made in step 1: the inputs, the install log and the report go there. Only pip's build
files go into the package folder (see Install). On an Apple-silicon Mac SQL Server
runs under emulation (`--platform linux/amd64`), which works.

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
minute (5 seconds on an Apple-silicon Mac, under emulation, in the last run of these steps); the second restores the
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
for a local sample. The verifier only reads the source.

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
done. The environment goes to `~/sqlverify-venv`, outside both folders. Then come back to
`~/sqlverify-aw`:

```sh
cd ~/sqlverify-aw
```

**6. Run it.** One command: copy the rows, check them, compare the 20 views.

```sh
S=person,humanresources,production,purchasing,sales
sqlverify --source "mssql://sa@127.0.0.1:$MSSQL_PORT/AdventureWorks?schema=$S" \
          --target "postgresql://postgres@127.0.0.1:$PG_PORT/adventureworks?schema=$S" \
          --copy-rows --out aw-report
echo "exit code $?"
```

The run takes about 40 seconds on a laptop (copying and checking the rows included). It writes
`~/sqlverify-aw/aw-report/report.md` and `~/sqlverify-aw/aw-report/report.json`, and prints these two lines (see Use
below for what the counts mean):

```text
sqlverify: 20 views compared; 9 differ (7 with a named cause); 0 undefined on this data, 0 cannot tell; 1 left out; exit code 1; reports in aw-report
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
loads the application on both, runs `sqlverify --copy-rows` on its views and functions, prints a summary and compares
every verdict with `examples/adempiere/expected.json`. It removes its containers and their volumes at the end.

Oracle Database Free is licensed by Oracle under its own terms; the script starts nothing until you state that you
accept them, with `--accept-oracle-license`. With the environment of Install active (it needs the drivers
`[postgres,oracle]`):

```sh
python3 "$SQLVERIFY_HOME/examples/adempiere/run_example.py" --workdir ~/sqlverify-adempiere --accept-oracle-license
```

What it needs and what it prints are in
[`examples/adempiere/README.md`](https://github.com/relationaldev/sqlverify/blob/main/examples/adempiere/README.md).

## What it reports

You have one application in two databases: the source (the engine you migrate from) and the target (the engine you
migrate to). sqlverify lists the views and the scalar functions that exist under the same name in both, runs each on both over the same rows, and gives every object one verdict:

| verdict | meaning |
|---|---|
| `SAME ON n` | a view: every one of its n rows agreed |
| `NO DIFFERENCE IN n CALLS` | a function: none of the n calls made differed (each returned the same value on both sides, or raised an error on both). The report lists every call. Not a proof: other arguments may still differ |
| `DIFFERENT` | both ran, with the same number of rows and columns, and at least one value differs |
| `SHAPE` | both ran, and the number of rows, the number of columns, the column names, or a column type that cannot hold the same value (a number against a text) differ |
| `ERROR ON ONE SIDE` | one side raised an error where the other returned a result |
| `UNDEFINED ON THIS DATA` | one side's own result changed when run again, or when run with another plan, on the same rows (the clock, a random value, an order the text leaves open). For a view, the columns that changed are set aside and named, and the other columns agree; when they do not, the view is `DIFFERENT` (or `SHAPE`) instead, with the set-aside columns named |
| `CANNOT TELL` | nothing to compare, with the reason: both sides failed, a time limit was reached, or neither returned a row |

For every object that differs, is undefined or cannot be told, the report gives the evidence (the rows found on one side only, or the calls
and the two results) and, where its cause table knows one, a likely cause.

Views are verified: the whole output of each view is compared, row by row. Functions are tested, never certified:
every call made is listed, the optional model mode (below) looks harder, and a function with no difference in its
calls can still differ on arguments no one tried.

Engines: Oracle, SQL Server and PostgreSQL, as source or target, and Db2 as a source. What was run:

- on real estates (three open-source applications with their demonstration data): Oracle AI Database 26ai Free to
  PostgreSQL 17.12 on two estates, and SQL Server 2022 to PostgreSQL 17.12 on one;
- only on a small example of its own: Db2 12.1 as a source, to PostgreSQL;
- PostgreSQL as a source, and Oracle or SQL Server as a target, are implemented but were not run on any estate or
  example.

## What it does not do

- It does not translate anything and does not create objects. Both databases must already hold the migrated views
  and functions.
- It compares only what runs on the rows you have. A view that returns no row tells nothing (`CANNOT TELL`); a
  function is called with arguments taken from your data, the constants its own source compares its parameters
  with, and values chosen by the parameter's type (see How functions are called), not with every possible argument.
- Functions: only scalar functions that change no data, decided by reading their source on both sides. Functions
  that write (INSERT, UPDATE, DELETE, MERGE, COMMIT, sequences, DDL) or run dynamic SQL are left out and listed.
  Functions that read the engine's own catalog (Oracle's dictionary views such as `USER_CONSTRAINTS` or `V$SESSION`,
  PostgreSQL's `pg_catalog` and `information_schema`, SQL Server's `sys` and `INFORMATION_SCHEMA`, Db2's `SYSCAT`
  and `SYSIBM`) are left out as not comparable, with the catalog named: two engines never hold their catalogs alike.
  Stored procedures, triggers and table functions are not compared.
- It never writes to the source. On the target it writes only when you pass `--copy-rows`, and only into a
  PostgreSQL target (copying into Oracle or SQL Server is not in this version).
- A change of type whose values agree (Oracle `NUMBER` against PostgreSQL `integer`) is a note, not a verdict.
- The undefined-result test changes plans with session settings and query hints; it does not reorder rows on disk,
  so a result that depends only on the physical order of rows can go unnoticed.
- Causes are matched by rules on the evidence and the two object texts. A named cause is a likely explanation,
  not a proof; many differences (two scripts that simply say different things) get no cause.
- Every row of a view is read into memory on both sides. Views of many millions of rows need memory to match.
- No cloud service is used, unless you turn on the model mode with the Anthropic API proposer (below). It runs on a
  laptop against local containers or any server it can reach.

## Use

The passwords are read from the environment, never from the URL. Replace the text in the single quotes with each
password; the single quotes make a shell take a `!`, a `$` or a blank in a password as written (a single quote
inside a password is written `'\''`).

```sh
export SQLVERIFY_SOURCE_PASSWORD='the source password'
export SQLVERIFY_TARGET_PASSWORD='the target password'
sqlverify --source "oracle://APP@127.0.0.1:1521/FREEPDB1" \
          --target "postgresql://app@127.0.0.1:5432/app?schema=app" \
          --out report/
```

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
| `--source URL`, `--target URL` | the two databases (both required) |
| `--out DIR` | where `report.md` and `report.json` are written (required; made if missing) |
| `--copy-rows` | first empty the target's tables and copy every table's rows from the source (PostgreSQL target only) |
| `--objects views,functions` | what to compare (default both) |
| `--only REGEX`, `--exclude REGEX` | choose objects by name (repeatable) |
| `--call-timeout 30`, `--statement-timeout 120` | seconds per function call and per view read |
| `--plan-only` | connect, read both catalogs, pair the objects and make sure of the rows; compare nothing; `report.md` is printed and the exit code is 0 |
| `--source-password-env`, `--target-password-env` | other environment variable names for the passwords |
| `--verbose`, `-v` | log messages at level INFO on standard error |
| `--version` | prints `sqlverify 0.1.0` and stops |

The options of the model mode are listed in Model mode below.

When the run ends, one line is printed, for example:

```text
sqlverify: 12 views, 3 functions compared; 2 differ (1 with a named cause); 1 undefined on this data, 1 cannot tell; 0 left out; exit code 1; reports in out
```

"compared" counts the objects run on both sides. "differ" counts the objects `DIFFERENT`, `SHAPE` or `ERROR ON ONE
SIDE` (the ones that make the exit code 1), and "with a named cause" how many of them have a cause from the cause
table. The objects `UNDEFINED ON THIS DATA` and `CANNOT TELL` are counted apart: they are neither differences nor
agreements. "left out" counts the objects listed in the report's Left out section.

Exit codes: **0** nothing differs; **1** at least one object is `DIFFERENT`, `SHAPE` or `ERROR ON ONE SIDE`;
**2** the run could not be made (a connection failed, a wrong argument, an unexpected error). `UNDEFINED ON THIS
DATA` and `CANNOT TELL` do not make the exit code 1; read them in the report.

### Same rows first

A comparison means something only over the same rows. Before comparing, sqlverify checks every table present on
both sides: the row count and a checksum of all rows (read through the drivers, exact numbers by value, a date as
its midnight), over the columns both hold. A table whose stored columns differ, or whose rows differ, is listed,
and every view and function that reads it (through other views and functions, from the engines' dependency
catalogs and the functions' texts) is left out with that reason. With `--copy-rows` the rows are first copied from
the source (triggers and foreign keys not fired while loading), then checked the same way.

### How functions are called

A function is compared when it exists on both sides with the same number of parameters, returns one value, and its
source on both sides changes no data. Its argument tuples come from the places the application calls it (views and
other code, with column arguments), else from columns whose names match the parameters' names (at most 50 tuples).
Then each parameter is given, in turn, these values:

- up to three of its values from those tuples, and for a date the earliest and the latest value of its column (else
  of every date column of the tables held identically);
- every constant that the function's source, on either side, compares the parameter with (`p = 'Y'`, `p IN (...)`,
  `p > 0`, `CASE p WHEN ...`, `DECODE(p, ...)`, also through `NVL(p, ...)` or `UPPER(p)`); a number also one below and
  one above;
- NULL;
- by its type: a number 1, 0, -1, 0.5, 1000000, 2147483647 and 123.4567890123456789012345678 (and 999999937 for a
  name ending in "id"); a text an empty string, a single blank, its first value followed by three blanks, a string
  of 300 characters and `NOWHERE-ID`; a date 2021-06-15 13:45:30 (a time of day), 2021-06-15 (midnight), 2021-01-31
  (a month end), 2024-02-29, 1850-06-15 and 2999-12-31 23:59:59; a boolean true and false.

No call passes a number of more than 38 significant digits: Oracle would receive it rounded and PostgreSQL exact, so
the two engines would be called with different values. Such a call is not made, and the function's notes say how many.

When these values make at most 200 combinations, every combination is called. Otherwise each parameter takes each
of its values while the others keep the values of the first tuple (and of the next tuples while fewer than 40 calls
are made), plus the calls in which every parameter takes the same kind of value at once (all NULL, all empty strings
and zeros, ...). While a function has fewer than 40 calls, each parameter in turn takes further values of its type
(more numbers, texts and dates of the same sorts). A function gets at least 40 calls where its parameters allow (a
function without parameters gets one), and at most 240. Every call runs
inside a transaction that is rolled back right after the fetch, with a time limit, and is made twice; a function
whose result changes between the two calls is `UNDEFINED ON THIS DATA`. The report lists every call made, for every
function, with both results. After the calls every table is checked again on both sides, and the report says whether
any changed.

### When a view's result changes between two reads

When a view's two results differ, each side is read again, and run with other plans. A side is read again only after
more than one whole second has passed since its first read ended, so that a clock of whole seconds (Oracle's
`SYSDATE`) has moved, whichever engine's clock is coarser. If a side's own result changes,
the columns whose values changed (the clock, a random value) are set aside and named, and the other columns are
compared over every row. A difference in them makes the view `DIFFERENT` (`SHAPE` if the row counts differ), and the
reason names the columns set aside; when they agree, the view is `UNDEFINED ON THIS DATA`.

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
- A text column against a date or time column is compared as text: the date or time written
  `YYYY-MM-DD HH:MM:SS` (a date at its midnight, a fraction without trailing zeros) against the text as the other
  engine returned it.
- A boolean equals only a boolean of the same value (SQL Server `bit` is read as a boolean); a boolean column against
  a number column is a pair of types that cannot hold the same value (`SHAPE`). Binary values are compared byte for
  byte.

### How dates and times are compared

Dates and times are compared as instants, never as their texts. Every session the verifier opens runs at UTC
(Oracle `ALTER SESSION SET TIME_ZONE = 'UTC'`, PostgreSQL `SET TimeZone = 'UTC'`; SQL Server and Db2 have no session
time zone). Then:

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
- A function call must return one row of one value; any other result counts as an error on that side.

## Reading the report

`report.md` has, in order:

1. **Result**: the exit code, a table of verdicts for views and functions with the count left out, and the counts of
   objects that differ, of those undefined or that cannot be told (counted apart), and of those with no difference.
2. **Rows**: whether rows were copied, how many tables are held identically, and every table that is not (with
   the reason: only on one side, columns differ, rows differ, read or copy failed). After function calls, whether
   any table changed.
3. **Objects that differ**, most serious first, then **objects undefined on this data or that cannot be told**.
   For each: the verdict and its reason; the cause named from the cause table with the rule that matched (or "No
   cause named"); for a view whose result changes between reads, the columns set aside; then the evidence. For a
   view: the row counts, the counts of rows found on one side only, the columns that differ, and up to three rows
   paired column by column (source value, target value; text in quotes, `NULL` for NULL). For a function: its
   parameters and return types, the tuples called by origin (`data`: from call sites or matching columns; `grid`:
   every combination of the values tried; `edge`: one parameter changed from a data tuple; `aligned`: every
   parameter at the same kind of value), the call outcomes, and up to three calls with both results, the source call
   as text and the target call below the table.
4. **Objects with no difference found**, with any change of type whose values agree.
5. **Left out**, with the reason for each object (only on one side, invalid, reads a table whose rows differ,
   changes data, dynamic SQL, reads the engine's own catalog: not comparable, more than one schema holds the
   name, ...).
6. **Function calls made**: for every function, whatever its verdict, every call with its arguments, both results
   and the outcome.

With `--model-mode` a section **Model mode** comes before Function calls made (see Model mode below).

`report.json` holds everything: the settings, the engines' versions, every table's state, and for every object its
verdict, reason, ways it differs, evidence, the definedness probes that were run, the causes and timings; for every
function every call made (`calls`: the arguments, the two statements, the two results, the outcome). Values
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

- the function's source on both engines (the whole text of the function, as each catalog stores it);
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
sqlverify --source "oracle://APP@127.0.0.1:1521/FREEPDB1" --target "postgresql://app@127.0.0.1:5432/app?schema=app" --out report/ --model-mode --proposer anthropic
```

The Anthropic API proposer needs the SDK: install the package with the extra `model` (for example
`"${SQLVERIFY_HOME}[postgres,oracle,model]"` in place of the brackets in Install). It uses your own key: the SDK reads
`ANTHROPIC_API_KEY` (or its other credential sources) from the environment; sqlverify never reads, prints or stores
it. The model is `claude-opus-5-5` unless `--model` names another, with
adaptive thinking at effort `high` (`--model-effort`). On a refusal the API's server-side fallback answers with
another model unless `--model-fallbacks none` is given; the model that answered is recorded with every call it
proposed.

```sh
sqlverify --source "oracle://APP@127.0.0.1:1521/FREEPDB1" --target "postgresql://app@127.0.0.1:5432/app?schema=app" --out report/ --model-mode --proposer-command "my-proposer --fast"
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
`parameters` as a list of `name`, `type` and `kind`, and `source_text`), and `calls_made` (each: `arguments`, `from`,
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
- **The wait of more than one second applies to views only.** A function's second call of each tuple is made after
  the first pass over all its tuples, without a wait. For a function with few tuples the two calls can fall within
  one whole second, so a clock of whole seconds may not move between them and the function is not found undefined.
- **Catalog readers are recognised from a list of names.** A function is left out as reading an engine's own catalog
  only when its source names a catalog on that list (`sources.CATALOG`). A catalog reached through another name, a
  synonym, dynamic SQL, or a view of the application that imitates a catalog is not recognised.
- **Functions left out.** Functions that change data, run dynamic SQL, exist on one side only (or with another
  number of parameters), do not compile on the source, or do not return one value are left out and listed. Whether a
  function changes data or runs dynamic SQL is read from its source text by rules, not by running it.
- **Procedures and triggers are not examined.** Their texts are read only to find calls of functions and to decide
  whether a function calls code that changes data, runs dynamic SQL or reads a catalog.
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
- **Numbers carried to different lengths differ.** Exact numbers are compared to every digit (see What the
  comparison does, exactly), so a result that agrees to 15 or more significant digits and differs beyond is
  reported as `DIFFERENT`.
- **Engines and versions.** Run on Oracle AI Database 26ai Free, SQL Server 2022 (Developer edition, 16.0.4325.4),
  PostgreSQL 17.12 and Db2 12.1, with Python 3.13; the estates were Oracle to PostgreSQL (two) and SQL Server to
  PostgreSQL (one); Db2 only as a source, on a small example of its own. PostgreSQL as a source, and Oracle or SQL
  Server as a target, were not run. Oracle was reached only through python-oracledb in thin
  mode, with the limit on `TIMESTAMP WITH TIME ZONE` stated in How dates and times are compared.

## Layout

| path | what |
|---|---|
| `src/sqlverify/cli.py` | the command line and exit codes |
| `src/sqlverify/runner.py` | one run: catalogs, pairing, rows, views, functions, causes |
| `src/sqlverify/engines/` | one adapter per engine (connection, catalog, canonical values, calls) |
| `src/sqlverify/rows.py` | table checksums and copying rows |
| `src/sqlverify/views.py`, `functions.py` | the comparison of views, and the function calls |
| `src/sqlverify/compare.py`, `values.py` | canonical values and the comparison rules |
| `src/sqlverify/sources.py` | reading sources: data changes, dynamic SQL, call sites |
| `src/sqlverify/causes.py`, `data/causes.json` | the cause table and its rules |
| `src/sqlverify/report.py` | the Markdown and JSON reports |
| `src/sqlverify/model_mode.py`, `proposer_api.py`, `data/proposer_prompt.md` | the model mode: the file exchange, the checks of proposals, the Anthropic API proposer and its prompt |
| `docs/HOW_IT_WAS_CHECKED.md` | how the verifier was checked, and the evidence behind the measured figures in this README |
| `docs/FINDINGS.md` | what was measured on real applications: views and functions that differ after a migration |
| `docs/CAUSES.md` | every cause in the cause table, generated by `scripts/gen_causes_doc.py` |
| `docs/sample-report/` | `report.md` and `report.json` of a run of the Quickstart |
| `examples/adempiere/` | the ADempiere example: `run_example.py`, its README and `expected.json` |
| `.github/workflows/tests.yml` | the test suite on Python 3.12 and 3.13, with a PostgreSQL service for the live tests |
| `tests/` | unit tests; `test_live_postgres.py` runs against a server named by `SQLVERIFY_TEST_PG`; `tests/test_readme.py` checks this README's command blocks; `fixtures/` small example applications |

## Licence

Apache License, Version 2.0. The full text is in `LICENSE`. The copyright notice is in `NOTICE`; section 4(d) of the
licence asks that a redistribution, also of a work derived from this one, carry a readable copy of it.

The default install depends only on `sqlglot`. The database drivers are optional extras, separate packages each
under its own licence; check those licences before you redistribute them with anything built on this tool.
