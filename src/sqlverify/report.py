"""The two reports of a run: JSON for tools (everything), Markdown for people."""
from __future__ import annotations

import json
from typing import Any

from .compare import REL_TOL
from .functions import origin_of
from .values import plain_text
from .verdicts import AGREES, CANNOT, DIFFERENT, DIFFERS, ERROR1, NO_DIFFERENCE, ORDER, SAME, SHAPE, UNDECIDED, \
    UNDEFINED

MEANING = {
    DIFFERENT: "both ran, same number of rows and columns, and a value differs",
    SHAPE: "both ran, and the number of rows or columns, the column names, or a type that cannot hold the same "
           "value differ",
    ERROR1: "one side raised an error where the other returned a result",
    UNDEFINED: "one side's own result changed between runs or plans on the same rows; for a view, the columns that "
               "change are set aside and the other columns agree",
    CANNOT: "nothing to compare: both failed, a time limit was reached, or neither returned a row",
    SAME: "a view: every row agreed; n rows compared",
    NO_DIFFERENCE: "a function: none of the n calls made differed (each call is listed below). Not a proof: other "
                   "arguments may differ",
}


def write_json(res: dict, path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1, ensure_ascii=False, default=str)
        f.write("\n")


def _v(x: Any, width: int = 60) -> str:
    if isinstance(x, dict) and "not_called" in x:
        s = "not called"
    elif isinstance(x, dict) and "error" in x:
        s = "error: " + str(x["error"])
    elif isinstance(x, str) and not x.startswith(("TS:", "D:", "T:", "TSZ:", "I:", "HEX:", "MONEY-TEXT:")):
        s = "'%s'" % x
    else:
        s = plain_text(x)
    s = s.replace("|", "\\|").replace("\n", " ")
    return s if len(s) <= width else s[:width - 3] + "..."


def _zone(res: dict) -> str:
    """The session time zone set on both sides, as each server reports it."""
    out = [str(res.get("settings", {}).get("time_zone", "UTC")) + " (set on both sides)"]
    for side in ("source", "target"):
        ss = res.get(side, {}).get("session") or {}
        if ss.get("session_time_zone") is None:
            out.append("%s: %s" % (side, ss.get("note", "-")))
            continue
        extra = ""
        if ss.get("clock_offset"):
            extra = "; database time zone %s; SYSDATE and SYSTIMESTAMP follow the server's clock, offset %s" % (
                ss.get("database_time_zone"), ss["clock_offset"])
        out.append("%s reports %s%s" % (side, ss["session_time_zone"], extra))
    return _cell("; ".join(out), 400)


def _cell(s: str, width: int = 300) -> str:
    s = str(s).replace("|", "\\|").replace("\n", " ")
    return s if len(s) <= width else s[:width - 3] + "..."


