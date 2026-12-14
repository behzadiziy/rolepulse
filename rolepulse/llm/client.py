"""OpenRouter chat client and live model pricing.

Cost is read from the response rather than computed from a table we keep in
sync by hand: OpenRouter returns what the call actually cost when asked, and
that is the number the daily cap has to be enforced on.
"""

import json
import logging

CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
MODELS_URL = "https://openrouter.ai/api/v1/models"

# Descriptions are long and the reply is short and rigid; this is generous.
MAX_OUTPUT_TOKENS = 4096

# No tokenizer ships with the project and none of the boards is worth a
# dependency for. Four characters per token is the usual English figure —
# good to roughly +/-15%, which is the accuracy an estimate needs.
CHARS_PER_TOKEN = 4.0

log = logging.getLogger(__name__)


class LlmError(RuntimeError):
    pass


def estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


class OpenRouterClient:
    """One model, one API key, one HTTP session."""

    def __init__(self, api_key: str, model: str, http, timeout: int = 120):
        self.api_key = api_key
        self.model = model
        self.http = http          # the crawler's shared HttpClient
        self.timeout = timeout

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            # OpenRouter attributes traffic with these; harmless and polite.
            "HTTP-Referer": "https://github.com/behzadiziy/rolepulse",
            "X-Title": "rolepulse",
        }

    def chat(self, messages: list, json_only: bool = True) -> tuple:
        """Send one request. Returns (text, usage).

        usage carries prompt/completion tokens and, when OpenRouter reports
        it, the real dollar cost of the call.
        """
        body = {
            "model": self.model,
            "messages": messages,
            "max_tokens": MAX_OUTPUT_TOKENS,
            # Same question, same answer — the cache promises that and a
            # sampling temperature would quietly break it.
            "temperature": 0,
            # Ask for the real cost back rather than inferring it.
            "usage": {"include": True},
        }
        if json_only:
            body["response_format"] = {"type": "json_object"}

        response = self.http.session.post(
            CHAT_URL, headers=self._headers(), json=body, timeout=self.timeout
        )
        if not response.ok:
            raise LlmError(_api_error(response))

        payload = response.json()
        if payload.get("error"):
            raise LlmError(str(payload["error"])[:300])

        choices = payload.get("choices") or []
        if not choices:
            raise LlmError("no choices in response")
        text = (choices[0].get("message") or {}).get("content") or ""

        usage = payload.get("usage") or {}
        return text, {
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
            "cost": float(usage.get("cost") or 0.0),
        }


def fetch_pricing(http, model: str) -> dict:
    """Live per-token prices for one model. Needs no API key."""
    payload = http.get_json(MODELS_URL)
    for entry in payload.get("data", []):
        if entry.get("id") == model:
            pricing = entry.get("pricing") or {}
            return {
                "model": model,
                "prompt": float(pricing.get("prompt") or 0.0),
                "completion": float(pricing.get("completion") or 0.0),
                "context_length": entry.get("context_length"),
            }
    raise LlmError(f"model {model!r} is not on OpenRouter")


def _api_error(response) -> str:
    try:
        error = response.json().get("error") or {}
        message = error.get("message") or json.dumps(error)[:200]
    except ValueError:
        message = response.text[:200]
    if response.status_code == 401:
        return f"{message} — check OPENROUTER_API_KEY"
    if response.status_code == 402:
        return f"{message} — OpenRouter credit exhausted"
    return f"HTTP {response.status_code}: {message}"[:300]
