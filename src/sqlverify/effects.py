"""Procedures, functions that change data, functions that only PL/SQL can call, and functions that return rows:
compared by what they do (phase 3).

Three ways of comparing, one record per routine pair:
  effects  a procedure, or a function that changes data: every call runs on each side inside a transaction that is
           rolled back (`capture`), and what is compared is everything the call did: its OUT and IN OUT values, its
           result, the rows of any cursor it hands back, the error it raised, and the rows it inserted, updated and
           deleted in every table its text (and what it reaches, triggers and foreign keys with an action
           included) can write. Only with the door (`--compare-effects`, both sides stated to be copies).
  outputs  a function that changes no data but that SQL cannot call (an OUT or IN OUT parameter, a cursor, a BOOLEAN
           on an Oracle server whose SQL has none): called from a PL/SQL block on Oracle (`engines.oracle.
           plsql_block`), compared by its values. --compare-effects is not needed: no change of data is found
           in its texts by the rules of phase 1.
  rows     a function that returns rows (an Oracle pipelined or table function, a PostgreSQL set-returning
           function): compared by its rows, like a view with arguments. --compare-effects is not needed.

Which routines (`select`), each either compared or left out with one reason:
  - pairing: standalone routines by name (and the [functions] table of the mapping file), routines of Oracle
    packages by `packages.select` (its naming conventions and [package_functions]); a procedure on one side may be a
    function on the other (a procedure with OUT parameters ported as a function with OUT parameters, or as a function
    whose result is the one OUT parameter): paired, said in the record (`pairing_note`); parameters are mapped by
    name (without prefixes such as p_), else by position;
  - never called, whatever the options (`writes.forbidden` over every text reached: the routine's own text, every unit
    it names, to any depth, the triggers of every table it can write and the units they name, and on Oracle the code
    outside the application by `builtins` with `writes.EFFECTS_ALLOWED`): a routine that can end or leave the
    transaction (COMMIT, ROLLBACK, an autonomous transaction, DDL), runs dynamic SQL, or acts outside the database;
  - a routine that writes a name the catalog cannot place as a table of the schemas read (a view without an INSTEAD OF
    trigger, a table of another schema, a database link) is left out: the tool cannot tell which rows it changes;
  - a routine that writes a table of more than `--effects-max-rows` rows is left out (its rows are not read);
  - a routine that reads or writes a table whose rows are not the same on both sides is left out (as in phase 1);
  - without the door: procedures and functions that change data are not called (and standalone procedures are not
    listed, as before this phase);
  - upgrade mode (PostgreSQL on both sides): a function that changes data and returns rows (SETOF, TABLE) is compared
    by its effects and its rows (elsewhere such a table function is left out); a function that changes data and was
    left out by phase 1 for the shape of what it returns gets the reason that governs instead when another applies
    (dynamic SQL, the default deny: `functions.change_reason`), and without the door the reason names the two
    options. A routine's own name reaches every overload of that name, whose texts are read too (`Reacher`). Without
    the door nothing that may change data is called on either side: on top of this phase's reading, phase 1's reading
    of the name (every overload, every unit named, to any depth, the default deny on the source:
    `functions.closures`) must give no reason (`functions.no_door_reason`); and the target runs read only, as the
    source does (`runner`).

Arguments come from `functions.build_tuples` (the data, the literals of the texts, fixed values by type), over the IN
and IN OUT parameters, and a parameter that no column name matches takes the values of the columns the routine's own
texts compare it with (`functions.compared_columns`); a routine compared by its effects gets at most MAX_EFFECT_CALLS
calls from the data and the tool's fixed values, shared in turns among their sources, and each derived source's own
calls on top, at most functions.MAX_PER_SOURCE each, and the unusual values (`unusual`, at most unusual.MAX_UNUSUAL)
(`choose_tuples`; MAX_ROUTINE_CALLS_ALL in all); the others every
tuple a function would get. The calls are made in turns over those sources (`functions.in_turns`); after TIMEOUTS_TO_STOP of a routine's runs
ran out of time no further run of it is made (`timeouts`): its calls left get the outcome `timeouts.NOT_MADE`.

Each call is made twice on each side, the second pass PASS_GAP_S seconds after the first ended, each run in its own
rolled-back transaction. A value that changes between the two runs of one side is BY NATURE (a sequence does not roll
back, a clock moves): the column (or OUT value, or returned column) is set aside on both sides, for every call, and
named. So are the columns that a text feeds from a clock, a random value or a sequence (`writes.fed_by_nature`), the
columns whose default does (`writes.default_by_nature`) and identity columns, even when two close runs show the same
value. A call whose two runs on one side differ otherwise (an error once, another number of changed rows) is not
repeatable: it is not counted, except an error on the same one side in both runs.

Verdicts: NO DIFFERENCE IN n CALLS (no difference was found in the n calls made; the routine is not shown to be the
same) for all; DIFFERENT EFFECTS for a routine compared by its effects, DIFFERENT for the others; NO ERROR ON ONE SIDE
IN n CALLS for a routine compared by its effects whose calls showed only whether they raised an error; ERROR ON ONE
SIDE, UNDEFINED ON THIS DATA, CANNOT TELL for all. The record's `compared_by` says how it was compared. Tolerance
rules apply to every value pair compared (an OUT value, a returned row, a changed row), as to views and functions.
"""
from __future__ import annotations

import collections
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import clock, fingerprint, functions, lengths, timeouts, tolerance, unusual, writes
from .builtins import resolver_for
from .pg_builtins import views_that_run
from .capture import Captured, Capturer, TableSpec
from .compare import compare_results, enum_labels_differ, normalize, not_comparable_text, row_key
from .views import changing_columns
from .engines.base import MAX_CALL_ROWS, Catalog, Engine, Function, Param, TransactionEscaped, log, more_rows_text
from .lobs import Lobs
from .match import pair
from .naming import _find, split_name
from .packages import model
from .sources import Units, _search_path, catalogs_named, direct_reasons, sets_path, stem_names, strip_comments, words
from .verdicts import (CANNOT, DIFFERENT, DIFFERENT_EFFECTS, DIFFERS, ERROR1, NO_DIFFERENCE, NO_ERROR_ONE_SIDE,
                       UNDEFINED, text)

MAX_EFFECT_CALLS = 40  # calls of a routine compared by its effects, from the data and the tool's fixed values
MAX_ROUTINE_CALLS = MAX_EFFECT_CALLS + functions.MAX_DERIVED  # 100: with the derived sources' own calls on top
MAX_ROUTINE_CALLS_ALL = MAX_ROUTINE_CALLS + unusual.MAX_UNUSUAL  # 112: and the unusual values' own (`unusual`)
PASS_GAP_S = 1.1  # seconds between the two passes (a clock of whole seconds moves)
MAX_SHOWN = 5  # differences shown per call
EFFECTS, OUTPUTS, ROWS = "effects", "outputs", "rows"
DOOR = "--compare-effects, --source-is-a-copy and --target-is-a-copy"
CHANGE_WORDS = ("INSERT", "UPDATE", "DELETE", "MERGE", "a sequence")
REASON_NOT_SUPPORTED = "comparing by effects is implemented for Oracle and PostgreSQL only"
TOO_MANY_ROWS = "too_many_rows"  # the outcome of a call not compared: both sides returned more than MAX_CALL_ROWS rows
TOO_MANY_FIELD = "calls_too_many_rows"  # the record's field: such calls, and why


@dataclass
class Side:
    """One side of a routine pair: its routine, every parameter in order (with its mode), the texts it reaches,
    the tables it can write and the columns fed by nature by its texts."""
    fn: Function
    params: list
    returns: str = ""  # the type of a function's result ('' for a procedure)
    texts: list = field(default_factory=list)  # [(label, text)]
    tables: list = field(default_factory=list)  # [TableSpec]
    nature: dict = field(default_factory=dict)  # table key or "" (OUT parameters) -> set of columns
    rows: bool = False  # returns rows (a table function, a set-returning function)
    engine: str = ""  # the side's engine (for the reading of a port's shape, `port_shapes`)


@dataclass
class RPair:
    name: str
    kind: str  # procedure or function
    mode: str  # EFFECTS, OUTPUTS or ROWS
    src: Side
    tgt: Side
    inputs: list = field(default_factory=list)  # [(source param index, target param index or None)] of inputs
    outputs: list = field(default_factory=list)  # [(label, source output name, target output name)]
    package: str = ""
    paired_by: str = ""
    pairing_note: str = ""
    notes: list = field(default_factory=list)
    state: list = field(default_factory=list)
    fp: Any = None  # functions.FnPair over the inputs (arguments: functions.build_tuples)
    volatile: bool = False
    clock_note: str = ""  # why it is variable by nature (the routine-by-routine reading of the clock, `runner`)
    stopper: Any = None  # its calls that ran out of time (`timeouts.Stopper`), made by compare_routine
    state_written: dict = field(default_factory=dict)  # {"source": [...], "target": [...]}: package variables it sets
    state_read: dict = field(default_factory=dict)  # the package variables it reads that only another routine sets


@dataclass
class Plan:
    pairs: list = field(default_factory=list)  # [RPair]
    left_out: list = field(default_factory=list)  # [{"kind", "name", "reason", ...}]
    replaced: set = field(default_factory=set)  # names whose phase-1 reason of being left out no longer holds
    proc_source_only: list = field(default_factory=list)  # standalone procedures without a counterpart (the door open)
    proc_target_only: list = field(default_factory=list)  # target procedures without a counterpart (the door open)


# ---------------------------------------------------------------- reading the texts

_CHANGES_CHILD = ("CASCADE", "SET NULL", "SET DEFAULT")  # what a foreign key does to the rows that refer to a row


