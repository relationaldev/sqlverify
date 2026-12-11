#!/usr/bin/env python3
"""Write docs/CAUSES.md from src/sqlverify/data/causes.json, the cause table the reports name causes from, and
docs/UPGRADE_CAUSES.md from src/sqlverify/data/upgrade_causes.json, the causes of upgrade runs (PostgreSQL to
PostgreSQL).

Usage, from the folder that holds pyproject.toml:  python3 scripts/gen_causes_doc.py
With --check it writes nothing and exits 1 when docs/CAUSES.md is not what it would write.

The worked examples below are differences found on the three test estates (docs/HOW_IT_WAS_CHECKED.md), in the
example runs of this repository and in the live tests' fixtures; a cause without one has none recorded. Object names
are the applications' own.
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src", "sqlverify", "data", "causes.json")
OUT = os.path.join(ROOT, "docs", "CAUSES.md")
UP_SRC = os.path.join(ROOT, "src", "sqlverify", "data", "upgrade_causes.json")
UP_OUT = os.path.join(ROOT, "docs", "UPGRADE_CAUSES.md")
# the worked examples of the upgrade causes: the live tests' fixture (tests/fixtures/pg_upgrade.sql), 16.16 to 18.7
UP_EXAMPLES = {
    "pg17-interval-ago-at-end-only":
        "`f_span(p_id)` returns `span::interval` of a row; for the row holding `'1 day ago 2 hours'` it returns "
        "`-1 days -02:00:00` on 16.16 and fails on 18.7 (ERROR ON ONE SIDE).",
    "pg18-zone-abbreviation-session-first":
        "`f_local(p_id)` sets `TimeZone` to `Asia/Kolkata` for its transaction (`set_config(..., true)`) and returns "
        "`zone_text::timestamptz`; for `'2024-06-01 12:00 IST'` it returns 15:30+05:30 on 16.16 (IST read as "
        "Israel's +02:00) and 12:00+05:30 on 18.7 (DIFFERENT).",
    "pg18-restrict-violation-sqlstate":
        "`f_try_remove(p_id)` deletes a parent row and returns `SQLSTATE` from its exception handler; for a row a "
        "child refers to under ON DELETE RESTRICT it returns `23503` on 16.16 and `23001` on 18.7 (compared by its "
        "effects, with the two options: DIFFERENT EFFECTS).",
}

ENGINES = {"oracle": "Oracle", "postgres": "PostgreSQL", "mssql": "SQL Server", "db2": "Db2"}
ORIGINS = {
    "engine": "a rule of the engines",
    "hand migration": "a choice made by hand in the migrated code",
    "converter": "a choice made by a conversion tool or its support code",
    "undefined result": "a result the engine leaves undefined on these rows",
    "false alarm": "not a difference between the engines (the comparison must not count it)",
}

EXAMPLES = {
    "oracle-concat-null-as-empty":
        "ADempiere, 8 views of document headers (`c_order_header_v` and others): the address column is "
        "`l.Postal || l.Postal_Add`; where `Postal_Add` is NULL, Oracle returns the postal code and PostgreSQL NULL.",
    "plsql-empty-string-is-null":
        "Openbravo, `c_currency_rate`: called with empty strings for its text arguments, it returns NULL on Oracle "
        "(which receives NULL) and `'1'` on PostgreSQL (which receives `''`). Of the 21 Openbravo functions that the "
        "repaired verifier first found to differ, 12 differ only on calls that pass an empty string.",
    "oracle-empty-string-null-function-result":
        "ADempiere, `rv_c_invoiceline`, `rv_inoutdetails`, `rv_orderdetail`: they call the application's function "
        "`productAttribute`, whose Oracle version returns NULL where the hand-written PostgreSQL version builds its "
        "text from `''` and returns `''`.",
    "oracle-number-division-digits":
        "ADempiere, `c_invoice_linetax_v` and three similar views: `(il.PriceList-il.PriceActual)/il.PriceList*100` "
        "is 5.01539815222173339199296084469863616366 on Oracle and 5.015398152221733392 on PostgreSQL. ADempiere's function "
        "`currencyrate` gives 40 significant digits on Oracle and 20 on PostgreSQL for the same rate. For a routine "
        "compared by its effects, the live tests' fixture (`tests/test_values_j_live.py`): the procedure "
        "`jv_ratio(p_id, p_pct)` stores `BASE / p_pct`; with a base of 100, `jv_ratio(1, 1.37135791357913579136)` "
        "(20 decimals, a long decimal next to 1) stores 72.9204236252284437414384068041767510848 on Oracle and "
        "72.92042362522844374144 on PostgreSQL.",
    "oracle-number-range-edges":
        "The live tests' fixture (`tests/test_values_j_live.py`): the procedure `jv_set_amt(p_id, p_v)` stores ten "
        "times its number in a column `NUMBER`, ported as `numeric`. Given the largest number `NUMBER` holds "
        "(9.9999999999999999999999999999999999999E125), the update fails on Oracle with ORA-01426 (numeric overflow) "
        "and stores the product on PostgreSQL; the function `jv_twice(p_v)` returns `p_v * 2`, which for that number "
        "is an infinity on Oracle (read back as 1E126) and 1.99999999999999999999999999999999999998E126 on "
        "PostgreSQL. Both entries are flagged `differs_only_at_number_edges` and name this cause. 1E126 and 1E-131 "
        "themselves are not passed: Oracle's `NUMBER` cannot hold them (`not_fit`).",
    "pg-unique-key-checked-row-by-row":
        "The live tests' fixture (`tests/test_values_j_live.py`): the table `jv_lines`, primary key `(ord_id, "
        "line_no)`, rows (7, 1), (7, 2), (7, 3) and (8, 1), with a row trigger after update. `UPDATE jv_lines SET "
        "line_no = line_no + 1 WHERE ord_id = 7 AND line_no IN (2, 3)` runs on Oracle (the trigger writes two rows) "
        "and fails on PostgreSQL: duplicate key value violates unique constraint \"jv_lines_pk\", Key (ord_id, "
        "line_no)=(7, 3) already exists. The entry `jv_lines:update` is `ERROR ON ONE SIDE` with this cause.",
    "oracle-julian-calendar-before-1582":
        "ADempiere, `paymenttermduedate(100, DATE '1582-10-04')`: Oracle 1582-11-13, PostgreSQL 1582-11-03; "
        "`nextbusinessday(DATE '0001-01-01')`: Oracle 0001-01-03, PostgreSQL 0001-01-01.",
    "hand-function-date-fraction-dropped":
        "ADempiere, `addweeks(TIMESTAMP '2015-02-25 05:13:56', 0.5)`: Oracle 2015-02-28 12:00:00, PostgreSQL "
        "2015-02-28 00:00:00.",
    "oracle-number-one-exact-type":
        "ADempiere: 29 views whose values agree return NUMBER on Oracle where PostgreSQL returns integer or bigint "
        "for a literal or a count; sqlverify gives this as a note on a `SAME ON n` verdict, not as a difference.",
    "view-reads-time-of-day":
        "ADempiere, `rv_c_bankaccount`: its column `DATETRX` is `getdate()` (SYSDATE on Oracle, now() on "
        "PostgreSQL) and changes between two reads on both sides; the other 20 columns agree, so the view is "
        "`UNDEFINED ON THIS DATA` with that column set aside.",
    "function-result-changes-between-calls":
        "ADempiere, `getdate()`: two calls in a row return two different times on PostgreSQL (microseconds); "
        "the verdict is `UNDEFINED ON THIS DATA`.",
    "oracle-result-depends-on-physical-order":
        "ADempiere, `rv_m_slowmovingwarehouseinventory`: Oracle's own result changed when the same rows were held in "
        "reversed physical order.",
    "hand-rewrite-rownum":
        "ADempiere, `rv_m_forecast`: the PostgreSQL version rewrote a price lookup cut by `ROWNUM <= 1` as an INNER "
        "JOIN to the period table; the 50 forecast lines of the demonstration data have no period, so Oracle returns "
        "50 rows and PostgreSQL none.",
    "hand-scripts-constant-vs-column":
        "ADempiere, `c_payselection_check_v`: the Oracle script selects `0 AS C_DocType_ID` in both branches of a "
        "UNION, the PostgreSQL script `p.C_DocType_ID` in the first; Oracle returns 0 where PostgreSQL returns NULL.",
    "hand-scripts-extra-filter":
        "ADempiere, `ad_field_vt`: the PostgreSQL script adds `AND c.IsActive = 'Y'`; Oracle returns 25,238 rows, "
        "PostgreSQL 25,232.",
    "hand-scripts-column-names":
        "ADempiere, `rv_orderline_storage`: 67 columns on both sides; at positions 61 and 62 Oracle names them "
        "`st_qtyonhandtotal` and `st_qtyorderedtotal`, PostgreSQL `qtyonhandtotal` and `qtyorderedtotal`. The verdict "
        "is `SHAPE`; the 27 rows agree on every value.",
    "oracle-byte-length-multibyte-text":
        "The live tests' fixture (`tests/test_values_j_live.py`): the procedure `jv_note(p_id, p_text)` writes its text "
        "into a column `VARCHAR2(10 BYTE)`, ported as `varchar(10)`. Called with `'éééééé'` (6 characters, 12 bytes), "
        "Oracle raises ORA-12899 (actual: 12, maximum: 10) and PostgreSQL updates the row; the entry `jv_log:insert`, "
        "whose statement inserts the same six characters into another such column, fails on Oracle only the same way. "
        "Both entries name this cause.",
    "port-numeric-scale-rounds-one-side":
        "The live tests' fixture (`tests/test_values_j_live.py`): the procedure `jv_apply(p_id, p_rate)` accepts a "
        "rate strictly between 0 and 0.5 and stores `BASE * rate`; its port keeps the rate in a variable "
        "`numeric(5,2)`. With a base of 100, `jv_apply(1, 0.194)` (3 decimals, one more than the declared scale 2) "
        "stores 19.4 on Oracle and 19 on PostgreSQL, and `jv_apply(1, 0.195)` 19.5 and 20; the entry is `DIFFERENT "
        "EFFECTS` with this cause.",
    "oracle-firstof-null-date-part":
        "ADempiere, `firstof(TIMESTAMP '0001-03-02 00:00:00', NULL)`: Oracle raises ORA-01899 (bad precision "
        "specifier), PostgreSQL returns NULL.",
    "xml-text-keeps-escaping":
        "AdventureWorks, `sales.vstorewithdemographics`: the column `BankName` is `'Primary Bank & Reserve'` on SQL "
        "Server and `'Primary Bank &amp; Reserve'` on PostgreSQL, in 100 of 701 rows (`docs/sample-report/`).",
    "xml-empty-element-null-vs-empty":
        "AdventureWorks, `humanresources.vjobcandidateeducation`: 16 rows differ; among the differing fields, an "
        "empty element is `''` on SQL Server and NULL on PostgreSQL (`docs/sample-report/`).",
    "xml-mixed-content-string-value":
        "AdventureWorks, `production.vproductmodelcatalogdescription`: the column `Pedal` is `'Top-of-the-line "
        "clipless pedals with adjustable tension.'` on SQL Server and `' clipless pedals with adjustable tension.'` "
        "on PostgreSQL: the words inside a child element are lost (`docs/sample-report/`).",
    "port-xpath-below-root":
        "AdventureWorks, `sales.vpersondemographics`: all 19,972 rows differ; the fields read with xpath() are NULL "
        "on PostgreSQL (`TotalPurchaseYTD` is 0 on SQL Server and NULL on PostgreSQL in the first row shown) "
        "(`docs/sample-report/`).",
    "port-xml-fragment-namespace":
        "AdventureWorks, `production.vproductmodelinstructions`: SQL Server returns 131 rows, the PostgreSQL port "
        "none; the verdict is `SHAPE` (`docs/sample-report/`).",
    "port-parallel-unnest":
        "AdventureWorks, `humanresources.vjobcandidateemployment`: one candidate's three employments have one end "
        "date missing; on PostgreSQL the end dates move to other employments, so 6 rows differ "
        "(`docs/sample-report/`).",
}


def engines(pairs: dict) -> str:
    out = []
    for k in pairs:
        if k == "any":
            out.append("any pair of engines")
            continue
        a, _, b = k.partition(">")
        out.append("%s to %s" % (ENGINES.get(a, a), ENGINES.get(b, b)))
    return ", ".join(out)


def render(data: dict) -> str:
    causes = data["causes"]
    lines = [
        "# Causes",
        "",
        "<!-- Generated by scripts/gen_causes_doc.py from src/sqlverify/data/causes.json; edit those, not this "
        "file. -->",
        "",
        "When an object differs, the report names a likely cause where a rule of the cause table matches the evidence "
        "and the two object texts. A named cause is a likely explanation, not a proof; many differences get no cause. "
        "The causes were found by executing SQL on the engines themselves. This page lists every cause in the table "
        "(%d), with the engines it concerns and, where one was recorded, a worked example from the test estates "
        "(ADempiere and Openbravo, Oracle to PostgreSQL; AdventureWorks, SQL Server to PostgreSQL) or from the live "
        "tests' fixtures." % len(causes),
        "",
        "For a routine compared by its effects, outputs or rows, and for a trigger's table and event, only the rules "
        "that read such an entry's evidence (the calls' arguments and labels, and the errors) are applied: "
        "`byte_char_length`, `scale_rounding`, `number_edges`, `decimal_digits` and `key_row_by_row`. The others read "
        "the evidence of views and of functions compared by their values. `byte_char_length` (functions too) needs a call in which the source refuses a text of "
        "multi-byte characters with ORA-12899 or ORA-06502 while the target takes it, its characters fitting a size "
        "the source counts in bytes (the size in ORA-12899's message, or one its texts or columns declare in bytes) "
        "and its bytes not; and a call that passes more one-byte characters than that size, none of which fails on "
        "the source only (one that does shows a size the target does not hold at all). `scale_rounding` (functions "
        "too) needs a call that differs and passes a number at one decimal more than a declared scale, and that "
        "scale declared at another precision, or not at all, on the other side (in the texts and the columns "
        "written). `number_edges` (functions too) needs a call or statement not in agreement that passes a number "
        "at the edges of the number types (one both sides' types hold: the largest number Oracle's `NUMBER` holds, "
        "1E125, 1E-130, 1E38 to 1E40, 1E-40) and shows Oracle's side passing its limit inside the routine: numeric "
        "overflow on the source only (ORA-01426, or PLS-00569 in PL/SQL), an infinity on the source (read back as "
        "1E126) against another number, or zero on the source against a number below 1E-130 on the target. `decimal_digits`, for such an entry, needs a call "
        "that passes a number of 20 or 30 decimals and gives two numbers that agree to 12 significant digits and "
        "differ beyond, the target's having fewer digits, and texts that divide (for views and functions compared by "
        "value it needs only the two numbers and the division). `key_row_by_row` needs a trigger's statement that "
        "shifts a numeric key column by one over two rows and fails on the target only with a duplicate key.",
        "",
        "A cause whose rule is `none` is in the table for the record but is not named by the report automatically: "
        "these are mostly places where two hand-written scripts simply say different things.",
        "",
        "Upgrades (PostgreSQL to PostgreSQL) have a list of their own, made the same way: "
        "[UPGRADE_CAUSES.md](UPGRADE_CAUSES.md), the documented changes of behaviour between PostgreSQL major versions "
        "that the report can name. In an upgrade run the causes below whose engines are \"any pair of engines\" "
        "apply as well.",
        "",
        "| id | engines | rule |",
        "|---|---|---|",
    ]
    for c in causes:
        lines.append("| [`%s`](#%s) | %s | `%s` |" % (c["id"], c["id"], engines(c["pairs"]), c["rule"] or "none"))
    lines.append("")
    groups: dict[str, list] = {}
    for c in causes:
        groups.setdefault(c["origin"], []).append(c)
    for origin, cs in groups.items():
        lines += ["## %s" % ORIGINS.get(origin, origin).capitalize(), ""]
        for c in cs:
            lines += ['<a id="%s"></a>' % c["id"], "", "### %s" % c["name"], "",
                      "- id: `%s`" % c["id"],
                      "- engines: %s" % engines(c["pairs"]),
                      "- named by the rule: `%s`" % (c["rule"] or "none (not named automatically)"),
                      "- what it rests on: %s" % ", ".join("`%s`" % f for f in c["features"]),
                      "", c["description"], ""]
            if c["id"] in EXAMPLES:
                lines += ["Example: " + EXAMPLES[c["id"]], ""]
    return "\n".join(lines).rstrip() + "\n"


def render_upgrade(data: dict) -> str:
    causes = data["causes"]
    lines = [
        "# Causes of differences between PostgreSQL major versions",
        "",
        "<!-- Generated by scripts/gen_causes_doc.py from src/sqlverify/data/upgrade_causes.json; edit those, not "
        "this file. -->",
        "",
        "In an upgrade run (a PostgreSQL source and a PostgreSQL target, README: Upgrades: PostgreSQL to PostgreSQL) "
        "the report names a likely cause where a documented change between the two major versions matches the "
        "entry's evidence: the two versions (a change made in version N is named only when the source is older than "
        "N and the target N or newer), the built-in or construct in the routine's or view's text (or in the error "
        "the server gave), and the shape of the difference, with the older side's error where there is one. The "
        "causes come from the whole release notes of PostgreSQL 17.0 and 18.0, every section: changes of behaviour "
        "of something that worked before (a result, an error, a SQLSTATE, a default, a column of a system view), and "
        "things new in the newer version (a built-in routine or signature, a cast, a format pattern, a jsonpath "
        "method, a syntax, a server variable), which show in an upgrade report as an error on the source only. Each "
        "was kept only when it was reproduced on PostgreSQL 16.16, 17.12 and 18.7; a change that could not be "
        "reproduced, or that the tool cannot recognise from an entry, is listed at the end and never named. A cause "
        "names the item of the release notes it rests on, as written there; the report prints it. This page lists "
        "the %d causes of the table (%d of PostgreSQL 17, %d of PostgreSQL 18) and the changes tried and not listed. "
        "The causes of [CAUSES.md](CAUSES.md) whose engines are \"any pair of engines\" apply as well." % (
            len(causes), sum(c["versions"]["changed_in"] == 17 for c in causes),
            sum(c["versions"]["changed_in"] == 18 for c in causes)),
        "",
        "Every rule below reads views, functions compared by their values, routines compared by their effects, "
        "outputs or rows, and trigger statements alike. A rule names its cause only when the evidence holds that "
        "change's own error, value or construct; each was tested offline on its own shape and on a near shape it "
        "must not name, and each cause's example names that cause alone at every pair of the three versions. When "
        "two causes match the same piece of evidence (the same failing call with the same error, the same pair of "
        "values), the evidence cannot tell them apart and neither is named. A routine whose text reads a system catalog or statistics view is left out before any call "
        "(README, Upgrades), so the causes that rest on such a view (a column renamed or added, a value changed) are "
        "named on views that read it.",
        "",
        "| id | changed in | rule |",
        "|---|---|---|",
    ]
    for c in causes:
        lines.append("| [`%s`](#%s) | PostgreSQL %d | `%s` |" % (c["id"], c["id"], c["versions"]["changed_in"],
                                                                 c["rule"]))
    lines.append("")
    for c in causes:
        v = c["versions"]
        lines += ['<a id="%s"></a>' % c["id"], "", "## %s" % c["name"], "",
                  "- id: `%s`" % c["id"],
                  "- changed in: PostgreSQL %d (named when the source is older and the target %d or newer)" % (
                      v["changed_in"], v["changed_in"]),
                  "- release note: [%s](%s), %s: \"%s\"" % (v["release_note"].rstrip("/").split("/")[-1],
                                                            v["release_note"], v["section"], v["item"]),
                  "- named by the rule: `%s`" % c["rule"],
                  "- what it rests on: %s" % ", ".join("`%s`" % f for f in c["features"]),
                  "- reproduced: %s" % c["reproduced"],
                  "", c["description"], ""]
        if c["id"] in UP_EXAMPLES:
            lines += ["Example: " + UP_EXAMPLES[c["id"]], ""]
    lines += ["## Tried and not listed", ""]
    for t in data.get("tried_not_listed", []):
        lines.append("- %s: %s." % (t["item"], t["why"]))
    lines += ["", "The other items of the two release notes change plans and performance, replication, "
              "administration, client programs, libpq, psql, the build or extensions: they change nothing a view "
              "read, a routine call or a trigger's statement returns or raises, and were not listed."]
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str]) -> int:
    with open(SRC, encoding="utf-8") as f:
        data = json.load(f)
    unknown = sorted(set(EXAMPLES) - {c["id"] for c in data["causes"]})
    if unknown:
        print("examples for causes not in the table: %s" % unknown, file=sys.stderr)
        return 2
    text = render(data)
    with open(UP_SRC, encoding="utf-8") as f:
        up = json.load(f)
    unknown = sorted(set(UP_EXAMPLES) - {c["id"] for c in up["causes"]})
    if unknown:
        print("examples for upgrade causes not in the table: %s" % unknown, file=sys.stderr)
        return 2
    up_text = render_upgrade(up)
    if "--check" in argv:
        bad = 0
        for path, t in ((OUT, text), (UP_OUT, up_text)):
            try:
                with open(path, encoding="utf-8") as f:
                    same = f.read() == t
            except FileNotFoundError:
                same = False
            bad += not same
            print("%s is %s" % (os.path.relpath(path, ROOT), "current" if same else
                                "out of date: run scripts/gen_causes_doc.py"))
        return 1 if bad else 0
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(text)
    with open(UP_OUT, "w", encoding="utf-8") as f:
        f.write(up_text)
    print("wrote %s (%d upgrade causes)" % (os.path.relpath(UP_OUT, ROOT), len(up["causes"])))
    print("wrote %s (%d causes, %d with an example)" % (os.path.relpath(OUT, ROOT), len(data["causes"]),
                                                       len([c for c in data["causes"] if c["id"] in EXAMPLES])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
