"""The names of the PostgreSQL databases the live tests create: the name a test gives, after the prefix in
SQLVERIFY_TEST_PG_DB_PREFIX (empty by default), so that the live tests can run on a shared server where the tester may
create and use only databases whose names start with a prefix of their own (CONTRIBUTING.md)."""
from __future__ import annotations

import os
import re


def pg_database(name: str) -> str:
    prefix = os.environ.get("SQLVERIFY_TEST_PG_DB_PREFIX", "")
    if not re.fullmatch(r"[a-z0-9_]*", prefix):
        raise ValueError("SQLVERIFY_TEST_PG_DB_PREFIX may hold only lower-case letters, digits and '_'")
    return prefix + name


# 0.3.0: every numeric parameter also takes numbers at the edges of the engines' number types (the largest number
# Oracle's NUMBER holds, 1E125, 1E-130, ...; 1E126 and 1E-131 are not made, beyond NUMBER), and every trigger's table
# gets two statements writing one. A routine that multiplies or divides often computes past Oracle's limit with them.
# The live tests written for other behaviour whose fixtures do so run with the rule that sets those calls aside
# (`number_edges_set_aside`), so that what they check is read as before; `only_edges_set_aside` then checks that the
# rule set aside nothing but such calls (an object that differs strictly and not under the rule is flagged
# differs_only_at_number_edges).
EDGES_RULE = "[rules]\nnumber_edges_set_aside = true\n"


def edges_rule(folder: str) -> list[str]:
    """The options that run a fixture under the rule number_edges_set_aside (an acceptance file of that rule alone)."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "edges_rule.toml")
    with open(path, "w", encoding="utf-8") as f:
        f.write(EDGES_RULE)
    return ["--accept", path]


DIFFERS = ("DIFFERENT", "SHAPE", "ERROR ON ONE SIDE", "DIFFERENT EFFECTS", "ONE SIDE ONLY")


def only_edges_set_aside(res: dict) -> int:
    """Every object that differs strictly and not under the rules differs, strictly, only in calls (or statements) at
    the edges of the number types. Returns how many such objects there are."""
    n = 0
    for o in res.get("objects", []):
        st = o.get("strict") or {}
        if st.get("verdict", o["verdict"]) in DIFFERS and o["verdict"] not in DIFFERS:
            assert st.get("differs_only_at_number_edges"), (o["name"], o["verdict"], st)
            n += 1
    return n
