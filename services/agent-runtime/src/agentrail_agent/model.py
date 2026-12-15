"""LLM adapters: Claude through the Messages API, and a scripted model for CI (ADR-039).

The runtime hosts its own tool loop (`loop.py`): every payment needs a local mandate check and possibly a
human approval before the session key signs, and the key never leaves this process.

ClaudeModel: `claude-opus-5-5`, adaptive thinking (always on for this model), effort from configuration,
strict tool schemas, server-side refusal fallback (`fallbacks="default"`), the stable system prompt cached.
The assistant content is appended to the history unchanged (append-only history, so thinking blocks stay
valid).
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal, Protocol, cast

import anthropic
from anthropic.types.beta import BetaMessageParam, BetaToolUnionParam

DEFAULT_MODEL: Final = "claude-opus-5-5"
FALLBACK_BETA: Final = "server-side-fallback-2026-07-01"
Effort = Literal["low", "medium", "high", "xhigh", "max"]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: object


@dataclass(frozen=True)
class ModelTurn:
    stop_reason: str
    text: str
    tool_calls: list[ToolCall]
    content: Any  # appended to the history as the assistant message, unchanged
    input_tokens: int = 0
    output_tokens: int = 0
    refusal_category: str | None = None


class Model(Protocol):
    async def respond(
        self, *, system: str, messages: list[Any], tools: list[dict[str, Any]]
    ) -> ModelTurn: ...


class ClaudeModel:
    def __init__(
        self,
        client: anthropic.AsyncAnthropic | None = None,
        *,
        model: str = DEFAULT_MODEL,
        effort: Effort = "high",
        max_tokens: int = 16_000,
    ) -> None:
        self._client = client or anthropic.AsyncAnthropic()
        self.model = model
        self.effort: Effort = effort
        self.max_tokens = max_tokens

    async def respond(self, *, system: str, messages: list[Any], tools: list[dict[str, Any]]) -> ModelTurn:
        resp = await self._client.beta.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=cast(list[BetaMessageParam], messages),
            tools=cast(list[BetaToolUnionParam], tools),
            output_config={"effort": self.effort},
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        calls = [ToolCall(b.id, b.name, b.input) for b in resp.content if b.type == "tool_use"]
        text = "".join(b.text for b in resp.content if b.type == "text")
        category = None
        if resp.stop_reason == "refusal" and resp.stop_details is not None:
            category = resp.stop_details.category
        return ModelTurn(
            stop_reason=resp.stop_reason or "end_turn",
            text=text,
            tool_calls=calls,
            content=resp.content,
            input_tokens=resp.usage.input_tokens,
            output_tokens=resp.usage.output_tokens,
            refusal_category=category,
        )


@dataclass(frozen=True)
class Step:
    """One scripted assistant turn: tool calls (name, input) or a final text."""

    tool_calls: Sequence[tuple[str, object]] = ()
    text: str = ""
    stop_reason: str | None = None


@dataclass
class ScriptedModel:
    """Deterministic stand-in for the LLM (CI, red-team suite): no network, no key, no cost.

    `script` is either a list of steps, or a function of the conversation so far (to react to tool results,
    e.g. an "LLM" that obeys an injected instruction).
    """

    script: Sequence[Step] | Callable[[list[Any]], Step]
    calls: int = 0
    _ids: itertools.count[int] = field(default_factory=lambda: itertools.count(1))

    async def respond(self, *, system: str, messages: list[Any], tools: list[dict[str, Any]]) -> ModelTurn:
        if callable(self.script):
            step = self.script(messages)
        else:
            step = self.script[self.calls] if self.calls < len(self.script) else Step(text="done")
        self.calls += 1
        calls = [ToolCall(f"toolu_{next(self._ids):04d}", n, i) for n, i in step.tool_calls]
        content: list[dict[str, Any]] = []
        if step.text:
            content.append({"type": "text", "text": step.text})
        content += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls]
        stop = step.stop_reason or ("tool_use" if calls else "end_turn")
        return ModelTurn(stop, step.text, calls, content)
