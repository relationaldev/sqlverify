"""After the comparisons: the acceptance file applied, the comparison with the last run, the exit code, and the
sign-off summary that heads both reports.

Exit code (the last step of a run that could be made):
    0  no object differs (under the rules in force) unless an entry of the acceptance file accepts it;
    1  at least one object differs and is not accepted; with --exit-on-new, at least one object differs, is not
       accepted, and is NEW, CHANGED or APPEARED since the previous report;
    2  the run could not be made (set by the command line: a usage or file error, a connection that failed, one and
       the same database on both sides), or it was made and compared nothing (its reports are written): so ends every
       run without the statement that both databases are copies (`runner.Settings.copies`).
Without --accept and --exit-on-new this is the exit code of 0.1.0: 1 when an object differs.

The run is clean for sign-off when something was compared, no object differs that is not accepted, every object paired
on both sides was run (no --recheck, --only, --exclude, and both views and functions), no table changed during the
function calls, no table with triggers was one on which every statement failed on both sides, and every constant that a
routine compares a parameter with was tried.
"""
from __future__ import annotations

import collections
import dataclasses
import datetime as dt
from typing import Any

from . import acceptance, functions, history, timeouts
from .verdicts import CANNOT, DIFFERS, UNDEFINED


REFUSED = "every statement failed on both sides"  # the start of the reason (`functions.both_failed_text`)
ROWS_NOT_READ = "not read"  # rows.mode of a run that read the catalogs only


def _day(stamp: str) -> dt.date:
    try:
        return dt.date.fromisoformat(str(stamp)[:10])
    except ValueError:
        return dt.datetime.now(dt.timezone.utc).date()


def finish(res: dict, s: Any) -> None:
    objs = res["objects"]
    if res.get("catalogs_only"):  # nothing was compared: no entry to apply, no last run to compare with
        s = dataclasses.replace(s, acceptance=None, previous=None)
    if s.acceptance is not None:
        acceptance.apply(s.acceptance, res, _day(res["started"]))
    if s.previous is not None:
        res["since_last_run"] = history.compare(s.previous, res)
    differ = [o for o in objs if o["verdict"] in DIFFERS]
    counted = [o for o in differ if not o.get("accepted")]
    if s.exit_on_new and "since_last_run" in res:
        rows = {(r["kind"], acceptance.norm_name(r["name"])): r for r in res["since_last_run"]["objects"]}
        counted = [o for o in counted if history.counted_since(rows[(o["kind"], acceptance.norm_name(o["name"]))])]
    res["exit_code"] = 1 if counted else 2 if nothing_compared(res) else 0
    res["exit_code_meaning"] = exit_meaning(res, s, [o for o in differ if not o.get("accepted")], counted)
    if s.acceptance is not None:
        res["summary"]["accepted"] = sum(bool(o.get("accepted")) for o in differ)
        res["summary"]["differ_not_accepted"] = len(differ) - res["summary"]["accepted"]
    res["signoff"] = summary(res, s, differ, counted)


def nothing_compared(res: dict) -> str:
    """Why the run says nothing, when it compared no object ('' otherwise): an object run that cannot be told
    (CANNOT TELL) is not compared. Tables that hold the same rows on both sides, at least one row, in schemas without
    any object to compare or to leave out, are something compared. With --recheck, the objects not run again were in
    agreement in the report rechecked: that nothing is left of them is no failure."""
    if res.get("catalogs_only"):
        return "nothing was compared: only the catalogs were read, because %s %s not given" % (
            " and ".join(res["catalogs_only"]["not_stated"]),
            "was" if len(res["catalogs_only"]["not_stated"]) == 1 else "were")
    if any(o["verdict"] != CANNOT for o in res["objects"]) or nothing_left(res):
        return ""
    if res["objects"]:
        return "nothing was compared: %d objects were run, and of none could it be told whether its two sides agree " \
               "(CANNOT TELL); %d were left out" % (len(res["objects"]), len(res.get("left_out", [])))
    out, not_run = len(res.get("left_out", [])), len(res.get("not_selected", []))
    if out or not_run:
        return "nothing was compared: %d objects were left out and %d were not run" % (out, not_run)
    same = [t for t in res.get("rows", {}).get("tables", []) if t.get("status") == "identical"]
    if same and res["rows"].get("rows_held_identically"):
        return ""
    if same:
        return "nothing was compared: there is no view and no routine to compare, and the %d tables that are the same " \
               "on both sides hold no row" % len(same)
    return "nothing was compared: no view, no routine and no table with the same rows was found on both sides in the " \
           "schemas read (source: %s; target: %s)" % tuple(
               ", ".join(res[x].get("schemas") or []) or "none" for x in ("source", "target"))


