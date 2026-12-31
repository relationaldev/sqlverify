"""Code a routine or a view reaches outside the application on a PostgreSQL source (upgrade mode): PostgreSQL-supplied
routines (schema pg_catalog), routines of extensions and of schemas that are not read, foreign tables, and the
statements that act outside the transaction. Default deny, in the style of `builtins` for Oracle: a routine or a view
is called or read only when everything it reaches is either the application's own readable code or on the lists
below of PostgreSQL-supplied routines known to change no data, to act nowhere outside the transaction and to leave
nothing behind its rollback.

Why: on a PostgreSQL source every call and every view read runs in a transaction declared READ ONLY and rolled back,
so the server itself refuses a write to a table. A read-only transaction still lets a routine take a value from a
sequence (nextval, setval), send a notification (NOTIFY, pg_notify), take a session-level advisory lock, sleep, set a
setting for the whole session, and call routines that act outside the transaction (pg_terminate_backend,
pg_cancel_backend, dblink, a foreign table of postgres_fdw, COPY ... PROGRAM, files and large objects of the
server). A routine or view whose text, or the text of an application routine it reaches (to any depth), holds any of
these, or calls a routine that is not on the lists, is left out and listed with the reason. It is never called.

The reasons that `sources.direct_reasons` already gives on every PostgreSQL side (a sequence; dblink, files of the
server, session-level advisory locks, actions on other sessions: `sources.OUTSIDE`) are not repeated here.

A call is a name followed by "(" in the text (comments removed, string literals emptied). A name that is a routine
of the schemas read is the application's own code (`sources.closure` follows it). A name that the source's catalog
holds as a routine of pg_catalog must be on PURE (or pass the test of CONDITIONAL); a routine of an extension or of a
schema that is not read is left out (its code is not read); a word of the grammar, a type's modifier, an alias, a
cursor is not a call; a name that is none of these and that the catalog does not show is left out as well, with that
name: the reader does not understand the place.

A PostgreSQL target (`Resolver(cat, target=True)`), whatever the source: a routine of a schema that is not read is left
out in the same way, so is one of PostgreSQL's or of an extension unless it is on PURE or declared to change nothing
(IMMUTABLE or STABLE); what a rolled-back transaction undoes (a setting, a notification, a large object) is allowed
there.

What runs without a call by its name (`base.Hidden`, read from the catalog by `PostgresEngine._hidden`): domains' checks
and defaults, casts, operators, operator classes and range types of the application, parameters' defaults, row
policies, views of schemas not read, and what the writing of a table runs. Each is judged as a routine is (`_runs`); a
text that may reach one that must not run is left out (`hidden_reasons`). The operators and casts of pg_catalog are
taken as harmless.
"""
from __future__ import annotations

import re
from typing import Any

from .sources import (ADDED, ANY_NAME, CHANGE, COPY, IDENT, NOT_READ, OUTSIDE, QUALIFIED, WRITTEN, _PG_CALL, _PG_IDENT,
                      Units, _closing, _search_path, _unq, clean, named_calls, sets_path, shortened, split_args, strip_comments, words)

