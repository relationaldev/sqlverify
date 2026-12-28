# Example: ADempiere, Oracle to PostgreSQL

ADempiere is an open-source ERP application. Its project keeps the database code for both Oracle and PostgreSQL:
the views, functions and procedures are two sets of scripts, one per engine, maintained by hand (the PostgreSQL
scripts carry copyright years from 2006 onward), and its demonstration data ships as a seed dump for each engine.
This example loads both and asks sqlverify which views and functions return different results.

`run_example.py` does every step with one command, and uses only this package (with its PostgreSQL and Oracle
drivers), Python's standard library and Docker:

1. downloads from ADempiere's own public repository, at commit `a38062c9319707c826518040104c9a438e364e91`
   (branch `develop`, 2026-10-31), the two seed dumps (`data/seed/Adempiere.jar` and `Adempiere_pg.jar`) and the
   scripts of functions, procedures and views for both engines (`db/ddlutils/oracle/` and `db/ddlutils/postgresql/`):
   500 files, 77 MB, through GitHub's API (5 requests) and its file server, each file checked against the Git
   object id the repository gives for it. ADempiere is licensed under the GPL-2.0; nothing of it is part of this
   package, and it is downloaded into the working folder you name;
2. starts Oracle Database Free (`container-registry.oracle.com/database/free:latest`) and PostgreSQL 17.12 in two
   containers, on two free ports that it picks on 127.0.0.1 (bound to that address only; they are printed), with random passwords that are kept in memory and in the containers'
   environment, never in a file;
3. loads the Oracle seed with `imp` and the PostgreSQL seed with `psql`, inside the containers; drops the functions
   and views the dumps carry; creates the application's own functions, procedures and views from its scripts on each
   engine (several passes, for objects that need one created later);
4. runs `sqlverify --copy-rows --source-is-a-copy --target-is-a-copy` on views and functions: Oracle's rows are copied into the PostgreSQL tables, every
   table is checked to hold the same rows on both, and every view and function present on both is compared;
5. prints a summary and compares every verdict with `expected.json` (object names, verdicts and cause ids only);
6. removes the two containers and their volumes (unless `--keep` is given).

Nothing downloaded is run on your machine: the dumps and scripts are read only by the two database engines inside
the containers (mounted read-only), or sent to them as statements.

## Oracle's licence

