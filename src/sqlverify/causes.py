"""Naming the cause of a difference from the shipped cause table (data/causes.json).

Each cause in the table may carry a rule: a test on the object's evidence (the differing values, the calls, the
errors) and on its two texts. A cause is named for an object only when its rule holds and the cause was seen on
the object's engine pair (or on any pair, for the generic ones). A rule names a likely cause; it is not proof, and
the report says which rule matched. Causes without a rule (two scripts that say different things) are never named
automatically.
"""
from __future__ import annotations

import decimal
import html
import json
import re
from collections.abc import Callable
from importlib import resources
from typing import Any

from .values import is_text


def load() -> list[dict]:
    with resources.files("sqlverify").joinpath("data/causes.json").open(encoding="utf-8") as f:
        return json.load(f)["causes"]


def _dec(v: Any) -> decimal.Decimal | None:
    if isinstance(v, dict) and "dec" in v:
        return decimal.Decimal(v["dec"])
    if isinstance(v, int) and not isinstance(v, bool):
        return decimal.Decimal(v)
    return None


def _pairs(rec: dict) -> list[tuple[Any, Any]]:
    """(source value, target value) pairs that differ, from a view's paired rows or a function's calls."""
    out = []
    ev = rec.get("evidence", {})
    if rec["kind"] == "view":
        cols = [c[0] for c in ev.get("columns", [])]
        idx = [i for i, c in enumerate(cols) if c in ev.get("differing_columns", [])]
        for p in ev.get("pairs", []):
            for i in idx:
                if i < len(p["source"]) and i < len(p["target"]) and p["source"][i] != p["target"][i]:
                    out.append((p["source"][i], p["target"][i]))
    else:
        for c in ev.get("differing_calls", []):
            out.append((c.get("source"), c.get("target")))
    return out


def _texts(ctx: dict) -> str:
    return (ctx.get("source_text", "") + "\n" + ctx.get("target_text", "")).lower()


def _errors(rec: dict) -> str:
    ev = rec.get("evidence", {})
    parts = [json.dumps(rec.get("errors", {}))] + [json.dumps(c) for c in ev.get("one_sided_errors", [])]
    return " ".join(parts) + " " + rec.get("reason", "")


def r_empty_string_null(rec: dict, ctx: dict) -> str:
    for s, t in _pairs(rec):
        if (s is None and t == "") or (s == "" and t is None):
            return "a value is NULL on one side and '' on the other"
    if rec["kind"] == "function":
        for c in rec.get("evidence", {}).get("differing_calls", []):
            if "" in (c.get("values") or []):
                return "a differing call passes '' (call %s)" % c["tid"]
    return ""


def r_concat_null(rec: dict, ctx: dict) -> str:
    if "||" not in _texts(ctx):
        return ""
    for s, t in _pairs(rec):
        if is_text(s) and s != "" and t is None:
            return "a text on the source is NULL on the target, and the texts concatenate with ||"
    return ""


def r_decimal_digits(rec: dict, ctx: dict) -> str:
    if "/" not in _texts(ctx):
        return ""
    for s, t in _pairs(rec):
        a, b = _dec(s), _dec(t)
        if a is not None and b is not None and a != b and a != 0 and abs((a - b) / a) < decimal.Decimal("1e-12"):
            return "two exact numbers agree to 12 significant digits and differ beyond, and the texts divide"
    return ""


def _before_gregorian(c: dict) -> bool:
    """A call passes a date before 1582-10-05 (the days Oracle's calendar counts in the Julian calendar; 5 to 14
    October 1582 do not exist there, and such a value is never passed: `functions.instant_problems`)."""
    for v in c.get("values") or []:
        m = re.match(r"^(?:TS|D|TSZ):(\d{4})-(\d\d)-(\d\d)", v) if isinstance(v, str) else None
        if m and (int(m.group(1)), int(m.group(2)), int(m.group(3))) < (1582, 10, 5):
            return True
    return False


