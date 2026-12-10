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


def _sig(d: decimal.Decimal) -> int:
    """The significant digits of a number other than zero."""
    return len(d.normalize(decimal.Context(prec=1000)).as_tuple().digits)


_LONG_LABEL = re.compile(r"\((20|30) decimals[,)]")  # a call's note: a number of long decimals (`scales.LONG_DECIMALS`)


def r_decimal_digits(rec: dict, ctx: dict) -> str:
    """Two exact numbers that agree to 12 significant digits and differ beyond, and texts that divide. For a routine
    compared by its effects, outputs or rows, or a trigger's statement: only in a call not in agreement that passes a
    number of long decimals (20 or 30, `scales.LONG_DECIMALS`), its OUT values, returned values or changed rows."""
    if "/" not in _texts(ctx):
        return ""
    if rec.get("compared_by") or rec["kind"] == "trigger":
        ev = rec.get("evidence", {})
        for c in rec.get("calls") or ev.get("differing_calls", []):
            if c.get("outcome") != "differs" or not _LONG_LABEL.search(str(c.get("note") or "")):
                continue
            for s, t in _value_pairs({"differences": c.get("differences") or []}):
                a, b = _dec(s), _dec(t)
                if a is not None and b is not None and a != b and a != 0 and \
                        abs((a - b) / a) < decimal.Decimal("1e-12") and _sig(b) < _sig(a):
                    return "a call that passes a number of %s decimals gives a number that agrees to 12 " \
                           "significant digits on both sides and differs beyond, the target keeping fewer digits " \
                           "(source %s, target %s; call %s), and the texts divide" % (
                               _LONG_LABEL.search(c["note"]).group(1), a, b, c.get("tid", "?"))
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


_ORA_12899 = re.compile(r"ORA-12899\b.*?\(actual: (\d+), maximum: (\d+)\)", re.S)
_SHORT = re.compile(r"^'(.)' x (\d+)$")  # a long text of one character as the reports show it (`lengths.short`)
_LITERAL = re.compile(r"'(.)' x (\d+)|'((?:[^']|'')*)'")  # in a statement: the short form, or a literal


def _texts_of(c: dict) -> list[str]:
    """Every text a call passes: its arguments (a long one in the reports' short form read back as the text it stands
    for), and the literals of its statements (a trigger's statement carries its values there)."""
    found: list[str] = []
    for v in c.get("values") or []:
        if isinstance(v, str):
            m = _SHORT.match(v)
            found.append(m.group(1) * int(m.group(2)) if m else v)
    for k in ("source_sql", "target_sql"):
        for m in _LITERAL.finditer(c.get(k) or ""):
            found.append(m.group(1) * int(m.group(2)) if m.group(1) is not None else m.group(3).replace("''", "'"))
    return found


def _multibyte_texts(c: dict) -> list[tuple[int, int]]:
    """(characters, bytes in UTF-8) of every text a call passes that has a character of more than one byte."""
    out = []
    for t in _texts_of(c):
        n, b = len(t), len(t.encode("utf-8"))
        if b > n and (n, b) not in out:
            out.append((n, b))
    return out


def _one_byte_runs(c: dict) -> set[int]:
    """The lengths of the texts of one repeated one-byte character a call passes (the tool's values at a size,
    `lengths`: 'a' x N)."""
    return {len(t) for t in _texts_of(c) if t and len(set(t)) == 1 and len(t[0].encode("utf-8")) == 1}


def _error(side: Any) -> str:
    return str(side.get("error", "")) if isinstance(side, dict) else ""


def _target_holds_more(calls: list, size: int) -> str:
    """Whether the calls show that the target does not refuse what the source refuses for its length alone: a text of
    more than `size` one-byte characters refused by the source only ('' when none was, and at least one such text was
    passed: then the refusal of the multi-byte text is by its bytes). 'none passed' when no call passed one."""
    longer = [c for c in calls if any(m > size for m in _one_byte_runs(c)) and
              c.get("outcome") not in ("not_fit", "not_made_time_limit")]
    if not longer:
        return "none passed"
    return "refused by the source only" if any(c.get("outcome") == "error_source" for c in longer) else ""


