"""
Thin wrapper around an OpenAI-compatible chat API (tool calling).

Works with OpenAI itself or any compatible provider: set OPENAI_BASE_URL and
OPENAI_MODEL. With OPENAI_API_KEY empty, the LLM is off and support answers
come from templates instead.

Kept tiny on purpose, so tests can replace chat() with a fake model.
"""

from dataclasses import dataclass, field

from openai import AsyncOpenAI

from app.config import settings

_client: AsyncOpenAI | None = None


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON text, as sent by the model (our tools ignore it)


@dataclass
class Reply:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)


def llm_enabled() -> bool:
    return bool(settings.openai_api_key.strip())


def _get_client() -> AsyncOpenAI:
    global _client
    if _client is None:
        _client = AsyncOpenAI(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            timeout=settings.llm_timeout_seconds,
            max_retries=1,
        )
    return _client


async def chat(messages: list[dict], tools: list[dict]) -> Reply:
    """One model turn: either a final answer or a request to call tools."""
    response = await _get_client().chat.completions.create(
        model=settings.openai_model,
        messages=messages,
        tools=tools,
        temperature=0,  # factual answers, not creative ones
    )
    message = response.choices[0].message
    return Reply(
        content=message.content,
        tool_calls=[
            ToolCall(id=call.id, name=call.function.name, arguments=call.function.arguments)
            for call in message.tool_calls or []
        ],
    )
