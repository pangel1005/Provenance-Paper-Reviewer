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
import threading
import time
from dataclasses import dataclass, field

import anthropic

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
        p = PRICES.get(model) or next((v for k, v in PRICES.items() if model.startswith(k)), PRICES["claude-opus-5-5"])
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

    def as_dict(self):
        return {"calls": self.calls, "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cache_read_tokens": self.cache_read, "cache_write_tokens": self.cache_write,
                "cost_usd": round(self.cost_usd, 4),
                "by_stage": {k: {**v, "cost_usd": round(v["cost_usd"], 4)} for k, v in self.by_stage.items()}}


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
                   "keys present, enum values spelled exactly):\n")


class Claude:
    # schemas the API refused to compile for constrained decoding ("grammar too large"); shared by all instances
    _loose_schemas: set = set()

    def __init__(self, model: str, effort: str = "high", usage: Usage | None = None, use_fallbacks: bool = True,
                 max_tokens: int = 64000, log=None, step_effort: str | None = None):
        self.client = anthropic.Anthropic(max_retries=4, timeout=900)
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
                 tool_choice: dict | None = None, effort: str | None = None):
        output_config = {"effort": effort or self.effort}
        skey = json.dumps(schema, sort_keys=True) if schema is not None else None
        if schema is not None and skey in self._loose_schemas:
            # schema too large for constrained decoding on this model: ask for it in the prompt and parse the text
            system = system + LOOSE_JSON_NOTE + json.dumps(schema, separators=(",", ":"))
        elif schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        kwargs = dict(model=self.model, max_tokens=self.max_tokens, system=system, messages=messages,
                      output_config=output_config, cache_control={"type": "ephemeral"})
        if tools:
            kwargs["tools"] = tools
            if tool_choice:
                kwargs["tool_choice"] = tool_choice
        for attempt in range(3):
            try:
                if self.use_fallbacks:
                    with self.client.beta.messages.stream(betas=[FALLBACK_BETA], fallbacks="default", **kwargs) as s:
                        msg = s.get_final_message()
                else:
                    with self.client.messages.stream(**kwargs) as s:
                        msg = s.get_final_message()
                break
            except anthropic.BadRequestError as e:
                if self.use_fallbacks and "fallback" in str(e).lower():
                    self.log(f"  fallbacks not accepted ({e.message[:120]}); retrying without them")
                    self.use_fallbacks = False
                    continue
                if schema is not None and "grammar is too large" in str(e).lower() and skey not in self._loose_schemas:
                    self.log(f"  [{stage}] schema too large for strict output on {self.model}; using prompt-specified JSON")
                    self._loose_schemas.add(skey)
                    return self._request(system, messages, schema, stage, tools, tool_choice, effort)
                raise LLMError(f"bad request: {e.message}") from e
            except (anthropic.APIConnectionError, anthropic.InternalServerError, anthropic.RateLimitError) as e:
                if attempt == 2:
                    raise LLMError(f"API unavailable: {e}") from e
                time.sleep(20 * (attempt + 1))
        served = getattr(msg, "model", self.model) or self.model
        self.models_used[served] = self.models_used.get(served, 0) + 1
        self.usage.add(served, msg.usage, stage)
        if msg.stop_reason == "refusal":
            raise LLMError(f"model refused ({getattr(msg, 'stop_details', None)})")
        return msg

    @staticmethod
    def _text(msg) -> str:
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")

    @staticmethod
    def _parse_json(text: str) -> dict:
        text = text.strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            a, b = text.find("{"), text.rfind("}")
            if a >= 0 and b > a:
                return json.loads(text[a:b + 1])
            raise

    def _json_or_retry(self, system: str, messages: list, msg, schema: dict, stage: str, tools: list | None = None):
        """Parse the final JSON; if it is malformed (possible when the schema had to be given in the prompt), ask once
        for a corrected copy. `messages` must already end with the assistant turn that produced `msg`."""
        try:
            return self._parse_json(self._text(msg))
        except json.JSONDecodeError as e:
            self.log(f"  [{stage}] invalid JSON ({e.msg} at char {e.pos}); asking once for a corrected copy")
            messages.append({"role": "user", "content": f"Your last reply is not valid JSON ({e.msg} at character "
                             f"{e.pos}). Reply again with the same content as ONE complete, valid JSON object only."})
            msg2 = self._request(system, messages, schema, stage, tools=tools,
                                 tool_choice={"type": "none"} if tools else None)
            messages.append({"role": "assistant", "content": msg2.content})
            if msg2.stop_reason == "max_tokens":
                raise LLMError("corrected JSON truncated (max_tokens)")
            return self._parse_json(self._text(msg2))

    # ---------------------------------------------------------------- structured single call (+ repair turns)
    def structured(self, system: str, user_blocks: list, schema: dict, stage: str, effort: str | None = None):
        """Returns (parsed_json, conversation) so the caller can append a repair turn."""
        messages = [{"role": "user", "content": user_blocks}]
        msg = self._request(system, messages, schema, stage, effort=effort)
        if msg.stop_reason == "max_tokens":
            raise LLMError("output truncated (max_tokens)")
        messages.append({"role": "assistant", "content": msg.content})
        return self._json_or_retry(system, messages, msg, schema, stage), messages

    def continue_structured(self, system: str, messages: list, user_text: str, schema: dict, stage: str,
                            tools: list | None = None, effort: str | None = None):
        messages = messages + [{"role": "user", "content": user_text}]
        tools = [RUN_PYTHON_TOOL] if tools else None  # keep the tool list identical to the agent turn
        msg = self._request(system, messages, schema, stage, tools=tools,
                            tool_choice={"type": "none"} if tools else None, effort=effort)
        messages.append({"role": "assistant", "content": msg.content})
        return self._json_or_retry(system, messages, msg, schema, stage, tools), messages

    # ---------------------------------------------------------------- agent loop with run_python
    def agent(self, system: str, user_blocks: list, schema: dict, sandbox, stage: str, max_steps: int = 14,
              trace: list | None = None):
        tools = [RUN_PYTHON_TOOL]
        messages = [{"role": "user", "content": user_blocks}]
        steps = 0
        while True:
            budget_left = max_steps - steps
            choice = {"type": "none"} if budget_left <= 0 else {"type": "auto"}
            if budget_left <= 0:
                messages.append({"role": "user", "content": "The tool budget is exhausted. Do not call tools. "
                                 "Write the final JSON now, using only the evidence gathered so far; mark checks you "
                                 "could not run under not_run."})
            # intermediate steps (writing the next script) use step_effort; the final answer uses the full effort
            msg = self._request(system, messages, schema, stage, tools=tools, tool_choice=choice,
                                effort=self.effort if budget_left <= 0 else self.step_effort)
            messages.append({"role": "assistant", "content": msg.content})
            calls = [b for b in msg.content if getattr(b, "type", "") == "tool_use"]
            if msg.stop_reason == "max_tokens" and calls:
                messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": c.id, "is_error": True,
                     "content": "Your tool call was truncated (max_tokens). Send a shorter script."} for c in calls]})
                continue
            if not calls:
                text = self._text(msg)
                if msg.stop_reason == "max_tokens":
                    raise LLMError("final answer truncated (max_tokens)")
                return self._json_or_retry(system, messages, msg, schema, stage, tools), messages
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
                        f"{r.get('output_file', '')}. Tool calls left: {max(0, max_steps - steps)}.\n")
                results.append({"type": "tool_result", "tool_use_id": c.id, "is_error": not r["ok"],
                                "content": note + r["output"]})
            messages.append({"role": "user", "content": results})
