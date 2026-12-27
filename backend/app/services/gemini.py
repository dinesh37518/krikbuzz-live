"""Backend-only async Google Gemini REST client using existing httpx dependency.

Passes GEMINI_API_KEY strictly via the x-goog-api-key header (never query params),
enforces bounded timeouts, and sanitizes all errors so secrets never leak.
"""

import logging

import httpx

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiError(RuntimeError):
    """Base exception for sanitized Gemini failures."""

    category: str = "provider_error"


class GeminiUnavailableError(GeminiError):
    """Raised when GEMINI_API_KEY is missing or the service is unreachable/5xx."""

    category = "unavailable"


class GeminiTimeoutError(GeminiError):
    """Raised when a Gemini request exceeds the configured timeout."""

    category = "timeout"


class GeminiRateLimitError(GeminiError):
    """Raised when Gemini returns HTTP 429."""

    category = "rate_limited"


class GeminiProviderError(GeminiError):
    """Raised on unexpected 4xx or malformed Gemini responses."""

    category = "provider_error"


class GeminiClient:
    """Thin async Gemini text-generation client with strict secret hygiene."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def generate_text(
        self,
        *,
        system_instruction: str,
        user_prompt: str,
        max_output_tokens: int = 200,
        temperature: float = 0.2,
        settings: Settings | None = None,
    ) -> tuple[str, str]:
        """Generate grounded text and return (output_text, model_name)."""
        cfg = settings or get_settings()
        if cfg.gemini_api_key is None:
            raise GeminiUnavailableError("Gemini API key is not configured.")

        api_key = cfg.gemini_api_key.get_secret_value()
        model = cfg.gemini_model.strip() or "gemini-3.5-flash-lite"
        url = f"{_GEMINI_API_BASE}/{model}:generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_output_tokens,
            },
        }
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }
        timeout = httpx.Timeout(cfg.gemini_timeout_seconds)

        try:
            async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
                response = await client.post(url, json=body, headers=headers)
        except httpx.TimeoutException as exc:
            logger.warning("Gemini request timed out (model=%s).", model)
            raise GeminiTimeoutError("Gemini request timed out.") from exc
        except httpx.HTTPError as exc:
            logger.warning("Gemini transport error (%s).", type(exc).__name__)
            raise GeminiUnavailableError("Gemini service is unavailable.") from exc

        if response.status_code == 429:
            logger.warning("Gemini rate limit hit (model=%s).", model)
            raise GeminiRateLimitError("Gemini rate limit exceeded.")
        if response.status_code >= 500:
            logger.warning("Gemini upstream error (status=%d).", response.status_code)
            raise GeminiUnavailableError("Gemini service is temporarily unavailable.")
        if response.status_code >= 400:
            logger.warning("Gemini rejected request (status=%d).", response.status_code)
            raise GeminiProviderError("Gemini request failed.")

        try:
            payload = response.json()
            candidates = payload.get("candidates") or []
            parts = candidates[0]["content"]["parts"]
            text_out = " ".join(
                part["text"] for part in parts if isinstance(part, dict) and isinstance(part.get("text"), str)
            ).strip()
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise GeminiProviderError("Gemini returned an unexpected response.") from exc

        if not text_out:
            raise GeminiProviderError("Gemini returned an empty response.")

        return text_out, model


gemini_client = GeminiClient()


def get_gemini_client() -> GeminiClient:
    """Return the shared backend GeminiClient instance."""
    return gemini_client
