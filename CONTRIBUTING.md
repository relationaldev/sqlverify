# Contributing

## Running the tests

Python 3.12 or later. From the folder that holds `pyproject.toml`:

```sh
python3 -m venv ~/sqlverify-dev
. ~/sqlverify-dev/bin/activate
pip install ".[test,postgres]"
pytest tests
```

Without a database the suite runs every offline test; the tests in `tests/test_live_postgres.py` are skipped. To run
them too, start a throwaway PostgreSQL and name it in two environment variables (the tests create and drop a schema
of their own, `sqlverify_t`):

```sh
docker run -d --name sqlverify-test-pg -e POSTGRES_PASSWORD=sqlverify-test -p 127.0.0.1:55432:5432 postgres:17.12
export SQLVERIFY_TEST_PG=postgresql://postgres@127.0.0.1:55432/postgres
export SQLVERIFY_TEST_PG_PASSWORD=sqlverify-test
pytest tests
docker rm -f -v sqlverify-test-pg
```

Fourteen test files need an Oracle server as well (Oracle Database Free in a container is enough, 23ai or later for the
BOOLEAN checks) and the extra `oracle`, and are skipped unless both servers are named: `SQLVERIFY_TEST_ORA` (for
example `oracle://APP@127.0.0.1:1521/FREEPDB1`, a user used for nothing else: the tests drop and create objects of
their own in it) with `SQLVERIFY_TEST_ORA_PASSWORD`, and `SQLVERIFY_TEST_PG` as above, as a user that may create
databases. Each file names its objects and its PostgreSQL database apart, and removes both at the end:

| file | Oracle objects | PostgreSQL database |
|---|---|---|
| `tests/test_packages_live.py` | those of `tests/fixtures/oracle_packages.sql` | `sqlverify_pk_...`, one per naming convention, and `sqlverify_pk_plan` |
| `tests/test_fixes_live.py` | `fx_...`, `hc_...` | `sqlverify_fixes` |
| `tests/test_polish_live.py` | `px_...` | `sqlverify_polish` |
| `tests/test_merge_live.py` | `mg_...` | `sqlverify_merge` |
| `tests/test_signoff_live.py` | `so_...` | `sqlverify_signoff` |
| `tests/test_signoff_fixes_live.py` | `sf_...` | `sqlverify_sfix` |
| `tests/test_signoff_clock_live.py` | `sg_...` | `sqlverify_sclock` |
| `tests/test_effects_live.py` | `ef_...` | `sqlverify_effects` |
| `tests/test_triggers_live.py` | `tg_...` | `sqlverify_triggers` |
| `tests/test_timeouts_live.py` | `to_...` | `sqlverify_timeouts` |
| `tests/test_rows_bound_live.py` | `rb_...` | `sqlverify_rows` |
| `tests/test_observed_live.py` | `ob_...` | `sqlverify_observed` |
| `tests/test_lost_live.py` | `lc_...` | `sqlverify_lost` (and its schema `lc_x`) |
| `tests/test_values_j_live.py` | `jv_...` | `sqlverify_values` |

`tests/test_upgrade_live.py` compares PostgreSQL against PostgreSQL (upgrade mode) and needs two PostgreSQL servers
of different major versions, the older as the source; it is skipped unless both are named, as users that may create
databases and extensions (pgcrypto, dblink and postgres_fdw, which the official images ship). It creates the database
`sqlverify_upgrade` on each (after `SQLVERIFY_TEST_PG_DB_PREFIX`), loads `tests/fixtures/pg_upgrade.sql`, and drops it
at the end; it takes about three minutes (a call and a view read run out of time on purpose). One test reads both
servers' logs (it turns `log_statement = 'all'` on for its run with `ALTER SYSTEM` and resets it after): start the
servers with `-c logging_collector=on` and say with `SQLVERIFY_TEST_PG_SERVERS_ARE_MINE=yes` that nobody else uses them,
as below, or that test is skipped and no setting is changed:

```sh
docker run -d --name sqlverify-test-pg16 -e POSTGRES_PASSWORD=sqlverify-test -p 127.0.0.1:25516:5432 postgres:16.16 \
    -c logging_collector=on
docker run -d --name sqlverify-test-pg18 -e POSTGRES_PASSWORD=sqlverify-test -p 127.0.0.1:25518:5432 postgres:18.7 \
    -c logging_collector=on
export SQLVERIFY_TEST_PG_OLD=postgresql://postgres@127.0.0.1:25516/postgres
export SQLVERIFY_TEST_PG_OLD_PASSWORD=sqlverify-test
export SQLVERIFY_TEST_PG_NEW=postgresql://postgres@127.0.0.1:25518/postgres
export SQLVERIFY_TEST_PG_SERVERS_ARE_MINE=yes
export SQLVERIFY_TEST_PG_NEW_PASSWORD=sqlverify-test
pytest tests/test_upgrade_live.py
docker rm -f -v sqlverify-test-pg16 sqlverify-test-pg18
```

