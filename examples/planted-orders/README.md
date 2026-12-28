# Example: the planted estate, Oracle packages under three naming conventions

A small orders-and-invoices application written for Oracle, and its port to PostgreSQL as a migration would leave
it, held in three PostgreSQL databases that differ only in how the functions of Oracle packages are named. Every
difference between the Oracle side and the port was planted on purpose and is recorded in an answer key,
`KEY.json`. The example shows how sqlverify pairs package functions under each naming convention (and through a
mapping file where no rule can), which planted differences it finds, which functions it leaves out and why, and
which differences it does not find.

All of it (the SQL of both sides, the rows, the key and the scripts) was written for sqlverify and is under the
repository's licence, Apache-2.0 (`LICENSE` and `NOTICE` at the top of the repository). The passwords are
throwaway values, made at random for each run.

## The application

On Oracle, in the schema `ORDAPP`:

- 6 tables with 200 rows (customers 30, products 25, orders 45, order lines 60, invoices 30, audit log 10): NULLs,
  zero and negative amounts, dates with a time of day, texts with leading and trailing blanks and mixed case, `CHAR`
  columns; no empty string (Oracle cannot store one); 2 sequences;
- 4 views and 5 standalone functions;
- 6 packages (`PKG_CUST`, `PKG_PROD`, `PKG_ORD`, `PKG_INV`, `PKG_FMT`, `PKG_ADMIN`) with 45 public functions, 2
  public procedures and 3 private routines (2 functions and 1 procedure defined in a package body only), 2 public
  constants, 1 public variable, 2 variables of a package body, 1 collection type, 1 initialisation block, and 3
  overloaded names.

The port, in each of the three databases: `NUMBER` became `numeric`, `VARCHAR2` `varchar`, `CHAR` `char` and `DATE`
`timestamp(0)`; the package state lives in session settings, and the package's initialisation block became a
function of the target only (`init_state`).

## How the package functions are paired

