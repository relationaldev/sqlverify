"""The verdicts, one per object."""
from __future__ import annotations

SAME = "SAME ON n"
NO_DIFFERENCE = "NO DIFFERENCE IN n CALLS"  # a function: every call made agreed; other calls may still differ
DIFFERENT = "DIFFERENT"
ERROR1 = "ERROR ON ONE SIDE"
SHAPE = "SHAPE"
UNDEFINED = "UNDEFINED ON THIS DATA"
CANNOT = "CANNOT TELL"
ORDER = (DIFFERENT, SHAPE, ERROR1, UNDEFINED, CANNOT, SAME, NO_DIFFERENCE)
DIFFERS = (DIFFERENT, SHAPE, ERROR1)  # the verdicts that make the exit code 1
AGREES = (SAME, NO_DIFFERENCE)  # no difference found
UNDECIDED = (UNDEFINED, CANNOT)  # counted apart from the objects that differ


def text(verdict: str, n: int = 0) -> str:
    if verdict == SAME:
        return "SAME ON %d" % n
    if verdict == NO_DIFFERENCE:
        return "NO DIFFERENCE IN %d CALLS" % n
    return verdict
