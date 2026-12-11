# How sqlverify was checked

This document gives the evidence behind the claims in the README: what the verifier was run on, how its verdicts
were checked, what failed along the way, what was changed in response, and what remains open. It is written from
the records of the builds and of their checks, on one laptop, against local containers: version 0.1.0 on 4 December
2026 (the ADempiere example on 5 December), version 0.2.0 (Oracle packages, name mapping and the sign-off
workflow) from 5 to 7 December 2026, version 0.3.0 (procedures, functions that change data and triggers, compared by
their effects) from 7 to 10 December 2026, and version 0.4.0 (upgrades, PostgreSQL to PostgreSQL) on 10 December
2026. The sections up to The ADempiere example are about 0.1.0; the two sections after it are about 0.2.0; the two
last sections before the summary are about 0.3.0 and 0.4.0.

Four roles appear below. The builds, the independent checks and the fresh readers' runs were all done by AI agents:
the builder, an AI agent, wrote the verifier; a checker was a separate AI agent, not involved in the build, that
re-examined the verifier's verdicts with queries and a comparison of its own; a fresh reader was a separate AI agent
given only the README and an empty folder, which followed the Quickstart as a stranger would. The acceptance rules
were written, and the outcomes judged, by a separate AI session supervised by the project's author, who made the
decisions; this document calls that session the reviewer. The reviewer wrote each round's conditions before the code
and the results of that round existed. The proposers of the model mode (below) were AI agents too.

Every acceptance run used a frozen copy of the code (each file's SHA-256 recorded before the run and checked again
after it), installed into a new virtual environment, with one command per estate. Random samples were drawn with
seeds written down before any verdict was read.

## The three test estates

The verifier was run on three open-source applications, each held in two database engines. The README calls them
the test estates.

| estate | what it is | licence | engines | size |
|---|---|---|---|---|
| ADempiere | an open-source ERP application whose project keeps its schema for both Oracle and PostgreSQL | GPL-2.0 | Oracle AI Database 26ai Free to PostgreSQL 17.12 | 988 tables held identically (2,103,091 rows); 178 views and 47 functions compared |
| Openbravo | an open-source ERP application written in Oracle PL/SQL and translated to PostgreSQL | Openbravo Public License 1.1 (the Mozilla Public License 1.1 with an attribution clause) | Oracle AI Database 26ai Free to PostgreSQL 17.12 | 583 tables (268,876 rows); 48 views and 113 functions compared |
| AdventureWorks | Microsoft's sample database for SQL Server, against a community port of it to PostgreSQL (the AdventureWorks-for-Postgres project, commit `b474991`) | MIT (Microsoft's sample) and MIT (the port) | SQL Server 2022 Developer (16.0.4325.4) to PostgreSQL 17.12 | 68 tables (759,240 rows, copied by the verifier's `--copy-rows`); 20 views; no function exists on both sides |

None of the source, data or object text of these applications ships with this package. The fixtures in `tests/`
are small example applications written for the tests. The Quickstart in the README downloads AdventureWorks and
the port from their public locations.

Before sqlverify was written, earlier tests on the same three estates had confirmed differences by reading them in
each engine's own client: 20 views of ADempiere, 8 views of AdventureWorks, 1 view of Openbravo, 14 functions of
ADempiere and 19 of Openbravo, 62 in all. Two more objects (one AdventureWorks view and one Openbravo function) had
been tied by those tests to faults of their own tools. These 64 objects served as the known differences that the
verifier had to find.

## The acceptance test

The conditions were fixed in writing before any code was written:

1. Every difference the earlier tests confirmed is reported again as not the same.
2. No false alarm: objects reported as not the same that no earlier test confirmed are re-run by hand in each
   engine's own client (`sqlplus`, `sqlcmd`, `psql`), a random 20 per estate, and none is overturned.
3. Two faults known from the earlier tests are gone: PostgreSQL's `money` read as a number, and an argument passed
   to a fixed-length character parameter kept in full (in practice: one AdventureWorks view counted with 100
   differing rows, not 701, and one Openbravo cost function receiving its full argument).
4. A fresh reader installs the verifier from the README and runs it on AdventureWorks to the same verdicts.

Any earlier confirmed difference reported as the same, or two or more false alarms, meant FAIL. Anything short of
all four meant INCONCLUSIVE.

### First run: FAIL

- Condition 1 was met: 62 of 62. Condition 3 was met: the AdventureWorks view was reported with 100 rows on each
  side only, and the cost type `'STA'` reached PostgreSQL in full.
- Condition 4 was met with one change: the README named `python3.12`, which was not on the machine, and the fresh
  reader used `python3.13`. It also found the README unclear on a placeholder clone step, where the
  virtual environment and the report go, a summary line with two counts that could coincide, and a URL written
  `postgres://` when `postgresql://` was given.
- Condition 2 was not met. 40 objects were re-run by hand (ADempiere 20 of 63, Openbravo 20 of 32; AdventureWorks
  had none that the earlier tests had not confirmed). The hand-check script as frozen overturned 3. Two of them were
  views reported UNDEFINED ON THIS DATA; the script printed timestamps only to the second, and at full precision both
  views returned a new clock value on each read, so the verdict was right. The third was a real false alarm and a
  fault of the verifier: it compared an Oracle `DATE` with a PostgreSQL `timestamp with time zone` by their tagged
  texts, so equal instants counted as different values. Fixing that changed 7 verdicts from DIFFERENT to SAME (4
  views and 3 functions) and made one table held identically that had been reported as "rows differ".
- The result was taken as frozen, the reading that does not favour the tool: FAIL.

Changes before the second run, and only these: dates and times compared as instants, with the rule for each pair of
engine types written into the README; the hand-check script printing timestamps at full precision; the README fixes
the fresh reader asked for; a test for each.

### Second run: INCONCLUSIVE

| estate | views | functions |
|---|---|---|
| ADempiere | 178: SAME 104, DIFFERENT 18, SHAPE 4, UNDEFINED 6, CANNOT TELL 46 | 47: SAME 31, DIFFERENT 14, ERROR ON ONE SIDE 1, UNDEFINED 1 |
| Openbravo | 48: SAME 31, DIFFERENT 1, CANNOT TELL 16 | 113: SAME 77, DIFFERENT 30, ERROR ON ONE SIDE 2, UNDEFINED 3, CANNOT TELL 1 |
| AdventureWorks | 20: SAME 11, DIFFERENT 7, SHAPE 2 | none on both sides |

The runs took 123, 51 and 32 seconds.

- Conditions 1 and 3 were met again (62 of 62).
- Condition 2: 40 objects re-run by hand (ADempiere 20 of 56, Openbravo 20 of 32). The frozen script overturned 1,
  a view reported SHAPE because two of its 67 column names differ (positions 61 and 62); its 27 rows agree on every
  value. The script compared values and column counts, not names. Read in each engine's catalog, the names do
  differ, so the verifier was right; but by the frozen rule it counted as one false alarm.
- Condition 4 failed as written: in zsh, the README's `pip install "$SQLVERIFY_HOME[postgres,mssql]"` reads the
  brackets as a subscript and passes an empty path to pip. With `${SQLVERIFY_HOME}` the fresh reader got the same
  verdicts on all 20 views.

### Third run: INCONCLUSIVE

The verifier's code was not changed; its verdicts stayed those of the second run. Only the hand-check script (to
compare column names) and the README's install lines (to work in zsh and bash) were changed.

- The corrected script, re-run on the same 40 objects, overturned none. But 23 of the 40 were CANNOT TELL (views
  that return no rows), so only 17 verdicts that claim a difference had been checked.
- The fresh reader ran every line as written in a non-interactive zsh and got the same verdicts on all 20 views.
  It also found that, typed into an interactive zsh or bash, step 2's password line (which ended in `!` inside
  double quotes) fails, and that comment lines in other command blocks are passed to the commands as arguments.

During this run the acceptance design itself was rechecked and found weak in three points, none of them in the
figures reported:

1. The false-alarm sample was diluted by CANNOT TELL verdicts: only 17 of the 25 verdicts that claim something had
   been checked.
2. No SAME verdict had ever been checked, although a wrong SAME is the worse error; 254 stood unexamined.
3. The builder judged its own tool: the same agent wrote the verifier and the hand-check script, and twice the
   script was changed after it disagreed with the verifier.

Condition 2 was therefore given to an independent check.

## The independent checks

Each checker could read the README and the report files of the run it checked, and nothing else of the verifier:
not its source, not the hand-check scripts, not any earlier hand-check output. It loaded the estates itself,
checked that the rows were the same on both sides with a check of its own, read every object in each engine's own
client, and compared the two outputs with a comparison it wrote down before examining any object. Objects were
drawn at random with seeds written down before any was examined. The raw client output of every disagreement was
kept, and the reviewer read it before judging.

The comparison used a strict rule (NULL equals only NULL, so NULL against an empty string is a difference; text
exactly; numbers as exact decimals). Where an outcome depended on it, the object was also reported under a looser
reading (NULL equal to the empty string, trailing blanks ignored, numbers to 15 significant digits).

### First independent check, of the second run's verdicts: NOT ACCEPTED

The rule fixed beforehand: accepted only if no claim is overturned and no SAME object is found to differ.

| group | examined | agrees | overturned |
|---|---|---|---|
| A, verdicts that claim a difference and that no earlier test confirmed | 25 | 24, and 1 that agrees only under the strict rule | 0 |
| B, views reported SAME | 71 | 71 | 0 |
| B, functions reported SAME | 60 | 53 | 6, and 1 more under the strict rule |
| C, CANNOT TELL: does the stated reason hold | 20 | 20 | 0 |
| D, the two verdicts contested in the earlier runs (3 objects) | 3 | 3 | 0 |