def markdown(res: dict) -> str:
    L = ["# sqlverify report", ""]
    L += _signoff(res)
    L += ["| | |", "|---|---|",
          "| source | `%s` |" % res["source"]["endpoint"], "| source engine | %s |" % _cell(res["source"]["version"]),
          "| target | `%s` |" % res["target"]["endpoint"], "| target engine | %s |" % _cell(res["target"]["version"]),
          "| run | %s to %s (%s s) |" % (res["started"], res.get("finished", "?"), res.get("seconds", "?")),
          "| session time zone | %s |" % _zone(res),
          "| rows | %s |" % res.get("rows", {}).get("mode", "-"),
          "| sqlverify | %s |" % res["tool"]["version"]]
    st = res.get("settings", {})
    if "rules_in_force" in res and not res.get("plan_only"):
        L.append("| tolerance rules in force | %s |" % _cell(_rules_text(res["rules_in_force"]), 400))
    if st.get("acceptance"):
        L.append("| acceptance file | `%s`, SHA-256 `%s`, %d entries |" % (
            st["acceptance"].get("path") or st["acceptance"]["file"], st["acceptance"]["sha256"],
            st["acceptance"]["entries"]))
    if st.get("previous"):
        L.append("| previous report | `%s` (run started %s), SHA-256 `%s` |" % (
            st["previous"].get("path") or st["previous"]["file"], st["previous"].get("started"),
            st["previous"]["sha256"]))
    if st.get("recheck"):
        L.append("| recheck | only the objects not in agreement in `%s` |" % st["recheck"]["file"])
    L.append("")
    if res.get("plan_only"):
        L += _plan_summary(res)
        L += _pairs(res)
        L += _packages(res)
        L += _unmatched(res)
        L += _mapping(res)
        return "\n".join(L) + "\n"
    sm = res["summary"]
    signing = bool(st.get("acceptance") or st.get("exit_on_new"))
    L += ["## Result", "", "Exit code **%d**: %s." % (res["exit_code"], res.get("exit_code_meaning") or {
        0: "nothing differs that is not accepted" if signing else "nothing differs",
        1: ("something differs, is not accepted, and is new or changed since the previous report"
            if st.get("exit_on_new") else "something differs and is not accepted" if signing
            else "something differs")}.get(res["exit_code"], "could not run")), ""]
    L += ["| verdict | views | functions | meaning |", "|---|---|---|---|"]
    for v in ORDER:
        L.append("| %s | %d | %d | %s |" % (v, sm["verdicts"].get("view", {}).get(v, 0),
                                            sm["verdicts"].get("function", {}).get(v, 0), MEANING[v]))
    L.append("| left out | %d | %d | see below |" % (sm["left_out"].get("view", 0), sm["left_out"].get("function", 0)))
    acc_txt = (" (%d accepted, %d not accepted)" % (sm["accepted"], sm["differ_not_accepted"])) if "accepted" in sm \
        else ""
    L += ["", "Objects that differ (%s): **%d**%s, of which %d with a cause named from the cause table. Not decided, "
          "counted apart: UNDEFINED ON THIS DATA %d, CANNOT TELL %d. No difference found: %d. Objects SAME with a "
          "change of type only (values equal): %d." % (", ".join(DIFFERS), sm["differ"], acc_txt,
                                                       sm.get("differ_with_cause", 0),
                                                       sm.get("undefined", 0), sm.get("cannot_tell", 0),
                                                       sm.get("no_difference", 0), sm["same_with_type_change"]), ""]
    if sm.get("differ_only_with_empty_string") or sm.get("differ_only_with_empty_string_strict"):
        L += ["Functions that differ where, in the calls made, only calls that pass an empty string differ (Oracle "
              "reads '' as NULL, so the function received NULL there and '' on the other side; values never tried "
              "may still differ; each is flagged in its reason and in report.json, "
              "`differs_only_with_empty_string`): **%d**%s." % (
                  sm["differ_only_with_empty_string"],
                  " under the rules in force, %d in the strict reading (the rule empty_string_as_null concerns "
                  "returned values, not what a function received)" % sm["differ_only_with_empty_string_strict"]
                  if "differ_only_with_empty_string_strict" in sm else ""), ""]
    if sm.get("calls_set_aside_too_long"):
        L += ["Calls set aside, not compared, because one side's result is longer than its SQL returns (Oracle: "
              "4000 bytes, or 32767 under MAX_STRING_SIZE = EXTENDED): %d%s." % (
                  sm["calls_set_aside_too_long"], "; functions CANNOT TELL for that reason alone: %d" %
                  sm["cannot_tell_too_long"] if sm.get("cannot_tell_too_long") else ""), ""]
    nar = res.get("narrowed_parameters") or []
    if nar:
        L += ["## Arguments that do not fit a parameter (%d functions)" % len({x["function"] for x in nar}), "",
              "The verifier never passes a value through a conversion that fails or changes it: a call holding such an "
              "argument is not made, is listed with the outcome `not_fit`, and is not counted as a difference. The "
              "function is judged on the calls whose arguments fit both sides. A parameter narrowed by the port "
              "(a NUMBER that became bigint takes no fraction) is worth a look: the application may pass such values.",
              "", "| function | parameter | source type | target type | cannot be passed | calls not made | e.g. |",
              "|---|---|---|---|---|---|---|"]
        for x in nar:
            L.append("| %s | %s | %s | %s | %s (to the %s) | %d | %s |" % (
                x["function"], x["parameter"], x["source_type"], x["target_type"],
                _cell(" or ".join(x["cannot_pass"]), 200), x["side"], x["calls_not_made"],
                _cell(", ".join(_v(v, 30) for v in x["examples"]), 120)))
        L.append("")
    rw = res.get("rows", {})
    L += ["## Rows", "", "%s in %s s. Tables: %s. Rows held identically: %s." % (
        rw.get("mode"), rw.get("seconds"), ", ".join("%s %d" % kv for kv in sorted(rw.get("summary", {}).items())),
        rw.get("rows_held_identically")), ""]
    bad = [t for t in rw.get("tables", []) if t["status"] != "identical"]
    if bad:
        L += ["| table | status | rows (source, target) | note |", "|---|---|---|---|"]
        for t in bad[:200]:
            L.append("| %s | %s | %s | %s |" % (t["table"], t["status"], t.get("rows", ""), _cell(t.get("note", ""),
                                                                                                    200)))
        L.append("")
    if res.get("tables_after_calls"):
        ta = res["tables_after_calls"]
        L += ["After the function calls every table held identically was read again on both sides: %d tables, "
              "changed: %s." % (ta["tables"], ", ".join(ta["changed"]) or "none"), ""]
    objs = sorted(res["objects"], key=lambda o: (ORDER.index(o["verdict"]), o["kind"], o["name"]))
    L += _since(res)
    ds = [o for o in objs if o["verdict"] in DIFFERS and not o.get("accepted")]
    L += ["## Objects that differ%s (%d)" % (" and are not accepted" if st.get("acceptance") else "", len(ds)), ""]
    for o in ds:
        L += _object(o)
    if st.get("acceptance"):
        acc = [o for o in objs if o.get("accepted")]
        L += ["## Accepted differences (%d)" % len(acc), "",
              "Objects that differ and that an entry of the acceptance file accepts: they do not count towards the "
              "exit code. Each keeps its evidence.", ""]
        for o in acc:
            L += _object(o)
        L += _no_fit(res)
    if res.get("rules_in_force"):
        ru = [o for o in objs if o["verdict"] not in DIFFERS and (o.get("strict") or {}).get("verdict") in DIFFERS]
        L += ["## Objects that agree only under the rules in force (%d)" % len(ru), "",
              "Their strict reading differs; every value pair that differs strictly agrees under one of the rules "
              "in force. The strict reading and its evidence are kept below and in report.json (`strict`).", ""]
        for o in ru:
            L += _object(o)
    us = [o for o in objs if o["verdict"] in UNDECIDED]
    L += ["## Objects undefined on this data or that cannot be told (%d)" % len(us), ""]
    for o in us:
        L += _object(o)
    same = [o for o in objs if o["verdict"] in AGREES and not (
        res.get("rules_in_force") and (o.get("strict") or {}).get("verdict") in DIFFERS)]
    L += ["## Objects with no difference found (%d)" % len(same), ""]
    if res.get("rules_in_force"):
        L += ["Each of these agrees strictly: its strict reading and its reading under the rules in force are the "
              "same verdict.", ""]
    L += ["| object | kind | verdict | note |", "|---|---|---|---|"]
    for o in same:
        note = ""
        if o.get("type_changes"):
            note = "type change, values equal: " + ", ".join("%s %s / %s" % (t["column"], t["source"], t["target"])
                                                             for t in o["type_changes"][:4])
        if o.get("float_tolerance"):
            note = (note + "; " if note else "") + float_note(o["float_tolerance"])
        L.append("| %s | %s | %s | %s |" % (o["name"], o["kind"], o["verdict_text"], _cell(note, 400)))
    L += ["", "## Left out (%d)" % len(res["left_out"]), "", "| object | kind | reason |", "|---|---|---|"]
    for x in res["left_out"]:
        L.append("| %s | %s | %s |" % (x["name"], x["kind"] if not x.get("package") else "package " + x["kind"],
                                       _cell(x["reason"], 240)))
    L += _packages(res)
    L += _unmatched(res)
    L += _mapping(res)
    if res.get("could_not"):
        L += ["", "## What could not be done", ""] + ["- %s" % x for x in res["could_not"]]
    if res.get("model_mode"):
        L += _model_mode(res)
    fns = sorted((o for o in res["objects"] if o["kind"] == "function"), key=lambda o: o["name"])
    if fns:
        L += ["", "## Function calls made (%d functions)" % len(fns), "",
              "Every call of every function, whatever its verdict: the arguments in parameter order, both results "
              "and the outcome. Each call ran in a transaction that was rolled back. The statements sent are in "
              "report.json (`calls`)."]
        for o in fns:
            L += _calls(o)
    return "\n".join(L) + "\n"