def nothing_left(res: dict) -> bool:
    """Whether --recheck left objects out of the run because they were in agreement in the report rechecked."""
    return any(x["why"].startswith("--recheck") for x in res.get("not_selected", []))


def not_covered(res: dict) -> str:
    """'; 23 objects were left out and are not covered', or '' when none was left out: said with every result."""
    n = len(res.get("left_out", []))
    return "; %d object%s left out and %s not covered" % (n, " was" if n == 1 else "s were", "is" if n == 1 else "are") \
        if n else ""


def headline(res: dict) -> str:
    """The first line of the sign-off summary and of the line on the screen: the result with the objects it is about
    and the number of those it is not about."""
    n, clean = len(res["objects"]), res["signoff"]["clean"]
    about = " for the %d object%s compared" % (n, "" if n == 1 else "s") if not_covered(res) and clean else ""
    return ("Clean for sign-off" if clean else "Not clean for sign-off") + about + not_covered(res)


def exit_meaning(res: dict, s: Any, not_accepted: list, counted: list) -> str:
    """What the exit code says (`_exit_meaning`), with the number of the objects left out, about which it says
    nothing."""
    said = _exit_meaning(res, s, not_accepted, counted)  # a run that compared nothing gives that number itself
    return said if res["exit_code"] == 2 and not res.get("catalogs_only") else said + not_covered(res)


def _exit_meaning(res: dict, s: Any, not_accepted: list, counted: list) -> str:
    """What the exit code says, for the options in force: with --exit-on-new, the differences not accepted that it
    does not count are named by their category in Since the last run (never "nothing differs")."""
    code = res["exit_code"]
    if code == 2:
        return nothing_compared(res)
    if not res["objects"] and nothing_left(res):
        return "nothing is left to recheck: no object was run, the others were in agreement in the report rechecked"
    since = res.get("since_last_run")
    if s.exit_on_new and since is not None:
        if code == 1:
            return "%d objects differ, are not accepted, and are new or changed since the previous report (of %d " \
                   "differences not accepted)" % (len(counted), len(not_accepted))
        if not not_accepted:
            return "nothing differs that is not accepted"
        rows = {(r["kind"], acceptance.norm_name(r["name"])): r for r in since["objects"]}
        cats: dict[str, int] = {}
        for o in not_accepted:
            c = rows[(o["kind"], acceptance.norm_name(o["name"]))]["category"]
            cats[c] = cats.get(c, 0) + 1
        return "nothing new or changed since the previous report differs that is not accepted; %d differences not " \
               "accepted remain, none new or changed (%s): --exit-on-new does not count them" % (
                   len(not_accepted), ", ".join("%s %d" % (c, cats[c]) for c in history.CATEGORIES if c in cats))
    signing = s.acceptance is not None or s.exit_on_new
    if code == 1:
        return ("%d objects differ and are not accepted" % len(counted)) if signing else \
            "%d objects differ" % len(counted)
    return "nothing differs that is not accepted" if signing else "nothing differs"


