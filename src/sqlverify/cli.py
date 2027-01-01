"""The command line: `sqlverify --source URL --target URL --out DIR`.

Exit codes: 0 nothing differs that is not accepted (under the tolerance rules in force); 1 something differs
(DIFFERENT, SHAPE or ERROR ON ONE SIDE) and no entry of the acceptance file accepts it (with --exit-on-new: and it is
new or changed since the previous report); 2 the run could not be made (a connection failed, an argument or a file
is wrong, one and the same database on both sides, an unexpected error) or it compared nothing: without
--source-is-a-copy and --target-is-a-copy only the catalogs are read, nothing is compared, and the exit code is 2."""
from __future__ import annotations

import argparse
import difflib
import logging
import os
import re
import shlex
import sys
import traceback
import urllib.parse
from typing import Any, NoReturn

from . import __version__, acceptance, history, naming, report, signoff
from .endpoint import check_time_zone, holds_password, parse
from .runner import COPY_MEANS, CannotRun, Settings, run

EFFECTS_MAX_ROWS = 100_000
OBJECTS = ("views", "functions", "procedures", "triggers")


class Parser(argparse.ArgumentParser):
    """An ArgumentParser whose messages never show what was typed, but an option of its own: a password typed in the
    wrong place, or behind a misspelled option, would be on the screen and in the logs of whatever ran the tool. An
    option is written in full: a short form (--source-password for --source-password-env) is not guessed."""
    _GIVEN = re.compile(r"""(invalid choice: |invalid [\w.]+ value: |ignored explicit argument )"""
                        r"""(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")""")

    def parse_args(self, args: Any = None, namespace: Any = None) -> Any:  # type: ignore[override]
        given = [str(x) for x in (sys.argv[1:] if args is None else args)]
        a, unknown = self.parse_known_args(given, namespace)
        if unknown:
            told, at = [], 0
            for x in unknown:
                at = given.index(x, at) + 1 if x in given[at:] else at
                name = x.split("=")[0]
                near = difflib.get_close_matches(name, list(self._option_string_actions), 1, 0.75) \
                    if x.startswith("--") else []
                # the name as typed only when it is an option with letters left out: with letters added it may hold more
                rest = iter(near[0] if near else "")
                shown = name if near and all(ch in rest for ch in name) else "argument number %d" % at
                told.append("%s (no option; %s is one)" % (shown, near[0]) if near else shown)
            self.error("unrecognized arguments: %s (what else was typed is not shown; options are written in full)" %
                       ", ".join(told))
        return a

    def error(self, message: str) -> NoReturn:
        super().error(self._GIVEN.sub(r"\1(value not shown)", message))


def refuse_passwords(a: argparse.Namespace) -> None:
    """A password in the value of any option but --source and --target is refused before anything is done: the values
    of the options are printed, stored in the reports and used as file names. Raises ValueError."""
    for name, value in vars(a).items():
        for v in value if isinstance(value, list) else [value]:
            if name not in ("source", "target") and isinstance(v, str) and holds_password(v):
                raise ValueError("the value of --%s looks like it holds a password; passwords are read from the "
                                 "environment only (--source-password-env, --target-password-env); nothing was run" %
                                 name.replace("_", "-"))


# the words that the messages of the databases and of this tool are made of: a password that is one of them is taken
# out only where a password stands
_MESSAGE_WORDS = frozenset((
    "access account address admin and argument authentication available cannot catalog class client closed column "
    "connect connection could database default denied dba error exist expected failed failure fatal file found from "
    "host internal invalid line listener localhost locked login logon main message method missing module name network "
    "none not object open option oracle parameter password permission port postgres postgresql privilege protocol "
    "public read refused request required return role root schema scott secret server service session source sql "
    "sqlverify statement string support sys system table target test the time timeout type unknown url user username "
    "value version view was with write").split())