# PostgreSQL-supplied routines (pg_catalog) known to change no data, to act nowhere outside the transaction and to
# leave nothing behind the rollback, by what they are for. Names absent from a server's version are harmless here.
PURE: dict[str, set[str]] = {
    "text": {"ascii", "bit_length", "btrim", "char_length", "character_length", "chr", "concat", "concat_ws",
             "convert", "convert_from", "convert_to", "decode", "encode", "format", "initcap", "left", "length",
             "lower", "lpad", "ltrim", "md5", "normalize", "octet_length", "overlay", "parse_ident", "position",
             "quote_ident", "quote_literal", "quote_nullable", "regexp_count", "regexp_instr", "regexp_like",
             "regexp_match", "regexp_matches", "regexp_replace", "regexp_split_to_array", "regexp_split_to_table",
             "regexp_substr", "repeat", "replace", "reverse", "right", "rpad", "rtrim", "split_part", "starts_with",
             "string_to_array", "string_to_table", "strpos", "substr", "substring", "to_ascii", "to_hex", "translate",
             "unistr", "upper", "casefold", "like_escape", "similar_escape", "similar_to_escape", "textlen",
             "textcat", "texteq", "sha224", "sha256", "sha384", "sha512", "crc32", "crc32c", "to_bin", "to_oct",
             "get_byte", "set_byte", "get_bit", "set_bit", "bit_count", "reverse", "hashtext", "hashtextextended"},
    "numbers": {"abs", "acos", "acosd", "acosh", "asin", "asind", "asinh", "atan", "atan2", "atan2d", "atand",
                "atanh", "cbrt", "ceil", "ceiling", "cos", "cosd", "cosh", "cot", "cotd", "degrees", "div", "erf",
                "erfc", "exp", "factorial", "floor", "gamma", "lgamma", "gcd", "lcm", "ln", "log", "log10",
                "min_scale", "mod", "pi", "power", "pow", "radians", "round", "scale", "sign", "sin", "sind", "sinh",
                "sqrt", "tan", "tand", "tanh", "trim_scale", "trunc", "width_bucket", "random", "random_normal",
                "numeric_inc", "int4pl", "int8pl", "float8pl"},
    "formatting": {"to_char", "to_date", "to_number", "to_timestamp"},
    "dates and times": {"age", "clock_timestamp", "date_add",
                        "date_bin", "date_part", "date_subtract", "date_trunc", "extract", "isfinite",
                        "justify_days", "justify_hours", "justify_interval", "make_date", "make_interval", "make_time", "make_timestamp", "make_timestamptz", "now",
                        "statement_timestamp", "timeofday", "timezone", "transaction_timestamp", "overlaps"},
    "conditions and comparison": {"num_nonnulls", "num_nulls"},
    "arrays": {"array_agg", "array_append", "array_cat", "array_dims", "array_fill", "array_length", "array_lower",
               "array_ndims", "array_position", "array_positions", "array_prepend", "array_remove", "array_replace",
               "array_reverse", "array_sample", "array_shuffle", "array_sort", "array_to_string", "array_upper",
               "cardinality", "trim_array", "unnest", "generate_subscripts", "array_to_json"},
    "json": {"json_agg", "json_agg_strict", "json_array_elements", "json_array_elements_text", "json_array_length",
             "json_build_array", "json_build_object", "json_each", "json_each_text", "json_extract_path",
             "json_extract_path_text", "json_object", "json_object_agg", "json_object_keys", "json_populate_record",
             "json_populate_recordset", "json_strip_nulls", "json_to_record",
             "json_to_recordset", "json_typeof", "jsonb_agg", "jsonb_agg_strict", "jsonb_array_elements",
             "jsonb_array_elements_text", "jsonb_array_length", "jsonb_build_array", "jsonb_build_object",
             "jsonb_concat", "jsonb_contained", "jsonb_contains", "jsonb_delete", "jsonb_delete_path", "jsonb_each",
             "jsonb_each_text", "jsonb_exists", "jsonb_extract_path", "jsonb_extract_path_text", "jsonb_insert",
             "jsonb_object", "jsonb_object_agg", "jsonb_object_keys", "jsonb_path_exists", "jsonb_path_match",
             "jsonb_path_query", "jsonb_path_query_array", "jsonb_path_query_first", "jsonb_populate_record",
             "jsonb_populate_recordset", "jsonb_pretty", "jsonb_set", "jsonb_set_lax", "jsonb_strip_nulls",
             "jsonb_to_record", "jsonb_to_recordset", "jsonb_typeof", "row_to_json", "to_json", "to_jsonb"},
    "aggregates": {"avg", "bit_and", "bit_or", "bit_xor", "bool_and", "bool_or", "count", "every", "max", "min",
                   "string_agg", "sum", "corr", "covar_pop", "covar_samp", "regr_avgx", "regr_avgy", "regr_count",
                   "regr_intercept", "regr_r2", "regr_slope", "regr_sxx", "regr_sxy", "regr_syy", "stddev",
                   "stddev_pop", "stddev_samp", "variance", "var_pop", "var_samp", "mode", "percentile_cont",
                   "percentile_disc", "any_value", "range_agg", "range_intersect_agg", "xmlagg"},
    "window functions": {"row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile", "lag", "lead",
                         "first_value", "last_value", "nth_value"},
    "sets": {"generate_series"},
    "ranges": {"lower", "upper", "isempty", "lower_inc", "upper_inc", "lower_inf", "upper_inf", "range_merge",
               "int4range", "int8range", "numrange", "tsrange", "tstzrange", "daterange", "multirange"},
    "identifiers and random values": {"gen_random_uuid", "uuidv4", "uuidv7", "uuid_extract_timestamp",
                                      "uuid_extract_version"},
    "session (read only)": {"current_database", "current_schema", "current_schemas", "current_user", "session_user",
                            "current_setting", "version", "pg_typeof", "format_type",
                            "pg_backend_pid", "inet_client_addr", "inet_server_addr", "pg_collation_for",
                            "current_query"},
    "full-text search": {"to_tsvector", "to_tsquery", "plainto_tsquery", "phraseto_tsquery", "websearch_to_tsquery",
                         "ts_rank", "ts_rank_cd", "ts_headline", "setweight", "strip", "numnode", "querytree",
                         "tsvector_to_array", "array_to_tsvector", "ts_delete", "ts_filter", "length"},
    "xml": {"xmlcomment", "xpath", "xpath_exists", "xml_is_well_formed", "xml_is_well_formed_document",
            "xml_is_well_formed_content", "xmltext"},
    "network addresses": {"abbrev", "broadcast", "family", "host", "hostmask", "masklen", "netmask", "network",
                          "set_masklen", "inet_merge", "inet_same_family"},
    "bytes and bits": {"sha224", "sha256", "sha384", "sha512", "md5", "encode", "decode", "substring", "length"},
    # the routines named after a built-in type: casts and the conversion of a value to the type
    "casts": {"bool", "bpchar", "bytea", "char", "cidr", "date", "float4", "float8", "int2",
              "int4", "int8", "interval", "macaddr", "macaddr8", "money", "name",
              "numeric", "oid", "text", "time", "timestamp", "timestamptz", "timetz", "varchar", "bit",
              "varbit", "xml", "regclass"},
    # questions to the catalog and the server's own data that read and change nothing (the routines of the
    # documented changes of PostgreSQL 17 and 18 among them: data/upgrade_causes.json)
    "inquiries (read only)": {"has_table_privilege", "has_column_privilege", "has_any_column_privilege",
                              "has_schema_privilege", "has_function_privilege", "has_database_privilege",
                              "has_sequence_privilege", "has_type_privilege", "has_language_privilege",
                              "has_largeobject_privilege", "pg_has_role", "pg_get_acl", "is_normalized",
                              "unicode_assigned", "unicode_version", "icu_unicode_version", "to_regtype",
                              "to_regtypemod", "to_regclass", "pg_basetype", "pg_walfile_name",
                              "pg_walfile_name_offset", "pg_column_toast_chunk_id"},
    # locks held to the end of the transaction, released by its rollback
    "transaction-level locks": {"pg_advisory_xact_lock", "pg_advisory_xact_lock_shared",
                                "pg_try_advisory_xact_lock", "pg_try_advisory_xact_lock_shared"},
}
PURE_NAMES: frozenset[str] = frozenset(n for names in PURE.values() for n in names)

