"""The optional model mode: a proposer reads a function's source on both engines and proposes further calls.

Off by default (`--model-mode` turns it on). For every function with parameters whose calls so far found no
difference (verdict NO DIFFERENCE IN n CALLS or CANNOT TELL), the verifier writes a task file (a function without
parameters is not sent: it has one call only, already made); a proposer writes a proposal file; the
verifier checks every proposed value against the parameter's type, builds the calls itself with its own quoting, and
runs them like any other call (on both sides, twice, each in a transaction rolled back right after the fetch). Up to
MAX_ROUNDS rounds a function (a later round sees the earlier rounds' calls and outcomes) and at most MAX_PROPOSED
proposed calls a function. The engines decide: a difference is reported only when both engines were called and their
results differ. The proposer's reasoning is recorded and proves nothing.

Files (one folder per round under the exchange folder):
    round-<r>/INSTRUCTIONS.md                 the proposer's instructions (the package's prompt template)
    round-<r>/<task_id>.task.json             one per function, written by the verifier
    round-<r>/<task_id>.proposal.json         one per function, written by the proposer
    round-<r>/DONE                            written by the proposer side when the verifier waits for it
    round-<r>/proposer.log                    what the proposer command printed
    round-<r>/rejected.json                   every rejected proposal with its reason

A proposal is values only: {"arguments": [one value per parameter], "reasoning": "one line"}. Anything else is
rejected and logged (`read_proposals`). The proposer never names the function called (the verifier calls the function
of the task), never sends SQL, and the values reach the engines only through the adapters' `literal`.
"""
from __future__ import annotations

import collections
import datetime as dt
import decimal
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

from .engines.base import Engine, Param, log
from .functions import MAX_NUMBER_DIGITS, NUMBER_TOO_LONG, FnPair, judge, run_calls, significant_digits
from .kinds import kind
from .timeouts import NOT_MADE
from .values import dec_text, plain_text
from .verdicts import CANNOT, NO_DIFFERENCE

MAX_ROUNDS = 2
MAX_PROPOSED = 60  # proposed calls a function, over all rounds
DEFAULT_MODEL = "claude-opus-5-5"
MAX_TEXT_CHARS = 1000  # a text value (an Oracle string literal holds at most 4000 bytes)
MAX_TEXT_BYTES = 4000
MAX_NUMBER_CHARS = 60  # the written number
MAX_DIGITS = MAX_NUMBER_DIGITS  # significant digits of a number that both engines hold (Oracle NUMBER: 38)
MAX_EXPONENT = 125  # |adjusted exponent| of a number (Oracle NUMBER reaches 1E125)
MAX_FILE_BYTES = 2_000_000  # a proposal file larger than this is not read
MAX_REJECTIONS_LISTED = 100  # rejected proposals listed one by one per function and round (all are counted)
CANDIDATES = (NO_DIFFERENCE, CANNOT)
RESERVED_TAGS = ("TS:", "TSZ:", "D:", "T:", "I:", "HEX:", "MONEY-TEXT:")
INTEGER_RANGE = {"smallint": 2 ** 15, "int2": 2 ** 15, "integer": 2 ** 31, "int": 2 ** 31, "int4": 2 ** 31,
                 "bigint": 2 ** 63, "int8": 2 ** 63, "pls_integer": 2 ** 31, "binary_integer": 2 ** 31,
                 "simple_integer": 2 ** 31, "natural": 2 ** 31, "positive": 2 ** 31,
                 "pg_catalog.int2": 2 ** 15, "pg_catalog.int4": 2 ** 31, "pg_catalog.int8": 2 ** 63}
_NUMBER_TEXT = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d{1,3})?")
_DATE_TEXT = re.compile(r"(\d{4})-(\d\d)-(\d\d)(?:[ T](\d\d):(\d\d):(\d\d)(?:\.(\d{1,6}))?)?")
ALLOWED_KEYS = {"arguments", "reasoning"}


