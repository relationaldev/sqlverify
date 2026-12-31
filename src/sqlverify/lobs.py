"""Oracle: a routine that may write into a LOB of a table's row.

A LOB read into PL/SQL is a locator: DBMS_LOB.WRITEAPPEND and its like write through it into the table, and no INSERT,
UPDATE or DELETE says so. `Lobs.told` leaves a routine out when its reach holds all three: a statement that reads a LOB (or
what may hold one) of a table, a lock (any DML or FOR UPDATE, on whatever table; a trigger has one), and a call that may
write into a LOB. Such a call is one that takes a LOB, or what may hold one, as OUT or IN OUT, by ALL_ARGUMENTS and
ALL_METHOD_PARAMS of the source (`Supplied.lob_out`), or one of `WRITERS`. Default deny: a column of a type that is not known
to be plain counts as a LOB, a table that the catalog does not list as one that holds a LOB."""
from __future__ import annotations

import re
from typing import Any

from .sources import clean

PLAIN = ("VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR", "VARCHAR", "NUMBER", "FLOAT", "BINARY_FLOAT", "BINARY_DOUBLE", "BINARY_INTEGER",
         "PL/SQL BOOLEAN", "BOOLEAN", "DATE", "RAW", "LONG", "LONG RAW", "ROWID", "UROWID", "VECTOR", "BFILE", "MLSLABEL")
_PLAIN = re.compile(r"(?i)(?:sys\.)?(?:n?varchar2?|n?char|raw|number|float|binary_(?:float|double|integer)|date|time(?:stamp)?|interval|"
                    r"u?rowid|long|boolean|vector|(?:pls_|small|simple_)?int(?:eger)?|natural|positive|decimal|numeric|string|exception|"
                    r"pragma)n?\b")
# what writes into a LOB whether or not the catalog could be asked
WRITERS = frozenset("write writeappend append copy erase trim converttoclob converttoblob open close to_clob to_nclob to_blob to_json "
                    "get_clob get_nclob get_blob get_json".split())
# these give the variable another LOB, a temporary one, or take that away: a table's LOB stays as it is (asked of Oracle 23.26)
_TEMPORARY = frozenset(("createtemporary", "freetemporary"))
_LOCK = re.compile(r"(?<![\w$#.])(?:insert|update|delete|merge)(?![\w$#])")
_NAME = r"[\w$#]+"
_LIST = re.compile(r"\b(?:into\s+[\w$#.@]+(?:\s+%s)?|insert)\s*\([\w$#\s,.]*\)(?=\s*(?:values|select|with|\())" % _NAME)
_ROW = re.compile(r"(?<!count)(?<!count )(?:\(|,|\.|\b(?:select|distinct|unique|all))\s*\*|\btable\s+(?!of\b)[\w$#]")
WHY = ("reads a LOB of a table (%s), locks rows, and calls what may write into a LOB (%s): what that changes in the table is not "
       "followed")


def code(text: str) -> str:
    return clean(text or "", "oracle").replace('"', "").lower()


def _without_targets(st: str) -> str:
    """A statement without the names it only writes: the targets of a SET, an INSERT's column list."""
    st = _LIST.sub(" ", st)
    out, depth, sets, i = [], 0, False, 0
    for m in re.finditer(r"%s|\S" % _NAME, st):
        v = m.group(0)
        if m.start() < i:
            continue
        depth += (v == "(") - (v == ")")
        if depth == 0 and v in ("set", ","):
            sets = sets or v == "set"
            t = re.compile(r"\s*(?:%s\s*\.\s*)*%s\s*=(?![=>])|\s*\([^()]*\)\s*=(?![=>])" % (_NAME, _NAME)).match(st, m.end()) if sets else None
            i = t.end() if t else i
        elif depth == 0 and v in ("where", ";"):
            sets = False
        out.append(v)
    return re.sub(r" ?([.$#]) ?", r"\1", " ".join(out))


