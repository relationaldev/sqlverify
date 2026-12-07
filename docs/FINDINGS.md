# Findings

What was measured when real applications, held in two database engines over the same rows, had their views and
stored functions run on both. The applications are three open-source business applications with their
demonstration data (ADempiere, Openbravo and Microsoft's AdventureWorks sample) and, for Oracle packages, four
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

| | count |
|---|---|
| public package functions in Oracle's catalog | 368 (and 29 more declared in 3 package specifications that do not compile on this Oracle) |
| of them, with a counterpart on PostgreSQL after the conversion (same name, same number of parameters) | 176 |
| compared by sqlverify (the others are left out with the reason: they change data, run dynamic SQL, reach Oracle-supplied code not known to change no data, have an OUT parameter, ...) | 122 |
| of the compared, return a different value or fail on one side only for at least one call | 101: 28 return a different value (`DIFFERENT`) and 73 fail on one side only (`ERROR ON ONE SIDE`: 69 on PostgreSQL, 4 on Oracle) |
| of the compared, show no difference in the calls made | 19 |
| of the compared, cannot be told | 2 |

These are the counts of version 0.2.0. An earlier build of the same work reported 94 differing, 6 undefined and 3
that could not be told; the checks described below found that "undefined" hid functions that fail on one side on
every call, and 0.2.0 reports those as failing.

An independent checker, barred from the tool's source, re-ran 96 of the reported differences in each engine's own
client: 84 were confirmed, 0 were not, and 12 were in doubt (8 of them differ only when an empty string is passed;
the other 4 were faults of the tool, since fixed). Three examples of the commonest causes:

- **A `NUMBER` parameter became `bigint`.** A fraction cannot be passed to the PostgreSQL function at all, and an
  extreme value overflows: a function of the GIS package returns a value on Oracle for -9223372036854775808 and fails
  on PostgreSQL with "bigint out of range". sqlverify noted 57 such narrowed parameters, every one of them `NUMBER`
  to `bigint`.
- **The empty string.** Oracle reads `''` as NULL; PostgreSQL does not. Called with `''`, a string-checking function
  returns NULL on Oracle and TRUE on PostgreSQL; called with `'a@'`, a function that takes the domain of an e-mail
  address returns NULL on Oracle and `''` on PostgreSQL.
- **A built-in routine converted into one that behaves otherwise.** Called with `'<b>no</b>'` and `'b'`, a function
  that reads the value of an XML tag returns `'no'` on Oracle and fails on PostgreSQL inside its converted `substr`.

How the 101 divide, as far as the report records it (a function is counted under each kind its calls show):

- Of the 73 that fail on one side only: in 37 the converted code calls a function or an operator that does not exist
  on PostgreSQL with those argument types; in 9 it calls an Oracle-supplied package for which the target has no
  schema; in 8 it uses a type the conversion did not create; in 6 it names a table that is not in the statement; the
  rest are single cases. 4 fail on Oracle and not on PostgreSQL.
- Of the 28 that return a different value: 8 differ, in the calls made, only when an empty string is passed.
- sqlverify names a cause for 24 of the 101: the empty string read as NULL for 17, the joining of text with NULL
  for 7, an integer parameter that refuses a decimal for 3, the digits of a division for 1 (a function can have
  more than one). The other 77 have no named cause: the error text or the two values are the evidence.

To reproduce, in outline: install the four libraries into Oracle Database Free with their own install scripts;
run Ora2Pg 25.0 against that schema at its default settings (with the connection, the schema and `PG_VERSION 17`),
make the three loading changes above, and load its output into PostgreSQL 17; copy or load the same rows on both
sides; then run `sqlverify` with the Oracle schema as the source and the PostgreSQL database as the target (the
packages' schemas are found from the target; no mapping file is needed).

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

Across the independent checks, 98 of the tool's claims that an object differs were examined in each engine's own
client and none was overturned. The conditions the tool did not meet are in
[`HOW_IT_WAS_CHECKED.md`](HOW_IT_WAS_CHECKED.md).
