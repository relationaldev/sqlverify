"""The proposer that calls the Anthropic API with the user's own key.

The SDK (`pip install "sqlverify[model]"`, package `anthropic`) reads the key from the environment
(ANTHROPIC_API_KEY, or the SDK's other credential sources); this module never reads, prints or stores it. For every
task file it sends one request: the system prompt is the prompt template's sections Instructions and Delivery (api),
the user message its section Task with the task file's JSON (`model_mode.instructions`, `model_mode.task_message`;
the template is `data/proposer_prompt.md`). The answer's JSON object is written, as the model wrote it, as the
proposal file; the verifier then checks it like any other proposal file. Nothing the model writes is run.

Request: the model (default claude-opus-5-5), adaptive thinking, `output_config.effort` (default high), streaming
with max_tokens 64000 (long answers would otherwise reach the HTTP timeout), and on a refusal the API's server-side
fallback (`fallbacks: "default"`, beta server-side-fallback-2026-07-01; `--model-fallbacks none` turns it off). The
model that answered (`response.model`) is recorded as the proposer of every call it proposed.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import time
from typing import Any

from .engines.base import log
from .model_mode import MAX_PROPOSED, instructions, task_message

MAX_TOKENS = 64000
WORKERS = 4  # requests at once
FALLBACK_BETA = "server-side-fallback-2026-07-01"


NO_KEY = ("the Anthropic API proposer has no key: no ANTHROPIC_API_KEY (nor ANTHROPIC_AUTH_TOKEN, nor another "
          "credential source of the Anthropic SDK) is set in the environment; set one, or use the file exchange "
          "(--proposer files); nothing was connected to and no request was sent")


def has_credential(client: Any) -> bool:
    """Whether the SDK's client found a credential (a key, a token or a credential provider) when it was made. Only
    the presence is looked at; the credential is never read, printed or stored."""
    return any(getattr(client, a, None) is not None for a in ("api_key", "auth_token", "credentials"))


def make_client() -> Any:
    try:
        import anthropic
    except ImportError as e:
        raise RuntimeError("the Anthropic API proposer needs the SDK: pip install \"sqlverify[model]\" (%s)" % e) from e
    client = anthropic.Anthropic()  # made without a request; the SDK finds the credential, if any, here
    if not has_credential(client):
        raise NoKey(NO_KEY)
    return client


class NoKey(RuntimeError):
    """No key is set: the Anthropic API proposer cannot be used (the command line stops with exit code 2)."""


def request(task: dict, model: str, effort: str, fallbacks: str) -> dict:
    """The request sent for one task (without the client): the keyword arguments of messages.stream."""
    kw: dict[str, Any] = {"model": model, "max_tokens": MAX_TOKENS,
                          "system": instructions("api", MAX_PROPOSED),
                          "messages": [{"role": "user", "content": task_message(json.dumps(task, ensure_ascii=False,
                                                                                           indent=1))}],
                          "thinking": {"type": "adaptive"}, "output_config": {"effort": effort}}
    if fallbacks == "default":
        kw["betas"] = [FALLBACK_BETA]
        kw["fallbacks"] = "default"
    return kw


def json_object_text(text: str) -> str:
    """The text of the first JSON object in the answer, exactly as written (a fenced block is allowed around it);
    the whole answer when none is found, so that the verifier rejects it and logs why."""
    dec = json.JSONDecoder()
    i = text.find("{")
    while i != -1:
        try:
            _, end = dec.raw_decode(text, i)
            return text[i:end]
        except ValueError:
            i = text.find("{", i + 1)
    return text


def propose_one(client: Any, task: dict, path: str, model: str, effort: str, fallbacks: str) -> dict:
    import anthropic
    t0 = time.time()
    kw = request(task, model, effort, fallbacks)
    info: dict[str, Any] = {"model_requested": model}
    try:
        if "fallbacks" in kw:
            cm = client.beta.messages.stream(**kw)
        else:
            cm = client.messages.stream(**kw)
        with cm as stream:
            msg = stream.get_final_message()
    except anthropic.BadRequestError as e:
        info["error"] = "bad request: %s" % e.message
    except anthropic.AuthenticationError:
        info["error"] = "authentication failed (no valid API key in the environment)"
    except anthropic.PermissionDeniedError:
        info["error"] = "the key lacks the permission for this request"
    except anthropic.NotFoundError:
        info["error"] = "model or endpoint not found: %s" % model
    except anthropic.RateLimitError:
        info["error"] = "rate limited (after the SDK's retries)"
    except anthropic.APIStatusError as e:
        info["error"] = "API error %s: %s" % (e.status_code, e.message)
    except anthropic.APIConnectionError:
        info["error"] = "could not reach the API"
    info["seconds"] = round(time.time() - t0, 1)
    if "error" in info:
        log.warning("model mode: task %s: %s", task["task_id"], info["error"])
        return info
    usage = msg.usage
    info.update({"model_served": msg.model, "stop_reason": msg.stop_reason,
                 "input_tokens": getattr(usage, "input_tokens", None),
                 "output_tokens": getattr(usage, "output_tokens", None)})
    if msg.stop_reason == "refusal":
        sd = getattr(msg, "stop_details", None)
        info["note"] = "refused (%s); no proposal file written" % (getattr(sd, "category", None) if sd else None)
        return info
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    if msg.stop_reason == "max_tokens":
        info["note"] = "the answer reached max_tokens; written as it is"
    with open(path, "w", encoding="utf-8") as f:
        f.write(json_object_text(text))
    return info


def propose_all(task_files: list[str], proposals_dir: str, model: str, effort: str, fallbacks: str,
                client: Any = None) -> dict[str, dict]:
    """One request per task file; the proposal files go to proposals_dir. Returns per task id the model that
    answered, the tokens, the seconds and any error."""
    client = client or make_client()
    jobs = []
    for p in task_files:
        with open(p, encoding="utf-8") as f:
            task = json.load(f)
        jobs.append((task, os.path.join(proposals_dir, task["task_id"] + ".proposal.json")))
    out: dict[str, dict] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(propose_one, client, t, path, model, effort, fallbacks): t["task_id"] for t, path in jobs}
        for fut in concurrent.futures.as_completed(futs):
            out[futs[fut]] = fut.result()
    return out