def r_byte_char_length(rec: dict, ctx: dict) -> str:
    """A text of multi-byte characters at a declared size: only when a call passes such a text, the source refuses it
    with ORA-12899 (a column) or ORA-06502 "character string buffer too small" (a variable) while the target accepts
    it (no error), and its characters fit a size the source counts in bytes while its bytes do not (the size of
    ORA-12899's message, or for ORA-06502 a size declared in the source's texts or columns and counted in bytes); and
    when the calls also passed a text of more one-byte characters than that size, and no such call failed on the
    source only (one that did shows a size the target does not hold at all, not a size counted otherwise)."""
    if rec["kind"] == "view":
        return ""
    sizes = [n for n, sem in ctx.get("source_sizes") or []
             if sem == "byte" or (sem == "" and ctx.get("source_bytes_default"))]
    ev = rec.get("evidence", {})
    calls = rec.get("calls") or (ev.get("one_sided_errors", []) + ev.get("differing_calls", []))
    for c in calls:
        if c.get("outcome", "error_source") != "error_source":
            continue
        err, terr = _error(c.get("source")), _error(c.get("target"))
        if not err or terr:
            continue  # the source refuses, the target accepts
        m = _ORA_12899.search(err)
        for n, b in _multibyte_texts(c):
            if m:
                fit = [int(m.group(2))] if n <= int(m.group(2)) < b else []
                how = "with ORA-12899 at a size of %d bytes" % fit[0] if fit else ""
            elif "ORA-06502" in err and "character string buffer too small" in err:
                fit = [x for x in sizes if n <= x < b]
                how = "with ORA-06502 where its text declares a size of %d bytes" % fit[0] if fit else ""
            else:
                fit = []
            if fit and not _target_holds_more(calls, fit[0]):
                return "the source refuses %d characters (%d bytes) %s, and the target takes them, while no text of " \
                       "more one-byte characters fails on the source only (call %s)" % (n, b, how, c.get("tid", "?"))
    return ""


_SCALE_LABEL = re.compile(r"one more than the declared scale (\d+)")


def r_scale_rounding(rec: dict, ctx: dict) -> str:
    """A number rounded to a declared scale on one side only: only when a call that differs carries the label of a
    number at a declared scale (`scales`: s + 1 decimals) and the two sides declare different precisions or scales for
    that scale s (in their texts and the columns written: `ctx["source_numeric"]`, `ctx["target_numeric"]`, sets of
    (precision, scale))."""
    if rec["kind"] == "view":
        return ""
    src = {tuple(x) for x in ctx.get("source_numeric") or []}
    tgt = {tuple(x) for x in ctx.get("target_numeric") or []}
    # every call that differs (the evidence shows only the first three)
    differ = [c for c in rec.get("calls") or [] if c.get("outcome") == "differs"] or \
        rec.get("evidence", {}).get("differing_calls", [])
    for c in differ:
        m = _SCALE_LABEL.search(str(c.get("note") or ""))
        if not m:
            continue
        sc = int(m.group(1))
        s_at, t_at = {x for x in src if x[1] == sc}, {x for x in tgt if x[1] == sc}
        if s_at != t_at:
            def said(xs: set) -> str:
                return ", ".join("(%d,%d)" % x for x in sorted(xs)) or "none"
            return "a call that differs passes a number of %d decimals, one more than the scale %d, which the two " \
                   "sides declare differently (source %s, target %s; call %s)" % (
                       sc + 1, sc, said(s_at), said(t_at), c.get("tid", "?"))
    return ""


ORA_NUMBER_MAX = decimal.Decimal("1e126")  # Oracle's NUMBER holds less in magnitude; it reads its infinity as this
ORA_NUMBER_MIN = decimal.Decimal("1e-130")  # the smallest magnitude it holds other than zero
_EXP_LITERAL = re.compile(r"(?<![\w.])-?\d(?:\.\d+)?E[+-]?\d+\b")  # a number the Oracle side was given as 1E125
EDGE_VALUES = ("update a column to a number at the edges of the number types",
               "insert a number at the edges of the number types")  # `functions.EDGE_STATEMENTS`
ORIGIN_EDGE = "a number at the edges of the engines' number types"  # `functions.ORIGIN_EDGE`


def _beyond_oracle(d: decimal.Decimal) -> str:
    """'above' or 'below' when a number other than zero is beyond what Oracle's NUMBER holds, else ''."""
    if d == 0:
        return ""
    return "above" if d.copy_abs() >= ORA_NUMBER_MAX else "below" if d.copy_abs() < ORA_NUMBER_MIN else ""


def _edge_passed(c: dict) -> decimal.Decimal | None:
    """The number at the edges of the number types a call passes or a statement writes (the label of the call or the
    statement's kind says it is one): its largest argument in magnitude, else the exponent literal of the Oracle side's
    statement; None for any other call."""
    if c.get("values_from") not in (ORIGIN_EDGE,) + EDGE_VALUES and c.get("origin") != "number edge":
        return None
    nums = [_dec(v) for v in c.get("values") or [] if isinstance(v, dict) and "dec" in v]
    nums = [d for d in nums if d is not None and d != 0]
    nums += [decimal.Decimal(m.group(0)) for m in _EXP_LITERAL.finditer(c.get("source_sql") or "")]
    if not nums:
        return None
    return max(nums, key=lambda d: (abs(d.adjusted()), d.copy_abs()))


def _value_pairs(x: Any) -> list[tuple[Any, Any]]:
    """(source value, target value) pairs that differ in a call's evidence: a function's two results, an OUT value or
    a returned value, the values of paired rows."""
    out: list[tuple[Any, Any]] = []
    if isinstance(x, dict):
        if x.get("pairs"):
            for p in x["pairs"]:
                if isinstance(p, dict) and isinstance(p.get("source"), list) and isinstance(p.get("target"), list):
                    out += [(a, b) for a, b in zip(p["source"], p["target"]) if a != b]
        elif x.get("only_source") and x.get("only_target"):  # rows not paired: one of each side, column by column
            for r, q in zip(x["only_source"], x["only_target"]):
                if isinstance(r, list) and isinstance(q, list):
                    out += [(a, b) for a, b in zip(r, q) if a != b]
        elif "source" in x and "target" in x and x.get("source") != x.get("target"):
            out.append((x["source"], x["target"]))
        for d in x.get("differences") or []:
            out += _value_pairs(d)
    return out