class Lobs:
    """The LOBs of one Oracle catalog."""

    def __init__(self, cat: Any, models: dict | None = None):
        self.columns: dict[str, set | None] = {}  # table or view, lower case -> its columns that may hold a LOB; None: any
        self.rows = False  # a column holds a collection or an object: a method of a collection may write into it
        self.models = models or {}
        for (_, n), t in cat.tables.items():
            cols = {c.name.lower() for c in t.columns if not _PLAIN.match(c.type or "")}
            if cols:
                self.rows = self.rows or any(not re.match(r"(?i)n?clob|blob|bfile|(?:public\.|sys\.)?xmltype|json", c.type or "")
                                             for c in t.columns if c.name.lower() in cols)
                cols |= {c.name.lower() for c in t.columns if c.computed}
                self.columns[n] = cols | (self.columns.get(n) or set())
        unread = getattr(cat, "unread", None)
        # tables with a virtual column that calls code: it may write into the LOB it is handed
        self.calling = {k[1].lower() for k in (getattr(unread, "refs", None) or {}) if k[2] == "TABLE"}
        known = {k[1] for k in (*cat.tables, *cat.views)}
        owned = getattr(unread, "maintained", set())
        for refs in (getattr(unread, "refs", None) or {}).values():  # an object table, a table of a schema that is not read
            for own, n, typ, _ in refs:
                if typ in ("TABLE", "VIEW", "MATERIALIZED VIEW") and n.lower() not in known and own not in owned:
                    self.columns[n.lower()], self.rows = None, True
        self.leads = {a: to[1].lower() for a, to in (cat.synonyms or {}).items()}
        self.leads.update({k[1].lower(): to[1].lower() for k, to in (getattr(unread, "synonyms", None) or {}).items()})
        views = {n: code(getattr(v, "text", "")) for (_, n), v in cat.views.items() if getattr(v, "kind", "view") == "view"}
        more = True
        while more:
            found = [n for n, t in views.items() if self.columns.get(n, "") is not None and self.read(t)]
            self.columns.update(dict.fromkeys(found))
            more = bool(found)
        sup = getattr(cat, "supplied", None)
        names = (WRITERS | set(getattr(sup, "lob_out", ()))) - _TEMPORARY
        self.writer = re.compile(r"\.\s*(?:(?!get_)(?:%s)\s*\(\s*[^)\s]|get_%s\s*\([^;]*,%s)%s" % (
            "|".join(sorted(names)), _NAME, r"|(?:extend|delete)\b" if self.rows else "",
            "".join(r"|\b%s\s*\.\s*%s\s*\(" % (re.escape(p), _NAME) for p in sorted(getattr(sup, "lob_unseen", ())))))

    def _names(self, words: set) -> set:
        for _ in range(4):  # a synonym may lead to another
            words = words | {self.leads[w] for w in words if w in self.leads}
        return words

    def read(self, text: str, table: str = "") -> str:
        """The first LOB of a table that a cleaned text reads, or ''. table: that of its trigger, whose row :NEW and :OLD are."""
        for st in text.split(";") if self.columns else []:
            named = self._names(set(re.findall(_NAME, st)))
            for n in sorted(named & set(self.columns) | ({table} & set(self.columns))):
                bare, cols = _without_targets(st), self.columns[n]
                if cols is None or _ROW.search(bare) and n in named:
                    return n
                hit = cols & set(re.findall(_NAME, bare))
                if hit:
                    return "%s.%s" % (n, sorted(hit)[0])
        return ""

    def _kept(self, texts: list[str]) -> str:
        """A variable of a package that may hold a LOB (from an earlier call) and that these texts name, or ''."""
        words = set(re.findall(_NAME, " ".join(texts)))
        for (_, p), m in self.models.items():
            whole = code("%s\n%s" % (m.pkg.spec, m.pkg.body)) if p in words and set(m.variables) & words else ""
            for v in sorted(set(m.variables) & words) if whole else []:
                types = re.findall(r"(?<![\w$#.])%s\s+(?:constant\s+)?(%s(?:\s*\.\s*%s)*(?:\s*%%\s*type)?)" % (re.escape(v), _NAME, _NAME), whole)
                if any(self._may_hold(t) for t in types):
                    return "%s.%s" % (p, v)
        return ""

    def _may_hold(self, typ: str) -> bool:
        of = re.split(r"[.%\s]+", typ)
        if len(of) < 3 or of[-1] != "type" or "%" not in typ:
            return not _PLAIN.match(typ)
        cols = [self.columns[n] for n in self._names({of[-3]}) if n in self.columns]
        return any(c is None or of[-2] in c for c in cols)

    def told(self, texts: list[tuple[str, str]]) -> list[str]:
        """The reason of a routine that reaches these texts [(label, text)] to be left out, or nothing."""
        cleaned = [(lab, code(t)) for lab, t in texts if t]
        write = next((re.sub(r"\s+|\(.*", "", m.group(0)).strip(".") for _, t in cleaned for m in [self.writer.search(t)] if m), "") or \
            next((n for _, t in cleaned for n in sorted(self._names(set(re.findall(_NAME, t))) & self.calling)), "")
        if not write or not any(lab.startswith("trigger ") or _LOCK.search(t) for lab, t in cleaned):
            return []
        lob = next((x for lab, t in cleaned for x in [self.read(t, lab.split(" on ")[-1].split(".")[-1].lower() if
                                                                lab.startswith("trigger ") else "")] if x), "") or \
            self._kept([lab.lower() + " " + t for lab, t in cleaned])
        return [WHY % (lob.upper(), write.upper())] if lob else []


__all__ = ["Lobs", "PLAIN", "WRITERS"]