MAX_ROWS = 2000  # rows of one table in report.md (report.json holds all)


def _capped(rows: list, what: str) -> list[str]:
    if len(rows) <= MAX_ROWS:
        return rows
    return rows[:MAX_ROWS] + ["", "(%d more %s in report.json)" % (len(rows) - MAX_ROWS, what)]


def _pairs(res: dict) -> list[str]:
    """Plan only: every pair made, with how it was found."""
    objs = res["pairing"].get("objects", [])
    L = ["", "## Pairs (%d)" % len(objs), "", "Every object paired with its counterpart, and how the counterpart was "
         "found: same name; same name, schema mapped (the mapping file's [schemas]); mapping file (a pair of names "
         "given in it); a naming convention for package functions (detected from the target, or given with "
         "--package-naming).", "", "| kind | source | target | how found |", "|---|---|---|---|"]
    L += _capped(["| %s | %s | %s | %s |" % (o["kind"], _cell(o["source"]), _cell(o["target"]), _cell(o["how"]))
                  for o in objs], "pairs")
    return L


def _packages(res: dict) -> list[str]:
    pk = res.get("packages")
    if not pk:
        return []
    per = pk["per_package"]
    L = ["", "## Packages (%d)" % len(per), "",
         "Every routine a package specification declares, compared or left out with its reason; routines that only "
         "the package body defines are listed as private. Names are package.function (an overloaded name carries "
         "its parameter types). The convention is how the target names the package's functions.", "",
         "| package | naming on the target | public functions | public procedures | private | compared | differ | "
         "no difference found | undefined or cannot tell | left out |", "|---|---|---|---|---|---|---|---|---|---|"]
    for name, c in per.items():
        nm = pk["naming"].get(name, {})
        L.append("| %s | %s | %d | %d | %d | %d | %d | %d | %d | %d |" % (
            name, _cell(nm.get("how", "-"), 120), c.get("public functions", 0), c.get("public procedures", 0),
            c.get("private", 0), c.get("compared", 0), c.get("differ", 0), c.get("no difference found", 0),
            c.get("undefined or cannot tell", 0), c.get("left out", 0)))
    for n, x in pk["naming"].items():
        if x.get("specification_problem"):
            L += ["", "Package %s: its specification could not be read in full (%s); a routine whose own text could "
                      "not be found is judged by the whole body." % (n, _cell(x["specification_problem"], 300))]
        if (x.get("body_problem") and x["body_problem"] != "no body") or (
                x.get("parse_problem") and not x.get("specification_problem") and not x.get("body_problem")):
            L += ["", "Package %s: its body could not be split into routines (%s); each of its routines is judged "
                      "by the whole body." % (n, _cell(x.get("body_problem") or x["parse_problem"], 200))]
    L += ["", "| routine | kind | target | paired by | verdict, or why it is left out | package state |",
          "|---|---|---|---|---|---|"]
    L += _capped(["| %s | %s | %s | %s | %s | %s |" % (
        r["name"], ("private " if r.get("private") else "") + r["kind"], r.get("target") or "-",
        _cell(r.get("paired_by") or "-", 100), _cell(_routine_status(r), 240),
        _cell("; ".join(r.get("package_state", [])) or "-", 160)) for r in pk["routines"]], "routines")
    return L


