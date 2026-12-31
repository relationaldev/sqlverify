"""The acceptance file (TOML, `--accept FILE`): the differences a person has accepted, and the tolerance rules.

    [rules]                          every rule off unless turned on here (see `tolerance`)
    significant_digits = 15          a whole number from 1 to 100
    trailing_blanks = true
    empty_string_as_null = true
    timestamps_to_the_second = true
    number_edges_set_aside = true

    [[accept]]                       one table per accepted object
    object = "c_invoice_v"           the object's name as the report writes it (a package function as
                                     package.function, an overload with its parameter types: pkg.label(number))
    kind = "view"                    optional: view or function (needed when a view and a function share the name)
    columns = ["discount"]           optional, views only: only these columns are accepted
    cannot_tell = "every statement"  optional, kind trigger only: accepts a table on which every statement was refused on both
                                     sides (CANNOT TELL), the start of its reason; needs a fingerprint
    fingerprint = "..."              the 16 characters that --write-acceptance writes for the object's code on both sides: when that
                                     code changes the entry does not fit any more. An entry without one goes on accepting
    reason = "..."                   required, not empty
    by = "..."                       required, not empty: who accepted it
    until = 2027-03-31               optional: the last day the entry holds (a TOML date or "YYYY-MM-DD")

A file that is not valid TOML, a table or key not listed above, a value of the wrong type, an entry without a reason
or a `by`, or two entries for one object stop the run before any connection (exit code 2); the message names the
entry. Nothing is ever accepted by a guess: an entry whose object is not found, is found twice, no longer differs,
lapsed, or differs outside its columns is listed with that kind, and its object still counts.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import tomllib
from dataclasses import dataclass, field
from typing import Any

from .tolerance import MAX_DIGITS, Rules
from .verdicts import CANNOT, DIFFERENT, DIFFERS

RULE_KEYS = ("significant_digits", "trailing_blanks", "empty_string_as_null", "timestamps_to_the_second",
             "number_edges_set_aside")
ENTRY_KEYS = ("object", "kind", "columns", "cannot_tell", "fingerprint", "reason", "by", "until")
KINDS = ("view", "function", "procedure", "trigger")

# the kinds of an entry that no longer fits (each listed in the report's section and in report.json)
NO_LONGER_DIFFERS = "no longer differs"
DOES_NOT_EXIST = "object does not exist"
LAPSED = "lapsed"
OUTSIDE_SCOPE = "differs outside the accepted scope"
AMBIGUOUS = "names more than one object"
LEFT_OUT = "object left out in this run"
NOW_DECIDED = "routine now has a verdict"
OTHER_CANNOT = "CANNOT TELL for another reason"
OTHER_TEXTS = "not for these texts"
NO_MARK = "the entry does not say for which texts it was signed, and would go on accepting the object after its code has changed"
CHANGED = "a text that the entry was signed for is another now"
AGAIN = ': read the object again, then write fingerprint = "%s" into the entry'
NO_FIT_KINDS = (OTHER_TEXTS, NOW_DECIDED, OTHER_CANNOT, NO_LONGER_DIFFERS, DOES_NOT_EXIST, LAPSED, OUTSIDE_SCOPE, AMBIGUOUS, LEFT_OUT)
APPLIED = "applied"
NOT_RUN = "object not run in this run (--recheck, --only, --exclude or --objects)"


class AcceptanceError(ValueError):
    """The acceptance file cannot be used (the run is not made: exit code 2)."""


@dataclass
class Entry:
    index: int  # 1-based, in the order of the file
    object: str
    reason: str
    by: str
    kind: str = ""
    columns: list[str] = field(default_factory=list)
    until: dt.date | None = None
    cannot_tell: str | None = None  # kind trigger: the start of the reason of a table on which every statement was refused
    fingerprint: str = ""  # `fingerprint.sign`: the mark of the code that was accepted

    @property
    def label(self) -> str:
        return "entry %d (object = %s)" % (self.index, _q(self.object))

    def as_dict(self) -> dict:
        d: dict[str, Any] = {"entry": self.index, "object": self.object, "reason": self.reason, "by": self.by}
        if self.kind:
            d["kind"] = self.kind
        if self.columns:
            d["columns"] = list(self.columns)
        if self.cannot_tell is not None:
            d["cannot_tell"] = self.cannot_tell
        if self.fingerprint:
            d["fingerprint"] = self.fingerprint
        if self.until is not None:
            d["until"] = self.until.isoformat()
        return d


@dataclass
class Acceptance:
    path: str  # the file's name as given on the command line, base name only in the reports
    sha256: str
    rules: Rules
    entries: list[Entry]

    def describe(self) -> dict:
        return {"file": os.path.basename(self.path), "path": self.path, "sha256": self.sha256,
                "rules": self.rules.describe(),
                "entries": len(self.entries)}


def _q(s: str) -> str:
    return '"%s"' % str(s).replace("\\", "\\\\").replace('"', '\\"')


def norm_name(s: str) -> str:
    """A name as entries and reports are matched: lower case, without blanks."""
    return re.sub(r"\s+", "", str(s)).lower()


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def load(path: str) -> Acceptance:
    """Read and check an acceptance file. Raises AcceptanceError, naming the entry, on anything it cannot use."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise AcceptanceError("cannot read the acceptance file %s: %s" % (path, e)) from e
    try:
        doc = tomllib.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as e:
        raise AcceptanceError("the acceptance file %s is not UTF-8 text: %s" % (path, e)) from e
    except tomllib.TOMLDecodeError as e:
        raise AcceptanceError("the acceptance file %s is not valid TOML: %s" % (path, e)) from e
    where = "the acceptance file %s" % path
    unknown = sorted(set(doc) - {"rules", "accept"})
    if unknown:
        raise AcceptanceError("%s holds %s; it may hold only [rules] and [[accept]] tables" % (
            where, ", ".join(_q(u) for u in unknown)))
    rules = _rules(doc.get("rules", {}), where)
    acc = doc.get("accept", [])
    if not isinstance(acc, list) or not all(isinstance(x, dict) for x in acc):
        raise AcceptanceError("%s: accept must be written as [[accept]] tables, one per object" % where)
    entries: list[Entry] = []
    seen: dict[str, list[tuple[str, int]]] = {}
    empty = [msg for msg in (_empty(i, e) for i, e in enumerate(acc, 1)) if msg]
    if empty:
        raise AcceptanceError("%s: %s; every entry needs a reason and who accepted it (by), written before the file "
                              "is used" % (where, "; ".join(empty)))
    for i, e in enumerate(acc, 1):
        entry = _entry(i, e, where)
        name = norm_name(entry.object)
        for kind, j in seen.get(name, []):
            if not kind or not entry.kind or kind == entry.kind:
                raise AcceptanceError("%s: %s names the same object as entry %d; write one entry per object" % (
                    where, entry.label, j))
        seen.setdefault(name, []).append((entry.kind, i))
        entries.append(entry)
    return Acceptance(path, hashlib.sha256(raw).hexdigest(), rules, entries)