| database | schema of tables, views, standalone functions | `PKG.FN` becomes | how sqlverify pairs it |
|---|---|---|---|
| `pg_schema_per_package` | `ordapp` | `pkg.fn`: a schema per package (as Ora2Pg does by default) | convention `schema`, detected per package from the target; the package schemas are read although the target URL names only `ordapp` |
| `pg_dollar` | `ordapp` | `ordapp.pkg$fn` (as the AWS conversion tools do) | convention `dollar`, detected per package |
| `pg_renamed` | `sales_core` (not the Oracle user's name) | `sales_core.pkg__fn`, except 2 package functions renamed outright | convention `double-underscore`, detected per package; the schema and the 6 objects no rule finds through `mapping_renamed.toml` |

The 6 objects renamed outright in `pg_renamed` are listed in `pairs.tsv`: the tables `CUSTOMERS` (`clients`) and
`INVOICES` (`bills`), the view `V_OPEN_ORDERS` (`pending_orders`), the standalone function `F_REGION_NAME`
(`region_label`) and the package functions `PKG_CUST.ORDER_COUNT` (`client_order_tally`) and `PKG_INV.BALANCE_DUE`
(`amount_outstanding`). `mapping_renamed.toml` was made from that list and the schema name alone, in the format of
the main README's section Names that differ:

```toml
[schemas]
ORDAPP = "sales_core"

[tables]
CUSTOMERS = "clients"
INVOICES = "bills"

[views]
V_OPEN_ORDERS = "pending_orders"

[functions]
F_REGION_NAME = "region_label"

[package_functions]
"PKG_CUST.ORDER_COUNT" = "client_order_tally"
"PKG_INV.BALANCE_DUE" = "amount_outstanding"
```

## The answer key

`KEY.json` has one entry per object: its kind, its Oracle name (with the parameter types of an overload), its name in
each of the three databases (null where it has none), its class, the reason, and, for every planted difference, a
call that shows it with the values each side returns. The key was verified on the engines before sqlverify was run on
it: all 22 differing key calls return the stated values on Oracle and on each of the three databases, and every
class A function agrees on 18 to 24 calls of the key's author.

| class | meaning | package functions | standalone functions | views |
|---|---|---|---|---|
| A | the two sides agree | 14 | 3 | 2 |
| B | they differ, for a value that ordinary calls reach (the data, NULL, values by type) | 14 | 2 | 2 |
| C | they differ only for a value that no table holds and neither text names | 4 | 0 | 0 |
| D | must be left out, with the reason | 10 public functions, 2 public procedures, 3 private routines | 0 | 0 |
| E | depends on package state | 3 | 0 | 0 |

Class B covers, among others: `||` with a NULL operand, `GREATEST` with a NULL argument, `ROUND` of a half on a
`NUMBER` and on a `double precision`, `ADD_MONTHS` at a month's end, `ROUND(date, 'MM')`, `SUBSTR` from position 0,
`TO_CHAR` of a fraction, the length of a `CHAR` variable, the empty string, a `SELECT INTO` that finds no row, the
precedence of `||` and `+`, a date with a time of day compared with a day, and integer division in the port. Class D
holds one function for each reason a function must be left out: an `INSERT`, a sequence, an autonomous transaction,
a call of a private procedure that writes, dynamic SQL, a BOOLEAN result, a record, a collection, an OUT parameter,
and a function that exists on Oracle only. Other entries (tables, sequences, constants, a variable, a type, the
initialisation block) have no class.

## Run it

You need Docker, running; Python 3.12 or later with sqlverify installed with the drivers `[postgres,oracle]` (the
main README's Install); and this folder, from the clone of the repository (`SQLVERIFY_HOME`, also in Install). The
images `container-registry.oracle.com/database/free:latest` (about 3.9 GB) and `postgres:17.12` (about 0.5 GB) are
pulled when they are missing. The containers are limited to 4 GB (Oracle) and 2 GB (PostgreSQL) of memory.

Oracle Database Free is licensed by Oracle under its own terms (the Oracle Free Use Terms and Conditions, linked from
the image's page at container-registry.oracle.com). Read them first; the script starts nothing until you state that
you accept them, with `--accept-oracle-license` or the environment variable `SQLVERIFY_ACCEPT_ORACLE_LICENSE=yes`.

```sh
python3 "$SQLVERIFY_HOME/examples/planted-orders/run_example.py" --workdir ~/sqlverify-planted --accept-oracle-license
```

`run_example.py`:

1. starts Oracle Database Free and PostgreSQL 17.12 in two containers, `PREFIX-ora` and `PREFIX-pg`, on two free
   ports that it picks on 127.0.0.1 (bound to that address only), with throwaway passwords made at random, kept in
   memory and in the containers' environment, never in a file;
2. creates the Oracle user `ORDAPP` and loads `oracle/*.sql` and `data/ora_data.sql` with SQL*Plus inside the
   container (every object must compile); creates the three PostgreSQL databases and loads each one's folder and its
   rows (`data/pg_data.sql`, or `data/pg_renamed_data.sql` for `pg_renamed`);
3. records a row count and a hash of every table and the state of both sequences, on Oracle and in each database;
4. runs sqlverify on each database, the source always the Oracle schema (`WORKDIR/<database>/report.md` and
   `report.json`):

   | database | target URL | options |
   |---|---|---|
   | `pg_schema_per_package` | `postgresql://postgres@127.0.0.1:PORT/pg_schema_per_package?schema=ordapp` | none |
   | `pg_dollar` | `postgresql://postgres@127.0.0.1:PORT/pg_dollar?schema=ordapp` | none |
   | `pg_renamed` | `postgresql://postgres@127.0.0.1:PORT/pg_renamed?schema=sales_core` | `--mapping mapping_renamed.toml` |

5. scores each run against `KEY.json`: how many objects with a counterpart are paired with the key's counterpart,
   how many with another (a wrong pair), and what the run said of each class;
6. checks that no table and no sequence changed on either side, compares every verdict, target and cause, and every
   object left out with its reason, with `expected.json`, and removes the two containers and their volumes.

| option | what |
|---|---|
| `--workdir DIR` | the folder of the three reports and `run_summary.json` (required; made if missing) |
| `--accept-oracle-license` | you accept the licence terms of Oracle Database Free |
| `--prefix NAME` | prefix of the container names (default `sqlverify-po`); the script stops if a container of that name exists already |
| `--keep` | leave the two containers running, and print the commands that run sqlverify on them by hand and that remove them |
| `--oracle-image`, `--pg-image` | other images |
| `--write-expected PATH` | for maintainers: write this run's verdicts to a file of the form of `expected.json` |

Exit code 0 when every verdict is as in `expected.json` and no table changed, 1 when the run finished and something
differs (each difference listed), 2 when the run could not be made.

## What you should see

`expected.json` holds the verdicts of 0.3.0. They were made without the script's containers: the same
files were loaded into an Oracle AI Database 26ai Free 23.26.4 and a PostgreSQL 17.12 server already running (the
Oracle user had another name, written back as `ORDAPP` for the score), and the three runs of sqlverify (14 to 16 s
each), the score and the comparison are those of `run_example.py`. The script itself, with its containers, was not run
with this version, so how long it takes end to end was not measured. Each of the three runs printed the same summary
line:

```text
sqlverify: Not clean for sign-off; 13 objects were left out and are not covered: 4 views, 42 functions compared; 19 differ (9 with a named cause; 1 only with an empty string); 0 undefined on this data, 0 cannot tell; 13 left out; exit code 1; reports in .../pg_schema_per_package
```

and the score against the key was the same for the three databases:

```text
pg_schema_per_package: 0 wrong pairs; 59 of 59 objects with a counterpart paired
  key class A function: NO DIFFERENCE IN n CALLS 3
  key class A package function: NO DIFFERENCE IN n CALLS 14
  key class B function: differs 2
  key class B package function: differs 14
  key class C package function: NO DIFFERENCE IN n CALLS 4
  key class D package function: NO DIFFERENCE IN n CALLS 2; left out: a PL/SQL-only type: a collection declared in a package (the result, TABLE (PKG_ORD.T_NUM_LIST)) 1; left out: a PL/SQL-only type: a record (the result, PL/SQL RECORD (CUSTOMERS)) 1; left out: changes data: source: INSERT; COMMIT; an autonomous transaction; target: INSERT 1; left out: changes data: source: INSERT; target: INSERT 1; left out: changes data: source: a sequence; target: a sequence 1; left out: changes data: source: calls PKG_ADMIN.WRITE_TOUCH (UPDATE); target: calls write_touch (UPDATE) 1; left out: dynamic SQL: source: dynamic SQL; target: dynamic SQL 1; left out: no counterpart on the target 1
  key class D package procedure: left out: a procedure (procedures are compared by their effects only with --compare-effects, --source-is-a-copy and --target-is-a-copy) 2
  key class D private function: left out: private to the package body (not declared in the specification) 2
  key class D private procedure: left out: private to the package body (not declared in the specification) 1
  key class DIFFERENT view: differs 2
  key class E package function: NO DIFFERENCE IN n CALLS 2; differs 1
  key class SAME view: SAME ON n 2
tables and sequences changed by the runs (32 checked): none
against expected.json: 138 of 138 verdicts as expected
```

(`pg_dollar` and `pg_renamed` name the private procedure the function calls by their own convention:
`pkg_admin$write_touch`, `pkg_admin__write_touch`.)

Against 0.2.0, three things changed: `PKG_ORD.ORDER_TOTALS`
(an OUT parameter) is now compared, by its outputs, and agrees; `PKG_ADMIN.SET_CURRENCY` of class E now differs; and
`PKG_FMT.CODE_LEN` of class B is now also given a cause. The last two rest on a difference the key's author had not
considered: Oracle counts the size of a `VARCHAR2` or `CHAR` in bytes and PostgreSQL in characters. `SET_CURRENCY('é'
x 6)` (6 characters, 12 bytes) fails on Oracle with ORA-06502, the package variable being a `VARCHAR2(10)`, and
returns on PostgreSQL, whose variable is a `varchar(10)`; `CODE_LEN('éééé')` fails on Oracle (a `CHAR(6)` variable)
and returns 4 on PostgreSQL. Both name the cause `oracle-byte-length-multibyte-text` (the main repository's
`docs/CAUSES.md`).

Every numeric parameter also takes numbers at the edges of the engines' number types (the largest number Oracle's
`NUMBER` holds, 1E125, 1E-130, 1E38 to 1E40, 1E-40, and their negatives; the main README's When numbers reach the
edges of the number types). In `pg_schema_per_package` 420 such calls were made: 340 agree, 20 fail on both sides, and
60 do not agree (39 differ, 14 fail on PostgreSQL only, 7 on Oracle only), all of them in functions that differ in
other calls too, so no object differs only at those numbers and the verdicts are as before them. 1E126 and 1E-131,
which Oracle's `NUMBER` cannot hold, were not passed (156 calls listed as not made, `not_fit`).

What that says, the same under each of the three conventions:

- **Pairing: 0 wrong pairs; 59 of 59 objects with a counterpart paired** (6 tables, 4 views, 5 standalone functions
  and 44 package functions; the 45th, `PKG_FMT.LEGACY_CODE`, has no counterpart and is listed as such). In
  `pg_renamed` the 6 outright renames are paired through the mapping file and every other package function by the
  convention `double-underscore`, detected per package.
- **The reachable planted differences: 14 of 14 package functions found**, and 2 of 2 standalone functions; both
  views of class B are `DIFFERENT`.
- **No false difference**: none of the 14 class A package functions, 3 standalone functions and 2 views is reported
  as differing.
- **Left out, each with the reason**: the functions that change data (an `INSERT`, a sequence, an autonomous
  transaction, a call of a private procedure that writes), run dynamic SQL, return a record or a collection, or have
  no counterpart; the 2 procedures, which only the two options would compare; the 3 private routines.
  None of them was called: no table and no sequence changed. Two functions of class D are compared and agree:
  `PKG_INV.IS_PAID` returns BOOLEAN, which is a type of SQL from Oracle 23ai on (on Oracle 19c and earlier it would be
  left out with the server's version named), and `PKG_ORD.ORDER_TOTALS`, which has an OUT parameter, is called from a
  PL/SQL block and compared by its outputs; it changes no data.
- **Package state**: the 3 class E functions are compared, and the report says which package variables each reads or
  sets; on Oracle the package state is reset before each call, so every call starts from the initialisation block's
  values, and on PostgreSQL every call runs in a transaction that is rolled back. Two agree; `PKG_ADMIN.SET_CURRENCY`
  differs for multi-byte text, as above.
- **Not found: 0 of the 4 class C differences.** Each needs one value that the ordinary mode never tries, since no
  table holds it and neither text names it as a literal: `PKG_PROD.BULK_DISCOUNT(144)` (a boundary written
  `c_bulk_step * c_bulk_step` with `>=` on Oracle and `12 * 12` with `>` in the port: 10 against 5),
  `PKG_PROD.WEIGHT_BAND(21)` (a boundary `3 * 7`, `<=` against `<`: `'LIGHT'` against `'MEDIUM'`),
  `PKG_INV.WINTER_PROMO` for a day from 15 to 31 January 2025 (a window of a whole month on Oracle, 14 days in the
  port: 1 against 0), and `PKG_INV.FX_RATE('CHF')` (a branch the port keeps for a code it writes as
  `chr(67)||chr(72)||chr(70)`: NULL against 0.91). These are what the README means by "functions are tested, never
  certified": each of them is reported `NO DIFFERENCE IN n CALLS`, with every call made listed. The optional model
  mode, in which a proposer reads both texts and proposes further calls, was not run on this example.

`expected.json` holds, per database, the summary line, every compared object with its target, verdict and cause ids,
every object left out with its reason, and the score against the key. Its 138 verdicts are the 46 objects compared
in each of the three databases.

## Files

| path | what |
|---|---|
| `oracle/` | the Oracle side: tables and sequences, views and standalone functions, one file per package |
| `pg_schema_per_package/` | the port, written by hand, a schema per package |
| `pg_dollar/`, `pg_renamed/` | the same port under the two other conventions, generated from `pg_schema_per_package/` by `tools/gen_conventions.py` (which also writes `pairs.tsv` and `data/pg_renamed_data.sql`) |
| `data/` | the rows: `ora_data.sql`, `pg_data.sql` and `pg_renamed_data.sql`, generated by `tools/gen_data.py` (fixed seed) |
| `tools/` | the two generators; the files they write are shipped, and running them again writes the same bytes |
| `KEY.json` | the answer key |
| `pairs.tsv` | the 6 objects renamed outright in `pg_renamed` |
| `mapping_renamed.toml` | the mapping file for `pg_renamed`, made from `pairs.tsv` and the schema name |
| `run_example.py` | the run described above |
| `expected.json` | the verdicts of the last run, per database |

## Limits of this example

- It is small and was written to plant differences, so the share of functions that differ (19 of 46 compared objects)
  says nothing about a real application.
- The rows hold no empty string, no value 21 or 144, and no date from 15 to 31 January 2025, so that class C stays
  out of reach of the data on purpose.
- The key and `expected.json` were made on Oracle AI Database 26ai Free (23.26.4) and PostgreSQL 17.12; another
  version of an engine, or of sqlverify, can give other verdicts.
