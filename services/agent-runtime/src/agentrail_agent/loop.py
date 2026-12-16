"""The agent loop: model turn -> run the requested tools -> return their results, until the model is done.

Stop reasons are checked before any tool runs: a refused or truncated turn never executes its tool calls.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final

from agentrail_agent.agents import RESEARCH
from agentrail_agent.model import Model
from agentrail_agent.tools import Toolbox

SYSTEM_PROMPT: Final = RESEARCH.system_prompt  # the default (research) profile's prompt


@dataclass
class RunResult:
    status: str  # done | refused | truncated | max_turns
    text: str
    turns: int
    spent: int
    payments: list[dict[str, Any]] = field(default_factory=list)
    refusal_category: str | None = None
    transcript: list[Any] = field(default_factory=list)  # everything the model saw (audits, red team)


async def run_task(task: str, *, model: Model, toolbox: Toolbox, max_turns: int = 16) -> RunResult:
    tel = toolbox.telemetry
    messages: list[Any] = [{"role": "user", "content": task}]
    tel.event(
        "task_started", profile=toolbox.profile.name, max_turns=max_turns, task_budget=toolbox.task.limit
    )
    status, text, category, turns = "max_turns", "", None, 0
    while turns < max_turns:
        turns += 1
        turn = await model.respond(
            system=toolbox.profile.system_prompt, messages=messages, tools=toolbox.definitions
        )
        tel.llm_tokens.inc({"direction": "input"}, turn.input_tokens)
        tel.llm_tokens.inc({"direction": "output"}, turn.output_tokens)
        messages.append({"role": "assistant", "content": turn.content})
        text = turn.text or text
        if turn.stop_reason == "refusal":
            status, category = "refused", turn.refusal_category
            break
        if turn.stop_reason == "max_tokens":
            status = "truncated"
            break
        if turn.stop_reason == "pause_turn":
            continue
        if not turn.tool_calls:
            status = "done"
            break
        results = []
        for call in turn.tool_calls:
            out = await toolbox.run(call.name, call.input)
            tel.event("tool_call", tool=call.name, is_error=out.is_error)
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": out.content,
                    "is_error": out.is_error,
                }
            )
        messages.append({"role": "user", "content": results})
    payments = [e for e in tel.events if e["event"] in ("payment_settled", "compute_paid")]
    tel.event("task_finished", status=status, turns=turns, spent=toolbox.task.spent, payments=len(payments))
    return RunResult(status, text, turns, toolbox.task.spent, payments, category, messages)
