"""Names that differ between the two sides: the mapping file, the naming conventions of package functions, and the
nearest name of an object left without a counterpart.

The mapping file (TOML, `--mapping FILE`) has up to five tables; every key is a source name and every value the
target name it pairs with. Names are compared ignoring case; a name may carry its schema (`APP.CUSTOMERS`), and a
package function is written `PACKAGE.FUNCTION` (or `OWNER.PACKAGE.FUNCTION`):

    [schemas]            source schema (owner) = target schema
    [tables]             source table = target table (the check of the rows and --copy-rows use the pair)
    [views]              source view = target view
    [functions]          standalone source function = target function (every overload of the name)
    [package_functions]  PACKAGE.FUNCTION = target function (every overload of the name)

A pair from the file is used as written, before any rule. An entry that matches nothing (its source or its target is
not found, or a short name matches more than one object) is reported in the report's section Mapping file and on
standard error; it is never applied by a guess.

The conventions under which converters write a package function on the target (`--package-naming`):
    schema             a schema per package: package.function (Ora2Pg's default)
    dollar             package$function, in the target schema (the AWS conversion tools)
    underscore         package_function
    double-underscore  package__function
"""
from __future__ import annotations

import difflib
import hashlib
import os
import tomllib
from dataclasses import dataclass, field

SECTIONS = ("schemas", "tables", "views", "functions", "package_functions")
CONVENTIONS = {"schema": "a schema per package (package.function)", "dollar": "package$function",
               "underscore": "package_function", "double-underscore": "package__function"}
SEPARATORS = {"dollar": "$", "underscore": "_", "double-underscore": "__"}


class MappingError(ValueError):
    """The mapping file cannot be read (the run is not made: exit code 2)."""


@dataclass
class Entry:
    section: str
    source: str  # as written in the file
    target: str
    status: str = "not used"  # "applied", or why it matches nothing

    def as_dict(self) -> dict:
        return {"section": self.section, "source": self.source, "target": self.target, "status": self.status}


@dataclass
class Mapping:
    path: str
    entries: list[Entry] = field(default_factory=list)
    sha256: str = ""  # of the file's bytes (recorded in the sign-off summary)

    def section(self, name: str) -> list[Entry]:
        return [e for e in self.entries if e.section == name]

    @property
    def schemas(self) -> dict[str, str]:
        """source schema -> target schema, lower case."""
        return {split_name(e.source)[0]: split_name(e.target)[0] for e in self.section("schemas")}

    def unmatched(self) -> list[Entry]:
        return [e for e in self.entries if e.status != "applied"]


def split_name(s: str) -> list[str]:
    """'APP."Mixed".x' -> ['app', 'mixed', 'x'] (dots inside double quotes kept)."""
    parts, cur, inq = [], "", False
    for ch in s.strip():
        if ch == '"':
            inq = not inq
            continue
        if ch == "." and not inq:
            parts.append(cur.strip().lower())
            cur = ""
            continue
        cur += ch
    parts.append(cur.strip().lower())
    return parts


