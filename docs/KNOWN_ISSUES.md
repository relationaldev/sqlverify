# Known issues in 0.4.0

Found on 2026-12-14 by code review after the release. Every item below was then reproduced with the code of
0.4.0 on live servers (Oracle AI Database 26ai Free, PostgreSQL 16 and 18); items added later carry their date.
Earlier releases were not checked; assume they are affected. A fix release is in work.

## It can change a database it was told only to read

With default options:

- **Views of an Oracle source are read without checking what they call.** If a view calls a function that
  commits on its own (`PRAGMA AUTONOMOUS_TRANSACTION`), takes the next value of a sequence, or reaches outside
  the database, that happens on the source each time the view is read. The report does not say so.
- **The check that keeps routines that write from being called can misread their text.** After Oracle's
  alternative quoting (`q'[...]'`), a PostgreSQL escape string (`E'...'`), a quoted name that holds a quote, or
  `/*` inside a string, the rest of the routine is not seen. A routine that writes or commits further down can
  then be called on the source.
- **One Oracle call path has no commit barrier:** a function whose text result is longer than 4000 bytes is
  called a second time from a PL/SQL block without it.
- **Locks are not treated as writes.** A routine that runs `LOCK TABLE` is called and holds its lock for up to
  the call timeout, call after call. So is `SELECT ... FOR UPDATE` on the path of the item above.
- **Views of a PostgreSQL target:** when a view differs it is read again outside a rolled-back transaction. A
  view that calls a function that writes then leaves rows on the target. A sequence moves on any read.
- **On a PostgreSQL server with `standard_conforming_strings` off**, a text value read from a table can end the
  statement the tool builds and be run as a statement of its own, on the target and on the source.

- **A PostgreSQL function that reaches compiled code is called** (added 2026-12-22; reproduced from Oracle AI
  Database 26ai Free to PostgreSQL 17.12). This is how the functions of most extensions are written, such as those that
  send a request to another service or write a file outside the database. The tool cannot read what such code does, calls
  the function all the same, many times, and can report NO DIFFERENCE. A rollback does not undo what happened
  outside the database, and a copy of the database does not prevent it. With `--compare-effects` and
  `--source-is-a-copy` the same holds for procedures. Until the fix release: before a run, look for functions
  that use such an extension, and leave them out with `--exclude`, or remove the extension's access to the outside from the
  server you run against.

- **`--copy-rows` can empty a table you did not name** (added 2026-12-22; reproduced on PostgreSQL 18). When another
  table inherits from a table that is copied (`INHERITS`), its rows are deleted from the target too, also when it
  is in a schema the URL does not name, and nothing puts them back. The report does not say so. A partition's trigger
  that is set to `ENABLE ALWAYS` also fires during the copy. Do not use `--copy-rows` on a target that has such
  tables, or that holds rows you need.
- **`--copy-rows` empties your tables when both URLs lead to the same database** (added 2026-12-25; reproduced on
  PostgreSQL 18). The target's tables are emptied before the source's rows are read. When `--source` and `--target`
  lead to one database (the same URL twice, a second port, another name for the same host), no row is left to copy:
  in the test, a table of 5 rows had 0 rows afterwards, and the report said "Clean for sign-off",
  exit code 0. Before you use `--copy-rows`, make sure that the two URLs lead to two different databases, and keep a
  backup of both.
- **Oracle's `OPEN cursor FOR variable` is not recognized as dynamic SQL** (added 2026-12-22; reproduced on Oracle AI
  Database 26ai Free). A function that runs a statement held in a variable this way is called, whatever the
  statement does. The barrier against commits does not always hold: in one test a function committed an update to
  an application table on every call, and the run ended with NO DIFFERENCE and exit code 0.
- **More ways to write PostgreSQL code are misread** (added 2026-12-22): a comment ended by a carriage return alone, an
  escape string continued on the next line, a name longer than 63 bytes, a name with a character such as a
  no-break space or the euro sign. The function or view is then run although it calls code that writes.
- **The tool's own catalog queries can run your code** (added 2026-12-22): a function in a PostgreSQL schema
  that the URL names is run when it has the name of a built-in the tool uses.

Until the fix release: run sqlverify only on servers that are copies, source and target both, never on production
or on a target that is already in use; and on copies that cannot reach anything outside (no database links or foreign
servers to live systems, no outgoing network). Do not rely on the
privileges of the account alone: a function with its owner's rights writes whatever the caller may do. Do not
run it against a server with `standard_conforming_strings` off.

