"""The OpenAI client wrapper against a fake HTTP transport (TEST_CASES.md U7.9).
Checks the request we send and how the reply is read. No network."""

import json

import httpx
import pytest
from openai import AsyncOpenAI

from app.config import settings
from app.support import llm
from app.support.tools import TOOL_SPECS


def completion(message: dict) -> dict:
    return {
        "id": "chatcmpl-1", "object": "chat.completion", "created": 0, "model": "test-model",
        "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
    }


@pytest.fixture
def fake_api(monkeypatch):
    """Points the wrapper at a fake API that replies with the given messages in turn."""

    def _install(*replies: dict) -> list[dict]:
        requests: list[dict] = []
        queue = list(replies)

        def handle(request: httpx.Request) -> httpx.Response:
            requests.append({"url": str(request.url), "body": json.loads(request.content)})
            return httpx.Response(200, json=completion(queue.pop(0)))

        client = AsyncOpenAI(
            api_key="test-key", base_url="https://llm.test/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        )
        monkeypatch.setattr(llm, "_client", client)
        monkeypatch.setattr(settings, "openai_model", "test-model")
        return requests

    return _install


async def test_chat_request_and_replies(fake_api):  # U7.9
    requests = fake_api(
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "get_order_status", "arguments": "{}"}},
        ]},
        {"role": "assistant", "content": "It's on the way."},
    )
    messages = [{"role": "user", "content": "Where is my order?"}]

    first = await llm.chat(messages, TOOL_SPECS)
    second = await llm.chat(messages, TOOL_SPECS)

    assert first.content is None
    assert [(c.id, c.name, c.arguments) for c in first.tool_calls] == [
        ("call_1", "get_order_status", "{}")
    ]
    assert (second.content, second.tool_calls) == ("It's on the way.", [])

    sent = requests[0]
    assert sent["url"] == "https://llm.test/v1/chat/completions"
    assert sent["body"]["model"] == "test-model"
    assert sent["body"]["temperature"] == 0
    assert sent["body"]["messages"] == messages
    assert [t["function"]["name"] for t in sent["body"]["tools"]] == [
        "get_order_status", "get_rider_location", "get_order_timeline", "classify_delay"
    ]


def test_enabled_only_with_a_key(monkeypatch):
    monkeypatch.setattr(settings, "openai_api_key", "  ")
    assert llm.llm_enabled() is False
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    assert llm.llm_enabled() is True
