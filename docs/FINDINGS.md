# Findings

What was measured when real applications, held in two database engines over the same rows, had their views and
stored functions run on both, and, on the converted libraries, their procedures and triggers compared by their
effects. The applications are three open-source business applications with their demonstration data (ADempiere, Openbravo and Microsoft's AdventureWorks sample) and, for Oracle packages, four
open-source PL/SQL libraries converted by a tool (below); the runs and the checks of them are
described in [`HOW_IT_WAS_CHECKED.md`](HOW_IT_WAS_CHECKED.md), and the ADempiere figures can be reproduced with one
command ([`examples/adempiere`](../examples/adempiere/README.md)). These are not production systems: the
demonstration data leaves many views empty and many functions unexercised, so the figures are lower bounds of what
differs, on rows that someone chose for a demonstration.

## Views that return different results after a migration

A view "returns rows" when at least one side returns a row on these data; a view that returns no row on either
side tells nothing (`CANNOT TELL`) and is not counted. A view "differs" when its verdict is `DIFFERENT` (same rows
and columns, a value differs) or `SHAPE` (the row count or the column names differ, or a column type cannot hold the
same value). A change of type whose values agree (Oracle `NUMBER` against PostgreSQL `integer`) is not counted.

| application, migration | how the target's views were made | views compared | return rows | differ | share of those that return rows |
|---|---|---|---|---|---|
| ADempiere, Oracle to PostgreSQL | two sets of scripts, one per engine, maintained by hand by the project since 2006 | 178 | 132 | 23 (19 `DIFFERENT`, 4 `SHAPE`) | 17% |
| AdventureWorks, SQL Server to PostgreSQL | a port made by hand by a community project | 20 | 20 | 9 (7 `DIFFERENT`, 2 `SHAPE`) | 45% |
| Openbravo, Oracle to PostgreSQL | the project's PostgreSQL code is converted from its Oracle code by tooling, not maintained as a second script by hand | 48 | 32 | 1 (`DIFFERENT`) | 3% |

Besides these, 5 of ADempiere's views are `UNDEFINED ON THIS DATA`: a column of theirs reads the clock, so it is set
aside, and the other columns agree. They are counted neither as differing nor as agreeing.

On ADempiere, the 23 differing views rest on a few causes, each repeated across views that share an expression: an
address built with `||` from a column that is often NULL (8 views: Oracle keeps the other operand, PostgreSQL returns
NULL), a percentage computed by division (4 views: Oracle returns it to 39 significant digits, PostgreSQL to 19), a
function of the application whose two hand-written versions return NULL and `''` (3 views), and 8 views where the
two scripts simply say different things: a constant against a column (2), a lookup rewritten as a join (2), a text
constant spelt differently (`'Safety Stock'` against `'Safety Strock'`, 2), an extra filter (1) and other column names
(1). Every cause has an entry, with an example where one was recorded, in [`CAUSES.md`](CAUSES.md).

### A model's translation of the same views

In an earlier test on the same ADempiere estate and the same rows, made before sqlverify was written and with the
same method (each view run on both engines, the outputs compared), AI agents (Claude Opus, at high effort) were given
the Oracle text of each of the 178 views and both engines' table definitions, and no PostgreSQL view, result or
report; their 178 PostgreSQL translations were created beside the hand-made ones and run on the same rows. Over the
132 views that return rows and run on both engines:

| PostgreSQL views | differ from Oracle in values (same row count) | in values or row count | any difference except a change of type alone |
|---|---|---|---|
| hand-made, as the project ships them | 17 | 20 | 21 |
| translated by the model | 7 | 7 | 7 |

Every view where the model's translation differs, the hand-made one differs too. Of the model's 7, 4 are the division
digits above (the model kept PostgreSQL's division, and noted for one batch that division results may differ in the
far digits) and 3 come from the application's own hand-written PostgreSQL function that returns `''` where the Oracle
one returns NULL, which the model was told to call by name. That test called a view undefined as soon as one of its
columns read the clock, where sqlverify sets such a column aside and compares the others; two ADempiere views still
differ in the others, which is why sqlverify counts 23 hand-made views that differ where that test counted 21.

## Functions that return a different value for some call

sqlverify calls each comparable scalar function at least 40 times where its parameters allow (up to 240): with
arguments from the data, the constants its source compares with, NULL, and values chosen by type. A function
"differs" when at least one call returns different values on the two engines, or an error on one side only.

| application | functions compared | differ, default mode | differ, after the model mode |
|---|---|---|---|
| ADempiere | 47 | 17 (36%) | 22 (47%) |
| Openbravo | 112 | 53 (47%) | 67 (60%) |

"After the model mode" adds the functions for which calls proposed by AI agents reading both sources found a
difference, counting only calls whose arguments both engines can hold (numbers of at most 38 significant digits).
AdventureWorks has no function under the same name on both sides.

Many of these differences sit at the edges of the value ranges, where a migration is least likely to be tested:
dates before the calendar change of October 1582 or in the year 9999, a fraction of a day added to a date, a number
carried to 40 digits on one engine and 20 on the other. Many others rest on Oracle reading an empty string as NULL:
of the 21 Openbravo functions that the repaired verifier first found to differ, 12 differ only on calls that pass an
empty string. Whether such a call can happen in the application is for its owners to judge; the report lists every
call, so that it can be judged.

## Oracle packages after a converter's default output, before any repair

Four open-source PL/SQL libraries, the Alexandria PL/SQL utility library (BSD), OOS Utils (MIT), Logger (MIT, release
3.1.1) and plsql-commons (Apache-2.0), were installed into Oracle AI Database 26ai Free with their own install
scripts and converted to PostgreSQL 17.12 by Ora2Pg 25.0. Ora2Pg ran at its default settings except for the
connection, the schema, the PostgreSQL version (17) and `USER_GRANTS`; at those defaults it makes a schema per
package and gives a `NUMBER` without a precision the type `bigint` (its setting `DEFAULT_NUMERIC`). No routine body
was edited. Three changes were made only so that the output would load: five PL/SQL subtypes, which Ora2Pg wrote as
a `CREATE DOMAIN` on a `%TYPE` that PostgreSQL rejects, were given their base types; the package file was loaded one
package at a time, because an unbalanced parenthesis in one procedure made `psql` read the 12 packages after it as one
statement; and 10 of the 498 package-variable lines Ora2Pg writes for the server's configuration, which hold an Oracle
expression, were left out. The libraries' tables were loaded with the same 1,062 rows on both sides.

This is a converter's default output on library code with no hand repair: the point where a migration starts, not
what a finished one delivers.

| | version 0.2.0 | version 0.3.0 |
|---|---|---|
| public package functions in Oracle's catalog | 368 (and 29 more declared in 3 package specifications that do not compile on this Oracle) | the same |
| of them, with a counterpart on PostgreSQL after the conversion (same name, same number of parameters) | 176 | the same |
| compared by sqlverify (the others are left out with the reason: they change data, run dynamic SQL, reach Oracle-supplied code not known to change no data, ...) | 122 | 125: 122 called from SQL, and 3 table functions compared by their rows, which 0.2.0 left out |
| of the compared, return a different value or fail on one side only for at least one call | 101: 28 return a different value (`DIFFERENT`) and 73 fail on one side only (`ERROR ON ONE SIDE`: 69 on PostgreSQL, 4 on Oracle) | 106: 30 return a different value (`DIFFERENT`) and 76 fail on one side only (`ERROR ON ONE SIDE`: 71 on PostgreSQL, 4 on Oracle, 1 on Oracle in some calls and on PostgreSQL in others) |
| of the compared, show no difference in the calls made | 19 | 19 |
| of the compared, cannot be told | 2 | 0 |

The first column holds the counts of version 0.2.0, the second those of version 0.3.0, run by its final build without
the two options (137 seconds, at most 154 MB of resident memory). An earlier build of 0.2.0 reported 94 differing, 6 undefined and 3 that could not be told; the
checks described below found that "undefined" hid functions that fail on one side on every call, and 0.2.0 reports
those as failing. Version 0.3.0 calls each function with more values (text at the sizes its source declares, numbers
at its declared scales). Of its 122 functions called from SQL, 103 differ (30 `DIFFERENT`, 73 `ERROR ON ONE SIDE`), 19
show no difference and none cannot be told, against 101, 19 and 2 in 0.2.0; these are counts, and which function
moved was not traced. The 3 table functions fail on PostgreSQL at the converted code's `RETURN NEXT` ("malformed
array literal").

Version 0.3.0 also gives every numeric parameter numbers at the edges of the engines' number types (the largest number
Oracle's `NUMBER` holds, 1E125, 1E-130, ...) and numbers of 20 and 30 decimals. On this estate none of those calls was
made: Ora2Pg made every `NUMBER` parameter a `bigint`, which takes neither a fraction nor a number beyond its range, so
each such call is listed as not made (`not_fit`), 1,332 of them for the numbers at the edges alone; no function is
flagged `differs_only_at_number_edges`, and the counts are those of the build before these values. Calls not made
because an argument does not fit: 2,713 (1,145 before these values). Each source of values making calls of its own
(the README's How functions are called) gave one function a call that the shared bound had cut off:
`xlsx_builder_pkg.orafmt2excel('é' x 501)`, 1,002 bytes for a size of 1,000 declared in bytes, fails on Oracle with
ORA-06502 and returns on PostgreSQL; it differed already (with an empty string) and differs now in both ways.

An independent checker, barred from the tool's source, re-ran 96 of the reported differences in each engine's own
client: 84 were confirmed, 0 were not, and 12 were in doubt (8 of them differ only when an empty string is passed;
the other 4 were faults of the tool, since fixed). Three examples of the commonest causes:

- **A `NUMBER` parameter became `bigint`.** A fraction cannot be passed to the PostgreSQL function at all, and an
  extreme value overflows: a function of the GIS package returns a value on Oracle for -9223372036854775808 and fails
  on PostgreSQL with "bigint out of range". sqlverify noted 57 such narrowed parameters in 0.2.0 and 60 in this
  version (which also compares the table functions), every one of them `NUMBER` to `bigint`.
- **The empty string.** Oracle reads `''` as NULL; PostgreSQL does not. Called with `''`, a string-checking function
  returns NULL on Oracle and TRUE on PostgreSQL; called with `'a@'`, a function that takes the domain of an e-mail
  address returns NULL on Oracle and `''` on PostgreSQL.
- **A built-in routine converted into one that behaves otherwise.** Called with `'<b>no</b>'` and `'b'`, a function
  that reads the value of an XML tag returns `'no'` on Oracle and fails on PostgreSQL inside its converted `substr`.

How the 101 of version 0.2.0 divide, as far as its report records it (a function is counted under each kind its
calls show):

- Of the 73 that fail on one side only: in 37 the converted code calls a function or an operator that does not exist
  on PostgreSQL with those argument types; in 9 it calls an Oracle-supplied package for which the target has no
  schema; in 8 it uses a type the conversion did not create; in 6 it names a table that is not in the statement; the
  rest are single cases. 4 fail on Oracle and not on PostgreSQL.
- Of the 28 that return a different value: 8 differ, in the calls made, only when an empty string is passed.
- sqlverify names a cause for 24 of the 101: the empty string read as NULL for 17, the joining of text with NULL
  for 7, an integer parameter that refuses a decimal for 3, the digits of a division for 1 (a function can have
  more than one). The other 77 have no named cause: the error text or the two values are the evidence.

In version 0.3.0 the 106 divide the same way, read from the PostgreSQL error class of each call: of the 76 that fail
on one side only, 37 call a function or an operator that does not exist with those argument types, 9 name a
schema the target does not have (in 8 an Oracle-supplied package: `dbms_random`, `utl_encode`, `utl_i18n`,
`utl_url`), 8 use a type the conversion did not create and 6 name a
table that is not in the statement; the 3 table functions are among the rest. 4 fail on Oracle only (four functions of
the date package), and 1, a table function, fails on Oracle in some calls and on PostgreSQL in others. Of
the 30 that return a different value, 7 differ only when an empty string is passed (8 before the call above). The named causes are those of
0.2.0: 24 of the 106, the empty string read as NULL for 17, the joining of text with NULL for 7, an integer
parameter that refuses a decimal for 3, the digits of a division for 1.

To reproduce, in outline: install the four libraries into Oracle Database Free with their own install scripts;
run Ora2Pg 25.0 against that schema at its default settings (with the connection, the schema and `PG_VERSION 17`),
make the three loading changes above, and load its output into PostgreSQL 17; copy or load the same rows on both
sides; then run `sqlverify` with the Oracle schema as the source and the PostgreSQL database as the target (the
packages' schemas are found from the target; no mapping file is needed). Since 0.4.1 the options `--source-is-a-copy`
and `--target-is-a-copy` are needed too.

## Procedures and triggers by their effects, on the same libraries

The same four libraries, the same conversion and the same rows, run by version 0.3.0 with both options
(`--compare-effects --source-is-a-copy`): procedures, functions that change data and triggers are called, or have
their statements run, on both sides, each call in a transaction that is rolled back. Again this is a converter's
default output on library code with no hand repair. And it exercises the comparison by effects thinly: none of the
compared procedures writes a table or hands back a value (none has an OUT parameter); 12 of them set package
variables, which the tool does not compare; so for every procedure only whether a call raised an error, and on which
side, could be compared, and no procedure could be `NO DIFFERENCE IN n CALLS` (compared by its effects) or
`DIFFERENT EFFECTS`.

| | count |
|---|---|
| public procedures in Oracle's catalog | 249 (and 10 more declared in the 3 package specifications that do not compile) |
| compared | 26; of the other 223, 162 have no counterpart on PostgreSQL, 43 are in a package whose body does not compile on Oracle, 15 are never called (they reach a COMMIT, an autonomous transaction, dynamic SQL, or Oracle-supplied code that acts outside the database, such as `DBMS_PIPE` or `UTL_FILE`, or is not known to change no data), and 3 are overloads that cannot be paired without doubt |
| fail on one side only for at least one call (`ERROR ON ONE SIDE`) | 12 |
| only errors could be compared, and none was raised on one side only (`NO ERROR ON ONE SIDE IN n CALLS`) | 6 |
| cannot be told: every call failed on both sides | 8 |
| tables and events with triggers | 2, both `ONE SIDE ONLY`: Logger's trigger on `logger_logs_apex_items` fires on insert and update on Oracle; its PostgreSQL version failed to load (conditional compilation), and the table holds no row, so no statement was run |
| calls made, over the 26 procedures | 1,166: 475 completed on both sides, 550 failed on both, 114 failed on PostgreSQL only and 27 on Oracle only; 858 more were not made, an argument not fitting a parameter (612 of them numbers at the edges of the number types and 134 numbers inside ranges, at a scale or with long decimals, which the `bigint` parameters the conversion made do not take) |
| tables changed, sequences moved | none: the tool's own check, and a hash of every table and sequence of both sides before and after the runs |

These are the counts of version 0.3.0, from its final build: each source of values makes calls of its own, so a
procedure gets up to 100 calls where it got 40. The run, the functions included, took 192 seconds (at most 164 MB of
resident memory) and printed:

```text
sqlverify: 125 functions, 26 procedures, 2 triggers compared; 120 differ (25 with a named cause; 8 only with an empty string); 0 undefined on this data, 8 cannot tell; 692 left out; exit code 1; reports in ...
```

The functions' verdicts are those of the run without the options; the 120 that differ are the 106 functions, the 12
procedures and the 2 trigger entries; the 8 that differ only with an empty string are 7 functions and the procedure
`pdf_builder_pkg.put_txt` (below). The 2 tables and events hold no row, so no statement was run, the statements over
several rows and at the edges of the number types among them.

How the 12 procedures that fail on one side divide:

- 4 fail on PostgreSQL on every call: the converter keeps a package variable in a setting and writes
  `set_config('pkg.var', p_value, false)` with a number or a boolean, and PostgreSQL's `set_config` takes text.
  `amazon_aws_auth_pkg.set_gmt_offset(NULL)`: Oracle completes; PostgreSQL fails with "function set_config(unknown,
  bigint, boolean) does not exist".
- 4 fail on Oracle only, with ORA-06502 (character string buffer too small), for a text longer than the `VARCHAR2`
  the procedure assigns it to; the port keeps the text in a setting without a size. In 3 of them a text of one-byte
  characters one longer than the size fails too. In the fourth, `icalendar_util_pkg.set_prodid`, only multi-byte text
  fails: the body is `m_prodid := substr(p_prodid, 1, 2000)` into a `VARCHAR2(2000)`; `substr` counts characters and
  the variable holds bytes, so `set_prodid('é' x 1001)` (1,001 characters, 2,002 bytes) fails on Oracle and completes
  on PostgreSQL, while 2,001 or 32,767 one-byte characters agree. Its entry names the cause
  `oracle-byte-length-multibyte-text` ([`CAUSES.md`](CAUSES.md)), the only named cause among the procedures.
- 3 fail on Oracle only because the server closes the connection, twice, in a new session the second time (ORA-00600,
  an internal error): `xml_builder_pkg.document_comment('a' x 32767)`, and likewise `tag_begin` and `tag_end` with a
  text of 32,767 characters, each of which appends its text to a package variable; PostgreSQL completes. Shorter
  texts (4,000 and 4,001 characters) agree.
- 1 fails on PostgreSQL only: `pdf_builder_pkg.put_txt(1, 1, '')`, where the converted code casts a `bigint` to
  `bytea`; Oracle reads `''` as NULL. Of its other calls, 2 complete on both sides and 49 fail on both.

The 6 `NO ERROR ON ONE SIDE` entries say that only errors were compared; the reasons of 3 of them name the package
variables they set or read that only another routine sets, and 2 are test procedures without parameters, called
once. The 8 `CANNOT TELL` entries fail on both sides on every call, for other reasons on each side: on Oracle, the
commonest error of 6 procedures of the PDF builder is ORA-06502 in `UTL_RAW`, and of 2 of the XLSX builder ORA-01403
(no data found), as a routine of a document builder fails before a document is opened, and each routine is called in
a fresh session state; on PostgreSQL the commonest error of 7 of them is a call of a routine that does not exist with
those argument types, and of the eighth an ambiguous call. Since errors are compared only by whether one is raised,
two different failures agree, and the entry cannot be told.

## Upgrades: three open-source PostgreSQL libraries on 16, 17 and 18

Version 0.4.0 was run on Pagila 3.1.0, temporal_tables (nearform) and pgmq's SQL-only install, each installed from
its own scripts, no routine body edited, into PostgreSQL 16.16, 17.12 and 18.7: 2 schemas, 32 tables and 1
partitioned parent, 46,602 rows, 7 views, 1 materialized view, 89 functions, 1 aggregate, 17 triggers. On each of
the three pairs of versions, with and without `--compare-effects --source-is-a-copy`, the tool reported 0
differences. Two things found along the way are worth a reader's time; neither is in the tool's reports.

- **Pagila's current head does not install on 16 or 17.** It needs PostgreSQL 18 and pgvector: on 16, 323 of its
  statements fail. The 3.1.0 release installs on all three with 0 failures, and that release was used.
- **A pgmq trigger function differs between 16 and 17.** `pgmq.notify_queue_listeners` subtracts timestamps; with an
  infinite timestamp it fails on 16 ("cannot subtract infinite timestamps") and works on 17 and 18. The independent
  checker found it with calls of its own. The tool cannot reach it: a trigger function is compared only through the
  triggers that use it, and no trigger uses this one until pgmq creates one at run time, so the function is listed
  as compared nowhere.

The checker examined an earlier build of 0.4.0, which also reported 0 differences on this estate. It took 31
entries reported with no difference (7 views, 16 functions, 8 trigger entries) and ran
about 150 statements of its own, chosen from the code, on 16, 17 and 18: none differed. With or without the options,
27 of the 89 functions are never called, because they run dynamic SQL (pgmq builds its table names at run time); what they do
is not compared. How the runs were checked, and the faults found in the builds on the way, are in
[`HOW_IT_WAS_CHECKED.md`](HOW_IT_WAS_CHECKED.md).

## Sampling a function's inputs cannot certify that it is the same

The functions were checked three times by checkers independent of the tool, each making calls of its own:

| who called the functions | calls per function | of the functions reported with no difference, found to differ |
|---|---|---|
| the first independent checker | about 24 | 7 of 60 (6, and 1 more when NULL and `''` count as different) |
| the second independent checker, reading each function's source, after the tool was made to call each function 40 to 200 times | up to 600 | 3 to 7 of 60 (3 under any reading, 7 when NULL and `''` count as different) |
| the third independent checker, after the model mode | 12,458 calls over 50 functions | 0 of 50 |

Whoever looked harder found more. The last row is not a certificate either: of those 50 functions, the checker's
calls reached the logic of 24; 12 return NULL for every call because the tables they read are empty in the
demonstration data, 10 return one constant, and 4 have no parameters.

A tool that samples a function's inputs can show a difference with certainty; it cannot show that there is none.
This is why sqlverify reports a function as `NO DIFFERENCE IN n CALLS`, lists every call, and never calls a function
the same. Views are different: their whole output on the rows present is compared, and none of the 142 views that the
tool called `SAME` and the independent checkers re-ran was found to differ.

## What the tool's own claims came to

Across the independent checks of 0.1.0 and 0.2.0, 98 of the tool's claims that an object differs were examined in
each engine's own client and none was overturned. The checks of version 0.3.0 confirmed all 15 differences of
procedures that its build of the first check reported on the libraries estate, and 5 of 5 newly reported differences
(25 of 25 across its three checks); its claims of agreement for
procedures and triggers failed all three checks (6 of 10, then 8 of 21, then 10 of 16, found to differ by calls of the
checkers' own). Those verdicts are now `NO DIFFERENCE IN n CALLS` and `NO DIFFERENCE IN n STATEMENTS`: no difference
was found in what was tried, which is all a sample of calls can show.
The conditions the tool did not meet are in [`HOW_IT_WAS_CHECKED.md`](HOW_IT_WAS_CHECKED.md).