def _rules(r: Any, where: str) -> Rules:
    if not isinstance(r, dict):
        raise AcceptanceError("%s: [rules] must be a table" % where)
    bad = sorted(set(r) - set(RULE_KEYS))
    if bad:
        raise AcceptanceError("%s: [rules] holds an unknown rule %s; the rules are %s" % (
            where, ", ".join(_q(b) for b in bad), ", ".join(RULE_KEYS)))
    n = r.get("significant_digits")
    if n is not None and (isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_DIGITS):
        raise AcceptanceError("%s: [rules] significant_digits must be a whole number from 1 to %d, not %r" % (
            where, MAX_DIGITS, n))
    for k in RULE_KEYS[1:]:
        if k in r and not isinstance(r[k], bool):
            raise AcceptanceError("%s: [rules] %s must be true or false, not %r" % (where, k, r[k]))
    return Rules(significant_digits=n, trailing_blanks=r.get("trailing_blanks", False),
                 empty_string_as_null=r.get("empty_string_as_null", False),
                 timestamps_to_the_second=r.get("timestamps_to_the_second", False),
                 number_edges_set_aside=r.get("number_edges_set_aside", False))


def _empty(i: int, e: dict) -> str:
    """'' unless the entry's reason or by is missing or empty: then what is missing, naming the entry."""
    miss = [k for k in ("reason", "by") if isinstance(e.get(k, ""), str) and not e.get(k, "").strip()]
    if not miss:
        return ""
    obj = e.get("object")
    return "entry %d%s has %s" % (i, " (object = %s)" % _q(obj) if isinstance(obj, str) else "",
                                  " and ".join("no %s" % k if k not in e else "an empty %s" % k for k in miss))


