"""OpenAI (GPT) backend with the same interface as ``llm.Claude``, over the Chat Completions API.

It speaks HTTP with the standard library (urllib), so no extra package is needed. The key is read from
OPENAI_API_KEY at run time and never written to disk or logged. Output schemas are enforced by the API (strict
JSON schema); the prompt prefix (system prompt + paper bundle) is cached by OpenAI automatically.
"""
from __future__ import annotations

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

import urllib.error
import urllib.request

from .jsoncheck import conform, schema_issues, severe
from . import recording
from .llm import FINAL_ANSWER_NOTE, FINAL_PART_NOTES, RUN_PYTHON_TOOL, LLMError, Usage

# $ per million tokens: (input, output including reasoning, cached input), OpenAI list prices. A model not listed is
# priced as the dearest one here; --price-in/--price-out override the table.
OPENAI_PRICES = {
    "gpt-6-luna": (0.10, 0.50, 0.01),
    "gpt-6.1-terra": (1.00, 5.00, 0.05),
    "gpt-6.2-sol": (2.00, 10.00, 0.10),
    "gpt-6.2-astra": (8.00, 40.00, 0.40),
    "gpt-5-nano": (0.05, 0.40, 0.005),
    "gpt-5-mini": (0.25, 2.00, 0.025),
    "gpt-5": (1.25, 10.00, 0.125),
    "gpt-5.4-nano": (0.20, 1.25, 0.02),
    "gpt-5.4-mini": (0.75, 4.50, 0.075),
    "default": (2.00, 10.00, 0.10),
}
BASE_URL = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")


def price_for(model: str):
    if model in OPENAI_PRICES:
        return OPENAI_PRICES[model]
    # a dated snapshot ("gpt-5-mini-2025-08-07") is priced as its model
    best = max((k for k in OPENAI_PRICES if k != "default" and model.startswith(k + "-")), key=len, default=None)
    return OPENAI_PRICES[best] if best else OPENAI_PRICES["default"]


def _text_of(blocks) -> str:
    if isinstance(blocks, str):
        return blocks
    return "\n\n".join(b.get("text", "") for b in blocks if isinstance(b, dict))


def _parse_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        a, b = text.find("{"), text.rfind("}")
        if a >= 0 and b > a:
            return json.loads(text[a:b + 1])
        raise


