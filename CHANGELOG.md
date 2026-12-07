# Changelog

## 0.2.0 (2026-12-07): Oracle packages, name mapping and sign-off

### New

- **Oracle packages.** With an Oracle source, every routine a package specification declares is accounted for in the
  report. Its functions are compared under the rules of standalone functions, called as `OWNER.PACKAGE.FUNCTION`
  with every parameter given; procedures, private routines (body only), pipelined functions, functions with an OUT or
  IN OUT parameter, a PL/SQL-only type (a record, a collection declared in a package, a cursor), a collection or
  object of a schema-level SQL type, or no counterpart are listed with the reason. Parameters, types, modes and
  defaults come from `ALL_PROCEDURES` and `ALL_ARGUMENTS`, the texts from `ALL_SOURCE`. A package whose specification
  does not compile is listed with the routines its text declares.
- Whether a package function changes data, runs dynamic SQL or reads the catalog is read from its own text in the
  package body and from every routine it reaches (private routines, other packages, standalone routines, the
  initialisation of every package reached). A function that reads or sets a package variable is compared, the report
  names the variables, and on Oracle the package state is reset before each call. A package constant whose value is
  one literal is read as that literal where the values of calls are taken from a function's text.
- **Counterparts under the naming conventions of conversion tools**: a schema per package (`pkg.f`, Ora2Pg's
  default; such schemas are read on a PostgreSQL target even when the URL does not name them), `pkg$f`, `pkg_f` and
  `pkg__f`, detected per package from the target or given with `--package-naming`. Overloads are paired by the number
  and the kinds of their parameters, or left out, never paired by a guess.
- **`--mapping FILE`**: a TOML file of names that differ (schemas, tables, views, standalone functions, package
  functions); it applies to the check and the copy of the rows too. An entry that matches nothing is reported.
- **`--plan-only`** (of 0.1.0) now opens its report with a plan summary and lists every pair with how it was found,
  the objects without a counterpart (with the nearest name on the other side) and the mapping file's entries.
- **`--time-zone ZONE`**: the session time zone set on both sides (UTC by default, as in 0.1.0), recorded in both
  reports with what each server reports and the source's clock offset.
- **The sign-off workflow.** `--accept FILE`: an acceptance file (TOML) of accepted differences, one entry per
  object with a `reason` and `by` (both required), an optional `until` date and, for a view, optional `columns`; an
  accepted object is compared and reported as before, in a section of its own, and does not count towards exit
  code 1. Tolerance rules in the same file, each off unless turned on: `significant_digits`, `trailing_blanks`,
  `empty_string_as_null`, `timestamps_to_the_second`; every object is read strictly and under the rules, and both
  readings are reported. Entries that no longer fit are listed with their kind, never applied by a guess.
  `--previous REPORT` adds the section Since the last run (NEW, FIXED, CHANGED, UNCHANGED, APPEARED, DISAPPEARED, NOT
  RUN NOW, NOT RUN BEFORE; reports of 0.1.0 are read), with a fingerprint of each object's evidence so that the same
  verdict with other evidence is CHANGED. `--exit-on-new` makes the exit code depend only on differences new or
  changed since that report and not accepted. `--recheck REPORT` runs only the objects not in agreement in it.
  `--write-acceptance FILE` starts an acceptance file with one entry per difference, each with an empty reason that
  the run refuses until it is written.
- **The report.** `report.md` opens with the sign-off summary (clean for sign-off or not and why, the counts, and the
  record of the run: version, endpoints without passwords, the schemas read, engine versions, start and end, the
  SHA-256 of the acceptance file, the mapping file and the previous report, the rows held identically). New sections:
  Packages, Unmatched objects, Mapping file, Arguments that do not fit a parameter, and those of the sign-off
  workflow. `report.json` gains `signoff`, `rules_in_force`, `strict`, `agree_only_under` and `fingerprint` on every
  object, `not_selected`, `packages`, `unmatched`, `mapping`, `pairing.objects`, `narrowed_parameters`, and per call
  `values_from`.