Oracle Database Free is licensed by Oracle under its own terms (the Oracle Free Use Terms and Conditions, linked
from the image's page at container-registry.oracle.com). Read them first. The script starts nothing until you state
that you accept them, with `--accept-oracle-license` or the environment variable
`SQLVERIFY_ACCEPT_ORACLE_LICENSE=yes`; without either it prints where the terms are and stops.

## What it needs

- Docker, running. The two images are pulled when they are missing: the Oracle image is about 3.9 GB, PostgreSQL's
  about 0.5 GB.
- Memory: the two containers used at most 3,027 MB together in the last run (Oracle 2,457 MB, PostgreSQL 774 MB,
  sampled every 10 seconds with `docker stats`); they are limited to 5 GB and 4 GB.
- Disk, besides the images: 602 MB in the working folder (the download, the two extracted dumps, the logs and the
  report), and 7,463 MB in the two Docker volumes while it runs (Oracle 5,507 MB, PostgreSQL 1,956 MB, as `du` counts
  them), removed at the end.
- Python 3.12 or later with sqlverify installed with the drivers `[postgres,oracle]`, as in the README's Install.
- Network: GitHub, and the two image registries if an image is missing. GitHub's API allows 60 requests an hour
  without a sign-in; one run makes 5.

## Run it

With the environment of the README's Install active and `SQLVERIFY_HOME` naming the clone of the repository (both
in the README's Install), from any folder:

```sh
python3 "$SQLVERIFY_HOME/examples/adempiere/run_example.py" --workdir ~/sqlverify-adempiere --accept-oracle-license
```

| option | what |
|---|---|
| `--workdir DIR` | the working folder: download, dumps, logs, report (required; made if missing) |
| `--accept-oracle-license` | you accept the licence terms of Oracle Database Free |
| `--prefix NAME` | prefix of the container and volume names (default `sqlverify-ad`); the script stops if a container or volume of that name exists already |
| `--keep` | leave the two containers running at the end, and print the command that removes them |
| `--oracle-image`, `--pg-image` | other images |
| `--write-expected PATH` | for maintainers: write this run's verdicts to a file of the form of `expected.json` |

Exit code 0 when every verdict is as in `expected.json`, 1 when the run finished and at least one differs (each
listed), 2 when the run could not be made.

## What you should see

The last run, with sqlverify 0.2.0 on 7 December 2026, took 299 seconds on an Apple-silicon Mac, with both images
already present and the download already in the working folder from an earlier run (checked in 2 s; the download
itself took 35 s in an earlier run): 70 s to start and load both databases, 22 s to create the functions and views,
and 204 s for sqlverify itself (59 s of it copying the 2.1 million rows and checking them on both sides). The summary
it printed (the folder of the reports shortened to `...`):

```text
sqlverify: 178 views, 47 functions compared; 40 differ (30 with a named cause); 6 undefined on this data, 46 cannot tell; 16 left out; exit code 1; reports in .../report
ADempiere at commit a38062c; source: Oracle AI Database 26ai Free Release 23.26.4.0.0
target: PostgreSQL 17.12 (Debian 17.12-1.pgdg13+1)
tables held identically: 988 (2103091 rows)
views compared: 178 {"CANNOT TELL": 46, "DIFFERENT": 19, "SAME ON n": 104, "SHAPE": 4, "UNDEFINED ON THIS DATA": 5}
views that return rows: 132; of these 23 differ (DIFFERENT, SHAPE or ERROR ON ONE SIDE)
functions compared: 47 {"DIFFERENT": 17, "NO DIFFERENCE IN n CALLS": 29, "UNDEFINED ON THIS DATA": 1}; 17 differ on some call
left out: {"function": 7, "view": 9}
against expected.json: 225 of 225 verdicts as expected
```

Since 0.4.1 the first of these lines begins with the number of the objects left out: `sqlverify: Not clean for sign-off;
16 objects were left out and are not covered: 178 views, ...`.

So, after nearly twenty years of maintenance by hand on both engines: of the 178 views under the same name on both,
46 return no row on the demonstration data and tell nothing; of the 132 that return rows, 23 give different results
on PostgreSQL (19 with differing values, 4 with another row count or other column names), 5 read the clock and are
undefined on these rows, and 104 agree on every row. Of the 47 functions compared, 17 return a different value for
at least one call. 16 objects are left out, each with its reason in the report (on one side only, invalid on one
side, or writing data).

The report is in `WORKDIR/report/` (`report.md` and `report.json`, with every call made); every step's output is in
`WORKDIR/logs/`, and the timings, memory and disk figures in `WORKDIR/run_summary.json`. The working folder can be
deleted afterwards.

Verdicts that read the clock can change with the moment of the run: a view or function is `UNDEFINED ON THIS DATA`
when its own result changes between two reads, and the run waits more than a second between them so that Oracle's
whole-second clock moves. In the two complete runs of this example on 5 December 2026 every verdict was the same,
and the run with 0.2.0 gave the same 225 verdicts again.

Against the `expected.json` of version 0.1.0, version 0.2.0 gives the same verdict for all 225 objects, and three
functions lose one cause label each: `addweeks` and `firstof` lose `oracle-julian-calendar-before-1582` (0.2.0 names
that cause only when every differing call passes a date before 1582-10-05; these two functions also differ on later
dates), and `charat` loses `pg-integer-parameter-refuses-decimal` (0.2.0 no
longer passes a fraction to an integer parameter: such a call is listed as not made). The `expected.json` in this
folder is that of 0.2.0. Version 0.3.0 has not been run on this example: it calls each function with more
values (text at the lengths its source declares, numbers at its declared scales), so a function with no difference
in 0.2.0 can differ in it, and the comparison with `expected.json` would list it.

## Limits of this example

- The Oracle seed was exported in the US7ASCII character set, so any non-ASCII character in its `VARCHAR2` data was
  lost before it was published; the rows are copied from Oracle to PostgreSQL, so both sides hold the same text, but
  differences that need non-ASCII text cannot appear.
- The demonstration data is small: 46 of the 178 views return no row, and many functions read tables that are empty.
- 4 Oracle scripts and 2 PostgreSQL scripts of functions do not compile as shipped at this commit, and 5 Oracle views
  are not created; their objects are left out or exist on one side only.
- `expected.json` was made from a run of this script with sqlverify 0.2.0; another version of sqlverify, of an image
  or of ADempiere can give other verdicts.
