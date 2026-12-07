# Sample report

`report.md` and `report.json` as sqlverify 0.2.0 wrote them in a run of the README's Quickstart (AdventureWorks,
SQL Server 2022 to PostgreSQL 17.12, with `--copy-rows`, no acceptance file, no previous report) on 7 December 2026:
20 views compared, 11 `SAME ON n`, 7 `DIFFERENT`, 2 `SHAPE`, 1 left out; 759,240 rows in 68 tables held identically;
exit code 1; 41 seconds. `report.md` opens with the sign-off summary (not clean for sign-off: 9 objects differ and
are not accepted).

Nothing was trimmed for size: the two files are 21 KB and 1.2 MB. Most of `report.json` (about 800 KB) is the
fingerprint of one view, `person.vadditionalcontactinfo` (`SHAPE`), which keeps a 16-character hash of each of its
rows found on one side only, once for the strict reading and once for the reading under the rules (the README's
section Since the last run says why).

One change was made by hand: the evidence holds values from Microsoft's AdventureWorks sample data (MIT licence),
among them e-mail addresses of its fictitious people; each of them (3 in `report.md`, 18 in `report.json`) is
replaced by the text `[email removed]`. In every row where one was replaced, the two sides held the same address, or
an address against NULL, and the replacement keeps that. The connection addresses are those of the local containers
of that run; no password is written in a report.