# allowed under a condition the call's text must meet (else left out with the reason)
SLEEP_MAX_S = 1
CONDITIONAL = {
    "pg_sleep": "sleeps: allowed with a number of at most %d second written in the call" % SLEEP_MAX_S,
    "set_config": "sets a setting: allowed only with is_local written true (the setting ends with the transaction)",
}

# PostgreSQL-supplied routines off the lists whose reason is worth naming (any other is "not on the list")
NAMED: dict[str, str] = {}
for _n in ("pg_notify",):
    NAMED[_n] = "sends a notification (pg_notify), which acts outside the call"
for _n in ("pg_sleep_for", "pg_sleep_until"):
    NAMED[_n] = "sleeps (%s): a wait not bounded by a number of at most %d second" % (_n, SLEEP_MAX_S)
for _n in ("pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file", "pg_ls_logdir", "pg_ls_waldir",
           "pg_ls_tmpdir", "pg_ls_archive_statusdir", "pg_ls_logicalmapdir", "pg_ls_logicalsnapdir",
           "pg_ls_replslotdir", "pg_current_logfile"):
    NAMED[_n] = "reads the files of the server (%s), which act outside the call" % _n
for _n in ("lo_create", "lo_creat", "lo_unlink", "lo_open", "lo_close", "lo_put", "lo_get", "lo_from_bytea",
           "lo_truncate", "lo_truncate64", "lowrite", "loread", "lo_lseek", "lo_lseek64", "lo_tell", "lo_tell64"):
    NAMED[_n] = "a large object (%s), stored outside the tables read" % _n
for _n in ("txid_current", "pg_current_xact_id"):
    NAMED[_n] = "assigns a transaction id (%s), which a read-only transaction refuses" % _n
for _n in ("setseed",):
    NAMED[_n] = "sets the session's random seed (setseed), which the rollback does not undo"
for _n in ("pg_stat_reset", "pg_stat_reset_shared", "pg_stat_reset_single_table_counters",
           "pg_stat_reset_single_function_counters", "pg_stat_reset_slru", "pg_stat_reset_replication_slot",
           "pg_stat_reset_subscription_stats", "pg_stat_clear_snapshot"):
    NAMED[_n] = "resets the server's statistics (%s), which the rollback does not undo" % _n

# names `sources.direct_reasons` already reports on every PostgreSQL side (a sequence, sources.OUTSIDE)
_KNOWN_PATTERNS = [p for name, p in CHANGE if name == "a sequence"] + [p for _, p in OUTSIDE["postgres"]]


def _known(name: str) -> bool:
    return any(re.search(p, name + "(") for p in _KNOWN_PATTERNS)


# the words of PostgreSQL's grammar (pg_get_keywords(), PostgreSQL 18, every category) and of PL/pgSQL: before a "(", a
# name among them that is no routine of the database is grammar, not a call
KEYWORDS = frozenset((
    "abort absent absolute access action add admin after aggregate all also alter always analyse analyze and any array "
    "as asc asensitive assertion assignment asymmetric at atomic attach attribute authorization backward before begin "
    "between bigint binary bit boolean both breadth by cache call called cascade cascaded case cast catalog chain char "
    "character characteristics check checkpoint class close cluster coalesce collate collation column columns comment "
    "comments commit committed compression concurrently conditional configuration conflict connection constraint "
    "constraints content continue conversion copy cost create cross csv cube current current_catalog current_date "
    "current_role current_schema current_time current_timestamp current_user cursor cycle data database day deallocate "
    "dec decimal declare default defaults deferrable deferred definer delete delimiter delimiters depends depth desc "
    "detach dictionary disable discard distinct do document domain double drop each else empty enable encoding "
    "encrypted end enforced enum error escape event except exclude excluding exclusive execute exists explain "
    "expression extension external extract false family fetch filter finalize first float following for force foreign "
    "format forward freeze from full function functions generated global grant granted greatest group grouping groups "
    "handler having header hold hour identity if ilike immediate immutable implicit import in include including "
    "increment indent index indexes inherit inherits initially inline inner inout input insensitive insert instead int "
    "integer intersect interval into invoker is isnull isolation join json json_array json_arrayagg json_exists "
    "json_object json_objectagg json_query json_scalar json_serialize json_table json_value keep key keys label "
    "language large last lateral leading leakproof least left level like limit list listen load local localtime "
    "localtimestamp location lock locked logged mapping match matched materialized maxvalue merge merge_action method "
    "minute minvalue mode month move name names national natural nchar nested new next nfc nfd nfkc nfkd no none "
    "normalize normalized not nothing notify notnull nowait null nullif nulls numeric object objects of off offset oids "
    "old omit on only operator option options or order ordinality others out outer over overlaps overlay overriding "
    "owned owner parallel parameter parser partial partition passing password path period placing plan plans policy "
    "position preceding precision prepare prepared preserve primary prior privileges procedural procedure procedures "
    "program publication quote quotes range read real reassign recheck recursive ref references referencing refresh reindex "
    "relative release rename repeatable replace replica reset respect restart restrict return returning returns revoke "
    "right role rollback rollup routine routines row rows rule savepoint scalar schema schemas scroll search second "
    "security select sequence sequences serializable server session session_user set setof sets share show similar "
    "simple skip smallint snapshot some source split sql stable standalone start statement statistics stdin stdout "
    "storage stored strict string strip subscription substring support symmetric sysid system system_user table tables "
    "tablesample tablespace target temp template temporary text then ties time timestamp to trailing transaction "
    "transform treat trigger trim true truncate trusted type types uescape unbounded uncommitted unconditional "
    "unencrypted union unique unknown unlisten unlogged until update user using vacuum valid validate validator value "
    "values varchar variadic varying verbose version view views virtual volatile when where whitespace window with "
    "within without work wrapper write xml xmlattributes xmlconcat xmlelement xmlexists xmlforest xmlnamespaces "
    "xmlparse xmlpi xmlroot xmlserialize xmltable year yes zone "
    # PL/pgSQL
    "alias assert constant datatype debug detail diagnostics elseif elsif errcode exception exit foreach get hash hint "
    "info log loop message notice open perform query raise reverse rowtype slice sqlstate stacked warning while").split())