def without_passwords(text: str, a: argparse.Namespace) -> str:
    """A message or a trace with the run's passwords taken out, whoever wrote it (a driver, a library). A password is
    cut out where a password stands (USER:PASSWORD@, USER/PASSWORD@, password=...) and wherever else it stands (one of
    letters only: as a word of its own); but not there when it is also the name of the user, host, database or schema, or an ordinary word
    of a message: taking that out would garble the message and tell what the password is."""
    known = {os.environ.get(x, "") for x in (a.source_password_env, a.target_password_env)}
    names = set(_MESSAGE_WORDS)
    for url in (a.source, a.target):
        text = text.replace(url, "(URL not shown)")
        rest = url.split("://", 1)[-1]
        m = re.search(r":([^@]*)@", rest)
        known |= {m.group(1), urllib.parse.unquote(m.group(1))} if m else set()
        names |= {x.lower() for x in re.split(r"[/@?=,&:]", re.sub(r":[^@]*@", "@", rest)) if x}
    for p in sorted(known - {""}, key=len, reverse=True):
        x = re.escape(p)
        text = re.sub(r"(?i)((?:password|passwd|pwd)\s*[=:]\s*['\"]?)%s(?!\w)" % x, r"\1(password not shown)", text)
        text = re.sub(r"(?<=[:/])%s(?=@)" % x, "(password not shown)", text)
        if len(p) > 2 and p.lower() not in names:
            text = re.sub(r"(?<!\w)%s(?!\w)" % x if p.isalpha() else x, "(password not shown)", text)
    return text