def _entry(i: int, e: dict, where: str) -> Entry:
    obj = e.get("object")
    label = "entry %d%s" % (i, " (object = %s)" % _q(obj) if isinstance(obj, str) else "")
    bad = sorted(set(e) - set(ENTRY_KEYS))
    if bad:
        raise AcceptanceError("%s: %s holds an unknown key %s; an entry holds %s" % (
            where, label, ", ".join(_q(b) for b in bad), ", ".join(ENTRY_KEYS)))
    if not isinstance(obj, str) or not obj.strip():
        raise AcceptanceError("%s: %s has no object (the name of the view or function, as the report writes it)" % (
            where, label))
    for k in ("reason", "by"):
        v = e.get(k)
        if v is None:
            raise AcceptanceError("%s: %s has no %s; every entry needs a reason and who accepted it (by)" % (
                where, label, k))
        if not isinstance(v, str):
            raise AcceptanceError("%s: %s: %s must be a text" % (where, label, k))
        if not v.strip():
            raise AcceptanceError("%s: %s: %s is empty; write %s before the file is used" % (
                where, label, k, "why the difference is accepted" if k == "reason" else "who accepted it"))
    kind = e.get("kind", "")
    if kind and kind not in KINDS:
        raise AcceptanceError("%s: %s: kind must be view or function, or procedure (a routine compared by its "
                              "effects), or trigger (a table and an event, TABLE:EVENT), not %r" % (where, label, kind))
    cols = e.get("columns")
    if cols is not None:
        if kind in ("function", "procedure", "trigger"):
            raise AcceptanceError("%s: %s: columns apply to a view only" % (where, label))
        if not isinstance(cols, list) or not cols or not all(isinstance(c, str) and c.strip() for c in cols):
            raise AcceptanceError("%s: %s: columns must be a list of one or more column names" % (where, label))
    untold, mark = e.get("cannot_tell"), e.get("fingerprint")
    if untold is not None and (kind != "trigger" or not isinstance(untold, str) or not untold.strip()):
        raise AcceptanceError("%s: %s: cannot_tell is the start of a reason, not empty, and goes with kind = \"trigger\": a table "
                              "and an event (TABLE:EVENT) of which every statement was refused on both sides" % (where, label))
    if mark is not None and (not isinstance(mark, str) or not re.fullmatch(r"[0-9a-f]{16}", mark)):
        raise AcceptanceError("%s: %s: fingerprint is the 16 characters (0-9, a-f) that --write-acceptance writes" % (where, label))
    until = e.get("until")
    if until is not None:
        if isinstance(until, dt.datetime):
            raise AcceptanceError("%s: %s: until must be a date (2027-03-31), without a time" % (where, label))
        if isinstance(until, str):
            try:
                until = dt.date.fromisoformat(until.strip())
            except ValueError as ex:
                raise AcceptanceError("%s: %s: until must be a date written YYYY-MM-DD, not %r" % (
                    where, label, until)) from ex
        elif not isinstance(until, dt.date):
            raise AcceptanceError("%s: %s: until must be a date written YYYY-MM-DD" % (where, label))
    return Entry(i, obj.strip(), e["reason"].strip(), e["by"].strip(), kind, [c.strip() for c in cols or []],
                 until, " ".join(untold.split()) if untold is not None else None, mark or "")


# ---------------------------------------------------------------- applying the entries to a run