_BEFORE = re.compile(r'("|\)|(?:[\w$]|[^\x00-\x7f])+)\s*$')
_NOTIFY = re.compile(r"(?<![\w$])notify\s+[a-z_\"]")
# what a rolled-back transaction does not undo, among the PostgreSQL-supplied routines with a reason of their own
_NOT_UNDONE = re.compile(r"pg_stat_|setseed")
# volatile by the catalog, on no list for a source, and only reading: a target's routine may call them
_READS = frozenset("bernoulli currval lastval pg_blocking_pids pg_database_size pg_indexes_size pg_is_in_recovery "
                   "pg_partition_ancestors pg_partition_tree pg_relation_size pg_sequence_last_value pg_table_size "
                   "pg_tablespace_size pg_total_relation_size pg_xact_status system txid_status".split())
# routines declared to change nothing that run a query, or read a view or a type, which a text given to them names
_RUNS_TEXT = frozenset("query_to_xml query_to_xmlschema query_to_xml_and_xmlschema table_to_xml table_to_xml_and_xmlschema "
                       "schema_to_xml schema_to_xml_and_xmlschema database_to_xml database_to_xml_and_xmlschema ts_stat "
                       "ts_rewrite pg_input_is_valid pg_input_error_info domain_in domain_recv record_in record_recv "
                       "array_in array_recv range_in range_recv multirange_in multirange_recv crosstab crosstab2 crosstab3 "
                       "crosstab4 crosstab_hash connectby xpath_table".split())
# random values given by PostgreSQL's own extensions: volatile, and they change nothing (name: its extension)
_RANDOM = {"uuid_generate_v1": "uuid-ossp", "uuid_generate_v4": "uuid-ossp", "gen_salt": "pgcrypto",
           "gen_random_bytes": "pgcrypto", "normal_rand": "tablefunc"}
# a setting that prints numbers shorter for the tool too, or set_config with a name that is not one plain text
_DIGITS = re.compile(r"""(?i)extra_float_digits|(?<![\w$])set_config"?\s*\((?!\s*'[^'\\]*'\s*(?:::\s*(?:pg_catalog\s*\.\s*)?text\s*)?,)""")
_SYMBOLS = re.compile(r"[-+*/<>=~!@#%^&|`?]+")
_LEAD = re.compile(r"^(?:(?:begin|then|else|loop|declare|do|<<\s*\w+\s*>>)\s+)+")
_SESSION_SET = re.compile(r"^(?:set\s+(?!local\b|transaction\b|constraints\b)(?:session\s+)?[a-z_\"]|"
                          r"reset\s+[a-z_\"]|discard\s+[a-z]|load\s+'')")
STATEMENT_REASONS = {
    "notify": "sends a notification (NOTIFY), which acts outside the call",
    "copy": "COPY (to or from a file or a program of the server), which acts outside the call",
    "session": "sets the session's configuration (SET without LOCAL, RESET, DISCARD or LOAD), which outlives the call",
}


def count_allowed() -> int:
    """The number of PostgreSQL-supplied routine names on the lists (PURE), the conditional ones apart."""
    return len(PURE_NAMES)


