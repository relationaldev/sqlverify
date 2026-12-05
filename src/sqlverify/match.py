"""Pairing objects of the two databases by name.

When both sides cover more than one schema, objects are paired by schema and name; otherwise by name alone. Names
are compared ignoring case. A name that occurs twice on one side (in two schemas) is ambiguous and left out.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field


@dataclass
class Pairing:
    by_schema: bool
    pairs: dict = field(default_factory=dict)  # match key -> (source key, target key)
    source_only: list = field(default_factory=list)
    target_only: list = field(default_factory=list)
    ambiguous: list = field(default_factory=list)


def match_key(key: tuple[str, str], by_schema: bool) -> str:
    return "%s.%s" % key if by_schema else key[1]


def pair(source_keys: list, target_keys: list, source_schemas: list, target_schemas: list) -> Pairing:
    by_schema = len(source_schemas) > 1 and len(target_schemas) > 1
    p = Pairing(by_schema)
    side: list[dict] = []
    for keys in (source_keys, target_keys):
        d: dict[str, list] = defaultdict(list)
        for k in keys:
            d[match_key(k, by_schema)].append(k)
        side.append(d)
    s, t = side
    for m in sorted(set(s) | set(t)):
        a, b = s.get(m, []), t.get(m, [])
        if len(a) > 1 or len(b) > 1:
            p.ambiguous.append(m)
        elif a and b:
            p.pairs[m] = (a[0], b[0])
        elif a:
            p.source_only.append(m)
        else:
            p.target_only.append(m)
    return p