def summary(res: dict, s: Any, differ: list, counted: list) -> dict:
    objs = res["objects"]
    not_accepted = sorted((o for o in differ if not o.get("accepted")), key=lambda o: (o["kind"], o["name"]))
    rows = res.get("rows", {})
    tables = rows.get("tables", [])
    partial = []
    if res.get("not_selected"):
        partial.append("%d objects paired on both sides were not run (%s)" % (
            len(res["not_selected"]), ", ".join(sorted({x["why"].split(":")[0] for x in res["not_selected"]}))))
    if not {"views", "functions"} <= set(res["settings"].get("objects", [])):
        partial.append("only %s were compared (--objects)" % ", ".join(res["settings"]["objects"]))
    why = [nothing_compared(res)] if nothing_compared(res) else []
    if not_accepted:
        why.append("%d objects differ and are not accepted" % len(not_accepted))
    why += partial
    if res.get("tables_after_calls", {}).get("changed"):
        why.append("tables changed during the function calls")
    if res.get("row_policies"):
        why.append("the source has a row policy or the handler of an audit policy on: %s; that code runs when the rows are read or written, and "
                   "this version does not read what it does" % ", ".join(res["row_policies"]))
    failed = [o for o in _refused(objs) if not o.get("accepted")]
    if failed:
        most, n = collections.Counter(o.get("refused_with") or "no message" for o in failed).most_common(1)[0]
        why.append("%d table%s and event%s: every statement was refused on both sides, so what the triggers do was not compared; most "
                   "often: %s (%d) (where the application's own check refuses it: give the account that the tool logs in with its row "
                   "in the application's own user table on both copies, or make a row that the check lets through; or accept each, "
                   "with --write-acceptance)" % (len(failed), *("" if len(failed) == 1 else "s",) * 2, most.strip(" ."), n))
    left = ["%s (%s)" % (o["name"], ", ".join("%s: %d of %d" % (x["parameter"], x["tried"], x["of"]) for x in
                                              o["constants_not_tried"])) for o in objs if o.get("constants_not_tried")]
    if left:
        why.append("not every constant of the texts was tried as the value of a parameter: " + ", ".join(sorted(left)))
    per: dict[str, int] = {}
    for o in objs:
        for r, n in (o.get("agree_only_under") or {}).items():
            per[r] = per.get(r, 0) + n
    since = res.get("since_last_run")
    out: dict[str, Any] = {
        "clean": not why,
        "why_not_clean": why,
        "exit_code": res["exit_code"],
        "exit_code_meaning": res["exit_code_meaning"],
        "differences_not_accepted": len(not_accepted),
        "not_accepted": [_not_accepted(o) for o in not_accepted],
        # of the functions that differ and are not accepted: those where, in the calls made, only calls that pass an
        # empty string differ,
        # and where the arguments of their calls that found the difference come from (`values_from`)
        "differ_only_with_empty_string": sum(bool(o.get("differs_only_with_empty_string")) for o in not_accepted
                                             if o["kind"] in ("function", "procedure")),
        "differing_calls_by_origin": _by_origin(o for o in not_accepted if o["kind"] == "function"),
        # of the objects that differ and are not accepted: those where, in the calls made (or statements run), only
        # those that pass a number at the edges of the engines' number types differ (L2)
        "differ_only_at_number_edges": sum(bool(o.get("differs_only_at_number_edges")) for o in not_accepted),
        "accepted": sum(bool(o.get("accepted")) for o in objs),
        # accepted objects whose difference is new, changed (another verdict or other evidence) or appeared since the
        # last run: an entry keeps accepting them, so an administrator reviews each (None without a previous report)
        "accepted_changed_since_last_run": None if since is None else [
            {"kind": r["kind"], "name": r["name"], "category": r["category"], "detail": r.get("detail", "")}
            for r in since["objects"] if r.get("accepted") and r.get("differs_now") and
            r["category"] in history.COUNTED],
        "agreeing_only_under_a_rule": sum(o["verdict"] not in DIFFERS and (o.get("strict") or {}).get("verdict")
                                          in DIFFERS for o in objs),
        "value_pairs_agreeing_only_under": {r["rule"]: per.get(r["rule"], 0) for r in res.get("rules_in_force", [])},
        "rules_in_force": res.get("rules_in_force", []),
        "since_last_run": None if since is None else {
            "new": since["counts"][history.NEW], "changed": since["counts"][history.CHANGED],
            "fixed": since["counts"][history.FIXED],
            "appeared_and_differ": sum(r["category"] == history.APPEARED and r.get("differs_now")
                                       for r in since["objects"]),
            "disappeared": since["counts"][history.DISAPPEARED],
            # every object in not_selected is NOT RUN NOW; the rest of NOT RUN NOW are of a kind not compared now
            "not_run_now": since["counts"][history.NOT_RUN_NOW],
            "not_run_now_kind_not_compared": sum(bool(r.get("kind_not_compared")) for r in since["objects"])},
        "undefined": sum(o["verdict"] == UNDEFINED for o in objs),
        # objects whose text reaches a clock or a random value: between runs only their stable part is compared
        "variable_by_nature": sum(bool(o.get("variable_by_nature")) for o in objs),
        "variable_by_nature_and_differ_not_accepted": sum(bool(o.get("variable_by_nature")) for o in not_accepted),
        "cannot_tell": sum(o["verdict"] == CANNOT for o in objs),
        "cannot_tell_too_long": sum(functions.cannot_tell_too_long(o) for o in objs),
        "objects_with_float_values_compared": sum(bool(o.get("float_tolerance")) for o in objs),
        "objects_agreeing_only_at_float_tolerance": sum(bool((o.get("float_tolerance") or {}).get(
            "agreed_only_at_tolerance")) for o in objs),
        "calls_set_aside_too_long": sum((o.get("outcomes") or {}).get(functions.SET_ASIDE, 0) for o in objs),
        "calls_not_made_argument_does_not_fit": sum((o.get("outcomes") or {}).get(functions.NOT_FIT, 0)
                                                    for o in objs),
        **timeouts.summary(objs),
        "left_out": len(res.get("left_out", [])),
        "not_run": len(res.get("not_selected", [])),
        "entries_no_longer_fit": len(res.get("no_longer_fit", [])),
        "record": {
            "tool_version": res["tool"]["version"],
            "source": {"endpoint": res["source"]["endpoint"], "engine_version": res["source"].get("version"),
                       "schemas": list(res["source"].get("schemas") or [])},
            "target": {"endpoint": res["target"]["endpoint"], "engine_version": res["target"].get("version"),
                       "schemas": list(res["target"].get("schemas") or []),
                       "package_schemas": list(res["target"].get("package_schemas") or [])},
            "started": res.get("started"), "finished": res.get("finished"),
            "acceptance_file": None if s.acceptance is None else {
                "file": s.acceptance.describe()["file"], "path": s.acceptance.path, "sha256": s.acceptance.sha256},
            "mapping_file": None if s.mapping is None else {"file": s.mapping.path,
                                                            "sha256": getattr(s.mapping, "sha256", "")},
            "previous_report": None if s.previous is None else {"file": s.previous.describe()["file"],
                                                                "path": s.previous.path,
                                                                "sha256": s.previous.sha256},
            "rows_held_identically": rows.get("rows_held_identically"),
            "tables_held_identically": sum(t.get("status") == "identical" for t in tables),
            "tables_on_both_sides": len(tables),
        },
    }
    return out