def _plan_summary(res: dict) -> list[str]:
    """The summary of a --plan-only report (it has no sign-off summary: nothing was compared): what a run would
    compare, what is left without a counterpart, and the rows, as sentences and a table."""
    pr, rw = res.get("pairing", {}), res.get("rows", {})
    L = ["## Plan summary", "", "Plan only: nothing was compared and no function was called. Objects paired %s." % (
        "by schema and name" if pr.get("by") == "schema and name" else "by name"), "",
         "| kind | paired on both sides | only on the source | only on the target | name in more than one schema |",
         "|---|---|---|---|---|"]
    for kind_ in ("tables", "views"):
        x = pr.get(kind_) or {}
        L.append("| %s | %d | %d | %d | %d |" % (kind_, x.get("on_both", 0), len(x.get("source_only") or []),
                                                 len(x.get("target_only") or []), len(x.get("ambiguous") or [])))
    fc = pr.get("functions")
    if fc:
        L.append("| functions | %d | %d | %d | - |" % (fc.get("on_both", 0), max(
            0, fc.get("source_functions", 0) - fc.get("on_both", 0)), fc.get("target_only", 0)))
    L.append("")
    if fc:
        L.append("Functions: %d would be compared, %d are left out with a reason (see Left out in a run)." % (
            fc.get("eligible", 0), fc.get("left_out", 0)))
    pk = pr.get("package_routines")
    if pk:
        L.append("Package routines: %d public, %d of them paired with a function of the target; %d private to a "
                 "package body." % (pk.get("public", 0), pk.get("paired", 0), pk.get("private", 0)))
    L += ["Rows (%s): tables %s; rows held identically: %s." % (
        rw.get("mode", "-"), ", ".join("%s %d" % kv for kv in sorted((rw.get("summary") or {}).items())) or "none",
        rw.get("rows_held_identically", "-")), ""]
    return L


def _routine_status(r: dict) -> str:
    """A package routine's verdict, or why it has none: left out (its reason), not run (--only, --exclude,
    --recheck), or, with --plan-only, compared in a run."""
    if r.get("verdict"):
        return r["verdict"]
    if r.get("left_out"):
        return "left out: " + r["left_out"]
    if r.get("not_run"):
        return "not run: " + r["not_run"]
    return r.get("plan") or "-"


def _unmatched(res: dict) -> list[str]:
    um = res.get("unmatched")
    if not um or not (um["source_only"] or um["target_only"]):
        return []
    rows_ = [("source", x) for x in um["source_only"]] + [("target", x) for x in um["target_only"]]
    L = ["", "## Unmatched objects (%d on the source, %d on the target)" % (len(um["source_only"]),
                                                                         len(um["target_only"])), "",
         "Objects found on one side only, each with the most similar name among the unmatched objects of the other "
         "side, when one is close. A pair the rules do not find can be given in a mapping file (--mapping).", "",
         "| side | kind | name | nearest name on the other side |", "|---|---|---|---|"]
    L += _capped(["| %s | %s | %s | %s |" % (side, x["kind"], _cell(x["name"]), _cell(x.get("nearest") or "-"))
                  for side, x in rows_], "unmatched objects")
    return L


def _mapping(res: dict) -> list[str]:
    m = res.get("mapping")
    if not m:
        return []
    L = ["", "## Mapping file", "", "`%s`: %d entries, %d not applied." % (m["file"], len(m["entries"]),
                                                                            m["not_applied"]), "",
         "| table | source | target | status |", "|---|---|---|---|"]
    for e in m["entries"]:
        L.append("| [%s] | %s | %s | %s |" % (e["section"], _cell(e["source"]), _cell(e["target"]),
                                              _cell(e["status"], 200)))
    return L


