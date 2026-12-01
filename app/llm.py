"""Thin Gemini wrapper: structured JSON output, timeouts, exponential backoff on 429/5xx and a model
fallback chain so one overloaded model never stalls a run."""
from __future__ import annotations

import json
import random
import threading
import time
from typing import Any, Callable

from google import genai
from google.genai import errors, types

from . import config

# One client per worker thread: a shared client can be closed under one thread while another is
# still using it ("Cannot send a request, as the client has been closed").
_local = threading.local()


def client(reset: bool = False) -> genai.Client:
    if reset or getattr(_local, "client", None) is None:
        if not config.GEMINI_API_KEY:
            raise RuntimeError("GEMINI_API_KEY is not set")
        _local.client = genai.Client(api_key=config.GEMINI_API_KEY,
                                     http_options=types.HttpOptions(timeout=config.GEMINI_TIMEOUT_MS))
    return _local.client


RETRYABLE = {429, 500, 502, 503, 504}
# Circuit breaker: a model that just returned 503/404 is skipped for a while.
_cooldown_until: dict[str, float] = {}
COOLDOWN_S = 120


def models_in_order() -> list[str]:
    now = time.time()
    healthy = [m for m in config.GEMINI_MODELS if _cooldown_until.get(m, 0) <= now]
    return healthy or list(config.GEMINI_MODELS)


def generate_json(prompt: str, schema: Any, system: str, max_tokens: int = 4096,
                  log: Callable[[str], None] | None = None) -> tuple[Any, str]:
    """Returns (parsed_json, model_used). Raises RuntimeError if every model fails."""
    last_err = ""
    for model in models_in_order():
        delay = 1.5
        for attempt in range(3):
            try:
                resp = client().models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system,
                        response_mime_type="application/json",
                        response_schema=schema,
                        temperature=0.2,
                        max_output_tokens=max_tokens,
                    ),
                )
                if resp.parsed is not None:
                    parsed = resp.parsed
                    if hasattr(parsed, "model_dump"):
                        parsed = parsed.model_dump()
                    return parsed, model
                return json.loads(resp.text), model
            except errors.APIError as e:
                code = getattr(e, "code", 0) or 0
                last_err = f"{model}: {code} {str(e)[:120]}"
                if code in RETRYABLE and attempt < 2 and code not in (503, 504):
                    if log:
                        log(f"{model} returned {code}, retrying in {delay:.1f}s")
                    time.sleep(delay + random.random())
                    delay *= 2
                    continue
                _cooldown_until[model] = time.time() + COOLDOWN_S
                if log:
                    log(f"{model} unavailable ({code}), falling back to next model")
                break  # 503 overload or non-retryable: move to next model immediately
            except (json.JSONDecodeError, ValueError) as e:
                last_err = f"{model}: bad JSON {e}"[:200]
                if log:
                    log(f"{model} returned malformed JSON, retrying")
                continue
            except Exception as e:  # timeouts, transport errors, wrapped server errors
                msg = str(e)
                last_err = f"{model}: {type(e).__name__} {msg}"[:200]
                if any(s in msg for s in ("503", "504", "UNAVAILABLE", "DEADLINE", "404")):
                    _cooldown_until[model] = time.time() + COOLDOWN_S
                    if log:
                        log(f"{model} unavailable, falling back to next model")
                    break
                if "closed" in msg:
                    client(reset=True)  # rebuild the transport and retry immediately
                    continue
                if log:
                    log(f"{model} {type(e).__name__} ({msg[:60]}), retrying in {delay:.1f}s")
                time.sleep(delay)
                delay *= 2
    raise RuntimeError(f"All Gemini models failed. Last error: {last_err}")