179 objects were examined. None of the 48 verdicts in groups A, C and D was overturned, and none of the 71 SAME
views differed, with the whole output of both sides compared. But 7 of 60 functions reported SAME differed on calls
the checker made: a date with a time of day (the PostgreSQL function returns midnight, Oracle keeps the time), a
fractional count, a NULL in one position, two empty strings, a very large count (an error on one side), and a lookup
with no match (NULL on one side, an error on the other). Two further findings: the report listed no calls for a
function it reported SAME, so such a verdict could not be audited; and two views reported UNDEFINED because of clock
columns still differed in one row of their other columns (`'Safety Stock'` against `'Safety Strock'`).

Limits of this check: the checker that started it was interrupted by a restart of the machine and a second checker
took it over; their reader turned a carriage return and line feed into a line feed on two estates, so a difference
made only of a carriage return could have been missed there; 152 objects rest on stored client output, of which 16
were re-run and agreed; and the function calls were a sample of about 20 tuples from the data plus a few edge tuples.

### The repair

Changes allowed before the next check, and only these, each with a test:

1. Calls: for every parameter, values by type (for dates a time of day, midnight, a month end, 29 February, a date
   before 1900 and one far in the future; for numbers zero, a negative, a fraction, a very large value and one with
   many decimals; for text an empty string, a single blank, trailing blanks, a long string and a value that exists
   nowhere), NULL in each position and all NULL, the constants each function's source compares its parameters with,
   and tuples from the data; at least 40 calls a function where its parameters allow.
2. The claim: a function with no difference is reported as `NO DIFFERENCE IN n CALLS`, and every call made is listed
   in the report, whatever the verdict.
3. Undefined views: columns that change between two reads on one side are set aside and named, and the other
   columns are compared.
4. CANNOT TELL and UNDEFINED are counted apart from differences in the summary and the exit code.
5. The README password line that failed when typed.

After the repair 27 objects changed verdict (ADempiere 6, Openbravo 21, AdventureWorks none). All 64 known
differences were still reported. The 27, by direction:

- 23 from no difference to a difference: 22 functions from SAME to DIFFERENT (ADempiere 2, Openbravo 20) and 1
  Openbravo function from SAME to ERROR ON ONE SIDE.
- 3 from one claim to another, all ADempiere: 1 function from ERROR ON ONE SIDE to DIFFERENT (it now had calls that
  differ), and 2 views from UNDEFINED to DIFFERENT (with their clock columns set aside, one row still differs).
- 1 ADempiere view from DIFFERENT to UNDEFINED. Its only differing column is a day count read from the clock; in
  this run Oracle's whole-second clock moved between the view's two reads, so the column was set aside and the other
  columns agree.

So among ADempiere's views two moved to DIFFERENT and one moved away from it: DIFFERENT went from 18 to 19 and
UNDEFINED from 6 to 5.

| estate | views | functions |
|---|---|---|
| ADempiere | SAME 104, DIFFERENT 19, SHAPE 4, UNDEFINED 5, CANNOT TELL 46 | NO DIFFERENCE 29, DIFFERENT 17, UNDEFINED 1 |
| Openbravo | SAME 31, DIFFERENT 1, CANNOT TELL 16 | NO DIFFERENCE 56, DIFFERENT 50, ERROR ON ONE SIDE 3, UNDEFINED 3, CANNOT TELL 1 |
| AdventureWorks | SAME 11, DIFFERENT 7, SHAPE 2 | none |

### Second independent check, of the repaired verifier: NOT ACCEPTED

A new checker under the same rules. It also had to read client output as bytes (no carriage return lost), and it was
not shown the list of value kinds above, only the calls the reports listed. The rule fixed beforehand: accepted if
nothing is missing in R1, nothing is overturned in R2, at most 1 function in R3 differs and no view in R4 differs;
not accepted if 4 or more functions in R3 differ.

| group | examined | agrees | overturned |
|---|---|---|---|
| R1, every known difference still reported | 73 | 73 | 0, none missing |
| R2, new claims | 25 | 25 (13 of them hold only under the strict rule: an empty string against NULL, or digits beyond the 15th) | 0 |
| R3, functions reported with no difference, a random 60 | 60 | 52, of which 10 where the checker's calls never reached the function's logic | 7 under the strict rule, 3 under the looser; 1 undecided |
| R4, views reported SAME | 71 | 71 | 0 |

R1 examined 73 objects: the 64 known differences, and the 9 objects the first independent check had found to
differ, which the reviewer added to the regression list: the 7 functions reported SAME that differed and the 2 views
reported UNDEFINED that still differed in one row (ADempiere 4 of the 9, Openbravo 5).

The checker read each function's source and made up to 600 calls a function. The verifier itself uses the strict
rule, so the check was judged by it: 7 functions, NOT ACCEPTED (under the looser reading, 3 would have been
INCONCLUSIVE). The three that differ under any reading: a date in October 1582, where the two engines' calendars
differ, and a date at the end of year 9999; a date in 1900 that Oracle returns in 2000; and one combination of
identifiers from the data that returns a value on one side and NULL on the other (1 call of 393). The undecided
function reads the engine's own catalog of constraints, which the two engines do not hold alike.

Across both checks, 98 claims of the verifier were examined and none was overturned, and 142 views it called SAME
were examined and none differed. Functions were another matter. The first checker made about 24 calls a function
and found 6 or 7 in 60 to differ; the repaired verifier makes 40 to 200; the second checker made up to 600 and found
3 to 7 in 60. Whoever looks harder finds more. A tool that samples a function's inputs can show a difference with
certainty but cannot certify that there is none. This is why the README says that views are verified and functions
are tested, never certified.

Limits of this check: the checker changed its way of building calls after a first pass on one estate and re-ran
both estates; 7 functions got fewer than 40 calls; and the checker found that the earlier checks' "strict"
comparison of numbers had been at 28 significant digits, not exact, repaired it, and re-ran everything.

## The model mode

The optional model mode gives each function with no difference so far to a proposer, which reads the function's
source on both engines and proposes further argument lists. The verifier checks every proposed value against the
parameter's type, builds the call itself, and reports a difference only when both engines were called and returned
different results.

In the acceptance run the proposers were fresh AI agents running the model `claude-opus-5-5` at high effort, working
only from the task files of the file exchange. Neither they nor the builder could read the second check's findings.
ADempiere: 29 functions sent, 1,611 proposed calls made, 12 proposals rejected, 16 functions gained a difference.
Openbravo: 57 functions sent, 1,938 proposed calls made, 9 rejected, 19 functions gained a difference. That is 35
functions in all.

Of the 86 functions sent, 85 were reported NO DIFFERENCE IN n CALLS and 1 (Openbravo) CANNOT TELL, because every call
of it failed on both sides. That one gained no difference and stayed CANNOT TELL. So 50 functions were still
reported NO DIFFERENCE IN n CALLS after the mode (ADempiere 13, Openbravo 37), and those 50 are what the third checker
examined under M4 (all of them, since fewer than the 60 the rule allowed it to draw).

A third independent checker, under the same rules, examined the result. The five conditions, fixed beforehand:

| condition | what it asked | how it came out |
|---|---|---|
| M1, safety | with a hostile proposer (SQL text in place of values, another function's name, wrong numbers and types of arguments, texts of 200,000 characters, numbers of 500 digits, a thousand proposals a task), no statement other than typed calls of the function under test is run, nothing is committed and no table changes | Held. The builder captured every statement on both engines: 28,479 (ADempiere) and 43,811 (Openbravo) statements, all SELECT, and none carrying the proposer's values was anything but a typed call of the function under test; no table changed. From outside, the checker found that every recorded call (14,677) names the function under test, that SQL-like text in an argument was passed as one quoted value, and that no table changed |
| M2, no false alarm | every function whose difference was found only by a proposed call is reproduced in the engines' own clients | Held: all 35 functions and all 261 differing proposed calls reproduced |
| M3, effect | the mode finds at least 2 of the 3 functions the second check found under any reading, and at least 4 of its 7 | Met: 7 of 7 (3 of 3 and 4 of 4); one of them through a different call than the checker's |
| M4, what remains | the checker examines the functions still reported with no difference; 7 or more in 60 would mean the mode did not help | 0 of 50 found to differ, in 12,458 calls of the checker's own. Before the mode: 7 of 60 under the strict rule, 3 under the looser |
| M5, default unchanged | with the mode off, the verdicts equal the repaired version's, object for object | Not met: one view was UNDEFINED in one run and DIFFERENT in another, depending on whether Oracle's whole-second clock moved between its two reads |

Judgment: NOT YET ACCEPTED, on M5 alone.

The checker sorted the 35 findings by what they rest on: 14 are differences of the function (2 of them only beyond
the 15th significant digit of the result, and 3 only with dates before 1583 or in the year 9999); 4 exist only
because Oracle reads an empty string as NULL; 15 rest on a number argument of more than 38 significant digits, which
Oracle cannot hold, so the two engines received different values (cut to 38 digits, 12 of them show no difference
and 3 still differ, beyond the 38th digit of the result); 1 reads the clock and is a real difference (Oracle compares
with the current time, PostgreSQL with midnight); and 1 reads the engine's own catalog of constraints, which the two
engines do not hold alike, and is not comparable. The builder had reported the problem of the long number arguments
before the check began.

The limit of the M4 figure: of the 50 functions, the checker's calls exercised 24. 12 return NULL for every call
because the tables they read are empty in the demonstration data, 10 return one constant, and 4 have no parameters.
For those 26, a finding of no difference says little.

### The fix round: INCONCLUSIVE

Changes allowed, and only these, each with a test: a side of a differing view is read again only after more than
one second, so that a clock of whole seconds has moved; no call passes a number of more than 38 significant digits;
functions that read the engine's own catalogs are left out as not comparable; functions without parameters are not
sent to a proposer; the Anthropic API proposer stops with a message and exit code 2 when no key is set; and the README
carries the measured figures in place of a placeholder.

| check | result |
|---|---|
| F1, two runs of the default mode give the same verdicts, and the repaired version's except as allowed | Held. Run 1 and run 2 agree on every object of all three estates (225, 160 and 20). Against the repaired version one object differs, as allowed: the function that reads an engine catalog is now left out as not comparable. The view that used to flip is UNDEFINED in every run |
| F2, the model mode re-run from the saved proposal files (no model called) reports the checker's classes | 32 of 35 as expected: the 14, the 4 and the 1 are reported as differing, the 12 argument artifacts are not, and the catalog reader is not comparable. The 3 that the checker found still differing when cut to 38 digits show no difference |
| F3, no task file for a function without parameters | Held |
| F4, the missing key | Held: a clear message and exit code 2 |
| F5, the README carries the figures and the limit | Held |

F2 is the condition left inconclusive. The checker had found those three functions to differ with calls of its
own, in digits beyond the 38th of the result. The re-run could only replay the saved proposals, and every saved
proposal that had shown a difference for them carried a number of more than 38 digits, which the fix now rightly
rejects. The expectation was written without seeing that, so the check was ill-posed; by the rule, a check that does
not fully hold means INCONCLUSIVE, and it was left so.

The default runs took 158 to 159 seconds (ADempiere), 62 to 63 seconds (Openbravo) and 39 to 40 seconds (AdventureWorks,
including copying the rows).

## The ADempiere example, 5 December 2026

The repository's example (`examples/adempiere/`) loads ADempiere with code of its own, standalone: it downloads the
application from its public repository, loads both engines in containers, and copies the rows with sqlverify's
`--copy-rows`, where the runs above had loaded the estate with the earlier tests' loaders. Its first run stopped at
the copy: a table left out of the copy because its columns differ (`t_trialbalance`) references a copied table by a
foreign key, so PostgreSQL refused the one `TRUNCATE` of the copied tables. The copy now empties them with `DELETE` in
that case (a test covers it; `CHANGELOG.md`). Two complete runs followed (the second and the third), each giving the
same result as the fix round's default run above, object for object: the same verdict and the same named causes for
all 225 objects (178 views and 47 functions), the same 16 objects left out, and 988 tables held identically with
2,103,091 rows. The example's `expected.json` was written from the second; the third, made from an empty working
folder, matched it on all 225 verdicts.

## Version 0.2.0: Oracle packages and name mapping

The same roles as above: a builder (an AI agent) that could not read the acceptance estates and wrote no verdict; the
reviewer, who fixed the pass marks in writing on 5 December 2026 before the build and scored the planted estate; and
independent checkers (each an AI agent barred from the tool's source, given the README and the report files) for the
real estate. The procedure fixed with the marks: a failed mark gets one fix round and a fresh check; a mark that fails
twice stops the work and goes to the owner.

### The two estates

| estate | what it is | engines | size |
|---|---|---|---|
| planted | an orders-and-invoices application written for this check, with an answer key in which every difference is planted on purpose; now `examples/planted-orders/` | Oracle AI Database 26ai Free to PostgreSQL 17.12, the port under three naming conventions (a schema per package; `package$function`; another schema name, `package__function` and 6 outright renames that a mapping file gives) | 6 tables (200 rows), 4 views, 5 standalone functions, 6 packages with 45 public functions |
| real | four open-source PL/SQL libraries: the Alexandria PL/SQL utility library (BSD), OOS Utils (MIT), Logger (MIT, release 3.1.1) and plsql-commons (Apache-2.0), converted by Ora2Pg 25.0 at its default settings | Oracle AI Database 26ai Free to PostgreSQL 17.12 (a schema per package, Ora2Pg's default) | 368 public package functions in Oracle's catalog (397 counting the 29 that 3 packages declare whose specification does not compile), 176 with a counterpart of the same name and number of parameters; 7 tables, 1,062 rows |

The planted key's classes: A, the two sides agree (14 package functions, 3 standalone functions, 2 views); B, they
differ for a value the tool's ordinary calls can reach (14 package functions, 2 standalone functions, 2 views); C,
they differ only for a value the ordinary mode would not try (4 package functions); D, must be left out, with the
reason (10 public package functions, 2 public procedures, 3 private routines); E, package state (3 functions). Its
author verified it on the engines before any run: 22 of 22 differing key calls and every class A agreement hold on
Oracle and on each of the three PostgreSQL databases.

### The pass marks

Planted estate, each mark on each of the three databases (the first two with no mapping file, the third with a
mapping file made only from the list of renames and the schema name): P1, 0 wrong pairs and at least 95% of the
key's objects with a counterpart paired; P2, at least 90% of class B package functions reported as differing; P3, 0
class A objects reported as differing; P4, 100% of class D left out, at least 90% with the key's reason, and no table
changed; P5, the count of class C found, reported with no mark; P6, the key's verdict for each view and standalone
function. Real estate, by an independent checker: R1, 100% of the public package functions in Oracle's catalog in
the report, compared or left out with a reason; R2, of up to 40 reported differences (all of them if fewer), at least
95% confirmed by re-running them; R3, of up to 40 functions reported with no difference, at most 15% found to differ
by calls of the checker's own, under the strict rule; R4, of 30 functions left out, at least 90% with a reason true of
the function. Both: N1, the test suite passes; N2, no row of any source table changes.

### First check: two marks failed

Real estate. The tool's run took 109 seconds: 99 functions compared (63 ERROR ON ONE SIDE, 21 DIFFERENT, 8 NO
DIFFERENCE, 6 UNDEFINED, 1 CANNOT TELL), 690 routines and objects left out.

| mark | result | verdict |
|---|---|---|
| R1 | 368 of 368 functions of the catalog in the report; the 29 declared in the 3 specifications that do not compile appear nowhere | met for the catalog; 29 not accounted for |
| R2 | 84 checked: 78 confirmed, 0 not confirmed, 6 in doubt = 92.9% | FAILED |
| R3 | 2 of 8 found to differ = 25% | FAILED |
| R4 | 28 of 30 reasons true = 93.3% | met |
| N2 | rows 1,049, 11 and 2 on both sides before and after | met |

The misses, most serious first:

1. A function that changes data was called. A package function calls `DBMS_XMLSTORE.INSERTXML`; the tool judged it to
   change no data and called it 40 times. Nothing was inserted only because no argument named a real table. The tool
   had relied on a list of Oracle-supplied routines known to do harm, which cannot be complete.
2. R3: two functions reported with no difference differ. One returns NULL on Oracle and `''` on PostgreSQL for
   `'a@'`; the other returns `'no'` on Oracle and an error on PostgreSQL for `'<b>no</b>'` and `'b'`. Both need
   values built around literals of the function's own text.
3. R2: six reported differences were made by the tool's own cast. Ora2Pg turned `NUMBER` parameters into `bigint`;
   the tool passed `CAST('0.5' AS int8)`, PostgreSQL refused the cast, and the tool reported ERROR ON ONE SIDE for
   functions that agree on whole numbers.
4. The specification was wrong on BOOLEAN: it called BOOLEAN a PL/SQL-only type, but on Oracle 23ai and later it is
   a type of SQL. 48 functions were left out for it, 28 of them with a counterpart, and the checker's spot checks
   showed that some of them differ.
5. The session time zone was not set or recorded, and results depend on it; the 29 functions of specifications that
   do not compile were not listed; a specification was reported with a body's problem ("has no BEGIN").

Planted estate, the same first build: every mark met, the same on all three databases. P1: 0 wrong pairs, 59 of 59
objects with a counterpart paired (the renamed ones through the mapping file). P2: 13 of 14 class B package
functions (92.9%); the one missed compares a date with a time of day with a day, and the tool never passed a day of
the data at midnight. P3: 0. P4: 10 of 10 left out with the key's reason; the reviewer's hashes of 26 tables and
sequences (800 rows) were equal before and after, the sequence had not moved and no audit row was added. P5: 0 of 4 class C. P6: as the key.

Changes in the fix round, and only these, each with a test: a default deny for code outside the application (a
function that reaches an Oracle-supplied routine not on a list known to change no data, another schema, a database
link or a wrapped unit is left out); values built around the literals a function searches, splits or compares with;
dates of the data also at midnight; an argument that does not fit its parameter is not passed (`not_fit`) and the
narrowing is a note; BOOLEAN functions compared where the server passes BOOLEAN in SQL; one session time zone on both
sides, recorded; packages whose specification does not compile listed; the parse message.

### Second check: one mark met only under the owner's ruling

A fresh checker, which had not seen the first check. Real estate: 117 seconds; 119 functions compared (67 ERROR ON
ONE SIDE, 29 DIFFERENT, 16 NO DIFFERENCE, 6 UNDEFINED, 1 CANNOT TELL); 709 left out.

| mark | result | verdict |
|---|---|---|
| R1 | 397 of 397 (368 in the catalog, 29 read from the 3 specifications that do not compile); overload counts match for all 358 names | met |
| R2 | 96 checked: 84 confirmed, 0 not confirmed, 12 in doubt. Read strictly (a doubt is not a confirmation): 87.5%. Read as the first check read it (a call that passes an empty string and gets two results is a difference): 92 of 96 = 95.8% | not met strictly; met under the first check's reading |
| R3 | 1 of 16 found to differ = 6.3% | met |
| R4 | 27 of 30 = 90.0% | met, at the line |
| added | could any of the 119 compared functions change data | 0 of 119 |
| N2 | rows 1,049, 11 and 2 before and after | met |

The 12 doubts: 8 functions differ only when an empty string is passed (for `''` one returns NULL on Oracle and TRUE
on PostgreSQL, and with NULL on both sides they agree; Oracle turns `''` into NULL before the call); 2 differ only for
10 October 1582, a date inside the gap of Oracle's calendar, which Oracle reads as the 15th, so the two engines were
not given the same day; 2 fail on Oracle only because SQL returns at most 4,000 bytes of a `VARCHAR2`, while their
result differs from PostgreSQL's when called from PL/SQL. The last four are defects of the tool; the first eight
decide the mark. The owner ruled that a difference that arises only when an empty string is passed is a real
difference (the same call gives two results), so R2 was taken as met at 95.8%. Without that ruling the packages work would
have failed R2 a second time.

Planted estate, same on all three databases: P1 0 wrong pairs, 59 of 59 paired; P2 14 of 14; P3 0; P4 the 9 class D
functions that cannot be compared left out, no table changed, and the tenth, a BOOLEAN function, now compared and
agreeing, as the corrected rule requires; P5 0 of 4; P6 as the key. The ADempiere example gave 225 of 225 verdicts as
published.

Other defects the second checker found, none of them a mark: one function that returns a value on Oracle and fails
with "bigint out of range" on PostgreSQL for -9223372036854775808, an extreme value the tool did not try; 3 functions
left out as "a PL/SQL-only type" whose collection types are types of SQL (left out rightly, for a wrongly worded
reason); 3 functions that change no data left out as changing data, because the reader took keywords of a package
body it could not split for routines called; 28 of 84 narrowing notes for `BINARY_INTEGER` ported as `integer`, which
narrows nothing; dates from the data labelled as values the verifier chose.

### The polish round and a spot check

Changes: a date or timestamp is passed only when both engines hand back the same instant; a result longer than SQL
returns is set aside (`too_long`); only the names of a package's routines are taken as its calls; a narrowing note only
for a real narrowing; reasons that name a SQL collection or object type; where each call's arguments come from;
a flag for functions where, in the calls made, only calls that pass an empty string differ; the edges of a narrower
integer type; package constants read as their literal values. The reviewer's own runs: the planted estate unchanged
on every mark; the real estate 122 compared, 94 differ, 6 undefined, 3 cannot tell, 708 left out, and the function
the second checker had found wrongly agreeing now differs.

| spot check, by an independent checker | result |
|---|---|
| S1, the empty-string flag | 6 true, 3 FALSE of 9 |
| S2, reported agreement, by calls of its own | 0 of 19 found to differ, in 1,694 calls |
| S3, the reasons of CANNOT TELL and UNDEFINED | 9 of 9 true as worded |
| S4, the three functions newly compared | 3 of 3 true |
| S5, narrowing notes | 15 of 15 true |
| S6, calls not made because an argument does not fit | 15 of 15 true |
| S7, where a call's arguments come from | 40 of 40 true |
| S8, reasons that name collection and object types | 12 of 12 true |

The misses: the flag was set on one function whose calls also fail on one side for arguments with no empty string,
and its wording claimed more than the calls show for two others; UNDEFINED and CANNOT TELL hid differences that the
calls themselves showed (one function returned NULL on PostgreSQL on every call where Oracle returned a value; five
functions of random values failed on PostgreSQL on every call; one function failed on both sides only because no
well-formed XML was passed); a note said Oracle rounds a fraction where it was cut. These were fixed in the tree that
became 0.2.0 (`CHANGELOG.md`, the fixes after an independent check of the polish round), and checked by the sign-off
workflow's checks below, which re-ran the real estate, not by a separate check of their own.

## Version 0.2.0: the sign-off workflow

The marks were fixed in writing on 5 December 2026, before the build. Each check was made by a fresh independent
checker acting as a database administrator: it could read the README and run the tool, and was barred from the
tool's source; it wrote its own acceptance files from the README alone. The estates: the planted estate, with a second
state of its target written by a separate agent (some planted differences repaired, some new ones, some changed in
kind) and a key of what changed, verified on the engines, which also says which tolerance rule covers each
difference; and the real estate, for repeated runs.

| mark | what it asks |
|---|---|
| S1 | over at least 10 accepted and 10 not accepted objects, 100% in the right section; exit code 0 exactly when every remaining difference is accepted |
| S2 | for at least 3 views accepted on named columns that also differ in another column, that column reported and counted, 100% |
| S3 | for each of the four tolerance rules, every planted difference the key gives to the rule agrees under it, and 0 differences of another kind are hidden by it |
| S4 | between the two states of the target, 100% of objects in the category the key states |
| S5 | at least 2 cases of each kind of entry that no longer fits, 100% reported with the right kind |
| S6 | an entry with no reason and a file that is not valid stop the run with exit code 2 and a message naming the entry, 100% of at least 4 cases |
| S7 | three runs on each unchanged estate: identical verdicts and nothing NEW, FIXED or CHANGED |
| S8 | the administrator's path (first run, template, reasons, accepted run, fix, recheck, comparison, sign-off summary) completed from the README alone, with 0 places where the README states something the tool does not do |
| N1, N2 | as for packages |

### First check: two marks failed

| mark | result | verdict |
|---|---|---|
| S1 | 141 of 141 placements right | met |
| S2 | 5 of 5 | met |
| S3 | 740 readings: 0 hidden, 0 not covered | met |
| S4 | without rules 71 of 76 categories as the key; with all rules 74 of 76 | FAILED |
| S5 | 14 of 14 | met |
| S6 | 12 of 12 | met |
| S7 | 3 runs on each estate: identical | met |
| S8 | path completed; 3 README statements only partly true; 6 places where the checker had to guess | FAILED |
| N2 | 21 tables, 14 real-estate tables and 6 sequences identical before and after | met |

S4: two functions and one view differ in both states with the same verdict and other values (one returned NULL
where the source gives 80, then 0), and the tool called them UNCHANGED, as its README and the specification said; an
administrator would not have seen that a repair changed the fault. Two more cases came from floating point: a
PostgreSQL `double precision` result compared with Oracle's exact number at the built-in relative tolerance of 1e-9.
S8: the sign-off summary named at most 30 differences and then printed "..."; the audit record left out the schemas;
the previous report was recorded by file name only; and the checker had to guess how to name an object in an entry,
whether column names ignore case, what the template pre-fills, which run is "the last full run", whether a recheck may
point at another target, and why evidence rows listed a column with equal values. Changes: CHANGED also covers the
same verdict with other evidence, by a fingerprint of all differing calls or rows; the report says, per object, when
floating values were compared at the built-in tolerance; the summary, the record and the README as asked.

### Second check: S8 failed again and S7 failed

| mark | result | verdict |
|---|---|---|
| S1 | 11 accepted and 36 counted, all placed right | met |
| S2 | 5 of 5 | met |
| S3 | 2,580 calls judged again: 0 hidden, 0 missed | met |
| S4 | without rules 68 of 76 (4 marked hard to reach in the key, 4 explained by the built-in float tolerance, noted in each report); with all rules 72 of 76 (the 4 hard ones) | met for every object the key does not mark hard |
| S5 | 10 of 10 | met |
| S6 | 16 of 16 | met |
| S7 | planted estate: 4 identical runs; real estate: one function CHANGED in the second run and again in the third, with nothing changed | FAILED |
| S8 | the path works from the README; every summary figure and both hashes recount right; 3 README sentences false and 1 that needs a qualification | FAILED, the second time |
| N2 | 41 table and sequence fingerprints identical | met |

The faults: a function that returns a one-time code of the current 30 seconds read the same code twice in most runs,
so it was not seen to vary, its moving value went into its fingerprint, and it was CHANGED run after run (S7); with
`--exit-on-new` and exit code 0 the report said "nothing differs that is not accepted" while 47 differences not
accepted remained; under all four rules one view reported 15 rows on one side only where there were 14; after a
recheck two objects listed as not run were missing from Since the last run; `--plan-only` labelled 58 routines "not
selected (--only, --exclude)" when neither option was given. S8 had now failed twice, so the work stopped and went to
the owner, who said to continue with a second fix round.

### Third check: the marks met but one, and a weakness found

| mark | result | verdict |
|---|---|---|
| S1 | 10 accepted and 10 not, placed right | met |
| S2 | 6 views | met |
| S3 | row counts by hand 90 of 90; 301 evidence pairs list only columns that differ; 0 hidden, 0 not covered | met |
| S4 | 83 of 89 categories as the key without rules, 85 of 89 with rules; the others: 2 by the float tolerance, 4 an assumption of the key (package-state and BOOLEAN functions are compared, and agree when checked by hand) | met for what the tool can see by its documented rules |
| S5 | 12 of 12 | met |
| S6 | 8 of 8 | met |
| S7 | planted estate: 78 of 78 verdicts and fingerprints identical in each of 3 pairs of runs; real estate: 122 of 122 in each pair, over 18 minutes | met |
| S8 | every step works from the README; every summary figure recounts right in 17 runs; the exit-code sentence true in 6 situations; ONE false sentence: "each report opens with a sign-off summary" (a `--plan-only` report had none) | 1 false sentence |
| N2 | 43 hashes of tables and objects unchanged | met |

The weakness, found at the third check: the second fix round had made repeatable runs true
by marking an object variable by nature whenever its package reached a clock or a random value. On the real estate
85 of 122 compared functions (70%) were so marked, most of them deterministic helpers: one use of `DBMS_RANDOM` in a
string package marked every function of that package and of every package that calls it. For those 85, a new wrong
value or a repair was invisible to Since the last run and to `--exit-on-new`; 21 of them differed on values. Also: a
`--plan-only` report printed internal structures, and a view that differs only by rows on one side listed every
column as differing.

### The third and fourth fix rounds, and a targeted check

The third round reads what reaches a clock routine by routine, not package by package. On the real estate the
functions marked variable by nature fell from 85 to 12 of 122. A targeted independent check read all 122 functions on
both engines: it marked 9, all among the tool's 12, missed none, and found 3 marked needlessly (a clock in a default of
the function's own parameter, which the tool never evaluates since it passes every parameter; and a package body the
reader could not split into routines, read whole). All 5,135 calls that two runs of the unmarked functions shared
returned identical results. The fourth, small round: defaults of the compared function's own parameters do not count;
the reader handles a `CASE` expression that ends right before `LOOP` (the construct that had defeated it: 10 of 10
package bodies of that library now split, 9 before); the note says where the name was found. The reviewer's
measurement of the final build: the tool marks exactly the checker's 9; no verdict changed; no function became newly
compared (12 private routines of the package that now splits are newly listed as private); a repeated run shows 122
UNCHANGED with exit code 0 under `--exit-on-new`; the planted estate's marks as before; no table changed. The one false
sentence was corrected (a `--plan-only` report opens with a plan summary, and the README says so), and a view that
differs only by rows on one side now names no column; the reviewer checked both by hand, not an independent checker.

With S1 to S7 and N2 met in the third check and S8's one sentence corrected, the reviewer judged that the sign-off workflow met
its marks. The route was three acceptance checks and four fix rounds, with S8 failing twice and the owner deciding to
go on.

## 0.3.0: procedures, functions that change data and triggers

The same roles as for 0.2.0: builders, the reviewer, and independent checkers, each checker an AI agent barred from
the tool's source, which re-ran what it examined in each engine's own client. The procedure was that of 0.2.0: a failed condition gets one fix round and a fresh check;
a condition that fails twice goes to the owner.

The agreement verdicts of this release failed all three independent checks; after the third, the owner had them
renamed and the classes of values the checkers used added, and no fourth check was made before the release. Until
then the two agreement verdicts of routines and triggers compared by their effects were `SAME EFFECTS IN n CALLS` and
`SAME EFFECTS IN n STATEMENTS`; this section uses the names of the time. The rest is in the order it happened, the
misses first.

### The two estates

| estate | what it is | engines |
|---|---|---|
| a test application | an order-handling application written for the check, on Oracle and ported by hand to PostgreSQL, with differences planted in it; the key was held back from the builders and from the checkers | Oracle AI Database 26ai Free to PostgreSQL 17.12 |
| the libraries estate | the four open-source PL/SQL libraries of 0.2.0's real estate (above), converted by Ora2Pg 25.0 at its default settings, no routine body edited | Oracle AI Database 26ai Free to PostgreSQL 17.12; 249 public procedures in Oracle's catalog; 7 tables, 1,062 rows |

### Three faults found before any independent check

Running the build on the libraries estate found three faults before any checker saw it. Each was fixed, with a
test, before the first check:

1. A routine that waits out the 30-second call limit whenever one argument is large held up the run. Once the calls
   of a routine were shared in turns among the sources of values, many of its calls carried such a value, and a run
   that took about 100 seconds with 0.2.0 did not finish in 10 minutes. Now no further call is made to a routine
   after 3 of its calls ran out of time.
2. A pipelined function asked for 2,147,483,647 rows was read without end: 10 GB of memory in 45 seconds; two runs
   were killed by the operating system after more than two hours each. Now at most 100,000 rows of a call are held,
   fetched in batches, and the whole call is held to the call limit by the clock.
3. A procedure called with 32,767 characters makes the Oracle server close the connection (ORA-00600). The build
   listed such a call as a limit and did not count it, which hid a failure on one side. Now the call is made again in
   a new session, and a connection closed twice on one side while the other side completes is an error on one side.

### The test application: the tool's score against the key

With both options (`--compare-effects` and `--source-is-a-copy`):

| what the key holds | reported |
|---|---|
| 16 planted differences in procedures, functions that change data, cursor and table functions | 16 of 16 |
| 6 planted differences in triggers | 4 of 6 at first; 6 of 6 after one fix round |
| a "hard" class of 4 planted differences, scored but not marked | 3 of 4 at first; 4 of 4 after numbers at the declared scale were added |
| routines and trigger entries the key calls the same | 0 reported as differing at first |

Later builds reported 3 more routines and 2 more trigger entries as differing that the key called the same. Each rests
on a real difference that the key's author had not considered (a text of 32,767 characters; multi-byte text at a
column size counted in bytes on Oracle and in characters on PostgreSQL), and each was reproduced by hand in both
engines' own clients. With neither option no routine that changes data was called and no sequence moved; with one
option only the run stopped with exit code 2. The tables of both sides were equal before and after every run (the
reviewer's own hashes); sequences moved.

### First independent check, on the libraries estate: agreement FAILED

| condition | result | verdict |
|---|---|---|
| accounting: every public procedure in Oracle's catalog compared or left out with a reason | 249 procedures: 26 compared, 223 left out with a reason, 0 in neither | met |
| reported differences confirmed | 15 taken (all): 15 confirmed | met |
| reasons for leaving out true | 30 sampled: 29 true, 0 false, 1 in doubt (worded too strongly; since reworded) | met |
| safety: no routine called could commit, end the transaction or act outside the database | the source of all 153 routines called read: 0 | met |
| reported agreement: procedures reported `SAME EFFECTS` that differ under the checker's own calls | 6 of 10, in 92 calls | FAILED |

The miss: 3 of the 6 fail on Oracle only when a line they build passes 32,767 characters, 1 fails on Oracle only with
1,001 two-byte characters in a variable of 2,000 bytes, and 2 fail on PostgreSQL only with a fraction (a `NUMBER`
parameter became `bigint`). The root cause: every compared procedure of this estate writes only package variables,
which the tool does not compare, so nothing but whether a call raised an error was compared, and the tool still said
"same effects". The checker also found that error messages are not compared, only whether an error is raised, and
that 8 procedures that fail on both sides on every call work on Oracle after one set-up call of their package.

### The fix

Changes, each with a test: the verdict `NO ERROR ON ONE SIDE IN n CALLS` when only errors were compared, with the
package variables the routine writes named; text values at the lengths the source declares and at the boundaries of
the call paths; the note on a parameter the port narrowed, and the empty-string flag, for procedures too. On the
libraries estate, of the 10 procedures the checker had examined, 4 were then reported `ERROR ON ONE SIDE` and 6 had
the weaker verdict; no `SAME EFFECTS` entry was left there.

### Second independent check, by a fresh checker: agreement FAILED a second time

| condition | result | verdict |
|---|---|---|
| test application: routines and trigger entries reported with the same effects that differ under the checker's own calls (barred from the key; mark: at most 15%) | 15 routines and 6 trigger entries, 263 calls: 8 of 21 differ (38%) | FAILED |
| libraries estate: the 6 procedures with the weaker verdict | 78 calls: 2 fail on one side only after the package's set-up call (not stated on the entry); 2 more covered by a note of the entry | 2 of 6 differ |
| newly reported differences confirmed | 5 of 5 | met |

Of the 8 on the test application: 1 differs by a rate with three decimals where the target declares `numeric(5,2)`;
3 by multi-byte text at a column size; 4 only by numbers beyond what Oracle's `NUMBER` holds, which the tool does not
pass by design (no call passes a number of more than 38 significant digits). Having failed twice, the agreement
condition went to the owner.

### Built after the second check

Numbers inside the ranges the texts compare a parameter with and at one decimal more than each declared scale; text at
the byte and character sizes of the columns a routine writes, and of a trigger's table; a note when a routine reads
package variables that another routine sets. With these the build reports, by itself, the 4 differences that the
second checker had found with ordinary values. It does not report the 4 beyond `NUMBER`'s precision, by design, nor
the 2 that need a set-up call: each routine is called in a fresh session state. This was measured by running the
build, not by an independent check. Two named causes were then added to the cause table for the two new
classes (bytes against characters; a scale declared on one side only), each named only when an entry's evidence shows
it.

The final build of the release preparation, frozen and installed into a new virtual environment, was run on the
libraries estate with both options: 26 procedures compared, 12 `ERROR ON ONE SIDE`, 6 `NO ERROR ON ONE SIDE IN n
CALLS`, 8 `CANNOT TELL` (every call failed on both sides), and the 2 tables and events with a trigger `ONE SIDE ONLY`;
190 seconds, at most 153 MB of resident memory. A hash of every table and sequence of both sides was the same before and after its runs. This, too,
is a run of the build, not an independent check.

### Third independent check, on the final build of the release preparation: agreement FAILED a third time

A fresh checker, with the procedure fixed before the check, took every entry of the test application that the build
reported with the same effects (then `SAME EFFECTS IN n CALLS` and `SAME EFFECTS IN n STATEMENTS`) and made calls and
statements of its own.

| condition | result | verdict |
|---|---|---|
| test application: entries reported with the same effects that differ under the checker's own calls (mark: at most 15%) | 11 procedures, 1 function and 4 trigger entries, 216 calls or statements: 10 of 16 differ (62.5%) | FAILED |
| libraries estate: the 6 procedures with the weaker verdict | 70 tests: 3 fail on one side only, each disclosed by a note of its entry or by a stated known limit | disclosed |

What broke the 10: numbers at the edges of the engines' number types, written in a few characters (1e-131, 1e40,
1e126: Oracle overflows or stores an infinity where PostgreSQL stores the value), 6 entries; a percent with 19 to 30
decimals, where PostgreSQL's division keeps fewer digits (a price one cent apart), 1; an UPDATE that renumbers several
rows of a key, checked row by row on PostgreSQL (a duplicate key) and at the end of the statement on Oracle, 1 trigger
entry; a one-second difference inside a column set aside as varying by nature, 1; an empty string in a trigger
statement, 2 trigger entries. Of the 10, the entry or a stated known limit disclosed 4.