def _calls(o: dict) -> list[str]:
    nf = sum(c.get("outcome") == "not_fit" for c in o.get("calls", []))
    L = ["", "### %s: %s, %d calls%s" % (o["name"], o["verdict_text"], len(o.get("calls", [])) - nf,
                                         " made and %d not made (an argument does not fit its parameter: outcome "
                                         "not_fit)" % nf if nf else ""), "",
         "Parameters: %s." % (", ".join(p[0] for p in o.get("params", [])) or "none"), "",
         "| call | built as | arguments | source | target | outcome | arguments from |",
         "|---|---|---|---|---|---|---|"]
    for c in o.get("calls", []):
        origin = c["origin"] if "from" not in c else "%s; from %s" % (c["origin"], _cell(c["from"], 80))
        L.append("| %s | %s | %s | %s | %s | %s | %s |" % (c["tid"], origin, _cell(", ".join(
            _v(v, 40) for v in c["values"]) or "-", 400), _v(c["source"]), _v(c["target"]), c.get("outcome", "") + (
                " (agrees under %s)" % c["agrees_under"] if c.get("agrees_under") else ""),
            c.get("values_from") or origin_of(c)))
    return L


FOUND = ("differs", "error_source", "error_target", "not_comparable")


def _model_mode(res: dict) -> list[str]:
    """The section of the model mode (only with --model-mode)."""
    m = res["model_mode"]
    st = m["settings"]
    L = ["", "## Model mode", "",
         "Sent to the proposer (%s): %s. Folder of the task and proposal files: `%s`. Every proposed call was checked "
         "value by value against the parameter's type, built by the verifier with its own quoting, made on both "
         "sides twice, each time in a transaction rolled back right after the fetch. A difference is reported only "
         "when both engines returned different results; the proposer's reasoning proves nothing." % (
             st["proposer_name"], m["sent_to_the_proposer"], st["exchange_dir"]), "",
         "Functions sent: %d. Proposed calls made: %d. Proposals rejected: %d%s. Functions that gained a difference: "
         "%d%s." % (m["functions_sent"], m["proposed_made"], m["rejected"],
                    (" (%s)" % "; ".join("%s: %d" % kv for kv in sorted(m["rejected_by_reason"].items())))
                    if m["rejected_by_reason"] else "", len(m["functions_gained_difference"]),
                    (": " + ", ".join(m["functions_gained_difference"])) if m["functions_gained_difference"] else ""),
         ""]
    if m.get("not_sent_no_parameters"):
        L += ["Not sent, having no parameters (their one call is already made): %s." % ", ".join(
            m["not_sent_no_parameters"]), ""]
    for r in m["rounds"]:
        L.append("- Round %d: %d functions; proposer %s, %s s; %d proposed calls made, %d rejected%s." % (
            r["round"], r["functions"], _cell(r["how"], 200), r["seconds"], r["proposed_made"], r["rejected"],
            ("; proposal files not used: %d" % len(r["files_not_used"])) if r["files_not_used"] else ""))
    L += ["", "| function | verdict before | verdict after | proposed calls made | rejected (reasons) | found a "
          "difference |", "|---|---|---|---|---|---|"]
    fns = sorted((o for o in res["objects"] if o.get("model_mode")), key=lambda o: o["name"])
    for o in fns:
        mm = o["model_mode"]
        why = "; ".join("%s: %d" % kv for kv in sorted(mm["rejected_by_reason"].items()))
        L.append("| %s | %s | %s | %d | %d%s | %d |" % (o["name"], mm["verdict_before"], mm["verdict_after"],
                                                         mm["proposed_made"], mm["rejected"],
                                                         (" (%s)" % _cell(why, 200)) if why else "",
                                                         mm["found_difference"]))
    for o in fns:
        found = [c for c in o.get("calls", []) if c.get("origin") == "proposed" and c.get("outcome") in FOUND]
        if not found:
            continue
        L += ["", "### %s: proposed calls that found a difference (%d)" % (o["name"], len(found)), "",
              "| call | arguments | source | target | outcome | reasoning (proves nothing) |", "|---|---|---|---|---|---|"]
        for c in found[:10]:
            L.append("| %s | %s | %s | %s | %s | %s |" % (c["tid"], _cell(", ".join(_v(v, 40) for v in c["values"]),
                                                                           300), _v(c["source"]), _v(c["target"]),
                                                          c["outcome"], _cell(c.get("reasoning", ""), 200)))
    return L