class Resolver:
    """What a PostgreSQL text reaches outside the application. cat: the catalog of its side (`PostgresEngine.catalog`
    fills `outside_routines`, `steady_routines` and `foreign_tables`). target: a PostgreSQL target, or any side whose
    calls run in a transaction that may write (see the module text)."""

    def __init__(self, cat: Any, target: bool = False, proven: Any = None):
        self.target = target
        self.read = {s.lower() for s in (cat.schemas or [])}
        self.app = {f.name.lower() for f in cat.functions}
        self.known = getattr(cat, "outside_routines", None) is not None
        self.outside: dict[str, list[tuple[str, str]]] = getattr(cat, "outside_routines", None) or {}
        self.good = harmless_code(cat) if proven is None else proven
        self.steady: set = (getattr(cat, "steady_routines", None) or set()) | (self.good if target else set())
        self.foreign: dict[str, str] = getattr(cat, "foreign_tables", None) or {}
        self.cat = cat
        self._all_paths: list[str] | None = None
        self.may: set | None = getattr(cat, "path_schemas", None)  # where a name without a schema may be found; None: anywhere

    def reasons(self, text: str, path: list | None = None) -> list[str]:
        """Why a text must not be called, each once: by what it calls, and by what runs without a call by its name
        (`hidden_runs`). path: the schemas of its routine's own SET search_path: an unqualified name of the application
        may there be that of a schema that is not read."""
        return self.called(text, path) + hidden_reasons(self.cat, text)

    def of_routine(self, key: str, units: Units) -> list[str]:
        """Why a routine (its unit's key) must not be called, by the types of its parameters and its result and by its
        parameters' defaults: its text names none of them."""
        return ["runs code through %s: %s" % (h.what, why) for h, why in hidden_runs(self.cat)
                if any(units.key_of(n, s) == key for s, n in h.routines)]

    def on_write(self, table: tuple) -> list[str]:
        """Why a table must not be written: a default, a CHECK, an index, a rule or a column's type of it."""
        return ["runs code through %s: %s" % (h.what, why) for h, why in hidden_runs(self.cat)
                if table in h.tables or not h.when and not h.symbol and (h.always or table[1] in h.names)]

    def called(self, text: str, path: list | None = None) -> list[str]:
        """The reasons by what the text itself calls, reads and says."""
        c = clean(text, "postgres")
        # an unqualified name may be that of a schema not read, by the path of the session or of a routine (its own, or
        # that of one that calls it), and by any schema where a text sets the path itself
        self.path = [x for x in path or self._paths() if x not in self.read and x != "pg_catalog"] + ["pg_catalog"]
        out: list[str] = []
        if _DIGITS.search(strip_comments(text, "postgres")):
            out.append("may set extra_float_digits, under which a number is printed with fewer digits and a difference is not seen")
        if _NOTIFY.search(c) and not self.target:
            out.append(STATEMENT_REASONS["notify"])
        if re.search(COPY, c) and not self.target:  # on a target `sources.OUTSIDE` says it
            out.append(STATEMENT_REASONS["copy"])
        for st in c.split(";") if not self.target else []:
            st = _LEAD.sub("", st.strip())
            if _SESSION_SET.match(st):
                out.append(STATEMENT_REASONS["session"])
                break
        for m in _PG_CALL.finditer(c):
            qual, name = _unq(m.group(2) or m.group(1) or ""), _unq(m.group(3))
            why = self._call(qual, name, c, m)
            if why:
                out.append(why)
        for name, _, paren in named_calls(c, self._unread, self._as_field):
            if not paren:  # x.f for f(x)
                out.append(self._off_the_lists(name, self.outside[name]) + ": " + NOT_READ)
        named: set[str] = set()
        for w in re.findall(QUALIFIED, c) if self.foreign else []:
            parts = [_unq(x) for x in re.findall(ANY_NAME, w)]
            named |= set(parts) | {".".join(parts[i:i + 2]) for i in range(len(parts) - 1)}
        for key in sorted(named):
            hit = self.foreign.get(key)  # a bare name or schema.name (`PostgresEngine.catalog` holds both)
            if hit:
                out.append("reads or writes the foreign table %s, which reaches another server" % hit)
        out += self._other_case(text, c)
        seen: set = set()
        return [x for x in out if not (x in seen or seen.add(x))]

    def _paths(self) -> list[str]:
        """The schemas an unqualified name may be found in, but those read: public, those of every routine's own
        search_path, and all of them when a routine's text sets the path."""
        if self._all_paths is None:
            out = {"public", *self.cat.session_path} | {x for f in self.cat.functions for x in _search_path(f) or []}
            if any(sets_path(f.source) for f in self.cat.functions):
                out |= {s for hits in self.outside.values() for s, ext in hits if not ext}
            self._all_paths = sorted(out - {"pg_catalog"})
        return self._all_paths

    def _harmless(self, name: str) -> bool:
        """Whether no routine outside the application of this name may change anything (or there is none)."""
        return name not in _RUNS_TEXT and all(
            (s, name) in self.steady or _RANDOM.get(name) == e or (s, e) == ("pg_catalog", "") and name in _READS
            for s, e in self.outside.get(name, []))

    def _unread(self, name: str) -> bool:
        return name not in PURE_NAMES and not self._harmless(name) or bool(self._beside(name))

    def _beside(self, name: str) -> list[tuple[str, str]]:
        """The routines of this name that no one read and that an unqualified call may reach."""
        return [x for x in self.outside.get(name, []) if x == ("public", "") or not x[1] and x[0] in self.path[:-1] or
                x[1].endswith(WRITTEN) and (self.may is None or x[0] in self.may) and (x[0], name) not in self.good]

    def _as_field(self, name: str, row: bool) -> bool:
        """Whether x.name can be the call of a routine not read; row: x is a row for sure."""
        fields = [self.cat.outside_fields.get((s, name), "row") for s, _ in self.outside.get(name, [])]
        return "row" in fields or "value" in fields and not row

    def _other_case(self, text: str, c: str) -> list[str]:
        """The names of tables, views and schemas a text says (c: cleaned) that are, letter by letter, not those read."""
        if not self.cat.schemas_by_case and not self.cat.by_case:
            return []
        said = {x.replace('""', '"') for x in re.findall(r'"((?:[^"]|"")+)"', strip_comments(text, "postgres"))} | \
            set(re.findall(IDENT, re.sub(r'"(?:[^"]|"")*"', " ", c)))
        low = [s.lower() for s in self.cat.schemas]
        return ["names %s, and two tables or views differ in that name by upper and lower case only: %s" % (n, NOT_READ)
                for n in sorted(said) if self.cat.by_case.get(n.lower(), n) != n] + [
            "names the schema %s, and two schemas differ in that name by upper and lower case only: %s" % (n, NOT_READ)
                for n in sorted(said) if n.lower() in self.cat.schemas_by_case and (
                    n not in self.cat.schemas or low.count(n.lower()) > 1)]

    def _call(self, qual: str, name: str, c: str, m: re.Match) -> str:
        after = m.end()
        if name == "set_config" and not re.match(r"\s*''\s*(?:::\s*(?:pg_catalog\s*\.\s*)?text\s*)?,", c[after:]):
            return "calls set_config with a setting that is not written as one plain text: %s" % NOT_READ
        if name in _RUNS_TEXT and (name not in self.app or qual == "pg_catalog") and name in self.outside:
            return "calls %s, which runs the statement or reads the object that a text given to it names: %s" % (
                name, NOT_READ)
        added = [x for x in self.outside.get(name, []) if x[0] == ADDED] if qual in ("", "pg_catalog") else []
        if added:
            return "%s: %s" % (self._off_the_lists(name, added), NOT_READ)
        if _known(name):
            return ""
        if qual and qual != "pg_catalog":
            if qual in self.read:  # the application's own code (followed by sources.closure), a table's column list,
                own = [x for x in self.outside.get(name, []) if x[0] == qual and (  # or an extension's routine
                    name not in self.app or x[1].endswith(WRITTEN))]
                return self._outside(name, own) if own else ""
            hits = [x for x in self.outside.get(name, []) if x[0] == qual]
            if hits:
                return self._outside(name, hits)
            return self._unplaced(qual, name, c, m)
        if not qual and name in self.app:
            beside = self._beside(name)  # by a path that a routine which calls this one has set
            first = [x for x in self.outside.get(name, [])
                     if (x[0] in self.path or x[1].endswith(WRITTEN) and (x[0] in self.read or x in beside)) and not (
                         x[0] == "pg_catalog" and (name in PURE_NAMES or self._harmless(name)))]
            return self._outside(name, first) if first else ""
        own = self._beside(name)
        if own and not qual and (name in PURE_NAMES or name in CONDITIONAL):  # an overload that no one read
            return self._outside(name, own)
        if name in CONDITIONAL:
            return "" if self.target else self._conditional(name, c, after)
        if name in PURE_NAMES:
            return ""
        hits = self.outside.get(name, [])
        if qual == "pg_catalog":
            hits = [x for x in hits if x[0] == "pg_catalog"] or [("pg_catalog", "")]
        if not hits:
            return self._unplaced(qual, name, c, m)
        return self._outside(name, hits)

    def _unplaced(self, qual: str, name: str, c: str, m: re.Match) -> str:
        """A name before a "(" that is no routine of the database: '' for a word of the grammar, a table's or an alias's
        column list, a type's modifier, a common table expression, a cursor; else the reason it is not read."""
        raw = m.group(3)
        if not self.known or not raw.startswith('"') and name in KEYWORDS:
            return ""
        if not Units._pg_call_here(c, m.start(), name):
            return ""
        before = _BEFORE.search(c[max(0, m.start() - 200):m.start()])
        if before and (before.group(1) in ('"', ")") or before.group(1) not in KEYWORDS):
            return ""  # an alias (f(x) t(a, b)) or a declaration's type (v vector(3))
        if re.match(r"\s*as\b\s*(?:(?:not\s+)?materialized\s*)?\(", c[_closing(c, m.end()) + 1:]):
            return ""  # WITH q(a) AS (
        if re.search(r"(?<![\w$])%s\s+(?:no\s+scroll\s+|scroll\s+)?cursor\b" % re.escape(raw), c):
            return ""
        return "calls %s%s, which is no routine of the database that the catalog shows and no word this version knows: " \
               "%s" % (qual + "." if qual else "", name, NOT_READ)

    def _outside(self, name: str, hits: list[tuple[str, str]]) -> str:
        hits = [h for h in hits if _RANDOM.get(name) != h[1]]
        if not hits:
            return ""
        if self.target:
            if name in NAMED and not _NOT_UNDONE.match(name):
                return ""
            hits = [h for h in hits if (h[0], name) not in self.steady and not (h == ("pg_catalog", "") and
                                                                                name in _READS)]
            if not hits:
                return ""
        why = self._off_the_lists(name, hits)
        return why + ": " + NOT_READ if self.target else why

    def _off_the_lists(self, name: str, hits: list[tuple[str, str]]) -> str:
        if name in NAMED:
            return NAMED[name]
        cat = [h for h in hits if h[0] == "pg_catalog" and not h[1]]
        if cat:
            return "calls %s, a PostgreSQL-supplied routine that is not on the list of routines known to change no " \
                   "data and to act nowhere outside the call" % name
        ext = [h for h in hits if h[1]]
        if ext:
            return "calls %s of the extension %s, whose code is not read" % (name, ext[0][1])
        return "calls %s.%s, code of a schema that is not read" % (hits[0][0], name)

    def _conditional(self, name: str, c: str, after: int) -> str:
        args = split_args(c[after:_closing(c, after)])
        if name == "pg_sleep":
            try:
                if len(args) == 1 and float(args[0]) <= SLEEP_MAX_S:
                    return ""
            except ValueError:
                pass
            return "sleeps (pg_sleep) for more than %d second or for a time not written as a number" % SLEEP_MAX_S
        if name == "set_config":
            if len(args) == 3 and args[2].strip() == "true":
                return ""
            return "sets a setting for the whole session (set_config with is_local not written true), which " \
                   "outlives the call"
        return ""