@dataclass
class ModelSettings:
    proposer: str = "files"  # "files": the file exchange (an agent, a person or a command writes the proposals);
    #                          "anthropic": the Anthropic API with the user's own key
    exchange_dir: str = ""
    command: str = ""  # run between writing the task files and reading the proposal files
    wait_s: int = 3600  # files without a command: wait this long for round-<r>/DONE
    model: str = DEFAULT_MODEL
    effort: str = "high"
    fallbacks: str = "default"  # "default": the API's server-side fallback on a refusal; "none"
    proposer_name: str = ""  # files: the name recorded as the proposer of every proposed call
    rounds: int = MAX_ROUNDS
    max_proposed: int = MAX_PROPOSED
    omit_outcome_values: bool = False
    password_envs: tuple = ()  # environment variables never passed to the proposer command

    def describe(self) -> dict:
        return {"proposer": self.proposer, "exchange_dir": self.exchange_dir, "command": self.command,
                "wait_s": self.wait_s, "model": self.model if self.proposer == "anthropic" else None,
                "effort": self.effort if self.proposer == "anthropic" else None,
                "fallbacks": self.fallbacks if self.proposer == "anthropic" else None,
                "proposer_name": self.proposer_label(), "rounds": self.rounds, "max_proposed": self.max_proposed,
                "omit_outcome_values": self.omit_outcome_values}

    def proposer_label(self) -> str:
        if self.proposer == "anthropic":
            return "Anthropic API, model %s" % self.model
        return self.proposer_name or "file exchange"


def check_settings(ms: ModelSettings) -> None:
    if ms.proposer not in ("files", "anthropic"):
        raise ValueError("--proposer takes files or anthropic")
    if not 1 <= ms.rounds <= MAX_ROUNDS:
        raise ValueError("--model-rounds takes 1 to %d" % MAX_ROUNDS)
    if not 1 <= ms.max_proposed <= MAX_PROPOSED:
        raise ValueError("--max-proposals takes 1 to %d" % MAX_PROPOSED)
    if ms.fallbacks not in ("default", "none"):
        raise ValueError("--model-fallbacks takes default or none")
    if ms.proposer == "anthropic" and ms.command:
        raise ValueError("--proposer-command is for the file exchange (--proposer files)")


# ---------------------------------------------------------------- values

def _param_kind(p: Param, engine: str) -> str:
    return kind(p.cast_type or p.type if engine == "postgres" else p.type, engine)


def _integer_limit(p: Param) -> int | None:
    for t in (p.type, p.cast_type):
        t = (t or "").strip().lower()
        if t in INTEGER_RANGE:
            return INTEGER_RANGE[t]
    return None


def _check_number(v: Any, p: Param, engine: str) -> tuple[Any, str]:
    if isinstance(v, bool) or not isinstance(v, (int, float, str, decimal.Decimal)):
        return None, "not a number (write a number or a string holding one)"
    s = repr(v) if isinstance(v, float) else str(v).strip()
    if len(s) > MAX_NUMBER_CHARS:
        return None, "an over-long value (a number of more than %d characters)" % MAX_NUMBER_CHARS
    if not _NUMBER_TEXT.fullmatch(s):
        return None, "does not parse as a number"
    d = decimal.Decimal(s)
    if not d.is_finite():
        return None, "does not parse as a number"
    if significant_digits(d) > MAX_DIGITS:
        return None, NUMBER_TOO_LONG
    if d != 0 and abs(d.adjusted()) > MAX_EXPONENT:
        return None, "an over-long value (beyond 1E%d)" % MAX_EXPONENT
    lim = _integer_limit(p)
    if lim is not None:
        if d != d.to_integral_value():
            return None, "does not parse as its type (%s takes whole numbers)" % p.type
        if not -lim <= d < lim:
            return None, "out of the range of its type (%s)" % p.type
    return {"dec": dec_text(d)}, ""


def _check_text(v: Any, p: Param, engine: str) -> tuple[Any, str]:
    if not isinstance(v, str):
        return None, "not a text (write a JSON string)"
    if len(v) > MAX_TEXT_CHARS:
        return None, "an over-long value (a text of %d characters; at most %d)" % (len(v), MAX_TEXT_CHARS)
    try:
        b = v.encode("utf-8")
    except UnicodeEncodeError:
        return None, "a text that is not valid Unicode (a lone surrogate)"
    if len(b) > MAX_TEXT_BYTES:
        return None, "an over-long value (%d bytes in UTF-8; at most %d)" % (len(b), MAX_TEXT_BYTES)
    if "\x00" in v:
        return None, "a text holding the character NUL"
    if v.startswith(RESERVED_TAGS):
        return None, "a text beginning with a tag the verifier reserves for its own values (%s)" % v.split(":")[0]
    return v, ""