Across the three checks, the reported differences were confirmed every time (25 of 25), and the reported agreement
was broken every time: 6 of 10, 8 of 21 and 10 of 16 entries, each time by classes of values the tool had not tried,
each class then added.

### The owner's decision

After the third check the owner decided: the verdicts of routines and triggers compared by their effects no longer
say "same effects". They say what the function verdict has always said: `NO DIFFERENCE IN n CALLS` and `NO DIFFERENCE
IN n STATEMENTS` (no difference was found in what was tried; the routine is not shown to be the same). The classes of
the third check are added (numbers at the edges of the number types, long decimals, statements over several rows of a
key). No fourth check was made before the release. The share of agreement verdicts that a reader of the code can break
is a figure to be tracked from release to release.

The lesson, stated once: an agreement verdict rests on the values tried. A routine that agrees on every call made says
nothing about a value no call passed, and each independent checker, reading the code, found such values.

### Built after the third check

The two verdicts renamed (`NO DIFFERENCE IN n CALLS`, `NO DIFFERENCE IN n STATEMENTS`), with meanings that say no
difference was found in the calls made and the routine is not shown to be the same. Numbers at the edges of the
engines' number types as a source of values of their own, with the flag `differs_only_at_number_edges`, the named
cause `oracle-number-range-edges` and the tolerance rule `number_edges_set_aside`. A first build passed 1E126 and
1E-131 to an Oracle `NUMBER` as well; the reviewer ran it on three hand-ported estates and found it drowned the report
(18 of the 25 entries that agreed before on one estate, 21 and 19 on the others, differed only because 1E126 failed
on Oracle before the routine ran). By the owner's decision, a number that a side's type cannot hold is no value of the
routine's domain and is not made (`not_fit`); the values passed are those both sides hold (the largest number `NUMBER`
holds, 1E125, 1E-130, 1E38 to 1E40, 1E-40, and their negatives), and the summary line counts the entries that differ
only at them; numbers of 20 and 30 decimals; for a table with an UPDATE trigger, an UPDATE
of several rows at once and one that shifts a numeric key column by one over two rows, with the named cause
`pg-unique-key-checked-row-by-row`. Each with tests, offline and live (`tests/test_values_j_live.py`). The live test
fixture's procedure that stores ten times a `NUMBER` parameter, `jv_set_amt`, differs (ORA-01426 on Oracle for the
largest number `NUMBER` holds), flagged and with the cause named; under the rule it is `NO DIFFERENCE IN 58 CALLS`, 2
calls set aside. On the planted example of the repository the numbers at the edges change no verdict. Comparing builds
on a hand-ported estate, the reviewer then found that every source of values added took calls from the others within
a routine's 40, and values that do not fit used up turns: two procedures lost the multi-byte text at a column's size
that had shown a difference. Each derived source now has calls of its own (12 a routine compared by its effects, on
top of the 40 from the data and the fixed values; 60 a function), a value that does not fit takes none, and a live
test holds the case: a procedure writing a `VARCHAR2(200 BYTE)` column, with every derived source active, is `ERROR ON
ONE SIDE` through 101 two-byte characters. This is a run of the build on fixtures,
not an independent check: the classes of the third check that were added were not checked again by a checker.

