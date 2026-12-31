# Changelog

## 0.4.2 (2026-12-31): safety repairs

This release repairs cases in which 0.4.1 called code that acts outside the database, or that no rollback takes back,
and cases in which it called a run clean without ground. Each repair closes: what the tool cannot follow is left out
with the reason, so a run may leave out more than with 0.4.1. No option is new, and the exit codes mean what they
meant. The cases are described in `docs/KNOWN_ISSUES.md`.

**A run that was "Clean for sign-off" with 0.4.1 may now ask.** With `--compare-effects`, a table on which every test
statement was refused by both sides, often by the application's own check of who is logged in, was called clean
although its triggers were never compared. Now it is `CANNOT TELL`, and the run is not clean. One line at the top of
the report says how many such tables there are and which message was the commonest. The way out: give the account that
the tool logs in with its row in the application's own user table on both copies, or make a row that the check lets
through. Where neither is possible, accept each one in the acceptance file, which `--write-acceptance` prepares.

A run takes longer. A large PostgreSQL application (943 functions, triggers and views compared) took 5,595 seconds with
0.4.1 and 6,105 with 0.4.2 on the same computer, measured once each, the second time beside other work.

### Changed: the acceptance file

- `--write-acceptance` writes a `fingerprint` into every entry: 16 characters for the code that is accepted, on both
  sides, with its attributes (`STRICT`, `SECURITY DEFINER`, volatility, `SET`; the options of a view) and, for a table
  and event, all its triggers and their functions. When that code changes, the entry no longer fits and the object
  counts again. Before, an accepted difference stayed accepted whatever the code became.
- An entry without a fingerprint, as earlier versions wrote it, accepts as before. One line of the report and on the
  screen says how many there are; `--accept FILE --write-acceptance NEW` writes a file in which each has one.
- The new key `cannot_tell` accepts a table and event of which every statement was refused, and nothing else.
- A file written by 0.4.2 cannot be read by 0.4.1. The next version will reckon the fingerprint in another way: it
  will read such a file and ask once more for each entry.

### Fixed: PostgreSQL, code that was called without being read

- `TREAT(x AS name)` is read as a call of the function `name`.
- An own function named like a word of SQL is followed wherever that word stands before a bracket: `substring(x)` and
  `overlay(x)` call it. A routine that runs or reads what a text names (`pg_input_is_valid`, `crosstab`) is
  not called through an own operator either, nor written `(text).crosstab`.
- `IMMUTABLE` and `STABLE` are taken from an extension only for its compiled code. A function that was added to an
  extension, or put in place of one of its own, is judged by its text, as every function of an extension that is written in
  SQL or PL/pgSQL; the default of a parameter belongs to that text, also for a compiled function. The same holds for an
  operator of an extension where a `search_path` can lead to it or the text names its schema. A path counts wherever it is
  set: in another routine, a view, a rule, a default, a check, a policy or the condition of a trigger.
- A function of the application whose number an object of an extension has too, which can happen after `pg_upgrade`, is
  read and compared. It was neither, and what calls it ran.
- The question that picks values for the arguments of a call no longer runs a `concat_ws` of the application's own.
- An own function named like a harmless one of PostgreSQL's counts behind a dot too: `(x).upper` calls `public.upper`.
- A routine whose `search_path` names a schema that differs only by capitals from one that is read is left out.
- PostgreSQL 14 and older: the triggers of a partition that come from its partitioned table are read and compared, as on
  15 and later. A run on such a server has entries for partitions that it did not have before, and with
  `--compare-effects` it makes test statements on those partitions that 0.4.1 did not make.
- When PostgreSQL's own functions, operators, types or relations were changed, or run code of somebody else, the run
  ends before anything is read or called: exit code 2, with the names. A default set on a type of PostgreSQL's own
  (`ALTER DOMAIN information_schema.character_data SET DEFAULT ...`) counts, and so does a function added to
  `pg_catalog` that SQL calls without its name (`TRIM`, `AT TIME ZONE`, `LIKE ... ESCAPE`).
- With `--compare-effects`: a default that a view gives its column is followed when a routine writes through the view.
- An own cast from or to an array, a range or a multirange of a type is followed like one of the type.
- An own cast from the row type of a partition is followed when a routine writes to the parent table.
- With `--compare-effects`: a routine that updates or deletes through a view whose `INSTEAD OF` trigger is not for
  that event is left out. The same on Oracle.
- With `--compare-effects`: a routine whose `search_path` leads to a table of the same name in another schema is left
  out.
- With `--compare-effects`: a table with a rule that writes is not written. The ways through a foreign key to a
  partition or to a table that inherits, and through the trigger of a partition, are followed.