def _sci(d: decimal.Decimal) -> str:
    """A number as the reason shows it: in exponent form when its power of ten is beyond 20 either way (1E+126)."""
    return str(d.normalize(decimal.Context(prec=1000))) if d != 0 and abs(d.adjusted()) > 20 else str(d)


def r_number_edges(rec: dict, ctx: dict) -> str:
    """A number at the edges of what Oracle's NUMBER holds, inside the routine: named only when a call (or statement)
    not in agreement passes a number at the edges of the number types (one both sides' types hold: the largest
    magnitude Oracle holds, 1E125, 1E-130, 1E38 to 1E40, 1E-40) and its evidence shows Oracle's side passing the limit
    where PostgreSQL's numeric does not: the source fails with numeric overflow (ORA-01426, or PLS-00569 in a PL/SQL
    block) where the target does not fail; or the source holds an infinity (read back as 1E126) where the target holds
    another number; or the source holds zero where the target holds a number other than zero below 1E-130."""
    if rec["kind"] == "view":
        return ""
    ev = rec.get("evidence", {})
    calls = rec.get("calls") or (ev.get("one_sided_errors", []) + ev.get("differing_calls", []))
    for c in calls:
        if c.get("outcome") not in ("error_source", "differs"):
            continue
        passed = _edge_passed(c)
        if passed is None:
            continue
        tid = c.get("tid", "?")
        if c["outcome"] == "error_source":
            err, terr = _error(c.get("source")), _error(c.get("target"))
            m = re.search(r"\b(ORA-01426|PLS-00569)\b", err)
            if m and not terr:
                return "a call that passes %s fails on the source with %s (numeric overflow), and the target takes it " \
                       "(call %s)" % (_sci(passed), m.group(1), tid)
            continue
        for a, b in _value_pairs({"differences": c.get("differences") or []}) + \
                ([(c.get("source"), c.get("target"))] if "differences" not in c else []):
            da, db = _dec(a), _dec(b)
            if da is None or db is None:
                continue
            if da.copy_abs() == ORA_NUMBER_MAX and db != da:
                return "a call that passes %s gives an infinity on the source (read back as %s) where the target " \
                       "holds %s (call %s)" % (_sci(passed), _sci(da), _sci(db), tid)
            if da == 0 and _beyond_oracle(db) == "below":
                return "a call that passes %s gives 0 on the source where the target holds %s, below the smallest " \
                       "number the source's NUMBER holds (call %s)" % (_sci(passed), _sci(db), tid)
    return ""


KEY_SHIFT = "update a key column over several rows"  # `triggers.KEY_SHIFT`, the kind of such a statement


def r_key_row_by_row(rec: dict, ctx: dict) -> str:
    """A key checked row by row on one side and at the end of the statement on the other: only for a trigger's
    statement that shifts a numeric key column by one over two rows (`triggers.KEY_SHIFT`) and that fails on the target
    only with a duplicate key (PostgreSQL: "duplicate key value violates unique constraint", SQLSTATE 23505), the
    source running it."""
    if rec["kind"] != "trigger":
        return ""
    ev = rec.get("evidence", {})
    for c in rec.get("calls") or ev.get("one_sided_errors", []):
        if c.get("values_from") != KEY_SHIFT or c.get("outcome") != "error_target":
            continue
        err = _error(c.get("target"))
        if re.search(r"duplicate key value violates unique constraint|\b23505\b", err) and not _error(c.get("source")):
            return "a statement that shifts a key column by one over two rows fails on the target only with a " \
                   "duplicate key (statement %s)" % c.get("tid", "?")
    return ""


WEAK = {"select_into_no_row", "instr_null"}  # rules that read only the texts, not the differing values
# the rules that read the evidence of an entry compared by its effects, outputs or rows, or of a trigger entry (the
# calls' arguments, labels and errors); the others read the evidence of views and of functions compared by value
EVERY_KIND = {"byte_char_length", "scale_rounding", "number_edges", "decimal_digits", "key_row_by_row"}
RULES: dict[str, Callable[[dict, dict], str]] = {
    name[2:]: fn for name, fn in globals().items() if name.startswith("r_") and callable(fn)}


def name_causes(rec: dict, ctx: dict, pair: str, table: list[dict]) -> list[dict]:
    """The causes whose rule holds for this object. pair: 'oracle>postgres'."""
    out = []
    by_effects = bool(rec.get("compared_by")) or rec["kind"] == "trigger"
    for c in table:
        rule = c.get("rule")
        if not rule or rule not in RULES:
            continue
        if by_effects and rule not in EVERY_KIND:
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