def _check_date(v: Any, p: Param, engine: str) -> tuple[Any, str]:
    if not isinstance(v, str):
        return None, "not a date (write \"YYYY-MM-DD\" or \"YYYY-MM-DD HH:MM:SS\")"
    s = v.strip()
    if len(s) > 40:
        return None, "an over-long value (a date of more than 40 characters)"
    m = _DATE_TEXT.fullmatch(s)
    if not m:
        return None, "does not parse as a date (write \"YYYY-MM-DD\" or \"YYYY-MM-DD HH:MM:SS\")"
    y, mo, d, h, mi, se, fr = m.groups()
    try:
        t = dt.datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(se or 0),
                        int((fr or "0").ljust(6, "0")))
    except ValueError as e:
        return None, "does not parse as a date (%s)" % e
    text = "%04d-%02d-%02d %02d:%02d:%02d" % (t.year, t.month, t.day, t.hour, t.minute, t.second)
    if fr and fr.rstrip("0") and engine == "oracle" and p.type.strip().upper() == "DATE":
        return None, "does not parse as its type (an Oracle DATE holds whole seconds)"
    if fr and fr.rstrip("0"):
        text += "." + fr.rstrip("0")
    return "TS:" + text, ""


def _check_boolean(v: Any, p: Param, engine: str) -> tuple[Any, str]:
    if not isinstance(v, bool):
        return None, "not a boolean (write true or false)"
    return v, ""


CHECKS = {"number": _check_number, "text": _check_text, "date": _check_date, "boolean": _check_boolean}


def check_value(v: Any, sp: Param, s_engine: str, tp: Param, t_engine: str) -> tuple[Any, str]:
    """A proposed value -> (the verifier's own value, '') or (None, why it is rejected). NULL is valid for any type.
    The value must be valid for the parameter's type on both sides; a parameter of another kind (not a number,
    text, date or boolean) takes NULL only."""
    if v is None:
        return None, ""
    out: Any = None
    for i, (p, eng) in enumerate(((sp, s_engine), (tp, t_engine))):
        k = _param_kind(p, eng)
        if k not in CHECKS:
            return None, "the parameter's type (%s) takes NULL only in this mode" % p.type
        val, why = CHECKS[k](v, p, eng)
        if why:
            return None, why
        if i == 0:
            out = val
    return out, ""


def to_proposal_value(v: Any) -> Any:
    """A value of the verifier -> how a proposal writes it (numbers as strings, dates as text, text as itself)."""
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, dict) and "dec" in v:
        return v["dec"]
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str) and v.startswith(("TS:", "TSZ:", "D:")):
        return plain_text(v)
    return v if isinstance(v, str) else plain_text(v)


# ---------------------------------------------------------------- task files

def _side(fn: Any, engine: str) -> dict:
    out = {"engine": engine, "schema": fn.schema, "name": fn.name, "returns": fn.returns,
           "parameters": [{"name": p.name, "type": p.cast_type or p.type if engine == "postgres" else p.type,
                           "kind": _param_kind(p, engine)} for p in fn.params],
           "source_text": fn.source}
    if getattr(fn, "package", ""):  # a routine of a package: its own text and its declaration, not the package's
        out["package"] = fn.package
    return out


def _from(c: dict) -> str:
    if c.get("from"):
        return c["from"]
    if c["origin"] in ("data", "no parameters"):
        return "the data" if c["origin"] == "data" else "no parameters"
    return "the fixed value kinds"


def _result(o: Any, omit: bool) -> Any:
    if omit:
        return "(left out)"
    return o


def task_record(task_id: str, fp: FnPair, rec: dict, s_engine: str, t_engine: str, rnd: int, allowed: int,
                omit: bool) -> dict:
    calls = []
    for c in rec.get("calls", []):
        x = {"arguments": [to_proposal_value(v) for v in c["values"]], "from": _from(c),
             "source_result": _result(c["source"], omit), "target_result": _result(c["target"], omit),
             "outcome": c.get("outcome", "")}
        if c.get("reasoning"):
            x["reasoning"] = c["reasoning"]
        calls.append(x)
    return {"format": "sqlverify-task/1", "task_id": task_id, "function": fp.name, "round": rnd,
            "proposals_allowed": allowed, "outcome_values_included": not omit,
            "source": _side(fp.src, s_engine), "target": _side(fp.tgt, t_engine),
            "calls_made": calls}


