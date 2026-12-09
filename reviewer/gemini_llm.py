"""Google Gemini backend with the same interface as ``llm.Claude``.

Key read from GEMINI_API_KEY (or GOOGLE_API_KEY). Never written to disk.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from .llm import LLMError, Usage

# $ per million tokens (input, output incl. thinking, cached input). Gemini list prices vary by model and
# tier; the free tier is $0. Override with --price-in/--price-out when you know your tier's price.
# gemini-4-hydrogen: published Standard-tier price (flat to 1M context; implicit-cache reads $0.075).
# The other models are estimates (about half for Flash, a fifth for Flash-Lite) used only for the cost report.
GEMINI_PRICES = {
    "gemini-4-hydrogen": (1.50, 7.50, 0.075),
    "gemini-3.1-flash-lite": (0.30, 1.50, 0.015),
    "gemini-3.5-flash-lite": (0.30, 1.50, 0.015),
    "gemini-3.5-flash": (0.75, 3.75, 0.0375),
    "default": (0.75, 3.75, 0.0375),
}


def _strip_for_gemini(schema):
    """Gemini's response_json_schema accepts a JSON-Schema subset; drop keys it may reject."""
    if isinstance(schema, dict):
        return {k: _strip_for_gemini(v) for k, v in schema.items() if k not in ("additionalProperties", "strict")}
    if isinstance(schema, list):
        return [_strip_for_gemini(v) for v in schema]
    return schema


DEFAULT_FALLBACKS = ["gemini-3.6-flash", "gemini-3.5-flash", "gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.1-flash-lite"]
_EXHAUSTED: set = set()          # models whose daily quota is used up (shared by all worker threads)
_EXHAUSTED_LOCK = threading.Lock()
SKIP_SIG = b"skip_thought_signature_validator"


def _sanitize_for_switch(contents: list) -> list:
    """Thought signatures are model-specific: drop thoughts and neutralise signatures before changing model."""
    out = []
    for c in contents:
        parts = []
        for p in (c.parts or []):
            if getattr(p, "thought", False):
                continue
            sig = SKIP_SIG if getattr(p, "function_call", None) else None
            parts.append(p.model_copy(update={"thought_signature": sig}))
        if parts:
            out.append(types.Content(role=c.role, parts=parts))
    return out