def unit_reasons(cat: Any, target: bool = False) -> dict[str, list[str]]:
    """Unit key (`sources.Units`: the lower-case name, `schema.name` when two schemas hold the name) -> the reasons of
    its own text (`sources.closure` adds those of the units it calls)."""
    res = Resolver(cat, target)
    units = Units(cat, "postgres")
    return {n: res.reasons(src, units.paths.get(n)) + res.of_routine(n, units) for n, src in units.texts.items()}


def view_reasons(text: str, cat: Any, unit_closure: dict[str, list[str]], units: Units | None = None) -> list[str]:
    """Why a view of a PostgreSQL source must not be read: its own text (`sources.direct_reasons` and the lists
    above), and the application routines it calls (`sources.Units.calls`: in call position), with their reasons, to
    any depth (unit_closure). units: those of the catalog, when they are made once for many views."""
    from .sources import direct_reasons
    out = ["%s" % r for r in direct_reasons(text, "postgres")]
    out += [r for r in Resolver(cat).reasons(text) if r not in out]
    for w in sorted((units or Units(cat, "postgres")).calls(text)):
        if unit_closure.get(w):
            out.append("calls %s (%s)" % (w, shortened("; ".join(sorted(set(unit_closure[w]))), 200)))
    return out


# what a transaction that is rolled back does not undo, or what cannot be read
_WRITES = "writes data"
_STAYS = re.compile(r"a sequence|dynamic SQL|outside the call|unknown")


