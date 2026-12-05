"""The two reports of a run: JSON for tools (everything), Markdown for people."""
from __future__ import annotations

import json
from typing import Any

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
    if isinstance(x, dict) and "error" in x:
        s = "error: " + str(x["error"])
    elif isinstance(x, str) and not x.startswith(("TS:", "D:", "T:", "TSZ:", "I:", "HEX:", "MONEY-TEXT:")):
        s = "'%s'" % x
    else:
        s = plain_text(x)
    s = s.replace("|", "\\|").replace("\n", " ")
    return s if len(s) <= width else s[:width - 3] + "..."


def _cell(s: str, width: int = 300) -> str:
    s = str(s).replace("|", "\\|").replace("\n", " ")
    return s if len(s) <= width else s[:width - 3] + "..."


def markdown(res: dict) -> str:
    L = ["# sqlverify report", ""]
    L += ["| | |", "|---|---|",
          "| source | `%s` |" % res["source"]["endpoint"], "| source engine | %s |" % _cell(res["source"]["version"]),
          "| target | `%s` |" % res["target"]["endpoint"], "| target engine | %s |" % _cell(res["target"]["version"]),
          "| run | %s to %s (%s s) |" % (res["started"], res.get("finished", "?"), res.get("seconds", "?")),
          "| rows | %s |" % res.get("rows", {}).get("mode", "-"),
          "| sqlverify | %s |" % res["tool"]["version"], ""]
    if res.get("plan_only"):
        rw = res.get("rows", {})
        L += ["Plan only: no view or function was compared.", "", "Rows: %s; tables: %s; rows held identically: %s." % (
            rw.get("mode"), rw.get("summary"), rw.get("rows_held_identically")), "", "```",
            json.dumps(res["pairing"], indent=1)[:4000], "```"]
        return "\n".join(L) + "\n"
    sm = res["summary"]
    L += ["## Result", "", "Exit code **%d**: %s." % (res["exit_code"], {
        0: "nothing differs", 1: "something differs"}.get(res["exit_code"], "could not run")), ""]
    L += ["| verdict | views | functions | meaning |", "|---|---|---|---|"]
    for v in ORDER:
        L.append("| %s | %d | %d | %s |" % (v, sm["verdicts"].get("view", {}).get(v, 0),
                                            sm["verdicts"].get("function", {}).get(v, 0), MEANING[v]))
    L.append("| left out | %d | %d | see below |" % (sm["left_out"].get("view", 0), sm["left_out"].get("function", 0)))
    L += ["", "Objects that differ (%s): **%d**, of which %d with a cause named from the cause table. Not decided, "
          "counted apart: UNDEFINED ON THIS DATA %d, CANNOT TELL %d. No difference found: %d. Objects SAME with a "
          "change of type only (values equal): %d." % (", ".join(DIFFERS), sm["differ"], sm.get("differ_with_cause", 0),
                                                       sm.get("undefined", 0), sm.get("cannot_tell", 0),
                                                       sm.get("no_difference", 0), sm["same_with_type_change"]), ""]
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
    ds = [o for o in objs if o["verdict"] in DIFFERS]
    L += ["## Objects that differ (%d)" % len(ds), ""]
    for o in ds:
        L += _object(o)
    us = [o for o in objs if o["verdict"] in UNDECIDED]
    L += ["## Objects undefined on this data or that cannot be told (%d)" % len(us), ""]
    for o in us:
        L += _object(o)
    same = [o for o in objs if o["verdict"] in AGREES]
    L += ["## Objects with no difference found (%d)" % len(same), "", "| object | kind | verdict | note |",
          "|---|---|---|---|"]
    for o in same:
        note = ""
        if o.get("type_changes"):
            note = "type change, values equal: " + ", ".join("%s %s / %s" % (t["column"], t["source"], t["target"])
                                                             for t in o["type_changes"][:4])
        L.append("| %s | %s | %s | %s |" % (o["name"], o["kind"], o["verdict_text"], _cell(note, 200)))
    L += ["", "## Left out (%d)" % len(res["left_out"]), "", "| object | kind | reason |", "|---|---|---|"]
    for x in res["left_out"]:
        L.append("| %s | %s | %s |" % (x["name"], x["kind"], _cell(x["reason"], 240)))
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


def _calls(o: dict) -> list[str]:
    L = ["", "### %s: %s, %d calls" % (o["name"], o["verdict_text"], len(o.get("calls", []))), "",
         "Parameters: %s." % (", ".join(p[0] for p in o.get("params", [])) or "none"), "",
         "| call | origin | arguments | source | target | outcome |", "|---|---|---|---|---|---|"]
    for c in o.get("calls", []):
        origin = c["origin"] if "from" not in c else "%s; from %s" % (c["origin"], _cell(c["from"], 80))
        L.append("| %s | %s | %s | %s | %s | %s |" % (c["tid"], origin, _cell(", ".join(
            _v(v, 40) for v in c["values"]) or "-", 400), _v(c["source"]), _v(c["target"]), c.get("outcome", "")))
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
    if o["kind"] == "view":
        if o.get("errors"):
            L += ["- source: %s" % _cell(o["errors"].get("source") or "ran"),
                  "- target: %s" % _cell(o["errors"].get("target") or "ran"), ""]
        if ev:
            L.append("Rows: source %d, target %d; rows on one side only: source %d, target %d; columns that differ: "
                     "%s." % (o["rows"][0], o["rows"][1], ev["differing_rows"][0], ev["differing_rows"][1],
                              ", ".join(ev.get("differing_columns", [])) or "-"))
            cols = [c[0] for c in ev.get("columns", [])]
            if ev.get("pairs"):
                L += ["", "| row | column | source | target |", "|---|---|---|---|"]
                for i, p in enumerate(ev["pairs"][:3]):
                    for j, c in enumerate(cols):
                        if c in ev.get("differing_columns", []) and j < len(p["source"]):
                            L.append("| %d | %s | %s | %s |" % (i + 1, c, _v(p["source"][j]), _v(p["target"][j])))
            else:
                for side in ("only_source", "only_target"):
                    for r in ev.get(side, [])[:3]:
                        L.append("- %s: %s" % (side.replace("_", " "), _cell(", ".join(
                            "%s=%s" % (c, _v(v, 30)) for c, v in zip(cols, r)), 400)))
        L.append("")
    else:
        L.append("Parameters: %s; returns %s / %s; tuples: %s; outcomes: %s." % (
            ", ".join("%s %s/%s" % tuple(p) for p in o.get("params", [])) or "none", o["returns"][0], o["returns"][1],
            o.get("tuples"), o.get("outcomes")) + " Every call is listed under Function calls made.")
        calls = ev.get("differing_calls") or ev.get("one_sided_errors") or []
        if calls:
            L += ["", "| call | origin | source | target |", "|---|---|---|---|"]
            for c in calls[:3]:
                L.append("| `%s` | %s | %s | %s |" % (_cell(c["source_sql"], 160), c["origin"], _v(c["source"]),
                                                     _v(c["target"])))
            L += ["", "Target call: `%s`" % _cell(calls[0]["target_sql"], 300)]
        L.append("")
    return L