## It can report agreement, or a clean sign-off, that is not there

- **Added 2026-12-23: a column whose two types cannot hold the same value counts as equal in changed rows, in rows
  written by triggers and in the rows of cursors.** For example a text column that became an enum, or an integer that
  became a boolean. A procedure that sets a status to `CLOSED` on the source and to `CANCELLED` on the target, or a
  trigger that logs `1` on one side and `false` on the other, is reported as `NO DIFFERENCE`, and the report does not
  say that the column was not compared. Reproduced between PostgreSQL servers; an Oracle source goes through the same
  comparison and was not run for this entry. A column that is text on both sides is compared: the same procedure is
  then reported as different. Until the fix release: for every procedure, trigger or function that returns a cursor,
  check by hand the columns whose type changed to an enum, a boolean or another kind of type.

- **Added 2026-12-23: with `--compare-effects`, a change written in an unusual form is not seen, and the report says that
  no call changed a row.** The tool reads from the text of a procedure which tables it writes, and misses
  `UPDATE t * SET`, `UPDATE ONLY (t) SET`, `UPDATE t "an alias" SET` (an alias with a space), `MERGE INTO ONLY t`,
  `UPDATE app . t SET` (spaces round the dot) and names written as `U&"..."`. A procedure that writes one value on the
  source and another on the target is then reported as `NO ERROR ON ONE SIDE IN n CALLS`. Reproduced with 0.4.0 between
  PostgreSQL servers. By reading the code, not run: Oracle's `UPDATE t PARTITION (p)`, `UPDATE (SELECT ...)` and
  `UPDATE TABLE(...)` are missed in the same way. Until the fix release: where a report says that no call of a
  procedure changed a row, and the procedure is meant to change some, check it by hand.

- **"Clean for sign-off" and exit code 0 ignore tables whose rows differ, and the objects left out.** A view or
  routine that was left out (its table's rows differ, it is invalid on one side, it exists on one side only)
  does not make a run unclean. Read the list of objects left out and the rows section before you sign off.
- **One call that is not repeatable hides a function's other differences.** If a single call returns another
  value on its second read (a clock, for instance), every differing value of that function is dropped and the
  verdict is UNDEFINED ON THIS DATA, exit code 0.
- **A time limit reached on one side only is not counted as a difference**, and the calls not made after the
  stop are not named in the verdict. Calls that fail on both sides count as agreeing calls, also when every
  call fails.
- **Parameters the tool has no values for are passed NULL in every call**, and the verdict still reads NO
  DIFFERENCE IN n CALLS: Oracle RAW, INTERVAL, XMLTYPE and object types; PostgreSQL bytea, time, inet, ranges
  and composite types. The same words are printed when every call returned NULL, or one constant.
- **Procedures compared by their effects:** the key of an updated or deleted row is not compared when it is an
  identity column. Updating another row with the same other values shows no difference.
- **Oracle TIMESTAMP WITH TIME ZONE is compared at the wrong instant.** A value that lost its offset in the
  migration can read SAME, and a correct one DIFFERENT.
- **An acceptance entry for named columns also accepts differences in other columns** of the same view. A
  mapping-file entry can be overwritten by a pair of the same name and vanish from the report. Two names that
  differ only by case are taken for one.
- **A PostgreSQL schema that holds only functions is not read by default.** Name your schemas in the URL.
- **A view whose number of columns differs between the sides, and that also has a value that changes between
  reads, ends UNDEFINED ON THIS DATA** with exit code 0, not SHAPE.
- **`--call-timeout 0` means no time limit**, without a message; the stop after three time limits then never
  comes.

## Secrets and files

- A password in the connection URL is accepted, although the README says it is never taken from there; and a
  mistyped URL is printed whole, password included. Give passwords through the environment variables only.
- The reports hold row values and call arguments (the README says so), and every file is written readable by
  all users of the machine. Set `umask 077` before a run, and keep the output folder private.
- The row fingerprints in `report.json` can be reversed by guessing for rows of few, guessable values.
- With the options that allow routines that write to be run on a copy: a password inside quoted dynamic SQL
  (`ALTER USER ... IDENTIFIED BY ...`) is quoted into the report.
