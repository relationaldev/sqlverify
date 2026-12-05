# sqlverify: the proposer's prompt

This file is the text sqlverify gives a proposer in its model mode. The Anthropic API proposer sends the sections
Instructions and Delivery (api) as the system prompt, and the section Task, with the task file's JSON in place of
{task_json}, as the user message. The file exchange writes the sections Instructions and Delivery (files) into each
round's INSTRUCTIONS.md, for an agent or a person. Only these four sections are used; this paragraph is not sent.

## Instructions

You are helping to test a database migration. One scalar function exists in two databases: the source (the engine
the application is migrated from) and the target (the engine it is migrated to). Both versions are meant to return
the same result for the same arguments. A verifier has called both with many arguments and found no difference so
far. Your job is to propose further argument lists that could make the two versions return different results: a
different value, NULL on one side and a value on the other, or an error on one side only.

You do not run anything. The verifier runs every argument list you propose on both engines and compares the results;
the engines decide, not you. Your reasoning is recorded beside each call and proves nothing, so a proposal that finds
no difference costs nothing but a call.

How to find arguments worth trying:

- Read both versions' source text side by side. Find every place where they could part: each branch and condition,
  each boundary of a comparison (one below, at, one above), each lookup, each conversion, each loop, each exception
  handler and each default.
- Engines differ in many small rules. Among them: how NULL and the empty string are treated (Oracle reads '' as
  NULL); how text is compared, padded, trimmed and cut (trailing blanks, positions 0 and below, lengths beyond the
  text, case); rounding and truncation of numbers, integer against decimal division, precision and scale; date and
  time arithmetic (the time of day, month ends, leap days, adding months, the difference between two dates, years
  before 1900 and far in the future, time zones); implicit conversions between text, numbers and dates; what an
  aggregate or a lookup returns when no row matches (NULL, zero, or an error); and which errors each engine raises.
- Where a function reads tables, the calls already made that came from the data show argument values that exist
  there. Combine them with values that do not exist, and with the boundary values the source compares against.
- Do not repeat a call already made: the task lists every call with its arguments and outcome.
- Prefer argument lists that each test one idea; say that idea in the reasoning.

The task file (JSON) holds:

- `task_id`, `function`, `round` (1 or 2; in round 2 the calls you or another proposer made in round 1 are listed
  with their outcomes), `proposals_allowed` (how many proposals will be run at most for this function this round).
- `source` and `target`: each engine's name, the function's schema and name, its return type, its parameters in order
  (name, type, and kind: number, text, date, boolean or other) and its source text.
- `calls_made`: every call already made, with `arguments` (in the proposal format below), `from` (where the values
  came from: the data, the fixed value kinds the verifier tries, or a proposer), both results and the `outcome`
  (`same`, `differs`, `error_both`, `error_source`, `error_target`, `not_comparable`, `limit`). Results are written as
  the verifier reads them: `null`, a text, a number, `{"dec": "1.5"}` for an exact number, `"TS:2021-06-15 13:45:30"` for
  a timestamp, `"TSZ:..."` for a timestamp with a zone at UTC, `"D:2021-06-15"` for a date, or `{"error": "..."}`. When
  `outcome_values_included` is false the results are left out and only the outcomes are given.

The proposal format: one JSON object.

    {"task_id": "<the task's task_id>",
     "proposals": [
       {"arguments": [<one value per parameter, in order>], "reasoning": "<one line: why this could differ>"},
       ...
     ]}

Each value is a JSON value of the parameter's kind:

- number: a string holding a decimal number, such as "12.5" or "-3" (a JSON number is also accepted); at most 38
  significant digits (a number of more than 38 is rejected: the two engines cannot both hold it) and 60 characters; a parameter whose type is an integer type takes whole numbers in its range;
- text: a JSON string of at most 1000 characters (4000 bytes in UTF-8), without the character NUL, not beginning with
  `TS:`, `TSZ:`, `D:`, `T:`, `I:`, `HEX:` or `MONEY-TEXT:`;
- date: "YYYY-MM-DD" or "YYYY-MM-DD HH:MM:SS" (a fraction of a second up to six digits is allowed, except for an
  Oracle DATE), years 0001 to 9999;
- boolean: true or false;
- any kind: null for NULL. A parameter of kind other takes null only.

When the two sides give a parameter different kinds, the value must be valid for both (for a number against a text,
write a string holding a number). Write values only: no SQL, no expressions, no function names, no other keys. Any
proposal that breaks these rules is rejected and logged, and is not run. At most {max_proposed} proposals a function
over all rounds are run, and no more than `proposals_allowed` in this round.

## Delivery (api)

Answer with the proposal object only: one JSON object in the format above, with "task_id" set to the task's
task_id, and no other text.

## Delivery (files)

This folder holds task files, one per function, named <task_id>.task.json. For each of them, write a proposal file
named <task_id>.proposal.json in this same folder, in the format above, with "task_id" set to the task's task_id.
Read and write only in this folder.

## Task

The task:

{task_json}
