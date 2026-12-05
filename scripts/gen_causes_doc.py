#!/usr/bin/env python3
"""Write docs/CAUSES.md from src/sqlverify/data/causes.json, the cause table the reports name causes from.

Usage, from the folder that holds pyproject.toml:  python3 scripts/gen_causes_doc.py
With --check it writes nothing and exits 1 when docs/CAUSES.md is not what it would write.

The worked examples below are differences found on the three test estates (docs/HOW_IT_WAS_CHECKED.md) and in the
example runs of this repository; a cause without one has none recorded. Object names are the applications' own.
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src", "sqlverify", "data", "causes.json")
OUT = os.path.join(ROOT, "docs", "CAUSES.md")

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
        "`currencyrate` gives 40 significant digits on Oracle and 20 on PostgreSQL for the same rate.",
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
        "(ADempiere and Openbravo, Oracle to PostgreSQL; AdventureWorks, SQL Server to PostgreSQL)." % len(causes),
        "",
        "A cause whose rule is `none` is in the table for the record but is not named by the report automatically: "
        "these are mostly places where two hand-written scripts simply say different things.",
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


def main(argv: list[str]) -> int:
    with open(SRC, encoding="utf-8") as f:
        data = json.load(f)
    unknown = sorted(set(EXAMPLES) - {c["id"] for c in data["causes"]})
    if unknown:
        print("examples for causes not in the table: %s" % unknown, file=sys.stderr)
        return 2
    text = render(data)
    if "--check" in argv:
        with open(OUT, encoding="utf-8") as f:
            same = f.read() == text
        print("docs/CAUSES.md is %s" % ("current" if same else "out of date: run scripts/gen_causes_doc.py"))
        return 0 if same else 1
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(text)
    print("wrote %s (%d causes, %d with an example)" % (os.path.relpath(OUT, ROOT), len(data["causes"]),
                                                       len([c for c in data["causes"] if c["id"] in EXAMPLES])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