The causes it names come from `src/sqlverify/data/upgrade_causes.json`; after changing that file, run
`python3 scripts/gen_causes_doc.py`, which writes `docs/CAUSES.md` and `docs/UPGRADE_CAUSES.md` (with `--check` it
writes nothing and exits 1 when either is out of date).

One test of `tests/test_fixes_live.py` also reads the Oracle schema with a second account that sees less than the
owner, and is skipped unless `SQLVERIFY_TEST_ORA_READER` names it (a user with CREATE SESSION and nothing else; the
test grants it what it needs on the `hc_...` objects), with `SQLVERIFY_TEST_ORA_READER_PASSWORD`.
`tests/test_live_postgres.py` creates and drops the database `sqlverify_other`.

`tests/test_effects_live.py` and `tests/test_triggers_live.py` compare procedures and triggers by their effects;
their Oracle user needs CREATE JOB and CREATE TRIGGER as well. `tests/test_timeouts_live.py` runs with
`--call-timeout 2` and takes about half a minute; `tests/test_rows_bound_live.py` patches the bound on the rows of a
call down to 50 and takes about 20 seconds. On a shared PostgreSQL server where you may create only databases
whose names start with a prefix of your own, set `SQLVERIFY_TEST_PG_DB_PREFIX` to it (for example `svt_`): every
database in the table is then created under that prefix. The workflow in `.github/workflows/tests.yml` does not run
these fourteen.

Every numeric parameter also takes numbers at the edges of the engines' number types (the largest number Oracle's
`NUMBER` holds, 1E125, 1E-130, ...), at which a routine that multiplies or divides often computes past Oracle's limit.
The live tests written for other behaviour whose fixtures do so run under the tolerance rule `number_edges_set_aside`
and check that it set aside nothing else (`tests/live_names.py`): `test_lost_live.py`, `test_packages_live.py`,
`test_polish_live.py`, `test_rows_bound_live.py`, `test_timeouts_live.py` and `test_signoff_live.py` (in its
rules). `tests/test_values_j_live.py` checks those numbers themselves, without the rule
and with it.

Some tests need more than Python and skip themselves otherwise: the README's shell checks run `zsh` and `bash` when
they are installed, and the install check downloads packages from the package index; the tests of the Anthropic API
proposer need the extra `model`. The workflow in `.github/workflows/tests.yml` runs the same suite on Python 3.12 and
3.13 with a PostgreSQL service, on every push and pull request; `.github/workflows/publish.yml` publishes a new
version to the Python Package Index when the version in `pyproject.toml` changes on `main`, after the same tests.

`tests/test_readme.py` checks the README itself: every command block must be safe to type into an interactive zsh or
bash, and every option the README names must be one the command line accepts. Change the README and the tests
together.

## Reporting a difference the tool missed or got wrong

The most useful report is one that someone else can run. Please open an issue with:

1. the two engines and their versions (the report's `report.json` records them under `source` and `target`);
2. the sqlverify version (`sqlverify --version`) and the command you ran (without passwords);
3. the object's verdict and reason as `report.md` gives them, and what you expected instead;
4. the smallest case that shows it: the two definitions of the view, function, procedure or trigger and a few rows
   (or the call, or the statement on the trigger's table) that give the two results, written so that it runs on both
   engines; for a procedure or a trigger, the rows each side changed. Leave out anything you may not share; a case
   rebuilt on invented rows is better than none;
5. what each engine's own client (`sqlplus`, `sqlcmd`, `psql`, `db2`) returns for that query or call, if you checked
   it there.

Kinds of report, and what each needs:

- **A difference the tool missed** (`SAME ON n`, `NO DIFFERENCE IN n CALLS`, `NO ERROR ON ONE SIDE IN n CALLS` or
  `NO DIFFERENCE IN n STATEMENTS` where the engines do different things): the query, call or
  statement, and both results. For a function, a procedure or a trigger, the arguments or values: these are tested,
  never certified, so a missed call is expected to exist; such a report says which kinds of value the tool should try.
- **A false alarm** (`DIFFERENT`, `SHAPE`, `ERROR ON ONE SIDE`, `DIFFERENT EFFECTS` or `ONE SIDE ONLY` where the two
  do the same): the rows on one side only, or the call and both outcomes, from the report's evidence, and the
  clients' output that shows them equal. Most often the cause is
  in the comparison rules (the README's section What the comparison does, exactly); say which rule you think is wrong.
- **A wrong or missing cause**: the cause the report named (its id, from `docs/CAUSES.md`) and the one you believe is
  right, with the engine behaviour that shows it.

Please do not attach production data or a database dump.

## Changes

Keep a change small and give it a test. A change to a verdict or to the comparison rules needs a test that fails
before it and passes after, and a line in `CHANGELOG.md`. `docs/CAUSES.md` is generated from
`src/sqlverify/data/causes.json` by `python3 scripts/gen_causes_doc.py`; edit the JSON, not the Markdown.