def task_id_for(i: int, name: str) -> str:
    return "f%04d_%s" % (i, re.sub(r"[^A-Za-z0-9_]+", "_", name)[:40])


# ---------------------------------------------------------------- proposal files

def _reject_const(name: str) -> Any:
    raise ValueError("%s is not a value this format accepts" % name)


def _excerpt(x: Any) -> str:
    try:
        s = json.dumps(x, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        s = repr(x)
    return s if len(s) <= 160 else s[:157] + "..."


def read_proposals(path: str, task: dict, fp: FnPair, s_engine: str, t_engine: str, made: set, allowed: int
                   ) -> dict:
    """Read and check one proposal file. Returns {"accepted": [{"values", "reasoning", "index"}], "rejected":
    [{"index", "reason", "excerpt"}] (at most MAX_REJECTIONS_LISTED), "rejected_count", "by_reason", "file": ''
    or why the whole file was not used}."""
    out: dict[str, Any] = {"accepted": [], "rejected": [], "rejected_count": 0, "by_reason": {}, "file": ""}
    by_reason: collections.Counter = collections.Counter()

    def reject(index: Any, reason: str, item: Any) -> None:
        out["rejected_count"] += 1
        by_reason[reason.split(" (")[0] if not reason.startswith("argument") else
                  re.sub(r"^argument \d+ \([^)]*\): ", "argument: ", reason).split(" (")[0]] += 1
        if len(out["rejected"]) < MAX_REJECTIONS_LISTED:
            out["rejected"].append({"index": index, "reason": reason, "excerpt": _excerpt(item)})

    if not os.path.exists(path):
        out["file"] = "no proposal file"
        return out
    size = os.path.getsize(path)
    if size > MAX_FILE_BYTES:
        out["file"] = "not read: %d bytes, more than %d" % (size, MAX_FILE_BYTES)
        reject("file", "the file is larger than %d bytes" % MAX_FILE_BYTES, "%d bytes" % size)
        out["by_reason"] = dict(by_reason)
        return out
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.loads(f.read(), parse_float=decimal.Decimal, parse_constant=_reject_const)
    except (ValueError, UnicodeDecodeError) as e:
        out["file"] = "not read: not valid JSON (%s)" % str(e)[:200]
        reject("file", "the file is not valid JSON", str(e)[:200])
        out["by_reason"] = dict(by_reason)
        return out
    if not isinstance(doc, dict):
        out["file"] = "not used: the file does not hold a JSON object"
        reject("file", "the file does not hold a JSON object", doc)
        out["by_reason"] = dict(by_reason)
        return out
    if doc.get("task_id") != task["task_id"]:
        out["file"] = "not used: it names another task (%s)" % _excerpt(doc.get("task_id"))
        reject("file", "the file names another task", doc.get("task_id"))
        out["by_reason"] = dict(by_reason)
        return out
    if "function" in doc and str(doc["function"]).lower() != fp.name.lower():
        out["file"] = "not used: it names another function (%s)" % _excerpt(doc["function"])
        reject("file", "the file names another function", doc["function"])
        out["by_reason"] = dict(by_reason)
        return out
    props = doc.get("proposals")
    if not isinstance(props, list):
        out["file"] = "not used: \"proposals\" is not a list"
        reject("file", "\"proposals\" is not a list of proposals", props)
        out["by_reason"] = dict(by_reason)
        return out
    n = len(fp.src.params)
    seen = set(made)
    for i, item in enumerate(props):
        if not isinstance(item, dict):
            reject(i, "not values only: a proposal must be an object with \"arguments\" and \"reasoning\" "
                      "(found %s)" % type(item).__name__, item)
            continue
        extra = sorted(set(item) - ALLOWED_KEYS)
        if extra:
            named = [k for k in extra if k.lower() in ("function", "function_name", "name", "object")]
            if named and any(str(item[k]).lower() != fp.name.lower() for k in named):
                reject(i, "names another function (%s)" % _excerpt([item[k] for k in named]), item)
            else:
                reject(i, "not values only: unexpected key %s" % ", ".join(repr(k) for k in extra), item)
            continue
        args = item.get("arguments")
        if not isinstance(args, list):
            reject(i, "not values only: \"arguments\" is not a list of values (%s)" % type(args).__name__, item)
            continue
        if len(args) != n:
            reject(i, "wrong number of arguments (%d; the function takes %d)" % (len(args), n), item)
            continue
        vals, why = [], ""
        for j, (v, sp, tp) in enumerate(zip(args, fp.src.params, fp.tgt.params)):
            if isinstance(v, (dict, list)):
                why = "argument %d (%s): not values only: an object or a list in place of a value" % (j + 1, sp.name)
                break
            cv, w = check_value(v, sp, s_engine, tp, t_engine)
            if w:
                why = "argument %d (%s): %s" % (j + 1, sp.name, w)
                break
            vals.append(cv)
        if why:
            reject(i, why, item)
            continue
        key = json.dumps(vals, sort_keys=True)
        if key in seen:
            reject(i, "the same arguments as a call already made", item)
            continue
        if len(out["accepted"]) >= allowed:
            reject(i, "more than the allowed number of proposals (%d left for this function)" % allowed, item)
            continue
        seen.add(key)
        reasoning = item.get("reasoning")
        reasoning = " ".join(str(reasoning).split())[:300] if reasoning is not None else ""
        out["accepted"].append({"values": vals, "reasoning": reasoning, "index": i})
    out["by_reason"] = dict(by_reason)
    return out


# ---------------------------------------------------------------- the prompt

def prompt_template() -> str:
    return resources.files("sqlverify").joinpath("data/proposer_prompt.md").read_text(encoding="utf-8")


def _section(text: str, title: str) -> str:
    m = re.search(r"^## %s\n(.*?)(?=^## |\Z)" % re.escape(title), text, re.S | re.M)
    if not m:
        raise ValueError("the prompt template has no section %r" % title)
    return m.group(1).strip()


def instructions(delivery: str, allowed: int = MAX_PROPOSED) -> str:
    """The instruction text: the template's section Instructions followed by its section for the delivery (api or
    files)."""
    t = prompt_template()
    return (_section(t, "Instructions") + "\n\n" + _section(t, "Delivery (%s)" % delivery)).replace(
        "{max_proposed}", str(allowed))


def task_message(task_json: str) -> str:
    return _section(prompt_template(), "Task").replace("{task_json}", task_json)


# ---------------------------------------------------------------- one run of the mode

def _ping(eng: Engine) -> None:
    sql = {"oracle": "SELECT 1 FROM dual", "db2": "SELECT 1 FROM sysibm.sysdummy1"}.get(eng.engine, "SELECT 1")
    r = eng.run(sql)
    if not r.ok:
        log.warning("model mode: the %s did not answer after the proposer ran: %s", eng.engine, r.error)


def _child_env(ms: ModelSettings, rdir: str, rnd: int) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ms.password_envs}
    env.update({"SQLVERIFY_ROUND": str(rnd), "SQLVERIFY_ROUND_DIR": rdir})
    return env


