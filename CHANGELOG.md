# Changelog

## 0.3.0 (2026-12-10): procedures, data-changing functions and triggers by their effects

Procedures, functions that change data and triggers are compared by what they do, behind one door: both
`--compare-effects` and `--source-is-a-copy`. Without them nothing that changes data is called, on either side, and a
run reports what 0.2.0 reported, except for the changes listed under Changed. The version stays 0.2.0 until a release.

### Added

- **The door.** `--compare-effects` asks for the comparison by effects; `--source-is-a-copy` states that the source is
  a copy that may be written to. Both are needed: one without the other (or `--effects-max-rows`, or `--objects
  procedures`, without both) stops the run with exit code 2 before anything connects. With them `--objects` takes
  `procedures` and `triggers` too, and both are in its default. The README's statement that the tool never writes to
  the source is rewritten at its top.
- **Procedures and functions that change data**, standalone and in Oracle packages, are called on both sides, each
  call in its own transaction that is rolled back, twice on each side (the second pass more than a second after the
  first). Compared: the OUT and IN OUT values, the result, the rows of cursors, the error when one side fails, and the
  rows inserted, updated and deleted in every table the routine, the units it reaches, the triggers of the tables it
  writes and foreign keys with an action can write (each such table read whole before and after the call, compared by
  primary key, else as a multiset). The evidence names the call, the table, the row, the column and both values. At
  most 40 calls a routine from the data and the tool's fixed values (`effects.MAX_EFFECT_CALLS`), and the calls of the
  derived sources on top (below).
- **Triggers**, compared by table and event (insert, update, delete), one entry per table and event named
  `table:event`, kind `trigger`, never by trigger name: the same statements run on both sides on a sample of 3 rows of
  the table (an update that changes nothing, updates of single columns, an `INSERT ... VALUES` copying each sampled row
  under a key not in use, a delete of each sampled row), and further updates and inserts in which the columns the row
  triggers read or set take the tool's fixed kinds of value, the literals the triggers compare them with, values of
  other rows and, for up to 3 character columns, their declared sizes; at most 80 statements a table and event. Each
  statement runs in a rolled-back, guarded transaction, twice on each side. Compared: the rows changed in the table
  and in every table its triggers (and what they reach) write, and the errors, by class (a constraint kind, an error
  the code raised and its message). The triggers of each side are listed and paired by timing, level and `UPDATE OF`
  columns. `INSTEAD OF` triggers on views, DDL and system triggers and triggers on `TRUNCATE` are listed as left out;
  compound triggers and statement-level triggers with transition tables are compared.
- **Never called, whatever the options**, and listed with the text that holds the reason: a routine, or a trigger's
  event, that reaches COMMIT, ROLLBACK, an autonomous transaction, DDL, `ALTER SESSION`, dynamic SQL, or code acting
  outside the database (the default deny of Oracle-supplied code; on PostgreSQL dblink, the server's files, session
  advisory locks, `COPY` to or from a file or a program). The writing routines of `DBMS_LOB` are allowed for this
  comparison only. A routine that writes a name the catalog cannot place, a table of more than `--effects-max-rows`
  rows (default 100000) or a table whose rows differ between the two sides is left out with the reason.
- **The guard.** Oracle sessions refuse COMMIT inside PL/SQL (`ALTER SESSION DISABLE COMMIT IN PROCEDURE`); after
  every call and statement the transaction id (`DBMS_TRANSACTION.LOCAL_TRANSACTION_ID`, `pg_current_xact_id`) must be
  the one opened, or the run stops at once with exit code 2, naming the routine and the side. A rollback does not move
  a sequence back: every sequence that moved is listed with the routines and entries that moved it.
- **Values that differ by nature**: what changes between two runs of the same call on one side, and the columns a
  text, a default or an identity feeds from a clock, a random value or a sequence (for triggers also the session's
  login), are set aside and named (`by_nature`); for triggers they are compared as set or changed, so a stamp or an
  audit row on one side only is still a difference.