def no_code(res: dict) -> str:
    """The line on the entries applied that hold no fingerprint ('' without one)."""
    n, lost = ((res.get("acceptance") or {}).get(k) or none for k, none in (("hold_no_code", 0), ("code_not_found", [])))
    return "%d entr%s of the acceptance file hold%s no fingerprint of the code accepted, and would go on accepting the object after its " \
        "code has changed; --write-acceptance writes a file that holds them%s" % (n, *(("y", "s") if n == 1 else ("ies", "")), (
            ", but not for %s, whose code was not found in the catalogs" % ", ".join(lost)) if lost else "") if n else ""


def _refused(objs: list) -> list:
    return sorted((o for o in objs if o.get("every_statement_failed") and o["verdict"] == CANNOT), key=lambda o: o["name"])


def _not_accepted(o: dict) -> dict:
    d: dict[str, Any] = {"kind": o["kind"], "name": o["name"], "verdict": o["verdict_text"]}
    if o.get("differs_only_at_number_edges"):
        d["differs_only_at_number_edges"] = True
    if o["kind"] == "function":
        if o.get("differs_only_with_empty_string"):
            d["differs_only_with_empty_string"] = True
        by = history.found_by_origin(o)
        if by:
            d["differing_calls_by_origin"] = by
    return d


def _by_origin(objs: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for o in objs:
        for k, n in history.found_by_origin(o).items():
            out[k] = out.get(k, 0) + n
    return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))


# ---------------------------------------------------------------- the start of an acceptance file

HEADER = """\
# Acceptance file written by sqlverify %(version)s (--write-acceptance) from the run started %(started)s.
# One [[accept]] table per object that differs and is not accepted, and per table and event of which every statement was
# refused on both sides (cannot_tell). It cannot be used as it is: every entry needs
# a reason and who accepted it (by); an entry left with an empty reason stops the run (exit code 2). Delete the
# entries you do not accept: their objects keep counting. until = YYYY-MM-DD makes an entry lapse after that day.
"""


def _toml_str(s: str) -> str:
    out = []
    for ch in str(s):
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ord(ch) < 0x20 or ord(ch) == 0x7f:
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _comment(s: str) -> str:
    return " ".join(str(s).split())[:200]


