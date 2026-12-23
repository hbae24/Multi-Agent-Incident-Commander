"""Provider-agnostic chat interface.

Agents talk to a tiny ``ChatClient`` protocol (chat with tools, structured output) rather than to
LangChain directly. That keeps the agent loop testable with a scripted fake, and lets the backing
provider be OpenAI, Anthropic or anything ``langchain.chat_models.init_chat_model`` supports.

NOTE: verify the model identifier strings against your provider's current documentation; they are
configuration, not code (IC_LLM_MODEL, e.g. "openai:<model>" or "anthropic:<model>").
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class ChatResult:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    duration_ms: int = 0


class ChatClient(Protocol):
    model_name: str

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> ChatResult: ...

    def structured(self, messages: list[dict[str, Any]], schema: type[BaseModel]) -> tuple[BaseModel, ChatResult]: ...


def cost_usd(input_tokens: int, output_tokens: int) -> float | None:
    """Cost is only reported when the operator configures prices; we never guess them."""
    pin, pout = os.getenv("IC_LLM_INPUT_USD_PER_MTOK"), os.getenv("IC_LLM_OUTPUT_USD_PER_MTOK")
    if not pin or not pout:
        return None
    return round(input_tokens / 1e6 * float(pin) + output_tokens / 1e6 * float(pout), 6)


class LangChainChatClient:
    def __init__(self, model: str, temperature: float = 0.0, timeout: float = 60.0, max_retries: int = 2):
        from langchain.chat_models import init_chat_model  # imported lazily: optional at runtime
        self.model_name = model
        self._llm = init_chat_model(model, temperature=temperature, timeout=timeout, max_retries=max_retries)

    @staticmethod
    def _to_lc(messages: list[dict[str, Any]]):
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
        out = []
        for m in messages:
            r = m["role"]
            if r == "system":
                out.append(SystemMessage(m["content"]))
            elif r == "user":
                out.append(HumanMessage(m["content"]))
            elif r == "assistant":
                out.append(AIMessage(content=m.get("content") or "", tool_calls=[
                    {"id": tc["id"], "name": tc["name"], "args": tc["args"]} for tc in m.get("tool_calls", [])]))
            elif r == "tool":
                out.append(ToolMessage(content=m["content"], tool_call_id=m["tool_call_id"]))
        return out

    @staticmethod
    def _usage(msg) -> tuple[int, int]:
        u = getattr(msg, "usage_metadata", None) or {}
        return int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))

    def chat(self, messages, tools=None) -> ChatResult:
        t0 = time.perf_counter()
        llm = self._llm.bind_tools(tools) if tools else self._llm
        msg = llm.invoke(self._to_lc(messages))
        i, o = self._usage(msg)
        content = msg.content if isinstance(msg.content, str) else json.dumps(msg.content)
        return ChatResult(content=content, tool_calls=[ToolCall(tc["id"], tc["name"], tc.get("args") or {}) for tc in (msg.tool_calls or [])],
                          input_tokens=i, output_tokens=o, model=self.model_name, duration_ms=int((time.perf_counter() - t0) * 1000))

    def structured(self, messages, schema):
        t0 = time.perf_counter()
        res = self._llm.with_structured_output(schema, include_raw=True).invoke(self._to_lc(messages))
        raw, parsed, err = res.get("raw"), res.get("parsed"), res.get("parsing_error")
        i, o = self._usage(raw) if raw is not None else (0, 0)
        meta = ChatResult(content="", input_tokens=i, output_tokens=o, model=self.model_name, duration_ms=int((time.perf_counter() - t0) * 1000))
        if parsed is None:
            raise ValueError(f"structured output failed validation: {err}")
        if isinstance(parsed, dict):
            parsed = schema.model_validate(parsed)
        return parsed, meta


class ScriptedChatClient:
    """Deterministic fake for tests: replays queued responses."""

    def __init__(self, chat_responses: list[ChatResult] | None = None, structured_responses: list[Any] | None = None):
        self.model_name = "scripted"
        self.chat_responses = list(chat_responses or [])
        self.structured_responses = list(structured_responses or [])
        self.calls: list[dict] = []

    def chat(self, messages, tools=None) -> ChatResult:
        self.calls.append({"kind": "chat", "messages": messages, "tools": [t["function"]["name"] for t in tools or []]})
        return self.chat_responses.pop(0) if self.chat_responses else ChatResult(content="done", input_tokens=10, output_tokens=5)

    def structured(self, messages, schema):
        self.calls.append({"kind": "structured", "schema": schema.__name__})
        if not self.structured_responses:
            raise ValueError("no scripted structured response left")
        r = self.structured_responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return (schema.model_validate(r) if isinstance(r, dict) else r), ChatResult(content="", input_tokens=20, output_tokens=10)


def build_client_from_env() -> ChatClient | None:
    model = os.getenv("IC_LLM_MODEL")
    if not model or os.getenv("IC_REASONER", "").lower() == "heuristic":
        return None
    return LangChainChatClient(model)