def _names_and_signs(text: str) -> tuple[set[str], list[str]]:
    """The names a text holds (lower case, without their quotes), alone and as schema.name, and its runs of operator
    signs."""
    named = words(text, "postgres")
    for w in re.findall(QUALIFIED, clean(text, "postgres")):
        parts = [_unq(x) for x in re.findall(ANY_NAME, w)] if "." in w else []
        named |= {".".join(parts[i:i + 2]) for i in range(len(parts) - 1)}
    return named, sorted(set(_SYMBOLS.findall(re.sub(r'"(?:[^"]|"")*"', " ", clean(text, "postgres")))))


def _reaches(h: Any, named: set[str], signs: list[str]) -> bool:
    """Whether a text of these names and signs may reach a place that runs code without a call by its name
    (`base.Hidden`)."""
    return h.when != "write" and (h.always or bool(h.names & named) or bool(h.symbol) and any(h.symbol in x for x in signs) and (
        not h.schema or bool({h.schema, h.schema.lower()} & named)))


def _runs(cat: Any) -> tuple[dict[str, str], list[tuple[Any, str]], dict[tuple, str]]:
    """Of the views (lower-case name), of the places that run code without a call by its name (`base.Hidden`) and of the
    materialized views (their refresh): those that move a sequence, act outside the call, run dynamic SQL or
    reach code that is not read, to any depth, through routines, views and other such places, with the reason. Kept with
    the catalog once found."""
    from .sources import direct_reasons
    if cat.runs_when_read is not None:
        return cat.runs_when_read
    views: dict[str, str] = {}
    for k, v in cat.views.items():
        if getattr(v, "kind", "view") == "view":
            views[k[1]] = views.get(k[1], "") + "\n" + (getattr(v, "text", "") or "")
    stored = {"stored %s.%s" % k: k for k, v in cat.views.items() if getattr(v, "kind", "") == "materialized view"}
    hidden = {"%d %s" % (i, h.what): h for i, h in enumerate(getattr(cat, "hidden", None) or [])}
    code = {"code %s.%s" % k: k for k in getattr(cat, "extension_code", None) or {}}
    if not views and not hidden and not stored and not code:
        cat.runs_when_read = ({}, [], {})
        return cat.runs_when_read
    units = Units(cat, "postgres")
    # a text that calls code of an extension reaches the text of it (`called`)
    res, within = (Resolver(cat, target=True, proven=set(code.values()) - x) for x in (cat.extension_volatile, set()))
    for h in hidden.values():
        if h.view and h.view[0] in ("pg_catalog", *res._paths()):
            h.names.add(h.view[1])
    texts = {**{"view " + n: t for n, t in views.items()}, **{n: h.text for n, h in hidden.items()},
             **{n: getattr(cat.views[k], "text", "") or "" for n, k in stored.items()}, **units.texts,
             **{n: cat.extension_code[k] for n, k in code.items()}}
    code_of: dict[str, list[str]] = {}
    for n, k in code.items():
        code_of.setdefault(k[1], []).append(n)
    shown = {n: h.what for n, h in hidden.items()}
    calls: dict[str, list[str]] = {}
    reached = {m: h for m, h in hidden.items() if h.when != "write"}
    by_name: dict[str, list[str]] = {}
    by_routine: dict[str, list[str]] = {}
    for m, h in reached.items():
        for w in h.names:
            by_name.setdefault(w, []).append(m)
        for sch, f in h.routines:
            by_routine.setdefault(units.key_of(f, sch), []).append(m)
    by_sign = [m for m, h in reached.items() if h.symbol or h.always]

    def called(n: str) -> list[str]:
        if n not in calls:
            t = texts[n]
            named, signs = _names_and_signs(t)
            places = [m for w in sorted(named & set(by_name)) for m in by_name[w]] + [
                m for m in by_sign if _reaches(hidden[m], named, signs)] + (by_routine.get(n, []) if n in units.texts else [])
            calls[n] = units.calls(t, n) + ["view " + w for w in sorted(named & set(views))] + [
                m for m in dict.fromkeys(places) if m != n] + [
                m for w in sorted(named & set(code_of)) for m in code_of[w] if m != n and (
                    res.may is None or code[m][0] in res.may or code[m][0] in named)]
        return calls[n]
    own: dict[str, list[str]] = {}

    def says(n: str) -> list[str]:
        if n not in own:
            t = texts[n]
            # an expression of the catalog is no statement: only what it calls counts
            by_text = [x for x in direct_reasons(t, "postgres")] if n not in hidden or hidden[n].body else \
                [x for x in direct_reasons(t, "postgres") if x == "a sequence" or "outside the call" in x]
            unread = hidden[n].not_read if n in hidden else units.not_read.get(n, "")
            if not unread and not t.strip() and (n.startswith(("view ", "stored ")) or n in hidden and hidden[n].view):
                unread = "its text could not be read: " + NOT_READ
            writes = ["%s (%s), and what that fires is not followed: %s" % (_WRITES, x, NOT_READ) for x in by_text if x in (
                "INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE", "DDL")]
            own[n] = sorted({x for x in by_text + writes + (within if n in code else res).called(t, units.paths.get(n)) + [unread]
                             if n in code and x or _STAYS.search(x)}, key=lambda x: (x == "a sequence", x))
        return own[n]

    def reasons(start: str, sequences: bool = True) -> list[str]:
        order, seen = [start], {start}
        for n in order:  # grows while it is read
            new = [m for m in dict.fromkeys(called(n)) if m not in seen]
            order += new
            seen.update(new)
        # of a trigger of a partition `effects.Reacher` follows what it writes
        body = start in hidden and hidden[start].body
        told = {n: [x for x in says(n) if not (body and x.startswith(_WRITES))] for n in order}
        # what must never run first: the text is cut, and `effects` tells it from a sequence
        return ["%s%s" % ("" if n == start else "calls %s: " % n if n not in shown else "through %s: " % shown[n],
                          "; ".join(told[n])) for n in sorted(order, key=lambda n: told[n] == ["a sequence"])
                if told[n] and (sequences or told[n] != ["a sequence"])]
    out: dict[str, str] = {}
    for v in sorted(views):
        rs = reasons("view " + v)
        if rs:
            out[v] = "reads the view %s, which runs code that must not run: %s" % (v, shortened("; ".join(rs), 300))
    for v in [v for v in views if cat.by_case.get(v) == ""]:
        out[v] = "reads the view %s, whose name another one has but for upper and lower case: %s" % (v, NOT_READ)
    places = []
    for n, h in hidden.items():
        # a table's default that takes a value of a sequence is ordinary: what is written is read as before
        rs = reasons(n, sequences=h.when != "write")
        if rs:
            places.append((h, shortened("; ".join(rs), 300)))
    refreshed = {k: shortened("; ".join(rs), 300) for n, k in stored.items() for rs in [reasons(n)] if rs}
    cat.runs_when_read = (out, places, refreshed)
    cat.harmless_code = {k for n, k in code.items() if k not in cat.extension_volatile and not reasons(n)}
    return cat.runs_when_read


