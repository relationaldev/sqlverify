# How sqlverify was checked

This document gives the evidence behind the claims in the README: what the verifier was run on, how its verdicts
were checked, what failed along the way, what was changed in response, and what remains open. It is written from
the records of the build and of its checks, which took place on 4 December 2026 (the ADempiere example on 5
December), on one laptop, against local containers.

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

## Summary of the outcomes

The verifier was never judged accepted under the rules fixed beforehand. The acceptance runs ended FAIL,
INCONCLUSIVE and INCONCLUSIVE. Both independent checks of the default mode ended NOT ACCEPTED, each because
functions reported with no difference were found to differ. The model mode ended NOT YET ACCEPTED on its fifth
condition, and the fix round that followed ended INCONCLUSIVE on one ill-posed check. No claim of a difference was
overturned by any of the three checkers, and no view reported SAME was found to differ.

## Limits that remain

- Functions are tested, never certified. A function with no difference in its calls can still differ on an
  argument no call tried. The figures above (0 of 50 after the model mode; 7 of 60 before it) were measured on two
  estates with demonstration data in which 26 of those 50 functions could not be exercised beyond NULL, one
  constant or a single call.
- A column set aside because its value changes between two reads is not compared. On ADempiere one view's day count
  is a fraction on Oracle and an integer on PostgreSQL at any instant; the column is set aside and the view is
  UNDEFINED, not DIFFERENT.
- The wait of more than one second between two reads applies to views only; a function's two calls of a tuple can
  fall within one whole second.
- One call whose result changes makes a whole function UNDEFINED, and its other calls are not judged.
- Functions that read an engine's own catalog are recognised from a list of names; a catalog reached through another
  name, a synonym or dynamic SQL is not recognised.
- The constants a function compares its parameters with are found by patterns in its text, not by parsing; a
  comparison written another way is not found.
- Many differences rest only on calls with empty-string arguments, which Oracle reads as NULL; the report does not
  say which reading a difference needs.
- Exact numbers are compared to every digit, so results that agree to 15 significant digits and differ beyond are
  reported as DIFFERENT.
- The undefined-result test changes plans with session settings and hints; it does not reorder rows on disk.
- Oracle was reached only through python-oracledb in thin mode, which cannot read `TIMESTAMP WITH TIME ZONE` as an
  instant; no view or function column of the three estates had that type on the Oracle side.
- Copying rows works only into PostgreSQL. In the acceptance runs the ADempiere and Openbravo rows were loaded by the
  steps of the earlier tests and then checked by the verifier; AdventureWorks, and later the ADempiere example, used
  `--copy-rows`.
- Db2 was tested as a source only on a small example of its own, not on an estate. PostgreSQL as a source, and Oracle
  or SQL Server as a target, are implemented but were not run on any estate or example.
- The Anthropic API proposer has run against the real API once, on a small sample, and no independent checker
  examined that run. On 2026-12-05, sqlverify 0.1.0 installed from PyPI was run with the Anthropic API proposer
  (model `claude-opus-5-5`) on five ADempiere functions that had shown no difference in the ordinary run. The model
  proposed 282 calls; 271 were made and 11 refused (8 dates that did not parse, 3 repeats). All five functions gained
  at least one differing call, 60 calls in all: 38 with a date before 15 October 1582, 5 with a number that needs
  more than 38 digits, 5 with a date in December 9999, 9 in the digits of a division, and 3 with no date, whose result
  depends on the day of the run and whose cause was not traced. Every other model-mode figure above comes from the
  file exchange, with AI agents running `claude-opus-5-5` as the proposers.
- Every figure in this document comes from three estates. They are open-source applications with demonstration
  data, not production systems.