- The model mode sends a package function's own text and its declaration, not the whole package.
- `examples/planted-orders/`: an Oracle application with packages, its PostgreSQL port under three naming
  conventions, an answer key, a mapping file and one command that runs and scores it.

### Changed: what a run with the options of 0.1.0 now reports differently

- **More objects on an Oracle source**: the functions of packages are compared, and the package routines that are
  not are listed in Left out (before, packages were not read).
- **Default deny for code outside the application** (Oracle source, standalone functions too): a function that
  reaches an Oracle-supplied routine not on the list known to change no data (`src/sqlverify/builtins.py`), code of a
  schema that is not read, a database link, a wrapped unit or a body that cannot be read is left out with the routine
  named, where 0.1.0 compared it. On a PostgreSQL target, routines whose effect outlives a rollback (`dblink`,
  `lo_import`, `lo_export`, session-level advisory locks, ...) leave a function out too.
- **More calls per function**, so a function `NO DIFFERENCE IN n CALLS` in 0.1.0 can now be `DIFFERENT`: values built
  around the literals of its text (at most 60 more calls), days of the data each as it stands and at midnight, the
  smallest and largest value of a narrower target integer type, three small XML documents for a parameter that is
  parsed as XML, TRUE, FALSE and NULL for BOOLEAN.