def build_parser() -> argparse.ArgumentParser:
    ap = Parser(
        prog="sqlverify", allow_abbrev=False, description="Run the views and functions that exist under the same name in two databases "
        "on both, over the same rows, and report one verdict per object. Without --source-is-a-copy and "
        "--target-is-a-copy only the catalogs of both are read, and the report says what would be compared.")
    ap.add_argument("--source", required=True, help="the database migrated from, e.g. oracle://USER@HOST:1521/SERVICE")
    ap.add_argument("--target", required=True, help="the database migrated to, e.g. postgresql://USER@HOST:5432/DB")
    ap.add_argument("--source-password-env", default="SQLVERIFY_SOURCE_PASSWORD",
                    help="environment variable holding the source password (default %(default)s)")
    ap.add_argument("--target-password-env", default="SQLVERIFY_TARGET_PASSWORD",
                    help="environment variable holding the target password (default %(default)s)")
    ap.add_argument("--out", required=True, help="folder for report.md and report.json (created if missing)")
    ap.add_argument("--source-is-a-copy", action="store_true", help="state that the source is a copy: " + COPY_MEANS +
                    ". Without this and --target-is-a-copy only the catalogs are read: no view, no function, no row "
                    "of a table; nothing is compared (exit code 2)")
    ap.add_argument("--target-is-a-copy", action="store_true", help="state that the target is a copy, in the same "
                    "sense: " + COPY_MEANS)
    ap.add_argument("--objects", default=None, help="views, functions, procedures, triggers: what to compare (default "
                    "views,functions; with --compare-effects also procedures and triggers)")
    ap.add_argument("--copy-rows", action="store_true",
                    help="first copy every table's rows from the source into the target (PostgreSQL target only; "
                         "the target tables are emptied first); needs --source-is-a-copy and --target-is-a-copy")
    ap.add_argument("--only", action="append", default=[], metavar="REGEX", help="compare only objects whose name "
                    "matches (repeatable)")
    ap.add_argument("--exclude", action="append", default=[], metavar="REGEX", help="leave out objects whose name "
                    "matches (repeatable)")
    ap.add_argument("--call-timeout", type=int, default=30, help="seconds per call of a function or procedure, and "
                    "per trigger statement (default %(default)s)")
    ap.add_argument("--statement-timeout", type=int, default=120,
                    help="seconds per view read (default %(default)s)")
    ap.add_argument("--plan-only", action="store_true", help="connect, read both catalogs, pair the objects and "
                    "make sure of the rows (copying them with --copy-rows); compare nothing and call nothing")
    ap.add_argument("--mapping", default=None, metavar="FILE", help="a TOML file of names that differ between the "
                    "two sides: [schemas], [tables], [views], [functions], [package_functions] (see the README)")
    ap.add_argument("--package-naming", default="auto", choices=("auto",) + tuple(naming.CONVENTIONS),
                    help="how the target names an Oracle package's functions: schema (package.function), dollar "
                         "(package$function), underscore (package_function), double-underscore (package__function); "
                         "auto (default) detects it per package from the target")
    ap.add_argument("--time-zone", default="UTC", metavar="ZONE",
                    help="the session time zone set on both sides before anything is read or called: UTC "
                         "(default), an offset such as +05:30, or a region name such as Europe/Paris")
    so = ap.add_argument_group("sign-off (see the README: Accepting differences and signing off)")
    so.add_argument("--accept", default=None, metavar="FILE", help="an acceptance file (TOML): accepted "
                    "differences ([[accept]], each with a reason and who accepted it) and tolerance rules ([rules])")
    so.add_argument("--previous", default=None, metavar="REPORT", help="the report.json of an earlier run: the "
                    "report gains the section Since the last run (NEW, FIXED, CHANGED, ...)")
    so.add_argument("--exit-on-new", action="store_true", help="exit code 1 only for differences that are new or "
                    "changed since the previous report (--previous or --recheck) and not accepted")
    so.add_argument("--recheck", default=None, metavar="REPORT", help="run only the objects that were not in "
                    "agreement in the report.json given; it is also the previous report unless --previous names one")
    so.add_argument("--write-acceptance", default=None, metavar="FILE", help="after the run, write an acceptance file "
                    "with one entry per difference not accepted, each with an empty reason (FILE must not exist)")
    fx = ap.add_argument_group("effects (off unless --compare-effects is given; see the README: Procedures and "
                               "functions that change data)")
    fx.add_argument("--compare-effects", action="store_true", help="also compare procedures, functions that change "
                    "data and triggers, by their effects: every call or statement runs on BOTH sides inside a "
                    "transaction that is rolled back; needs --source-is-a-copy and --target-is-a-copy")
    fx.add_argument("--effects-max-rows", type=int, default=None, metavar="N", help="tables of more than N rows are "
                    "not read before and after each call; the routines that write them are left out (default %d)" %
                    EFFECTS_MAX_ROWS)
    ap.add_argument("--verbose", "-v", action="store_true")
    ap.add_argument("--version", action="version", version="sqlverify " + __version__)
    mm = ap.add_argument_group("model mode (off unless --model-mode is given; see the README: What leaves the machine)")
    mm.add_argument("--model-mode", action="store_true", help="after the calls, give every function with no "
                    "difference so far to a proposer, run the calls it proposes (values only) and judge again")
    mm.add_argument("--proposer", choices=("files", "anthropic"), default=None,
                    help="files: the file exchange (an agent, a person or --proposer-command writes the proposal "
                         "files; default); anthropic: the Anthropic API with the key in the environment")
    mm.add_argument("--proposer-command", default=None, metavar="CMD", help="files: a command run in each round's "
                    "folder between writing the task files and reading the proposal files (its environment holds "
                    "SQLVERIFY_ROUND and SQLVERIFY_ROUND_DIR and not the database passwords)")
    mm.add_argument("--proposer-wait", type=int, default=None, metavar="SECONDS", help="files without a command: how "
                    "long to wait for the file DONE in each round's folder (default 3600); with a command: its time "
                    "limit")
    mm.add_argument("--proposer-name", default=None, help="files: the proposer's name, recorded with every call it "
                      "proposed (default 'file exchange')")
    mm.add_argument("--exchange-dir", default=None, help="folder of the task and proposal files (default "
                    "OUT/exchange)")
    mm.add_argument("--model", default=None, help="anthropic: the model (default claude-opus-5-5)")
    mm.add_argument("--model-effort", default=None, choices=("low", "medium", "high", "xhigh", "max"),
                    help="anthropic: the effort (default high)")
    mm.add_argument("--model-fallbacks", default=None, choices=("default", "none"),
                    help="anthropic: on a refusal, the API's server-side fallback to another model (default) or "
                         "none; the model that answered is recorded")
    mm.add_argument("--model-rounds", type=int, default=None, help="rounds per function, 1 or 2 (default 2)")
    mm.add_argument("--max-proposals", type=int, default=None, help="proposed calls per function over all rounds, "
                    "at most 60 (default 60)")
    mm.add_argument("--omit-outcome-values", action="store_true", help="leave the results' values out of the task "
                    "files (the outcomes stay)")
    return ap


