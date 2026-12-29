"""One place that talks to the language model. Callers pass a JSON schema and must still check the answer."""
import json
import logging
from typing import Any

import httpx

from app.core.config import settings

logger = logging.getLogger("yatra.llm")

_GEMINI_FALLBACKS = ("gemini-2.5-flash", "gemini-flash-lite-latest", "gemini-flash-latest")


def available() -> bool:
    return bool(settings.openai_api_key or settings.gemini_api_key)


def obj(**properties: Any) -> dict[str, Any]:
    """A strict object schema: every key is required and nothing else is allowed."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def nullable(kind: str) -> dict[str, Any]:
    return {"type": [kind, "null"]}


def enum(*values: str, optional: bool = False) -> dict[str, Any]:
    if optional:
        return {"type": ["string", "null"], "enum": [*values, None]}
    return {"type": "string", "enum": list(values)}


def _ask_openai(system: str, user: str, schema: dict[str, Any], name: str, timeout: float) -> dict[str, Any]:
    with httpx.Client(timeout=timeout) as client:
        res = client.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            json={
                "model": settings.openai_model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "response_format": {
                    "type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema},
                },
                "temperature": 0.2,
            },
        )
        res.raise_for_status()
        message = res.json()["choices"][0]["message"]
        if message.get("refusal"):
            raise ValueError("the model declined to answer")
        return json.loads(message["content"])


def _ask_gemini(system: str, user: str, schema: dict[str, Any], timeout: float) -> tuple[dict[str, Any], str]:
    prompt = f"{system}\nAnswer with JSON matching this schema exactly:\n{json.dumps(schema)}\n\n{user}"
    last: Exception = ValueError("no Gemini model answered")
    with httpx.Client(timeout=timeout) as client:
        for model in dict.fromkeys(m for m in (settings.gemini_model, *_GEMINI_FALLBACKS) if m):
            try:
                res = client.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": settings.gemini_api_key},
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
                    },
                )
                res.raise_for_status()
                return json.loads(res.json()["candidates"][0]["content"]["parts"][0]["text"]), model
            except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                last = exc
    raise last


def complete_json(
    system: str, user: str, schema: dict[str, Any], *, name: str, timeout: float = 25.0
) -> tuple[dict[str, Any] | None, str]:
    """Return (answer, engine). The answer is None when no model is configured or reachable."""
    if settings.openai_api_key:
        try:
            return _ask_openai(system, user, schema, name, timeout), f"openai_{settings.openai_model}"
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
            logger.warning("OpenAI %s failed: %s", name, _describe(exc))
    if settings.gemini_api_key:
        try:
            answer, model = _ask_gemini(system, user, schema, timeout)
            if isinstance(answer, dict):
                return answer, f"gemini_{model}"
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
            logger.warning("Gemini %s failed: %s", name, _describe(exc))
    return None, "rules"


def _describe(exc: Exception) -> str:
    # Never log the exception text itself: it can hold a request URL or part of a key.
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__
