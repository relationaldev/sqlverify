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

Seven test files need an Oracle server as well (Oracle Database Free in a container is enough, 23ai or later for the
BOOLEAN checks) and the extra `oracle`, and are skipped unless both servers are named: `SQLVERIFY_TEST_ORA` (for
example `oracle://APP@127.0.0.1:1521/FREEPDB1`, a user used for nothing else: the tests drop and create objects of
their own in it) with `SQLVERIFY_TEST_ORA_PASSWORD`, and `SQLVERIFY_TEST_PG` as above, as a user that may create
databases. Each file names its objects and its PostgreSQL database apart, and removes both at the end:

| file | Oracle objects | PostgreSQL database |
|---|---|---|
| `tests/test_packages_live.py` | those of `tests/fixtures/oracle_packages.sql` | one per naming convention |
| `tests/test_fixes_live.py` | `fx_...` | `sqlverify_fixes` |
| `tests/test_polish_live.py` | `px_...` | `sqlverify_polish` |
| `tests/test_merge_live.py` | `mg_...` | `sqlverify_merge` |
| `tests/test_signoff_live.py` | `so_...` | `sqlverify_signoff` |
| `tests/test_signoff_fixes_live.py` | `sf_...` | `sqlverify_sfix` |
| `tests/test_signoff_clock_live.py` | `sg_...` | `sqlverify_sclock` |

The workflow in `.github/workflows/tests.yml` does not run these seven.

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
4. the smallest case that shows it: the two definitions of the view or function and a few rows (or the function call)
   that give the two results, written so that it runs on both engines. Leave out anything you may not share; a case
   rebuilt on invented rows is better than none;
5. what each engine's own client (`sqlplus`, `sqlcmd`, `psql`, `db2`) returns for that query or call, if you checked
   it there.

Kinds of report, and what each needs:

- **A difference the tool missed** (`SAME ON n` or `NO DIFFERENCE IN n CALLS` where the engines return different
  values): the query or call, and both results. For a function, the arguments: functions are tested, never certified,
  so a missed call is expected to exist; such a report says which kinds of value the tool should try.
- **A false alarm** (`DIFFERENT`, `SHAPE` or `ERROR ON ONE SIDE` where the two return the same values): the rows on
  one side only, from the report's evidence, and the clients' output that shows them equal. Most often the cause is
  in the comparison rules (the README's section What the comparison does, exactly); say which rule you think is wrong.
- **A wrong or missing cause**: the cause the report named (its id, from `docs/CAUSES.md`) and the one you believe is
  right, with the engine behaviour that shows it.

Please do not attach production data or a database dump.

## Changes

Keep a change small and give it a test. A change to a verdict or to the comparison rules needs a test that fails
before it and passes after, and a line in `CHANGELOG.md`. `docs/CAUSES.md` is generated from
`src/sqlverify/data/causes.json` by `python3 scripts/gen_causes_doc.py`; edit the JSON, not the Markdown.