def apply(acc: Acceptance, res: dict, today: dt.date) -> None:
    """Sets, on every object an entry accepts, `accepted` (the entry); lists every entry with its status in
    res["acceptance"]["entries"], and the entries that no longer fit in res["no_longer_fit"]. Nothing is accepted
    by a guess: the object must be found once, still differ (under the rules in force), the entry must not have
    lapsed, and, for an entry with columns, the view must be DIFFERENT in those columns only."""
    objs = res["objects"]
    by_name: dict[str, list[dict]] = {}
    for o in objs:
        by_name.setdefault(norm_name(o["name"]), []).append(o)
    left: dict[str, list[dict]] = {}
    for x in res.get("left_out", []):
        left.setdefault(norm_name(x["name"]), []).append(x)
    not_run: dict[str, list[dict]] = {}
    for x in res.get("not_selected", []):
        not_run.setdefault(norm_name(x["name"]), []).append(x)
    compared = {k.rstrip("s") for k in (res.get("settings") or {}).get("objects", ["views", "functions"])}
    out, no_fit = [], []
    for e in acc.entries:
        n = norm_name(e.object)
        hits = [o for o in by_name.get(n, []) if not e.kind or o["kind"] == e.kind]
        rec = e.as_dict()
        kinds: list[tuple[str, str]] = []  # (kind, detail)
        lapsed = e.until is not None and today > e.until
        if len(hits) > 1:
            kinds.append((AMBIGUOUS, "a %s; write kind = \"view\" or \"function\"" % " and a ".join(
                sorted(o["kind"] for o in hits))))
        elif not hits:
            nr = [x for x in not_run.get(n, []) if not e.kind or x["kind"] == e.kind]
            lo = [x for x in left.get(n, []) if not e.kind or x["kind"] == e.kind]
            if nr or (e.kind and e.kind not in compared) or (not e.kind and not {"view", "function"} <= compared):
                rec["status"] = NOT_RUN
                out.append(rec)
                continue
            if lo and not any(_one_side(x["reason"]) for x in lo):
                kinds.append((LEFT_OUT, lo[0]["reason"]))
            else:
                kinds.append((DOES_NOT_EXIST, ("not on both sides: %s" % lo[0]["reason"]) if lo else
                              "no %s of this name was compared" % (e.kind or "view or function")))
            if lapsed:
                kinds.append((LAPSED, "until %s" % e.until.isoformat()))
        else:
            o = hits[0]
            rec["verdict"] = o["verdict_text"]
            if lapsed:
                kinds.append((LAPSED, "until %s; the run started on %s" % (e.until.isoformat(), today.isoformat())))
            if e.cannot_tell is not None:
                if o["verdict"] != CANNOT:
                    kinds.append((NOW_DECIDED, "now %s; an entry with cannot_tell accepts no verdict" % o["verdict_text"]))
                elif not o.get("every_statement_failed") or not " ".join(str(o.get("reason")).lower().split()).startswith(e.cannot_tell.lower()):
                    kinds.append((OTHER_CANNOT, "now: %s" % o.get("reason", "")))
                elif not e.fingerprint:
                    kinds.append((OTHER_TEXTS, NO_MARK + AGAIN % o.get("signed", "")))
            elif o["verdict"] not in DIFFERS:
                kinds.append((NO_LONGER_DIFFERS, "now %s" % o["verdict_text"] + (
                    " (it differs strictly and agrees under the rules in force)"
                    if o.get("strict", {}).get("verdict") in DIFFERS else "")))
            elif e.columns:
                why = _outside(o, e.columns)
                if why:
                    kinds.append((OUTSIDE_SCOPE, why))
            if e.fingerprint and e.fingerprint != o.get("signed") and not kinds:
                kinds.append((OTHER_TEXTS, CHANGED + AGAIN % o.get("signed", "")))
            if not kinds:
                if not e.fingerprint:
                    rec["holds_no_code"] = True
                    rec.update({} if o.get("signed") else {"code_not_found": True})
                o["accepted"] = e.as_dict()
                rec["status"] = APPLIED
                out.append(rec)
                continue
        rec["status"] = kinds[0][0]
        rec["detail"] = kinds[0][1]
        if len(kinds) > 1:
            rec["also"] = [{"kind": k, "detail": d} for k, d in kinds[1:]]
        out.append(rec)
        no_fit.append({"entry": e.index, "object": e.object, "kind": kinds[0][0], "detail": kinds[0][1],
                       **({"also": rec["also"]} if len(kinds) > 1 else {})})
    res["acceptance"] = dict(acc.describe(), entries=out, applied=sum(r["status"] == APPLIED for r in out),
                             no_longer_fit=len(no_fit), hold_no_code=sum(bool(r.get("holds_no_code")) for r in out),
                             code_not_found=[r["object"] for r in out if r.get("code_not_found")])
    res["no_longer_fit"] = no_fit


def _one_side(reason: str) -> bool:
    return reason in ("only on the source", "only on the target", "not on the target") or \
        reason.startswith("no counterpart")


def _outside(o: dict, columns: list[str]) -> str:
    """'' when the view's difference lies within the accepted columns, else what lies outside them."""
    if o["kind"] != "view":
        return "columns are given, and the object is a function"
    if o["verdict"] != DIFFERENT:
        return "the view is now %s (%s), which columns cannot accept" % (o["verdict_text"], o.get("reason", ""))
    acc = {c.lower() for c in columns}
    diff = (o.get("evidence") or {}).get("differing_columns") or []
    out = [c for c in diff if c.lower() not in acc]
    if not diff:
        return "the view differs by rows on one side only, which columns cannot accept (no column differs)"
    return ("also in %s" % ", ".join(out)) if out else ""


def not_counted(o: dict) -> bool:
    """An object that does not count towards the exit code: it does not differ, or an entry accepts it."""
    return o["verdict"] not in DIFFERS or bool(o.get("accepted"))


__all__ = ["Acceptance", "AcceptanceError", "Entry", "load", "apply", "sha256_of", "norm_name", "NO_FIT_KINDS"]