def template(res: dict, s: Any) -> str:
    """The text of an acceptance file: the rules in force and the entries of the file given (if any), then one entry
    per object that differs and is not accepted, with an empty reason and by."""
    L = [HEADER % {"version": res["tool"]["version"], "started": res.get("started", "?")}]
    rules = s.acceptance.rules if s.acceptance is not None else None
    L.append("[rules]")
    L.append("# every rule is off unless set here; see the README, Tolerance rules")
    L.append(("significant_digits = %d" % rules.significant_digits) if rules is not None and
             rules.significant_digits else "# significant_digits = 15")
    for k in ("trailing_blanks", "empty_string_as_null", "timestamps_to_the_second", "number_edges_set_aside"):
        on = rules is not None and getattr(rules, k)
        L.append(("%s = true" % k) if on else "# %s = true" % k)
    L.append("")
    status = {}
    if s.acceptance is not None:
        status = {e["entry"]: e for e in (res.get("acceptance") or {}).get("entries", [])}
        for e in s.acceptance.entries:
            st = status.get(e.index, {})
            L.append("# entry %d of %s: %s%s" % (e.index, s.acceptance.describe()["file"],
                                                 st.get("status", "?"),
                                                 (": " + _comment(st["detail"])) if st.get("detail") else ""))
            mark = e.fingerprint or next((o["signed"] for o in res["objects"] if o.get("signed") and (o.get("accepted") or {}).get(
                "entry") == e.index), "")
            L += _entry_lines(e.object, e.kind, e.columns, e.reason, e.by, e.until.isoformat() if e.until else None, mark, e.cannot_tell)
    named = {(e.kind, acceptance.norm_name(e.object)) for e in (s.acceptance.entries if s.acceptance else [])}
    for o in sorted(res["objects"], key=lambda o: (o["kind"], o["name"])):
        refused = o in _refused([o])
        if o["verdict"] not in DIFFERS and not refused or o.get("accepted"):
            continue
        n = acceptance.norm_name(o["name"])
        if (o["kind"], n) in named or ("", n) in named:
            continue  # its entry is above, with why it does not accept the object now
        cols = []
        if o["kind"] == "view" and o["verdict"] == "DIFFERENT":
            cols = list((o.get("evidence") or {}).get("differing_columns") or [])
        L.append("# %s: %s" % (o["verdict_text"], _comment(o.get("reason", ""))))
        L += _function_notes(o)
        L += _entry_lines(o["name"], o["kind"], cols, "", "", None, o.get("signed", ""), REFUSED if refused else None)
    undecided = [o for o in sorted(res["objects"], key=lambda o: (o["kind"], o["name"]))
                 if functions.cannot_tell_too_long(o)]
    if undecided:  # not differences: nothing to accept, listed so that a reader does not take them for agreements
        L.append("# Not differences, so no entry: CANNOT TELL because every call that could be judged was set aside "
                 "as too long")
        L += ["#   %s" % _comment(o["name"]) for o in undecided]
        L.append("")
    return "\n".join(L).rstrip("\n") + "\n"


def _function_notes(o: dict) -> list[str]:
    """Comment lines for a function's entry: where the arguments of the calls that found the difference come from,
    whether, in the calls made, only calls that pass an empty string differ, and the calls not compared."""
    edges = ["# in the calls made (or statements run), only those that pass a number at the edges of the engines' "
             "number types differ; the rule number_edges_set_aside sets such calls aside"] \
        if o.get("differs_only_at_number_edges") else []
    if o["kind"] != "function":
        return edges
    L = edges
    by = history.found_by_origin(o)
    if by:
        L.append("# calls that found the difference, by where their arguments come from: %s" % _comment(
            ", ".join("%s %d" % kv for kv in by.items())))
    if o.get("differs_only_with_empty_string"):
        L.append("# in the calls made, only calls that pass an empty string ('') differ; the rule empty_string_as_null "
                 "concerns "
                 "returned values and does not cover what a function received")
    nc = functions.set_aside_or_not_made(o)
    if nc:
        L.append("# calls not compared: %s" % ", ".join(
            "%d %s" % (n, history.UNCOMPARED[k]) for k, n in nc.items()))
    return L


def _entry_lines(obj: str, kind: str, cols: list, reason: str, by: str, until: str | None, mark: str = "",
                 untold: str | None = None) -> list[str]:
    L = ["[[accept]]", "object = %s" % _toml_str(obj)]
    if kind:
        L.append("kind = %s" % _toml_str(kind))
    if cols:
        L.append("columns = [%s]" % ", ".join(_toml_str(c) for c in cols))
    if untold is not None:
        L.append("cannot_tell = %s" % _toml_str(untold))
    if mark:
        L.append("fingerprint = %s  # the code that is accepted, on both sides" % _toml_str(mark))
    L.append("reason = %s" % _toml_str(reason))
    L.append("by = %s" % _toml_str(by))
    L.append(("until = %s" % until) if until else "# until = 2027-12-31")
    L.append("")
    return L