class Reacher:
    """The texts one side's routine reaches, the tables they can write, what in them is never called, and the
    columns they feed by nature."""

    def __init__(self, eng: Engine, cat: Catalog, reach: Any = None, overloads: bool = False):
        self.eng, self.cat, self.reach = eng, cat, reach
        # upgrade mode: a routine's own name reaches every routine of that name (its overloads), whose texts are read
        # too (`texts`); elsewhere the own name is its own text only, as before
        self.overloads = overloads
        self.session_by_nature = False  # the session's login counts as a value by nature (the triggers: `triggers`)
        self.resolver: Any = resolver_for(cat, allow=writes.EFFECTS_ALLOWED) if eng.engine == "oracle" else None
        if eng.engine == "postgres":  # a PostgreSQL source (upgrade mode) by the lists, any other by the target's rule
            from .pg_builtins import Resolver as PgResolver
            self.resolver = PgResolver(cat, target=not getattr(eng, "read_only", False) or
                                       getattr(eng, "read_only_target", False))
        self.lobs = Lobs(cat, getattr(reach, "models", None) or {k: model(p) for k, p in cat.packages.items()}) if \
            eng.engine == "oracle" else None
        # the units of this side and which a text calls (`sources.Units`: a name in call position)
        self.units = Units(cat, eng.engine)
        self._own = ""  # the key of the routine whose texts are read (`texts`)
        self._kept: dict[tuple, Any] = {}  # what one text says, read once: many routines reach the same texts
        # PostgreSQL: the views whose reading moves a sequence or acts outside (Oracle: the resolver knows them)
        self.bad_views = views_that_run(cat) if eng.engine == "postgres" else {}
        self.triggers: dict[tuple, list] = collections.defaultdict(list)
        for t in cat.triggers:
            if t.enabled:
                self.triggers[t.table].append(t)
        # PostgreSQL: the triggers of a table's partitions and of those that inherit from it, which a write to it fires too
        self.below: dict[tuple, list] = collections.defaultdict(list)
        for key, above in cat.above.items():
            for k in above:
                self.below[k] += [t for t in self.triggers.get(key, []) if t.timing != "INSTEAD OF" and not (
                    t.parent and t.name in {x.name for x in self.triggers.get(k, [])})]

    def texts(self, own: str, start: tuple | None = None, name: str = "", schema: str = "") -> list[tuple[str, str]]:
        """Own text, then (for a package routine) the package texts it reaches, then every unit called, to any
        depth (a standalone routine's own unit once, as its own text)."""
        out: list[tuple[str, str]] = [("its own text", own)]
        self._own = self.units.key_of(name, schema) if name else ""
        if name and start is None:
            # the own unit once, as its own text; in upgrade mode a PostgreSQL unit holds every routine of the name
            # in its schema (`sources.Units`): when that is more than the own text, the overloads it calls are read
            k = self._own
            unit = self.units.texts.get(k, "") if self.overloads else ""
            out.append(("unit " + k.upper(), unit if unit.strip("; \r\n\t") != (own or "").strip("; \r\n\t") else ""))
        if start is not None and self.reach is not None:
            order, _ = self.reach.reach(start)
            for n in order[1:]:
                if n[0] in ("r", "init"):
                    out.append((self.reach.label(n), self.reach.node_text(n)))
        return self._closure(out)

    def _closure(self, out: list[tuple[str, str]]) -> list[tuple[str, str]]:
        seen = {lab for lab, _ in out}
        i = 0
        while i < len(out):
            lab0 = out[i][0]
            k = self._own if lab0 == "its own text" else lab0[5:].lower() if lab0.startswith("unit ") else ""
            if ("calls", k, out[i][1]) not in self._kept:
                self._kept["calls", k, out[i][1]] = sorted(self.units.calls(out[i][1], k))
            for w in self._kept["calls", k, out[i][1]]:
                lab = "unit " + w.upper()
                if lab not in seen:
                    seen.add(lab)
                    out.append((lab, self.units.texts[w]))
            i += 1
        return out

    def _says(self, t: str) -> tuple[list, bool, list, list, list, list]:
        """What a text says by itself, whoever reaches it: the reasons it is never called, whether it changes data, the
        views it names whose reading runs code that must not run, the catalogs it reads, the names it writes, and the
        statements that write a table whose name is not found."""
        if ("says", t) not in self._kept:
            eng = self.eng.engine
            self._kept["says", t] = (
                list(writes.forbidden(t, eng)) + (self.resolver.reasons(t) if self.resolver is not None else []),
                any(x in CHANGE_WORDS for x in direct_reasons(t, eng)),
                sorted(set(self.bad_views) & words(t, eng)) if self.bad_views else [],
                list(catalogs_named(t, eng)), list(writes.written(t, eng)), writes.unplaced_writes(t, eng))
        return self._kept["says", t]

    def resolve(self, name: str, own_schema: str) -> tuple[str, Any]:
        """('table', key), ('view', key) or ('?', why) for a name a text writes."""
        if "@" in name:
            return "?", "writes %s over a database link" % name.upper()
        parts = [p for p in name.split(".") if p]
        tables, views = self.cat.tables, self.cat.views
        if len(parts) >= 2:
            k = (parts[-2], parts[-1])
            if k in tables:
                return "table", k
            if k in views:
                return "view", k
            return "?", "writes %s, which is not a table of the schemas read" % name.upper()
        n = parts[0] if parts else name
        for coll, what in ((tables, "table"), (views, "view")):
            own = (own_schema.lower(), n)
            if own in coll:
                return what, own
            hits = [k for k in coll if k[1] == n]
            if len(hits) == 1:
                return what, hits[0]
        syn = (self.cat.synonyms or {}).get(n)
        if syn and not syn[0].startswith("@") and (syn[0].lower(), syn[1].lower()) in tables:
            return "table", (syn[0].lower(), syn[1].lower())
        return "?", "writes %s, which is not a table of the schemas read (a synonym, a table of another schema, " \
                    "or not a table)" % n.upper()

    def read(self, own: str, own_schema: str, start: tuple | None = None, out_params: list | None = None,
             name: str = "", fires: dict | None = None) -> dict:
        """{"texts", "tables" (keys), "forbidden" [reasons], "unknown" [reasons], "changes" bool, "nature"}. fires:
        {table key: [Trigger]}, the triggers that the writes of the own text fire on those tables (a statement of
        one event: `triggers`); every other write fires every enabled trigger of its table."""
        texts = self.texts(own, start, name, own_schema)
        tables: list[tuple] = []
        forbidden, unknown, catalogs = [], [], []
        via: list[str] = []  # writes through automatically updatable views, resolved to their tables (PostgreSQL)
        nature: dict = collections.defaultdict(set)
        changes = False
        done_trig: set = set()
        seen_events: set = set()  # (table, whether a DELETE, whether an UPDATE reaches it)
        i = 0
        while i < len(texts):
            label, t = texts[i]
            i += 1
            trig_table = ""
            if label.startswith("trigger "):
                trig_table = label.split(" on ")[-1]
            says, changing, bad, cats, written, unplaced = self._says(t)
            changes = changes or changing or bool(unplaced)
            unknown += ["%s (%s)" % (r, label) for r in unplaced]
            own_text = label == "its own text"
            of_own = own_text or start is None and self._own != "" and label == "unit " + self._own.upper()
            key = ("of", label, trig_table, self.session_by_nature, t)
            got = None if of_own else self._kept.get(key)
            if got is None:
                # the own unit's text is empty when it is the own text: what is not seen of it is said there
                got = (self._unread(label, t, name, start) if self.resolver is not None and
                       (own_text or t or not of_own) else [],
                       writes.fed_by_nature(t, trig_table, out_params if own_text else None, self.session_by_nature,
                                            self.eng.engine))
                if not of_own:  # another routine reaches this unit as a unit it calls
                    self._kept[key] = got
            unread, fed = got
            forbidden += ["%s (%s)" % (r, label) for r in says + unread]
            for w in bad:
                changes = True
                if not re.search(r"must not run: (?:(?:calls|through) [^:;]+: )*a sequence$", self.bad_views[w]):
                    forbidden.append("%s (%s)" % (self.bad_views[w], label))
            catalogs += ["%s (%s)" % (x, label) for x in cats]
            new_tables: list[tuple] = []
            for nm in written:
                what, k = self.resolve(nm, own_schema)
                if what == "table":
                    new_tables.append(k)
                    for col in fed.get(nm, set()):
                        nature[k].add(col)
                elif what == "view":
                    trig = [x for x in self.triggers.get(k, []) if x.timing == "INSTEAD OF"]
                    v, over = k, set()  # a default or a rule of the view, and of each one under it
                    while self.eng.engine == "postgres" and v and v not in over:
                        over.add(v)
                        forbidden += ["%s (%s)" % (x, label) for x in self.resolver.on_write(v)]
                        v = (getattr(self.cat, "updatable_views", None) or {}).get(v)
                    # an event that the trigger does not fire on: the server writes the table under the view
                    evs = {ev for n, ev in writes.written_events(t, self.eng.engine) if self.resolve(n, own_schema)[1] == k}
                    if trig and (evs or {"INSERT", "UPDATE", "DELETE"}) - {ev for x in trig for ev in _events(x)}:
                        unknown.append("writes through the view %s.%s by an event on which its INSTEAD OF trigger does not fire: "
                                       "the tables it changes are not read (%s)" % (k[0].upper(), k[1].upper(), label))
                    base = self.base_of_view(k) if not trig else None
                    if base is not None:  # PostgreSQL: an automatically updatable view, resolved to its table
                        new_tables.append(base)
                        via.append("writes through the view %s.%s, an automatically updatable view of the table "
                                   "%s.%s: compared by its effects on that table (%s)" % (k + base + (label,)))
                    elif not trig:
                        unknown.append("writes through the view %s.%s, which has no INSTEAD OF trigger: the tables "
                                       "it changes are not read (%s)" % (k[0].upper(), k[1].upper(), label))
                    for x in trig:
                        lab = "trigger %s.%s on %s" % (x.schema, x.name, "%s.%s" % k)
                        if lab not in done_trig:
                            done_trig.add(lab)
                            texts.append((lab, x.text))
                            texts[:] = self._closure(texts)
                else:
                    unknown.append("%s (%s)" % (k, label))
            if trig_table and trig_table in fed:  # :NEW.c := a clock or a sequence in a trigger of that table
                nature[tuple(trig_table.split(".", 1))] |= fed[trig_table]
            if "" in fed and not trig_table:
                nature[""] |= fed[""]
            # a write fires the table's triggers, and a foreign key with an action changes the referring tables
            events = {ev for _, ev in writes.written_events(t, self.eng.engine)} if new_tables else set()
            deletes, updates = "DELETE" in events and "delete" in t.lower(), "UPDATE" in events
            frontier = [(k, deletes, updates) for k in new_tables]
            while frontier:
                k, deletes, updates = frontier.pop()
                if (k, deletes, updates) in seen_events:
                    continue
                seen_events.add((k, deletes, updates))
                first = k not in tables
                if first:
                    tables.append(k)
                if first and self.eng.engine == "postgres":
                    forbidden += ["%s (%s)" % (x, label) for x in self.resolver.on_write(k)]
                unread = getattr(self.cat, "unread", None)
                for ix, expression in unread.indexes.get(k, []) if first and unread is not None else []:
                    lab = "index %s on %s.%s" % (ix, *k)
                    if lab not in done_trig:
                        done_trig.add(lab)
                        texts.append((lab, expression))
                        texts[:] = self._closure(texts)
                fired = fires[k] if (fires is not None and own_text and k in fires) else self.triggers.get(k, [])
                for x in [*fired, *self.below.get(k, [])] if first else []:
                    lab = "trigger %s.%s on %s" % (x.schema, x.name, "%s.%s" % x.table)
                    if lab not in done_trig:
                        done_trig.add(lab)
                        texts.append((lab, x.text))
                        texts[:] = self._closure(texts)
                facts = self.cat.facts.get(k)
                for child, dl, up in (facts.referred_by if facts else []):
                    if child in self.cat.tables:
                        if dl in _CHANGES_CHILD or up in _CHANGES_CHILD:
                            # ON DELETE SET NULL or SET DEFAULT updates the row
                            frontier.append((child, deletes, updates or deletes and dl in ("SET NULL", "SET DEFAULT")))
                    elif deletes and dl in _CHANGES_CHILD or updates and up in _CHANGES_CHILD:
                        forbidden.append("changes %s.%s, a table of a schema that is not read, through a foreign key: what "
                                         "that runs is unknown (%s)" % (*(x.upper() for x in child), label))
                if first and facts and facts.unseen_triggers:
                    forbidden.append("%s (%s)" % (facts.unseen_triggers, label))
                if first and facts and facts.server_writes:
                    forbidden.append("%s (%s)" % (facts.server_writes, label))
                if deletes and facts and facts.unseen_children:
                    forbidden.append("%s (%s)" % (facts.unseen_children, label))
                if (deletes or updates) and facts and facts.unseen_parts:
                    forbidden.append("%s (%s)" % (facts.unseen_parts, label))
        unknown += self._led_elsewhere(texts, own_schema)
        if self.lobs is not None:
            forbidden += self.lobs.told(texts)
        if tables:
            changes = True
        if fires is not None:
            # a statement of one event (`triggers`): the tables written are those that event can reach (`event_tables`);
            # the reading above, over every trigger of every table reached, still decides what is never run
            reach = self.event_tables(own, own_schema, fires)
            tables = [k for k in tables if k in reach] + [k for k in reach if k not in tables]
        for k in tables:  # columns given by a default of a clock, a random value or a sequence, or an identity
            facts = self.cat.facts.get(k)
            if facts:
                nature[k] |= set(facts.identity)
                nature[k] |= {c for c, e in facts.defaults.items()
                              if writes.default_by_nature(e, self.session_by_nature, self.eng.engine)}
        return {"texts": texts, "tables": tables, "forbidden": _uniq(forbidden), "unknown": _uniq(unknown),
                "changes": changes, "nature": dict(nature), "catalogs": _uniq(catalogs), "via_views": _uniq(via)}

    def _led_elsewhere(self, texts: list, own_schema: str) -> list[str]:
        """PostgreSQL: the tables these texts write by a name that another schema holds too, where the search_path of one
        of the routines leads the name to that one (or a text sets the path): that table and its triggers are not read."""
        held = getattr(self.cat, "same_names", None) or {}  # name -> the schemas of its tables and views
        if not held or self.eng.engine != "postgres":
            return []
        if "paths" not in self._kept:
            self._kept["paths"] = {  # type: ignore[index]
                **{"unit " + self.units.key_of(f.name, f.schema).upper(): _search_path(f) for f in self.cat.functions},
                **{"trigger %s.%s on %s.%s" % (x.schema, x.name, *x.table): getattr(x, "path", None) for x in self.cat.triggers}}
        paths = self._kept["paths"]  # type: ignore[index]
        some = [p for p in (paths.get("unit " + self._own.upper() if lab == "its own text" else lab) for lab, _ in texts) if p]
        by_text = any(sets_path(t) for _, t in texts)
        out = []
        for lab, t in texts if some or by_text else []:
            for nm in self._says(t)[4]:
                what, k = self.resolve(nm, own_schema)
                if "." not in nm and what != "?" and nm in held and (by_text or any(
                        next((x for x in p if x in held[nm]), k[0]) != k[0] for p in some)):
                    out.append("writes %s, which a search_path may lead to a table of that name in another schema (%s): the "
                               "table it changes is not read (%s)" % (nm, ", ".join(sorted(held[nm] - {k[0]})), lab))
        return out

    def _unread(self, label: str, text: str, name: str, start: tuple | None) -> list[str]:
        """Oracle: what the account that reads the catalog cannot see of a text and of what it uses (`builtins.
        Unread`), under the text's label: a trigger's text, and what a unit depends on without naming it. PostgreSQL:
        why a unit's text says nothing of what it runs (`sources.not_read_unit`)."""
        if self.eng.engine != "oracle":
            unit = self._own if label == "its own text" else label[5:].lower() if label.startswith("unit ") else ""
            return ([self.units.not_read[unit]] if unit in self.units.not_read else []) + (
                self.resolver.of_routine(unit, self.units) if unit else [])
        if label.startswith("trigger "):
            if not text.strip():
                return ["the trigger's text cannot be read by this account: what it does is unknown"]
            return self.resolver.unnamed(label[8:].split(" on ")[0].split(".")[-1].lower(), text, ("TRIGGER",))
        if label == "its own text" and start is not None:
            # the catalog says what the package uses, not which of its routines: read with the whole package's text
            pk = self.cat.packages.get(start[1])
            return self.resolver.unnamed(start[1][1], "%s\n%s" % (pk.spec, pk.body) if pk is not None else text)
        unit = name if label == "its own text" else label[5:] if label.startswith("unit ") else ""
        return self.resolver.unnamed(unit.lower(), text) if unit else []

    def event_tables(self, own: str, own_schema: str, fires: dict) -> list[tuple]:
        """The tables a statement of one event (its text `own`; fires: {its table: the triggers that fire on it}) can
        write, in the order reached: the tables its text writes, and, for each table written by an event (INSERT,
        UPDATE, DELETE), the tables the triggers firing on that event write (and the units their texts call), and the
        tables a foreign key with an action changes: on DELETE by ON DELETE CASCADE (a delete) or SET NULL or SET
        DEFAULT (an update), on UPDATE by an ON UPDATE action (an update); an INSERT changes no referring row."""
        evs: dict[tuple, set] = collections.defaultdict(set)
        order: list[tuple] = []
        texts = self._closure([("its own text", own)])
        done: set = set()

        def reach(k: tuple, ev: str, own_text: bool) -> None:
            if ev in evs[k]:
                return
            evs[k].add(ev)
            if k not in order:
                order.append(k)
            fired = fires[k] if own_text and k in fires else \
                [x for x in self.triggers.get(k, []) if ev in _events(x)]
            for x in [*fired, *(x for x in self.below.get(k, []) if ev in _events(x))]:
                lab = "trigger %s.%s on %s.%s" % (x.schema, x.name, *x.table)
                if lab not in done:
                    done.add(lab)
                    texts.append((lab, x.text))
            facts = self.cat.facts.get(k)
            for child, dl, up in (facts.referred_by if facts else []):
                if ev == "DELETE" and dl == "CASCADE":
                    reach(child, "DELETE", False)
                elif ev == "DELETE" and dl in ("SET NULL", "SET DEFAULT"):
                    reach(child, "UPDATE", False)
                if ev == "UPDATE" and up in ("CASCADE", "SET NULL", "SET DEFAULT"):
                    reach(child, "UPDATE", False)
        i = 0
        while i < len(texts):
            label, t = texts[i]
            i += 1
            for nm, ev in writes.written_events(t, self.eng.engine):
                what, k = self.resolve(nm, own_schema)
                if what == "view":
                    trig = [x for x in self.triggers.get(k, []) if x.timing == "INSTEAD OF" and ev in _events(x)]
                    for x in trig:
                        lab = "trigger %s.%s on %s.%s" % (x.schema, x.name, k[0], k[1])
                        if lab not in done:
                            done.add(lab)
                            texts.append((lab, x.text))
                    base = self.base_of_view(k) if not trig else None
                    if base is not None:
                        reach(base, ev, False)
                elif what == "table":
                    reach(k, ev, label == "its own text")
            texts[:] = self._closure(texts)
        return order

    def base_of_view(self, k: tuple) -> tuple | None:
        """PostgreSQL: the table a write through the view k lands in, when k is an automatically updatable view
        (`PostgresEngine.effects_catalog`: cat.updatable_views), followed through such views to a table of the
        schemas read; None when it cannot be resolved (another engine, a view of more than one relation, a view on
        the way with an INSTEAD OF trigger, no table at the end)."""
        if self.eng.engine != "postgres":
            return None
        ups = getattr(self.cat, "updatable_views", None) or {}
        seen = set()
        while k in ups and k not in seen:
            seen.add(k)
            k = ups[k]
            if k in self.cat.tables:
                return k
            if any(x.timing == "INSTEAD OF" for x in self.triggers.get(k, [])):
                return None
        return None


