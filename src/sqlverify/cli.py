"""The command line: `sqlverify --source URL --target URL --out DIR`.

Exit codes: 0 nothing differs; 1 something differs (DIFFERENT, SHAPE or ERROR ON ONE SIDE); 2 the run could not be
made (a connection failed, an argument is wrong, an unexpected error)."""
from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback

from . import __version__, report
from .endpoint import parse
from .runner import CannotRun, Settings, run


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="sqlverify", description="Run the views and functions that exist under the same name in two databases "
        "on both, over the same rows, and report one verdict per object.")
    ap.add_argument("--source", required=True, help="the database migrated from, e.g. oracle://USER@HOST:1521/SERVICE")
    ap.add_argument("--target", required=True, help="the database migrated to, e.g. postgresql://USER@HOST:5432/DB")
    ap.add_argument("--source-password-env", default="SQLVERIFY_SOURCE_PASSWORD",
                    help="environment variable holding the source password (default %(default)s)")
    ap.add_argument("--target-password-env", default="SQLVERIFY_TARGET_PASSWORD",
                    help="environment variable holding the target password (default %(default)s)")
    ap.add_argument("--out", required=True, help="folder for report.md and report.json (created if missing)")
    ap.add_argument("--objects", default="views,functions", help="views, functions or both (default %(default)s)")
    ap.add_argument("--copy-rows", action="store_true",
                    help="first copy every table's rows from the source into the target (PostgreSQL target only; "
                         "the target tables are emptied first)")
    ap.add_argument("--only", action="append", default=[], metavar="REGEX", help="compare only objects whose name "
                    "matches (repeatable)")
    ap.add_argument("--exclude", action="append", default=[], metavar="REGEX", help="leave out objects whose name "
                    "matches (repeatable)")
    ap.add_argument("--call-timeout", type=int, default=30, help="seconds per function call (default %(default)s)")
    ap.add_argument("--statement-timeout", type=int, default=120,
                    help="seconds per view read (default %(default)s)")
    ap.add_argument("--plan-only", action="store_true", help="connect, read both catalogs, pair the objects and "
                    "make sure of the rows (copying them with --copy-rows); compare no view or function")
    ap.add_argument("--verbose", "-v", action="store_true")
    ap.add_argument("--version", action="version", version="sqlverify " + __version__)
    mm = ap.add_argument_group("model mode (off unless --model-mode is given; see the README: what leaves the machine)")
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
    """The one line printed when a run ends. Objects that differ (the exit code) are counted apart from those
    undefined on this data and those that cannot be told."""
    sm = res["summary"]
    mm = ""
    if res.get("model_mode"):  # only with --model-mode
        m = res["model_mode"]
        mm = "model mode: %d functions to the proposer, %d proposed calls made, %d rejected, %d gained a " \
             "difference; " % (m["functions_sent"], m["proposed_made"], m["rejected"],
                               len(m["functions_gained_difference"]))
    return ("sqlverify: %s compared; %d differ (%d with a named cause); %d undefined on this data, %d cannot tell; "
            "%d left out; %sexit code %d; reports in %s" % (
                ", ".join("%d %ss" % (n, k) for k, n in sm["compared"].items()) or "nothing", sm["differ"],
                sm.get("differ_with_cause", 0), sm.get("undefined", 0), sm.get("cannot_tell", 0),
                len(res["left_out"]), mm, res["exit_code"], out))


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")
    objects = tuple(x.strip() for x in a.objects.split(",") if x.strip())
    if not objects or any(x not in ("views", "functions") for x in objects):
        print("sqlverify: --objects takes views, functions or both", file=sys.stderr)
        return 2
    try:
        src, tgt = parse(a.source, a.source_password_env), parse(a.target, a.target_password_env)
        s = Settings(objects=objects, copy_rows=a.copy_rows, only=a.only, exclude=a.exclude,
                     call_timeout_s=a.call_timeout, statement_timeout_s=a.statement_timeout, plan_only=a.plan_only,
                     model=model_settings(a))
        res = run(src, tgt, s)
    except (CannotRun, ValueError) as e:
        print("sqlverify: could not run: %s" % e, file=sys.stderr)
        return 2
    except Exception as e:  # an unexpected fault: reported with its trace, exit code 2
        print("sqlverify: could not run (unexpected error): %s" % e, file=sys.stderr)
        traceback.print_exc()
        return 2
    os.makedirs(a.out, exist_ok=True)
    report.write_json(res, os.path.join(a.out, "report.json"))
    md = report.markdown(res)
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(md)
    if res.get("plan_only"):
        print(md)
        return 0
    print(summary_line(res, a.out))
    return int(res["exit_code"])
