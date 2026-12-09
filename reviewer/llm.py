"""Thin wrapper around the Anthropic Messages API.

* structured JSON output (``output_config.format``) for every stage
* streaming (long inputs/outputs) with ``get_final_message()``
* prompt caching of the paper bundle (first user block)
* server-side refusal fallback (biomedical papers can trip safety classifiers)
* a manual tool loop for the reproduction agent (``run_python``)
* token + dollar accounting per call
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field

import anthropic

from . import recording, schemas
from .jsoncheck import conform, schema_issues, severe

# $ per million tokens: (input, output, cache_read, cache_write_5m)
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-opus-5": (5.00, 25.00, 0.50, 6.25),
    "claude-sonnet-5": (2.00, 10.00, 0.20, 2.50),
    "claude-opus-4-8": (5.00, 25.00, 0.50, 6.25),
    "claude-fable-5-2": (8.00, 40.00, 0.20, 10.00),
}
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    cost_usd: float = 0.0
    by_stage: dict = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, model: str, u, stage: str):
        p = PRICES.get(model) or next((v for k, v in PRICES.items() if model.startswith(k)), None)
        if p is None:  # an unknown Claude model is priced as the dearest; a local model (Ollama) costs nothing
            p = PRICES["claude-opus-5-5"] if model.startswith("claude") else (0.0, 0.0, 0.0, 0.0)
        it = getattr(u, "input_tokens", 0) or 0
        ot = getattr(u, "output_tokens", 0) or 0
        cr = getattr(u, "cache_read_input_tokens", 0) or 0
        cw = getattr(u, "cache_creation_input_tokens", 0) or 0
        cost = (it * p[0] + ot * p[1] + cr * p[2] + cw * p[3]) / 1e6
        with self.lock:
            self.calls += 1
            self.input_tokens += it
            self.output_tokens += ot
            self.cache_read += cr
            self.cache_write += cw
            self.cost_usd += cost
            s = self.by_stage.setdefault(stage, {"calls": 0, "cost_usd": 0.0, "input": 0, "output": 0, "cache_read": 0})
            s["calls"] += 1
            s["cost_usd"] += cost
            s["input"] += it + cw
            s["output"] += ot
            s["cache_read"] += cr

    def add_replayed(self, stage: str):
        """A reply served from a recording: one call, no tokens, no cost."""
        with self.lock:
            self.calls += 1
            s = self.by_stage.setdefault(stage, {"calls": 0, "cost_usd": 0.0, "input": 0, "output": 0, "cache_read": 0})
            s["calls"] += 1

    def as_dict(self):
        return {"calls": self.calls, "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cache_read_tokens": self.cache_read, "cache_write_tokens": self.cache_write,
                "cost_usd": round(self.cost_usd, 4),
                "by_stage": {k: {**v, "cost_usd": round(v["cost_usd"], 4)} for k, v in self.by_stage.items()}}


def _loads_lenient(text: str, max_fixes: int = 300) -> dict:
    """json.loads that repairs the two mistakes a model makes when it writes JSON from a prompt-specified schema:
    an unescaped double quote inside a string (typically inside a verbatim quote from the paper) and an invalid
    backslash escape. Each fix is local; anything else is raised unchanged."""
    original_error = None
    for _ in range(max_fixes):
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            original_error = original_error or e
            if e.msg.startswith(("Expecting ',' delimiter", "Expecting ':' delimiter")):
                q = text.rfind('"', 0, e.pos)  # the quote that closed the string too early
                # only when the error comes right after a string closed (a missing comma elsewhere is not "fixed")
                gap = text[q + 1:e.pos]
                if (q <= 0 or text[q - 1] == "\\" or gap.strip()
                        or (e.pos < len(text) and text[e.pos] == '"' and gap)):
                    raise original_error
                text = text[:q] + '\\"' + text[q + 1:]
            elif e.msg.startswith("Invalid \\escape"):
                text = text[:e.pos] + "\\" + text[e.pos:]
            elif e.msg.startswith("Invalid control character"):
                text = text[:e.pos] + " " + text[e.pos + 1:]
            else:
                raise original_error
    raise original_error


_NUMBER = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_KEY_AHEAD = re.compile(r'\s*"[^"\\\n]{1,80}"\s*:')
_ESCAPES = set('"\\/bfnrt')


class _Tolerant:
    """Last-resort reader for JSON a model wrote from a prompt-specified schema, used only when json.loads and
    _loads_lenient both fail. A string ends only at a quote the structure can go on from: after a key, a colon; after
    an object value, a comma followed by the next key (or the closing brace); after an array item, a comma followed
    by the next value (or the closing bracket). Any other quote is text the model forgot to escape. Invalid escapes
    keep their character, raw control characters are escaped, missing commas between members are supplied."""

    def __init__(self, s: str):
        self.s, self.i = s, 0

    def fail(self, msg: str):
        raise json.JSONDecodeError(msg, self.s, self.i)

    def ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t\r\n":
            self.i += 1

    def peek(self) -> str:
        self.ws()
        return self.s[self.i:self.i + 1]

    def starts_value(self, k: int) -> bool:
        c = self.s[k:k + 1]
        return bool(c) and (c in '"{[-' or c.isdigit() or self.s.startswith(("true", "false", "null"), k))

    def closes(self, j: int, ctx: str) -> bool:
        s, n = self.s, len(self.s)
        while j < n and s[j] in " \t\r\n":
            j += 1
        if j >= n:
            return ctx == "top"
        c = s[j]
        if ctx == "key":
            return c == ":"
        if ctx == "obj":
            return c == "}" or (c == "," and bool(_KEY_AHEAD.match(s, j + 1))) or (c == '"' and bool(_KEY_AHEAD.match(s, j)))
        if ctx == "arr":
            if c == "]":
                return True
            if c == ",":
                k = j + 1
                while k < n and s[k] in " \t\r\n":
                    k += 1
                return self.starts_value(k)
        return False

    def string(self, ctx: str) -> str:
        s, i, raw = self.s, self.i + 1, []
        while i < len(s):
            ch = s[i]
            if ch == "\\":
                nxt = s[i + 1:i + 2]
                if nxt == "u" and re.fullmatch(r"[0-9a-fA-F]{4}", s[i + 2:i + 6]):
                    raw.append(s[i:i + 6])
                    i += 6
                elif nxt in _ESCAPES and nxt:
                    raw.append(s[i:i + 2])
                    i += 2
                else:  # invalid escape: keep the backslash as text
                    raw.append("\\\\")
                    i += 1
                continue
            if ch == '"':
                if self.closes(i + 1, ctx):
                    self.i = i + 1
                    return json.loads('"' + "".join(raw) + '"')
                raw.append('\\"')
            elif ch < " ":
                raw.append(json.dumps(ch)[1:-1])
            else:
                raw.append(ch)
            i += 1
        self.fail("Unterminated string")

    def value(self, ctx: str):
        c = self.peek()
        if c == "{":
            return self.obj()
        if c == "[":
            return self.arr()
        if c == '"':
            return self.string(ctx)
        m = _NUMBER.match(self.s, self.i)
        if m:
            self.i = m.end()
            return json.loads(m.group())
        for lit, v in (("true", True), ("false", False), ("null", None)):
            if self.s.startswith(lit, self.i):
                self.i += len(lit)
                return v
        self.fail("Expecting value")

    def obj(self) -> dict:
        self.i += 1
        out = {}
        if self.peek() == "}":
            self.i += 1
            return out
        while True:
            if self.peek() != '"':
                self.fail("Expecting property name enclosed in double quotes")
            key = self.string("key")
            if self.peek() != ":":
                self.fail("Expecting ':' delimiter")
            self.i += 1
            out[key] = self.value("obj")
            c = self.peek()
            if c == ",":
                self.i += 1
                if self.peek() == "}":  # trailing comma
                    self.i += 1
                    return out
            elif c == "}":
                self.i += 1
                return out
            elif c != '"':  # a missing comma before the next key is supplied; anything else is not guessed
                self.fail("Expecting ',' delimiter")

    def arr(self) -> list:
        self.i += 1
        out = []
        if self.peek() == "]":
            self.i += 1
            return out
        while True:
            out.append(self.value("arr"))
            c = self.peek()
            if c == ",":
                self.i += 1
                if self.peek() == "]":
                    self.i += 1
                    return out
            elif c == "]":
                self.i += 1
                return out
            elif not self.starts_value(self.i):
                self.fail("Expecting ',' delimiter")


def _loads_tolerant(text: str):
    t = _Tolerant(text)
    if t.peek() != "{":
        t.fail("Expecting value")
    return t.value("top")


def _no_thinking(m: dict) -> dict:
    """An assistant turn without its thinking blocks. A follow-up request with a different output format changes the
    request prefix that earlier thinking blocks are bound to, so they must be dropped (allowed when the follow-up
    is a plain-text user turn, not a tool result)."""
    if m.get("role") != "assistant" or not isinstance(m.get("content"), list):
        return m
    keep = [c for c in m["content"] if (c.get("type") if isinstance(c, dict) else getattr(c, "type", None))
            not in ("thinking", "redacted_thinking")]
    return {**m, "content": keep or [{"type": "text", "text": "(no text)"}]}


FINAL_PART_NOTES = (
    """PART 1 of 2. Write only evidence_check and recommendation now; a parallel request writes the findings