def _events(t: Any) -> list[str]:
    """The events a trigger fires on (INSERT, UPDATE, DELETE), as `triggers.events_of` reads them."""
    return [e.strip().upper() for e in re.split(r"\s+OR\s+|,", t.events or "") if e.strip()]


# PostgreSQL's form of package state: a custom setting (set_config('pkg.var', ...), SET [SESSION | LOCAL] pkg.var)
_PG_SETTING = re.compile(r"(?is)\bset_config\s*\(\s*'([^']+)'|\bset\s+(?:session\s+|local\s+)?"
                         r"([^\W\d][\w$]*\.[^\W\d][\w$]*)\s*(?:=|\bto\b)")


def state_written(engine: str, texts: list, cat: Catalog, own_package: str = "", state: list = ()) -> list[str]:
    """The package-level variables a routine assigns, read from the texts it reaches. Oracle: a variable declared in a
    package specification or body outside any routine, assigned with := as PACKAGE.VARIABLE, or by its own name in a
    text of its own package (the routine's own text when it is a package routine, the routines of a package it
    reaches, a package's text it names); with the package reading's "sets ..." (`packages.Reach`). PostgreSQL: a
    custom setting it sets (set_config, SET). Names as PACKAGE.VARIABLE (Oracle) or the setting's name."""
    out = {x[5:] for x in state if x.startswith("sets ")}
    if engine == "postgres":
        for _, t in texts:
            for m in _PG_SETTING.finditer(t or ""):
                out.add((m.group(1) or m.group(2)).lower())
        return sorted(out)
    if engine != "oracle" or not cat.packages:
        return sorted(out)
    from .packages import model
    from .plsql import assigned
    pv: dict[str, tuple] = {}
    for pk in cat.packages.values():
        try:
            m = model(pk)
        except Exception as e:  # a package whose texts cannot be read: its variables are not known
            log.debug("package %s not read for its variables: %s", pk.name, e)
            continue
        pv[pk.name.upper()] = ({v.lower() for v in m.variables}, {v.lower() for v in m.spec_variables})
    for label, t in texts:
        if label == "its own text":
            own = own_package.upper()
        elif label.startswith("unit "):
            own = label[5:].split()[0].upper()
        else:
            own = label.split(".")[0].upper() if "." in label else ""
        for name in assigned(t or ""):
            name = name.lower()
            if "." in name:
                pk_, v = name.split(".", 1)
                if pk_.upper() in pv and v in pv[pk_.upper()][1]:
                    out.add("%s.%s" % (pk_.upper(), v.upper()))
            elif own in pv and name in pv[own][0]:
                out.add("%s.%s" % (own, name.upper()))
    return sorted(out)


_PG_READ = re.compile(r"(?is)\bcurrent_setting\s*\(\s*'([^']+)'")


def _initialised(pk: Any, var: str) -> bool:
    """A package variable's declaration (in the specification or the body, outside any routine) gives it an initial
    value (:= or DEFAULT)."""
    decl = re.compile(r"(?is)(?<![\w$#.:])%s\s+(?!constant\b)[\w$#.%%]+(?:\s*\([^)]*\))?(?:\s+not\s+null)?\s*"
                      r"(?P<end>;|:=|\bdefault\b)" % re.escape(var))
    for text in (pk.spec or "", pk.body or ""):
        m = decl.search(strip_comments(text))
        if m:
            return m.group("end") != ";"
    return False


def state_read_unset(engine: str, texts: list, cat: Catalog, own_package: str = "", state: list = (),
                     written: list = ()) -> list[str]:
    """The package-level variables a routine reads that it does not set itself and whose declaration gives no initial
    value: only another routine (an initialising routine of the package, say) sets them. Oracle: from the package
    reading's "reads ..." (`packages.Reach`) and, in the texts, PACKAGE.VARIABLE read (or a variable of the text's own
    package by its name); PostgreSQL: a custom setting read with current_setting that it does not set."""
    written = set(written)
    if engine == "postgres":
        out = set()
        for _, t in texts:
            out |= {m.group(1).lower() for m in _PG_READ.finditer(t or "")}
        return sorted(out - written)
    if engine != "oracle" or not cat.packages:
        return []
    from .packages import model
    from .plsql import calls_in
    pks = {pk.name.upper(): pk for pk in cat.packages.values()}
    pv: dict[str, tuple] = {}
    for name, pk in pks.items():
        try:
            m = model(pk)
        except Exception as e:  # a package whose texts cannot be read: its variables are not known
            log.debug("package %s not read for its variables: %s", pk.name, e)
            continue
        pv[name] = ({v.lower() for v in m.variables}, {v.lower() for v in m.spec_variables})
    reads = {x[6:] for x in state if x.startswith("reads ")}
    for label, t in texts:
        own = own_package.upper() if label == "its own text" else (
            label[5:].split()[0].upper() if label.startswith("unit ") else
            label.split(".")[0].upper() if "." in label else "")
        for parts in calls_in(t or ""):
            if len(parts) >= 2 and parts[-2].upper() in pv and parts[-1] in pv[parts[-2].upper()][1]:
                reads.add("%s.%s" % (parts[-2].upper(), parts[-1].upper()))
            elif len(parts) == 1 and own in pv and parts[0] in pv[own][0]:
                reads.add("%s.%s" % (own, parts[0].upper()))
    out = []
    for r in sorted(reads - written):
        p, v = r.split(".", 1)
        if p in pks and not _initialised(pks[p], v.lower()):
            out.append(r)
    return out


def _uniq(xs: list) -> list:
    out: list = []
    for x in xs:
        if x not in out:
            out.append(x)
    return out


# ---------------------------------------------------------------- parameters

def all_params(fn: Function, engine: str) -> list[Param]:
    """Every parameter in order, with its mode (PostgreSQL: OUT parameters too, TABLE columns left out)."""
    if engine == "postgres" and getattr(fn, "all_params", None) is not None:
        ins = iter(fn.params)
        out = []
        for p in fn.all_params:  # type: ignore[attr-defined]
            if p.mode == "TABLE":
                continue
            if p.mode in ("IN", "IN/OUT"):
                q = next(ins, None)
                out.append(Param(p.name, p.type, p.mode, q.cast_type if q else "", q.has_default if q else False))
            else:
                out.append(Param(p.name, p.type, p.mode))
        return out
    return [Param(p.name, p.type, (p.mode or "IN").replace("IN OUT", "IN/OUT"), p.cast_type, p.has_default)
            for p in fn.params]


def _is_in(p: Param) -> bool:
    return p.mode in ("IN", "IN/OUT")


def _stem(name: str) -> str:
    return stem_names(name or "")[0]


def map_params(sp: list[Param], tp: list[Param]) -> tuple[list[tuple[int, int]], str, str]:
    """([(source index, target index)], how, why not) for every parameter: by name (without prefixes such as p_)
    when every name finds one on the other side, else by position when the counts agree."""
    sn = [_stem(p.name) for p in sp]
    tn = [_stem(p.name) for p in tp]
    if len(sp) == len(tp) and len(set(sn)) == len(sn) and set(sn) == set(tn):
        return [(i, tn.index(n)) for i, n in enumerate(sn)], "by name", ""
    if len(sp) == len(tp):
        return [(i, i) for i in range(len(sp))], "by position", ""
    return [], "", "the parameters do not correspond (source %d, target %d)" % (len(sp), len(tp))


def _compatible(a: Param, b: Param) -> bool:
    """The same mode on both sides, or an OUT parameter ported as an IN OUT one (given NULL)."""
    return a.mode == b.mode or (a.mode == "OUT" and b.mode == "IN/OUT")


def _cursor(t: str) -> bool:
    return (t or "").upper().startswith("REF CURSOR") or (t or "").lower() == "refcursor"


CURSOR_IS_ROWS, OUTS_ARE_COLUMNS = "cursor_is_rows", "outs_are_columns"


def port_shapes(sp: list[Param], s_returns: str, tf: Function, te: str) -> list[tuple[str, str]]:
    """How a source routine (every parameter with its mode, and its result type, '' for a procedure) can stand for
    a target routine whose parameters do not correspond one for one, as converters port them: [(shape, note)], each
    shape that fits (more than one is a doubt, never a guess):
      cursor_is_rows    the source's one REF CURSOR (an OUT parameter, or its result) is the rows a set-returning
                        target function returns; the other parameters correspond, the target has no OUT parameter;
      outs_are_columns  the source's OUT parameters (two or more, none a cursor; a procedure) are the columns of the
                        one row a set-returning target function returns (RETURNS TABLE or SETOF); the other parameters
                        correspond, and when the target names its columns, there are as many.
    The shapes of `plan_outputs` that need no new reading (the same number of parameters, one OUT parameter as a
    function's result) are not listed here."""
    tp = all_params(tf, te)
    t_out = [p for p in tp if p.mode in ("OUT", "IN/OUT")]
    t_cols = [p for p in getattr(tf, "all_params", None) or [] if p.mode == "TABLE"]
    if tf.kind == "procedure" or t_out or not tf.returns_set:
        return []
    out = []
    s_out = [p for p in sp if p.mode == "OUT"]
    s_cur = [p for p in s_out if _cursor(p.type)]
    s_rest = [p for p in sp if p.mode != "OUT"]
    if len(s_cur) == 1 and len(s_out) == 1 and not s_returns and len(s_rest) == len(tp):
        out.append((CURSOR_IS_ROWS, "the source's REF CURSOR parameter %s is the rows the target returns" %
                    s_cur[0].name.lower()))
    elif not s_out and _cursor(s_returns) and len(sp) == len(tp):
        out.append((CURSOR_IS_ROWS, "the source's REF CURSOR result is the rows the target returns"))
    if len(s_out) >= 2 and not s_cur and not s_returns and len(s_rest) == len(tp) and \
            (not t_cols or len(t_cols) == len(s_out)):
        out.append((OUTS_ARE_COLUMNS, "the source's OUT parameters %s are the columns of the one row the target "
                    "returns" % ", ".join(p.name.lower() for p in s_out)))
    return out