def _object(o: dict) -> list[str]:
    L = ["### %s (%s): %s" % (o["name"], o["kind"], o["verdict_text"]), ""]
    if o["source"].lower() != o["target"].lower():
        L.append("Source `%s`, target `%s`." % (o["source"], o["target"]))
    if o.get("reason"):
        L.append("%s." % o["reason"].rstrip("."))
    if o.get("agree_only_under") is not None and o.get("agree_only_under") != {}:
        st = o.get("strict") or {}
        L.append("Readings: strict %s; under the rules in force %s. Value pairs that agree only under a rule: %s." % (
            st.get("verdict_text", o["verdict_text"]), o["verdict_text"],
            ", ".join("%s %d" % kv for kv in o["agree_only_under"].items())))
        if st.get("verdict_text") != o["verdict_text"] or st.get("reason") != o.get("reason"):
            L.append("Strict reading: %s." % _cell(st.get("reason", ""), 300).rstrip("."))
    if o.get("float_tolerance"):
        L.append("Note: %s." % float_note(o["float_tolerance"]))
    if o.get("accepted"):
        a = o["accepted"]
        L.append("Accepted by entry %d of the acceptance file%s: %s (by %s%s)." % (
            a["entry"], (" for the columns " + ", ".join(a["columns"])) if a.get("columns") else " (the whole object)",
            _cell(a["reason"], 300), _cell(a["by"], 100), (", until %s" % a["until"]) if a.get("until") else ""))
    if o.get("causes"):
        for c in o["causes"]:
            L.append("Cause (from the cause table, `%s`): %s. Matched because %s." % (c["id"], c["name"],
                                                                                   c["matched_because"]))
    elif o["verdict"] in (DIFFERENT, SHAPE, ERROR1, UNDEFINED):
        L.append("No cause named.")
    if o.get("set_aside"):
        sa = o["set_aside"]
        L.append("Columns set aside because their values change between two reads: %s (on the source: %s; on the "
                 "target: %s); %d columns compared." % (", ".join(sa["columns"]) or "-",
                                                       ", ".join(sa["changed_on_source"]) or "none",
                                                       ", ".join(sa["changed_on_target"]) or "none",
                                                       sa["compared_columns"]))
    L.append("")
    ev = o.get("evidence", {})
    if o["verdict"] in AGREES and (o.get("strict") or {}).get("evidence"):
        ev = o["strict"]["evidence"]  # agrees only under the rules: the strict evidence shows what the rules covered
        L.append("Strict evidence:")
    if o["kind"] == "view":
        if o.get("errors"):
            L += ["- source: %s" % _cell(o["errors"].get("source") or "ran"),
                  "- target: %s" % _cell(o["errors"].get("target") or "ran"), ""]
        if ev and "differing_rows" in ev:
            L.append("Rows: source %d, target %d; rows on one side only: source %d, target %d; columns that differ: "
                     "%s." % (o["rows"][0], o["rows"][1], ev["differing_rows"][0], ev["differing_rows"][1],
                              ", ".join(ev.get("differing_columns", [])) or "-"))
            cols = [c[0] for c in ev.get("columns", [])]
            if ev.get("pairs"):
                L += ["", "| row | column | source | target |", "|---|---|---|---|"]
                for i, p in enumerate(ev["pairs"][:3]):
                    for j, c in enumerate(cols):
                        # only the columns whose two values differ in this pair (under the reading shown)
                        if c in (p["columns"] if "columns" in p else ev.get("differing_columns", [])) and \
                                j < len(p["source"]):
                            L.append("| %d | %s | %s | %s |" % (i + 1, c, _v(p["source"][j]), _v(p["target"][j])))
            else:
                for side in ("only_source", "only_target"):
                    for r in ev.get(side, [])[:3]:
                        L.append("- %s: %s" % (side.replace("_", " "), _cell(", ".join(
                            "%s=%s" % (c, _v(v, 30)) for c, v in zip(cols, r)), 400)))
        L.append("")
    else:
        L.append("Parameters: %s; returns %s / %s; tuples: %s; arguments of the calls made: %s; outcomes: %s." % (
            ", ".join("%s %s/%s" % tuple(p) for p in o.get("params", [])) or "none", o["returns"][0], o["returns"][1],
            o.get("tuples"), ", ".join("%s %d" % kv for kv in o.get("calls_by_origin", {}).items()) or "-",
            o.get("outcomes")) + " Every call is listed under Function calls made.")
        calls = ev.get("differing_calls") or ev.get("one_sided_errors") or []
        ru = [c for c in o.get("calls", []) if c.get("agrees_under")]
        if ru:
            L.append("Calls that differ strictly and agree under a rule: %d (%s); each is marked in Function calls "
                     "made." % (len(ru), ", ".join("%s %d" % (r, sum(c["agrees_under"] == r for c in ru))
                                                     for r in sorted({c["agrees_under"] for c in ru}))))
        if calls:
            L += ["", "| call | arguments from | source | target |", "|---|---|---|---|"]
            for c in calls[:3]:
                L.append("| `%s` | %s | %s | %s |" % (_cell(c["source_sql"], 160), c.get("values_from") or
                                                     origin_of(c), _v(c["source"]), _v(c["target"])))
            L += ["", "Target call: `%s`" % _cell(calls[0]["target_sql"], 300)]
        L.append("")
    return L


def _rules_text(rules: list) -> str:
    if not rules:
        return "none (every reading is the strict one)"
    return "; ".join("%s%s: %s" % (r["rule"], (" = %d" % r["n"]) if r.get("n") is not None else "", r["meaning"])
                     for r in rules)


def float_note(ft: dict) -> str:
    """The visible note of an object some of whose values were compared as floating values."""
    out = "%d value pairs compared as 64-bit floating values at the built-in relative tolerance %s; %d of them agreed " \
          "only because of that tolerance" % (ft["value_pairs"], ft["rel_tol"], ft["agreed_only_at_tolerance"])
    if ft.get("significant_digits"):
        out += " (%d of those would differ at significant_digits = %d; the built-in tolerance governs)" % (
            ft.get("would_differ_at_significant_digits", 0), ft["significant_digits"])
    return out


