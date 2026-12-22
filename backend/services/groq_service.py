"""
Groq LLM Client Wrapper with JSON Mode, Model Fallback Chain, Retries, and Error Handling
"""

import json
import logging
import random
import re
import time
from typing import Any, Dict, List, Optional

from groq import APIConnectionError, APIStatusError, APITimeoutError, AuthenticationError, Groq, RateLimitError

from backend.core.config import settings
from backend.core.exceptions import LLMServiceError
from backend.core.resilience import CircuitBreaker

logger = logging.getLogger("news_verification.groq_service")

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    """Parse JSON from LLM output, tolerating markdown code fences or surrounding prose."""
    if not raw_text or not raw_text.strip():
        raise json.JSONDecodeError("Empty response", raw_text or "", 0)

    cleaned = _JSON_FENCE_RE.sub("", raw_text.strip()).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(cleaned[start : end + 1])
        if isinstance(parsed, dict):
            return parsed

    raise json.JSONDecodeError("Response did not contain a JSON object", raw_text, 0)


class GroqService:
    def __init__(self, api_key: Optional[str] = None):
        raw_key = api_key if api_key is not None else settings.GROQ_API_KEY
        self.api_key = raw_key.strip() if isinstance(raw_key, str) and raw_key.strip() else None
        self.client: Optional[Groq] = None
        self.breaker = CircuitBreaker("groq", failure_threshold=4, recovery_seconds=45.0)
        if self.api_key:
            try:
                self.client = Groq(api_key=self.api_key, max_retries=0)
                logger.info("Groq client successfully initialized")
            except Exception as e:
                logger.error(f"Failed to initialize Groq client: {e}")
        else:
            logger.warning("GROQ_API_KEY is not set. LLM workflows will operate in fallback mode.")

    def is_available(self) -> bool:
        return self.client is not None

    def _model_candidates(self, primary_model: Optional[str]) -> List[str]:
        """Build an ordered, deduplicated list of models to try across retries."""
        candidates: List[str] = []
        for candidate in [
            primary_model or settings.GROQ_MODEL,
            settings.GROQ_REASONING_MODEL,
            *settings.GROQ_FALLBACK_MODELS,
        ]:
            if candidate and candidate not in candidates:
                candidates.append(candidate)
        return candidates

    def check_live_connectivity(self) -> Dict[str, Any]:
        """Perform a lightweight live API check against Groq (models.list)."""
        if not self.client:
            return {"ok": False, "status": "unconfigured", "detail": "GROQ_API_KEY is not set."}
        try:
            models = self.client.models.list(timeout=5.0)
            available_ids = {m.id for m in getattr(models, "data", []) if getattr(m, "id", None)}
            return {
                "ok": True,
                "status": "operational",
                "configured_model": settings.GROQ_MODEL,
                "configured_model_available": settings.GROQ_MODEL in available_ids if available_ids else True,
                "available_models_count": len(available_ids),
            }
        except AuthenticationError:
            return {"ok": False, "status": "auth_error", "detail": "GROQ_API_KEY was rejected by Groq."}
        except Exception as exc:
            return {"ok": False, "status": "error", "detail": f"{type(exc).__name__}: {exc}"}

    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        model: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 1500,
    ) -> Dict[str, Any]:
        """Calls Groq ChatCompletion enforcing JSON object response with retries and model fallback."""
        if not self.client:
            raise LLMServiceError("Groq API key is not configured or client is unavailable.")
        if not self.breaker.allow_request():
            raise LLMServiceError("Groq circuit breaker is open due to recent upstream failures.")

        candidates = self._model_candidates(model)
        max_attempts = max(1, min(max(1, settings.GROQ_MAX_RETRIES), len(candidates)))
        deadline = time.monotonic() + max(settings.GROQ_TIMEOUT_SECONDS * 2, 10)
        last_error: Optional[Exception] = None

        for attempt in range(max_attempts):
            remaining = deadline - time.monotonic()
            if remaining <= 0.5:
                last_error = last_error or TimeoutError("Groq retry budget exhausted.")
                break
            call_timeout = max(2.0, min(float(settings.GROQ_TIMEOUT_SECONDS), remaining))
            selected_model = candidates[min(attempt, len(candidates) - 1)]
            try:
                response = self.client.chat.completions.create(
                    model=selected_model,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    response_format={"type": "json_object"},
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=call_timeout,
                )
                raw_content = response.choices[0].message.content or ""
                parsed = _extract_json_object(raw_content)
                self.breaker.record_success()
                return parsed

            except AuthenticationError as ae:
                logger.error("Groq authentication failed; check GROQ_API_KEY.")
                self.breaker.record_failure("auth_error", open_immediately=True, cooldown_seconds=180.0)
                raise LLMServiceError("Groq API authentication failed. Verify GROQ_API_KEY.") from ae

            except json.JSONDecodeError as je:
                last_error = je
                logger.warning(f"Groq returned non-JSON output on attempt {attempt + 1} ({selected_model}): {je}")

            except (RateLimitError, APITimeoutError, APIConnectionError) as transient_err:
                last_error = transient_err
                logger.warning(
                    f"Groq transient error on attempt {attempt + 1} ({selected_model}): "
                    f"{type(transient_err).__name__}: {transient_err}"
                )
                if attempt < max_attempts - 1:
                    backoff = min(4.0, (0.5 * (2 ** attempt)) + random.uniform(0.0, 0.25))
                    time.sleep(backoff)

            except APIStatusError as status_err:
                last_error = status_err
                logger.warning(
                    f"Groq API status {status_err.status_code} on attempt {attempt + 1} ({selected_model}): {status_err}"
                )
                if status_err.status_code in (400, 404) and attempt < len(candidates) - 1:
                    # Model might be unsupported/decommissioned or json_object failed; immediately try next model
                    continue
                if status_err.status_code >= 500 and attempt < max_attempts - 1:
                    time.sleep(0.5 * (2 ** attempt))

            except Exception as e:
                last_error = e
                logger.warning(f"Groq API call attempt {attempt + 1} failed ({selected_model}): {e}")

        self.breaker.record_failure(str(last_error))
        raise LLMServiceError(f"Groq API failure after {max_attempts} attempts: {last_error}")
