# Sample report

`report.md` and `report.json` as sqlverify 0.1.0 wrote them in a run of the README's Quickstart (AdventureWorks,
SQL Server 2022 to PostgreSQL 17.12, with `--copy-rows`) on 5 December 2026: 20 views compared, 11 `SAME ON n`,
7 `DIFFERENT`, 2 `SHAPE`, 1 left out; exit code 1; 41 seconds.

Nothing was trimmed for size: the two files are 21 KB and 138 KB. One change was made by hand: the evidence holds
values from Microsoft's AdventureWorks sample data (MIT licence), among them e-mail addresses of its fictitious
people and stores; each of them (9 in `report.md`, 22 in `report.json`) is replaced by the text `[email removed]`.
In every row where one was replaced, the two sides held the same address, or an address against NULL, and the
replacement keeps that. The connection addresses are those of the local containers of that run; no password is
written in a report.