def views_that_run(cat: Any) -> dict[str, str]:
    """The views (lower-case name) whose reading runs code that must not run, with the reason (`_runs`)."""
    return _runs(cat)[0]


def harmless_code(cat: Any) -> set[tuple]:
    """The routines (schema, name) of an extension that are written in SQL or PL/pgSQL and harmless by their texts (`_runs`)."""
    return cat.harmless_code if getattr(cat, "extension_code", None) and _runs(cat) else set()


def stored_that_run(cat: Any) -> dict[tuple, str]:
    """The materialized views (schema, name) whose refresh runs code that must not run, with the reason (`_runs`)."""
    return _runs(cat)[2]


def hidden_runs(cat: Any) -> list[tuple[Any, str]]:
    """The places that run code that must not run without a call by its name (`base.Hidden`), with the reason (`_runs`)."""
    return _runs(cat)[1]


def hidden_reasons(cat: Any, text: str) -> list[str]:
    """Why a text must not run, by the places it may reach that run code without a call by its name."""
    places = hidden_runs(cat)
    named, signs = _names_and_signs(text) if places else (set(), [])
    return ["runs code through %s: %s" % (h.what, why) for h, why in places if _reaches(h, named, signs)]


def table_runs(cat: Any, table: tuple) -> str:
    """Why a table must not be read by the tool itself: a row policy or a type's operator runs code that must not run."""
    return "; ".join("runs code through %s: %s" % (h.what, why) for h, why in hidden_runs(cat) if table in h.tables and
                     h.when == "read" or h.what.startswith("the operator") and (h.always or table[1] in h.names))


def reads_views(cat: Any, engine: str) -> dict[str, list[str]]:
    """Per unit of a PostgreSQL catalog (`sources.Units`): the views it names whose reading runs code that must not run
    (`views_that_run`); nothing for the other engines (an Oracle text: `builtins.Resolver`)."""
    from .sources import words
    bad = views_that_run(cat) if engine == "postgres" else {}
    if not bad:
        return {}
    return {n: [bad[w] for w in sorted(words(t, engine) & set(bad))] for n, t in Units(cat, engine).texts.items()}


__all__ = ["PURE", "PURE_NAMES", "CONDITIONAL", "NAMED", "Resolver", "unit_reasons", "view_reasons", "views_that_run",
           "reads_views", "count_allowed"]