class Gemini:
    def __init__(self, model: str = "gemini-4-hydrogen", effort: str = "high", usage: Usage | None = None,
                 max_tokens: int = 65536, log=None, price=None, fallbacks: list | None = None,
                 step_effort: str | None = None, **_):
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            raise LLMError("GEMINI_API_KEY is not set")
        self.client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=600_000))
        self.model = model
        self.chain = [model] + [m for m in (DEFAULT_FALLBACKS if fallbacks is None else fallbacks) if m != model]
        self.current = None
        self.models_used: dict = {}
        self.effort = effort
        self.step_effort = step_effort or effort
        self.usage = usage or Usage()
        self.max_tokens = max_tokens
        self.log = log or (lambda *a, **k: None)
        self.price_override = price

    # ------------------------------------------------------------------ helpers
    def _config(self, system, schema=None, tools=None, tool_mode=None, effort=None):
        kw = dict(system_instruction=system, max_output_tokens=self.max_tokens,
                  automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
        lvl = effort or self.effort
        if lvl in ("low", "medium", "high"):
            kw["thinking_config"] = types.ThinkingConfig(thinking_level=lvl)
        if schema is not None:
            kw["response_mime_type"] = "application/json"
            kw["response_json_schema"] = _strip_for_gemini(schema)
        if tools:
            kw["tools"] = tools
            if tool_mode:
                kw["tool_config"] = types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode=tool_mode))
        return types.GenerateContentConfig(**kw)

    def _account(self, resp, stage):
        u = resp.usage_metadata
        if not u:
            return
        cached = u.cached_content_token_count or 0
        inp = (u.prompt_token_count or 0) - cached
        out = (u.candidates_token_count or 0) + (u.thoughts_token_count or 0)
        p = self.price_override or GEMINI_PRICES.get(self.current or self.model, GEMINI_PRICES["default"])
        cost = (inp * p[0] + out * p[1] + cached * p[2]) / 1e6
        with self.usage.lock:
            self.usage.calls += 1
            self.usage.input_tokens += inp
            self.usage.output_tokens += out
            self.usage.cache_read += cached
            self.usage.cost_usd += cost
            s = self.usage.by_stage.setdefault(stage, {"calls": 0, "cost_usd": 0.0, "input": 0, "output": 0, "cache_read": 0})
            s["calls"] += 1
            s["cost_usd"] += cost
            s["input"] += inp
            s["output"] += out
            s["cache_read"] += cached

    def _pick_model(self, skip: set) -> str | None:
        with _EXHAUSTED_LOCK:
            for m in self.chain:
                if m not in _EXHAUSTED and m not in skip:
                    return m
        return None

    def _generate(self, contents, config, stage):
        """``contents`` may be rewritten in place when we have to switch model (thought signatures)."""
        last = None
        busy: dict = {}          # model -> consecutive 503/500 count in this call
        skip: set = set()
        for attempt in range(30):
            model = self._pick_model(skip) or self._pick_model(set())
            if model is None:
                raise LLMError("every model in the fallback chain is out of quota for today")
            if self.current is not None and model != self.current:
                self.log(f"    [{stage}] switching model {self.current} -> {model}")
                contents[:] = _sanitize_for_switch(contents)
            self.current = model
            try:
                resp = self.client.models.generate_content(model=model, contents=contents, config=config)
                self.models_used[model] = self.models_used.get(model, 0) + 1
                self._account(resp, stage)
                if not resp.candidates:
                    fb = getattr(resp, "prompt_feedback", None)
                    raise LLMError(f"no candidates returned (blocked? {fb})")
                fr = str(resp.candidates[0].finish_reason or "")
                if "SAFETY" in fr or "PROHIBITED" in fr or "RECITATION" in fr:
                    raise LLMError(f"response blocked: {fr}")
                return resp
            except genai_errors.APIError as e:
                last = e
                code = getattr(e, "code", 0) or 0
                msg = str(e)
                if code == 429:
                    m = re.search(r"retry in ([\d.]+)s|retryDelay['\"]?:\s*['\"]?(\d+)", msg)
                    wait = float(next(g for g in m.groups() if g)) + 2 if m else 30.0
                    if wait > 120 or "limit: 0" in msg or "PerDay" in msg:
                        with _EXHAUSTED_LOCK:
                            _EXHAUSTED.add(model)
                        self.log(f"    [{stage}] {model}: quota exhausted (retry in {wait / 3600:.1f} h); trying next model")
                        continue
                    self.log(f"    [{stage}] {model}: rate limited; waiting {wait:.0f}s")
                    time.sleep(wait)
                    continue
                if code in (500, 502, 503, 504):
                    busy[model] = busy.get(model, 0) + 1
                    if busy[model] >= 3:
                        skip.add(model)  # overloaded right now: try another model for this call
                    wait = min(10 * busy[model], 60)
                    self.log(f"    [{stage}] {model}: {code} (busy); waiting {wait}s")
                    time.sleep(wait)
                    continue
                if code == 400 and "signature" in msg.lower() and contents:
                    contents[:] = _sanitize_for_switch(contents)
                    continue
                raise LLMError(f"Gemini error {code}: {msg[:300]}") from e
            except (TimeoutError, OSError) as e:  # network timeouts: treat like an overloaded model
                last = e
                busy[model] = busy.get(model, 0) + 2
                if busy[model] >= 3:
                    skip.add(model)
                self.log(f"    [{stage}] {model}: {type(e).__name__}; retrying")
                continue
            except Exception as e:
                if "timeout" in type(e).__name__.lower() or "timed out" in str(e).lower():
                    last = e
                    skip.add(model)
                    self.log(f"    [{stage}] {model}: timeout; trying another model")
                    continue
                raise
        raise LLMError(f"Gemini kept failing: {last}")

    @staticmethod
    def _text(resp) -> str:
        content = resp.candidates[0].content
        parts = (content.parts or []) if content else []
        return "".join(p.text for p in parts if getattr(p, "text", None) and not getattr(p, "thought", False))

    @staticmethod
    def _parse_json(text: str) -> dict:
        text = text.strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            a, b = text.find("{"), text.rfind("}")
            if a >= 0 and b > a:
                return json.loads(text[a:b + 1])
            raise LLMError(f"model did not return JSON: {text[:200]}")

    @staticmethod
    def _user(blocks) -> types.Content:
        if isinstance(blocks, str):
            blocks = [{"type": "text", "text": blocks}]
        return types.Content(role="user", parts=[types.Part(text=b["text"]) for b in blocks])

    # ------------------------------------------------------------------ public interface
    def structured(self, system, user_blocks, schema, stage, effort=None):
        contents = [self._user(user_blocks)]
        resp = self._generate(contents, self._config(system, schema, effort=effort), stage)
        contents.append(resp.candidates[0].content)
        return self._parse_json(self._text(resp)), contents

    def continue_structured(self, system, messages, user_text, schema, stage, tools=None, effort=None):
        contents = list(messages) + [self._user(user_text)]
        cfg = self._config(system, schema, tools=self._tools() if tools else None, tool_mode="NONE" if tools else None, effort=effort)
        resp = self._generate(contents, cfg, stage)
        contents.append(resp.candidates[0].content)
        return self._parse_json(self._text(resp)), contents

    def _tools(self):
        from .llm import RUN_PYTHON_TOOL
        fd = types.FunctionDeclaration(name=RUN_PYTHON_TOOL["name"], description=RUN_PYTHON_TOOL["description"],
                                       parameters_json_schema=_strip_for_gemini(RUN_PYTHON_TOOL["input_schema"]))
        return [types.Tool(function_declarations=[fd])]

    def agent(self, system, user_blocks, schema, sandbox, stage, max_steps=14, trace=None):
        tools = self._tools()
        contents = [self._user(user_blocks)]
        steps, nudges = 0, 0
        while True:
            if steps >= max_steps:
                break
            # tool-calling steps (write the next script) use step_effort; the final review uses the full effort
            resp = self._generate(contents, self._config(system, None, tools=tools, tool_mode="AUTO", effort=self.step_effort), stage)
            content = resp.candidates[0].content
            if content is None or not content.parts:
                nudges += 1
                if nudges > 2:
                    break
                contents.append(self._user("Continue: call run_python for the next check, or say DONE if finished."))
                continue
            contents.append(content)
            calls = [p.function_call for p in content.parts if getattr(p, "function_call", None)]
            if not calls:
                break  # model is done investigating
            parts = []
            for fc in calls:
                args = dict(fc.args or {})
                code, purpose = args.get("code"), args.get("purpose", "")
                if not isinstance(code, str) or not code.strip():
                    out = {"error": "INVALID_INPUT: 'code' must be a non-empty string."}
                else:
                    steps += 1
                    r = sandbox.run(code, purpose)
                    if trace is not None:
                        trace.append({"step": steps, "purpose": purpose, "file": r["file"], "ok": r["ok"],
                                      "output_head": r["output"][:400]})
                    self.log(f"    [{sandbox.paper_id[:18]}] step {steps}: {purpose[:70]} -> {'ok' if r['ok'] else 'error'}")
                    out = {"saved_as": r["file"], "output_file": r.get("output_file", ""),
                           "line_offset": f"agent line k = file line k+{r['line_offset']}",
                           "ok": r["ok"], "tool_calls_left": max(0, max_steps - steps), "output": r["output"]}
                parts.append(types.Part.from_function_response(name=fc.name, response=out))
            contents.append(types.Content(role="user", parts=parts))
        # final structured answer (tools declared but disabled so history with function calls stays valid)
        final_prompt = ("Investigation finished. Now write the FINAL review JSON exactly following the schema, using only "
                        "evidence from the materials and from the repro files you produced. Checks you could not run go "
                        "under data_code_check.not_run.")
        cfg = self._config(system, schema, tools=tools, tool_mode="NONE")
        contents.append(self._user(final_prompt))
        resp = self._generate(contents, cfg, stage)
        contents.append(resp.candidates[0].content)
        return self._parse_json(self._text(resp)), contents