- An own function and an own operator class in a partition key are followed, for the table and for its partitions.
- Calls that were not seen: functions named `hash`, `list` or `range`, a function in `ON` behind a column named
  `index`, a function written as a field, an own overload of a built-in on the routine's own path, code in an index or
  in `CREATE STATISTICS` that runs while a query is planned, `TRUNCATE"t"`, a dollar quote with an emoji in its tag.
- What uses the name of a table or view that another one has but for upper and lower case is left out.
- `--copy-rows` stops before it changes anything when another table inherits from one that is to be copied.
- `--copy-rows` stops too for a trigger or a rule set to `ENABLE REPLICA`, and for an event trigger that a refresh
  fires. A materialized view whose code writes is not refreshed, and a table with statistics that run code of the
  application is not copied. Where the account may not set `session_replication_role`, the message says which right it
  needs.
- The tool's own questions to the catalogs, also those of a run without the two options, are read by the server under
  `pg_catalog` alone. An operator or function of the application that fits the catalogs' types better is no longer
  taken. Statements in the report show this as `OPERATOR(pg_catalog.=)`.
- Every name before a parenthesis is a call, whatever stands around it, unless PostgreSQL's grammar allows none there,
  and a function called as a field is found behind functions and fields too, and before another field: `(x).f.a`.
- A routine whose `search_path` holds `"$user"` where a schema is named like a role, or whose path is put together, is
  left out. So is every routine that puts the name of a setting together, also a harmless one that 0.4.1 called:
  `set_config('app.' || k, v, true)`. With the name in one plain text, `set_config('app.k', v, true)`, it is called.
- Tables written by code in a rule, a `CHECK`, a `WHEN` or a `DEFAULT`, and partitions in other schemas, are followed
  with their triggers. `ON DELETE SET NULL` and `ON CONFLICT DO UPDATE` are followed as updates, and the operators of
  a foreign key are read.
- What was added to `pg_catalog` after the server was made is read as code of the application. Where the tool's own
  questions could run it, the run ends with exit code 2 and its name: a function or an aggregate under a name that the
  tool calls itself (`count(text)`, `lower(name)`, `hashtextextended(text, integer)`), or an operator or a cast over the
  types of the catalogs' own columns, brought by no extension. To get on, rename or drop what was added, on both copies.
- The tool makes no text of a number, a time or a row by a cast in its own statements: a cast of `bigint` to `text` that
  somebody has added no longer runs in them.
- `DO '...'` behind a name `case`, and in an SQL function with a cursor, is found.
- With `standard_conforming_strings` off, a text value can no longer end a statement of the tool.

**Implicit casts to text by a script.** A database that holds the script of implicit casts to text for applications of
PostgreSQL 8.2 and older (functions `pg_catalog.text(integer)` and so on, each with a `CREATE CAST .. AS IMPLICIT`) is now
left out whole, with exit code 2: any comparison may run these functions, and no one has read them. Version 0.4.1 compared
it. On both copies replace each cast: `DROP CAST (integer AS text); CREATE CAST (integer AS text) WITH INOUT AS IMPLICIT;`.
The text is the same, and no function runs. Drop `pg_catalog.text(oid)` too, if the script made it.

### Fixed: Oracle, code that was called without being read

- With `--compare-effects`: a trigger that uses an operator of the application is left out, or, where the account
  cannot see what a name in its SQL is, left out with the grant that shows it (`READ ON SYS.DBA_OBJECTS`).
- With `--compare-effects`: a table is not written when a trigger or an index on a function hangs on a table that the
  server writes with it (a materialized view log, a view refreshed on statement, the tables of a vector index, a child
  partitioned by reference, the journal of a `RESERVABLE` column, the table of deleted rows of `ADD_AUTO_CDR`), when a
  crossedition trigger of another edition fires with it, or when the account cannot see whether one does.
- The tool's own statements name `SYS.` in front of Oracle's packages, so a package of the application with the same
  name no longer runs.
- A routine is left out when it takes a LOB from a table, changes or locks rows, and hands a LOB to a routine of
  Oracle's that may write into it: the change of a table's CLOB through `DBMS_LOB` or a JSON type (`j.TO_CLOB(c)`) was
  not seen, and a port that forgot it was reported as the same. Which of Oracle's routines may write is asked of
  `ALL_ARGUMENTS`. Routines that read LOBs, or build one and store it, are compared.
- A name with a dollar that begins like a word of SQL is a name: `OPEN c FOR select$x` is dynamic SQL, and `INSERT ALL
  INTO a (x$select) ... INTO t` writes `t` too.
- A text that holds an `oradb` address, by which an XPath or XQuery reads a table or a view, is left out, and so is
  whatever runs a stylesheet, or an XPath or XQuery that is not one plain text, in the body of a type too, also in `UPDATEXML`, `DELETEXML` and
  the other functions that change XML, and in a text quoted as `q'[...]'`.
