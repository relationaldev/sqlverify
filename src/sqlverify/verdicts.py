"""The verdicts, one per object."""
from __future__ import annotations

SAME = "SAME ON n"
# a function, or a routine compared by its effects, outputs or rows (the entry's `compared_by` says which): no
# difference was found in the calls made; the routine is not shown to be the same, other calls may still differ
NO_DIFFERENCE = "NO DIFFERENCE IN n CALLS"
DIFFERENT = "DIFFERENT"
ERROR1 = "ERROR ON ONE SIDE"
SHAPE = "SHAPE"
UNDEFINED = "UNDEFINED ON THIS DATA"
CANNOT = "CANNOT TELL"
# phase 3: a routine compared by its effects (what it returns and the rows it changes, in rolled-back transactions);
# when no call made differs, it is NO DIFFERENCE IN n CALLS, as for a function
DIFFERENT_EFFECTS = "DIFFERENT EFFECTS"
# a routine compared by its effects whose calls showed nothing but whether they raised an error (no row changed, no
# value or row handed back, on either side): only that was compared, and no call raised one on one side only
NO_ERROR_ONE_SIDE = "NO ERROR ON ONE SIDE IN n CALLS"
# a table and an event compared by the effects of the statements run on it (its triggers): no difference was found in
# the statements run; the triggers are not shown to do the same
NO_DIFFERENCE_STATEMENTS = "NO DIFFERENCE IN n STATEMENTS"
# a table and an event whose triggers exist on one side only: a finding by itself, whatever the statements showed
ONE_SIDE_ONLY = "ONE SIDE ONLY"
ORDER = (DIFFERENT, SHAPE, ERROR1, UNDEFINED, CANNOT, SAME, NO_DIFFERENCE, DIFFERENT_EFFECTS, NO_ERROR_ONE_SIDE,
         NO_DIFFERENCE_STATEMENTS, ONE_SIDE_ONLY)
DIFFERS = (DIFFERENT, SHAPE, ERROR1, DIFFERENT_EFFECTS, ONE_SIDE_ONLY)  # the verdicts that make the exit code 1
AGREES = (SAME, NO_DIFFERENCE, NO_DIFFERENCE_STATEMENTS, NO_ERROR_ONE_SIDE)  # no difference found
UNDECIDED = (UNDEFINED, CANNOT)  # counted apart from the objects that differ


def text(verdict: str, n: int = 0) -> str:
    if verdict == SAME:
        return "SAME ON %d" % n
    if verdict == NO_DIFFERENCE:
        return "NO DIFFERENCE IN %d CALLS" % n
    if verdict == NO_DIFFERENCE_STATEMENTS:
        return "NO DIFFERENCE IN %d STATEMENTS" % n
    if verdict == NO_ERROR_ONE_SIDE:
        return "NO ERROR ON ONE SIDE IN %d CALLS" % n
    return verdict