NAMED = 30  # differences not accepted named in the sign-off summary of report.md (report.json lists them all)


def _signoff(res: dict) -> list[str]:
    """The sign-off summary: the first section of report.md."""
    so = res.get("signoff")
    if not so:
        return []
    rec = so["record"]
    L = ["## Sign-off summary", "",
         "**%s.**%s" % ("Clean for sign-off" if so["clean"] else "Not clean for sign-off",
                        (" " + "; ".join(so["why_not_clean"]) + ".") if so["why_not_clean"] else ""), "",
         "| | |", "|---|---|",
         "| differences not accepted | %d%s |" % (so["differences_not_accepted"], (": " + _cell(", ".join(
             "%s (%s, %s%s)" % (x["name"], x["kind"], x["verdict"], ", in the calls made only calls passing '' differ" if x.get(
                 "differs_only_with_empty_string") else "") for x in so["not_accepted"][:NAMED]), 100000) + (
             "; and %d more, not named here: report.json lists them all (signoff.not_accepted)" % (
                 len(so["not_accepted"]) - NAMED) if len(so["not_accepted"]) > NAMED else "")) if so["not_accepted"]
                                                  else ""),
         "| of them, functions where, in the calls made, only calls that pass an empty string differ | %d |" % so.get(
             "differ_only_with_empty_string", 0),
         "| calls that found those differences, arguments from | %s |" % (_cell(", ".join(
             "%s %d" % kv for kv in so.get("differing_calls_by_origin", {}).items()), 400) or "-"),
         "| differences accepted | %d |" % so["accepted"],
         "| of them, new, changed or appeared since the last run (an administrator reviews each: its entry still "
         "accepts it) | %s |" % _accepted_changed(so),
         "| agreeing only under a rule | %d objects%s |" % (so["agreeing_only_under_a_rule"], ("; value pairs: " + ", ".join(
             "%s %d" % kv for kv in so["value_pairs_agreeing_only_under"].items())) if so["rules_in_force"] else ""),
         "| tolerance rules in force | %s |" % (", ".join(
             r["rule"] + (" = %d" % r["n"] if r.get("n") is not None else "") for r in so["rules_in_force"]) or "none"),
         "| since the last run | %s |" % ("no previous report given" if so["since_last_run"] is None else
                                         "%(new)d new, %(changed)d changed, %(fixed)d fixed, %(appeared_and_differ)d "
                                         "appeared and differ, %(disappeared)d disappeared" % so["since_last_run"]),
         "| not decided (counted apart) | %d undefined on this data, %d cannot tell%s |" % (
             so["undefined"], so["cannot_tell"], (" (of them %d because every call that could be judged was set "
                                                  "aside as too long)" % so["cannot_tell_too_long"])
             if so.get("cannot_tell_too_long") else ""),
         "| variable by nature (their values depend on the clock or on chance: between runs only their stable part "
         "is compared) | %d objects, of which %d differ and are not accepted |" % (
             so.get("variable_by_nature", 0), so.get("variable_by_nature_and_differ_not_accepted", 0)),
         "| objects where floating values agreed only at the built-in tolerance | %d (of %d objects with floating "
         "values compared; relative tolerance %s) |" % (so.get("objects_agreeing_only_at_float_tolerance", 0),
                                                        so.get("objects_with_float_values_compared", 0), REL_TOL),
         "| function calls not compared | %d set aside as too long, %d not made (an argument does not fit) |" % (
             so.get("calls_set_aside_too_long", 0), so.get("calls_not_made_argument_does_not_fit", 0)),
         "| left out, not run | %d left out (see Left out), %d not run%s |" % (so["left_out"], so["not_run"], _not_run_since(so)),
         "| acceptance entries that no longer fit | %d |" % so["entries_no_longer_fit"],
         "| exit code | %d%s |" % (so["exit_code"], (": " + _cell(so["exit_code_meaning"], 400))
                                    if so.get("exit_code_meaning") else ""),
         "| sqlverify | %s |" % rec["tool_version"],
         "| source | `%s`, %s; schemas read: %s |" % (rec["source"]["endpoint"], _cell(
             rec["source"]["engine_version"] or "-", 200), ", ".join(rec["source"].get("schemas") or []) or "-"),
         "| target | `%s`, %s; schemas read: %s%s |" % (rec["target"]["endpoint"], _cell(
             rec["target"]["engine_version"] or "-", 200), ", ".join(rec["target"].get("schemas") or []) or "-",
             ("; package schemas read: " + ", ".join(rec["target"]["package_schemas"]))
             if rec["target"].get("package_schemas") else ""),
         "| run | %s to %s |" % (rec["started"], rec["finished"]),
         "| acceptance file | %s |" % (("`%s`, SHA-256 `%s`" % (rec["acceptance_file"].get("path") or
                                                              rec["acceptance_file"]["file"],
                                                              rec["acceptance_file"]["sha256"]))
                                      if rec["acceptance_file"] else "none"),
         "| mapping file | %s |" % (("`%s`, SHA-256 `%s`" % (rec["mapping_file"]["file"], rec["mapping_file"]["sha256"]))
                                   if rec["mapping_file"] else "none"),
         "| previous report | %s |" % (("`%s`, SHA-256 `%s`" % (rec["previous_report"].get("path") or
                                                              rec["previous_report"]["file"],
                                                              rec["previous_report"]["sha256"]))
                                      if rec["previous_report"] else "none"),
         "| rows held identically | %s rows in %d of %d tables |" % (rec["rows_held_identically"],
                                                                      rec["tables_held_identically"],
                                                                      rec["tables_on_both_sides"]), ""]
    return L