def _run_proposer(ms: ModelSettings, rdir: str, rnd: int, task_files: list[str]) -> dict:
    t0 = time.time()
    info: dict[str, Any] = {"how": "", "seconds": 0}
    if ms.proposer == "anthropic":
        from . import proposer_api
        info["how"] = "Anthropic API (%s)" % ms.model
        info["tasks"] = proposer_api.propose_all(task_files, rdir, ms.model, ms.effort, ms.fallbacks)
    elif ms.command:
        info["how"] = "command: %s" % ms.command
        with open(os.path.join(rdir, "proposer.log"), "w", encoding="utf-8") as logf:
            try:
                p = subprocess.run(shlex.split(ms.command), cwd=rdir, env=_child_env(ms, rdir, rnd), stdout=logf,
                                   stderr=subprocess.STDOUT, timeout=ms.wait_s or None, check=False)
                info["exit_code"] = p.returncode
            except subprocess.TimeoutExpired:
                info["exit_code"] = None
                info["note"] = "the command was stopped after %d s" % ms.wait_s
            except OSError as e:
                info["exit_code"] = None
                info["note"] = "the command could not be started: %s" % e
                log.warning("model mode: the proposer command could not be started: %s", e)
    else:
        done = os.path.join(rdir, "DONE")
        info["how"] = "waited for %s" % done
        print("sqlverify: model mode round %d: %d task files in %s; waiting up to %d s for the proposal files and "
              "the file %s" % (rnd, len(task_files), rdir, ms.wait_s, done), file=sys.stderr,
              flush=True)
        while not os.path.exists(done) and time.time() - t0 < ms.wait_s:
            time.sleep(2)
        if not os.path.exists(done):
            info["note"] = "DONE did not appear within %d s; the proposal files present were read" % ms.wait_s
    info["seconds"] = round(time.time() - t0, 1)
    return info