class OpenAI:
    supports_split_final = True
    supports_late_context = True

    def __init__(self, model: str = "gpt-6-luna", effort: str = "medium", usage: Usage | None = None,
                 max_tokens: int = 64000, log=None, price=None, step_effort: str | None = None, timeout: float = 900,
                 **_):
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise LLMError("OPENAI_API_KEY is not set")
        self._key, self.timeout = key, timeout
        self.model = model
        self.effort = effort
        self.step_effort = step_effort or effort
        self.usage = usage or Usage()
        self.max_tokens = max_tokens
        self.log = log or (lambda *a, **k: None)
        self.price = price or price_for(model)
        self.models_used: dict = {}
        self._no_effort = False   # the model does not take reasoning_effort (not a reasoning model)
        self._loose_schema = False  # the API refused the strict schema: ask for a JSON object instead
        self._tools_no_effort = False  # the model takes reasoning_effort only without function tools (gpt-6-luna)

    # ------------------------------------------------------------------ transport
    def _send(self, path: str, body: dict | None = None) -> tuple[int, dict, str]:
        """(status, headers, text) of one HTTPS request; POST when body is given."""
        req = urllib.request.Request(BASE_URL + path, data=None if body is None else json.dumps(body).encode("utf-8"),
                                     headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status, dict(r.headers), r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers or {}), e.read().decode("utf-8", "replace")

    def _account(self, data: dict, stage: str):
        u = data.get("usage") or {}
        cached = ((u.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0
        inp = (u.get("prompt_tokens") or 0) - cached
        out = u.get("completion_tokens") or 0
        p = self.price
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
        m = data.get("model") or self.model
        self.models_used[m] = self.models_used.get(m, 0) + 1

    def _post(self, body: dict, stage: str) -> dict:
        rec = recording.RECORDER
        if rec is not None and rec.replaying:  # a recorded run: the reply comes from the recording
            if self._no_effort:
                body.pop("reasoning_effort", None)
            r = rec.get("openai", stage, body)
            data, flags = r["data"], r.get("flags", {})
            for k, v in flags.items():  # how the client had adapted to the model when this reply was recorded
                setattr(self, k, v)
            m = data.get("model") or self.model
            self.models_used[m] = self.models_used.get(m, 0) + 1
            self.usage.add_replayed(stage)
            return data
        last = ""
        for attempt in range(8):
            if self._no_effort:
                body.pop("reasoning_effort", None)
            try:
                status, headers, text = self._send("/chat/completions", body)
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = f"{type(e).__name__}: {e}"
                self.log(f"    [{stage}] {last[:80]}; retrying")
                time.sleep(min(5 * (attempt + 1), 30))
                continue
            if status == 200:
                data = json.loads(text)
                self._account(data, stage)
                if rec is not None:
                    rec.put("openai", stage, body, {"data": data, "flags": {
                        "_no_effort": self._no_effort, "_tools_no_effort": self._tools_no_effort,
                        "_loose_schema": self._loose_schema}})
                return data
            msg = text[:600]
            last = f"OpenAI error {status}: {msg}"
            if status == 429 and "insufficient_quota" in msg:
                raise LLMError(last)
            if status in (429, 500, 502, 503, 504):
                retry = {k.lower(): v for k, v in headers.items()}.get("retry-after")
                wait = float(retry) if retry and retry.replace(".", "", 1).isdigit() else min(5 * 2 ** attempt, 60)
                self.log(f"    [{stage}] {status}; waiting {wait:.0f}s")
                time.sleep(wait)
                continue
            if status == 400 and "reasoning_effort" in msg and "tools" in msg.lower() and body.get("tools")                     and not self._tools_no_effort:
                self._tools_no_effort = True  # tool turns without reasoning; the final answer is asked without tools
                body["reasoning_effort"] = "none"
                continue
            if status == 400 and "reasoning_effort" in msg and "reasoning_effort" in body:
                self._no_effort = True
                continue
            if status == 400 and "max_completion_tokens" in msg and body.get("max_completion_tokens", 0) > 16384:
                self.max_tokens = 16384
                body["max_completion_tokens"] = 16384
                continue
            if status == 400 and "response_format" in msg and not self._loose_schema and "response_format" in body:
                self._loose_schema = True
                raise _SchemaRefused(msg)
            raise LLMError(last)
        raise LLMError(f"OpenAI kept failing: {last}")

    def _body(self, system: str, messages: list, schema: dict | None, stage: str, tools: list | None = None,
              tool_choice: str | None = None, effort: str | None = None) -> dict:
        body = {"model": self.model, "messages": [{"role": "system", "content": system}] + messages,
                "max_completion_tokens": self.max_tokens}
        lvl = effort or self.effort
        if lvl in ("low", "medium", "high") and not self._no_effort:
            body["reasoning_effort"] = "none" if (tools and self._tools_no_effort) else lvl
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice or "auto"
        if schema is not None:
            if self._loose_schema:
                body["response_format"] = {"type": "json_object"}
                note = ("\n\nReply with ONE JSON object only, matching this JSON schema:\n" + json.dumps(schema))
                last = dict(body["messages"][-1])
                last["content"] = (last.get("content") or "") + note
                body["messages"] = body["messages"][:-1] + [last]
            else:
                body["response_format"] = {"type": "json_schema",
                                           "json_schema": {"name": re.sub(r"\W", "_", stage)[:60] or "answer",
                                                           "schema": schema, "strict": True}}
        return body

    def _ask_json(self, system: str, messages: list, schema: dict, stage: str, tools=None, effort=None) -> tuple[dict, list]:
        """One schema-constrained answer; parsed, checked and conformed. Asks once for a corrected copy."""
        try:
            data = self._post(self._body(system, messages, schema, stage, tools, "none" if tools else None, effort), stage)
        except _SchemaRefused:
            data = self._post(self._body(system, messages, schema, stage, tools, "none" if tools else None, effort), stage)
        choice = data["choices"][0]
        if choice.get("finish_reason") == "length":
            raise LLMError("output truncated (max tokens)")
        text = choice["message"].get("content") or ""
        convo = messages + [{"role": "assistant", "content": text}]
        try:
            out = _parse_json(text)
            if not severe(schema_issues(out, schema)):
                return conform(out, schema), convo
            problem = "does not match the required JSON schema"
        except json.JSONDecodeError as e:
            problem = f"is not valid JSON ({e.msg})"
        self.log(f"  [{stage}] reply {problem}; asking once for a corrected copy")
        convo = convo + [{"role": "user", "content": f"Your last reply {problem}. Reply again with the same content "
                                                       "as ONE complete, valid JSON object only."}]
        data = self._post(self._body(system, convo, schema, stage, tools, "none" if tools else None, effort), stage)
        text = data["choices"][0]["message"].get("content") or ""
        convo = convo + [{"role": "assistant", "content": text}]
        return conform(_parse_json(text), schema), convo

    # ------------------------------------------------------------------ public interface (as llm.Claude)
    def structured(self, system, user_blocks, schema, stage, effort=None, started=None):
        return self._ask_json(system, [{"role": "user", "content": _text_of(user_blocks)}], schema, stage, effort=effort)

    def continue_structured(self, system, messages, user_text, schema, stage, tools=None, effort=None):
        return self._ask_json(system, list(messages) + [{"role": "user", "content": user_text}], schema, stage,
                              tools=self._tools() if tools else None, effort=effort)

    @staticmethod
    def _tools():
        return [{"type": "function", "function": {"name": RUN_PYTHON_TOOL["name"],
                                                  "description": RUN_PYTHON_TOOL["description"],
                                                  "parameters": RUN_PYTHON_TOOL["input_schema"], "strict": True}}]

    def agent(self, system, user_blocks, schema, sandbox, stage, max_steps=14, trace=None, late_context=None,
              final_parts=None):
        """As llm.Claude.agent: a tool loop that runs Python until the model replies DONE, then the final answer
        under the schema (in parallel parts when final_parts is given)."""
        tools = self._tools()
        messages = [{"role": "user", "content": _text_of(user_blocks)}]
        steps = 0
        pending = late_context
        while True:
            exhausted = steps >= max_steps
            if exhausted:
                messages.append({"role": "user", "content": "The tool budget is exhausted. Do not call tools. Reply DONE."})
            data = self._post(self._body(system, messages, None, stage, tools, "none" if exhausted else "auto",
                                         self.step_effort), stage)
            choice = data["choices"][0]
            msg = choice["message"]
            calls = msg.get("tool_calls") or []
            turn = {"role": "assistant", "content": msg.get("content") or ""}
            if calls:
                turn["tool_calls"] = [{"id": c["id"], "type": "function", "function": c["function"]} for c in calls]
            messages.append(turn)
            if not calls:
                if pending is not None:
                    messages.append({"role": "user", "content": pending() + "\n\nRun more checks with run_python if "
                                     "these claims need them; otherwise reply DONE."})
                    pending = None
                    continue
                break
            for c in calls:
                try:
                    inp = json.loads(c["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    inp = {}
                code, purpose = inp.get("code"), inp.get("purpose", "")
                if choice.get("finish_reason") == "length":
                    content = "Your tool call was truncated (max tokens). Send a shorter script."
                elif not isinstance(code, str) or not code.strip():
                    content = "INVALID_INPUT: 'code' must be a non-empty string."
                else:
                    steps += 1
                    r = sandbox.run(code, purpose)
                    if trace is not None:
                        trace.append({"step": steps, "purpose": purpose, "file": r["file"], "ok": r["ok"],
                                      "output_head": r["output"][:400]})
                    self.log(f"    [{sandbox.paper_id[:18]}] step {steps}: {purpose[:70]} -> {'ok' if r['ok'] else 'error'}")
                    content = (f"Saved as {r['file']} (agent line k = file line k+{r['line_offset']}); output saved as "
                               f"{r.get('output_file', '')}. Tool calls left: {max(0, max_steps - steps)}. When your "
                               "checks are finished, reply DONE only: the review JSON is requested separately.\n"
                               + r["output"])
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": content})
            if pending is not None:
                messages.append({"role": "user", "content": pending()})
                pending = None
        self.log(f"    [{sandbox.paper_id[:18]}] {steps} step(s) done; final answer requested with the strict schema")
        effort = self.effort if steps >= max_steps else self.step_effort
        if self._tools_no_effort:  # keep the reasoning for the answer that matters: ask it as plain text, no tools
            messages, tools = _flatten(messages), None
        if final_parts:
            with ThreadPoolExecutor(max_workers=len(final_parts)) as ex:
                futs = [ex.submit(self._ask_json, system, messages + [{"role": "user", "content": FINAL_PART_NOTES[i]
                                                                       + FINAL_ANSWER_NOTE}], part, stage, tools, effort)
                        for i, part in enumerate(final_parts)]
                joined: dict = {}
                for f in futs:
                    joined.update(f.result()[0])
            return conform(joined, schema), messages + [
                {"role": "user", "content": FINAL_ANSWER_NOTE},
                {"role": "assistant", "content": json.dumps(joined, ensure_ascii=False)}]
        return self._ask_json(system, messages + [{"role": "user", "content": FINAL_ANSWER_NOTE}], schema, stage,
                              tools, effort)


class _SchemaRefused(LLMError):
    pass


def _flatten(messages: list) -> list:
    """The tool loop as plain user/assistant text (script and output written out), for a request without tools."""
    out = []
    def add(role, text):
        if out and out[-1]["role"] == role:
            out[-1] = {"role": role, "content": out[-1]["content"] + "\n\n" + text}
        else:
            out.append({"role": role, "content": text})
    for m in messages:
        if m["role"] == "assistant" and m.get("tool_calls"):
            for c in m["tool_calls"]:
                try:
                    a = json.loads(c["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    a = {}
                add("assistant", ((m.get("content") or "") + "\n[run_python] " + str(a.get("purpose", "")) + "\n"
                                  + str(a.get("code", ""))).strip())
        elif m["role"] == "tool":
            add("user", "[run_python result]\n" + str(m["content"]))
        else:
            add(m["role"], m.get("content") or "")
    return out


def check_access(models) -> str | None:
    """Free start-up check that the key works and the model exists (lists the model; sends no paper data)."""
    x = OpenAI.__new__(OpenAI)
    x._key, x.timeout = os.environ.get("OPENAI_API_KEY"), 30
    try:
        for m in dict.fromkeys(m for m in models if m):
            status, _, text = x._send(f"/models/{m}")
            if status in (401, 403, 404):
                return f"{m}: {status} {text[:200]}"
    except (urllib.error.URLError, TimeoutError, OSError):
        return None
    return None