MODEL_OPTIONS = ("proposer", "proposer_command", "proposer_wait", "proposer_name", "exchange_dir", "model",
                 "model_effort", "model_fallbacks", "model_rounds", "max_proposals")


def model_settings(a: argparse.Namespace) -> object | None:
    """ModelSettings from the options; None when the model mode is off. Raises ValueError when a model-mode option is
    given without --model-mode, or a value is out of range."""
    given = [o for o in MODEL_OPTIONS if getattr(a, o) is not None] + (["omit_outcome_values"] if
                                                                        a.omit_outcome_values else [])
    if not a.model_mode:
        if given:
            raise ValueError("--%s needs --model-mode" % given[0].replace("_", "-"))
        return None
    from .model_mode import ModelSettings, check_settings
    ms = ModelSettings(proposer=a.proposer or "files",
                       exchange_dir=a.exchange_dir or os.path.join(a.out, "exchange"),
                       command=a.proposer_command or "", proposer_name=a.proposer_name or "",
                       omit_outcome_values=a.omit_outcome_values,
                       password_envs=(a.source_password_env, a.target_password_env))
    for opt, attr in (("proposer_wait", "wait_s"), ("model", "model"), ("model_effort", "effort"),
                      ("model_fallbacks", "fallbacks"), ("model_rounds", "rounds"), ("max_proposals", "max_proposed")):
        if getattr(a, opt) is not None:
            setattr(ms, attr, getattr(a, opt))
    check_settings(ms)
    if ms.proposer == "anthropic":
        from . import proposer_api
        try:  # before any connection or request
            proposer_api.make_client()
        except proposer_api.NoKey as e:  # no key is set: stop at once (exit code 2)
            raise ValueError(str(e)) from e
        except Exception as e:  # no SDK, or the SDK could not be set up: the run cannot be made as asked
            raise ValueError("the Anthropic API proposer cannot start: %s" % e) from e
    return ms


def summary_line(res: dict, out: str) -> str:
    """The one line printed when a run ends: when objects were left out, first the headline of the sign-off summary
    with their number (`signoff.headline`). Objects that differ (the exit code) are counted apart from those
    undefined on this data and those that cannot be told. With --accept, how many of those that differ are accepted
    and how many objects agree only under a rule; with --previous or --recheck, the counts since the last run."""
    sm = res["summary"]
    so = ""
    if "accepted" in sm:
        so += "%d accepted, %d not accepted; " % (sm["accepted"], sm["differ_not_accepted"])
    if "agree_only_under_rules" in sm:
        so += "%d agree only under the rules; " % sm["agree_only_under_rules"]
    if res.get("since_last_run"):
        c = res["since_last_run"]["counts"]
        so += "since the last run: %d new, %d changed, %d fixed; " % (c["NEW"], c["CHANGED"], c["FIXED"])
    mm = ""
    if res.get("model_mode"):  # only with --model-mode
        m = res["model_mode"]
        mm = "model mode: %d functions to the proposer, %d proposed calls made, %d rejected, %d gained a " \
             "difference; " % (m["functions_sent"], m["proposed_made"], m["rejected"],
                               len(m["functions_gained_difference"]))
    head = signoff.headline(res) + ": " if res["left_out"] and res.get("signoff") else ""
    return ("sqlverify: %s%s compared; %d differ (%s); %s%d undefined on this data, %d cannot tell; "
            "%d left out; %sexit code %d; reports in %s" % (
                head,
                ", ".join("%d %ss" % (n, k) for k, n in sm["compared"].items()) or "nothing", sm["differ"],
                differ_detail(sm), so, sm.get("undefined", 0), sm.get("cannot_tell", 0),
                len(res["left_out"]), mm, res["exit_code"], out))