def r_julian(rec: dict, ctx: dict) -> str:
    """Only when the calendar explains every difference: each differing call passes a date before 1582-10-05, and
    the two results are numbers, dates or texts that both sides returned (a count or a day moved by the calendar),
    not an error or NULL on one side."""
    differ = [c for c in rec.get("calls", []) if c.get("outcome") == "differs"] or \
        rec.get("evidence", {}).get("differing_calls", [])
    if not differ:
        return ""
    for c in differ:
        if not _before_gregorian(c) or c.get("source") is None or c.get("target") is None or \
                isinstance(c.get("source"), dict) and "error" in c["source"] or \
                isinstance(c.get("target"), dict) and "error" in c["target"]:
            return ""
    return "every differing call passes a date before 1582-10-05 (call %s)" % differ[0]["tid"]


def r_time_of_day_lost(rec: dict, ctx: dict) -> str:
    for s, t in _pairs(rec):
        if isinstance(s, str) and isinstance(t, str) and s.startswith("TS:") and not s.endswith("00:00:00") and \
                re.sub(r"^(TS|D):", "", t).split(" ")[0] == s[3:].split(" ")[0] and \
                (t.startswith("D:") or t.endswith("00:00:00")):
            return "the source keeps a time of day the target drops"
    return ""


def r_select_into_no_row(rec: dict, ctx: dict) -> str:
    if rec["kind"] != "function" or rec.get("verdict") != "DIFFERENT":
        return ""
    s, t = ctx.get("source_text", "").lower(), ctx.get("target_text", "").lower()
    pat = r"\bselect\b[^;]*?\binto\b"
    if re.search(pat, s, re.S) and re.search(pat, t, re.S) and not re.search(r"\binto\s+strict\b", t):
        return "both versions read with SELECT INTO, the target's without STRICT"
    return ""


def r_instr_null(rec: dict, ctx: dict) -> str:
    if re.search(r"\binstr\s*\(", _texts(ctx)) and "instr" in ctx.get("target_units", set()):
        return "the texts call instr, which the target defines as its own function"
    return ""


def r_reads_clock(rec: dict, ctx: dict) -> str:
    if rec.get("verdict") != "UNDEFINED ON THIS DATA":
        return ""
    m = re.search(r"\b(getdate|sysdate|systimestamp|current_timestamp|current_date|now|clock_timestamp|"
                  r"localtimestamp|sysdatetime)\b", _texts(ctx))
    return "the result changed between runs and the texts read the clock (%s)" % m.group(1) if m else ""


def r_unstable_function(rec: dict, ctx: dict) -> str:
    return "a call gave two results" if rec["kind"] == "function" and rec.get("verdict") == \
        "UNDEFINED ON THIS DATA" else ""


def r_plan_dependent(rec: dict, ctx: dict) -> str:
    if rec.get("verdict") == "UNDEFINED ON THIS DATA" and "another plan" in rec.get("reason", ""):
        return "the result changed under another plan"
    return ""


def r_integer_param_decimal(rec: dict, ctx: dict) -> str:
    return "the target refuses a decimal for an integer parameter" if re.search(
        r"invalid input syntax for type (integer|bigint|smallint)", _errors(rec)) else ""


def r_error_ora_01899(rec: dict, ctx: dict) -> str:
    return "the source raises ORA-01899" if "ORA-01899" in _errors(rec) else ""


def r_xml_escaping(rec: dict, ctx: dict) -> str:
    for s, t in _pairs(rec):
        if is_text(s) and is_text(t) and s != t and re.search(r"&(amp|lt|gt|quot|apos);", t) and html.unescape(t) == s:
            return "the target's text is the source's with XML escaping kept"
    return ""


def r_xml_empty_element(rec: dict, ctx: dict) -> str:
    if "xpath" not in ctx.get("target_text", "").lower():
        return ""
    for s, t in _pairs(rec):
        if s == "" and t is None:
            return "'' on the source, NULL on the target, and the target reads XML with xpath()"
    return ""


def r_xml_mixed_content(rec: dict, ctx: dict) -> str:
    if "xpath" not in ctx.get("target_text", "").lower():
        return ""
    for s, t in _pairs(rec):
        if is_text(s) and is_text(t) and t and s != t and t in s:
            return "the target's text is a part of the source's, and the target reads XML with xpath()"
    return ""