- What the catalog does not show is a reason to leave out, with the grant that shows it: an unknown type of object, a
  name that was not read, a question that failed. Whose an operator is comes from its owner, not from its name.
- Analytic views, hierarchies and property graphs, storage tables of nested tables and path tables, types of
  `ASSOCIATE STATISTICS` and of indexes, packages named like Oracle's but for capitals or like their schema, and
  synonyms written with their schema or public ones are followed or left out. Where a public synonym to a package has the
  name of a schema that is read, Oracle takes the package in `SCHEMA.NAME`: the routines of that schema are left out.
- What names `ORA_IS_COLUMN_AUTHORIZED` is left out unless `DBA_OBJECTS` shows that no object has that name: in a query
  Oracle runs the application's function of that name, and `ALL_DEPENDENCIES` does not say so.
- A row policy (`DBMS_RLS`) on a table of the source, and the handler of an audit policy that the account can see, is
  named at the top of the report, and the run is not clean for sign-off. Its code still runs. Where the account cannot
  see the audit policies, one line says so and gives the query for a user who can.

### Fixed: a run called clean without ground

- With `--compare-effects`: a table and event whose statements all failed on both sides is `CANNOT TELL`, and the run
  is not clean for sign-off. A partition whose triggers are the server's copies of those that its parent table
  compares does not count against it when a statement that both sides took there changed rows in that partition; both
  entries say so.
- A parameter is called with every literal of the two texts that it can take, whatever the text does with it, after
  all other calls, until they have taken 2.5 seconds on one side. Before, at most 12 were tried, and only where the
  text compares the parameter itself. Those left are named, and the run is then not clean for sign-off. Two parameters
  that must hold two certain values at the same time are still found only while the lists are short.
- PostgreSQL: a routine or a view whose text may set `extra_float_digits` is left out: numbers would be printed with
  fewer digits, and a difference would not be seen. The setting in a routine's own header does no harm.

## 0.4.1 (2026-12-28): repairs

**This version breaks scripts: every command that compares needs two more options, `--source-is-a-copy` and
`--target-is-a-copy`.** Without them nothing is compared and the exit code is 2 (the next section).

A small release: faults through which 0.4.0 could write to a database it was told only to read, show a password, or
call a run clean without ground. Options must be written in full; `report.json` keeps its keys and gains
`settings.copies` (whether both were stated to be copies) and, in a run that read the catalogs only, `catalogs_only`.
More functions than before are left out, each with the reason. Update, and run it on copies only: the security notice
and the issues that stay open are in `docs/KNOWN_ISSUES.md`.

### Changed: nothing runs before both databases are stated to be copies

- **Without both `--source-is-a-copy` and `--target-is-a-copy` the tool reads the catalogs only**: no view, no function
  and no row of a table, on neither side. It says what it would compare (numbers by kind), what it would leave out and
  why, that nothing was compared, and the exact command to go on with. Not clean for sign-off, **exit code 2**.
- A copy is a server that may be changed or lost, cut off from mail, database links, jobs and other systems, never
  production. The tool cannot check it: the two options are your statement.
- `--target-is-a-copy` is new. `--source-is-a-copy` no longer needs `--compare-effects`. `--compare-effects` and
  `--copy-rows` need both. `--plan-only` is as it was and needs neither.
- The reason: the tool looks in the texts for code that writes, commits or acts outside the database, and leaves out
  what holds it. The repairs below make it find more. It can still miss such code, and what it misses runs.
- In a script, add `--source-is-a-copy --target-is-a-copy` to each command, once you have made sure that both are true.

### Changed: the result says how many objects it is not about

- When objects were left out, the sign-off summary, the last line on the screen and `exit_code_meaning` say so with the
  number: "Clean for sign-off for the 12 objects compared; 23 objects were left out and are not covered." `clean` and
  the exit code are decided as before. A script that reads the last line finds this in front of the counts.

### Fixed: code that writes was called

What follows is looked for now. That is not a promise that every such code is found.

- **Oracle: what the account cannot see is no longer taken for nothing.** A function that uses a helper, package body,
  type, view, table or synonym that the account may not see (`ALL_DEPENDENCIES` and the names in its text) is left
  out: `whether it changes data is unknown: ... whose text this account cannot see`. The README says which grant
  shows the texts.
- **Oracle: a body of which the catalog shows the account nothing is unknown, not empty.** The names in the bodies of
  packages and types and in triggers are looked up in `DBA_OBJECTS` when the account may read it; without that, and
  without `DEBUG ANY PROCEDURE` on the schema, their callers are left out, with both grants named. A package of Oracle's
  that the account may not execute is recognised. A unit that uses a body which did not compile is left out.