def _stopped(fp: FnPair) -> bool:
    """No further call is made to the function: its calls kept running out of time (`timeouts`); it is not sent to
    the proposer (again)."""
    return fp.stopper is not None and fp.stopper.stopped


def run(src: Engine, tgt: Engine, fps: dict[str, FnPair], recs: dict[str, dict], kept: dict[str, dict],
        ms: ModelSettings, timeout_s: int, rename: Any) -> dict:
    """The model mode over the functions compared. fps and recs by name; kept[name] = {"calls", "unstable"} as the
    calls were made (outcomes as read). rename(rec, fp) names the causes again after a verdict changed. Changes the
    records in place and returns the run's summary."""
    ms.exchange_dir = os.path.abspath(ms.exchange_dir)  # the command runs inside a round's folder
    os.makedirs(ms.exchange_dir, exist_ok=True)
    # a function without parameters is not sent: no proposal can name a call of it that was not made
    no_params = sorted(n for n, r in recs.items() if r["verdict"] in CANDIDATES and not fps[n].src.params)
    # a function whose calls kept running out of time (`timeouts`) is not sent: no further call of it is made
    stopped0 = sorted(n for n, r in recs.items() if r["verdict"] in CANDIDATES and fps[n].src.params and
                      _stopped(fps[n]))
    names = sorted(n for n, r in recs.items() if r["verdict"] in CANDIDATES and fps[n].src.params and
                   n not in stopped0)
    ids = {n: task_id_for(i + 1, n) for i, n in enumerate(names)}
    label = ms.proposer_label()
    state = {n: {"verdict_before": recs[n]["verdict_text"], "task_id": ids[n], "rounds": [], "proposed_made": 0,
                 "rejected": 0, "rejected_by_reason": collections.Counter(), "found_difference": 0,
                 "proposer": label} for n in names}
    summary: dict[str, Any] = {"settings": ms.describe(), "functions_sent": len(names),
                               "not_sent_no_parameters": no_params, "rounds": [],
                               "sent_to_the_proposer": "function source on both engines, parameter names and "
                               "types, return types, and every call made with its arguments (values from the data "
                               "among them)%s" % ("" if ms.omit_outcome_values else " and both results")}
    for rnd in range(1, ms.rounds + 1):
        todo = [n for n in names if recs[n]["verdict"] in CANDIDATES
                and state[n]["proposed_made"] < ms.max_proposed and not _stopped(fps[n])]
        if not todo:
            break
        rdir = os.path.join(ms.exchange_dir, "round-%d" % rnd)
        os.makedirs(rdir, exist_ok=True)
        with open(os.path.join(rdir, "INSTRUCTIONS.md"), "w", encoding="utf-8") as f:
            f.write(instructions("files", ms.max_proposed) + "\n")
        tasks, files = {}, []
        for n in todo:
            allowed = ms.max_proposed - state[n]["proposed_made"]
            tk = task_record(ids[n], fps[n], recs[n], src.engine, tgt.engine, rnd, allowed, ms.omit_outcome_values)
            p = os.path.join(rdir, ids[n] + ".task.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump(tk, f, indent=1, ensure_ascii=False, default=str)
                f.write("\n")
            tasks[n] = tk
            files.append(p)
        info = _run_proposer(ms, rdir, rnd, files)
        _ping(src)
        _ping(tgt)
        rlog: dict[str, Any] = {"round": rnd, "functions": len(todo), "folder": rdir, **info, "proposed_made": 0,
                                "rejected": 0, "files_not_used": {}}
        rejected_all = {}
        for n in todo:
            fp, rec = fps[n], recs[n]
            made = {json.dumps(c["values"], sort_keys=True) for c in kept[n]["calls"]}
            allowed = ms.max_proposed - state[n]["proposed_made"]
            rd = read_proposals(os.path.join(rdir, ids[n] + ".proposal.json"), tasks[n], fp,
                                src.engine, tgt.engine, made, allowed)
            proposer = label
            if ms.proposer == "anthropic":
                served = (info.get("tasks") or {}).get(ids[n], {}).get("model_served")
                if served:
                    proposer = "Anthropic API, model %s" % served
            st = state[n]
            st["proposer"] = proposer
            rinfo = {"round": rnd, "proposed": len(rd["accepted"]) + rd["rejected_count"],
                     "made": len(rd["accepted"]), "rejected": rd["rejected_count"], "file": rd["file"],
                     "found_difference": 0}
            if ms.proposer == "anthropic" and info.get("tasks", {}).get(ids[n]):
                rinfo["api"] = info["tasks"][ids[n]]
            st["rejected"] += rd["rejected_count"]
            st["rejected_by_reason"].update(rd["by_reason"])
            if rd["rejected"] or rd["file"]:
                rejected_all[n] = {"file": rd["file"], "rejected_count": rd["rejected_count"],
                                   "rejected": rd["rejected"]}
            if rd["file"]:
                rlog["files_not_used"][n] = rd["file"]
            if rd["accepted"]:
                t0 = time.time() - rec.get("seconds", 0)
                tuples = [{"tid": "p%d_%d" % (rnd, a["index"]), "origin": "proposed", "values": a["values"],
                           "note": "", "from": "proposer: %s" % proposer, "reasoning": a["reasoning"],
                           "round": rnd} for a in rd["accepted"]]
                calls, unstable, nmade = run_calls(src, tgt, fp, tuples, timeout_s)
                kept[n]["calls"] += calls
                kept[n]["unstable"] += unstable
                rec["calls_made"] = rec.get("calls_made", 0) + nmade
                for c in kept[n]["calls"]:
                    c.setdefault("from", _from(c))
                before = rec["verdict"]
                judge(rec, fp, kept[n]["calls"], kept[n]["unstable"], t0)
                found = sum(c["outcome"] in ("differs", "error_source", "error_target", "not_comparable")
                            for c in calls)
                rinfo["found_difference"] = found
                st["found_difference"] += found
                st["proposed_made"] += sum(c["outcome"] not in ("not_fit", NOT_MADE) for c in calls)  # not made
                if rec["verdict"] != before:
                    rename(rec, fp)
            st["rounds"].append(rinfo)
            rlog["proposed_made"] += rinfo["made"]
            rlog["rejected"] += rinfo["rejected"]
        with open(os.path.join(rdir, "rejected.json"), "w", encoding="utf-8") as f:
            json.dump(rejected_all, f, indent=1, ensure_ascii=False, default=str)
            f.write("\n")
        summary["rounds"].append(rlog)
        log.info("model mode round %d: %d functions, %d proposed calls made, %d rejected, proposer %.1f s", rnd,
                 len(todo), rlog["proposed_made"], rlog["rejected"], info["seconds"])
    gained = []
    for n in names:
        st = state[n]
        st["rejected_by_reason"] = dict(st["rejected_by_reason"])
        st["verdict_after"] = recs[n]["verdict_text"]
        recs[n]["model_mode"] = st
        if recs[n]["verdict"] not in CANDIDATES and st["found_difference"]:
            gained.append(n)
    for rec in recs.values():  # every call of every function compared, in this mode, says where it came from
        for c in rec.get("calls", []):
            c.setdefault("from", _from(c))
    summary["not_sent_stopped_time_limit"] = sorted(set(stopped0) | {n for n in names if _stopped(fps[n])})
    summary["proposed_made"] = sum(state[n]["proposed_made"] for n in names)
    summary["rejected"] = sum(state[n]["rejected"] for n in names)
    by: collections.Counter = collections.Counter()
    for n in names:
        by.update(state[n]["rejected_by_reason"])
    summary["rejected_by_reason"] = dict(by)
    summary["functions_gained_difference"] = gained
    return summary
