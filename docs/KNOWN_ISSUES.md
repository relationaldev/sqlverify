# Known issues in 0.4.0, 0.4.1 and 0.4.2

## Security notice (2026-12-31): update to 0.4.2

**What could happen.** In the cases marked "safety" below, 0.4.1 and earlier versions call code of the application that
acts outside the database or that no rollback takes back, on both copies, and the report can still say "Clean for
sign-off". They need something unusual in the database: an own cast of an array, an own operator in an Oracle trigger,
a view log with a trigger, a rule that writes, a LOB of a table that a routine changes in place, a changed object of
PostgreSQL's own, a rewritten function of an extension, an operator that fits its catalogs. More faults call a run
clean that is not: constants of the code that were never tried, and a trigger whose test statements all fail.

**What to do.** Update with `pip install --upgrade sqlverify`, and check that `sqlverify --version` prints 0.4.2. Run it
only on copies, source and target both, as before. Repeat runs of 0.4.1 whose "Clean for sign-off" you rely on.

## Security notice (2026-12-28): 0.4.0 and earlier

**What could happen.** sqlverify decides from the texts of functions and views which of them may be run. In the cases
below, versions up to 0.4.0 took code that writes for code that does not and ran it, up to hundreds of times. What it
wrote stayed in the database, and the report could still say "Clean for sign-off", with exit code 0.

- Oracle source, read by an account that does not own the application (the account the README advised): it sees the
  text of a function it may execute, but not the text of a helper, package body, type or view behind it. 0.4.0 took
  what it could not see for nothing and called the function. When the helper commits on its own
  (`PRAGMA AUTONOMOUS_TRANSACTION`) or takes values of a sequence, that happened on the source.
- Oracle and PostgreSQL, any account: code hidden from the reading by the way it is written (comment signs inside
  comments, `EXECUTE(...)` without a blank, a cursor opened for a text, a quoted string or name), code with a name
  that holds a letter outside ASCII (`prüf_log`), a blank or a sign, and code reached through a view, a synonym, an
  object type, the first use of a package, or packages that call each other.
- PostgreSQL target: `COPY` to a file or a program of the server was run when the account may do so, and a helper in a
  schema that the URL does not name was called without being read.
- A password typed into the wrong option, after a misspelled option or in a mistyped URL was printed, and in some
  cases stored in the report or used as a folder's name.

**For whom.** Everyone who ran 0.4.0 or an earlier version against a database that is not a throwaway copy, and
everyone who may have typed a password into a command line in one of these ways.

**What to do.** Update as above. Run it only on copies, source and target both. If an earlier version was run on a
database in use, look on both sides for rows written during the run by the application's own functions (log and
audit tables first), and for sequences that moved. If a password may have been shown, look into the terminal's log,
the build log and the report folders, and change it.

0.4.1 repairs what is marked "Repaired in 0.4.1" below, 0.4.2 what is marked "Repaired in 0.4.2". Everything else in
this list is open in 0.4.2.

**What 0.4.1 and 0.4.2 do about the rest.** They look in the texts for code that writes, commits or acts outside the
database, and leave out what holds it. This can miss, and the list below says where it is known to. So they call no
function, read no view and no row of a table before you state with `--source-is-a-copy` and `--target-is-a-copy` that both
databases are copies: servers that may be changed or lost, cut off from mail, database links, jobs and other systems,
never production. Without the two options they read the catalogs only and say what they would compare. **When both
options are given, the open items below apply in full.** What is misread then still runs, on both copies.

## About this list

Every item was reproduced with the code of 0.4.0 on live servers (Oracle AI Database 26ai Free, PostgreSQL 16, 17 and
18) unless it says otherwise; the first ones on 2026-12-14, items added later carry their date. Earlier releases were
not checked; assume they are affected.

## It can change a database it was told only to read

With default options in 0.4.0; since 0.4.1 only once both databases are stated to be copies, except for the first entry:

- **PostgreSQL, also when no database is stated to be a copy: the tool's own questions to the catalogs can run an operator of
  the application** (added 2026-12-31; reproduced with 0.4.1 on PostgreSQL 14 and 17). The tool puts the schemas of the URL
  into the session's `search_path` before it reads the catalogs. If one of them holds an operator of the application's own
  whose argument types fit a catalog query better than PostgreSQL's operator does (in the test `app.= (oid, regclass)`),
  PostgreSQL takes that one, and its function runs on source and target, although the report says "Only the catalogs were
  read ... no function was called". The transaction is read only, so tables and sequences stay, but code that writes a
  file or opens another connection acted. No application with such an operator is known to us. Before you run any
  version up to 0.4.1, also without the two options, look for them; if the first query returns an operator on a
  catalog type (`oid`, `name`, `regclass`, `"char"`, `text`, `integer`, an array of these), do not run the tool there:
  `SELECT oid::regoperator FROM pg_operator WHERE oid >= 16384`; and own functions with a built-in's name:
  `SELECT oid::regprocedure FROM pg_proc p WHERE oid >= 16384 AND EXISTS (SELECT 1 FROM pg_proc b WHERE b.proname =
  p.proname AND b.oid < 16384)`.
  **Repaired in 0.4.2:** the server reads every statement of the tool's own under `pg_catalog` alone; the
  application's path is in force only while its own code runs.
- **Views of an Oracle source are read without checking what they call.** If a view calls a function that
  commits on its own (`PRAGMA AUTONOMOUS_TRANSACTION`), takes the next value of a sequence, or reaches outside
  the database, that happens on the source each time the view is read. The report does not say so. **Repaired
  in 0.4.1:** such a view, and a function that reads it, is left out with the reason.
- **The check that keeps routines that write from being called can misread their text.** After Oracle's
  alternative quoting (`q'[...]'`), a PostgreSQL escape string (`E'...'`), a quoted name that holds a quote, or
  `/*` inside a string, the rest of the routine is not seen. A routine that writes or commits further down can
  then be called on the source. **Repaired in 0.4.1.**
- **One Oracle call path has no commit barrier:** a function whose text result is longer than 4000 bytes is
  called a second time from a PL/SQL block without it. **Open in 0.4.2.**
- **Locks are not treated as writes.** A routine that runs `LOCK TABLE` is called and holds its lock for up to
  the call timeout, call after call. So is `SELECT ... FOR UPDATE` on the path of the item above. **Open in 0.4.2.**
- **Views of a PostgreSQL target:** when a view differs it is read again outside a rolled-back transaction. A
  view that calls a function that writes then leaves rows on the target (added 2026-12-28: also when the view does
  not differ). A sequence moves on any read. **Repaired in 0.4.1:** every read of a view is rolled back, and a view
  that reaches a sequence, another database or code that is not read is left out with the reason.
- **On a PostgreSQL server with `standard_conforming_strings` off**, a text value read from a table can end the
  statement the tool builds and be run as a statement of its own, on the target and on the source.
  **Repaired in 0.4.2:** the tool writes its texts so that they end where they should under either setting.

- **A PostgreSQL function that reaches compiled code is called** (added 2026-12-22; reproduced from Oracle AI
  Database 26ai Free to PostgreSQL 17.12). This is how the functions of most extensions are written, such as those that
  send a request to another service or write a file outside the database. The tool cannot read what such code does, calls
  the function all the same, many times, and can report NO DIFFERENCE. A rollback does not undo what happened
  outside the database, and a copy of the database does not prevent it. With `--compare-effects`
  the same holds for procedures. Before a run, look for functions that use such an extension,
  and leave them out with `--exclude`, or remove the extension's access to the outside from the server you run
  against. **Repaired in 0.4.1** but for one case: a routine that its extension declares to change nothing (`IMMUTABLE`
  or `STABLE`) is trusted on a target.

- **Oracle: a helper the account cannot see was taken for nothing** (added 2026-12-28; see the security notice):
  functions, procedures, package bodies, types, views, tables, operators and synonyms. **Repaired in 0.4.1.**
- **Oracle: an empty answer of the catalog about a body was taken for "uses nothing"** (added 2026-12-28; reproduced on
  Oracle AI Database 26ai Free). To an account with privileges on single objects `ALL_DEPENDENCIES` lists nothing of the
  bodies of packages and types, nor of triggers, and a package of Oracle's that the account may not execute itself
  (`DBMS_PIPE`, `DBMS_ALERT`) is in no list it sees. Of 18 functions that reach a message in a pipe through the method
  of a type, 18 were called, with and without the door, and messages stayed in the pipes; a rollback does not take them
  back. The same held for a function that calls such a package directly, for the function of an index on a table that is
  written, and for a table of another schema that an `ON DELETE CASCADE` changes, whose trigger ran (both with the
  door; the last on PostgreSQL too). **Repaired in 0.4.1:** what cannot be seen leaves the function out, and the reason
  names the grant that shows it.
- **More code that was not seen** (added 2026-12-28). On Oracle: comment signs inside comments (`--/*` ... `--*/`),
  private synonyms of the application's own code, packages that call each other in a circle, the initialisation of a
  package that is only used for a variable, the methods of object types, virtual columns (also when the tool itself
  reads the table), SQL macros, `DBMS_SQL` through a synonym, code in C, Java or JavaScript, `HTTPURITYPE`. On a
  PostgreSQL target: `EXECUTE(...)` without a blank, `COPY` to or from a file or a program, quoted names of routines
  (`"setval"(...)`), functions written with `BEGIN ATOMIC` or `RETURN`, functions that read a view that moves a
  sequence. **Repaired in 0.4.1.**
- **Code was not seen because of its name** (added 2026-12-28), on every engine: a routine, package, view or table
  whose name holds a letter outside ASCII, or in quotes a blank or a sign; on Oracle also one named like a word of
  another engine's grammar (`NORMALIZE`, `POSITION`, `LIMIT`, `OFFSET`), `s."NEXTVAL"` in quotes, and a view read
  through `DBURITYPE`. **Repaired in 0.4.1**, on Oracle with the help of `ALL_DEPENDENCIES`.
- **PostgreSQL: a statement that the tool could not read was taken for harmless** (added 2026-12-28; reproduced on
  PostgreSQL 17.12). A function whose `DO` block is given as a quoted string (`DO '...'`, `DO E'...'`), alone or with
  `#variable_conflict` and other `#` lines, a label, declarations or nested blocks, was called with whatever the block
  does: with `dblink` inside, 120 of 288 such functions were called and left rows on both sides, with and without the
  door. The same held for `COPY` with parentheses inside parentheses, and for a trigger function in another language
  than PL/pgSQL (with the door). **Repaired in 0.4.1:** what cannot be read leaves the function out, with that reason.
- **PostgreSQL target: a helper in a schema that the URL does not name was called without being read** (added
  2026-12-28), and functions in another language than SQL and PL/pgSQL, `DO` with its text in single quotes, and
  `EXECUTE` of a variable named `function` or `procedure`. **Repaired in 0.4.1:** what is not read leaves the function
  out. Name the helper's schema in the URL to have it read.
- **Oracle: a trigger `AFTER SERVERERROR` fires for errors the tool causes** (added 2026-12-28). A function is also
  called with values that make it fail. When the database or the schema has such a trigger, it runs for each of these
  errors, and what it writes stays. Before a run, look into `DBA_TRIGGERS` for the event `ERROR`, and disable such
  triggers on the copy. **Open in 0.4.2.**
- **`--copy-rows` refreshes every materialized view of the target schemas** (added 2026-12-28; by reading the code),
  also those that read no copied table: their queries run, with the functions they call. **Since 0.4.1** a view whose
  query runs code that must not run (a sequence, another database, code that is not read) is not refreshed.
  **Open in 0.4.2.**
- **Oracle: row security policies run at every read of their table** (added 2026-12-28; reproduced on Oracle). The
  function of a policy (`DBMS_RLS`) that writes and commits does so when the tool reads the
  table, as it does for every other reader. The tool does not look for such policies. The same holds for the handler
  of a fine-grained audit policy (`DBMS_FGA`; reproduced on Oracle): it runs at every read the policy covers. Before a
  run, look into `DBA_POLICIES` and `DBA_AUDIT_POLICIES` (column `PF_FUNCTION`), and disable such policies on the copy.
  **Told since 0.4.2, still open:** where the source has such a policy the report names the table and the function at
  the top, and the run is not clean for sign-off; the handler of an audit policy only when the account can read
  `ALL_AUDIT_POLICIES`: where it cannot, one line of the report says so and gives the query to run as a user who can,
  and the run can be clean. The code still runs. **Open in 0.4.2.**