def plan_outputs(rp: RPair) -> str:
    """Fill rp.outputs (which output of the source is compared with which of the target) and rp.inputs; '' or why
    the two routines cannot be compared."""
    s, t = rp.src, rp.tgt
    m, how, why = map_params(s.params, t.params)
    special = ""
    shapes = port_shapes(s.params, s.returns, t.fn, t.engine) if why and t.engine else []
    if len(shapes) > 1:
        return "two readings of the target fit (%s): not paired on a guess" % "; ".join(n for _, n in shapes)
    if shapes:
        shape, note = shapes[0]
        s_in = [p for p in s.params if p.mode != "OUT"]
        m, how, why = map_params(s_in, t.params)
        if why:
            return why
        m = [(s.params.index(s_in[i]), j) for i, j in m]
        for i, j in m:
            if not _compatible(s.params[i], t.params[j]):
                return "parameter %s is %s on the source and %s is %s on the target" % (
                    s.params[i].name, s.params[i].mode, t.params[j].name, t.params[j].mode)
        rp.inputs = [(i, j) for i, j in m if _is_in(s.params[i])]
        outs = [(s.params[i].name.lower(), s.params[i].name.lower(), t.params[j].name.lower()) for i, j in m
                if s.params[i].mode == "IN/OUT"]
        if shape == CURSOR_IS_ROWS:
            cur = [p for p in s.params if p.mode == "OUT"]
            outs.append((cur[0].name.lower(), cur[0].name.lower(), "rows") if cur else ("return", "return", "rows"))
        else:
            cols = [p.name.lower() for p in getattr(t.fn, "all_params", None) or [] if p.mode == "TABLE"]
            s_out = [p for p in s.params if p.mode == "OUT"]
            stems = [_stem(c) for c in cols]
            by_name = cols and len(set(stems)) == len(stems) and {_stem(p.name) for p in s_out} == set(stems)
            for k, p in enumerate(s_out):
                col = cols[stems.index(_stem(p.name))] if by_name else (cols[k] if cols else "")
                outs.append((p.name.lower(), p.name.lower(), "column:%s:%d" % (col or _stem(p.name), k)))
            how += "; OUT parameters to columns %s" % ("by name" if by_name else "by position")
        rp.outputs = outs
        rp.pairing_note = ((rp.pairing_note + "; ") if rp.pairing_note else "") + note
        rp.notes.append("parameters mapped %s" % how)
        return ""
    if why:
        # a procedure's one OUT parameter ported as a function's result, or a function's result as one OUT
        s_out = [p for p in s.params if p.mode == "OUT"]
        t_out = [p for p in t.params if p.mode == "OUT"]
        s_in = [p for p in s.params if p.mode != "OUT"]
        t_in = [p for p in t.params if p.mode != "OUT"]
        if len(s_out) == 1 and not t_out and t.returns and not s.returns and len(s_in) == len(t_in):
            m, how, why = map_params(s_in, t_in)
            m = [(s.params.index(s_in[i]), t.params.index(t_in[j])) for i, j in m]
            special = "s_out_is_return"
        elif len(t_out) == 1 and not s_out and s.returns and len(s_in) == len(t_in):
            m, how, why = map_params(s_in, t_in)
            m = [(s.params.index(s_in[i]), t.params.index(t_in[j])) for i, j in m]
            special = "return_is_t_out"
        elif s.returns and not t.returns and len(t.params) == len(s.params) + 1 and t_out:
            # a function with OUT parameters ported with one more OUT parameter for its result: the target's OUT
            # parameter whose name no source parameter has (else its last OUT parameter) stands for the result
            names = {_stem(p.name) for p in s.params}
            extra = [p for p in t_out if _stem(p.name) not in names]
            x = extra[0] if len(extra) == 1 else t_out[-1]
            rest = [p for p in t.params if p is not x]
            m, how, why = map_params(s.params, rest)
            m = [(i, t.params.index(rest[j])) for i, j in m]
            special = "return_is_t_extra:" + x.name.lower()
        if why:
            return why
    for i, j in m:
        if not _compatible(s.params[i], t.params[j]):
            return "parameter %s is %s on the source and %s is %s on the target" % (
                s.params[i].name, s.params[i].mode, t.params[j].name, t.params[j].mode)
    rp.inputs = [(i, j) for i, j in m if _is_in(s.params[i])]
    outs = []
    for i, j in m:
        if s.params[i].mode in ("OUT", "IN/OUT"):
            outs.append((s.params[i].name.lower(), s.params[i].name.lower(), t.params[j].name.lower()))
    if special == "s_out_is_return":
        p = [p for p in s.params if p.mode == "OUT"][0]
        outs.append((p.name.lower(), p.name.lower(), "rows" if t.rows else "return"))
    elif special == "return_is_t_out":
        p = [p for p in t.params if p.mode == "OUT"][0]
        outs.append(("return", "return", p.name.lower()))
    elif special.startswith("return_is_t_extra:"):
        outs.append(("return", "return", special.split(":", 1)[1]))
    elif s.returns or t.returns or s.rows or t.rows:
        outs.append(("return", "return", "rows" if t.rows and not s.rows else "return"))
    if t.rows and not any(o[2] == "rows" for o in outs):
        # a set-returning target: its rows are compared with the source's one cursor
        cur = [o for o in outs if _cursor(next((p.type for p in s.params if p.name.lower() == o[1]), s.returns
                                               if o[1] == "return" else ""))]
        if len(cur) == 1:
            outs = [(a, b, "rows" if (a, b, c) == cur[0] else c) for a, b, c in outs]
    rp.outputs = outs
    rp.notes.append("parameters mapped %s" % how)
    return ""


# ---------------------------------------------------------------- selection

def _source_rows(fn: Function, engine: str, pipelined: bool, sql_types: set) -> bool:
    if engine != "oracle":
        return bool(fn.returns_set)
    if pipelined or getattr(fn, "pipelined", False):
        return True
    r = (fn.returns or "").upper()
    m = re.match(r"^(TABLE|VARRAY)\s*\((.+)\)$", r)
    if m and "." not in m.group(2):
        return True  # a collection of a schema-level SQL type: SELECT * FROM TABLE(f(...))
    return r in ("TABLE", "VARRAY") or (r.split(" ")[0] in sql_types)


SHAPE_REASON = "does not return a single value"  # phase 1's reason by the shape of what a function returns


def select(src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, tcat_all: Catalog, fleft: dict, fpairing: Any,
           psel: Any, door: bool, schema_map: dict, mapping: Any, reach: Any = None) -> Plan:
    """Every routine this phase can compare, or the reason it is left out (see the module text)."""
    plan = Plan()
    upgrade = functions.is_upgrade(src, tgt)
    sr = Reacher(src, scat, reach, overloads=upgrade)
    tr = Reacher(tgt, tcat_all, overloads=upgrade)
    # upgrade mode without the door: phase 1's reading of the texts by name (every overload, every unit named, to any
    # depth; the default deny on the source) decides, on top of this phase's own, what may be called (`no_door_gate`)
    s_cl, t_cl = functions.closures(src, tgt, scat, tcat) if upgrade and not door else ({}, {})

    def no_door_gate(sf: Function, tf: Function) -> str:
        """Upgrade mode without the door: '' when nothing the routine's texts reach may change data, run DDL or
        dynamic SQL, or falls under the default deny; else the reason it is called on neither side."""
        if not upgrade or door:
            return ""
        return functions.no_door_reason(s_cl.get(sr.units.key(sf), []), t_cl.get(tr.units.key(tf), []))
    sql_types = set(getattr(scat, "sql_types", set()) or set())

    def candidate(name: str, kind_: str, sf: Function, tf: Function, package: str = "", paired_by: str = "",
                  start: tuple | None = None, own_text: str = "", pipelined: bool = False, state: list = (),
                  old_reason: str = "", clock_note: str = "") -> None:
        sp, tp = all_params(sf, src.engine), all_params(tf, tgt.engine)
        s_side = Side(sf, sp, sf.returns if sf.kind == "function" else "",
                      rows=_source_rows(sf, src.engine, pipelined, sql_types))
        t_side = Side(tf, tp, "" if tf.kind == "procedure" or tf.returns == "void" else tf.returns,
                      rows=bool(tf.returns_set), engine=tgt.engine)
        s_side.engine = src.engine
        shapes = [x for x, _ in port_shapes(sp, s_side.returns, tf, tgt.engine)] if len(sp) != len(tp) else []
        if any(p.mode in ("OUT", "IN/OUT") for p in tp):
            t_side.returns = ""  # a function with OUT parameters returns them (one row of them), not one value
        rec = {"kind": kind_, "name": name, "source": sf.qualified, "target": tf.qualified}
        if package:
            rec.update(package=package, paired_by=paired_by)

        def out(reason: str) -> None:
            plan.left_out.append(dict(rec, reason=reason))
            if old_reason:
                plan.replaced.add(name)
        if not sf.valid:
            if old_reason:
                return
            return out("not valid on the source (does not compile there)")
        if src.engine == "postgres" and (sf.returns or "").lower() in ("trigger", "event_trigger"):
            # a PostgreSQL source (upgrade mode): a trigger function cannot be called alone
            return out(functions.trigger_function_reason(sf, scat))
        if not (getattr(src, "supports_effects", False) and getattr(tgt, "supports_effects", False)):
            if old_reason:
                return
            return out(REASON_NOT_SUPPORTED)
        # upgrade mode: a function left out by phase 1 for the shape of what it returns gets the reason that governs
        # instead, with and without the door, when its texts give one (dynamic SQL, the default deny, DDL, a change of
        # data, a read of the catalog): the shape is the reason only when nothing else is
        by_shape = upgrade and old_reason.startswith(SHAPE_REASON)
        governing = getattr(sf, "change_reason", "") if by_shape else ""
        if governing and not governing.startswith("changes data"):
            # dynamic SQL alone, or the default deny, governs, as for a function of one value
            return out(governing)
        s_cursor = [p for p in sp if p.mode == "OUT" and _cursor(p.type)] + ([1] if _cursor(s_side.returns) else [])
        rows = s_side.rows and t_side.rows
        if (s_side.rows or t_side.rows) and not rows and not (t_side.rows and len(s_cursor) == 1) and \
                OUTS_ARE_COLUMNS not in shapes:
            if old_reason:
                return  # keeps its phase-1 reason
            return out("returns rows on the %s only" % ("source" if s_side.rows else "target"))
        info_s = sr.read(own_text or sf.source, sf.schema, start, [p.name for p in sp if p.mode != "IN"],
                         sf.name.lower())
        info_t = tr.read(tf.source, tf.schema, None, [p.name for p in tp if p.mode != "IN"], tf.name.lower())
        bad = ["source: " + x for x in info_s["forbidden"]] + ["target: " + x for x in info_t["forbidden"]]
        cats = ["source: " + x for x in info_s["catalogs"]] + ["target: " + x for x in info_t["catalogs"]]
        if cats and not bad:
            if old_reason and not by_shape:
                return
            return out(functions.catalog_reason("; ".join(cats)[:600], functions.is_upgrade(src, tgt)))
        if bad:
            if not door and old_reason and not by_shape:
                return  # left out as before, with the reason of phase 1
            return out("never called: it could end or leave the transaction, run dynamic SQL, or act outside the "
                       "database: " + "; ".join(bad)[:900])
        changes = info_s["changes"] or info_t["changes"]
        mode = ROWS if rows else EFFECTS if (changes or kind_ == "procedure") else OUTPUTS
        if rows and changes:
            if upgrade:  # a PostgreSQL function that returns rows and changes data: by its effects and its rows
                mode = EFFECTS
            elif old_reason:
                return
            else:
                return out("a table function that changes data: not compared")
        unknown = ["source: " + x for x in info_s["unknown"]] + ["target: " + x for x in info_t["unknown"]]
        if mode == EFFECTS and not door:
            if upgrade and old_reason and not unknown:
                # upgrade mode: a function that changes data is compared by its effects with the door; say so
                why = old_reason if old_reason.startswith("changes data") else governing or "changes data"
                return out("%s; %s" % (why, functions.NO_DOOR_TAIL))
            return  # without the door: not called, and listed as before this phase (if at all)
        gate = no_door_gate(sf, tf)
        if gate:  # upgrade mode without the door: what the texts may do is never called, on either side
            return out(gate)
        if mode == EFFECTS and unknown:
            return out("the tool cannot tell which rows it changes: " + "; ".join(unknown)[:600])
        s_side.texts, t_side.texts = info_s["texts"], info_t["texts"]
        via = ["source: " + x for x in info_s.get("via_views", [])] + ["target: " + x for x in info_t.get("via_views",
                                                                                                         [])]
        s_side.tables = [_spec(scat, k) for k in info_s["tables"]] if mode == EFFECTS else []
        t_side.tables = [_spec(tcat_all, k) for k in info_t["tables"]] if mode == EFFECTS else []
        s_side.nature, t_side.nature = info_s["nature"], info_t["nature"]
        rp = RPair(name, kind_, mode, s_side, t_side, package=package, paired_by=paired_by, state=list(state))
        rp.notes += via
        if upgrade and functions.takes_xact_lock([t for _, t in info_s["texts"] + info_t["texts"]]):
            rp.notes.append(functions.XACT_LOCK_NOTE)
        written = {"source": state_written(src.engine, info_s["texts"], scat, package, list(state)),
                   "target": state_written(tgt.engine, info_t["texts"], tcat_all)}
        if written["source"] or written["target"]:
            rp.state_written = written
        read = {"source": state_read_unset(src.engine, info_s["texts"], scat, package, list(state), written["source"]),
                "target": state_read_unset(tgt.engine, info_t["texts"], tcat_all, "", (), written["target"])}
        if read["source"] or read["target"]:
            rp.state_read = read
        if sf.kind != tf.kind or (sf.kind == "function" and tf.kind == "function" and bool(
                [p for p in sp if p.mode != "IN"]) != bool([p for p in tp if p.mode != "IN"])):
            rp.pairing_note = "a %s%s on the source, a %s%s on the target" % (
                sf.kind, " with OUT parameters" if any(p.mode != "IN" for p in sp) else "",
                tf.kind, " with OUT parameters" if any(p.mode != "IN" for p in tp) else "")
        why = plan_outputs(rp)
        if why:
            return out("cannot be paired without doubt: " + why)
        if mode != ROWS:
            for side, s in (("source", s_side), ("target", t_side)):
                for p in s.params:
                    if p.mode != "IN" and side == "source" and src.engine == "oracle":
                        from .engines.oracle import plsql_type
                        if plsql_type(p.type) is None:
                            return out("parameter %s: %s cannot be held in a PL/SQL block of the tool" % (
                                p.name, p.type))
                if side == "source" and src.engine == "oracle" and s.returns:
                    from .engines.oracle import plsql_type
                    if plsql_type(s.returns) is None:
                        return out("the result: %s cannot be held in a PL/SQL block of the tool" % s.returns)
        ins = [i for i, _ in rp.inputs]
        sf_in = _with_params(sf, [sp[i] for i in ins])
        tf_in = _with_params(tf, [tp[j] for _, j in rp.inputs])
        rp.fp = functions.FnPair(name, sf_in, tf_in)
        rp.fp.package = package
        rp.fp.clock_note = clock_note  # a package routine's reading of the clock (packages.select)
        plan.pairs.append(rp)
        if old_reason:
            plan.replaced.add(name)

    # ---- standalone functions left out by phase 1 for a reason this phase can lift
    lift = ("does not return a single value", "changes data", "a PL/SQL-only type on this server: BOOLEAN",
            "number of parameters differs")
    sfun = collections.defaultdict(list)
    tfun = collections.defaultdict(list)
    for f in scat.functions:
        if f.kind == "function" and f.valid:
            sfun[f.key].append(f)
    for f in tcat.functions:
        if f.kind in ("function", "procedure"):
            tfun[f.key].append(f)
    for m, (sk, tk) in sorted(fpairing.pairs.items()):
        if upgrade:  # paired by argument types, overload by overload, under the names phase 1 gave them
            for a in sfun.get(sk, []):
                b = [f for f in tfun.get(tk, []) if f.kind == "function" and
                     functions._arg_types(f) == functions._arg_types(a)]
                for label in (m, "%s(%s)" % (m, ", ".join(functions._arg_types(a)))):
                    why = fleft.get(label, "")
                    if why.startswith(lift) and len(b) == 1:
                        candidate(label, "function", a, b[0], old_reason=why)
                        break
            continue
        why = fleft.get(m, "")
        if not why.startswith(lift) or not sfun.get(sk):
            continue
        sf, tf, doubt = _one_pair(sfun[sk], tfun[tk], src.engine, tgt.engine)
        if sf is None:
            continue
        candidate(m, "function", sf, tf, old_reason=why)
    # ---- standalone procedures (with the door only; they were not listed before this phase)
    if door:
        claimed = {(x[0], x[1]) for x in getattr(psel, "claimed", set()) or set()}
        pp = pair_procedures(src.engine, tgt.engine, scat, tcat, fpairing, schema_map, mapping, claimed=claimed)
        plan.left_out += pp["left_out"]
        plan.proc_source_only = [x["name"] for x in pp["left_out"] if x["reason"] == "no counterpart on the target"]
        plan.proc_target_only = pp["target_only"]
        for m, sf, tf, how in pp["pairs"]:
            candidate(m, "procedure", sf, tf, paired_by=how)
    # ---- routines of Oracle packages, as packages.select paired them
    for x in getattr(psel, "paired", []) or []:
        reason = x["reason"]
        if not reason:
            continue  # compared by phase 1
        if not any(reason.startswith(p) for p in packages_lift()):
            continue
        fn = x["fn"]
        candidate(x["name"], "procedure" if fn.kind == "procedure" else "function", fn, x["target"], x["package"],
                  x["how"], ("own", x["key"], fn.name.lower(), x["body"]), x["body"], x["pipelined"], x["state"],
                  old_reason=reason, clock_note=x.get("clock_note", ""))
    return plan