def differ_detail(sm: dict) -> str:
    """What follows the count of objects that differ, in the summary line and the report's Result: how many have a
    named cause, and, when not zero, how many differ only at the edges of the number types and only with an empty
    string (`summary.differ_only_at_number_edges`, `summary.differ_only_with_empty_string`)."""
    out = ["%d with a named cause" % sm.get("differ_with_cause", 0)]
    if sm.get("differ_only_at_number_edges"):
        out.append("%d only at number edges" % sm["differ_only_at_number_edges"])
    if sm.get("differ_only_with_empty_string"):
        out.append("%d only with an empty string" % sm["differ_only_with_empty_string"])
    return "; ".join(out)


def effects_door(a: argparse.Namespace) -> bool:
    """The door of phase 3: True only with --compare-effects and the statement that both sides are copies. What writes
    (--compare-effects, --copy-rows) without that statement, or --effects-max-rows without --compare-effects, is a
    usage error (exit code 2), before anything is connected to. Every other run without it reads the catalogs only:
    that is decided in one place, `runner.Settings.copies`."""
    missing = [o for o, given in (("--source-is-a-copy", a.source_is_a_copy), ("--target-is-a-copy", a.target_is_a_copy))
               if not given]
    for opt, given, does in (("--compare-effects", a.compare_effects, "calls routines that change data, on both sides "
                              "(each call in a transaction that is rolled back)"),
                             ("--copy-rows", a.copy_rows, "empties the target's tables, writes them, and reads the "
                              "source's")):
        if given and missing:
            raise ValueError("%s %s: give %s as well, to state that both databases are copies. A copy is %s; nothing "
                             "was run" % (opt, does, " and ".join(missing), COPY_MEANS))
    if a.effects_max_rows is not None:
        if not a.compare_effects:
            raise ValueError("--effects-max-rows is used only with --compare-effects")
        if a.effects_max_rows < 0:
            raise ValueError("--effects-max-rows takes a number of rows, 0 or more")
    return bool(a.compare_effects)


def go_on_command(argv: list[str], a: argparse.Namespace) -> str:
    """The command line given, with the statements that are missing: the line to go on with after a run that read the
    catalogs only. It is made after the URLs were read (`parse` refuses one that holds a password) and the other
    options' values were looked at (`refuse_passwords`)."""
    return "sqlverify " + shlex.join(argv + [o for o, given in (("--source-is-a-copy", a.source_is_a_copy),
                                                                ("--target-is-a-copy", a.target_is_a_copy))
                                             if not given])


