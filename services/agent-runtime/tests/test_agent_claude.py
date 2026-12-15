"""ClaudeModel against a mocked transport: the request the SDK really sends, and how responses map to turns.
No network, no API key, no cost."""

from __future__ import annotations

import json
from typing import Any

import anthropic
import httpx2
import pytest

from agentrail_agent.loop import SYSTEM_PROMPT
from agentrail_agent.model import FALLBACK_BETA, ClaudeModel
from agentrail_agent.tools import TOOL_DEFINITIONS

pytestmark = pytest.mark.anyio


def message(content: list[dict[str, Any]], stop: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 120, "output_tokens": 30},
        **extra,
    }


def client_for(reply: dict[str, Any], seen: list[httpx2.Request]) -> anthropic.AsyncAnthropic:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=reply)

    return anthropic.AsyncAnthropic(
        api_key="test-key",
        base_url="http://anthropic.test",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )


async def test_request_shape_and_tool_turn() -> None:
    seen: list[httpx2.Request] = []
    reply = message(
        [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": "Fetching."},
            {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "fetch_resource",
                "input": {"url": "http://api.test/paid", "max_price": None},
            },
        ],
        "tool_use",
    )
    model = ClaudeModel(client_for(reply, seen), effort="medium")
    history: list[Any] = [{"role": "user", "content": "task"}]
    turn = await model.respond(system=SYSTEM_PROMPT, messages=history, tools=TOOL_DEFINITIONS)

    [req] = seen
    body = json.loads(req.content)
    assert body["model"] == "claude-opus-5-5"
    assert body["fallbacks"] == "default"
    assert FALLBACK_BETA in req.headers["anthropic-beta"]
    assert body["output_config"] == {"effort": "medium"}
    assert "thinking" not in body  # adaptive thinking is always on for this model; nothing to configure
    assert "temperature" not in body
    assert body["system"] == [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}]
    assert [t["name"] for t in body["tools"]] == ["fetch_resource", "budget_status"]
    assert all(t["strict"] for t in body["tools"])
    assert body["messages"] == history

    assert turn.stop_reason == "tool_use"
    assert turn.text == "Fetching."
    assert [(c.id, c.name, c.input) for c in turn.tool_calls] == [
        ("toolu_1", "fetch_resource", {"url": "http://api.test/paid", "max_price": None})
    ]
    assert (turn.input_tokens, turn.output_tokens) == (120, 30)
    assert [b.type for b in turn.content] == ["thinking", "text", "tool_use"]  # appended unchanged


async def test_refusal_maps_to_a_refused_turn() -> None:
    seen: list[httpx2.Request] = []
    reply = message([], "refusal", stop_details={"type": "refusal", "category": "cyber", "explanation": "x"})
    turn = await ClaudeModel(client_for(reply, seen)).respond(system="s", messages=[], tools=[])
    assert (turn.stop_reason, turn.refusal_category, turn.tool_calls) == ("refusal", "cyber", [])