def _target_lost(rec: dict) -> bool:
    """The target returns no row where the source does, or a differing column is NULL in every target row."""
    rows = rec.get("rows", [0, 0])
    if rows[0] > 0 and rows[1] == 0:
        return True
    ev = rec.get("evidence", {})
    cols = [c[0] for c in ev.get("columns", [])]
    tr = ev.get("only_target", [])
    for c in ev.get("differing_columns", []):
        if c in cols and tr and all(r[cols.index(c)] is None for r in tr):
            return True
    return False


def r_xpath_below_root(rec: dict, ctx: dict) -> str:
    t = ctx.get("target_text", "").lower()
    if re.search(r"xpath\s*\(\s*'[a-z]+:", t) and _target_lost(rec):
        return "the target's xpath() paths start without '/' and select nothing"
    return ""


def r_xpath_fragment(rec: dict, ctx: dict) -> str:
    t = ctx.get("target_text", "").lower()
    if re.search(r"xpath\s*\(\s*'(?![a-z]+:)[a-z]", t) and _target_lost(rec):
        return "the target queries XML fragments with unprefixed paths and selects nothing"
    return ""


def r_parallel_unnest(rec: dict, ctx: dict) -> str:
    t = ctx.get("target_text", "").lower()
    if len(re.findall(r"unnest\s*\(\s*xpath", t)) >= 2 and rec.get("verdict") == "DIFFERENT":
        return "the target has several UNNEST(xpath(...)) in one select list"
    return ""


def r_error_sql0802(rec: dict, ctx: dict) -> str:
    return "the source raises SQL0802N" if "SQL0802N" in _errors(rec) else ""


def r_error_sql0811(rec: dict, ctx: dict) -> str:
    return "the source raises SQL0811N" if "SQL0811N" in _errors(rec) else ""


def r_char_padding(rec: dict, ctx: dict) -> str:
    for s, t in _pairs(rec):
        if is_text(s) and is_text(t) and s != t and s.replace(" ", "") == t.replace(" ", ""):
            return "the two texts differ only in blanks"
    return ""


def r_float_noise(rec: dict, ctx: dict) -> str:
    for s, t in _pairs(rec):
        if isinstance(s, float) and isinstance(t, float) and s != t and abs(s - t) <= 1e-6 * max(abs(s), abs(t)):
            return "two floating values differ in their last digits"
    return ""


def r_number_integer_type(rec: dict, ctx: dict) -> str:
    if rec.get("verdict") != "SAME ON n":
        return ""  # a note on a change of type only, never the cause of a difference
    for tc in rec.get("type_changes", []):
        if re.match(r"(?i)number", tc["source"]) and re.match(r"(?i)(integer|bigint|smallint|int)", tc["target"]):
            return "a NUMBER column is an integer column on the target (values equal)"
    return ""


WEAK = {"select_into_no_row", "instr_null"}  # rules that read only the texts, not the differing values
RULES: dict[str, Callable[[dict, dict], str]] = {
    name[2:]: fn for name, fn in globals().items() if name.startswith("r_") and callable(fn)}


def name_causes(rec: dict, ctx: dict, pair: str, table: list[dict]) -> list[dict]:
    """The causes whose rule holds for this object. pair: 'oracle>postgres'."""
    out = []
    for c in table:
        rule = c.get("rule")
        if not rule or rule not in RULES:
            continue
        if pair not in c["pairs"] and "any" not in c["pairs"]:
            continue
        why = RULES[rule](rec, ctx)
        if not why:
            continue
        entry = {"id": c["id"], "name": c["name"], "rule": rule, "matched_because": why}
        prev = [i for i, o in enumerate(out) if o["rule"] == rule]
        if not prev:
            out.append(entry)
        elif ("function" in c.get("features", [])) == (rec["kind"] == "function"):
            out[prev[0]] = entry  # of two causes with one rule, the one about this kind of object
    if any(o["rule"] not in WEAK for o in out):
        out = [o for o in out if o["rule"] not in WEAK]  # a rule on the values outranks a rule on the texts alone
    return out