- **Calls not made** (outcome `not_fit`, listed, not a difference): an argument that does not fit its parameter on
  either side (a fraction or an out-of-range number for an integer type, a value PostgreSQL's `CAST` refuses), a date
  the two engines do not read as the same instant (a day of the gap of October 1582, a time of day for a PostgreSQL
  `date`). A function `ERROR ON ONE SIDE` or `DIFFERENT` in 0.1.0 only on such calls now shows no difference on them;
  the narrowing by the port is reported once per parameter.
- **Results too long for SQL**: a call in which Oracle fails at the function's `RETURN` with ORA-06502 because the
  result is longer than SQL returns, while the target returns it, is set aside (`too_long`); a function with no other
  call is `CANNOT TELL`, where 0.1.0 said `ERROR ON ONE SIDE`.
- **Stable one-sided differences**: a function whose values change between two reads, but whose calls show an error
  or NULL on the same one side in both reads, is `ERROR ON ONE SIDE` or `DIFFERENT` on those calls, where 0.1.0 said
  `UNDEFINED ON THIS DATA`.
- **The clock**: a view or function whose text reaches a clock or a random value (by the names in the README) is read
  again, or called a second time, more than one second later, also when its two results agree; it is variable by
  nature and its reason says so. An object `SAME ON n`, `NO DIFFERENCE IN n CALLS` or `DIFFERENT` on one 0.1.0 run and
  `UNDEFINED ON THIS DATA` on the next now gets the same verdict on every run; on the test estates one function
  returning `SYSDATE` moved from `DIFFERENT` to `UNDEFINED ON THIS DATA`.
- **Reasons and evidence**: a view that differs only by rows on one side names no differing column and says "rows on
  one side only: N on the source, M on the target" (0.1.0 listed every column); an evidence row lists only the
  columns whose two values differ; the rows left over are sorted before they are matched and shown, so other rows can
  be shown than in 0.1.0; the reason of a `DIFFERENT` function counts its differing calls by where their arguments
  come from (0.1.0 counted the days of the data and the literals of the text as "values the verifier chose"); a
  function where, in the calls made, only calls that pass an empty string differ is flagged
  (`differs_only_with_empty_string`); the cause "dates before 1582-10-15" is named only when every differing call
  passes a date before 1582-10-05 and both sides returned a value. On the ADempiere example the 225 verdicts are those
  of 0.1.0, and three functions lose one cause label each.
- **BOOLEAN on Oracle**: where the source's SQL passes BOOLEAN (Oracle 23ai and later, tried on connecting), functions
  that take or return it are compared; on earlier versions they are left out with the version named, where 0.1.0
  called them and reported the failure on the source.
- `report.md` opens with the sign-off summary, and the run's settings record the session time zone. The exit code
  and the summary line are those of 0.1.0 when none of the new options is given.

### Fixed

Faults found by the independent checks of this version (`docs/HOW_IT_WAS_CHECKED.md`), each with a test:

- A function that called `DBMS_XMLSTORE.INSERTXML` was judged to change no data and was called (nothing was written
  only because no argument named a real table). Fixed by the default deny above.
- The verifier's own `CAST` of a fraction into an integer parameter failed on PostgreSQL and was reported as `ERROR
  ON ONE SIDE`; such a call is now not made (`not_fit`).
- 1582-10-10, which Oracle reads as 1582-10-15, was passed and reported as a difference, with the Julian calendar
  named as its cause.
- A function whose source fails only because its result is longer than SQL returns was `ERROR ON ONE SIDE`.
- Package texts: keywords (`PACKAGE`, `BODY`, `AS`, `TABLE`) were read as routines called, so pure functions were
  left out as changing data; conditional compilation between declarations hid the routine after it; a `CASE`
  expression ending right before `LOOP` left a body unsplit; a specification was reported with a body's problem ("has
  no BEGIN").
- A narrowing note was written for `BINARY_INTEGER` or `PLS_INTEGER` ported as `integer`, which narrows nothing; a
  function with a collection of a schema-level SQL type was left out as "a PL/SQL-only type"; a note said Oracle
  rounds a fraction given to an integer parameter where it cuts it.
- `UNDEFINED ON THIS DATA` and `CANNOT TELL` hid differences that the calls themselves showed (an error or NULL on
  the same one side in every read; a function given no well-formed XML).
- The sign-off workflow, before release: a same-verdict change of evidence was UNCHANGED; a value of the current 30
  seconds made an object CHANGED on every run; every function of a package that used `DBMS_RANDOM` once, and of every
  package calling it, was marked variable by nature; with `--exit-on-new` and exit code 0 the report said nothing
  differed; rows agreeing under several rules were shown as differing; a recheck left objects out of Since the last
  run; `--plan-only` labelled routines as not selected.

## 0.1.0 (2026-12-05)

The first release.

- Pairs the views and scalar functions that exist under the same name in a source and a target database (Oracle,
  SQL Server, PostgreSQL, and Db2 as a source), runs each on both over the same rows, and gives each one verdict.
- Checks every table present on both sides by row count and checksum before comparing, and leaves out the objects
  that read a table whose rows differ; with `--copy-rows` it first copies the rows into a PostgreSQL target.
- Compares the whole output of every view, row by row, as multisets, with the comparison rules stated in the README.
- Calls every eligible function with arguments from the data, the constants its source compares with, NULL and
  values chosen by type, each call rolled back, and lists every call made with both results.
- Detects results that change between two reads or calls (the clock, a random value) and sets the changing view
  columns aside.
- Writes `report.md` and `report.json` with the evidence for every object that differs and, where its cause table
  knows one, a likely cause; the exit code is 0, 1 or 2 for use in a build pipeline.
- Offers an optional model mode, off by default, in which a proposer (the file exchange or the Anthropic API) reads a
  function's source on both engines and proposes further calls, which the engines then decide.

Changes made while the release was prepared, before it was published:

- `--copy-rows`: when a target table that is not copied (its columns differ, or it exists on the target only)
  references a copied table by a foreign key, PostgreSQL refuses the one `TRUNCATE` of the copied tables; they are now
  emptied with `DELETE` instead, and the run goes on. Found by the ADempiere example, where `t_trialbalance` (left out:
  a column only on PostgreSQL) references `ad_pinstance`. A live PostgreSQL test covers it.
- `examples/adempiere/`: one command that downloads ADempiere at a pinned commit, loads it on Oracle Database Free and
  PostgreSQL in local containers, runs sqlverify and compares the verdicts with `expected.json`.
- `docs/FINDINGS.md`, `docs/CAUSES.md` (generated by `scripts/gen_causes_doc.py` from the cause table),
  `docs/sample-report/` (the report of a Quickstart run), `CONTRIBUTING.md`, and a test workflow in
  `.github/workflows/tests.yml` (Python 3.12 and 3.13, with a PostgreSQL service for the live tests).
- Packaging: project URLs; the source archive holds the examples, the scripts and `CONTRIBUTING.md` besides the tests,
  their fixtures, the docs and this file.
