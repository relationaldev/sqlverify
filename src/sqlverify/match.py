"""Pairing objects of the two databases by name.

When both sides cover more than one schema, objects are paired by schema and name; otherwise by name alone. Names
are compared ignoring case. A name that occurs twice on one side (in two schemas) is ambiguous and left out.

With a mapping file (`naming.Mapping`): a source schema can be given the name of its target schema (pairing by
schema and name then looks for the source's objects in that schema), and pairs of names given in the file are paired
first, as written, before any rule. An object keeps its source name in the reports; `Pairing.how` says how each pair
was found.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

SAME_NAME = "same name"
MAPPED_SCHEMA = "same name, schema mapped"
MAPPING_FILE = "mapping file"


@dataclass
class Pairing:
    by_schema: bool
    pairs: dict = field(default_factory=dict)  # match key -> (source key, target key)
    source_only: list = field(default_factory=list)
    target_only: list = field(default_factory=list)
    ambiguous: list = field(default_factory=list)
    how: dict = field(default_factory=dict)  # match key of a pair -> how it was found
    index_s: dict = field(default_factory=dict)  # source key -> the match key it is reported under
    index_t: dict = field(default_factory=dict)  # target key -> the match key it is reported under


def match_key(key: tuple[str, str], by_schema: bool) -> str:
    return "%s.%s" % key if by_schema else key[1]


def pair(source_keys: list, target_keys: list, source_schemas: list, target_schemas: list,
         schema_map: dict | None = None, explicit: dict | None = None) -> Pairing:
    """schema_map: source schema (lower case) -> target schema (lower case). explicit: source key -> target key,
    both present (the caller resolves the mapping file's names to keys). Without either, the pairing of 0.1.0."""
    by_schema = len(source_schemas) > 1 and len(target_schemas) > 1
    p = Pairing(by_schema)
    schema_map = schema_map or {}
    explicit = {sk: tk for sk, tk in (explicit or {}).items() if sk in set(source_keys) and tk in set(target_keys)}
    taken_t = set(explicit.values())
    for sk, tk in sorted(explicit.items()):
        m = match_key(sk, by_schema)
        p.pairs[m], p.how[m] = (sk, tk), MAPPING_FILE
        p.index_s[sk], p.index_t[tk] = m, m
    s: dict[str, list] = defaultdict(list)
    t: dict[str, list] = defaultdict(list)
    for k in source_keys:
        if k in explicit:
            continue
        look = (schema_map.get(k[0], k[0]), k[1]) if by_schema else k
        s[match_key(look, by_schema)].append(k)
    for k in target_keys:
        if k not in taken_t:
            t[match_key(k, by_schema)].append(k)
    names = set(p.pairs)
    for m in sorted(set(s) | set(t)):
        a, b = s.get(m, []), t.get(m, [])
        if len(a) > 1 or len(b) > 1:
            p.ambiguous.append(m)
            for k in a:
                p.index_s[k] = m
            for k in b:
                p.index_t[k] = m
        elif a and b:
            name = match_key(a[0], by_schema)
            p.pairs[name] = (a[0], b[0])
            p.how[name] = SAME_NAME if name == m else MAPPED_SCHEMA
            p.index_s[a[0]], p.index_t[b[0]] = name, name
            names.add(name)
        elif a:
            name = match_key(a[0], by_schema)
            p.source_only.append(name)
            p.index_s[a[0]] = name
            names.add(name)
    for m in sorted(t):
        b = t[m]
        if len(b) == 1 and b[0] not in p.index_t:
            name = m if m not in names else m + " (target)"
            p.target_only.append(name)
            p.index_t[b[0]] = name
    return p