def pair_procedures(se: str, te: str, scat: Catalog, tcat: Catalog, fpairing: Any, schema_map: dict, mapping: Any,
                    apply_mapping: bool = True, claimed: set = frozenset()) -> dict:
    """The standalone procedures of the source paired with routines of the target (procedures or functions) that
    phase 1 did not pair with a function: by name, by the [functions] table of the mapping file (which pairs
    procedures too), then one routine of each name by its parameters (`_one_pair`). {"pairs": [(name, source routine,
    target routine, how found)], "left_out": [{"kind": "procedure", "name", "reason"}], "target_only": [names of target
    procedures without a counterpart]}. apply_mapping: mark the mapping file's entries used as applied (a run with the
    door; --plan-only reads them without marking)."""
    out: dict = {"pairs": [], "left_out": [], "target_only": []}
    sproc = collections.defaultdict(list)
    for f in scat.functions:
        if f.kind == "procedure":
            sproc[f.key].append(f)
    tfun = collections.defaultdict(list)
    for f in tcat.functions:
        if f.kind in ("function", "procedure"):
            tfun[f.key].append(f)
    taken = {tk for _, tk in fpairing.pairs.values()} if fpairing is not None else set()
    tkeys = [k for k in tfun if k not in taken]
    explicit = {}
    if mapping is not None:
        for e in mapping.section("functions"):
            if e.status == "applied":
                continue
            s_ = _find(split_name(e.source), list(sproc))
            t_ = _find(split_name(e.target), tkeys)
            if not isinstance(s_, str) and not isinstance(t_, str):
                explicit[s_] = t_
                if apply_mapping:
                    e.status = "applied"
    pp = pair(list(sproc), tkeys, scat.schemas, tcat.schemas, schema_map, explicit)
    for m in pp.source_only:
        out["left_out"].append({"kind": "procedure", "name": m, "reason": "no counterpart on the target"})
    for m in pp.ambiguous:
        if any(pp.index_s.get(k) == m for k in sproc):
            out["left_out"].append({"kind": "procedure", "name": m,
                                    "reason": "the name occurs in more than one schema"})
    for m, (sk, tk) in sorted(pp.pairs.items()):
        sl = [f for f in sproc[sk] if f.valid]
        if not sl:
            out["left_out"].append({"kind": "procedure", "name": m, "reason": "not valid on the source (does not "
                                    "compile there)"})
            continue
        sf, tf, doubt = _one_pair(sl, tfun[tk], se, te, every=True)
        if sf is None:
            out["left_out"].append({"kind": "procedure", "name": m, "reason": doubt})
            continue
        out["pairs"].append((m, sf, tf, pp.how.get(m, "")))
    t_paired = {tk for sk, tk in pp.pairs.values()}
    out["target_only"] = sorted(pp.index_t.get(k) or "%s.%s" % k for k in tkeys if k not in t_paired and k not in
                                claimed and all(f.kind == "procedure" for f in tfun[k]))
    return out


def packages_lift() -> tuple:
    from .packages import REASON_PROCEDURE
    return (REASON_PROCEDURE, "a pipelined table function", "an OUT or IN OUT parameter",
            "a PL/SQL-only type on this server: BOOLEAN", "a PL/SQL-only type: a cursor", "changes data",
            "does not return a single value: target")


def _with_params(fn: Function, params: list) -> Function:
    out = Function(fn.schema, fn.name, list(params), fn.returns, fn.source, fn.language, fn.valid, fn.returns_set,
                   fn.overload, fn.kind, fn.package)
    for a in ("constants_own", "constants_qualified", "unit_text"):
        if hasattr(fn, a):
            setattr(out, a, getattr(fn, a))
    return out


def _one_pair(sl: list, tl: list, se: str, te: str, every: bool = False) -> tuple:
    """(source routine, target routine, '') when one pair can be told without doubt (by the number of inputs, or
    of every parameter), else (None, None, why)."""
    cands = []
    for a in sl:
        ap = all_params(a, se)
        for b in tl:
            bp = all_params(b, te)
            if every:
                ok = len(ap) == len(bp) or (len([p for p in ap if p.mode != "OUT"]) == len(
                    [p for p in bp if p.mode != "OUT"])) or bool(port_shapes(ap, a.returns if a.kind == "function"
                                                                             else "", b, te))
            else:
                ok = len([p for p in ap if _is_in(p)]) == len([p for p in bp if _is_in(p)])
            if ok:
                cands.append((a, b))
    if len(cands) == 1:
        return cands[0][0], cands[0][1], ""
    if not cands:
        return None, None, "no counterpart on the target with the same parameters"
    return None, None, "an overload that cannot be paired without doubt (%d candidate pairs)" % len(cands)


def _spec(cat: Catalog, k: tuple) -> TableSpec:
    t = cat.tables[k]
    facts = cat.facts.get(k)
    return TableSpec(k, t.schema, t.name, list(facts.primary_key) if facts else [])


# ---------------------------------------------------------------- running

class Run:
    """The calls of one phase-3 run on both sides: capturers, sequences, the guard."""

    def __init__(self, src: Engine, tgt: Engine, scat: Catalog, tcat: Catalog, timeout_s: int, max_rows: int,
                 door: bool, table_names: Callable[[str, tuple], str]):
        self.src, self.tgt, self.scat, self.tcat = src, tgt, scat, tcat
        self.timeout_s, self.door = timeout_s, door
        self.cap = {"source": Capturer(src, "source", timeout_s, max_rows, door),
                    "target": Capturer(tgt, "target", timeout_s, max_rows, door)}
        self.cap["source"].above, self.cap["target"].above = getattr(scat, "above", {}), getattr(tcat, "above", {})
        self.max_rows = max_rows
        self.table_names = table_names  # (side, key) -> the name a table is reported under (the pairing's)
        self.seq_before: dict = {}
        self.seq_last: dict = {}
        self.moved: dict = {}  # (side, sequence) -> {"before", "after", "by": [...]}

    def sequences_start(self) -> None:
        for side, eng, cat in (("source", self.src, self.scat), ("target", self.tgt, self.tcat)):
            v = eng.sequence_values(cat)
            self.seq_before[side] = v
            self.seq_last[side] = dict(v)

    def sequences_after(self, routine: str) -> None:
        """The sequences that moved since the last look, on both sides, attributed to the routine just called."""
        for side, eng, cat in (("source", self.src, self.scat), ("target", self.tgt, self.tcat)):
            now = eng.sequence_values(cat)
            last = self.seq_last.get(side, {})
            for name, v in sorted(now.items()):
                how = sequence_moved(last.get(name), v)
                if how:
                    m = self.moved.setdefault((side, name), {"side": side, "sequence": name,
                                                             "before": self.seq_before.get(side, {}).get(name),
                                                             "by": []})
                    m["after"] = v
                    if how != "exact":
                        m["read_by"] = how
                    if routine not in m["by"]:
                        m["by"].append(routine)
            self.seq_last[side] = now

    def sequences_moved(self) -> list[dict]:
        return [self.moved[k] for k in sorted(self.moved)]

    def call(self, rp: RPair, side: str, values_in: list, label: str) -> Captured:
        """One run of one call on one side (values_in: the values of the inputs, in rp.inputs' order); made once more
        in a new session when the server closed the connection during it (`again_if_lost`)."""
        return again_if_lost(lambda: self._call_once(rp, side, values_in, label), side)

    def _call_once(self, rp: RPair, side: str, values_in: list, label: str) -> Captured:
        eng = self.src if side == "source" else self.tgt
        s = rp.src if side == "source" else rp.tgt
        cap = self.cap[side]
        vals: list = [None] * len(s.params)
        for k, (i, j) in enumerate(rp.inputs):
            idx = i if side == "source" else j
            if idx is not None and k < len(values_in):
                vals[idx] = values_in[k]
        if rp.mode == ROWS:
            inputs = [vals[i] for i, p in enumerate(s.params) if _is_in(p)]
            # never read without bound: the server is asked for MAX_CALL_ROWS + 1 rows at most, at most MAX_CALL_ROWS
            # are held, and all the fetches are held to the call's time limit (`Engine.run_rows_rolled_back`)
            sql = eng.rows_call_sql(_with_params(s.fn, [p for p in s.params if _is_in(p)]), inputs,
                                    MAX_CALL_ROWS + 1)
            r = eng.run_rows_rolled_back(sql, self.timeout_s, MAX_CALL_ROWS)
            if r.limit:
                return Captured(sql, {"kind": "limit", "limit": r.limit})
            if r.error:
                return Captured(sql, {"kind": "error", "error": r.error})
            got = {"columns": r.columns, "rows": r.rows}
            if r.too_many:
                got["too_many"] = r.too_many
            return Captured(sql, {"kind": "value", "outputs": {"rows": got, "return": dict(got)}})
        if eng.engine == "oracle":
            eng.reset_package_state()

            def action() -> tuple[str, dict]:
                return eng.call_block(s.fn, s.params, vals, s.returns)  # type: ignore[attr-defined]
        else:
            def action() -> tuple[str, dict]:
                return eng.call_effects(s.fn, s.params, vals)  # type: ignore[attr-defined]
        tables = s.tables if rp.mode == EFFECTS else []
        return cap.run(label, action, tables)


def again_if_lost(make: Callable[[], Captured], side: str) -> Captured:
    """A guarded run (make()) made once more when the server closed the connection during it (`timeouts.
    again_if_lost`): the capturer saw the session end, the server rolled its transaction back, and the engine opened a
    new session for the next run. Closed again: an error of the run on that side; the second try completed: its run,
    its outcome noting that the first try lost the connection (first_try_lost)."""
    holder: dict = {}

    def once() -> dict:
        holder["cp"] = make()
        return holder["cp"].outcome
    notes: list = []
    out = timeouts.again_if_lost(once, side, notes)
    cp = holder["cp"]
    cp.outcome = dict(out, first_try_lost=notes[0]) if notes else out
    return cp


def sequence_moved(before: Any, after: Any) -> str:
    """'' when a sequence did not move between two readings of one side, else how that is known: 'exact', or why
    not. PostgreSQL: its last value (pg_sequences) changed, which no reading moves: exact. Oracle: the session's own
    CURRVAL (read without taking a value) changed or became defined: exact for the values this session took. When
    CURRVAL was defined before and is not now, the session was lost (its connection broke; a call that reaches the time
    limit keeps the session in python-oracledb's thin mode) and CURRVAL with it; then
    the high-water mark LAST_NUMBER, which moves in steps of the sequence's cache, decides: inexact. A LAST_NUMBER that
    moved while CURRVAL stayed the same is not a value this session took (another session, or the cache aged out of
    the shared pool) and does not count."""
    if not isinstance(after, dict) or "currval" not in after:
        return "exact" if after != before else ""
    b = before if isinstance(before, dict) else {}
    if after.get("currval") == "?" or b.get("currval") == "?":  # CURRVAL could not be read: LAST_NUMBER decides
        return "LAST_NUMBER, in steps of the cache: CURRVAL could not be read" if after.get("last_number") != \
            b.get("last_number") else ""
    if after.get("currval") is not None:
        return "exact" if after.get("currval") != b.get("currval") else ""
    if b.get("currval") is not None and after.get("last_number") != b.get("last_number"):
        return "LAST_NUMBER, in steps of the cache: the session that took values was lost"
    return ""


def _values_label(values: list) -> str:
    return ", ".join(functions._show(v) for v in values)


def call_path(rp: RPair) -> str:
    """How a call reaches the source: "sql" (a table function read with SELECT) or "plsql" (a PL/SQL block of the
    tool's own, `OracleEngine.call_block`): what text it can carry (`functions.fit_problems`)."""
    return "sql" if rp.mode == ROWS else "plsql"