def _accepted_changed(so: dict) -> str:
    acc = so.get("accepted_changed_since_last_run")
    if acc is None:
        return "no previous report given"
    if not acc:
        return "0"
    return "%d: %s" % (len(acc), _cell("; ".join("%s (%s, %s: %s)" % (x["name"], x["kind"], x["category"], x["detail"])
                                                   for x in acc[:NAMED]), 100000) + (
        "; and %d more: report.json lists them all (signoff.accepted_changed_since_last_run)" % (len(acc) - NAMED)
        if len(acc) > NAMED else ""))


def _not_run_since(so: dict) -> str:
    """How the objects not run appear in Since the last run: each is NOT RUN NOW there; objects of the previous
    report of a kind not compared now (--objects) are NOT RUN NOW too without being paired, and are named apart."""
    sl = so.get("since_last_run")
    if not sl or "not_run_now" not in sl:
        return ""
    extra = sl.get("not_run_now_kind_not_compared", 0)
    return " (in Since the last run: %d NOT RUN NOW%s)" % (sl["not_run_now"], (
        ", of them %d of a kind not compared now (--objects), so not paired and not among the %d" % (
            extra, so["not_run"])) if extra else "")


def _since(res: dict) -> list[str]:
    sl = res.get("since_last_run")
    if not sl:
        return []
    c = sl["counts"]
    p = sl["previous"]
    L = ["## Since the last run", "",
         "Compared with `%s` (run started %s, sqlverify %s). %s." % (
             p.get("path") or p["file"], p.get("started"), p.get("tool_version"),
             ", ".join("%s %d" % (k, c[k]) for k in c)), ""]
    for n in sl["notes"]:
        L.append("Note: %s." % n)
    if sl["notes"]:
        L.append("")
    L += ["| category | object | kind | before | now | detail |", "|---|---|---|---|---|---|"]
    order = {k: i for i, k in enumerate(("NEW", "CHANGED", "FIXED", "APPEARED", "DISAPPEARED", "NOT RUN NOW",
                                         "NOT RUN BEFORE", "UNCHANGED"))}
    rows = sorted(sl["objects"], key=lambda r: (order.get(r["category"], 99), r["kind"], r["name"]))
    L += _capped(["| %s | %s | %s | %s | %s | %s |" % (
        r["category"], r["name"], r["kind"], r.get("before", "-"), r.get("now", "-") + (
            " (accepted)" if r.get("accepted") else ""), _cell(_since_detail(r), 400)) for r in rows], "objects")
    L.append("")
    return L


def _since_detail(r: dict) -> str:
    d = r.get("detail", "")
    if r.get("differs_only_with_empty_string"):
        d += "; in the calls made, only calls that pass an empty string differ"
    if r.get("differing_calls_by_origin"):
        d += "; calls that find the difference, arguments from: " + ", ".join(
            "%s %d" % kv for kv in r["differing_calls_by_origin"].items())
    return d


def _no_fit(res: dict) -> list[str]:
    nf = res.get("no_longer_fit", [])
    entries = (res.get("acceptance") or {}).get("entries", [])
    L = ["## Acceptance entries that no longer fit (%d)" % len(nf), "",
         "An entry that no longer fits accepts nothing: its object, if it differs, counts. Kinds: no longer differs "
         "(the entry is no longer needed); object does not exist; lapsed (its date has passed); differs outside the "
         "accepted scope (other columns, or a verdict that columns cannot accept); names more than one object; "
         "object left out in this run.", ""]
    if nf:
        L += ["| entry | object | kind | detail |", "|---|---|---|---|"]
        for e in nf:
            more = "; ".join("also %s: %s" % (x["kind"], x["detail"]) for x in e.get("also", []))
            L.append("| %d | %s | %s | %s |" % (e["entry"], _cell(e["object"]), e["kind"],
                                                _cell(e["detail"] + ("; " + more if more else ""), 400)))
        L.append("")
    nr = [e for e in entries if e.get("status", "").startswith("object not run")]
    if nr:
        L += ["Entries whose object was not run in this run (they neither fit nor fail): %s." % ", ".join(
            "%d (%s)" % (e["entry"], e["object"]) for e in nr), ""]
    return L