def load(path: str) -> Mapping:
    """Read and check a mapping file. Raises MappingError on a file that is not TOML, an unknown table, a value
    that is not a text, or a name with too many or empty parts."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
        doc = tomllib.loads(raw.decode("utf-8"))
    except OSError as e:
        raise MappingError("cannot read the mapping file %s: %s" % (path, e)) from e
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise MappingError("the mapping file %s is not valid TOML: %s" % (path, e)) from e
    m = Mapping(os.path.basename(path), sha256=hashlib.sha256(raw).hexdigest())
    unknown = sorted(set(doc) - set(SECTIONS))
    if unknown:
        raise MappingError("the mapping file names an unknown table %s; the tables are %s" % (
            ", ".join("[%s]" % u for u in unknown), ", ".join("[%s]" % s for s in SECTIONS)))
    most = {"schemas": 1, "tables": 2, "views": 2, "functions": 2, "package_functions": 3}
    most_target = {"schemas": 1, "tables": 2, "views": 2, "functions": 2, "package_functions": 2}
    for sec in SECTIONS:
        tab = doc.get(sec, {})
        if not isinstance(tab, dict):
            raise MappingError("[%s] in the mapping file must be a table of names" % sec)
        for k, v in tab.items():
            if not isinstance(v, str) or not v.strip():
                raise MappingError("[%s] %s: the target name must be a non-empty text" % (sec, k))
            sp, tp = split_name(k), split_name(v)
            if "" in sp or "" in tp or len(sp) > most[sec] or len(tp) > most_target[sec]:
                raise MappingError("[%s] %s = %s: a name has an empty part or too many parts" % (sec, k, v))
            if sec == "package_functions" and len(sp) < 2:
                raise MappingError("[package_functions] %s: write PACKAGE.FUNCTION" % k)
            m.entries.append(Entry(sec, k, v))
    return m


def resolve(entries: list[Entry], source_keys: list, target_keys: list) -> dict:
    """The explicit pairs of one table of the file (tables, views or functions) against the keys read: source key ->
    target key. Sets each entry's status."""
    out: dict = {}
    for e in entries:
        s = _find(split_name(e.source), source_keys)
        t = _find(split_name(e.target), target_keys)
        if isinstance(s, str) or isinstance(t, str):
            e.status = "; ".join(x for x in ((("source: " + s) if isinstance(s, str) else ""),
                                             (("target: " + t) if isinstance(t, str) else "")) if x)
            continue
        if s in out and out[s] != t:
            e.status = "source: given twice with different targets"
            continue
        out[s] = t
        e.status = "applied"
    return out


def _find(parts: list[str], keys: list) -> tuple | str:
    """The one key named by parts ([name] or [schema, name]), or why there is none."""
    if len(parts) == 2:
        k = (parts[0], parts[1])
        return k if k in set(keys) else "matches nothing (%s.%s is not among the objects read)" % k
    hits = [k for k in keys if k[1] == parts[0]]
    if not hits:
        return "matches nothing (%s is not among the objects read)" % parts[0]
    if len(hits) > 1:
        return "matches more than one object (%s): write schema.name" % ", ".join("%s.%s" % h for h in sorted(hits))
    return hits[0]


def convention_name(convention: str, package: str, routine: str) -> tuple[str | None, str]:
    """(schema or None for 'the target schema', name) of a package routine's counterpart under a convention."""
    p, r = package.lower(), routine.lower()
    if convention == "schema":
        return p, r
    return None, p + SEPARATORS[convention] + r


def _contained(a: str, b: str) -> float:
    """0.6 and more when the shorter name is the start or the end of the longer one at a word boundary
    ('t' and 't_renamed', 'net' and 'net_price_of'), else 0."""
    short, long_ = sorted((a, b), key=len)
    if not short or short == long_:
        return 0.0
    if (long_.startswith(short) and long_[len(short)] in "_$.#") or \
            (long_.endswith(short) and long_[-len(short) - 1] in "_$.#"):
        return 0.6 + 0.4 * len(short) / len(long_)
    return 0.0


def nearest(name: str, candidates: list[str], forms: list[str] | None = None) -> str:
    """The candidate most like the name (or like any of its other forms), when one is close enough (difflib ratio at
    least 0.6, or one name the start or end of the other at a word boundary), else ''. Candidates are compared
    ignoring case, with and without their schema."""
    if not candidates:
        return ""
    forms = [f.lower() for f in ([name] + list(forms or []))]
    forms += [f.rsplit(".", 1)[-1] for f in forms if "." in f]
    best, score = "", 0.0
    for c in candidates:
        cl = c.lower()
        short = cl.rsplit(".", 1)[-1]
        for f in forms:
            for x in (cl, short):
                k = _contained(f, x)
                if k > score:
                    best, score = c, k
                sm = difflib.SequenceMatcher(None, f, x)
                if sm.real_quick_ratio() <= score or sm.quick_ratio() <= score:
                    continue
                r = sm.ratio()
                if r > score:
                    best, score = c, r
    return best if score >= 0.6 else ""