def choose_tuples(tuples: list[dict], mode: str, constants: list | None = None) -> list[dict]:
    """The tuples called: every one for a routine not compared by its effects; else the tuples from the data and the
    tool's fixed values (those build_tuples made before the derived sources, with the constants the texts compare a
    parameter with), at most MAX_EFFECT_CALLS, taken in turns over the sources of their values (`functions.in_turns`),
    each in the order build_tuples made it; and every tuple of the derived sources (`functions.DERIVED_SOURCES`, each
    at most `functions.MAX_PER_SOURCE`, already bounded by build_tuples) and of the unusual values (`unusual`, at most
    unusual.MAX_UNUSUAL), which take no call from the others. At most MAX_EFFECT_CALLS + functions.MAX_DERIVED calls
    (MAX_ROUTINE_CALLS) and the unusual values on top (MAX_ROUTINE_CALLS_ALL). The tuples chosen keep build_tuples' order;
    tuples not made because an argument does not fit are kept, to be listed, and count against nothing. constants
    (`functions.build_tuples`): the tuples that pass one of these to its parameter, where none chosen does, come on top."""
    if mode != EFFECTS:
        return tuples
    made = [(k, t) for k, t in enumerate(tuples) if not t["tid"].startswith("n")]
    unfit = [t for t in tuples if t["tid"].startswith("n")]
    base = [(k, t) for k, t in made if not t.get("source")]
    derived = [(k, t) for k, t in made if t.get("source")]
    chosen = functions.in_turns(base, key=lambda kt: functions.origin_of(kt[1]))[:MAX_EFFECT_CALLS] + derived

    def key(i: int, v: Any) -> tuple:
        return i, json.dumps(v, sort_keys=True)
    passed = {key(i, v) for _, t in chosen for i, v in enumerate(t["values"])} if constants else set()
    for i, v in constants or []:
        more = next(((k, t) for k, t in base if key(i, t["values"][i]) == key(i, v)), None) if key(i, v) not in passed else None
        if more is not None:
            chosen.append((more[0], dict(more[1], source=functions.SOURCE_CONSTANT)))
            passed |= {key(j, x) for j, x in enumerate(more[1]["values"])}
    return [t for _, t in sorted(chosen, key=lambda kt: kt[0])] + unfit


def compare_routine(run: Run, rp: RPair, tuples: dict, rules: Any) -> dict:
    """Call a routine pair with its tuples, twice on each side, and judge it (see the module text)."""
    t0 = time.time()
    chosen = choose_tuples(tuples["tuples"], rp.mode, tuples.get("constants"))
    calls: list[dict] = []
    for tp in chosen:
        c = {"tid": tp["tid"], "origin": tp["origin"], "values": tp["values"], "note": tp.get("note", ""),
             "values_from": functions.origin_of(tp)}
        nf = functions.fit_problems(run.src, run.tgt, rp.fp, tp["values"], call_path(rp)) \
            if functions.both_hold(tp["values"]) \
            else [{"side": "source", "index": 0, "parameter": "", "value": None, "why": functions.NUMBER_TOO_LONG}]
        if nf:
            c.update(outcome=functions.NOT_FIT, not_fit=nf, source={"not_called": "an argument does not fit its "
                                                                    "parameter"},
                     target={"not_called": "an argument does not fit its parameter"}, source_sql="", target_sql="")
        calls.append(c)
    runs: dict[tuple, Captured] = {}
    todo = [c for c in calls if c.get("outcome") != functions.NOT_FIT]
    if rp.stopper is None:
        rp.stopper = timeouts.Stopper("%s %s" % (rp.kind, rp.name), run.timeout_s)
    stop = rp.stopper
    constant = functions.ConstantTime(chosen)
    # made in turns over the sources of their values, listed in the tuples' order
    order = constant.last(functions.in_turns(todo))
    for pass_ in (1, 2):
        if pass_ == 2 and todo and not stop.stopped:
            time.sleep(PASS_GAP_S)
        for c in order:
            if constant.over(c) if pass_ == 1 else c["tid"] in constant.left:
                continue
            for side in ("source", "target"):
                if pass_ == 2 and (c["tid"], side, 1) not in runs:
                    continue  # not made the first time: the routine was stopped
                if pass_ == 2 and (runs[(c["tid"], side, 1)].outcome.get("kind") == "limit" or
                                   runs[(c["tid"], side, 1)].outcome.get("lost_connection")):
                    continue
                if stop.stopped:  # its calls kept running out of time: no further call (`timeouts`)
                    if pass_ == 2:
                        stop.repeats_not_made += 1
                    continue
                if functions.refused(run.src, run.tgt):  # a read-only side refused a write: no further call on
                    continue  # either side; the runner leaves the routine out ("writes data")
                began = time.time()
                runs[(c["tid"], side, pass_)] = run.call(rp, side, c["values"], "%s %s(%s)" % (
                    rp.kind, rp.name, _values_label(c["values"])))
                constant.add(c, side, time.time() - began if pass_ == 1 else 0)
                stop.see(runs[(c["tid"], side, pass_)].outcome)
    todo, calls = [c for c in todo if c["tid"] not in constant.left], [c for c in calls if c["tid"] not in constant.left]
    aside = set_aside(rp, todo, runs, run)
    for c in todo:
        _judge_call(rp, c, runs, aside, run, rules)
    rec = _record(rp, run, tuples)
    rec["by_nature"] = _aside_record(aside)
    rec["runs"] = sum(1 for _ in runs)
    rec["calls_made"] = len(runs)  # statements sent, as for functions and triggers: one per side and pass
    stopped = stop.record(sum(c.get("outcome") == timeouts.NOT_MADE for c in calls))
    left = functions.constants_not_tried(tuples.get("constants") or [], [p.name for p in rp.fp.src.params], calls)
    if stopped:
        rec[timeouts.FIELD] = stopped
    elif left:
        rec["constants_not_tried"] = left
    _verdict(rec, rp, calls, t0, rules)
    return rec


# ---------------------------------------------------------------- what is compared in a run

def _out_value(outputs: dict, name: str) -> dict | None:
    return outputs.get(name)


def facets(rp: RPair, cp: Captured, side: str, run: Run) -> dict:
    """What one run did, for comparison: {"out": {label: value dict}, "rows": {label: (columns, rows)},
    "tables": {table name: {"columns", "inserted", "updated", "deleted"}}}."""
    out, rows, many = {}, {}, {}
    o = cp.outcome.get("outputs") or {}
    for label, sn, tn in rp.outputs:
        name = sn if side == "source" else tn
        x = _column_of_row(o, name) if name.startswith("column:") else o.get(name)
        if x is None:
            continue
        if "rows" in x:
            rows[label] = (x.get("columns") or [], x.get("rows") or [])
            if x.get("too_many"):  # more than MAX_CALL_ROWS rows: none kept (`Engine.run_rows_rolled_back`)
                many[label] = x["too_many"]
        elif "error" in x:
            out[label] = {"value": {"error": x["error"]}, "type": "text"}
        else:
            out[label] = x
    tabs = {}
    for k, ch in cp.changes.items():
        tabs[run.table_names(side, k)] = {"columns": ch.columns, "inserted": ch.inserted, "deleted": ch.deleted,
                                         "updated": [a for _, a in ch.updated], "before": [b for b, _ in ch.updated],
                                         "by_key": ch.by_key}
    return {"out": out, "rows": rows, "tables": tabs, "too_many": many}


def _observed(f: dict) -> bool:
    """A run's facets (what is by nature set aside) show something besides whether it raised an error: an OUT value
    or a result, returned rows (or more rows than are read), or a row it changed in a table."""
    return bool(f["out"]) or bool(f["rows"]) or bool(f.get("too_many")) or any(
        t[op] for t in f["tables"].values() for op in ("inserted", "updated", "deleted"))


def state_text(rec: dict) -> str:
    """The package variables a routine sets, per side: 'source PKG.G_DOC; target pkg.g_doc', or ''."""
    w = rec.get("package_state_written") or {}
    return "; ".join("%s %s" % (side, ", ".join(w[side])) for side in ("source", "target") if w.get(side))


def _rows_count(f: dict, label: str) -> str:
    """A side's number of rows for one returned set: 'more than 100000 rows' or '25 rows'."""
    n = f.get("too_many", {}).get(label)
    return more_rows_text(n) if n else "%d rows" % len(f["rows"].get(label, ([], []))[1])


def rows_log_text(rec: dict) -> str:
    """The end of a routine's verbose log line: ' too_many_rows=2 calls (both sides more than 100000 rows)' and
    ' more_rows_one_side=1 calls', or ''."""
    s = ""
    f = rec.get(TOO_MANY_FIELD)
    if f:
        s += " too_many_rows=%d calls (both sides %s)" % (f["calls"], more_rows_text(f["max_rows"]))
    one = sum(any(d.get("what") == "the number of returned rows" for d in c.get("differences") or [])
              for c in rec.get("calls") or [])
    if one:
        s += " more_rows_one_side=%d calls" % one
    return s


def over_on_both(rp: RPair, a: Captured, b: Captured, run: Run) -> list[str]:
    """The returned sets that both sides' runs returned more than MAX_CALL_ROWS rows of: not compared."""
    fa, fb = facets(rp, a, "source", run), facets(rp, b, "target", run)
    return sorted(set(fa["too_many"]) & set(fb["too_many"]))


def _column_of_row(o: dict, spec: str) -> dict | None:
    """The value of one column of the one row a target function returned (`port_shapes`, outs_are_columns): spec is
    'column:NAME:POSITION'; the column is found by its name (without prefixes such as p_), else by its position. Not
    row: NULL, as an OUT parameter left unassigned; more than one: a value that says how many rows came back (a
    difference against the source's OUT value)."""
    _, col, pos = spec.split(":", 2)
    if "rows" in o:
        cols, rows = o["rows"].get("columns") or [], o["rows"].get("rows") or []
        if not rows:  # no row: every column NULL, as OUT parameters left unassigned
            return {"value": None, "type": "text"}
        if len(rows) != 1:
            return {"value": "(%d rows returned, not one)" % len(rows), "type": "text"}
        names = [c[0].lower() for c in cols]
        i = names.index(col) if col in names else next((k for k, n in enumerate(names) if _stem(n) == _stem(col)),
                                                        int(pos))
        return {"value": rows[0][i], "type": cols[i][1]} if i < len(cols) else None
    keys = [k for k in o if k not in ("return",)]
    k = col if col in o else next((x for x in keys if _stem(x) == _stem(col)), keys[int(pos)] if int(pos) < len(keys)
                                  else None)
    return o.get(k) if k is not None else None


def _ops_rows(t: dict) -> dict:
    return {"inserted": t["inserted"], "updated": t["updated"], "deleted": t["deleted"]}


def set_aside(rp: RPair, calls: list, runs: dict, run: Run) -> dict:
    """What is by nature for this routine: {"out": {labels}, "rows": {(label, column)}, "columns": {(table,
    column)}, "why": {item: why}}, from the texts and catalogs and from the two runs of every call on each side."""
    aside: dict = {"out": set(), "rows": set(), "columns": set(), "why": {}}
    for side, s in (("source", rp.src), ("target", rp.tgt)):
        for k, cols in s.nature.items():
            if k == "":
                for c in cols:
                    for label, sn, tn in rp.outputs:
                        if c == (sn if side == "source" else tn):
                            aside["out"].add(label)
                            aside["why"].setdefault(("out", label), "the %s's text feeds it from a clock, a random "
                                                    "value or a sequence" % side)
                continue
            tname = run.table_names(side, k)
            for c in cols:
                aside["columns"].add((tname, c.lower()))
                aside["why"].setdefault(("col", tname, c.lower()), "on the %s, a clock, a random value, a sequence or "
                                        "an identity gives it (the texts or the column's default)" % side)
    for c in calls:
        for side in ("source", "target"):
            a, b = runs.get((c["tid"], side, 1)), runs.get((c["tid"], side, 2))
            if a is None or b is None or a.outcome.get("kind") != "value" or b.outcome.get("kind") != "value":
                continue
            fa, fb = facets(rp, a, side, run), facets(rp, b, side, run)
            for label in set(fa["out"]) | set(fb["out"]):
                x, y = fa["out"].get(label), fb["out"].get(label)
                if x is None or y is None or functions.same_value(x, y) != "same":
                    aside["out"].add(label)
                    aside["why"].setdefault(("out", label), "it changed between two runs of the same call on the "
                                            "%s" % side)
            for label in set(fa["rows"]) | set(fb["rows"]):
                ca, ra = fa["rows"].get(label, ([], []))
                cb, rb = fb["rows"].get(label, ([], []))
                if len(ra) != len(rb) or len(ca) != len(cb) or label in fa["too_many"] or label in fb["too_many"]:
                    continue  # another number of rows (or more than are read): not a column by nature
                for i in changing_columns(ra, rb, len(ca)):
                    aside["rows"].add((label, ca[i][0].lower()))
                    aside["why"].setdefault(("rows", label, ca[i][0].lower()), "it changed between two runs of the "
                                            "same call on the %s" % side)
            for tname in set(fa["tables"]) | set(fb["tables"]):
                ta, tb = fa["tables"].get(tname), fb["tables"].get(tname)
                if ta is None or tb is None:
                    continue
                cols = ta["columns"]
                for op in ("inserted", "updated", "deleted"):
                    ra, rb = ta[op], tb[op]
                    if len(ra) != len(rb) or not ra:
                        continue
                    for i in changing_columns(ra, rb, len(cols)):
                        aside["columns"].add((tname, cols[i][0].lower()))
                        aside["why"].setdefault(("col", tname, cols[i][0].lower()), "it changed between two runs of "
                                                "the same call on the %s" % side)
    return aside


def _aside_record(aside: dict) -> dict:
    out = {"outputs": sorted(aside["out"]), "returned_columns": ["%s.%s" % x for x in sorted(aside["rows"])],
           "columns": ["%s.%s" % x for x in sorted(aside["columns"])]}
    out["why"] = {(".".join(k[1:]) if k[0] != "out" else k[1]): v for k, v in sorted(aside["why"].items(),
                                                                                    key=lambda kv: str(kv[0]))}
    return out


def _repeatable(rp: RPair, a: Captured | None, b: Captured | None, side: str, run: Run, aside: dict) -> bool:
    """The two runs of a call on one side agree once what is by nature is set aside."""
    if a is None or b is None:
        return True  # a limit on the first run: not run again (or the routine was stopped, `timeouts`)
    if "limit" in (a.outcome.get("kind"), b.outcome.get("kind")):
        return True  # a limit is never a result: not a sign that the call's effects change
    if a.outcome.get("kind") != b.outcome.get("kind"):
        return False
    if a.outcome.get("kind") != "value":
        return True
    fa, fb = _project(facets(rp, a, side, run), aside), _project(facets(rp, b, side, run), aside)
    return _digest(fa) == _digest(fb)