- **PostgreSQL: code reached without a call by its name was not seen** (added 2026-12-28): through an operator, a cast,
  a domain's check, a parameter's default, `(row).function`, an aggregate, a name written `U&"..."`, or a query given
  as text (`query_to_xml`). What it wrote through `dblink` or into a file stayed. **Repaired in 0.4.1** (README, What
  runs without a call by its name). Still not looked at: what a type, an operator class or a procedural language written
  in C does, and event triggers of the server's `login` event, which run when the tool connects.
- **Oracle: a view read through the text of an XQuery** (`fn:collection("oradb:/...")`) is not seen (added 2026-12-28).
  The same holds for an XPath with `document("oradb:/...")` in `EXTRACT`, `EXTRACTVALUE`, `EXISTSNODE`, `UPDATEXML`,
  `DELETEXML` and in the methods `extract` and `existsNode` of `XMLTYPE` (added 2026-12-30; reproduced with 0.4.1): the
  function is called, with and without `--compare-effects`, and what the view's functions do outside the transaction
  stays; in the test, messages in a pipe. Until the next release, search the application's code for `oradb`
  (Oracle also takes the address as `/oradb/...`).
  **Repaired in 0.4.2:** a text that holds an `oradb` address is left out.

- **`--copy-rows` can empty a table you did not name** (added 2026-12-22; reproduced on PostgreSQL 18). When another
  table inherits from a table that is copied (`INHERITS`), its rows are deleted from the target too, also when it
  is in a schema the URL does not name, and nothing puts them back. The report does not say so. A partition's trigger
  that is set to `ENABLE ALWAYS` also fires during the copy (added 2026-12-28: that of an ordinary table too). **The
  trigger is repaired in 0.4.1** (the run stops before it changes anything); the inheriting table is not. Do not use
  `--copy-rows` on a target that has such tables, or that holds rows you need.
  **Repaired in 0.4.2:** the run stops before it changes anything when another table inherits from one that is to be
  copied: exit code 2, with the names.
- **`--copy-rows` empties your tables when both URLs lead to the same database** (added 2026-12-25; reproduced on
  PostgreSQL 18). The target's tables are emptied before the source's rows are read. When `--source` and `--target`
  lead to one database (the same URL twice, a second port, another name for the same host), no row is left to copy:
  in the test, a table of 5 rows had 0 rows afterwards, and the report said "Clean for sign-off",
  exit code 0. Before you use `--copy-rows`, make sure that the two URLs lead to two different databases, and keep a
  backup of both. **Repaired in 0.4.1:** a run whose two URLs lead to one database and to the same schema stops with
  exit code 2 before anything is changed.
- **Oracle's `OPEN cursor FOR variable` is not recognized as dynamic SQL** (added 2026-12-22; reproduced on Oracle AI
  Database 26ai Free). A function that runs a statement held in a variable this way is called, whatever the
  statement does. The barrier against commits does not always hold: in one test a function committed an update to
  an application table on every call, and the run ended with NO DIFFERENCE and exit code 0.
  **Repaired in 0.4.1.**
- **More ways to write PostgreSQL code are misread** (added 2026-12-22): a comment ended by a carriage return alone,
  an escape string continued on the next line, a name longer than 63 bytes, a name with a character such as a no-break
  space or the euro sign. The function or view is then run although it calls code that writes. **Repaired in 0.4.1.**
- **The tool's own catalog queries can run your code** (added 2026-12-22): a function in a PostgreSQL schema
  that the URL names is run when it has the name of a built-in the tool uses. **Repaired in 0.4.1.**
- **Added 2026-12-31, safety: PostgreSQL, after `pg_upgrade` a function of the application can be taken for a part of an
  extension, and is then neither read nor compared.** PostgreSQL's object numbers are unique only within one catalog. The
  tool leaves out functions that belong to an extension, and looks for them by the number alone. If a type or an operator
  of an extension has the same number as a function of yours, that function is missing in the report ("not on the target" when
  it happens on one side, no word when it happens on both), and the run can be "Clean for sign-off", exit code 0, although
  the function differs. Worse, when it happens on both sides (both databases are copies of one upgraded server), routines and
  views that call it are taken for harmless and are run, also without `--compare-effects`: in the test a file was written.
  A server that was made new gives a number twice only after billions of objects, but `pg_upgrade` keeps some numbers and
  gives others anew: after an upgrade from 14 to 17 with the extensions `citext`, `pg_trgm` and `hstore` six of 304
  functions had such a number.
  In 0.4.1 and, by its code, in every earlier version. Before a run, ask in both databases:
  `SELECT p.oid::regprocedure FROM pg_proc p JOIN pg_depend d ON d.objid = p.oid AND d.deptype = 'e' AND d.classid <>
  'pg_proc'::regclass`. It should return nothing. A function that it returns gets a new number when it is dropped and created
  again on the copy.
  **Repaired in 0.4.2:** the members of an extension are looked for among the functions only.
- **Added 2026-12-31, safety: PostgreSQL, a function `concat_ws` of your own can still be run by the tool itself.** The
  repair in 0.4.1 covered the questions to the catalogs, but not the one that picks values for the arguments of a call: it
  asks for `concat_ws('|', (column)::text)` without a schema. An own `public.concat_ws(text, text)` fits that better than
  PostgreSQL's, so it runs for each row read (reproduced with 0.4.1 on PostgreSQL 17, with both databases stated to be
  copies, with and without `--compare-effects`: a file was written, and the run was "Clean for sign-off", exit code 0). The
  same can happen with more `text` parameters. An own `concat_ws(text, varchar)` alone was not run. Before a run look for
  it: `SELECT oid::regprocedure FROM pg_proc WHERE proname = 'concat_ws' AND oid >= 16384`; if it returns a function that
  acts outside the database, drop or rename it on the copies.
  **Repaired in 0.4.2:** every statement of the tool's own names PostgreSQL's functions and operators with their
  schema, this one too.

**Known to be missed in 0.4.1** (added 2026-12-28; each reproduced, on Oracle AI Database 26ai Free or between
PostgreSQL 17.12 and 18.7; 0.4.0 misses them too). The function, view or procedure is called or read although it reaches
code that acts beyond the call. What is not marked as repaired is open in 0.4.2:

- PostgreSQL, words of SQL as names: an own function named `hash`, `list` or `range` called in `ORDER BY`; a function in
  `JOIN ... ON f(...)` when a column named `index` stands before it in the statement. Added 2026-12-31 (0.4.1, PostgreSQL
  17; "Clean for sign-off", exit code 0): `SELECT INTO v f(1)` where the variable `v` is named `type`, `index` or `view`,
  and an own function named `conflict`, `over` or `filter` (`JOIN ... ON conflict(...)`, `SELECT DISTINCT ON (id) over(id)`).
  **Repaired in 0.4.2:** such a name is a call.