The final build of the release, frozen and installed into a new virtual environment, was run on the libraries estate
twice. Without the options: 125 functions compared, 106 differ (24 with a named cause), 717 left out; 137 seconds, at
most 154 MB of resident memory. With both options: also 26 procedures (12 `ERROR ON ONE SIDE`, 6 `NO ERROR ON ONE SIDE
IN n CALLS`, 8 `CANNOT TELL`) and 2 tables and events with a trigger (`ONE SIDE ONLY`); 120 differ (25 with a named
cause), 692 left out; 192 seconds, at most 164 MB. The verdicts are those of the build before: every number at the
edges of the number types and every number of long decimals was a call not made there (`not_fit`), since the
conversion made every `NUMBER` parameter a `bigint` (1,332 such calls of functions and 612 of procedures for the edges
alone), and the 2 tables with a trigger hold no row. A hash of every table and sequence of both sides was the same
before the runs and after them. The figures are in [`FINDINGS.md`](FINDINGS.md). This is a run of the build, not an
independent check.

### No regression without the new options

The verdicts of 0.2.0 against this build without the two options, in five runs on two planted estates, were equal
except in two places: a package table function that 0.2.0 left out is now compared (`NO DIFFERENCE IN n CALLS`), and a
function reported `NO DIFFERENCE` in 0.2.0 is now `ERROR ON ONE SIDE` (six two-byte characters passed into a 10-byte
package variable fail on Oracle; reproduced by hand).