def _project(f: dict, aside: dict) -> dict:
    """A run's facets with what is by nature removed: values set aside, columns dropped from returned and changed
    rows."""
    out = {"out": {k: v for k, v in f["out"].items() if k not in aside["out"]}, "rows": {}, "tables": {},
           "too_many": dict(f.get("too_many") or {})}
    for label, (cols, rows) in f["rows"].items():
        keep = [i for i, c in enumerate(cols) if (label, c[0].lower()) not in aside["rows"]]
        out["rows"][label] = ([cols[i] for i in keep], [[r[i] for i in keep] for r in rows])
    for tname, t in f["tables"].items():
        keep = [i for i, c in enumerate(t["columns"]) if (tname, c[0].lower()) not in aside["columns"]]
        proj = {"columns": [t["columns"][i] for i in keep]}
        for op in ("inserted", "updated", "deleted"):
            proj[op] = [[r[i] for i in keep] for r in t[op]]
        out["tables"][tname] = proj
    return out


def _digest(f: dict) -> str:
    def canon_rows(rows: list) -> list:
        return sorted(row_key([normalize(v) for v in r]) for r in rows)
    d = {"out": {k: normalize(v.get("value")) for k, v in sorted(f["out"].items())},
         "rows": {k: [[c[0].lower() for c in cols], canon_rows(rows)] for k, (cols, rows) in sorted(f["rows"].items())},
         "tables": {k: {op: canon_rows(t[op]) for op in ("inserted", "updated", "deleted")}
                    for k, t in sorted(f["tables"].items()) if any(t[op] for op in ("inserted", "updated", "deleted"))}}
    if f.get("too_many"):
        d["too_many"] = dict(sorted(f["too_many"].items()))
    return hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def _summary(rp: RPair, cp: Captured, side: str, run: Run, aside: dict) -> Any:
    """A run as the list of calls shows it and the fingerprint reads it: an error, or the values compared, the
    numbers of rows returned and changed, and a digest of everything compared."""
    k = cp.outcome.get("kind")
    if k == "error":
        return {"error": cp.outcome.get("error", "")}
    if k == "limit":
        return {"error": "limit: %s" % cp.outcome.get("limit", "")}
    f = _project(facets(rp, cp, side, run), aside)
    out: dict = {}
    for label, v in sorted(f["out"].items()):
        out[label] = lengths.short(v.get("value"))
    for label, (_, rows) in sorted(f["rows"].items()):
        out["%s (rows)" % label] = more_rows_text(f["too_many"][label]) if label in f["too_many"] else len(rows)
    ch = {t: {op: len(x[op]) for op in ("inserted", "updated", "deleted") if x[op]} for t, x in
          sorted(f["tables"].items()) if any(x[op] for op in ("inserted", "updated", "deleted"))}
    if ch:
        out["changed rows"] = ch
    out["digest"] = _digest(f)
    return out


def _compare_runs(rp: RPair, a: Captured, b: Captured, run: Run, aside: dict, rules: Any) -> tuple[list, list, dict]:
    """The differences between the source's run a and the target's run b: (strict differences, differences under
    the rules, value pairs per rule that agree only under it)."""
    fa, fb = _project(facets(rp, a, "source", run), aside), _project(facets(rp, b, "target", run), aside)
    strict, loose = [], []
    counts: collections.Counter = collections.Counter()
    for label in sorted(set(fa["out"]) | set(fb["out"])):
        x, y = fa["out"].get(label), fb["out"].get(label)
        if x is None or y is None:
            d = {"what": "an output on one side only", "name": label, "source": (x or {}).get("value"),
                 "target": (y or {}).get("value")}
            strict.append(d)
            loose.append(d)
            continue
        sv = functions.same_value(x, y)
        if sv == "same":
            continue
        d = {"what": "OUT value" if label != "return" else "the returned value", "name": label,
             "source": x.get("value"), "target": y.get("value")}
        if sv == "not_comparable":
            d["what"] += " (of enum types whose labels differ: %s)" % not_comparable_text(
                label, x.get("type"), y.get("type")) if enum_labels_differ(x.get("type"), y.get("type")) else \
                " (of types that cannot hold the same value)"
        strict.append(d)
        r = tolerance.call_rule(dict(x, kind="value"), dict(y, kind="value"), rules) if rules is not None and \
            rules.active and sv == "differs" else ""
        if r:
            counts[r] += 1
        else:
            loose.append(d)
    for label in sorted(set(fa["rows"]) | set(fb["rows"])):
        ca, ra = fa["rows"].get(label, ([], []))
        cb, rb = fb["rows"].get(label, ([], []))
        if label in fa["too_many"] or label in fb["too_many"]:
            if label in fa["too_many"] and label in fb["too_many"]:
                continue  # both more than are read: not compared (`over_on_both`, outcome TOO_MANY_ROWS)
            d = {"what": "the number of returned rows", "name": label, "source": _rows_count(fa, label),
                 "target": _rows_count(fb, label)}  # one side more than MAX_CALL_ROWS: a difference in the count
            strict.append(d)
            loose.append(d)
            continue
        s_, l_, n_ = _rows_diff(ca, ra, cb, rb, rules, {"what": "returned rows", "name": label})
        strict += s_
        loose += l_
        counts.update(n_)
    for tname in sorted(set(fa["tables"]) | set(fb["tables"])):
        ta, tb = fa["tables"].get(tname), fb["tables"].get(tname)
        if ta is None or tb is None:
            only, t, side = ("source", ta, "source") if tb is None else ("target", tb, "target")
            d = {"what": "a table written on the %s only" % side, "table": tname,
                 "rows": {op: len(t[op]) for op in ("inserted", "updated", "deleted")},
                 "example": _first_change(t)}
            strict.append(d)
            loose.append(d)
            continue
        names_a = [c[0].lower() for c in ta["columns"]]
        names_b = [c[0].lower() for c in tb["columns"]]
        common = [n for n in names_a if n in names_b]
        ca = [("change", "text")] + [ta["columns"][names_a.index(n)] for n in common]
        cb = [("change", "text")] + [tb["columns"][names_b.index(n)] for n in common]

        def rows_of(t: dict, names: list) -> list:
            idx = [names.index(n) for n in common]
            return [[op] + [r[i] for i in idx] for op in ("inserted", "updated", "deleted") for r in t[op]]
        s_, l_, n_ = _rows_diff(ca, rows_of(ta, names_a), cb, rows_of(tb, names_b), rules,
                                {"what": "changed rows", "table": tname})
        strict += s_
        loose += l_
        counts.update(n_)
    return strict, loose, dict(counts)


def _first_change(t: dict) -> dict:
    cols = [c[0] for c in t["columns"]]
    for op in ("inserted", "updated", "deleted"):
        if t[op]:
            return {"change": op, "row": dict(zip(cols, t[op][0]))}
    return {}


def _rows_diff(ca: list, ra: list, cb: list, rb: list, rules: Any, base: dict) -> tuple[list, list, dict]:
    """Two sets of rows compared as a view's rows are (multisets; values across types; the float tolerance), then
    under the rules: (strict differences, differences under the rules, counts per rule)."""
    if not ra and not rb:
        return [], [], {}
    cmp = compare_results(ca, ra, cb, rb)
    labels = [x for x in cmp.not_comparable if enum_labels_differ(x[1], x[2])]
    if labels:  # two enums of one name with other labels (PostgreSQL on both sides): a difference of its own
        d = dict(base, columns=[c[0] for c in ca], rows=[len(ra), len(rb)], differing_columns=[x[0] for x in labels],
                 only_source=[], only_target=[],
                 shape="enum types whose labels differ: %s" % ", ".join(not_comparable_text(*x) for x in labels))
        return [d], [d], {}
    if cmp.values_equal and len(ca) == len(cb):
        return [], [], {}
    names = [c[0] for c in ca]
    d = dict(base, columns=names, rows=[len(ra), len(rb)], differing_columns=cmp.differing_columns,
             only_source=sorted(cmp.only_source, key=row_key)[:3], only_target=sorted(cmp.only_target,
                                                                                    key=row_key)[:3])
    if len(ca) != len(cb):
        d["shape"] = "columns: source %d, target %d" % (len(ca), len(cb))
        return [d], [d], {}
    pairs = []
    from .compare import pair_rows
    idx = [i for i, n in enumerate(names) if n in cmp.differing_columns]
    for a, b in pair_rows(cmp.only_source, cmp.only_target, idx, 3):
        pairs.append({"source": a, "target": b, "columns": [names[i] for i in idx if a[i] != b[i]]})
    if pairs:
        d["pairs"] = pairs
    if rules is None or not rules.active or not (cmp.only_source and cmp.only_target):
        return [d], [d], {}
    fams = tolerance.column_families(ca, cb)
    rest_s, rest_t, matched = tolerance.match_rows(cmp.only_source, cmp.only_target, fams, rules)
    counts = tolerance.count_rules(matched, fams, rules)
    if not rest_s and not rest_t:
        return [d], [], dict(counts)
    d2 = dict(d, only_source=sorted(rest_s, key=row_key)[:3], only_target=sorted(rest_t, key=row_key)[:3],
              differing_columns=tolerance.differing_columns(rest_s, rest_t, names, fams, rules))
    return [d], [d2], dict(counts)


def _judge_call(rp: RPair, c: dict, runs: dict, aside: dict, run: Run, rules: Any) -> None:
    s1, t1 = runs.get((c["tid"], "source", 1)), runs.get((c["tid"], "target", 1))
    s2, t2 = runs.get((c["tid"], "source", 2)), runs.get((c["tid"], "target", 2))
    for cp in (s1, t1, s2, t2):  # a run made again after the server closed the connection: said in the call's note
        n = cp.outcome.get("first_try_lost") if cp is not None else ""
        if n and n not in (c.get("note") or ""):
            c["note"] = (c["note"] + "; " if c.get("note") else "") + n
    if s1 is None and t1 is None:  # never made: the routine's calls kept running out of time (`timeouts`)
        c.update(outcome=timeouts.NOT_MADE, source={"not_called": timeouts.NOT_CALLED},
                 target={"not_called": timeouts.NOT_CALLED}, source_sql="", target_sql="")
        return
    if s1 is None or t1 is None:  # one side made (it ran out of time), the other not: the routine was stopped
        made = s1 or t1
        c["source_sql"], c["target_sql"] = (s1.statement if s1 else ""), (t1.statement if t1 else "")
        c["source"] = _summary(rp, s1, "source", run, aside) if s1 else {"not_called": timeouts.NOT_CALLED}
        c["target"] = _summary(rp, t1, "target", run, aside) if t1 else {"not_called": timeouts.NOT_CALLED}
        c["outcome"] = "limit"
        c["_timed_out"] = timeouts.ran_out_of_time(made.outcome)
        return
    c["source_sql"], c["target_sql"] = s1.statement, t1.statement
    c["source"], c["target"] = _summary(rp, s1, "source", run, aside), _summary(rp, t1, "target", run, aside)
    ks, kt = s1.outcome.get("kind"), t1.outcome.get("kind")
    c["_timed_out"] = timeouts.ran_out_of_time(s1.outcome) or timeouts.ran_out_of_time(t1.outcome)
    unstable = [side for side, a, b in (("source", s1, s2), ("target", t1, t2))
                if not _repeatable(rp, a, b, side, run, aside)]
    if unstable:
        c["unstable"] = unstable
    if ks == "limit" or kt == "limit":
        c["outcome"] = "limit"
    elif ks == "error" and kt == "error":
        c["outcome"] = "error_both"
        why = functions.sqlstates_differ(getattr(run, "src", None), getattr(run, "tgt", None), s1.outcome.get("error", ""), t1.outcome.get("error", ""))
        if why:  # upgrade mode: both failed, with different SQLSTATEs (the messages are not compared)
            c["outcome"] = "differs"
            c["differences"] = [{"what": "a different SQLSTATE", "name": why,
                                 "source": str(s1.outcome.get("error", ""))[:300],
                                 "target": str(t1.outcome.get("error", ""))[:300]}]
    elif ks == "error":
        c["outcome"] = "error_source"
    elif kt == "error":
        c["outcome"] = "error_target"
    else:
        strict, loose, counts = _compare_runs(rp, s1, t1, run, aside, rules)
        c["outcome"] = "differs" if strict else "same"
        # something other than "no error" was compared: a changed row, an OUT value, a result or rows (H1)
        c["_observed"] = _observed(_project(facets(rp, s1, "source", run), aside)) or \
            _observed(_project(facets(rp, t1, "target", run), aside))
        both_over = over_on_both(rp, s1, t1, run)
        if both_over:
            c["too_many_rows"] = "both sides returned %s (%s): not compared" % (
                more_rows_text(MAX_CALL_ROWS), ", ".join(both_over))
            if not strict:
                c["outcome"] = TOO_MANY_ROWS
        if strict:
            c["differences"] = strict[:MAX_SHOWN]
            if len(strict) > MAX_SHOWN:
                c["more_differences"] = len(strict) - MAX_SHOWN
        if strict and not loose:
            c["agrees_under"] = ", ".join(sorted(counts)) or "the rules in force"
        if counts:
            c["agree_counts"] = counts
    if unstable and c["outcome"] in ("error_source", "error_target"):
        side = "source" if c["outcome"] == "error_source" else "target"
        other = "target" if side == "source" else "source"
        mine = [runs.get((c["tid"], side, p)) for p in (1, 2)]
        theirs = [runs.get((c["tid"], other, p)) for p in (1, 2)]
        if all(x is not None and x.outcome.get("kind") == "error" for x in mine) and \
                all(x is not None and x.outcome.get("kind") == "value" for x in theirs):
            c["stable_difference"] = "error on the " + side