(data_code_check, documented_problems, missing_information, questions_for_authors) from the same checks, so do not
repeat them here. Base the recommendation on everything your checks found. The rules of the full answer:\n\n""",
    """PART 2 of 2. Write only data_code_check, documented_problems, missing_information and questions_for_authors
now; a parallel request writes the verdict on each claim and the recommendation, so do not write those here. The
rules of the full answer:\n\n""",
)

FINAL_ANSWER_NOTE = """Your checks are finished. Now write the final review as ONE JSON object. It must contain:
- evidence_check: one entry per claim id with verdict, confidence, rationale and cited evidence (paper text/tables/
  figures AND repro outputs where relevant); mark an evidence item "contradicts" only when it shows the claim as
  stated is false (its key number, direction or significance), not for a side number or a caveat;
- data_code_check: verified (you reproduced it within rounding, citing the repro output), failed (your own run gave
  a different value or the supplied code does not run - cite the repro output line), not_run (could not be checked
  and why - e.g. participant-level data under controlled access). A text-only comparison without a run of yours
  belongs to documented_problems, not to failed;
- documented_problems and missing_information (kept separate);
- questions_for_authors (specific, each tied to a cited location);
- recommendation with confidence.
Apply the judgment and citation rules of the system prompt. Cite reproduction outputs as exact lines of
repro/step_NN.out.txt; checks you could not run go under not_run."""


class LLMError(RuntimeError):
    pass


RUN_PYTHON_TOOL = {
    "name": "run_python",
    "description": (
        "Execute a self-contained Python 3 script in a sandbox and return its stdout (and stderr on error). "
        "The variable PAPER_DIR (absolute path of the paper folder, read-only) is predefined; data files are under "
        "os.path.join(PAPER_DIR, 'data') etc. Available: pandas, numpy, scipy, openpyxl, xlrd, pyreadr, pymupdf. "
        "No network. Each call is a fresh process: re-load what you need. PRINT every number you want to cite. "
        "The script is saved as repro/step_NN.py and its output as repro/step_NN.out.txt; cite those files."
    ),
    "strict": True,
    "eager_input_streaming": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "purpose": {"type": "string", "description": "One line: which claim(s)/numbers this step checks."},
            "code": {"type": "string", "description": "Complete Python script."},
        },
        "required": ["purpose", "code"],
        "additionalProperties": False,
    },
}


LOOSE_JSON_NOTE = ("\n\nOUTPUT FORMAT: when you give your final answer (not a tool call), reply with ONE JSON object "
                   "and nothing else - no prose, no code fences. It must conform to this JSON schema (all required "
                   "keys present, enum values spelled exactly; escape every double quote inside a string as \\\" - "
                   "verbatim quotes from the paper often contain them):\n")


def _rebuild_message(r: dict):
    """A recorded Messages-API reply as the SDK object it was (so the conversation continues exactly as recorded)."""
    from anthropic.types import parsed_message
    from anthropic.types.beta import parsed_beta_message
    cls = parsed_beta_message.ParsedBetaMessage if "Beta" in r.get("cls", "") else parsed_message.ParsedMessage
    return cls.model_validate(r["data"])


class Claude:
    # schemas the API refused to compile for constrained decoding ("grammar too large"); shared by all instances
    _loose_schemas: set = set()
    strict_output = True  # constrained decoding available (False: schema always given in the prompt)

    def __init__(self, model: str, effort: str = "high", usage: Usage | None = None, use_fallbacks: bool = True,
                 max_tokens: int = 64000, log=None, step_effort: str | None = None, base_url: str | None = None,
                 api_key: str | None = None, strict_output: bool = True, timeout: float = 900):
        """base_url/api_key: another server speaking the Messages API (e.g. Ollama for local models).
        strict_output=False: always give the JSON schema in the prompt (servers without constrained decoding)."""
        extra = {k: v for k, v in (("base_url", base_url), ("api_key", api_key)) if v}
        self.client = anthropic.Anthropic(max_retries=4, timeout=timeout, **extra)
        self.strict_output = strict_output
        self.model = model
        self.effort = effort
        self.step_effort = step_effort or effort
        self.models_used: dict = {}
        self.usage = usage or Usage()
        self.use_fallbacks = use_fallbacks
        self.max_tokens = max_tokens
        self.log = log or (lambda *a, **k: None)

    # ---------------------------------------------------------------- core request
    def _request(self, system: str, messages: list, schema: dict | None, stage: str, tools: list | None = None,
                 tool_choice: dict | None = None, effort: str | None = None, started=None):
        """One streamed request. `started` (a threading.Event), if given, is set once the response has begun - the
        moment its prompt prefix is in the cache and an identical-prefix request can read it instead of writing it."""
        try:
            return self._request_once(system, messages, schema, stage, tools, tool_choice, effort, started)
        finally:
            if started is not None:
                started.set()  # also on errors: a waiting request must never hang

    def _request_once(self, system, messages, schema, stage, tools, tool_choice, effort, started):
        output_config = {"effort": effort or self.effort}
        skey = json.dumps(schema, sort_keys=True) if schema is not None else None
        if schema is not None and (not self.strict_output or skey in self._loose_schemas):
            # schema too large for constrained decoding on this model: ask for it in the prompt and parse the text
            system = system + LOOSE_JSON_NOTE + json.dumps(schema, separators=(",", ":"))
        elif schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": schemas.for_api(schema)}
        kwargs = dict(model=self.model, max_tokens=self.max_tokens, system=system, messages=messages,
                      output_config=output_config, cache_control={"type": "ephemeral"})
        if tools:
            kwargs["tools"] = tools
            if tool_choice:
                kwargs["tool_choice"] = tool_choice
        rec = recording.RECORDER
        if rec is not None and rec.replaying:  # a recorded run: the reply comes from the recording, never the network
            try:
                r = rec.get("anthropic", stage, kwargs)
            except recording.ReplayMiss:
                if "format" not in output_config:
                    raise
                # the recorded run had to give this schema in the prompt ("grammar too large"): do the same
                self._loose_schemas.add(skey)
                return self._request_once(system, messages, schema, stage, tools, tool_choice, effort, started)
            msg = _rebuild_message(r)
            if started is not None:
                started.set()
            self.models_used[msg.model or self.model] = self.models_used.get(msg.model or self.model, 0) + 1
            self.usage.add_replayed(stage)
            if msg.stop_reason == "refusal":
                raise LLMError("model refused (recorded)")
            return msg
        for attempt in range(3):
            try:
                stream = (self.client.beta.messages.stream(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
                          if self.use_fallbacks else self.client.messages.stream(**kwargs))
                with stream as s:
                    if started is not None:
                        next(iter(s), None)  # the first event (message_start): the prefix is cached by now
                        started.set()
                    msg = s.get_final_message()
                break
            except anthropic.BadRequestError as e:
                if self.use_fallbacks and "fallback" in str(e).lower():
                    self.log(f"  fallbacks not accepted ({e.message[:120]}); retrying without them")
                    self.use_fallbacks = False
                    continue
                # decided per request, not by the shared set: concurrent calls may all get this error at once
                if "format" in output_config and "grammar is too large" in str(e).lower():
                    if skey not in self._loose_schemas:
                        self.log(f"  [{stage}] schema too large for strict output on {self.model}; "
                                 "using prompt-specified JSON")
                        self._loose_schemas.add(skey)
                    return self._request_once(system, messages, schema, stage, tools, tool_choice, effort, started)
                raise LLMError(f"bad request: {e.message}") from e
            except (anthropic.APIConnectionError, anthropic.InternalServerError, anthropic.RateLimitError) as e:
                if attempt == 2:
                    raise LLMError(f"API unavailable: {e}") from e
                time.sleep(20 * (attempt + 1))
        served = getattr(msg, "model", self.model) or self.model
        self.models_used[served] = self.models_used.get(served, 0) + 1
        self.usage.add(served, msg.usage, stage)
        if rec is not None:
            rec.put("anthropic", stage, kwargs, {"cls": type(msg).__name__, "data": msg.model_dump(mode="json")})
        if msg.stop_reason == "refusal":
            raise LLMError(f"model refused ({getattr(msg, 'stop_details', None)})")
        return msg

    @staticmethod
    def _text(msg) -> str:
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")

    @staticmethod
    def _parse_json(text: str, tolerant: bool = False) -> dict:
        """tolerant: when the local repairs fail too, read it with _Tolerant (the last resort, after a corrected copy
        was already asked for)."""
        text = text.strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            a, b = text.find("{"), text.rfind("}")
            if a >= 0 and b > a:
                try:
                    return _loads_lenient(text[a:b + 1])
                except json.JSONDecodeError:
                    if not tolerant:
                        raise
                    return _loads_tolerant(text[a:b + 1])
            raise

    def _valid_json(self, text: str, schema: dict):
        """(data, why): the JSON object in `text`, conformed, if it parses and has no structural schema damage;
        otherwise (None, the reason it was not usable)."""
        if "{" not in text:
            return None, "no JSON"
        try:
            data = self._parse_json(text)
        except json.JSONDecodeError as e:
            return None, f"unparseable JSON ({e.msg} at char {e.pos})"
        issues = schema_issues(data, schema)
        if severe(issues):
            top = [i for i in issues if severe([i])]  # the structural ones decide; show them first
            return None, "schema issues: " + "; ".join(top[:3])
        return conform(data, schema), ""

    def _json_or_retry(self, system: str, messages: list, msg, schema: dict, stage: str, tools: list | None = None):
        """Parse the final JSON; if it is malformed (possible when the schema had to be given in the prompt), ask once
        for a corrected copy. `messages` must already end with the assistant turn that produced `msg`."""
        try:
            data = self._parse_json(self._text(msg))
            issues = schema_issues(data, schema)
            if not severe(issues):
                if issues:
                    self.log(f"  [{stage}] {len(issues)} small schema issue(s) fixed deterministically")
                return conform(data, schema)
            problem = ("does not match the required JSON schema:\n" + "\n".join(f"- {i}" for i in issues[:25])
                       + "\nReturn the DATA described by the schema, not the schema itself.")
        except json.JSONDecodeError as e:
            problem = f"is not valid JSON ({e.msg} at character {e.pos})."
        self.log(f"  [{stage}] reply {problem.splitlines()[0]} asking once for a corrected copy")
        messages.append({"role": "user", "content": f"Your last reply {problem}\nReply again with the same content as "
                         "ONE complete, valid JSON object only."})
        msg2 = self._request(system, messages, schema, stage, tools=tools,
                             tool_choice={"type": "none"} if tools else None)
        messages.append({"role": "assistant", "content": msg2.content})
        if msg2.stop_reason == "max_tokens":
            raise LLMError("corrected JSON truncated (max_tokens)")
        try:
            data = self._parse_json(self._text(msg2), tolerant=True)
        except json.JSONDecodeError as e:
            try:  # the corrected copy is no better: read the first reply as far as the structure allows
                data = self._parse_json(self._text(msg), tolerant=True)
                self.log(f"  [{stage}] corrected copy unreadable too; first reply read with the tolerant parser")
            except json.JSONDecodeError:
                raise LLMError(f"reply not valid JSON even after a corrected copy ({e.msg} at character {e.pos})") from e
        issues = schema_issues(data, schema)
        if issues:
            self.log(f"  [{stage}] {len(issues)} schema issue(s) left after the corrected copy; fixed deterministically")
        return conform(data, schema)

    # ---------------------------------------------------------------- structured single call (+ repair turns)
    supports_started_signal = True

    def structured(self, system: str, user_blocks: list, schema: dict, stage: str, effort: str | None = None,
                   started=None):
        """Returns (parsed_json, conversation) so the caller can append a repair turn. `started`: see _request."""
        messages = [{"role": "user", "content": user_blocks}]
        msg = self._request(system, messages, schema, stage, effort=effort,
                            **({"started": started} if started is not None else {}))
        if msg.stop_reason == "max_tokens":
            raise LLMError("output truncated (max_tokens)")
        messages.append({"role": "assistant", "content": msg.content})
        return self._json_or_retry(system, messages, msg, schema, stage), messages

    def continue_structured(self, system: str, messages: list, user_text: str, schema: dict, stage: str,
                            tools: list | None = None, effort: str | None = None):
        # a follow-up turn may use a different output schema (e.g. the small citation patch): see _no_thinking
        messages = [_no_thinking(m) for m in messages] + [{"role": "user", "content": user_text}]
        tools = [RUN_PYTHON_TOOL] if tools else None  # keep the tool list identical to the agent turn
        msg = self._request(system, messages, schema, stage, tools=tools,
                            tool_choice={"type": "none"} if tools else None, effort=effort)
        messages.append({"role": "assistant", "content": msg.content})
        return self._json_or_retry(system, messages, msg, schema, stage, tools), messages

    # ---------------------------------------------------------------- agent loop with run_python
    supports_late_context = True

    supports_split_final = True

    def _final_part(self, system: str, messages: list, schema: dict, note: str, stage: str, tools: list, effort):
        final = messages + [{"role": "user", "content": note}]
        try:  # keeping the earlier reasoning saves the model from re-deriving it
            msg = self._request(system, final, schema, stage, tools=tools, tool_choice={"type": "none"}, effort=effort)
        except LLMError as e:
            if "thinking" not in str(e).lower():
                raise
            final = [_no_thinking(m) for m in messages] + [{"role": "user", "content": note}]
            msg = self._request(system, final, schema, stage, tools=tools, tool_choice={"type": "none"}, effort=effort)
        if msg.stop_reason == "max_tokens":
            raise LLMError("final answer truncated (max_tokens)")
        final.append({"role": "assistant", "content": msg.content})
        return self._json_or_retry(system, final, msg, schema, stage, tools)

    def agent(self, system: str, user_blocks: list, schema: dict, sandbox, stage: str, max_steps: int = 14,
              trace: list | None = None, late_context=None, final_parts: tuple | None = None):
        """Two phases.
        1. Tool loop: the model runs Python with run_python, with no output format, and replies DONE when finished.
        2. Final answer: one call with no tool choice and the strict JSON schema, so the API guarantees valid JSON.
           (The review schema plus a free tool choice is too large for constrained decoding on small models; the
           schema alone compiles.)
        `late_context`, if given, is a callable returning text (e.g. the claims, extracted by a parallel call) that
        is added to the first tool result, or after a first DONE; so the agent can start before that text exists."""
        tools = [RUN_PYTHON_TOOL]
        messages = [{"role": "user", "content": user_blocks}]
        steps = 0
        pending = late_context
        while True:
            exhausted = steps >= max_steps
            if exhausted:  # tool results are the last message: add the instruction to it
                if isinstance(messages[-1]["content"], str):
                    messages[-1]["content"] = [{"type": "text", "text": messages[-1]["content"]}]
                messages[-1]["content"].append({"type": "text", "text": "The tool budget is exhausted. Do not call "
                                                "tools. Reply DONE."})
            msg = self._request(system, messages, None, stage, tools=tools,
                                tool_choice={"type": "none" if exhausted else "auto"}, effort=self.step_effort)
            messages.append({"role": "assistant", "content": msg.content})
            calls = [b for b in msg.content if getattr(b, "type", "") == "tool_use"]
            if msg.stop_reason == "max_tokens" and calls:
                messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": c.id, "is_error": True,
                     "content": "Your tool call was truncated (max_tokens). Send a shorter script."} for c in calls]})
                continue
            if not calls:
                if pending is not None:  # finished before seeing the late context: give it, allow more checks
                    messages.append({"role": "user", "content": pending() + "\n\nRun more checks with run_python "
                                     "if these claims need them; otherwise reply DONE."})
                    pending = None
                    continue
                break
            results = []
            for c in calls:
                inp = c.input if isinstance(c.input, dict) else {}
                code, purpose = inp.get("code"), inp.get("purpose", "")
                if not isinstance(code, str) or not code.strip():
                    results.append({"type": "tool_result", "tool_use_id": c.id, "is_error": True,
                                    "content": "INVALID_INPUT: 'code' must be a non-empty string."})
                    continue
                steps += 1
                r = sandbox.run(code, purpose)
                if trace is not None:
                    trace.append({"step": steps, "purpose": purpose, "file": r["file"], "ok": r["ok"],
                                  "output_head": r["output"][:400]})
                self.log(f"    [{sandbox.paper_id[:18]}] step {steps}: {purpose[:70]} -> {'ok' if r['ok'] else 'error'}")
                note = (f"Saved as {r['file']} (agent line k = file line k+{r['line_offset']}); output saved as "
                        f"{r.get('output_file', '')}. Tool calls left: {max(0, max_steps - steps)}. When your "
                        "checks are finished, reply DONE only: the review JSON is requested separately.\n")
                results.append({"type": "tool_result", "tool_use_id": c.id, "is_error": not r["ok"],
                                "content": note + r["output"]})
            if pending is not None:
                results.append({"type": "text", "text": pending()})
                pending = None
            messages.append({"role": "user", "content": results})
        # the model may have written the review already instead of DONE: keep it if it is valid and complete
        text = self._text(msg)
        early, why = self._valid_json(text, schema)
        self.log(f"    [{sandbox.paper_id[:18]}] {steps} step(s) done; final answer "
                 + ("taken from its last reply" if early is not None else
                    f"requested with the strict schema (last reply: {len(text):,} chars, {why})"))
        if early is not None:
            return early, messages
        # phase 2: the final JSON, schema-constrained (if the API rejects earlier thinking blocks because the output
        # format changed, they are dropped: allowed, as the last assistant turn is text only). Effort as
        # before the split: the step effort when the model stopped on its own, the full effort after the budget ran out.
        effort = self.effort if steps >= max_steps else self.step_effort
        if final_parts:
            # the answer is long and output tokens set the pace: its parts are written by parallel calls that read
            # the same cached conversation, then joined. The returned conversation ends with the joined answer.
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=len(final_parts)) as ex:
                futs = [ex.submit(self._final_part, system, messages, part, FINAL_PART_NOTES[i] + FINAL_ANSWER_NOTE,
                                  stage, tools, effort) for i, part in enumerate(final_parts)]
                joined: dict = {}
                for f in futs:
                    joined.update(f.result())
            return conform(joined, schema), messages + [
                {"role": "user", "content": FINAL_ANSWER_NOTE},
                {"role": "assistant", "content": [{"type": "text", "text": json.dumps(joined, ensure_ascii=False)}]}]
        final = messages + [{"role": "user", "content": FINAL_ANSWER_NOTE}]
        try:  # keeping the earlier reasoning saves the model from re-deriving it
            msg = self._request(system, final, schema, stage, tools=tools, tool_choice={"type": "none"}, effort=effort)
        except LLMError as e:
            if "thinking" not in str(e).lower():
                raise
            self.log(f"    [{sandbox.paper_id[:18]}] earlier thinking not accepted with the output schema; "
                     "final answer re-requested without it")
            final = [_no_thinking(m) for m in messages] + [{"role": "user", "content": FINAL_ANSWER_NOTE}]
            msg = self._request(system, final, schema, stage, tools=tools, tool_choice={"type": "none"}, effort=effort)
        if msg.stop_reason == "max_tokens":
            raise LLMError("final answer truncated (max_tokens)")
        final.append({"role": "assistant", "content": msg.content})
        return self._json_or_retry(system, final, msg, schema, stage, tools), final