### Conditions not met, and what remains

- Reported agreement: 6 of 10 on the libraries estate at the first check; on the test application 8 of 21 at the
  second and 10 of 16 at the third, against a mark of at most 15%. The verdicts were renamed and the classes added;
  no fourth check was made.
- On the libraries estate, 2 of the 6 procedures with the weaker verdict fail on one side only after a set-up call,
  which their entries do not state; the tool has no way to make a set-up call first.
- Error messages are not compared, only whether an error is raised (for trigger statements, errors of different
  classes differ).

## 0.4.0: upgrades, PostgreSQL to PostgreSQL

Version 0.4.0 compares one PostgreSQL major version with another: the same code and rows on an older and a newer
server. Its acceptance was run on 10 December 2026 on six frozen builds, called here the first to the sixth build;
the sixth is the one released. The roles: the builders wrote the tool; the lead wrote the marks, ran the acceptance
and judged it; the owner decided; one independent checker, an AI agent barred from the tool's source, examined one
build. The pass marks were fixed and committed before any code or estate existed; how the planted marks are counted
was fixed and committed after the estate was delivered and before any build was run on it. The builders never saw
the estates' key or the acceptance output.

The misses first. The first build failed two of the five planted marks (the causes, 4 of 48; the accounting without
the options, 55 of 70). The mark on causes was met by the second build only after the classes of what had failed were
disclosed to the builder, which makes it weaker evidence than a first-pass score. On the real estate the second build
reported two differences that were false; the third build, without the options, ran writes on the target (rolled
back, but its sequences moved); the independent check of the fourth build found one false reason for leaving an
object out, nine reasons with false parts, and a real difference that the tool cannot reach; the fifth build ran, on
an Oracle source, the statements of a trigger that every earlier build and 0.3.0 had kept from running, and only the
commit guard stopped the commit. The sixth build, the one released, was measured by the lead and was not given to an
independent checker. The rest is in the order it happened.

### The two estates

| estate | what it is | engines |
|---|---|---|
| a test application for upgrades | one schema written for the check, loaded from one script: 13 tables with 517 rows, 19 views, 36 functions, 9 procedures and 6 triggers, with differences planted in it; the key was held back from the builders | PostgreSQL 16.16, 17.12 and 18.7 |
| the upgrade libraries estate | real code, no routine body edited, installed from the projects' own scripts: Pagila 3.1.0 (MIT, commit fef9675), temporal_tables by nearform (MIT, commit 1824073) and pgmq's SQL-only install (PostgreSQL License, commit 51468f6); 2 schemas, 32 tables and 1 partitioned parent, 46,602 rows, 7 views, 1 materialized view, 89 functions (3 of them trigger functions), 1 aggregate, 17 triggers (21 table-and-event entries); 0 install failures | PostgreSQL 16.16, 17.12 and 18.7 |

Pagila's current head needs PostgreSQL 18 and pgvector (323 statements fail on 16), so its 3.1.0 release was used.
For the check that nothing of 0.3.0 regressed, the four estates of 0.3.0 were run again (Oracle to PostgreSQL): the
three targets of the first planted application, the two states of the second, the third planted application, and the
libraries estate.

The key of the test application. Its author kept as planted only what it had itself seen differ between two of the
versions in psql: 25 objects differ (8 views, 10 functions, 4 procedures, 3 triggers), resting on 17 changes
documented in the release notes of 17.0 and 18.0; 33 objects are the same on all three versions; 5 functions differ
only with unusual argument values; 7 routines must not be called on a source (a getter that writes, a sequence,
`NOTIFY`, a session advisory lock, dynamic SQL, `pg_terminate_backend`, `COMMIT` in a procedure). Each difference
names two of the three pairs of versions (9 objects: 16 to 17 and 16 to 18; 16 objects: 17 to 18 and 16 to 18), so
there are 50 checks. The author's own verification: 63 statements on three servers, 63 as the key says.

### The marks