def _record(rp: RPair, run: Run, tuples: dict) -> dict:
    s, t = rp.src, rp.tgt
    rec: dict[str, Any] = {
        "kind": rp.kind, "source": s.fn.qualified, "target": t.fn.qualified, "compared_by": rp.mode,
        "params": [[p.name, p.type, p.mode] for p in s.params], "target_params": [[p.name, p.type, p.mode]
                                                                                for p in t.params],
        "returns": [s.returns or ("rows" if s.rows else ""), t.returns or ("rows" if t.rows else "")],
        "outputs_compared": [[a, b, c] for a, b, c in rp.outputs],
        "data_from": tuples.get("data_from", ""), "notes": list(rp.notes) + list(tuples.get("notes", []))}
    if rp.mode == EFFECTS:
        rec["tables_written"] = {"source": ["%s.%s" % (x.schema, x.name) for x in s.tables],
                                 "target": ["%s.%s" % (x.schema, x.name) for x in t.tables]}
    if rp.pairing_note:
        rec["pairing_note"] = rp.pairing_note
    if rp.package:
        rec["package"], rec["paired_by"] = rp.package, rp.paired_by
    if rp.state:
        rec["package_state"] = rp.state
    if rp.state_written:  # what the routine sets that is not compared (H1): named per side
        rec["package_state_written"] = rp.state_written
    if rp.state_read:  # what it reads that only another routine sets (J3)
        rec["package_state_read"] = rp.state_read
    if rp.volatile:
        rec["variable_by_nature"] = rp.clock_note or clock.NOTE
    return rec


def _verdict(rec: dict, rp: RPair, calls: list, t0: float, rules: Any) -> None:
    """The verdict from the calls, strictly and (with rules in force) under the rules."""
    effects = rp.mode == EFFECTS
    timeout_s = rp.stopper.timeout_s if rp.stopper is not None else 0
    same_v, diff_v = (NO_DIFFERENCE, DIFFERENT_EFFECTS) if effects else (NO_DIFFERENCE, DIFFERENT)

    def reading(cs: list) -> dict:
        out: dict[str, Any] = {}
        counted = [c for c in cs if not c.get("unstable") or c.get("stable_difference")]
        unstable = [c for c in cs if c.get("unstable")]
        differ = [c for c in counted if c["outcome"] == "differs"]
        one = [c for c in counted if c["outcome"] in ("error_source", "error_target")]
        same = [c for c in counted if c["outcome"] == "same"]
        both = [c for c in counted if c["outcome"] == "error_both"]
        out["ways"] = []
        if differ:
            out["ways"].append({"way": "different effects" if effects else "changed value", "calls": len(differ)})
        if one:
            out["ways"].append({"way": "error on one side", "calls": len(one)})
        out["evidence"] = {"differing_calls": [_shown(c) for c in differ[:3]],
                           "one_sided_errors": [_shown(c) for c in one[:3]]}
        only_empty = ""
        not_equal = differ + one
        if not_equal and all(any(v == "" for v in c["values"]) for c in not_equal):
            # as for functions: in the calls made, every call not in agreement passes an empty string (H4)
            out["differs_only_with_empty_string"] = True
            only_empty = "; %s ('')" % functions.EMPTY_ONLY
            null_on = rec.get("empty_string_is_null_on") or []
            if len(null_on) == 1:
                only_empty += ", which the %s reads as NULL: the routine received NULL there and '' on the %s" % (
                    null_on[0], "target" if null_on[0] == "source" else "source")
        if not_equal and all(functions.at_number_edges(c) for c in not_equal):
            # in the calls made, every call not in agreement passes a number at the edges of the number types (L2)
            out["differs_only_at_number_edges"] = True
            only_empty += "; %s" % functions.EDGES_ONLY
        tail = ""
        if unstable:
            tail = "; %s not repeatable on one side (two runs of the same call differ otherwise than in what is " \
                   "set aside), not counted" % functions.calls_text(
                       len([c for c in unstable if not c.get("stable_difference")]))
        aside = rec.get("by_nature") or {}
        named = aside.get("outputs", []) + aside.get("returned_columns", []) + aside.get("columns", [])
        if named:
            tail += "; set aside as values that differ by nature: %s" % ", ".join(named[:12])
        over = [c for c in cs if c["outcome"] == TOO_MANY_ROWS]
        if over:
            tail += "; %d more not compared: both sides returned %s" % (len(over), more_rows_text(MAX_CALL_ROWS))
        tail += timeouts.not_made_text(rec)
        vars_ = state_text(rec)
        if vars_:  # what it sets in package variables is not compared (H1 c)
            tail += "; the package variables it sets are not compared (%s)" % vars_
        tail += functions.state_read_text(rec)
        nf = sum(c["outcome"] == functions.NOT_FIT for c in cs)
        if nf:  # calls not made: not among the calls counted in the reason
            tail += "; %d more %s not made: an argument does not fit its parameter" % (nf, "was" if nf == 1 else
                                                                                      "were")
        edges_aside = sum(c["outcome"] == tolerance.EDGES_ASIDE for c in cs)
        if edges_aside:  # set aside under the rule number_edges_set_aside: not among the calls counted either
            tail += functions.edges_aside_text(edges_aside)
        # the calls made: neither those not made because an argument does not fit nor those not made after the stop
        listed = [c for c in cs if c["outcome"] not in (timeouts.NOT_MADE, functions.NOT_FIT, tolerance.EDGES_ASIDE)]
        if differ:
            what = collections.Counter(d["what"] for c in differ for d in c.get("differences", []))
            out.update(verdict=diff_v, reason="%d of %d calls differ (%s)%s%s%s" % (
                len(differ), len(listed), ", ".join("%s %d" % kv for kv in sorted(what.items())),
                ("; %s fail%s on one side only" % (functions.n_more(len(one)), "s" if len(one) == 1 else "")) if one
                else "", only_empty, tail))
        elif one:
            c = one[0]
            side = "source" if c["outcome"] == "error_source" else "target"
            out.update(verdict=ERROR1, reason="%s on one side only; e.g. the %s: %s%s%s" % (
                functions.fail_text(len(one)), side, str((c[side] or {}).get("error", ""))[:200], only_empty, tail))
        elif unstable and not same and not both:
            out.update(verdict=UNDEFINED, reason="every call made gave another result when made again on the same "
                       "side%s" % tail)
        elif same and not any(c.get("_observed") for c in same):
            # nothing but errors was compared: no agreement of effects is claimed for what was not observed (H1 b)
            nl = sum(c["outcome"] == "limit" for c in cs)
            out.update(verdict=NO_ERROR_ONE_SIDE, n=len(same) + len(both), reason="%s, none raised an error on one "
                       "side only (%d raised one on both sides); only errors were compared: no call changed a row or "
                       "handed back a value or rows on either side%s%s" % (
                           functions.calls_text(len(same) + len(both)), len(both),
                           ("; %s reached a limit and %s not counted" % (functions.n_more(nl), functions.is_are(nl)))
                           if nl else "", tail))
        elif same:
            nl = sum(c["outcome"] == "limit" for c in cs)
            out.update(verdict=same_v, n=len(same) + len(both), reason="%s: %d %s, %d raised an error on both "
                       "sides%s%s" % (
                           functions.calls_text(len(same) + len(both)), len(same),
                           "with no difference found in their effects" if effects else
                           "with the same results on both sides",
                           len(both),
                           ("; %s reached a limit and %s not counted" % (functions.n_more(nl), functions.is_are(nl)))
                           if nl else "", tail))
        elif unstable:
            out.update(verdict=UNDEFINED, reason="the calls that ran on both sides gave another result when made "
                       "again%s" % tail)
        else:
            limits = [c for c in cs if c["outcome"] == "limit"]
            timed = [c for c in limits if c.get("_timed_out")]
            if over and not both:
                why = "every call that could be compared returned %s on both sides, more than the tool reads of a " \
                      "call: not compared" % more_rows_text(MAX_CALL_ROWS)
                tail = tail.replace("; %d more not compared: both sides returned %s" % (
                    len(over), more_rows_text(MAX_CALL_ROWS)), "")
            elif both:
                why = functions.both_failed_text([(str((c.get("source") or {}).get("error", "")),
                                                   str((c.get("target") or {}).get("error", ""))) for c in both],
                                                 rp.kind)
            elif timed and (rec.get(timeouts.FIELD) or len(timed) == len(limits)):
                # no call could be compared: the calls ran out of time (and, once stopped, the others were not made)
                why = timeouts.cannot_tell_reason(rec, len(timed), timeout_s)
                if len(timed) < len(limits):
                    why += "; %d more reached another limit" % (len(limits) - len(timed))
                tail = tail.replace(timeouts.not_made_text(rec), "")  # said already
            elif limits:
                why = "a limit was reached on every call"
            elif edges_aside:
                why = "every call that could be judged was set aside under the rule %s" % tolerance.EDGES
            elif nf:
                why = "no call was made: every argument tuple holds a value that does not fit a parameter"
                tail = tail.replace("; %d more %s not made: an argument does not fit its parameter" % (
                    nf, "was" if nf == 1 else "were"), "")  # said already
            else:
                why = "no call was made"
            out.update(verdict=CANNOT, reason=why + tail)
        out["verdict_text"] = text(out["verdict"], out.get("n", 0))
        found = [c for c in counted if c["outcome"] in fingerprint.FOUND]
        if out["verdict"] in DIFFERS:
            out["fingerprint"] = fingerprint.of_calls([_shown(c) for c in found])
        return out

    rec["calls"] = [_shown(c) for c in calls]
    rec["outcomes"] = dict(collections.Counter(c["outcome"] for c in calls))
    rec["calls_by_origin"] = dict(collections.Counter(c["values_from"] for c in calls
                                                      if c["outcome"] not in (functions.NOT_FIT, timeouts.NOT_MADE)))
    over = sum(c["outcome"] == TOO_MANY_ROWS for c in calls)
    rec.pop(TOO_MANY_FIELD, None)
    if over:  # in the style of calls_set_aside: how many, and why
        rec[TOO_MANY_FIELD] = {"calls": over, "max_rows": MAX_CALL_ROWS,
                               "why": "both sides returned %s, more than the tool reads of one call: not compared" %
                                      more_rows_text(MAX_CALL_ROWS)}
    vars_ = state_text(rec)
    if vars_ and not any(n.startswith("package variables set, not compared") for n in rec.get("notes", [])):
        rec.setdefault("notes", []).append("package variables set, not compared: " + vars_)
    rd = functions.state_read_text(rec)
    if rd and not any(n.startswith("it reads package variables that another routine sets") for n in
                      rec.get("notes", [])):
        rec.setdefault("notes", []).append(rd[2:])
    # arguments the port's parameters cannot be given (calls not made, not_fit), as for functions (H3)
    narrowed = functions.narrowing(rp.fp, calls) if rp.fp is not None else []
    rec.pop("narrowed", None)
    if narrowed:
        rec["narrowed"] = narrowed
    rec["notes"] = [n for n in rec.get("notes", []) if not n.startswith("does not fit: ")] + [
        "does not fit: " + x["note"] for x in narrowed]
    null_sides = [side for side, sd in (("source", rp.src), ("target", rp.tgt)) if sd.engine == "oracle"]
    if null_sides:
        rec["empty_string_is_null_on"] = null_sides
    strict = reading(calls)
    for f in functions.FLAGS:
        rec.pop(f, None)
    for k, v in strict.items():
        rec[k] = v
    rec["seconds"] = round(time.time() - t0, 2)
    tolerance.mark_strict(rec)
    for f in functions.FLAGS:
        if strict.get(f):
            rec["strict"][f] = True
    if rules is None or not rules.active:
        return
    loose_reading(rec, calls, strict, rules, reading)


def loose_reading(rec: dict, calls: list, strict: dict, rules: Any, reading: Callable[[list], dict],
                  noun: str = "call") -> None:
    """The reading under the rules in force of a routine compared by its effects, outputs or rows, or of a table and
    event (`triggers`): a call whose values agree only under a rule counts as the same; under number_edges_set_aside a
    call not in agreement that passes a number at the edges of the number types is set aside. The record's flags
    belong to that reading."""
    aside = functions.edges_set_aside(calls, rules, {i for i, c in enumerate(calls) if c.get("agrees_under")})
    under = [dict(c, outcome="same") if c.get("agrees_under") else dict(c, outcome=tolerance.EDGES_ASIDE)
             if i in aside else c for i, c in enumerate(calls)]
    counts: collections.Counter = collections.Counter()
    for c in calls:
        counts.update(c.get("agree_counts") or {})
    if aside:
        counts[tolerance.EDGES] = len(aside)
        for i in aside:
            if i < len(rec.get("calls", [])):
                rec["calls"][i]["set_aside_under"] = tolerance.EDGES
    loose = reading(under)
    if loose["verdict"] == strict["verdict"] and not any(c.get("agrees_under") for c in calls) and not aside:
        tolerance.apply_reading(rec, None, counts, rules)
    else:
        tolerance.apply_reading(rec, loose, counts, rules)
        for f in functions.FLAGS:  # the record's flags belong to the reading under the rules
            if loose.get(f):
                rec[f] = True
            else:
                rec.pop(f, None)
    for f in functions.FLAGS:  # the strict reading's flags, kept under "strict" (apply_reading rebuilds it)
        if strict.get(f):
            rec["strict"][f] = True


def _shown(c: dict) -> dict:
    """A call as the reports show it; a long text in short form ('a' x 32767, `lengths.short`)."""
    out = {k: c[k] for k in ("tid", "origin", "values_from", "values", "source_sql", "target_sql", "source", "target",
                             "outcome") if k in c}
    if "values" in out:
        out["values"] = [lengths.short(v) for v in out["values"]]
    for k in ("source_sql", "target_sql"):
        if k in out:
            out[k] = lengths.short_sql(out[k])
    if c.get("not_fit"):
        out["not_fit"] = [dict(x, value=lengths.short(x.get("value"))) for x in c["not_fit"]]
    for k in ("differences", "more_differences", "agrees_under", "unstable", "stable_difference", "note",
              "too_many_rows"):
        if c.get(k):
            out[k] = c[k]
    return out


__all__ = ["select", "Run", "compare_routine", "Plan", "RPair", "map_params", "plan_outputs", "TransactionEscaped"]
