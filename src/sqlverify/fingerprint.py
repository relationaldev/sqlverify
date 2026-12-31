"""Fingerprints: what an object that differs found, in one value that two runs can compare.

A fingerprint is recorded on every object whose reading differs (DIFFERENT, SHAPE, ERROR ON ONE SIDE), once for its
strict reading (under "strict") and once for its reading under the rules in force (the record's own), so that Since
the last run can tell a repair that changed a fault from a fault left as it was (`history.category`). It is built
over everything the object found, never over the few rows or calls a report shows as evidence:

    function  every call not in agreement in that reading (outcome differs, error_source, error_target or
              not_comparable; a call that agrees under a rule in force is in agreement in the reading under the
              rules; for a function whose values are not repeatable, only the calls with a stable one-sided
              outcome; a call proposed by the model mode never): each as its arguments, its outcome, and the two
              results (a value as the comparison reads it, an error by the first line of its message); a call with
              a stable one-sided outcome as its arguments, its outcome, the side and that side's result only (the
              other side's value moves by nature);
    view      every row found on one side only (each with its side, the whole row as the comparison reads it, over
              the columns compared: those set aside because they change between reads are not), the names of the
              columns that differ, the row counts and the column names and types of both sides; for a view that
              fails on one side, that side and the first line of its error.

Each item is written as canonical JSON (keys sorted) and the items are sorted before they are hashed (SHA-256), so a
fingerprint does not depend on the order in which an engine returned rows or the tool made calls: two runs on
unchanged databases give the same fingerprint. An object VARIABLE BY NATURE (its text reaches a clock or a random
value: `clock`) keeps only what is stable: a function its calls with a stable one-sided outcome, a view the side that
fails and its error (`stable_items`), nothing of its rows (`of_variable_view`). Objects UNDEFINED ON THIS DATA or CANNOT TELL, and objects in
agreement, get none. A view also keeps the short hashes of its differing rows (up to MAX_ROW_HASHES), so that Since the
last run can say how many rows differ that did not before.

`sign` gives every object that an entry of the acceptance file can accept a mark of its code (`signed`, 16 characters): over
the definitions, on both sides, of the object (for the triggers of a table: of each of them and its function) and of all code
of the schemas read that they name, to any depth. An entry that holds another one is not for this code.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from typing import Any

from .compare import normalize
from .verdicts import DIFFERS

FOUND = ("differs", "error_source", "error_target", "not_comparable")
MAX_ROW_HASHES = 20000  # differing rows of a view whose short hashes are kept; beyond, only the fingerprint
SHORT = 16  # hex characters of a row's short hash


def _canon(x: Any) -> str:
    return json.dumps(x, sort_keys=True, default=str, ensure_ascii=False, separators=(",", ":"))


def _digest(items: list[str]) -> str:
    h = hashlib.sha256()
    for it in sorted(items):
        h.update(it.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def first_line(error: Any) -> str:
    return str(error or "").strip().splitlines()[0][:300] if str(error or "").strip() else ""


def result(x: Any) -> Any:
    """A call's result as a fingerprint reads it (a shown call's "source" or "target")."""
    if isinstance(x, dict) and "error" in x:
        return {"error": first_line(x["error"])}
    if isinstance(x, dict) and "not_called" in x:
        return {"not_called": True}
    return normalize(x)


def call_item(c: dict) -> str:
    """One call of a function (as listed in a record's "calls"). A call with a stable one-sided outcome in a function
    whose values are not repeatable is written without the values that move: its arguments, its outcome, which side
    fails or returns NULL, and that side's error."""
    sd = c.get("stable_difference")
    if sd:
        side = "source" if sd.endswith("source") else "target"
        return _canon([normalize(c.get("values")), c.get("outcome"), sd, result(c.get(side))])
    return _canon([normalize(c.get("values")), c.get("outcome"), result(c.get("source")), result(c.get("target"))])


def found_calls(o: dict) -> list[dict]:
    """The calls of a function record that are not in agreement in its reading (see the module text)."""
    out = [c for c in o.get("calls") or [] if c.get("outcome") in FOUND and not c.get("agrees_under") and
           c.get("origin") != "proposed"]
    if o.get("not_repeatable") or o.get("variable_by_nature"):
        out = [c for c in out if c.get("stable_difference")]
    return out


def stable_items(o: dict) -> list[str]:
    """What is stable of an object variable by nature (its text reaches a clock or a random value), as sorted
    canonical items: a function's calls whose two reads show the same one-sided outcome (`call_item`); a view's side
    that fails and the first line of its error. Never a value, a row, a row count or a column that differs."""
    if o.get("kind") in ("function", "procedure", "trigger"):
        return sorted(call_item(c) for c in o.get("calls") or [] if c.get("outcome") in FOUND and
                      not c.get("agrees_under") and c.get("origin") != "proposed" and c.get("stable_difference"))
    if o.get("verdict") == "ERROR ON ONE SIDE":
        e = o.get("errors") or {}
        side = "source" if e.get("source") else "target"
        return [_canon(["error", side, first_line(e.get(side) or "")])]
    return []


def of_variable_view() -> dict:
    """The fingerprint of a view variable by nature that differs other than by an error on one side: nothing of its
    rows (their values may move between runs), so the same on every run."""
    return {"sha256": _digest([]), "items": 0, "of": "nothing kept: its values depend on the clock or on chance"}


def of_calls(calls: list[dict]) -> dict:
    items = [call_item(c) for c in calls]
    return {"sha256": _digest(items), "items": len(items), "of": "calls not in agreement"}


def row_hash(side: str, row: list) -> str:
    return hashlib.sha256(_canon([side, row]).encode("utf-8")).hexdigest()[:SHORT]


def of_rows(only_source: list, only_target: list, differing_columns: list, shape: Any) -> dict:
    """A view: its rows on one side only (already in the form the comparison reads), the columns that differ, and
    its shape (row counts, column names and types)."""
    rows = [_canon(["source", r]) for r in only_source] + [_canon(["target", r]) for r in only_target]
    items = rows + [_canon(["columns", sorted(str(c) for c in differing_columns)]), _canon(["shape", shape])]
    out: dict[str, Any] = {"sha256": _digest(items), "items": len(rows), "of": "rows on one side only"}
    if len(rows) <= MAX_ROW_HASHES:
        out["rows"] = sorted([row_hash("source", r) for r in only_source] +
                             [row_hash("target", r) for r in only_target])
    return out


def of_error(side: str, error: str) -> dict:
    items = [_canon(["error", side, first_line(error)])]
    return {"sha256": _digest(items), "items": 1, "of": "an error on one side"}


def _definitions(cats: tuple) -> dict[str, set]:
    """Lower-case name (of a trigger: its table's too) -> the definitions of that name in the catalogs of one side."""
    out: dict[str, set] = {}
    for cat in cats:
        for x in [*cat.functions, *cat.views.values(), *cat.packages.values(), *cat.triggers]:
            text = "\n".join(str(getattr(x, f.name)) for f in dataclasses.fields(x) if f.name not in (
                "overload", "valid", "status", "spec_status", "body_status", "routines", "pipelined"))
            for n in {x.name.lower(), *([x.table[1]] if hasattr(x, "table") else [])}:
                out.setdefault(n, set()).add(text)
    return out


def _named(text: str, words: set, odd: list) -> set:
    """The names of `words` that stand in a text (lower case); odd: those that hold a blank, a hyphen .., looked for as they are."""
    return set(re.findall(r"[\w$#]+", text)) & words | {n for n in odd if n in text or n.replace('"', '""') in text}


def sign(objs: list[dict], source: tuple, target: tuple) -> None:
    objs = [o for o in objs if o.get("strict", o).get("verdict") in DIFFERS or o.get("verdict") in DIFFERS or o.get("every_statement_failed")]
    sides = [_definitions(c) for c in (source, target)] if objs else []
    odd = [[n for n in s if re.search(r"[^\w$#]", n)] for s in sides]
    names: dict[tuple, set] = {}  # the names in a definition, read once
    for o in objs:
        items: list[str] = []
        for side, known, others in zip(("source", "target"), sides, odd):
            todo = sorted(_named(str(o.get(side) or o["name"]).lower(), known.keys(), others))
            seen = set(todo)
            for n in todo:  # grows while it is read
                for t in sorted(known.get(n, ())):
                    if (side, t) not in names:
                        names[side, t] = _named(t.lower(), known.keys(), others)
                    items.append(side + "\n" + t)
                    new = names[side, t] - seen
                    seen |= new
                    todo += sorted(new)
        if items:
            o["signed"] = _digest(items)[:SHORT]


__all__ = ["sign", "of_calls", "of_rows", "of_error", "of_variable_view", "found_calls", "stable_items", "call_item", "FOUND",
           "MAX_ROW_HASHES"]