- **Functions that change no data but that SQL cannot call** (an OUT or IN OUT parameter, a `REF CURSOR`, a BOOLEAN
  where the server's SQL has none) are called from a PL/SQL block and compared by their outputs, and **table
  functions** (Oracle pipelined or returning a SQL collection, PostgreSQL set-returning) by their rows; both without
  the two options. A result longer than SQL returns (4000 bytes) is read again through PL/SQL and compared; only a
  result of more than 32767 bytes is still set aside.
- **Pairing of routines**: a procedure may pair with a function (OUT parameters, or one OUT parameter as the result),
  a `REF CURSOR` with the rows of a set-returning function, two or more OUT parameters with the columns of the one row
  it returns; parameters are mapped by name, else by position; a target that fits two ways is never paired on a guess
  (`pairing_note`). `--plan-only` lists the standalone procedures paired, each with whether the two options would
  compare it, and procedures on one side only are listed in Unmatched objects.
- **New verdicts**: `DIFFERENT EFFECTS`, `NO ERROR ON ONE SIDE IN n CALLS` (a routine whose calls showed nothing but
  whether they raised an error: only errors were compared; its reason names the package variables it sets, which are
  not compared), `NO DIFFERENCE IN n STATEMENTS` (a table and event: no difference was found in the statements run)
  and `ONE SIDE ONLY` (a table and event whose triggers exist on one side only: a difference of its own, exit code 1,
  whatever the statements showed). A routine compared by its effects, outputs or rows in whose calls no difference was
  found is `NO DIFFERENCE IN n CALLS`, as a function is; its entry says how it was compared (`compared_by`, and a line
  under its heading in `report.md`). Neither verdict says that the routine or the triggers are the same.
- **More values for every function and routine**, within the calls each already gets: text at the lengths the source
  declares and at the sizes of the character columns a routine writes (N and N + 1 one-byte characters,
  floor(N/2) + 1 two-byte characters where Oracle counts the size in bytes, at most 6 sizes) and at the boundaries of
  the call paths (4000, 4001, 32767 and 32768 one-byte characters, 16384 two-byte characters), origin `text at a
  declared or boundary length`; numbers inside the ranges the texts compare a parameter with and at one decimal more
  than each declared scale, origin `a number inside a compared range or at a declared scale`; a parameter that no
  column name matches takes the values of a column its own text compares it with. A long text is written as a literal
  in pieces and shown in the reports as `'a' x 32767`, never in full.
- **The limits of one routine**: after 3 of its calls (or of a table and event's statements) reached `--call-timeout`,
  counted over both sides, no further call is made to it (`not_made_time_limit`, counted in the record, the reason,
  `summary.routines_stopped_time_limit` and `summary.calls_not_made_time_limit`); of one call of a routine that
  returns rows at most 100000 rows are held, fetched in batches of 2000 and held to `--call-timeout` by the wall clock
  (both sides more: `too_many_rows`, not compared; one side: a difference in the number of rows); a call after which
  the server closed the connection is made once more in a new session, and closed twice it is an error on that side.
- **Package state**: `package_state_written` names the package variables a routine sets, per side (not compared);
  `package_state_read` names those it reads that only another routine sets, and its notes and reason say it was
  called in a fresh session state (`summary.reads_state_set_elsewhere`). `CANNOT TELL` because every call failed on
  both sides names the commonest error of each side and, when every call fails with the same error, that the routine
  may need a set-up call first.
- **Numbers at the edges of the engines' number types**, a source of values of its own for numeric parameters
  (origin `a number at the edges of the engines' number types`): the largest number Oracle's `NUMBER` holds (38
  nines times 10^88), 1e-130, 1e40, 1e125, 1e39, 1e38 and 1e-40, then 1e126 and 1e-131, each positive and negative,
  for functions and routines compared by their effects, taking their turn inside the calls each already gets; for a
  trigger's table, at most 2 statements a table and event writing such a number into a numeric column. A number that
  a side's type cannot hold is no value of the routine's domain: the call is not made, on every call path (`not_fit`,
  "more than the source's number type holds (NUMBER holds magnitudes below 1E126)" or "less than the source's number
  type holds (NUMBER holds no magnitude below 1E-130 but zero)"), so 1E126 and 1E-131 never reach an Oracle `NUMBER`;
  nor does any value an integer type, a `real` or a `BINARY_DOUBLE` cannot take. Oracle is given such a number in
  exponent form (`1E125`, `1E-130`), as it reads one: written in 131 decimals, 1E-131 is misread by Oracle's parser as
  -9E-129. A routine that computes past what one engine's type holds with these numbers (an overflow in Oracle's SQL,
  an infinity in its PL/SQL arithmetic, a zero below 1E-130) differs, in almost any routine that multiplies or divides
  a number; so that this does not hide the rest:
  - the flag `differs_only_at_number_edges` on an object where, in the calls made (or statements run), every call
    not in agreement passes such a number; counted in `summary.differ_only_at_number_edges`, in the summary line, the
    report's Result, the sign-off summary and on the line of each object that differs, and said in the reason;
  - the named cause `oracle-number-range-edges` (Oracle overflows, ORA-01426 or PLS-00569, keeps an infinity, or
    reads zero, where PostgreSQL keeps the value), named only when a call's evidence shows it;
  - the tolerance rule `number_edges_set_aside` in the acceptance file's `[rules]`, off by default: such calls and
    statements not in agreement are set aside, neither a difference nor an agreement, and the verdict rests on the
    others.
- **Calls of their own for each derived source.** The calls from the data and the tool's fixed values keep their
  budget (40 a routine compared by its effects, 40 to 240 a function); each derived source (values built around the
  texts' literals, days of the data, text at declared or boundary lengths, numbers inside ranges, at a scale or with
  long decimals, numbers at the edges of the number types) makes calls of its own on top, at most 12 a routine
  compared by its effects (`functions.MAX_PER_SOURCE`) and at most 60 a function (`functions.MAX_PER_SOURCE_FUNCTION`,
  the bound the sources shared before), never taken from another source; a value that does not fit counts against
  nothing. At most 100 calls a routine compared by its effects (`effects.MAX_ROUTINE_CALLS`), 540 a function. The
  lengths come in the order that matters: the sizes of the columns written first, then the routine's own
  declarations, each size's multi-byte value next to its one-byte values, the general boundaries last. A trigger's
  table and event keeps its 80 statements for the columns the triggers read; the declared sizes (at most 12) and the
  numbers at the edges (2) have statements of their own on top.
- **The summary line and the report's Result** say, after "N differ (M with a named cause", how many of those differ
  only at number edges and only with an empty string, when not zero: `37 differ (20 with a named cause; 3 only at
  number edges; 1 only with an empty string)`. The fields of `summary` in `report.json` are unchanged.
- **Long decimals**: numbers of 20 and 30 decimals (within 38 significant digits) inside each range the texts compare
  a parameter with or, without one, next to a value from the data; the origin is now `a number inside a compared
  range, at a declared scale or with long decimals`. The cause `oracle-number-division-digits` is named for a routine
  compared by its effects too, when a call with such a number gives two numbers that agree to 12 significant digits
  and differ beyond, the target keeping fewer, and the texts divide.
- **Trigger statements over several rows**, for a table and event with an UPDATE trigger: one UPDATE that sets a
  non-key column in the 3 sampled rows at once (`update several rows at once`), and, when the table has a primary or
  unique key with a numeric column and two rows that share the rest of the key, one UPDATE that shifts that column by
  one over the two largest of them (`update a key column over several rows`): PostgreSQL checks a key that is not
  deferrable row by row and can fail with a duplicate key where Oracle checks at the end of the statement. Named cause
  `pg-unique-key-checked-row-by-row`. The catalogs read unique keys.
- **Five named causes** applied to routines compared by their effects, outputs or rows and to trigger entries, each
  named only when the entry's evidence shows it: `oracle-byte-length-multibyte-text` (a text of multi-byte characters
  refused by a size Oracle counts in bytes, ORA-12899 or ORA-06502, and taken by the port's size in characters),
  `port-numeric-scale-rounds-one-side` (a call at one decimal more than a scale that the two sides declare
  differently), `oracle-number-range-edges`, `oracle-number-division-digits` and `pg-unique-key-checked-row-by-row`
  (above).
- **The report**: the sections Procedures and functions compared by their effects, outputs or rows (every call),
  Triggers (every table and event, its triggers, every statement) and Sequences that moved; columns for procedures and
  triggers in the table of verdicts; a line under Result for each new count. `report.json` records `compared_by`,
  `params` and `target_params` with their modes, `outputs_compared`, `tables_written`, `by_nature`, `pairing_note`,
  `sequences_moved`, `package_state_written`, `package_state_read`, `narrowed`, `differs_only_with_empty_string`,
  `differs_only_at_number_edges`, `calls_too_many_rows` and `calls_not_made_time_limit` per record (and
  `set_aside_under` per call), and `effects` and the new counts of `summary` for
  the run. The acceptance file takes `kind = "procedure"` and `kind = "trigger"`; Since the last run, `--recheck`,
  `--exit-on-new`, the fingerprints and the sign-off summary cover the new records.
- New modules `effects.py`, `capture.py`, `writes.py`, `triggers.py`, `timeouts.py`, `lengths.py`, `scales.py`. The
  catalogs read standalone procedures, every parameter with its mode, triggers (with `UPDATE OF` columns, `WHEN`
  conditions and transition tables), primary and foreign keys, defaults, identity columns and sequences.
- Tests: the live tests take an optional prefix for the PostgreSQL databases they create
  (`SQLVERIFY_TEST_PG_DB_PREFIX`).

### Changed: what a run with the options of 0.2.0 reports differently

- **Two verdicts renamed before the release.** While this version was built, a routine compared by its effects with
  no difference in its calls was `SAME EFFECTS IN n CALLS`, and a table and event `SAME EFFECTS IN n STATEMENTS`.
  They are now `NO DIFFERENCE IN n CALLS` (the function verdict's words) and `NO DIFFERENCE IN n STATEMENTS`. The
  reason: three independent checks broke entries reported with them (6 of 10, then 8 of 21, then 10 of 16), each time
  with classes of values the tool had not tried. The tool knows only that no difference was found in what it tried;
  "same effects" claimed more. `NO ERROR ON ONE SIDE IN n CALLS` is unchanged.
- **More objects without the door**: a function that SQL cannot call (an OUT parameter, a cursor) and a table function
  were left out in 0.2.0 and are now compared, by their outputs or rows.
- **More values per call**: the values at declared lengths, sizes and scales, the long decimals and the numbers at the
  edges of the number types above also go to functions compared by value, as derived calls (at most 60 a source), so
  a function `NO DIFFERENCE IN n CALLS` in 0.2.0 can now differ: six two-byte characters passed to a function that
  keeps them in a `VARCHAR2(10)` package variable fail on Oracle only; a function that doubles a `NUMBER` parameter
  given the largest number `NUMBER` holds returns an infinity on Oracle where PostgreSQL returns the double (flagged
  `differs_only_at_number_edges` when that is all that differs).
- **Numbers whose power of ten is beyond 38 either way** are written on Oracle in exponent form (`1E-50`), never in
  digits.
- **The order of calls**: the calls of a routine are made in turns over the sources of their values (and the
  statements of a table and event in turns over their kinds), so that the first calls, before any stop, are spread
  over the sources; they are listed in the order they were built, as before.
- **A lost connection** is no longer a limit that is not counted: the call is made again in a new session, and a
  failure twice on one side is an error on that side (`ERROR ON ONE SIDE` where the other side completed).
- **"N of M calls differ"** counts in M the calls made only; a call not made because an argument does not fit its
  parameter was counted in 0.2.0. The reason now says how many more were not made, for every verdict.
- The reason a package procedure is left out without the two options names them. On PostgreSQL a text literal is
  cast to its type without the length (an explicit `varchar(10)` cut a longer text silently). A PostgreSQL time limit
  names the limit that applied (`--call-timeout` inside a call). `--statement-timeout` now also holds a view read on
  Oracle (each round trip and, by the wall clock, all its fetches). `--call-timeout`'s help says that it applies to
  procedures and trigger statements too, and the help names the README's sections as they are.
- `examples/planted-orders/expected.json` and its README hold the verdicts of this version: `PKG_ORD.ORDER_TOTALS`
  (an OUT parameter) is compared and agrees, `PKG_ADMIN.SET_CURRENCY` differs for multi-byte text (a difference the
  key does not record), and `PKG_FMT.CODE_LEN` gains a named cause; the numbers at the edges of the number types
  change no verdict there (every function whose calls with them disagree differs in other calls too). The README's
  figure of 62 seconds for the script, measured with 0.2.0, is removed: the
  script with its containers was not run again. `examples/adempiere/expected.json` was not run again with this
  version.

### Fixed

Faults found in this version before its release, each with a test (`docs/HOW_IT_WAS_CHECKED.md`):

- Found by running the build on the libraries estate, before any independent check: a function that waits out the
  30-second call limit whenever one argument is large held up the run (a run of about 100 seconds did not finish in
  10 minutes), now stopped after 3 time limits; a pipelined function asked for 2,147,483,647 rows was read without end
  (10 GB of memory in 45 seconds), now bounded at 100000 rows; a procedure called with 32,767 characters makes the
  Oracle server close the connection (ORA-00600), which was listed as a limit and not counted, and is now an error on
  that side.
- Found by the first independent check: a routine whose calls showed nothing but whether they raised an error was
  `SAME EFFECTS` (on the libraries estate every compared procedure writes only package variables, and 6 of 10 such
  procedures differed under the checker's own calls); it is now `NO ERROR ON ONE SIDE IN n CALLS`. Long and
  multi-byte text was never tried, so failures past 32,767 characters and of two-byte text in a size counted in bytes
  were missed.
- Found by the second independent check: a procedure whose port keeps a rate in a `numeric(5,2)` was `SAME EFFECTS`,
  although a rate with three decimals differs; text at the sizes of the columns a routine writes, bytes against
  characters, was not tried; a routine that reads a variable only another routine sets was not said to be so.
- Found on a planted estate: a procedure with a `REF CURSOR` OUT parameter ported as a set-returning function was
  reported as having no counterpart; `--plan-only` did not list standalone procedures, nor Unmatched objects the
  procedures on one side only; on Oracle a sequence was listed as moved when only its high-water mark `LAST_NUMBER`
  moved (now when the session's own `CURRVAL` changed; `LAST_NUMBER` decides only for a session that was lost); a
  table and event whose triggers exist on one side only could read `SAME EFFECTS`; a trimming trigger ported as a
  left trim, and an upper-casing trigger that lost its default for NULL, were missed until the trigger columns were
  fed values.
- Found by the third independent check (on the test application, 10 of 16 entries reported with no difference
  differed under the checker's own calls): numbers at the edges of the engines' number types written in a few
  characters (6 entries), a percent with 19 to 30 decimals divided where PostgreSQL keeps fewer digits (1), an UPDATE
  that renumbers several rows of a key (1 trigger entry) were never tried; each class is now tried (Added), the numbers
  at the edges where both sides' types hold them (1E126 and 1E-131, which Oracle's `NUMBER` cannot hold, are listed as
  not made: no value of the routine's domain). The other
  two classes it used, a one-second difference inside a column set aside as varying by nature (1) and an empty string
  in a trigger statement (2 trigger entries), are stated known limits and are not changed.
- Found by comparing builds on a hand-ported estate: every source of values added to a routine's 40 calls took calls
  from the others, and values that do not fit used up turns, so two procedures lost the multi-byte text at a column's
  size that had found a difference (ERROR ON ONE SIDE became NO DIFFERENCE IN 40 CALLS); the derived sources now have
  calls of their own (Added).
- The cause `port-numeric-scale-rounds-one-side` read only the three differing calls an entry's evidence shows, so a
  call at one decimal more than a declared scale that was the fourth to differ named no cause; it reads every call.
- `tests/test_packages_live.py` left its Oracle objects in the test user at the end; it now removes them, as
  `CONTRIBUTING.md` says every live test does.
- With `--objects procedures` alone, the package schemas of a PostgreSQL target were not read, so package procedures
  found no counterpart.
- The `calls_made` of a routine compared by its effects, outputs or rows counted every run twice; it is now the
  statements sent (one per side and pass), as for functions and triggers.
- A run of a routine compared by its effects (or of a trigger statement) that reached the time limit on its second
  run only was read as not repeatable; a limit is not a result.
- Wording: "1 call", "1 call fails", "1 more fails", "1 more reached the time limit and is not counted", "1 call not
  repeatable" in the singular; a SyntaxWarning of the PostgreSQL adapter removed; the README and the engines' comments
  no longer say that a call reaching the time limit ends an Oracle session (python-oracledb's thin mode interrupts the
  call and keeps the session).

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