- With `--compare-effects`: on Oracle the function of an index of a table that is written is read; on both engines a
  routine is not called when a foreign key makes its `DELETE` or `UPDATE` change a table of a schema that is not read.
- Oracle: private synonyms, packages that call each other in a circle, the first use of a package (its initialisation
  part and the initial values of its variables), the methods of object types, virtual columns, and the views a
  function reads are followed. A view, or a table with a virtual column or a column of an object type, whose reading
  runs code that commits on its own, moves a sequence, runs dynamic SQL, acts outside the database or cannot be read
  is itself not read.
- Oracle: a static method of an object type called in a view or a package (`t_rate.today()`) is followed, and what a
  chain of functions and views reaches is not lost on the way when the chain is long.
- With `--compare-effects`: what the `INSTEAD OF` trigger of a view calls is read. On Oracle, what writes a table whose
  triggers the account cannot see (it reads the table by `SELECT ANY TABLE` or `READ ANY TABLE`) is left out until
  `GRANT READ ON SYS.DBA_TRIGGERS` shows them, and so is a routine that writes with `LOG ERRORS`.
- With `--compare-effects`: a routine that writes in a form in which no table's name is found is left out (`UPDATE (SELECT
  ...) SET`, `UPDATE t PARTITION (p) SET`, `INSERT INTO TABLE(...)`, `UPDATE ONLY (t) SET`, `UPDATE t * SET`, `MERGE INTO
  ONLY t`). Before, the triggers of that table ran without being read, and the change was not compared.
- Oracle: `OPEN cursor FOR` a text, SQL macros and `DBMS_SQL` through a synonym are dynamic SQL; code in C, Java or
  JavaScript, operators, requests through `HTTPURITYPE` and views read through `DBURITYPE` are not called.
- **Names are read as the engine reads them**: with the letters of any language (`prüf_log`), and in quotes with blanks
  and signs (`"Log It"`, `s."NEXTVAL"`), for calls, views, packages, synonyms, tables and sequences. Each engine has
  its own list of words: an Oracle routine named `NORMALIZE` or `LIMIT` is followed. On Oracle everything that
  `ALL_DEPENDENCIES` says a unit uses is followed too, however its text names it.
- **PostgreSQL target: what is not read leaves a function out**, as on a source: a routine of a schema that the URL does
  not name, a routine in another language than SQL and PL/pgSQL, a routine of an extension that is not declared to
  change nothing (`uuid_generate_v1`, `uuid_generate_v4`, `gen_salt`, `gen_random_bytes` and `normal_rand` are known to
  change nothing). Name a helper's schema in the URL (`?schema=app,util`) to have it read. A view of the target that
  reaches such code, a sequence or another database is not read.
- PostgreSQL: a routine named like a word of the grammar and called with its schema (`app.normalize(x)`) is a call.
- **The tool's own catalog queries name the server's own objects** (`pg_catalog.`, `sys.`), so that a function or a view
  of the application with the name of a built-in is not used in its place.
- PostgreSQL: a statement or a name before a `(` that this version cannot place leaves the function out, with the place
  named, instead of being passed over.
- PostgreSQL: `EXECUTE(...)` without a blank and `EXECUTE` of a variable of any name are dynamic SQL; `COPY` to or
  from a file or a program of the server in every form, `DO` with its text in single quotes, aggregates,
  quoted names of routines, functions written with `BEGIN ATOMIC` or `RETURN`, and functions that read a view that
  moves a sequence are seen.
- **PostgreSQL: code that runs without a call by its name is read**, on both sides: the check and the default of a
  domain, casts, operators, operator classes and range types of the application, parameters' defaults, row policies,
  and views of schemas that the URL does not name. When such code writes outside the call, moves a sequence or is not
  read, every function and view that may reach it is left out, with the place in the reason. With `--compare-effects` the
  same holds for the defaults, checks, indexes, rules, column types and trigger conditions of a table that is written, for the triggers of
  its partitions and children, and for a trigger function in another language than PL/pgSQL; `--copy-rows` does not
  copy into such a table and does not refresh such a materialized view.
- PostgreSQL: a routine called as a field (`(expression).f`) or behind two dots (`1..f(3)`), one found through a
  `search_path` that a text sets, and routines that run a query given to them as text (`query_to_xml`, `ts_stat`,
  `crosstab`) are seen. A function of the target that reads a foreign table is left out, as on a source.
- Comments and strings are read as the engine reads them: `--/*`, nested comments (PostgreSQL, SQL Server), a comment
  ended by a carriage return (PostgreSQL), `q'[...]'`, `E'...'`, a quote inside a quoted name.
- Every read of a view on a PostgreSQL target is rolled back.
- `--copy-rows` stops before it changes anything when a table to be copied has a trigger set to `ENABLE ALWAYS`.

### Fixed: passwords

- The password of a URL that is mistyped or stands in the wrong option is no longer shown or stored, nor is what stands
  behind an unknown option. A value that looks like it holds a password is refused with exit code 2 in every option but
  `--source` and `--target`. This does not hold everywhere: a bare password in the place of a file's name, a time zone or
  a part of a URL is still shown (`docs/KNOWN_ISSUES.md`, Secrets and files).
- Options must be written in full: `--source-password X` was taken for `--source-password-env X`, and `X` was printed.
- A URL with a second `@` before the host (`postgresql://user@password@host`) is refused. An `@` inside a user's name is
  written `%40`.

### Fixed: clean without ground

- **Exit code changed: a run that compared nothing ends with 2, not 0**, and is not clean for sign-off. Its reports
  are written. Only empty tables, or only objects that `CANNOT TELL`, are nothing compared. A `--recheck` with nothing
  left to recheck still ends with 0.
- **Exit code changed: two URLs that lead to one database and read the same schema are refused with 2**, whatever the
  addresses, before `--copy-rows` changes anything. Two different schemas of one database are compared as before.
- With `--compare-effects`: changes in a table named like a word of SQL (`statement`, `first`, `row`, `values`) are
  seen.

### Changed

- Each text is read once for all the routines that reach it: a run over a dictionary of some thousand objects takes a
  fraction of the time that 0.4.0 took.
- The package's description on the package index shows the security notice and the link to the known issues.

## 0.4.0 (2026-12-11): upgrades, PostgreSQL to PostgreSQL

A PostgreSQL source with a PostgreSQL target is an upgrade comparison: one major version against another, the same
code and rows on both (README: Upgrades: PostgreSQL to PostgreSQL). Checked on PostgreSQL 16.16, 17.12 and 18.7. For
Oracle, Db2 and SQL Server sources no option or default changes; what changes for them is listed under Added and
Fixed below (a list of procedures and triggers without the two options, unusual values as a further source of
calls, the statement time limit of a PostgreSQL target, the reading of statement words, the names of a PostgreSQL
target's own types).

How this version was checked, with its failures, is in `docs/HOW_IT_WAS_CHECKED.md`: the first build failed two of
the five planted marks (named causes, 4 of 48; accounting without the options, 55 of 70), met from the second build
on, the causes mark only after the classes of the failures were disclosed to the builder; on the real estate two
reported differences were false, a later build ran writes on the target without the options (rolled back; two
sequences moved), and a later one ran an Oracle trigger's statements that only the commit guard stopped. The build
released was measured by the lead and not checked independently.

### Added

- **Upgrade mode.** `--source postgresql://...` with a PostgreSQL target compares everything 0.3.0 compares: views,
  functions by value and by rows, and with `--compare-effects` and `--source-is-a-copy` procedures, data-changing
  functions and triggers by their effects. Functions pair by schema, name and argument types, overload by overload
  (`f(integer)`, `f(text)`); the mapping file applies; package naming does not. A trigger function is never called
  alone.
- **Both sides read only without the two options.** In an upgrade run without `--compare-effects` and
  `--source-is-a-copy`, every call, view read, catalog read and table read, on the source and on the target, runs in
  a transaction declared `READ ONLY` and rolled back, the two reads made when connecting too; both sessions have
  `default_transaction_read_only = on`; only the tool's own `SET` and `RESET` run outside a transaction. Nothing that
  may change data is called on either side: a function is called only when the reading of its name (every overload,
  every routine it reaches, to any depth) gives no reason on either side. A call or read a server refuses for that
  reason (SQLSTATE 25006) is not a difference: the object is left out, `writes data: the source refused a write in
  the call's read-only transaction (...)` (or `the target refused`), no further call of it is made on either side,
  and it is never retried without `READ ONLY`. With `--copy-rows` the target's tables are written first and its
  session is read only again right after. With the two options the target runs as between engines.
- **Default deny on a PostgreSQL source** (`src/sqlverify/pg_builtins.py`): a function or view whose text, or the
  text of an application routine it reaches, holds what a read-only transaction does not stop (a sequence, `NOTIFY`
  and `pg_notify`, session-level advisory locks, actions on other sessions, `dblink`, a foreign table, `COPY` to a
  file or program, files and large objects of the server, `pg_sleep` for more than 1 second, `set_config` with
  is_local not true, `SET` without `LOCAL`), or calls a routine of `pg_catalog` not on a list of 418 known to be
  harmless, or a routine of an extension or of a schema not read, is left out with the reason, never called. The
  same list applies with the two options, sequences apart.
- **The guard on a PostgreSQL source.** PostgreSQL refuses `COMMIT` and `ROLLBACK` inside a procedure called in the
  transaction the tool opened (SQLSTATE 2D000); on a PostgreSQL source such a refusal stops the run at once with exit
  code 2, naming the routine and the side, as the guard does on Oracle.
- **The report's head** names an upgrade comparison and both major versions (`report.md`; `upgrade` in
  `report.json`, with `source_major`, `target_major`, `source_version_num` and `target_version_num`).
- **Named causes of upgrades** (`docs/UPGRADE_CAUSES.md`, generated with `docs/CAUSES.md` by
  `scripts/gen_causes_doc.py` from `src/sqlverify/data/upgrade_causes.json`): 115 documented changes taken from the
  whole release notes of PostgreSQL 17.0 and 18.0 (46 of 17, 69 of 18), each reproduced on 16.16, 17.12 and 18.7 and
  named only across its version: changes of behaviour (a result, an error, a SQLSTATE, a default, a column of a
  system view) and things new in the newer version (a built-in routine or signature, a cast, a format pattern, a
  jsonpath method, a syntax, a server variable), which an upgrade report shows as an error on the source only. Each
  cause cites the release-note item as written there (`release_note` in `report.json`, a line under the cause in
  `report.md`); each rule was tested offline on its own shape and on a near shape it must not name, for every kind of
  entry, and each cause's example names that cause alone at every pair of 16, 17 and 18. Two causes that match the
  same piece of evidence (one failing call with one error, one pair of values) are neither named. The rules for the
  WAL file name (one file apart, the server's own current WAL position not read), the level of memory contexts (the
  column read), NOT NULL rows of `pg_constraint` (a count) and GROUPING SETS results (only where a NULL differs) are
  narrowed to their change. The changes tried and not listed are listed there too. A cause is named only when the
  evidence shows it: on the planted test application 12 of 50 checks carried none (README: Known limits).
- **Errors on both sides with different SQLSTATEs** (upgrade mode only): a call, view read or trigger statement that
  fails on both sides with different SQLSTATEs is a difference, with both errors as evidence (the messages are not
  compared); two errors with the same SQLSTATE still count as agreement, and an error of class 08, 53 or 57 (a lost
  connection, resources, a statement time limit) on either side never makes one.
- **Procedures and triggers listed without the two options** (every source engine): every standalone procedure, by
  the name a run with the options gives it, and, on Oracle and PostgreSQL, every table's triggers by table and event,
  appear in `left_out` with a reason that names `--compare-effects` and `--source-is-a-copy`. No verdict changes. When
  the triggers' catalog cannot be read, they are not listed and `could_not` says why.
- **Writes through an automatically updatable view** (PostgreSQL): a routine that writes through a view with no
  `INSTEAD OF` trigger and no rule, reading exactly one relation, is compared by its effects on that relation's
  table, no longer left out as `the tool cannot tell which rows it changes`.
- **Unusual values** (`src/sqlverify/unusual.py`, origin *an unusual value for what the text does with it*): negative
  intervals for an `interval` parameter (PostgreSQL source), documented format patterns for a text the routine passes
  as the format of `to_number`, `to_char`, `to_date` or `to_timestamp`, and texts with characters of Unicode 16.0 and
  15.1 for a text passed to `normalize`, `upper`, `lower`, a regular expression and the like (any engine). A source of
  its own, at most 12 calls a routine, after every other source; no other source's bound or order changes.
- **Arrays and enums as values** (PostgreSQL source): an array parameter takes arrays of one, two and three elements
  (keys of the data first for an array of integers; then values its element type gets; JSON documents for `json` and
  `jsonb`), at most 6 calls a routine; an enum parameter takes each label of its type and NULL, at most 12. Both
  sources come after every other and take no call from them. A routine whose every call failed on both sides with an
  error its own code raised (`RAISE EXCEPTION`) says `no call passed the routine's own validation`.
- **A function with a `VARIADIC` parameter** is compared, its array passed after `VARIADIC`.
- **Functions that change data and return rows** (upgrade mode, with the two options): a function that changes data
  and returns `SETOF ...` or `TABLE(...)` is compared by its effects and by its rows (at most 100,000 of a call), as
  one returning `void` or with OUT parameters is by its effects and OUT values. Without the options such a function,
  whatever it returns, is listed as `changes data: ...; compared by its effects only with --compare-effects and
  --source-is-a-copy, which were not given`; nothing is called.
- **Left out and said so** (upgrade mode): an aggregate (`CREATE AGGREGATE`) or a window function is listed as left
  out with its reason (`an aggregate (CREATE AGGREGATE): computed over rows, never called with values alone; this
  version does not compare aggregates`; `a window function: ...`), never compared; a routine that reads PostgreSQL's
  catalog is left out as `not comparable: reads PostgreSQL's own catalog, which two servers do not hold alike (...)`;
  the constructors `CREATE TYPE ... AS RANGE` makes (`floatrange(...)`, the multirange constructors) as `made by the
  server for the range type ...: not code of the application; not compared`; a trigger function that no trigger of
  the compared schemas uses as `a trigger function that no trigger of the compared schemas uses: never called alone
  and compared through no trigger, so it is not compared` (read from `pg_trigger`), and an event trigger's function
  says that event triggers are not compared.
- **The reason that governs.** A function returning `void` (or rows, or OUT values) that runs DDL, takes a
  session-level advisory lock or runs dynamic SQL gets that reason, the same with and without the options (`never
  called: ... DDL ...`, `not called on a PostgreSQL source (default deny): source: a session-level advisory lock ...`,
  `dynamic SQL: ...`), not `does not return a single value`. `hashtext` and `hashtextextended` are on the list of
  harmless routines: a routine that takes an advisory lock is named for the lock, and one that takes a
  transaction-level lock is called and its record says so.
- **A routine's own settings** (PostgreSQL `SET` clause, `proconfig`) are read with the catalog and read by the cause
  rules (a function's own `SET TimeZone`).
- **Tests.** `tests/test_upgrade_offline.py`; `tests/test_upgrade_live.py` (PostgreSQL 16 against 18, skipped unless
  `SQLVERIFY_TEST_PG_OLD` and `SQLVERIFY_TEST_PG_NEW` are set; CONTRIBUTING.md).

### Fixed

- `--statement-timeout` is applied to every PostgreSQL session, source or target, whatever the other engine: a
  PostgreSQL target of an Oracle, SQL Server or Db2 run kept the limit of 120 seconds it was opened with.
- A result column of a type of the database itself (an enum, a composite, a range, an array of these, a type of an
  extension such as `citext`) was named by its object identifier, which differs between two servers, so a view or
  function over such a type was `SHAPE` on equal values (`types that cannot hold the same value: rating (18540 /
  19824)`). The PostgreSQL engine now names such a type by its schema-qualified name (`upg.rating`), read from
  `pg_type` once per type, and compares it by that name; an enum also by its labels in order: two enums of one name
  whose labels differ are a difference said as such (`enum types whose labels differ: r (the enum type upg.rating has
  other labels: source 'low', 'mid', 'high'; target 'low', 'mid', 'high', 'top')`), for views, function results and
  the rows a routine returns or changes. A domain's column is reported by the server as its base type. The same
  naming applies to a PostgreSQL target of an Oracle, Db2 or SQL Server run, where such a type stays of no family
  shared with the source's types.
- A name qualified with `pg_catalog` (`OPERATOR(pg_catalog.||)`, `pg_catalog.upper`, `pg_catalog.text`) was read as
  reading the catalog, and the function left out as `not comparable: reads the engine's own catalog ...: source:
  pg_catalog`. Only a relation of the catalog (`pg_class`, ..., a view of `information_schema`, named with its view:
  `information_schema.columns`) or a function that reads one (`pg_get_viewdef`, ...) is such a reason now, on every
  PostgreSQL side.
- **Statement words read as calls.** The reading of which units a text calls took every word of a text that was the
  name of a unit as a call of it: in a schema with routines named `delete`, `create`, `send`, `read` or `archive`,
  `DELETE FROM t` and `CREATE TABLE ...` in another routine were calls of `delete(...)` and `"create"(...)`, and a
  name inside a `CREATE TRIGGER ... EXECUTE FUNCTION f()` string was a call of `f`. Now a call is read where the name
  stands in call position (`sources.Units`): on PostgreSQL followed by `(` and not a word of the grammar there (a
  reserved keyword or one that cannot name a function, written unquoted: `VALUES (`, `IN (`, `EXISTS (`,
  `COALESCE(`; a name the statement creates, drops or fills; a cast; an alias's columns), a routine of one composite
  parameter called as `x.f` counting too; on Oracle, SQL Server and Db2, where a routine may be called without
  parentheses, every word that names a unit as before, except a word of the grammar in its place (`DELETE FROM`,
  `CREATE TABLE`). On PostgreSQL two schemas read that hold routines of one name now keep them apart
  (`schema.name`), a qualified call reaching that schema's, an unqualified one those of its search path (Oracle
  packages and their PostgreSQL targets still merge them). The same reading serves functions, routines compared by
  their effects, triggers and the views of a PostgreSQL source. On the four estates of 0.3.0 no verdict changed.
- **Dollar-quoted strings** (PostgreSQL text only). The reading of a text did not know PostgreSQL's dollar quotes: a
  quote inside `$q$it's$q$` opened a literal that swallowed the rest of the text, so a write, an `EXECUTE` or a
  denied call after it went unseen. In PostgreSQL text a dollar-quoted string (any tag) is now a literal emptied like
  any other, whatever it holds; the body of a `CREATE FUNCTION` or a `DO` block written in one is read as code. Other
  engines have no dollar quotes: in Oracle text `$$name` is an inquiry directive, and every branch of conditional
  compilation is read as code, as in 0.3.0.
- **Rows held identically** counted a partitioned table's rows twice (the parent's read holds its partitions');
  a partition's or an inheriting table's rows are now counted once, in their parent's count (`pg_inherits`).
- **The tables a trigger entry writes** listed, for an `INSERT`, the tables only an `ON DELETE` or `ON UPDATE` action
  of a foreign key reaches. An entry now lists per event what that event can reach (README: Triggers, The tables an
  entry writes); what decides that an entry is never run is read as before.
- `README.md`: the installation and the options table said that `--version` prints `sqlverify 0.2.0`; they give the
  current version.

Faults found in this version before its release, each with a test (`docs/HOW_IT_WAS_CHECKED.md`):

- Found by the planted marks on the first build: 3 named causes only, two of which did not attach where they
  applied (now the 115 above); procedures and triggers not listed by name without the options; a procedure that
  writes by `MERGE` through an updatable view left out; the two reads made when connecting to a PostgreSQL source
  ran outside a transaction.
- The time-zone-abbreviation cause also reads a function's own `SET TimeZone`, and the RESTRICT cause also names a
  call that returns on the older server (the routine catches `foreign_key_violation`) and fails with 23001 on the
  newer; every upgrade cause reads views, functions, procedures and trigger statements alike.
- Found by the lead on the upgrade libraries estate: two views reported `SHAPE` on equal values (a type of the
  database named by its identifier, above); a function left out as reading the catalog for a name qualified with
  `pg_catalog` (above); an aggregate that appeared nowhere in the report; 29 functions that change data and return
  rows left out with the options as `does not return a single value`.
- Found by the lead on the same estate, the build after: without the two options a function that writes was called
  on both sides when the reading of its own text missed the write, which happened for an overload that calls another
  overload of its name (a `SETOF bigint` function that inserts by dynamic SQL, a `boolean` one that reaches a `DROP
  TABLE` by dynamic SQL). The source refused the write, but the target, not read only then, ran the `INSERT`,
  `UPDATE` or `DROP TABLE` and took values from its sequences before the rollback. Fixed as described under Added
  (both sides read only; the reading takes in every overload of a name, with the options too, so such a function is
  never called there either: `dynamic SQL: ...`). Tested live on schema `upg_ro` of
  `tests/fixtures/pg_upgrade.sql` with `log_statement = 'all'` on both servers.
- Found by the independent check: a function whose only write is a static `DELETE` was left out as `never called:
  ... dynamic SQL ... (unit DELETE)`, and `CREATE` read as a call of a routine named `create` (statement words,
  above); a trigger function no trigger uses was said to be compared through its triggers; arrays got only NULL or
  empty arrays (12 batch functions and one more `CANNOT TELL`); a partitioned table's rows counted twice; an insert
  entry's `tables_written`; routines returning `void` handled in two ways; lock routines named for `hashtext`.
- Found by the lead reading every changed entry of the no-regression run: the reading of dollar quotes, first applied
  to every engine's text, emptied an Oracle trigger's conditional compilation (`$if $$flag $then ... $$flag`) as one
  quoted string and hid its call of a package that commits in an autonomous transaction; with the two options the
  trigger's statements were run, and the commit guard refused the `COMMIT` (ORA-00034; nothing changed, no sequence
  moved). Dollar quotes are now read in PostgreSQL text only; a live test holds the case
  (`tests/test_triggers_live.py`).

## 0.3.0 (2026-12-10): procedures, data-changing functions and triggers by their effects

Procedures, functions that change data and triggers are compared by what they do, only when both
`--compare-effects` and `--source-is-a-copy` are given. Without them nothing that changes data is called, on either side, and a
run reports what 0.2.0 reported, except for the changes listed under Changed. The version stays 0.2.0 until a release.

### Added

- **Two options, both required.** `--compare-effects` asks for the comparison by effects; `--source-is-a-copy`
  states that the source is a copy that may be written to. Both are needed: one without the other (or `--effects-max-rows`, or `--objects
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
- **More objects without the two options**: a function that SQL cannot call (an OUT parameter, a cursor) and a table function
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