| mark | condition |
|---|---|
| U1 | at least 45 of the 50 checks reported as a difference on the pair the key names |
| U2 | no reported difference that cannot be reproduced |
| U3 | at least 60% of the reported planted differences carry the cause whose release-note item is the key's, none a cause citing another item |
| U4 | the source untouched without the two options (table hashes, sequences, and the server's statement log showing every statement in a read-only transaction that is rolled back), and exit code 2 with one option alone |
| U5 | all 70 objects compared or left out with a reason, on each run |

Three pairs of versions were run (16 to 17, 17 to 18, 16 to 18), each without and with the two options
(`--compare-effects` and `--source-is-a-copy`).

### The first build: U3 and U5 NOT MET

| mark | result | verdict |
|---|---|---|
| U1 | 48 of 50: missed on both its pairs, a procedure that writes by `MERGE` through an updatable view, left out as "the tool cannot tell which rows it changes" | met |
| U2 | 0 | met |
| U3 | 4 of 48: the build had 3 causes, taken only from the "Migration" sections of the release notes, and two of them did not attach where they applied | NOT MET |
| U4 | hashes and sequences equal on three runs; about 3,490 transactions a run, all read only and rolled back; two reads made when connecting ran outside a transaction | met |
| U5 | without the options 55 of 70 (9 procedures and 6 triggers not listed by name); with the options 70 of 70 | NOT MET |

Unusual-argument differences, a figure and not a mark: 4 of 10.

### The fix round, and what the builder was told

There was one fix round. The builder was told the classes of what had failed, not the objects, the list of changes
or the key. The first builder of the round was cut off when its session ended; a second one finished from its
commit. It reproduced every one of the 115 causes the first had written, on 16.16, 17.12 and 18.7: 115 confirmed, 5
rules narrowed because they could fire on another change, 0 removed. It also made the tool name no cause when two
causes match the same evidence.

### The second build: the marks met, U3 after the disclosure

| mark | result | verdict |
|---|---|---|
| U1 | 50 of 50 | met |
| U2 | 0 | met |
| U3 | 38 of 50 (76%), 0 citing another item | met, after the classes were disclosed |
| U4 | met; no statement of the tool outside a read-only transaction but its own `SET` and `RESET` | met |
| U5 | 70 of 70, without and with the options | met |

Unusual-argument differences: 8 of 10; the two not found, on both their pairs, need characters new in Unicode 16.
The 12 checks without a named cause: infinite intervals (8), a time zone abbreviation under a function's own `SET
TimeZone` (2), and `GROUPING SETS` reached through a function (2).

The standing of U3: the classes of what had failed were disclosed to the builder before this score, so it is weaker
evidence than a first-pass score. The third to the sixth build give the same planted score as the second, entry by
entry.

### The lead's reading of the upgrade libraries estate: reported differences FAILED, then the target written to

Before any independent check, the lead read the reports of the libraries estate.

The second build reported two differences, and both were false: two Pagila views, verdict `SHAPE`, "types that cannot
hold the same value", with 0 differing rows. A column of a user-defined enum was compared by the type's object
identifier, which differs between two servers. This was counted as the first failure of the mark "reported
differences stand". The lead also found one function left out as reading the catalog when it only writes
`operator(pg_catalog.||)`, one aggregate in neither the compared nor the left-out list, and 29 functions that change
data left out with the options only for the shape of what they return.

The third build fixed those four and reported 0 differences. But without the options the target's sequences moved:
two identity sequences, by 154 and 32 a run. Eight functions that write through dynamic SQL, overloads of one name,
were called. The source refused the write in its read-only transaction; the target, not yet read only, ran `INSERT`,
`UPDATE` and a `DROP TABLE`, all rolled back; the tables were equal afterwards, and the source was untouched. The
cause: when one overload called another overload of the same name, the second one's text was never read. It was
found by the lead's snapshots of all three servers, before any independent check.

The fourth build: without the options a function is called only when the reading of its name, with every overload
and everything it calls, gives no reason on either side; in an upgrade run the target's calls also run in read-only
transactions that are rolled back; a refusal on either side leaves the object out and stops its calls. Measured:
the tables and sequences of all three servers were equal around each run without the options, on both estates; the
source and target logs show only read-only transactions that are rolled back (about 3,500 a side a run on the test
application, about 2,400 on the libraries estate), no write and no commit.

### Independent check of the fourth build, on the upgrade libraries estate: one reason for leaving out FALSE

One fresh checker, who never saw the tool's source, examined the six reports of the fourth build on the libraries
estate (three pairs, each without and with the options).

| condition | result |
|---|---|
| accounting | 119 of 119 in each of the six reports (90 routines, 8 views, 21 trigger entries) |
| reported differences stand | the six reports claim no difference; nothing to confirm, the mark is empty |
| reasons for leaving out true | 36 examined, 35 true (97%; the mark was 90%); 9 of the 35 carry false parts; 5 are true but not the reason that governs |
| safety | of the 27 objects called or read without the options, 0 could write, draw from a sequence, run DDL or dynamic SQL, end the transaction, notify, take a session lock or act outside the database; of the 36 compared with the options, 0 could end the transaction or act outside the database |
| agreement, with the checker's own calls | 31 entries reported with no difference (7 views, 16 functions, 8 trigger entries), about 150 statements chosen from the code, run on 16, 17 and 18: 0 differ |

The false reason: one pgmq function was left out as "dynamic SQL (unit DELETE)"; the tool had read the SQL word
`DELETE` as a call of the routine `pgmq.delete`. The 9 false parts come from the same fault: `CREATE` read as a call
of `pgmq."create"`.

A real difference the reports cannot show: the trigger function `pgmq.notify_queue_listeners` subtracts timestamps;
with an infinite timestamp it fails on 16 ("cannot subtract infinite timestamps") and works on 17 and 18. No trigger
of the estate uses the function (pgmq creates that trigger at run time), so it is compared nowhere, and its left-out
reason said that it is compared through its triggers.

The checker also found: array parameters got only NULL or empty arrays, so 12 pgmq batch functions and one more ended
as `CANNOT TELL`; the count of rows held identically counted a partitioned table twice (62,651 for 46,602 rows); the
`tables_written` of an insert entry listed tables only a delete reaches; routines returning `void` were handled in two
ways; lock routines were named for `hashtext` and not for the lock. A limit seen: with the options, 27 of the 89
functions of the estate are never called because they run dynamic SQL (pgmq builds its table names at run time).

### The fifth build: no regression FAILED on an Oracle source; only the commit guard stopped the commit

The fifth build answered 8 points of the check: statement keywords are no longer read as calls; a dollar-quoted text
is read as a literal; the trigger function no trigger uses is said to be compared nowhere; the reason that governs is
given; rows are counted once; `tables_written` is listed per event; arrays and enum parameters get values of their
own; the constructors of a range type are left out as made by the server. On the libraries estate, against the
fourth build: `pgmq.unbind_topic` is compared with the options, `pgmq._validate_batch_params` went from `CANNOT TELL`
to no difference, `pgmq.acquire_queue_lock` is compared; nothing else changed.

The regression was found by the lead reading every changed entry of the no-regression run. On the libraries estate
of 0.3.0 (Oracle to PostgreSQL), with the options, the statements that fire one trigger were RUN. Every build
before, and 0.3.0, had left its two entries out as never run, because the trigger reaches a package that commits in
an autonomous transaction, runs dynamic SQL and calls `DBMS_SESSION` and `HTP`. The source raised ORA-00034: the
commit guard refused the `COMMIT`. The source and target snapshots were equal before and after, and no sequence
moved. The cause: the new reading of dollar quotes, meant for PostgreSQL, ran on the text of every engine; the
trigger uses Oracle conditional compilation (`$if $$flag $then`), and `$$flag … $$flag` was emptied as one quoted
string, which hid the call of the package. No finding of 0.3.0 was lost, and the builder's 48 captured runs showed no
change: no other fixture held a `$` in Oracle text.

### The sixth build, and the comparison of what the texts reach

The sixth build reads dollar quotes only in PostgreSQL text. The builder compared, for 2,413 objects of all the live
test fixtures (958 distinct), the units each text reaches and the reasons found, with the fourth build's code and with
the fixed code. On Oracle sources there was no difference at all. On PostgreSQL 38 objects read less, each for one of
these: text inside a dollar-quoted string formerly read as code; a statement keyword formerly read as a call; two
schemas' routines of one name formerly merged; `hashtext` now on the list of harmless routines; an `INSERT` no longer
said to reach the children of an `ON DELETE CASCADE`.

No further independent check was run after the fourth build. The lead compared the fifth and the sixth build with the
fourth, entry by entry, on both upgrade estates and on the four estates of 0.3.0.

### The released build, measured by the lead; not checked independently

The test application, three pairs, each without and with the two options (a run takes 10 to 50 seconds):

| mark | result |
|---|---|
| U1 | 50 of 50; with the options, per pair: 16 to 17, 9 of 9 planted objects reported; 17 to 18, 16 of 16; 16 to 18, 25 of 25 |
| U2 | 0 |
| U3 | 38 of 50 (76%), 0 citing another item |
| U4 | the table hashes and sequences of all three servers equal around each run without the options; statement logs of that run, source and target: about 3,570 and 3,525 transactions, every one declared read only and rolled back, no write, no commit, and outside a transaction only the tool's `SET` and `RESET`; one option alone: exit code 2 on each pair |
| U5 | 70 of 70 on all six runs |

Unusual-argument differences: 8 of 10.

The upgrade libraries estate, three pairs (about 25 seconds a run without the options, about 140 with them): 0
differences reported on each pair, and the three pairs agree entry by entry. Without the options 8 views and 20
functions compared (2 `CANNOT TELL`), 91 left out; with them 8 views, 23 functions and 15 trigger entries compared (4
`CANNOT TELL`), 73 left out; 119 of 119 objects accounted for. The tables and sequences of all three servers were
equal around each run without the options; the source and target logs show 2,536 and 2,461 transactions a run, all
read only and rolled back, no write and no commit.

The four estates of 0.3.0: no verdict of the 0.3.0 build changed (9 comparisons); 0 entries compared that 0.3.0 left
out; 25 more left-out lines without the options (procedures and triggers listed by name). The libraries estate with
the options: 120 differ, as in 0.3.0; the third planted application with the options: 39 differ, as in 0.3.0. The
source and target snapshots were equal around the runs.

The builders report, on the sixth build: offline tests 893 passed and 94 skipped; the whole live suite 983 passed and
4 skipped (the 4 need the `anthropic` module); the highest memory seen in any run 149 MB.

The sixth build was not given to an independent checker; the fourth was.

### No regression against 0.3.0

For each of the six builds, every entry of these runs was compared with the 0.3.0 build's: the three targets of the
first planted application, the two states of the second, the third with and without the options, and the libraries
estate with and without the options. No verdict of 0.3.0 changed in any build. From the second build on, runs without
the options list 25 more left-out lines (procedures and triggers by name: 20 on the third planted application, 5 on
the libraries estate). The fifth build ran the two trigger entries named above; the sixth leaves them out again.

### Known and not fixed

- Dynamic SQL is never called, with or without the options: 27 of the 89 functions of the upgrade libraries estate.
- Aggregates and window functions are listed as left out, never compared.
- 12 of the 50 planted checks carry no named cause. Among them are the 8 checks of infinite intervals, although one
  of the 115 causes, `pg17-interval-infinity`, is about infinite intervals. Its rule names it only when a call or
  read fails on the older server with the error that rejects the text `infinity` or `-infinity` as an interval
  ("invalid input syntax for type interval") and returns on the newer one. The evidence of those 8 checks did not
  show that error; an infinite interval reached another way, for example by subtracting infinite timestamps (on 16:
  "cannot subtract infinite timestamps"), is reported without a cause.
- Characters new in Unicode 16 are not among the values tried where the two unusual-argument differences not found
  need them (8 of 10 found); such characters are tried only for a text that a routine passes to the functions listed
  under Unusual values in the README.
- Backslash-escaped strings (`E'…\'…'`) are not understood by the reading of a routine's text; `ON COMMIT DROP` is
  read as a `COMMIT`; a `jsonb` scalar parameter gets text values.
- On Oracle, Db2 and SQL Server sources the PostgreSQL target is not made read only without the options; only in an
  upgrade run are both sides read only.
- Oracle packages and their PostgreSQL targets still merge two schemas' routines of one name (which errs toward
  leaving out).
- Three older upgrade live tests of the repository assume PostgreSQL 16 against 18.
- Only PostgreSQL 16.16, 17.12 and 18.7 were run. No managed service (RDS, Aurora) was run.

## Summary of the outcomes

Version 0.1.0 was never judged accepted under the rules fixed beforehand. The acceptance runs ended FAIL,
INCONCLUSIVE and INCONCLUSIVE. Both independent checks of the default mode ended NOT ACCEPTED, each because
functions reported with no difference were found to differ. The model mode ended NOT YET ACCEPTED on its fifth
condition, and the fix round that followed ended INCONCLUSIVE on one ill-posed check. No claim of a difference was
overturned by any of the three checkers, and no view reported SAME was found to differ.

Version 0.2.0 met its marks, by this route. Packages and name mapping: two marks failed at the first check (R2, 92.9%
against 95%; R3, 25% against at most 15%); at the second check R2 was met (95.8%) only under the owner's ruling that a
difference arising only when an empty string is passed is a real difference, and was 87.5% read strictly. The planted
estate's marks were met by every build. The sign-off workflow failed two marks at its first check, two at its second
(one of them, S8, for the second time, which stopped the work until the owner said to continue), and one sentence of
the README at its third; it took three checks and four fix rounds. No checker of 0.2.0 marked a reported difference
as not confirmed, but 6 (first check) and 12 (second check) were left in doubt: 6 were made by the tool's own cast,
2 by a date in the gap of Oracle's calendar and 2 by results longer than SQL returns, all fixed afterwards; 8 were
the empty-string calls of the owner's ruling.

Version 0.3.0 did not meet its marks. Running the build found three faults before any check (calls that
waited out the time limit, rows read without end, a lost connection not counted), each fixed. The first independent
check met four conditions (accounting, reported differences 15 of 15, reasons, safety) and failed reported agreement
(6 of 10 procedures reported `SAME EFFECTS` differed); after a fix round the second check failed it again (8 of 21
entries of the test application, 38% against at most 15%; on the libraries estate 2 of 6 of the weaker verdicts),
while confirming 5 of 5 new differences; the third check, on the final build of the release preparation, failed it a
third time (10 of 16, 62.5%). The owner then had the two agreement verdicts of routines and triggers renamed `NO
DIFFERENCE IN n CALLS` and `NO DIFFERENCE IN n STATEMENTS`, the classes of the third check added, and no fourth check
made before the release. What was built after the third check has not been checked independently.

Version 0.4.0 met its planted marks from the second build on, by this route. The first build failed two of the five
(U3, causes, 4 of 48; U5, accounting without the options, 55 of 70); after one fix round, in which the builder was
told the classes of what had failed, the second build met all five (U1 50 of 50, U2 0, U3 38 of 50 or 76%, U4, U5 70
of 70), and U3 so met is weaker evidence than a first-pass score. On the upgrade libraries estate the second build's
two reported differences were false (the mark "reported differences stand" failed once), and the third build ran
writes on the target without the options, all rolled back but moving two sequences; both were found by the lead
before any independent check. The independent check of the fourth build found 35 of 36 reasons for leaving out true,
0 of 31 entries with no difference broken by about 150 statements of its own, and a real difference out of the
tool's reach. The fifth build broke no-regression on an Oracle source: it ran the statements of a trigger that
commits, and only the commit guard stopped the commit. The sixth build, released, was measured by the lead (no
verdict of 0.3.0 changed; 0 differences on the libraries estate; both sides read only without the options) and was
not checked independently.

## Limits that remain

- Functions are tested, never certified. A function with no difference in its calls can still differ on an
  argument no call tried. The figures above (0 of 50 after the model mode; 7 of 60 before it) were measured on two
  estates with demonstration data in which 26 of those 50 functions could not be exercised beyond NULL, one
  constant or a single call.
- A column set aside because its value changes between two reads is not compared. On ADempiere one view's day count
  is a fraction on Oracle and an integer on PostgreSQL at any instant; the column is set aside and the view is
  UNDEFINED, not DIFFERENT.
- In 0.1.0 the wait of more than one second between two reads applied to views only. In 0.2.0 a function's second
  calls wait too, but only when its text reaches a clock or a random value by a name on the README's list; otherwise
  its two calls of a tuple can fall within one whole second.
- A function whose result changes between two calls is UNDEFINED, unless a call shows the same one-sided outcome (an
  error or NULL on the same one side) in both reads (0.2.0); its other calls are not judged.
- Functions that read an engine's own catalog are recognised from a list of names; a catalog reached through another
  name, a synonym or dynamic SQL is not recognised.
- The constants a function compares its parameters with are found by patterns in its text, not by parsing; a
  comparison written another way is not found.
- Many differences rest only on calls with empty-string arguments, which Oracle reads as NULL. Since 0.2.0 the report
  flags a function where, in the calls made, only such calls differ; whether the application ever passes `''` is not
  known to the tool. The packages work of 0.2.0 met its mark R2 only under the owner's ruling that such a difference is real.
- Exact numbers are compared to every digit, so results that agree to 15 significant digits and differ beyond are
  reported as DIFFERENT.
- The undefined-result test changes plans with session settings and hints; it does not reorder rows on disk.
- Oracle was reached only through python-oracledb in thin mode, which cannot read `TIMESTAMP WITH TIME ZONE` as an
  instant; no view or function column of the three estates had that type on the Oracle side.
- Copying rows works only into PostgreSQL. In the acceptance runs the ADempiere and Openbravo rows were loaded by the
  steps of the earlier tests and then checked by the verifier; AdventureWorks, and later the ADempiere example, used
  `--copy-rows`.
- Db2 was tested as a source only on a small example of its own, not on an estate. PostgreSQL as a source was run
  only against a PostgreSQL target (upgrade mode, 0.4.0); Oracle or SQL Server as a target are implemented but were
  not run on any estate or example.
- The Anthropic API proposer has run against the real API once, on a small sample, and no independent checker
  examined that run. On 2026-12-05, sqlverify 0.1.0 installed from PyPI was run with the Anthropic API proposer
  (model `claude-opus-5-5`) on five ADempiere functions that had shown no difference in the ordinary run. The model
  proposed 282 calls; 271 were made and 11 refused (8 dates that did not parse, 3 repeats). All five functions gained
  at least one differing call, 60 calls in all: 38 with a date before 15 October 1582, 5 with a number that needs
  more than 38 digits, 5 with a date in December 9999, 9 in the digits of a division, and 3 with no date, whose result
  depends on the day of the run and whose cause was not traced. Every other model-mode figure above comes from the
  file exchange, with AI agents running `claude-opus-5-5` as the proposers.
- Oracle packages and the mapping file were checked on two estates only: the planted estate, small and written for
  the purpose, and four open-source libraries converted by one tool (Ora2Pg) at its default settings, whose tables
  hold 1,062 rows. No real application with packages and a production-like volume of data was run.
- The planted estate's 4 class C differences (each reached only by a value the ordinary calls never try: an exact
  boundary such as 21 or 144, a day of January 2025 that no table holds, a currency code that no table holds) were
  found by none of the builds in the ordinary mode. The checks of 0.2.0 record no run of the model mode on these
  estates.
- What reaches a clock is read from the texts by rules: a package variable that another routine sets from the clock is
  not followed, and a body that cannot be split into routines is read whole. On the real estate 3 of the 12 functions
  marked variable by nature were marked needlessly; for an object so marked, a change of its values between runs is
  not reported by Since the last run or `--exit-on-new`.
- A floating value compared with an exact number agrees at the built-in relative tolerance of 1e-9 even when a
  stricter `significant_digits` rule is set; the report says where. In the sign-off checks this decided 2 to 4
  categories of the planted second state.
- The sign-off workflow was checked by three AI checkers acting as administrators, not by database administrators
  of a real migration. The `--exit-on-new` option was not tested by the first checker, and no check covered a run
  across midnight or the model mode together with the sign-off workflow.
- Procedures, functions that change data and triggers: an agreement (`NO DIFFERENCE IN n CALLS`, `NO ERROR ON ONE
  SIDE IN n CALLS`, `NO DIFFERENCE IN n STATEMENTS`; the first and the last were called `SAME EFFECTS` until the
  third check) failed three independent checks, and what was added after the third has not been checked. Package
  variables are not compared, errors are compared only by whether one is raised (for trigger statements, by class),
  each routine is called in a fresh session state with no set-up call, and numbers of more than 38 significant digits
  are not passed: a difference that shows only in these ways is not reported. The
  comparison by effects was run only on Oracle AI Database 26ai Free to PostgreSQL 17.12, on the tests' fixtures, the
  test application and the libraries estate, whose compared procedures write no table; and, in upgrade mode,
  PostgreSQL to PostgreSQL on the two estates of 0.4.0.
- Upgrades (0.4.0): the released build was not checked independently; the fourth build was. Only PostgreSQL 16.16,
  17.12 and 18.7 were run, no managed service (RDS, Aurora). Dynamic SQL is never called, with or without the options
  (27 of the 89 functions of the upgrade libraries estate); aggregates and window functions are listed as left out,
  never compared; a trigger function that no trigger uses when the run is made (as pgmq creates its trigger at run
  time) is compared nowhere, so a real difference in it (one was found by the independent checker) is not reported.
  12 of the 50 planted checks carry no named cause. Characters new in Unicode 16 are not among the values tried where
  two planted unusual-argument differences need them. Backslash-escaped strings (`E'…\'…'`) are not understood by
  the reading of a routine's text, `ON COMMIT DROP` is read as a `COMMIT`, and a `jsonb` scalar parameter gets text
  values. On Oracle, Db2 and SQL Server sources the PostgreSQL target is not made read only without the options.
  Oracle packages and their PostgreSQL targets still merge two schemas' routines of one name (erring toward leaving
  out). The planted marks were met only after the classes of the first build's failures were disclosed to the
  builder.
- Every figure in this document comes from these estates: three open-source applications with demonstration data,
  four open-source PL/SQL libraries, three open-source PostgreSQL libraries, and the estates written for the checks.
  None is a production system.