def signoff_settings(a: argparse.Namespace) -> dict:
    """The sign-off options read and checked before any connection: {"acceptance", "previous", "recheck",
    "exit_on_new"}. Raises ValueError (exit code 2) on a usage error or a file that cannot be used."""
    if a.exit_on_new and not (a.previous or a.recheck):
        raise ValueError("--exit-on-new needs --previous or --recheck (the report to compare with)")
    if a.plan_only:
        used = [o for o, v in (("--previous", a.previous), ("--recheck", a.recheck), ("--exit-on-new", a.exit_on_new),
                               ("--write-acceptance", a.write_acceptance)) if v]
        if used:
            raise ValueError("%s cannot be used with --plan-only (it compares nothing)" % used[0])
    if a.write_acceptance:
        if os.path.exists(a.write_acceptance):
            raise ValueError("--write-acceptance %s: the file exists; give a new file name (an acceptance file is "
                             "never overwritten)" % a.write_acceptance)
        d = os.path.dirname(os.path.abspath(a.write_acceptance))
        if not os.path.isdir(d):
            raise ValueError("--write-acceptance %s: the folder %s does not exist" % (a.write_acceptance, d))
    acc = acceptance.load(a.accept) if a.accept else None
    recheck = history.load(a.recheck) if a.recheck else None
    previous = history.load(a.previous) if a.previous else recheck
    return {"acceptance": acc, "previous": previous, "recheck": recheck, "exit_on_new": a.exit_on_new}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    a = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        refuse_passwords(a)
        door = effects_door(a)
    except ValueError as e:
        print("sqlverify: %s" % e, file=sys.stderr)
        return 2
    default = "views,functions,procedures,triggers" if door else "views,functions"
    objects = tuple(x.strip() for x in (a.objects or default).split(",") if x.strip())
    if not objects or any(x not in OBJECTS for x in objects):
        print("sqlverify: --objects takes views, functions, procedures, triggers (one or more, separated by commas)",
              file=sys.stderr)
        return 2
    for x in ("procedures", "triggers"):
        if x in objects and not door:
            print("sqlverify: %s are compared only by their effects: --objects %s needs --compare-effects, "
                  "--source-is-a-copy and --target-is-a-copy" % (x, x), file=sys.stderr)
            return 2
    try:
        so = signoff_settings(a)
        src, tgt = parse(a.source, a.source_password_env), parse(a.target, a.target_password_env)
        s = Settings(objects=objects, copy_rows=a.copy_rows, only=a.only, exclude=a.exclude,
                     call_timeout_s=a.call_timeout, statement_timeout_s=a.statement_timeout, plan_only=a.plan_only,
                     model=model_settings(a), mapping=naming.load(a.mapping) if a.mapping else None,
                     package_naming=a.package_naming, time_zone=check_time_zone(a.time_zone), effects=door,
                     effects_max_rows=a.effects_max_rows if a.effects_max_rows is not None else EFFECTS_MAX_ROWS,
                     source_is_a_copy=a.source_is_a_copy, target_is_a_copy=a.target_is_a_copy,
                     command=go_on_command(argv, a), **so)
        res = run(src, tgt, s)
    except (CannotRun, ValueError) as e:
        print("sqlverify: could not run: %s" % without_passwords(str(e), a), file=sys.stderr)
        return 2
    except Exception as e:  # an unexpected fault: reported with its trace, exit code 2
        print("sqlverify: could not run (unexpected error): %s\n%s" % (
            without_passwords(str(e), a), without_passwords(traceback.format_exc(), a)), file=sys.stderr)
        return 2
    for e in (res.get("mapping") or {}).get("entries", []):  # an entry that matches nothing is never ignored
        if e["status"] != "applied":
            print("sqlverify: mapping file [%s] %s = %s: not applied: %s" % (e["section"], e["source"], e["target"],
                                                                          e["status"]), file=sys.stderr)
    for e in res.get("no_longer_fit", []):  # an entry that no longer fits is never applied silently
        print("sqlverify: acceptance file entry %d (object = %s) does not fit: %s: %s" % (
            e["entry"], e["object"], e["kind"], e["detail"]), file=sys.stderr)
    os.makedirs(a.out, exist_ok=True)
    report.write_json(res, os.path.join(a.out, "report.json"))
    md = report.markdown(res)
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(md)
    if res.get("plan_only"):
        print(md)
        return 0
    if res.get("catalogs_only"):
        print("\n".join(report.catalogs_only(res) + [""]))
        if a.write_acceptance:
            print("sqlverify: no acceptance file was written: nothing was compared")
        print(summary_line(res, a.out))
        return int(res["exit_code"])
    print(summary_line(res, a.out))
    if signoff.no_code(res):
        print("sqlverify: %s" % signoff.no_code(res))
    if a.write_acceptance:
        try:
            with open(a.write_acceptance, "x", encoding="utf-8") as f:
                f.write(signoff.template(res, s))
        except OSError as e:
            print("sqlverify: could not write the acceptance file %s: %s" % (a.write_acceptance, e), file=sys.stderr)
            return 2
        print("sqlverify: acceptance file written to %s; write a reason and who accepted it (by) in every entry "
              "before it is used" % a.write_acceptance)
    return int(res["exit_code"])
