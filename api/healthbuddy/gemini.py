"""Gemini structured output with a model fallback chain (pattern from CarbonTrace's extract.py).

404 (retired model) and 429 (quota) move on to the next model; 5xx and timeouts do too. If every
model is rate limited we raise RateLimited so callers can fall back to rules and tell the user.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

log = logging.getLogger("healthbuddy.gemini")

DEFAULT_MODELS = "gemini-3.6-flash,gemini-3.5-flash,gemini-3.1-flash-lite"


class AIUnavailable(RuntimeError):
    pass


class RateLimited(AIUnavailable):
    pass


def models() -> list[str]:
    return [m.strip() for m in os.environ.get("GEMINI_MODELS", DEFAULT_MODELS).split(",") if m.strip()]


def enabled() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY"))


def generate(contents: list, schema: type[BaseModel]) -> tuple[BaseModel, str]:
    """Returns (parsed, model). Raises AIUnavailable / RateLimited."""
    if not enabled():
        raise AIUnavailable("GEMINI_API_KEY is not set")
    from google import genai
    from google.genai import errors, types

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    attempts = []
    for model in models():
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=schema,
                    temperature=0,
                    thinking_config=types.ThinkingConfig(thinking_level="low"),
                    http_options=types.HttpOptions(timeout=60_000),
                ),
            )
        except errors.ClientError as exc:
            attempts.append(exc.code)
            log.warning("Gemini %s returned %s: %s", model, exc.code, str(exc.message)[:200])  # never log prompts: they hold health data
            if exc.code not in (404, 429):
                raise AIUnavailable(f"Gemini rejected the request ({exc.code})") from exc
            continue
        except Exception as exc:  # 5xx, timeouts, connection drops
            attempts.append(type(exc).__name__)
            log.warning("Gemini %s failed: %s", model, type(exc).__name__)
            time.sleep(1)
            continue
        parsed = response.parsed if isinstance(response.parsed, schema) else schema.model_validate_json(response.text)
        return parsed, model
    if attempts and all(a == 429 for a in attempts):
        raise RateLimited("All Gemini models are rate limited right now")
    raise AIUnavailable(f"All Gemini models failed: {attempts}")


def search(prompt: str, schema: type[BaseModel]) -> tuple[BaseModel, list[dict], str | None, str]:
    """Gemini with Grounding with Google Search, for live facts such as today's prices.

    Returns (parsed, sources, search_suggestions_html, model). Google's terms require showing the search
    suggestions HTML wherever grounded results are shown. Raises AIUnavailable / RateLimited.
    """
    if not enabled():
        raise AIUnavailable("GEMINI_API_KEY is not set")
    import json as _json
    import re

    from google import genai
    from google.genai import errors, types

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    attempts = []
    for model in models():
        try:
            response = client.models.generate_content(
                model=model,
                contents=[prompt, "Reply with JSON only, matching this schema: " + _json.dumps(schema.model_json_schema())],
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                    temperature=0,
                    thinking_config=types.ThinkingConfig(thinking_level="low"),
                    http_options=types.HttpOptions(timeout=60_000),
                ),
            )
        except errors.ClientError as exc:
            attempts.append(exc.code)
            log.warning("Gemini search %s returned %s: %s", model, exc.code, str(exc.message)[:200])
            if exc.code not in (404, 429):
                raise AIUnavailable(f"Gemini rejected the request ({exc.code})") from exc
            continue
        except Exception as exc:  # 5xx, timeouts, connection drops
            attempts.append(type(exc).__name__)
            log.warning("Gemini search %s failed: %s", model, type(exc).__name__)
            continue
        text = response.text or ""
        match = re.search(r"\{.*\}", text, re.S)  # grounded replies may wrap the JSON in prose or a code fence
        try:
            parsed = schema.model_validate_json(match.group(0) if match else text)
        except Exception as exc:
            attempts.append("bad_json")
            log.warning("Gemini search %s returned unusable JSON: %s", model, type(exc).__name__)
            continue
        meta = response.candidates[0].grounding_metadata if response.candidates else None
        sources = [{"title": c.web.title, "url": c.web.uri} for c in (meta.grounding_chunks or []) if c.web] if meta else []
        html = meta.search_entry_point.rendered_content if meta and meta.search_entry_point else None
        return parsed, sources, html, model
    if attempts and all(a == 429 for a in attempts):
        raise RateLimited("All Gemini models are rate limited right now")
    raise AIUnavailable(f"All Gemini models failed: {attempts}")