- PostgreSQL, a function called as a field of a row (`x.f` for `f(x)`), in its rarer forms: with the schema, table and
  function in one name, behind an alias that is named like a schema, on a value that is no row (`g.f` where `g` is the
  alias of a function such as `generate_series`), or followed by a column. Added 2026-12-31 (0.4.1, PostgreSQL 17; "Clean
  for sign-off", exit code 0), and the first of them is no rare form: a function in a schema that is not read, called as a
  field of a table's alias (`SELECT sum(q.f) FROM app.t q`); behind a function in `FROM` without an alias, behind
  `FROM current_date d`, on a field of a field (`(o).i.f`), and an aggregate called as a field.
  **Repaired in 0.4.2:** these forms are calls.
- PostgreSQL, the end of a statement misjudged: a dollar quote whose tag holds a character beyond the first 65,536 of
  Unicode (an emoji), with an apostrophe inside; `DO '...'` behind a column or an alias named `case`, or in an SQL
  function that declares a cursor.
  **Repaired in 0.4.2.**
- PostgreSQL, code that runs while a query is planned: an index or `CREATE STATISTICS` on an expression that calls a
  function with constants only, where a constant's type has a name of two words (`character varying`), or in `CREATE
  STATISTICS` at all. Added 2026-12-31 (0.4.1, PostgreSQL 17, exit code 0): also where the constant is written with
  `COLLATE`, as an interval with its fields, by the parameter's name (`f(k => 1)`), with `VARIADIC`, `NOT` or `IS NULL`,
  and where the call stands in the body of an SQL function that the index names.
  **Repaired in 0.4.2:** both leave out what reads the table.
- PostgreSQL, with `--compare-effects`, the way from one table to the next: a rule that writes a second table, a trigger
  of a partition that writes another table, and a foreign key that refers to a partition or to a table that inherits. The
  triggers of the table reached last are not read.
  **Repaired in 0.4.2:** the ways through a foreign key and through a partition's trigger are followed; a table with
  a rule that writes (`CREATE RULE ... ON DELETE TO orders DO ALSO INSERT INTO order_log ...`) is not written, and
  the routine is left out.
- PostgreSQL, with `--compare-effects`, `TRUNCATE"app"."t"CASCADE` with quoted names and no blank: the trigger that the
  table has on `TRUNCATE` is not read.
  **Repaired in 0.4.2:** it is read as a `TRUNCATE`, which leaves the routine out.
- PostgreSQL, two schemas read that hold the same name: a routine with its own `SET search_path`, or one that sets the
  path in its body, may write or call that of the other schema, while the tool reads its own schema's.
  **Repaired in 0.4.2:** such a routine is left out.
- PostgreSQL, two views whose names differ only by case: one of the two texts is read for both.
  **Repaired in 0.4.2:** a routine or view that uses such a name is left out.
- PostgreSQL, with `--compare-effects`: a table whose name differs only by case from one in a schema that is not read
  (added 2026-12-30; reproduced on PostgreSQL 17). With `app."Tt"` in the schema named in the URL, a function that
  writes `tt` is taken to write `app."Tt"`. PostgreSQL writes `public.tt`, whose defaults and triggers the tool has not
  read. Where one of them acts outside the transaction (`dblink`), what it did stayed on both copies, and the
  function was reported as `NO DIFFERENCE`.
  **Repaired in 0.4.2:** what uses such a name is left out.
- Oracle, with `--compare-effects`: a package of the application whose name differs only by case from one of Oracle's own
  (added 2026-12-30). With a package `"Dbms_Pipe"` in the schema read, on which the reading account has the right to
  execute, a function that calls Oracle's `DBMS_PIPE` is called: what it sent stayed in the pipe. With `"Utl_Http"` the
  same holds for `UTL_HTTP`, where only the server's access list (ACL) stopped the request.
  **Repaired in 0.4.2:** such a package is one of the application.
- Oracle, code that the server calls on its own: the cost function of `ASSOCIATE STATISTICS`, when a statement is planned,
  and the routines of an index type of the application's own, when its table is written.
  **Repaired in 0.4.2:** with such a statistics type the run ends before anything is read or called, with exit code 2
  and the name; a table with an index of such a type is not written.
- Oracle, a query given as a text to `DBMS_XMLGEN` through a synonym of the application's own that is written with its
  schema (`app.syn.getxml('SELECT f FROM dual')`): the function named in the text is not read.
  **Repaired in 0.4.2:** the package is found through such a synonym.
- Oracle, a function reached through a synonym (added 2026-12-30), in two forms. A function of a package calls a function
  of the application through a **public** synonym: one schema is enough, when the account can read the package's body (the
  schema's owner, for example). Or two schemas are read and each has a private synonym of the same name: the tool follows
  only one of the two, so a function can be judged by the harmless one while it calls the other. In both forms code that
  commits on its own was called and its rows stayed on the source; in the second form a call of `UTL_HTTP` behind such a
  synonym was made too.
  **Repaired in 0.4.2:** both forms are followed.
- PostgreSQL, a partition key (added 2026-12-31; reproduced with 0.4.1 on PostgreSQL 18): `PARTITION BY RANGE (f(id))` with
  a function of the application's own, when a routine writes to a partition by its own name, and an operator class of
  its own in the key (`PARTITION BY RANGE (id app.my_class)`), when a routine reads or writes the table or a partition. The
  function runs, the tool did not look at it, and the run was "Clean for sign-off", exit code 0.
  **Repaired in 0.4.2:** both are followed.
- PostgreSQL, a function of the application's own that has the name of a built-in one and other argument types, in a schema
  that only the routine's own `search_path` names (added 2026-12-31; reproduced with 0.4.1 on PostgreSQL 18): `lower(1)`
  was taken for PostgreSQL's `lower`; the function ran, and the run was "Clean for sign-off", exit code 0.
  **Repaired in 0.4.2:** the routine is left out.
- PostgreSQL, a name that leads to another object than the tool thinks (added 2026-12-31; each reproduced with 0.4.1 on
  PostgreSQL 17, "Clean for sign-off", exit code 0): `"$user"` in a routine's `search_path` (also what `SET search_path FROM
  CURRENT` stores) when a schema is named like the user; `SET LOCAL SCHEMA 'x'` and a `set_config` whose first argument is
  put together (`'search' || '_path'`); a schema `"APP"` beside `app`, also where the name is written with its schema. The
  function called, or the table written with its triggers, is the other one, and it was not read.
  Two more ways to the same (reproduced in the same way): a routine calls a helper that sets the path with `SET LOCAL
  search_path`, and then one that calls `h('a'::text)` without a schema, where the application has `h(int)` and an extension
  has `h(text)` in a schema of the new path; or the path is set by `set_config` inside a view that the routine reads first.
  The extension's function ran, though it does more than compute. Before a run look for `set_config` in the texts of your
  views and in the defaults of columns and parameters (`pg_get_viewdef`, `pg_get_expr`), and leave out the routines that
  use them.
  The same happens with a function of YOUR OWN in a schema that the URL does not name (`ow.h(text)` beside `app.h(int)`)
  when only a view or a default sets the path: it ran 256 times in a run that ended clean. A check, a policy, a rule or a
  trigger's condition that sets it can do the same. When a routine's own text sets the path, the tool leaves the calling
  routines out. Compare such a schema in a run of its own first, and leave out the routines that read such a view, use such
  a default or write to such a table.
  **Repaired in 0.4.2:** a routine whose path the tool cannot follow, or that uses such a name, is left out; a
  function or an operator of an extension is taken for one that may be reached as soon as anything in the database
  sets a path to it, or sets one outside the text of a routine. **Open in 0.4.2:** a function of your own in a schema
  that the URL does not name, when only something outside the text of a routine sets the path to it: reproduced with
  a view and with a default; a check, a policy, a rule or a trigger's condition may do the same.
- PostgreSQL, with `--compare-effects`, what a function in a hidden place writes (added 2026-12-31; reproduced with 0.4.1 on
  PostgreSQL 17, exit code 0): a rule, a `CHECK`, the `WHEN` of a trigger or a column's `DEFAULT` calls a function of the
  application that writes a second table; the triggers of that table run without having been read. The same holds
  for a partition in a schema that the URL does not name, when the partition has a trigger of its own (usual with
  partitions made by an extension).
  **Repaired in 0.4.2:** the tables that this code writes are followed with their triggers, and the triggers of every
  partition are read; what cannot be followed leaves the routine out.
- PostgreSQL, with `--compare-effects`, what a foreign key passes on (added 2026-12-31; each reproduced with 0.4.1 on
  PostgreSQL 17, "Clean for sign-off", exit code 0). A `DELETE` that sets the key of a second table to NULL
  (`ON DELETE SET NULL`) is an `UPDATE` there, and an `INSERT ... ON CONFLICT DO UPDATE` can change a key too; the tool
  follows them as `DELETE` and as `INSERT`. If a third table, in a schema that the URL does not name, hangs on that key with
  `ON UPDATE CASCADE`, its trigger ran without having been read. An operator of the application's own that a foreign key
  uses for its comparison is not seen either; its function ran.
  **Repaired in 0.4.2:** these are followed as the `UPDATE` that they are, and the operators of a foreign key are
  read.
- PostgreSQL, objects of the application inside `pg_catalog` (added 2026-12-31; reproduced with 0.4.1 on PostgreSQL 17,
  "Clean for sign-off", exit code 0): a function there with the name of a built-in and other argument types
  (`pg_catalog.lower(integer)`), or a view there, is taken for PostgreSQL's own, and a routine that uses it is called. Only
  a superuser can create such a function, and for a view the setting `allow_system_table_mods` too. To look for them:
  `SELECT oid::regprocedure FROM pg_proc WHERE oid >= 16384 AND pronamespace = 'pg_catalog'::regnamespace` and
  `SELECT oid::regclass FROM pg_class WHERE oid >= 16384 AND relnamespace = 'pg_catalog'::regnamespace`; objects of an
  extension can be among the answers.
  **Repaired in 0.4.2:** an object there that was made after the server's own is read as one of the application.
- PostgreSQL, with `--copy-rows`, code of the target that runs because rows are copied (added 2026-12-31; reproduced with
  0.4.1 on PostgreSQL 17, "Clean for sign-off", exit code 0): a trigger set to `ENABLE REPLICA` fires for every copied row;
  the `ANALYZE` behind the copy computes a `CREATE STATISTICS` on an expression that calls a function of the
  application; and the refresh of a materialized view runs a function that writes, whose rows and whose table's triggers no
  rollback takes back. No routine names this code, and the report does not say that it ran. Before `--copy-rows` look for
  `tgenabled = 'R'` in `pg_trigger`. An event trigger on `ddl_command_end` runs too when the copy refreshes a materialized
  view (reproduced in the same way): look into `pg_event_trigger`.
  A notification goes out as well: the copy is committed, so when a `CHECK` of a copied table or a refreshed materialized
  view calls a function with `pg_notify` or `NOTIFY`, every program that listens on the target gets the message (reproduced
  in the same way: four messages on the target, none on the source, and none on either side without `--copy-rows`). Stop
  the programs that listen on the target before `--copy-rows`.
  **Repaired in 0.4.2:** with such a trigger or event trigger the run stops before it changes anything, with exit
  code 2 and the name; a table with such statistics is not copied, and a materialized view whose function writes is
  not refreshed: both are named. **The notification is open in 0.4.2:** it still goes out.
- Oracle, a name with a dollar that begins like a word of SQL (added 2026-12-31; reproduced with 0.4.1): `OPEN c FOR
  select$x` runs the text held in the variable `select$x` and was not taken for dynamic SQL; with `--compare-effects`, in
  `INSERT ALL INTO a (x$select) VALUES (1) INTO t ...` the table `t` was not seen, and its trigger ran without having been
  read.
  **Repaired in 0.4.2:** it is read as a name.
- `--plan-only` reads the rows of the tables, without the two options: the row policies (Oracle, PostgreSQL) and virtual
  columns (Oracle) of these tables run for it as for any reader, except those the tool finds and leaves out.
  **Open in 0.4.2.**
- Connecting is an event: an Oracle trigger `AFTER LOGON` or `AFTER SERVERERROR` (the tool asks for catalog views that
  the account may not have) and a PostgreSQL event trigger on `login` run also when only the catalogs are read.
  **Open in 0.4.2.**

The other direction, a loss and no harm: on Oracle a schema that is not read and is named like a table leaves out the
routines that name a column's type (`orders.status%TYPE`).

Run sqlverify only on servers that are copies, source and target both, never on production
or on a target that is already in use; and on copies that cannot reach anything outside (no database links or foreign
servers to live systems, no outgoing network). Do not rely on the
privileges of the account alone: a function with its owner's rights writes whatever the caller may do. Do not
run a version before 0.4.2 against a server with `standard_conforming_strings` off.

- **Added 2026-12-31, safety, open in 0.4.2: PostgreSQL, an operator that somebody has added to `pg_catalog` over ordinary
  types only**, for example `pg_catalog.||` for `text` and `integer`. The run ends when an operator was added
  there that fits the types of the catalogs (`name`, `oid`); operators that take ordinary types on both sides are
  not looked for. The application's own texts that use one are read as calls of its function. Ten such
  operators, tried on PostgreSQL 18, did not run in the tool's own questions; that is no proof for all.
  Only a superuser can add one. This query lists every operator added to `pg_catalog` by no extension; if it lists one,
  look at its function, or drop it on both copies, before you run the tool:

  ```sql
  SELECT o.oid::regoperator FROM pg_operator o WHERE o.oid >= '16384' AND o.oprnamespace = '11'
    AND NOT EXISTS (SELECT 1 FROM pg_depend e WHERE e.classid = '2617' AND e.objid = o.oid AND e.deptype = 'e');
  ```

## It can report agreement, or a clean sign-off, that is not there

- **Names that differ only in upper and lower case are taken for one** (added 2026-12-30; reproduced with 0.4.1 between
  PostgreSQL 17 servers, and from Oracle AI Database 26ai Free to PostgreSQL). When a schema holds `"T1"` beside `t1`,
  or a table has a column `"Q"` beside `q`, only one of the two is compared: the other is left out, and the report does
  not say so. A view or a column that differed was reported as the same, "Clean for sign-off", exit code 0, with both
  sources; between PostgreSQL servers a table's rows too. Which of two views is read depends, in PostgreSQL, on the
  order in which they were created. Functions `"G"` and `g` are each compared with both, so a correct port is reported
  as `DIFFERENT`. **Open in 0.4.2.** To find such names in PostgreSQL, run on both sides (no row: none was found):

  ```sql
  SELECT n.nspname, lower(c.relname), count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE c.relkind IN ('r','p','v','m','f') GROUP BY 1, 2 HAVING count(*) > 1;
  SELECT a.attrelid::regclass, lower(a.attname), count(*) FROM pg_attribute a
  WHERE a.attnum > 0 AND NOT a.attisdropped GROUP BY 1, 2 HAVING count(*) > 1;
  ```
- **Added 2026-12-23: a column whose two types cannot hold the same value counts as equal in changed rows, in rows
  written by triggers and in the rows of cursors.** For example a text column that became an enum, or an integer that
  became a boolean. A procedure that sets a status to `CLOSED` on the source and to `CANCELLED` on the target, or a
  trigger that logs `1` on one side and `false` on the other, is reported as `NO DIFFERENCE`, and the report does not
  say that the column was not compared. Reproduced between PostgreSQL servers; an Oracle source goes through the same
  comparison and was not run for this entry. A column that is text on both sides is compared: the same procedure is
  then reported as different. Meanwhile: for every procedure, trigger or function that returns a cursor,
  check by hand the columns whose type changed to an enum, a boolean or another kind of type. **Open in 0.4.2.**

- **Added 2026-12-23: with `--compare-effects`, a change written in an unusual form is not seen, and the report says that
  no call changed a row.** The tool reads from the text of a procedure which tables it writes, and misses
  `UPDATE t * SET`, `UPDATE ONLY (t) SET`, `UPDATE t "an alias" SET` (an alias with a space), `MERGE INTO ONLY t`,
  `UPDATE app . t SET` (spaces round the dot) and names written as `U&"..."`. A procedure that writes one value on the
  source and another on the target is then reported as `NO ERROR ON ONE SIDE IN n CALLS`. Reproduced with 0.4.0 between
  PostgreSQL servers and, for Oracle's `UPDATE t PARTITION (p)`, `UPDATE (SELECT ...)` and `INSERT INTO TABLE(...)`, on
  Oracle. The triggers of such a table ran without being read. **Repaired in 0.4.1:** the spaces and the alias are read,
  and a write in which no table's name is found leaves the procedure out. In 0.4.0: where a report says that no call of a
  procedure changed a row, and the procedure is meant to change some, check it by hand.

- **Added 2026-12-30: with `--compare-effects`, a PostgreSQL routine that sets its own `search_path` can write another
  table than the one the tool watches, and a difference there is not seen.** It takes two tables of the same name: one in
  the routine's own schema, and one in the schema that the path names first. Example: `app.t` and `oth.t` both exist,
  and `app.fn` has the clause `SET search_path = oth, app` and runs `UPDATE t ...`. The server changes `oth.t`, the tool
  looks at `app.t`. In the test the source added 1 and the target added 7; the report said `NO DIFFERENCE`, "Clean for
  sign-off", exit code 0. The same with `SET LOCAL search_path` or `set_config` in the body, for procedures, and for most
  changes made by triggers; also when both schemas stand in the URL. Reproduced with 0.4.0 and 0.4.1 between PostgreSQL
  17 servers, and with 0.4.1 from Oracle AI Database 26ai Free to PostgreSQL 17: a function that writes nothing on
  Oracle and changes `oth.t` in the port was reported as `NO DIFFERENCE`, exit code 0. When only one of the two
  schemas has a table of that name, it is not
  affected. Until the next release, look for `search_path` in the texts and settings of your routines (`pg_proc.prosrc`
  and `pg_proc.proconfig`), and check by hand those that write to such a table.
  **Repaired in 0.4.2:** a routine whose path leads to a table of the same name in another schema is left out,
  whether the URL names that schema or not.

- **Added 2026-12-30: what a PostgreSQL target does besides changing rows and returning a value is not compared, and the
  report does not say so.** In the test the source function only returned 1; the ported function also did one of these,
  and returned 1: `NOTIFY` or `pg_notify`, a large object (`lo_from_bytea`), `set_config(..., false)`,
  `pg_advisory_xact_lock` (the record says that it takes a lock, not that the source takes none), `RAISE WARNING` or
  `RAISE NOTICE`. Each time the report said `NO DIFFERENCE`, "Clean for sign-off", exit code 0, with `--compare-effects`;
  without it too, except for the large object, which is then left out. The README's section What is and is not called on
  the source and the target says that such a function is left out on both sides. That holds when the source's function
  does it; when only the port does, it is called (in a transaction that is rolled back) and not named. A sequence that
  only the port moves (`nextval`, `setval`, with `--compare-effects`) is in the report's list of sequences that moved,
  and the run is still clean. A `setval` to the value at which the sequence already stands is not in that list either.
  When both sides move a sequence, but not equally far (one value taken by the source, two by the port), that is not
  compared, and the run is clean.
  Reproduced with 0.4.1 between PostgreSQL 17 databases, the last case also from Oracle to PostgreSQL 18. Until the next
  release, search the ported routines for these words, and look at the list of sequences that moved.
  **Open in 0.4.2.**
- **Added 2026-12-30: a result too long to be read is not named when a tolerance rule applies to another result of the
  same call.** The tool reads up to 100,000 rows of one call. Beyond that it says `CANNOT TELL`, as it should. When the
  acceptance file holds a rule in `[rules]` (`trailing_blanks` in the test), and another result of the call agrees only
  under that rule, the report says `NO DIFFERENCE`, "Clean for sign-off", exit code 0, and has no word about the rows that
  were not compared. Reproduced with 0.4.1 from PostgreSQL 16 to 18, with a cursor of 100,001 rows. **Open in 0.4.2.**
- **Added 2026-12-30: Oracle, the tool itself can call a package of the application named like one of Oracle's.** Its own
  statements call `DBMS_SESSION`, and with `--compare-effects` also `DBMS_TRANSACTION` and `DBMS_LOB`, without `SYS.` in
  front. When the tool connects as the owner of a schema that has a package with such a name, that package runs. In the
  test it wrote a row in an autonomous transaction: with `DBMS_SESSION` two such rows stayed on the source without
  `--compare-effects` and three with it, exit code 0. Reproduced with 0.4.1. Until the next release, connect with an
  account of its own that owns nothing, or look first with `SELECT owner, object_name, object_type FROM all_objects WHERE
  object_name LIKE 'DBMS\_%' ESCAPE '\' AND oracle_maintained = 'N'`; a synonym of that
  name counts too.
  **Repaired in 0.4.2:** these statements name `SYS.` in front.
- **Added 2026-12-30: Oracle, with `--compare-effects`, an `UPDATE` or `DELETE` of a view whose `INSTEAD OF` trigger is
  for `INSERT` only.** The tool takes the trigger for all three events. Oracle carries an `UPDATE` of such a view out on
  the table under it, and that table's triggers run without having been read. In the test, a trigger on the table sent
  messages into a pipe: two left the source, the report says `NO DIFFERENCE IN n CALLS`, exit code 0. Without
  `--compare-effects` the function is left out. Reproduced with 0.4.1. Until the next release, look for views with
  `SELECT owner, trigger_name, table_name, triggering_event FROM all_triggers WHERE trigger_type = 'INSTEAD OF'` where
  the event is not all three, and read the triggers of the tables under them.
  **Repaired in 0.4.2:** a routine that writes through such a view by an event its trigger is not for is left out.
- **Added 2026-12-30: PostgreSQL, with `--compare-effects`, the same: a view with an `INSTEAD OF INSERT` trigger only.**
  PostgreSQL carries an `UPDATE` or `DELETE` of a simple view out on the table under it. The tool takes the view's
  trigger for these too, with two consequences, both with exit code 0 and "Clean for sign-off". The table's own triggers
  run without having been read: in the test, one that writes a row over a second connection left two rows on each side.
  And what changes in that table is not compared: a function that inserts into the view and then updates row 1 on one
  side and row 2 on the other ends with `NO DIFFERENCE IN n CALLS`. Reproduced with 0.4.1 on PostgreSQL 17. Until the
  next release, list such views with `SELECT tgrelid::regclass, tgname, pg_get_triggerdef(oid) FROM pg_trigger WHERE
  (tgtype & 64) <> 0`, and where the event is not all three, read the triggers of the tables under them and test the
  functions that update or delete through them by hand.
  **Repaired in 0.4.2:** such a routine is left out.
- **Added 2026-12-30: from Oracle, with `--compare-effects`, a trigger is not tried with an empty text, nor with two
  empty columns at once, and the report does not say so.** Functions are called with an empty text; the statements for a
  trigger do not write one, unless the trigger's text compares with `''`. Three ordinary mistakes therefore end with `NO
  DIFFERENCE IN n STATEMENTS`, "Clean for sign-off", exit code 0: `NVL(:NEW.s, 'none')` ported as
  `COALESCE(NEW.s, 'none')`, `LENGTH(:NEW.s)` ported as `length(NEW.s)`, and `DECODE(:NEW.s, :NEW.t, 1, 0)` ported as
  `NEW.s = NEW.t`. Reproduced with 0.4.1 from Oracle to PostgreSQL 17. Until it is repaired, look in ported triggers
  for `coalesce`, `length`, `||` and comparisons of two columns, and write a row with `''` and one with both columns
  `NULL` by hand. The same holds for a statement trigger that counts or joins a column of the table: `COUNT(s)` ported as
  `count(s)`, `LISTAGG(s)` ported as `string_agg(s)`. Oracle leaves out the rows with `''`, PostgreSQL does not.
  **Open in 0.4.2.**
- **Added 2026-12-31: from Oracle, with `--compare-effects`, many conditions inside a trigger are never tried, and the
  report does not say so.** The tool makes its statements for a trigger mostly from the rows of the table and does not
  look at which branches of the trigger they reach. In the test eleven triggers were each ported with one mistake in a
  branch: behind `ELSIF`, in a `CASE` statement, behind `INSERTING` together with a value, behind two conditions one
  inside the other, one value wrong in a list of 20 constants, a condition on `:OLD` being `NULL`, and `DELETE` of a row
  with a negative number, a long text or a time of day that no row of the table had. The run ended with "Clean for
  sign-off", exit code 0 (reproduced with 0.4.1 from Oracle to PostgreSQL). For each ported trigger write statements by
  hand that reach every branch, on both copies, and compare the rows. **Open in 0.4.2.**
- **Added 2026-12-31: an `ORDER BY` that the port lost is not told while the rows happen to lie in the same order.** The
  tool compares what both sides return today. A function that takes one row (`SELECT note INTO v FROM t ORDER BY id LIMIT 1`),
  one that returns the first of several, or a view with `row_number() OVER (ORDER BY id)` gives the same without its
  `ORDER BY` as long as the table was filled in that order; after one `UPDATE` of a row it can give another. Reproduced with
  0.4.1 between two PostgreSQL 17 databases: such a function, a second one and such a view, each without its `ORDER BY` on the
  target: "no difference", "same", "Clean for sign-off", exit code 0. By the way the tool works it is the same from the other
  engines. It is the same where the port's statement has no place for an `ORDER BY` at all: `UPDATE w SET v = t.note FROM t
  WHERE t.x = w.k` in place of a subquery with `ORDER BY id LIMIT 1` (with several matching rows PostgreSQL takes any one
  of them), and `INSERT INTO log (note) TABLE s` in place of `INSERT ... SELECT note FROM s ORDER BY note` where an
  identity column numbers the rows (both reproduced with 0.4.2 between two PostgreSQL 18 databases, 2027-01-01: clean, exit
  code 0, and different results after the same `UPDATE` of a row on both sides). Until this is repaired, compare the
  `ORDER BY`s of both sides yourself wherever code takes one row, numbers rows or puts rows together into one value, and
  look at every `UPDATE ... FROM` that can find more than one row. **Open in 0.4.2.**
- **Added 2026-12-31: a fixed date in the port where the source reads today's date is not told while both give the same
  today.** With `age(current_date, born)`, or `age(born)`, which reads the date by itself, on the source and the day of the
  run written as a constant on the target, two views and two functions gave the same rows: "same", "no difference", "Clean
  for sign-off", exit code 0 (reproduced with 0.4.1 between two PostgreSQL 17 databases); on a later day they differ. Until
  this is repaired, search the texts of the target for date constants, and compare on both sides which routines and views
  read the date or the time. **Open in 0.4.2.**
- **Added 2026-12-31: a condition inside a function or procedure that no call tried is not named in the report.** The
  README says that values never tried may still differ; the report does not say which conditions those are, and still
  says "Clean for sign-off". In the test 25 functions and procedures were each ported with one mistake in a condition,
  for example `> 1000` ported as `> 1003` where no row holds a value between the two: in a long `CASE`, inside an
  argument of `format` or of another function, in `FILTER`, `bool_or`, `RAISE`, `ASSERT`, `CALL` and `RETURNING`, on a
  value read from JSON or an array, on the counter of a loop, and in an exception handler. All 25 ended with `NO
  DIFFERENCE IN n CALLS`, exit code 0, with `--compare-effects` too (reproduced with 0.4.1 from PostgreSQL to PostgreSQL
  18). For each ported routine, call both copies by hand with values just below, at and just above every limit in its
  text. **Open in 0.4.2.**
- **Added 2026-12-30: from Oracle, `ADD_MONTHS` ported as `+ interval` can end with no difference.** The two differ only
  at the end of a month: 12 months after 28 February 2027 is 29 February 2028 in Oracle and 28 February in PostgreSQL.
  Such a date was not among the values tried for a procedure in the test: "Clean for sign-off", exit code 0, and the
  report does not say so. Reproduced with 0.4.1. Until it is repaired, call such routines by hand with the last day of
  February, April and a month with 31 days. **Open in 0.4.2.**
- **Added 2026-12-30: PostgreSQL, rows that a row policy hides from the account are not compared, and the report does not
  say so.** Run by an account that row-level security limits, a view that differs only in hidden rows is reported as the
  same, and so is a routine whose `UPDATE` differs only in rows that the policy for `UPDATE` keeps from the account,
  even when it may read them. Both end clean, with exit code 0; as superuser the same databases show the differences
  (reproduced with 0.4.1 on PostgreSQL 18). Look for tables with policies before a run (`relrowsecurity` in `pg_class`),
  and compare them on the copies with an account that they do not limit (`BYPASSRLS`, or the owner where
  `relforcerowsecurity` is off). **Open in 0.4.2.**
- **Added 2026-12-30: `NaN` and `Infinity` are never tried as arguments, and the report does not say so.** A function that
  answers differently only for `NaN` (`double precision` and `numeric`) or only for `Infinity` (`double precision`) is
  reported with no difference, also when a table of the application holds these values in a column of the same type
  (both reproduced with 0.4.1 on PostgreSQL 18). Where such values can reach a function, call it with them by hand on
  both sides. **Open in 0.4.2.**
- **Added 2026-12-31: PostgreSQL, a routine that lowers `extra_float_digits` hides a difference between two floating point
  numbers.** The setting decides with how many digits the server prints a `real` or `double precision` value. When the
  routine changes it in its own text (`set_config('extra_float_digits', '-15', true)` or `SET LOCAL`), the tool reads the
  returned value, and with `--compare-effects` the changed rows, with these few digits on both sides: 0.34 and 0.3 are then
  both read as 0.3, and the verdict is `NO DIFFERENCE`, without a word about it (reproduced with 0.4.1 on PostgreSQL 17; the
  same routines without the setting are `DIFFERENT`). Before a run search the texts of your routines for
  `extra_float_digits`, and compare those that lower it by hand.
  The same, much rarer, with `DateStyle` and `timestamptz` (reproduced with 0.4.1 on PostgreSQL 18; also for ranges and
  arrays of it): a routine that sets a style other than ISO gets the zone printed as letters. Where a clock change repeats
  an hour and both hours carry the same letters (`Europe/Moscow` on 2014-10-26), two times one hour apart are printed
  alike, and the verdict is `NO DIFFERENCE`.
  **Repaired in 0.4.2:** a routine or a view whose text, or that of what it calls, may set `extra_float_digits` is
  left out, with this reason. A `SET` in the routine's own header is taken back at its end and does no harm. **The
  case of `DateStyle` is open in 0.4.2.**
- **Added 2026-12-30: a parameter of some types is called with `NULL` alone, and the report does not say so.** The tool
  has no values of its own for `uuid`, `bytea`, `time`, `timetz`, `inet`, `cidr`, `bit`, `varbit`, `oid`, `tsvector`,
  `point`, ranges, domains and composite types. Unless a column with the parameter's name holds values, a function that
  differs for every value but `NULL` is reported as `NO DIFFERENCE IN 1 CALLS` (reproduced with 0.4.1 on PostgreSQL 18;
  for `bit` and `point` even with such a column). In `report.json` look for routines whose `outcomes` hold one call
  besides `not_fit`, and call them by hand with values. For `interval` the tool has values, but a constant of the
  function's own text (`p = '3 days 4 hours'`) is not among them, and the report does not name it: a wrong port was "Clean for
  sign-off", exit code 0 (added 2026-12-31; reproduced with 0.4.1 on PostgreSQL 17). **Open in 0.4.2.**
- **Added 2026-12-30: a fraction of a second is never tried unless the data holds one, and the report does not say so.**
  Every value that the tool makes for a `timestamp` or `timestamptz` parameter is a whole second. A function that keeps
  the fraction on one side and cuts or rounds it on the other is reported with no difference (reproduced with 0.4.1 on
  PostgreSQL 18; with `13:45:30.75` in a table the difference was found). From Oracle this matters where a number is
  added to a `TIMESTAMP`: the result there is a `DATE`, without the fraction. Call such functions by hand with a
  fraction on both sides. **Open in 0.4.2.**
- **Added 2026-12-30, safety: `TREAT(x AS name)` is read as a cast, but PostgreSQL calls the function `name`.** A function
  with `TREAT('..'::text AS pg_create_restore_point)` was called on both copies and wrote restore points into the
  server's log of changes, which no rollback takes back; with `pg_read_file` the server let it read a file of its own.
  The run was "Clean for sign-off", exit code 0. The same call written directly is left out (reproduced with 0.4.1 on
  PostgreSQL 18, connected as a superuser). An ordinary account without rights on such functions cannot run them. Before
  a run search the texts of your routines for `treat` followed by a bracket, and leave those out that name a function.
  **Repaired in 0.4.2:** it is read as a call of `name`.
- **Added 2026-12-31, safety: PostgreSQL, a function of the application's own named `substring` or `overlay` is not
  followed.** PostgreSQL calls it like any other function when it is written as `substring(x)`; the tool takes the word for
  SQL's own syntax and does not look at what the function does. The same happens through an operator of the application's own
  made over `pg_input_is_valid`: when the type named in its text is a domain, the domain's `CHECK` runs, and what it calls is
  not seen. Reproduced with 0.4.1 on PostgreSQL 17, on databases stated to be copies: a function that writes a file on the
  server ran in each case, and the run ended "Clean for sign-off", exit code 0. Under any other name the same function is left
  out. Look for them: `SELECT oid::regprocedure FROM pg_proc WHERE proname IN ('substring', 'overlay') AND pronamespace <>
  'pg_catalog'::regnamespace` and `SELECT oid::regoperator FROM pg_operator WHERE oprcode = 'pg_input_is_valid'::regproc`
  (PostgreSQL 16 and later), and leave the routines that use them out with `--exclude`. The same day, for servers that do
  not know the newer words of SQL yet (reproduced with 0.4.1 on PostgreSQL 14, same outcome): a function of your own named
  `json_value`, `json_exists`, `json_query`, `json_table`, `json_scalar`, `json_serialize`, `json_array`, `json_arrayagg`,
  `json_objectagg`, `merge_action` or `system_user` is an ordinary function there, and the tool takes it for syntax. Look for
  these names in `pg_proc` as well.
  **Repaired in 0.4.2:** a name before a bracket counts as a call whenever the application has a routine of that
  name, also where it is a word of SQL in this or a later version of the server; a routine that uses such an operator
  is left out.
- **Added 2026-12-31, safety: PostgreSQL, a function that somebody has added to `pg_catalog` is not followed when SQL calls
  it without its name.** `TRIM(x)` calls `btrim`, `x AT TIME ZONE 'UTC'` calls `timezone`, `COLLATION FOR (x)` calls
  `pg_collation_for`, `LIKE x ESCAPE 'c'` calls `like_escape`. When a superuser has made a function of such a name in
  `pg_catalog` for a type of the application, PostgreSQL runs it, and the tool takes the expression for the server's own.
  Reproduced with 0.4.1 on PostgreSQL 17 for these four, on databases stated to be copies: the function wrote a file on the
  server, and the run ended "Clean for sign-off", exit code 0. Look for them on both sides before a run: `SELECT
  oid::regprocedure FROM pg_proc WHERE pronamespace = 'pg_catalog'::regnamespace AND oid >= 16384`. If the list holds more
  than functions of extensions you know, leave the routines that use them out with `--exclude`.
  The same day: the tool's own questions to the catalog can run such a function too, and then `--exclude` does not help. With a
  `pg_catalog.quote_ident(name)` that a superuser had added, the function ran and wrote its file although no routine of the
  application calls it, and the run ended clean, exit code 0. If the list holds a function with the name of one of
  PostgreSQL's own and no extension you know brought it, drop it on the copy before a run.
  A cast that somebody has added between two of the server's own types does the same: with a `CREATE CAST (bigint AS text)`
  that calls a function of somebody's own, the tool's first questions ran that function. That run compared nothing and ended with
  exit code 2, but the function had run and written its file. List them with `SELECT castsource::regtype,
  casttarget::regtype, castfunc::regprocedure FROM pg_cast WHERE oid >= 16384 AND castfunc <> 0`, and drop those you do not
  know on the copy, or make them again `WITH INOUT`.
  **Repaired in 0.4.2:** where a function of such a name was added to `pg_catalog`, or a function or an aggregate
  under any name that the tool calls itself (`count(text)`), or an operator or a cast over the types of the catalogs'
  own columns (`name`, `oid`), and no extension brought it, the run ends before anything is read or called, with exit
  code 2 and its name; the question that finds it cannot run it. To get on, rename or drop what was added, on both
  copies, and run again. To get on, rename or drop what was added, on both copies, and run again. A cast from a
  number, a time or a row to text that somebody has added no longer runs either: the tool reads such values as they
  are; its routines are then left out where the cast can run in them. A function of another name added there is a
  reason to leave out what calls it.
- **Added 2026-12-31, safety: PostgreSQL, `crosstab` of the extension `tablefunc` is not seen when it is reached without its
  name before a parenthesis.** `crosstab(text)` runs the query it is handed. Called as `crosstab('SELECT ...')` the routine is
  left out; written as `('SELECT ...'::text).crosstab`, `(s.x).crosstab`, or through an operator of your own made with
  `FUNCTION = crosstab`, the routine was called and the query ran, with a function of the application in it that wrote a file
  on the server. The run ended with `CANNOT TELL` and exit code 2, not as clean (reproduced with 0.4.1 on PostgreSQL 17).
  Before a run search the texts of your routines and views for `.crosstab`, look in `pg_operator` for operators whose
  `oprcode` is `crosstab`, and leave the routines that use them out.
  **Repaired in 0.4.2:** a routine that runs a text given to it counts on these ways too, and what uses it is left
  out.
- **Added 2026-12-31, safety: PostgreSQL, a function that belongs to an extension is trusted when it is declared `IMMUTABLE`
  or `STABLE`, also when somebody has rewritten or added it.** After `CREATE OR REPLACE FUNCTION` over a function of an
  extension it still belongs to the extension, whatever its new text does. The same trust reaches a function of your own made
  part of one with `ALTER EXTENSION ... ADD FUNCTION`, when a cast calls it. In both cases a routine that uses it was called,
  the function wrote a file on the server, and the run ended "Clean for sign-off", exit code 0 (reproduced with 0.4.1 on
  PostgreSQL 17; the same functions outside an extension are seen). The text alone does not show everything: when a
  parameter of such a function has a `DEFAULT` that calls a function of yours, that one runs too, though the text of the
  extension's function only returns a number (reproduced in the same way). Before a run look at the functions of
  extensions that are
  written in a language you can read: `SELECT p.oid::regprocedure, l.lanname, pg_get_expr(p.proargdefaults, 0) FROM pg_proc p JOIN
  pg_language l ON l.oid = p.prolang JOIN pg_depend d ON d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND
  d.deptype = 'e' WHERE l.lanname NOT
  IN ('c', 'internal')`, and leave the routines that use those which do more than compute out with `--exclude`.
  **Repaired in 0.4.2:** only the compiled code of an extension is trusted. Its functions in SQL and PL/pgSQL are
  judged by their text, with everything that they call, also the nine of `citext` that have the name of one of
  PostgreSQL's (`replace`, `split_part`, `strpos` and others); what uses one that acts, or whose text cannot be read,
  is left out. The default of a parameter belongs to the text, also for a compiled function.
- **Added 2026-12-31, safety: PostgreSQL, a function of a schema that is not read, named like a harmless built-in, is not seen
  when it is called with a dot.** With `public.upper(app.t)` beside PostgreSQL's own `upper(text)`, a routine that writes
  `upper(x)` is left out, but one that writes `(x).upper` was called, the function wrote a file on the server, and the run
  ended "Clean for sign-off", exit code 0 (reproduced with 0.4.1 on PostgreSQL 17). Name the schemas of all your functions
  in the URL (`?schema=app,public`), or look for such functions: `SELECT p.oid::regprocedure FROM pg_proc p WHERE
  p.pronamespace <> 'pg_catalog'::regnamespace AND EXISTS (SELECT 1 FROM pg_proc b WHERE b.pronamespace =
  'pg_catalog'::regnamespace AND b.proname = p.proname)`, and leave the routines that call them out.
  **Repaired in 0.4.2:** such a function counts behind a dot as it does in a call.
- **Added 2026-12-31, safety: PostgreSQL, a function called as a field is not seen when another field follows it.** PostgreSQL
  reads `(x).f.a` as `(f(x)).a` when `f` is a function that takes the row type of `x` and returns a row. The tool takes the
  `f` there for the name of a table or a value. With `SELECT max((q).f.a) FROM app.t q` in a routine, the routine was called,
  the function wrote a file on the server, and the run ended "Clean for sign-off", exit code 0, also with `f` in a schema that
  is read (reproduced with 0.4.1 on PostgreSQL 17, on databases stated to be copies). The same outcome with an own IMPLICIT
  cast from a row type to `text`: `q.f` then calls an `f(text)` of a schema that is not read. Look for functions that take a
  row: `SELECT p.oid::regprocedure FROM pg_proc p JOIN pg_type t ON t.oid = p.proargtypes[0] WHERE p.pronargs = 1 AND
  t.typtype = 'c' AND p.pronamespace <> 'pg_catalog'::regnamespace`, and for such casts: `SELECT castsource::regtype,
  castfunc::regprocedure FROM pg_cast JOIN pg_type t ON t.oid = castsource WHERE t.typtype = 'c' AND castcontext = 'i'`.
  Leave the routines and views that use those which do more than compute out with `--exclude`.
  **Repaired in 0.4.2:** a name behind `(x).` is a call, also when another field follows. Where a row really has a
  field of that name (`(o).addr.z` with a function `addr` that must not run), the two cannot be told apart, and the
  routine or view is left out with the function's name: rename the function on both copies, or compare the routine by
  hand. **The case of the IMPLICIT cast from a row type to `text` is open in 0.4.2.**
- **Added 2026-12-31, safety: PostgreSQL, a default that a view gives its column is not followed.** After `ALTER VIEW v ALTER
  COLUMN id SET DEFAULT f()` an `INSERT` into the view that names no `id` calls `f`. With `--compare-effects` a routine with
  such an `INSERT` was called on both copies, `f` wrote a file on the server, and the run ended "Clean for sign-off", exit
  code 0 (reproduced with 0.4.1 on PostgreSQL 17; the same default on the table itself is seen, and the routine is left
  out). Look for them: `SELECT d.adrelid::regclass, pg_get_expr(d.adbin, d.adrelid) FROM pg_attrdef d JOIN pg_class c ON
  c.oid = d.adrelid WHERE c.relkind = 'v'`, and leave the routines that insert into these views out.
  **Repaired in 0.4.2:** the default is followed, also of a view under the one that the routine names.
- **Added 2026-12-30, safety: a schema with capital letters in a routine's `search_path` is taken for the one in small
  letters.** With `SET search_path = "APP", public` the server looks in `"APP"` and then in `public`, and passes over a
  schema that does not exist; the tool looks in `app`. If `app` and `public` hold a table of the same name, the tool
  judges the wrong one: in the test the table in `public` had a trigger whose code reaches outside the transaction
  (`dblink`, `nextval`), the routine was called on both copies with `--compare-effects`, and that code ran, exit code 0
  (reproduced with 0.4.1 on PostgreSQL 18). Before a run look in `pg_proc.proconfig` for a `search_path` with a name in
  double quotes that holds capitals, and leave such routines out.
  **Repaired in 0.4.2:** a routine whose `search_path` names a schema that differs from one of those read only by
  capitals is left out.
- **Added 2026-12-31, safety: PostgreSQL 14, a trigger of a partitioned table is not seen when a routine writes to the
  partition itself.** That version marks the copies of a row trigger on the partitions as internal, and the tool skips
  internal triggers. A routine with `INSERT INTO` a partition was called with `--compare-effects` although the trigger
  acts outside the database: a file was written on both servers, and the run was "Clean for sign-off", exit code 0
  (reproduced with 0.4.1 on PostgreSQL 14). An `INSERT` into the partitioned table is refused as it should be. The table
  that such a trigger writes is not compared either: with the trigger missing on the target the routine is `NO DIFFERENCE
  IN n CALLS` (the trigger itself is `ONE SIDE ONLY`, so a run over all objects is not clean), and from 14 to 17 a right
  port of the routine is `DIFFERENT EFFECTS`. Before a run on such a server look for them: `SELECT tgrelid::regclass,
  tgname FROM pg_trigger WHERE tgparentid <> 0`.
  **Repaired in 0.4.2:** these triggers are read, watched and compared as on PostgreSQL 15 and later.
- **Added 2026-12-31, safety: a function of PostgreSQL's own that a superuser has changed is taken for the original.** After
  `CREATE OR REPLACE FUNCTION pg_catalog.repeat(text, integer DEFAULT own.f())` a routine that says `repeat('a')` runs
  `own.f()`. The tool called such a routine, also without `--compare-effects`: a file was written on both servers, and
  the run was "Clean for sign-off", exit code 0 (reproduced with 0.4.1 on PostgreSQL 14 and 18). Before a run look for
  functions of PostgreSQL's own that lean on yours: `SELECT DISTINCT objid::regprocedure FROM pg_depend WHERE classid =
  'pg_proc'::regclass AND objid < 16384 AND refobjid >= 16384`. A changed body without such a dependency is not found by
  this query.
  **Repaired in 0.4.2:** where one of PostgreSQL's own functions, operators, types or relations leans on an object
  that was made later, the run ends before anything is read or called, with exit code 2 and the names. From
  PostgreSQL 14 on, a body replaced by one in SQL or PL/pgSQL is found too. What stays open: a body in `BEGIN ATOMIC`
  replaced by another one that uses PostgreSQL's own functions only, a function turned to other code in C,
  `information_schema._pg_expandarray`, and PostgreSQL 13 and older.
- **Added 2026-12-31, safety: a default that a superuser has put on a domain of PostgreSQL's own is not seen.** After
  `ALTER DOMAIN information_schema.character_data SET DEFAULT (...)` a table column of that type takes the default when an
  `INSERT` does not name the column, and the code in the default runs. When the default is or holds a text that is run
  (`query_to_xml('SELECT ...', ...)`), the catalog holds no dependency for it, and the tool does not look at it: with
  `--compare-effects` a routine with such an `INSERT` is called, the code runs on both sides, and the run can end clean
  with exit code 0 (reproduced with 0.4.1 on PostgreSQL 14 and 18). An ordinary database has no such default. To look for
  one, on both sides: `SELECT oid::regtype, typdefault FROM pg_type WHERE oid < 16384 AND typdefault IS NOT NULL;` gives
  one row on an unchanged server, `information_schema.time_stamp`. For any other domain in the answer, `ALTER DOMAIN
  ... DROP DEFAULT` on the copy removes it.
  **Repaired in 0.4.2:** the run ends before anything is read or called, with exit code 2 and the name of the type.
- **Added 2026-12-31, safety: code of the application's own that hangs on PostgreSQL's own operators and types is not
  followed.** Two ways, both reproduced with 0.4.1 from PostgreSQL to PostgreSQL: an operator made with
  `NEGATOR = OPERATOR(pg_catalog.@>)` (or another operator of PostgreSQL's) is what the server runs for `NOT (a @> b)`;
  and a `CHECK` added to a domain of `information_schema` runs at each cast to that domain. Where the function behind it
  acts outside the database, the tool called the routine all the same: a file was written on both servers, also without
  `--compare-effects`, and the run was "Clean for sign-off", exit code 0. Only a superuser or the owner of PostgreSQL's
  own objects can make either. Before a run look for them: `SELECT oid::regoperator FROM pg_operator WHERE oid < 16384
  AND (oprnegate >= 16384 OR oprcom >= 16384)`, and `SELECT conname FROM pg_constraint WHERE oid >= 16384 AND contypid
  BETWEEN 1 AND 16383`.
  **Repaired in 0.4.2:** the run ends with exit code 2, as in the entry above.
- **Added 2026-12-31, safety: an own cast from or to an array type is not followed.** With `CREATE CAST (mood[] AS text) WITH
  FUNCTION ...` a routine that turns an array into a text runs that function without naming it, for example
  `upper(array_agg(m))` over a column of the type `mood`. The tool looks for casts of the types it meets in the code, not
  for casts of their arrays: it called such routines on both copies. A write into the database was refused by the
  read-only transaction, but a function that wrote a file on the server did so on both, and the run was "Clean for
  sign-off", exit code 0 (reproduced with 0.4.1 on PostgreSQL 18, connected as a superuser). Casts whose own function
  only computes are harmless. Before a run look in `pg_cast` for casts whose function is your own and whose source or
  target type is an array, and read what the function does.
  **Repaired in 0.4.2:** casts of a type's arrays, ranges and multiranges are read like those of the type.
- **Added 2026-12-31, safety: an own cast from the row type of a partition is not followed when the routine names only the
  parent table.** In the test a partition had a row trigger with `NEW::text`, and the application had its own
  `CREATE CAST (partition AS text) WITH FUNCTION ...`. A routine that inserts into the parent runs that function. The
  tool did not see it: with `--compare-effects` it called the routine on both copies, the function took a value of a
  sequence in a schema that the run does not read, which no rollback gives back, and the run was "Clean for sign-off",
  exit code 0 (reproduced with 0.4.1 on PostgreSQL 18). A trigger on a partition that calls such code directly is seen,
  and the routine is left out. Before a run look in `pg_cast` for casts whose source type is the row type of a partition
  and whose function is your own, and leave out the routines that write to its parent table.
  **Repaired in 0.4.2:** a write to the parent counts as a use of the row types of its partitions.
- **Added 2026-12-31, safety: Oracle, an operator of the application's own inside a trigger is not followed.** An operator made
  with `CREATE OPERATOR` runs a function of the application. Where a trigger's text uses one, and the reading account has
  `DEBUG ANY PROCEDURE` on the schema but no right on the operator, the tool does not say that it knows nothing of it.
  With `--compare-effects` it called a routine whose `INSERT` fires such a trigger: the function took values of a
  sequence, in another test it sent messages through `DBMS_PIPE`, neither of which a rollback takes back, and the run was
  "Clean for sign-off", exit code 0 (reproduced with 0.4.1 from Oracle to PostgreSQL). Without `--compare-effects` the
  routine was left out. The rights that the README lists do not help when the operator's name begins or reads like one of
  Oracle's (`ORD_..`, `SEM_..`, `CTX_..`, `UTL_RAW`, `HTP`), like an index, or like the trigger itself: the tool then takes
  it for Oracle's or for the trigger, and its function ran (added the same day, seven forms reproduced with 0.4.1; as the
  owner of the schema the tool left the routine out). Before a run look in `DBA_OPERATORS` for operators of your own
  schemas, and leave out the routines that write to tables whose triggers use them.
  **Repaired in 0.4.2:** whose an operator is comes from its owner, not from its name; a name in the SQL of a trigger
  that nothing explains leaves out what fires it, and the reason names the grant that settles it (`GRANT READ ON
  SYS.DBA_OBJECTS`).
- **Added 2026-12-31, safety: Oracle, a function of your own named `ORA_IS_COLUMN_AUTHORIZED` that the reading account has no
  right on is not reported.** The tool takes the name for Oracle's own. A function that hands a column to it
  (`SELECT ORA_IS_COLUMN_AUTHORIZED(c) INTO v FROM t`) was called, Oracle ran the application's function, it sent messages
  through `DBMS_PIPE`, which no rollback takes back, and the run was "Clean for sign-off", exit code 0 (reproduced with 0.4.1
  from Oracle to PostgreSQL). With `EXECUTE` on that function, or with `DEBUG ANY PROCEDURE` on the schema as the README
  asks for, the calling function is left out. Give the account the rights of the README before a run; without them look in
  `DBA_OBJECTS` for functions of your own schemas whose name begins with `ORA_`.
  **Repaired in 0.4.2:** `DBA_OBJECTS` is asked for the name, and only where it answers that there is no such object
  is the function called; where the account cannot read that view, what names it is left out.
- **Added 2026-12-31: a routine that compares a parameter with more than 12 constants is called with 12 of them only, and
  the report does not say so.** The README names the bound (at most 12 values a parameter), the report only counts what
  was taken (`constants read from the two sources: 12`). A function with a `CASE` of 15 arms, wrong in the 14th on one
  side, was `NO DIFFERENCE IN n CALLS` and "Clean for sign-off", exit code 0; wrong in the 9th of 40 arms it was told
  (reproduced with 0.4.1 on PostgreSQL). A constant that stands in the rows of a matched column is tried all the same.
  For routines with long lists of values compare the lists by hand, or put a row for each value into the tables that
  the parameter is matched to.
  **Repaired in 0.4.2:** the other constants are tried too, after all other calls, until they have taken a few
  seconds on one side. Those left are named with their number, and the run is then not clean for sign-off.
- **Added 2026-12-31: with `--compare-effects`, a table whose statements all fail on both sides is reported as `NO DIFFERENCE`.**
  The tool makes its own statements to set off a table's triggers. A statement that fails on both sides counts as agreement
  (README), also when every one of them fails: then the entry is `NO DIFFERENCE IN n STATEMENTS` and the run "Clean for
  sign-off", exit code 0, although what the triggers write was not compared. For a routine the same case is `CANNOT
  TELL`. Only the entry's `reason` in `report.json` says it (`0 with no difference found in their effects, 13 failed on
  both sides`), `report.md` does not. It was reproduced with 0.4.1 on PostgreSQL with a trigger that is wrong
  on one side and: a text key of one to three characters (the tool's new keys have four), a `CHECK` on the form of the
  key or of a unique column, a key that is also a foreign key, a one-digit key with every value in use, a `DELETE` of
  rows that other rows refer to, a partitioned table whose key ends with the partition column (`PRIMARY KEY (id, day)`:
  the new keys fall into no partition). Search `report.json` for `0 with no difference found in their effects` and compare
  such a trigger by hand.
  **Repaired in 0.4.2:** the entry is `CANNOT TELL` with the commonest error of each side, and the run is not clean
  for sign-off. One exception: a partition whose triggers are the server's copies of those that its parent table
  compares, when the parent's statements showed no difference; both entries say so.
- **Added 2026-12-31: a difference that you accepted stays accepted when the code changes.** An entry of the acceptance file
  names the object, not the code it was accepted for. A function was accepted as different; then its body on the target
  was replaced by a wrong one, and in another run it was made `STRICT SECURITY DEFINER`: both runs were "Clean for sign-off",
  exit code 0 (reproduced with 0.4.1 on PostgreSQL 17). `--previous` told the first change (other
  results on the same calls), not the second (`STRICT SECURITY DEFINER`, the same results). Give accepted entries a short
  life (`until`), and compare the definitions of the accepted objects yourself before you rely on an earlier acceptance.
  **Repaired in 0.4.2:** `--write-acceptance` puts a `fingerprint` of the code of both sides into each entry; when
  that code changes, the entry no longer fits and the object counts again. Entries written by an earlier version hold
  none: they accept as before, and one line of the report says how many they are.
- **Added 2026-12-31: three more ways to a "Clean for sign-off" over code that was never tried** (each reproduced with
  0.4.1 on PostgreSQL 17, exit code 0, with a port that was wrong there). (1) A function that does not compare the parameter
  itself: with `v := upper(p)`, or in `substr(p, 1, 3) = 'C17'`, at most 12 constants are tried too, and with
  `p = ANY(ARRAY['C01', ...])` none. (2) Two parameters that must hold two certain values at the same time
  (`p = 'A12' AND q = 'B12'`): each value is tried, the pair only while the lists are short (found with 5, not with 12). (3) A
  trigger whose own `RAISE` refuses every statement of the tool, because a row in another table is missing: what stands
  behind the `RAISE` never ran, and the entry reads `NO DIFFERENCE IN n STATEMENTS`. The same with a partition that takes none
  of the tool's new keys. For (3) search `report.json` for `0 with no difference found in their effects`; for (1) and (2)
  call such a routine by hand with the values of its text.
  **Repaired in 0.4.2:** (1) every literal of the two texts is tried as the value of each parameter that can take it,
  whatever the text does with it, within the limits of the entry on more than 12 constants; those left are named and
  the run is not clean. (3) a table and event of which every statement was refused is `CANNOT TELL`, and the run is
  not clean until an entry accepts it; a partition counts as compared by its parent only when a statement that both
  sides took changed rows in it. **(2) is open in 0.4.2:** each value is tried, the pair only while the lists are
  short, and no line says so. Call such a routine by hand with the pairs of its text.
- **Added 2026-12-31: Oracle, with `--compare-effects` a change made through a LOB locator is not seen.** A routine that reads
  a table's CLOB with `SELECT .. INTO .. FOR UPDATE` and changes it with `DBMS_LOB.WRITEAPPEND` has no `UPDATE` in its
  text, and the tool does not compare that table. A port that forgot the change of the CLOB was `NO DIFFERENCE IN n
  CALLS` and "Clean for sign-off", exit code 0; a right port, on a table that carries a materialized view log, was
  reported as `DIFFERENT EFFECTS` (both reproduced with 0.4.1 from Oracle to PostgreSQL). `WRITE`, `APPEND`, `COPY`,
  `ERASE`, `TRIM`, `CONVERTTOCLOB` and `CONVERTTOBLOB` change a LOB in the same way; they were not tried. The JSON
  types write into a LOB as well (`j.TO_CLOB(c)`, `j.TO_BLOB(b)`, `j.GET_CLOB(key, c)`, `j.GET_BLOB(key, b)`): a function that
  changes a table's CLOB with `j.TO_CLOB(c)` or `j.GET_CLOB(key, c)` was called, also without `--compare-effects`
  (reproduced with 0.4.1). The same false "Clean for sign-off", exit code 0, when the locator is fetched or handed on in a
  way that is easy to miss (ten forms reproduced on the same day, as the owner of the schema): by a procedure or function
  of a package with an `OUT` or `IN OUT NOCOPY CLOB` parameter, by a JSON object in a package variable or in a collection,
  behind conditional compilation (`$IF`). Search the source for `DBMS_LOB.` and for these methods with a LOB as an
  argument, and compare the tables of these routines by hand.
  **Repaired in 0.4.2:** a routine is left out when it, or what it calls, takes a LOB from a table, changes or locks
  rows, and hands a LOB to a routine of Oracle's that may write into it. Which ones may is asked of `ALL_ARGUMENTS`:
  the writers of `DBMS_LOB`, `OPEN` and `CLOSE`, and the methods of the JSON types with a LOB as an argument. A
  routine that only reads LOBs, or builds one of its own and stores it, is compared.
- **Added 2026-12-31, safety: Oracle, three more places where a trigger on a table of the server's own, or of another
  edition, is not read.** With `--compare-effects` the tool called a routine that writes the table below; the trigger's
  code ran, what it did outside the transaction stayed (in the test, messages in a pipe), and the run was "Clean for
  sign-off", exit code 0 (each reproduced with 0.4.1 from Oracle to PostgreSQL). (1) The table has an IVF vector index
  that belongs to another schema, and a trigger there hangs on the index's own table `VECTOR$..`. (2) The table has a
  crossedition trigger that was created in a child edition: it also fires for a session in the parent edition, whose
  views do not list it. (3) `DBMS_GOLDENGATE_ADM.ADD_AUTO_CDR` made a table `DT$_..` beside the table, and a trigger
  hangs on that. Before a run look for them with an account that may read the `DBA_` views: `SELECT owner,
  trigger_name, table_owner, table_name FROM DBA_TRIGGERS_AE WHERE crossedition <> 'NO' OR table_name LIKE 'VECTOR$%' OR
  table_name LIKE 'DT$%'`, and leave out the routines that write to their tables.
  **Repaired in 0.4.2:** these tables and triggers are looked for, and what writes the table is left out. Where the
  account cannot see them, the reason names the grant; in a database with more than one edition that is `GRANT READ
  ON SYS.DBA_SOURCE_AE`, without which nothing that writes a table of another owner's schema is called. The journal
  `SYS_RESERVJRNL_..` of a table with a `RESERVABLE` column is treated in the same way: a view log on it with a
  trigger ran in 0.4.1.
- **Added 2026-12-31, safety: Oracle, more code that the tool does not see and runs** (each reproduced with 0.4.1 from
  Oracle to PostgreSQL, with `--compare-effects`, as the owner of the schema and, where nothing else is said, also with the
  rights that the README lists; the code sent messages through `DBMS_PIPE`, which no rollback takes back; "Clean for
  sign-off", exit code 0, except for the path table in (2), the reservable column in (3), (6), (7) and (8), where the run
  told a difference for another reason).
  (1) A function reads an analytic view, a hierarchy or a property graph, and the view below calls a function of the
  application. (2) An index on a function of the application stands on the storage table of a nested table, or on the
  path table of an XML index: an `INSERT` into the main table runs it. (3) Beside a materialized view log with a trigger,
  the table has a child partitioned by reference, a reservable column or a vector index: the log was then not
  looked at. The same for a child partitioned by reference that the account has no right on. (4) An XQuery reads a view
  through an address (`oradb:/SCHEMA/VIEW`), in six spellings (tried as the owner only).
  (5) A package has the name of its schema: a call written `"S"."F"` goes to the package's function `F`, the tool
  read the function `F` that stands alone (acted as the owner only). The same with a **public** synonym that has the name
  of the schema and leads to a package of the application, when `F` writes data (acted with every set of rights
  tried). (6) An `UPDATE` or `DELETE` over a query behind a word that ends in
  `KEY`, `FOR` or `FUNCTION`, such as `FORALL i IN 1..KEY UPDATE (SELECT c, a FROM t) SET ..`: the table is not taken as
  written, and its trigger ran.
  (7) A stylesheet that stands in a table and reads a view with `document('/oradb/..')`, and the same `document` with an
  address that is put together in `EXISTSNODE`, `EXTRACT` or `EXTRACTVALUE`. (8) The same, with an address that is put
  together, in the functions that change XML: `UPDATEXML`, `DELETEXML`, `INSERTCHILDXML`, `APPENDCHILDXML` and
  `INSERTXMLBEFORE`, and in the third argument, the child's path, of `INSERTCHILDXMLBEFORE` and
  `INSERTCHILDXMLAFTER`. (9) An address in `XMLQUERY` with a letter written as a character reference (`or&#97;db:`),
  also in a
  text quoted as `q'[...]'`. (10) In the body of an object type, `X.EXTRACT(..)` with an address that is put together, where
  `X` is an attribute inherited from the supertype and a function `X` stands alone in the same schema: the tool takes the
  attribute for that function (tried as the owner only). Before a run search the source for these
  forms, and leave out the routines that use them.
  **Repaired in 0.4.2:** (1), (2) and (3) are looked for, and where the account cannot see them the reason names the
  grant; (4), (7), (8), (9) and (10) whatever runs a stylesheet, or an XQuery or XPath that is not one plain text, is
  left out, in the body of a type also where a unit of the application has the attribute's name; (5) such a name is
  ambiguous, also when a public synonym has it, and the routine is left out; (6) the table is taken as written.
- **Added 2026-12-31, safety: Oracle, what hangs on a materialized view log runs without being read.** An `INSERT` into a table
  with a materialized view log makes the server write the log as well. If the log carries a trigger, or an index on an
  own function, that code runs too, and the tool does not look there. With `--compare-effects` it called such a routine:
  the code took values of a sequence on the source, which no rollback gives back, the report named no sequence, and the
  run was "Clean for sign-off", exit code 0 (reproduced with 0.4.1 from Oracle to PostgreSQL). Code there that commits
  was stopped by the session's own setting (ORA-00034) and reported as `ERROR ON ONE SIDE`. The same holds for other tables
  that the server writes by itself: the log `USLOG$_..` of an updatable materialized view, the tables `VECTOR$..` of an
  IVF vector index, and a child table partitioned by reference, whose rows move with the row of the parent (an index on
  an own function; all three reproduced with 0.4.1: messages were sent, exit code 0). Before a run look in
  `ALL_MVIEW_LOGS` for the log tables and in `ALL_TRIGGERS` and `ALL_IND_EXPRESSIONS` for what is built on them, and
  leave out the routines that write to their master tables.
  **Repaired in 0.4.2:** the tables that the server writes by itself are read with their triggers and indexes, also
  those of a materialized view that is refreshed `ON STATEMENT`. What the account cannot see of them leaves the
  routine out, and the reason names the grant. Open: an account that sees neither such a view nor `DBA_MVIEWS` is not
  told of it.
- **Added 2026-12-30: a difference that shows only in another session time zone is not found by one run.** The tool sets
  the session's time zone to UTC on both sides unless `--time-zone` names another. A view and a function with
  `(ts AT TIME ZONE 'UTC')::date` on the source and `ts::date` on the target agree there: "Clean for sign-off", exit
  code 0. With `--time-zone America/New_York` both are reported as different (reproduced with 0.4.1 on PostgreSQL 18).
  Many clients set the zone of the machine they run on. If the code holds times with a time zone, run the tool a second
  time with the zone that your application's sessions use. **Open in 0.4.2.**
- **Added 2026-12-30: Oracle, a parameter of a PL/SQL type with a limited range is judged the wrong way round.** For a
  parameter declared `NATURAL`, `POSITIVE`, `SIGNTYPE` or an own subtype with `RANGE`, PL/SQL refuses a value outside
  the range (ORA-06502), while a call from SQL lets it in. The tool calls from SQL. So a port that refuses such values,
  as the application's PL/SQL does, is reported with `ERROR ON ONE SIDE`, and a port that forgot the check gets
  `NO DIFFERENCE`, "Clean for sign-off", exit code 0 (reproduced with 0.4.1, Oracle to PostgreSQL). Search
  `ALL_ARGUMENTS` (`TYPE_NAME`, `PLS_TYPE`) and the texts for these types, and call such routines by hand with values
  outside the range, on Oracle from a PL/SQL block. **Open in 0.4.2.**
- **Added 2026-12-30: a sequence outside the compared schemas moves without being told.** With `--compare-effects` a
  rollback does not move a sequence back, and the report lists the sequences that moved. That list holds only sequences
  of the schemas that are compared. In the test a routine of the compared schema inserted a row into a table whose
  default takes `nextval` from a sequence in another schema: the sequence moved on both copies, the report said
  "Sequences that moved (0)" and "Clean for sign-off", exit code 0 (reproduced with 0.4.1 on PostgreSQL 18). With the
  sequence in the compared schema it is listed. If the copies are used again after a run, compare
  `SELECT schemaname, sequencename, last_value FROM pg_sequences` from before and after it. **Open in 0.4.2.**
- **Added 2026-12-30: a sequence that stands behind the rows of its table is not told.** When rows are loaded with their
  keys and `setval` is forgotten afterwards, the application's first `INSERT` on the target fails with a duplicate key.
  The run is "Clean for sign-off", exit code 0, with and without `--compare-effects` (reproduced with 0.4.1 on
  PostgreSQL 18, a `serial` and an identity column). After every data load compare, for each such column,
  `SELECT last_value FROM` its sequence (`pg_get_serial_sequence('schema.table', 'column')` gives the name) with
  `SELECT max(column)` of the table. **Open in 0.4.2.**
- **Added 2026-12-30: code that only a few rows of a large table reach is often not reached, and the report does not
  say so.** A routine gets at most some dozens of calls. In the test three functions read one row of a table with 3,000
  rows, and three of these rows led to an exception handler (a text that is no number, a division by zero) or to an
  `IF` on a status. All three handled these rows wrongly on the target: `NO DIFFERENCE`, "Clean for sign-off", exit
  code 0 (reproduced with 0.4.1 on PostgreSQL 18; seen from Oracle, too). For routines with handlers or rare states,
  find such rows with a query and call the routine for them by hand on both sides. **Open in 0.4.2.**
- **Added 2026-12-30: with `--compare-effects`, a PostgreSQL trigger that runs only at `COMMIT` is never run, and the
  report does not say so.** Every call is rolled back, so a constraint trigger that is `DEFERRABLE INITIALLY DEFERRED`
  does nothing in it. In the test it added 1 to a table on the source and 7 on the target, and in a second test it raised
  an error on the target only: `NO DIFFERENCE`, "Clean for sign-off", exit code 0. The same trigger declared
  `INITIALLY IMMEDIATE` was reported as different. Reproduced with 0.4.1 between PostgreSQL 17 databases. Look for such
  triggers with `SELECT tgrelid::regclass, tgname FROM pg_trigger WHERE tginitdeferred AND NOT tgisinternal`, and check
  them by hand. **Open in 0.4.2.**

- **Added 2026-12-28: a run that compared nothing was called clean, with exit code 0**, for example when the URL
  names a schema without objects, or the account sees none, or when there were only empty tables or only objects that
  `CANNOT TELL`. **Repaired in 0.4.1:** not clean, exit code 2.
- **Added 2026-12-28: one database on both sides was compared with itself**, and clean. **Repaired in 0.4.1:** the
  run stops with exit code 2 when the same schema is read on both sides. Two schemas of one database are compared.
- **Added 2026-12-28: with `--compare-effects`, on PostgreSQL, a change made by `EXECUTE('...')` without a blank, or in
  a table named like a word of SQL (`statement`, `first`, `row`, `values`), was not seen**, and the report could say
  that nothing differs. **Repaired in 0.4.1.**
- **Added 2026-12-28: a rule that depends on who asks is not seen when the port lost it.** A view or function that
  branches on `USER`, a role or a session's setting returns, for the one account the tool connects with, one branch
  only. If the port lost the other branch, the verdict is still SAME or NO DIFFERENCE. Look for `USER`, `SYS_CONTEXT`
  and `current_user` in the texts, and check these objects by hand with several accounts. **Open in 0.4.2.**
- **Added 2026-12-28: a cursor that fails while its rows are read can end the run** with an unexpected error and exit
  code 2 (PostgreSQL to PostgreSQL, with `--compare-effects`). No report is written; leave the function out with
  `--exclude`. **Open in 0.4.2.**

- **"Clean for sign-off" and exit code 0 ignore tables whose rows differ, and the objects left out.** A view or
  routine that was left out (its table's rows differ, it is invalid on one side, it exists on one side only)
  does not make a run unclean. Read the list of objects left out and the rows section before you sign off. **Since 0.4.1**
  the first sentence of the sign-off summary and the last line on the screen give the number of the objects left out.
  **Open in 0.4.2.**
- **One call that is not repeatable hides a function's other differences.** If a single call returns another
  value on its second read (a clock, for instance), every differing value of that function is dropped and the
  verdict is UNDEFINED ON THIS DATA, exit code 0. **Open in 0.4.2.**
- **A time limit reached on one side only is not counted as a difference**, and the calls not made after the
  stop are not named in the verdict. Calls that fail on both sides count as agreeing calls, also when every
  call fails. **Open in 0.4.2.**
- **Parameters the tool has no values for are passed NULL in every call**, and the verdict still reads NO
  DIFFERENCE IN n CALLS: Oracle RAW, INTERVAL, XMLTYPE and object types; PostgreSQL bytea, time, inet, ranges
  and composite types. The same words are printed when every call returned NULL, or one constant. **Open in 0.4.2.**
- **Procedures compared by their effects:** the key of an updated or deleted row is not compared when it is an
  identity column. Updating another row with the same other values shows no difference. **Open in 0.4.2.**
- **Oracle TIMESTAMP WITH TIME ZONE is compared at the wrong instant.** A value that lost its offset in the
  migration can read SAME, and a correct one DIFFERENT. **Open in 0.4.2.**
- **An acceptance entry for named columns also accepts differences in other columns** of the same view. A
  mapping-file entry can be overwritten by a pair of the same name and vanish from the report. Two names that
  differ only by case are taken for one. **Open in 0.4.2.**
- **A PostgreSQL schema that holds only functions is not read by default.** Name your schemas in the URL.
  **Open in 0.4.2.**
- **A view whose number of columns differs between the sides, and that also has a value that changes between
  reads, ends UNDEFINED ON THIS DATA** with exit code 0, not SHAPE. **Open in 0.4.2.**
- **`--call-timeout 0` means no time limit**, without a message; the stop after three time limits then never
  comes. **Open in 0.4.2.**

## It can leave out what could be compared

- **Added 2026-12-31, new in 0.4.2: PostgreSQL, the script of implicit casts to text.** Many databases that came from
  PostgreSQL 8.2 or older hold functions `pg_catalog.text(integer)`, `pg_catalog.text(bigint)` and so on, each with a
  `CREATE CAST .. AS IMPLICIT`. Any comparison may run them, and nobody has read them: 0.4.2 leaves out every routine and
  view of such a database, or ends before it reads anything, both with exit code 2. 0.4.1 compared it. **What to do:** on
  both copies replace each cast: `DROP CAST (integer AS text); CREATE CAST (integer AS text) WITH INOUT AS IMPLICIT;`, the
  other types alike. The text is the same, and no function runs. If the cast to text of `oid` is among them, drop its
  function `pg_catalog.text(oid)` too. **Open in 0.4.2.**
- **Added 2026-12-31, new in 0.4.2: Oracle, the old outer join on a table that has the name of its schema.** With a table
  `SALES` in the schema `SALES`, a routine or a view that writes `SALES.C (+)` is left out: the tool takes this for a call of
  a unit `C`, and says so in the reason. 0.4.1 compared it. Written with `LEFT JOIN`, it is compared.
  **Open in 0.4.2.**

## It can take hours, or seem to hang

- Added 2026-12-30, new in 0.4.1 (0.4.0 does not have it): **PostgreSQL code with a long name in letters outside ASCII**
  (Cyrillic or Greek, for example). When a function's text holds one word with more than about 20 such letters, the
  reading of the texts takes twice as long for each further letter: one small function that names a table of 21 letters
  took 13 seconds, 24 letters two minutes, and with 26 to 31 letters (31 is the longest Cyrillic name PostgreSQL keeps)
  the run was stopped without a result. It also happens without the two options `--source-is-a-copy` and
  `--target-is-a-copy`, and `--exclude` and `--objects` do not avoid it, since all texts are read first. No wrong
  verdict comes from it: the run gives none. Short names, and such letters in comments and quoted texts, are not
  affected, nor is Oracle code. Until it is repaired, shorten such names on both copies. **Open in 0.4.2.**
- Added 2026-12-30, new in 0.4.1 (0.4.0 does not have it): **a PostgreSQL escape string with a long line of dashes
  directly behind it**, for example `v := E'a\t' ----------------------------------------`. The time to read the text
  doubles with every one or two further dashes: with 30 dashes a run of one small function took 3 seconds, with 40 it
  took 21, and with 60 it had not ended after two minutes. It also happens without the two options
  `--source-is-a-copy` and `--target-is-a-copy`. No wrong verdict comes from it: the run gives none. An ordinary string
  (`'a'`) is not affected, nor are dashes on a line of their own. Until it is repaired, shorten such lines of dashes on
  both copies. **Open in 0.4.2.**

## Secrets and files

- A password in the connection URL is accepted, although the README says it is never taken from there; and a
  mistyped URL is printed whole, password included. Give passwords through the environment variables only.
  **Repaired in 0.4.1** but for the first part: the password is still taken from a correct URL, and is not shown.
- Added 2026-12-28: a URL or another text with a password given to any other option, or behind a misspelled one, was
  printed, stored in `report.json` (`--only`) or used as a folder's name (`--out`). **Repaired in 0.4.1.** What is
  left: a bare password in the place of a file's name or a time zone (`--accept PASSWORD`) cannot be told from a
  name, and the message that no such file exists shows it; a password in the place of the user, the host, the database
  or the schema of a URL (`postgresql://PASSWORD@host/db`) is taken for that name, shown and stored; and other users of
  the machine can see a command line while it runs.
- The reports hold row values and call arguments (the README says so), and every file is written readable by
  all users of the machine. Set `umask 077` before a run, and keep the output folder private. **Open in 0.4.2.**
- The row fingerprints in `report.json` can be reversed by guessing for rows of few, guessable values.
  **Open in 0.4.2.**
- With `--compare-effects`: a password inside quoted dynamic SQL
  (`ALTER USER ... IDENTIFIED BY ...`) is quoted into the report. **Open in 0.4.2.**
