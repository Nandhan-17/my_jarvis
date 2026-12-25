"""Provider-agnostic async LLM client wrapper for JARVIS.

Reads LLM_PROVIDER, LLM_API_KEY, MODEL_NAME, and optional tuning settings
from `.env` without ever hardcoding or logging secrets.

Supported providers:
  - gemini              (Google Generative Language REST API)
  - openai              (OpenAI Chat Completions API)
  - anthropic           (Anthropic Messages API)
  - ollama              (Local Ollama server; API key optional)
  - openai_compatible   (Any OpenAI-style endpoint via LLM_BASE_URL)
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

SUPPORTED_PROVIDERS = {"gemini", "openai", "anthropic", "ollama", "openai_compatible"}
PLACEHOLDER_KEYS = {
    "",
    "your_api_key_here",
    "replace_with_api_key",
    "changeme",
    "none",
    "null",
}


class LLMClientError(Exception):
    """Actionable, secret-safe error raised by LLMClient."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "llm_error",
        hint: str = "",
        status_code: int = 502,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.hint = hint
        self.status_code = status_code

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"error": self.code, "message": self.message}
        if self.hint:
            payload["hint"] = self.hint
        return payload


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    api_key: str
    model: str
    base_url: str
    timeout_seconds: float
    temperature: float

    @classmethod
    def from_env(cls) -> "LLMConfig":
        load_dotenv(BASE_DIR / ".env", override=False)
        provider = os.getenv("LLM_PROVIDER", "gemini").strip().lower()
        api_key = os.getenv("LLM_API_KEY", "").strip()
        model = os.getenv("MODEL_NAME", "").strip()
        base_url = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")

        if not model:
            default_models = {
                "gemini": "gemini-2.5-flash",
                "openai": "gpt-4o-mini",
                "anthropic": "claude-3-5-sonnet-latest",
                "ollama": "llama3.1",
                "openai_compatible": "",
            }
            model = default_models.get(provider, "")

        if not base_url:
            default_urls = {
                "gemini": "https://generativelanguage.googleapis.com",
                "openai": "https://api.openai.com/v1",
                "anthropic": "https://api.anthropic.com/v1",
                "ollama": "http://127.0.0.1:11434",
                "openai_compatible": "",
            }
            base_url = default_urls.get(provider, "")

        try:
            timeout_seconds = max(5.0, float(os.getenv("LLM_TIMEOUT_SECONDS", "60")))
        except ValueError:
            timeout_seconds = 60.0

        try:
            temperature = min(2.0, max(0.0, float(os.getenv("LLM_TEMPERATURE", "0.2"))))
        except ValueError:
            temperature = 0.2

        return cls(
            provider=provider,
            api_key=api_key,
            model=model,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            temperature=temperature,
        )


def _is_placeholder_key(key: str) -> bool:
    return key.strip().lower() in PLACEHOLDER_KEYS


def _sanitize_error_detail(detail: str, api_key: str) -> str:
    cleaned = detail.strip()
    if api_key and api_key in cleaned:
        cleaned = cleaned.replace(api_key, "[REDACTED]")
    return cleaned[:400]


class LLMClient:
    """Async multi-provider LLM client backed by httpx."""

    def __init__(self, config: LLMConfig | None = None) -> None:
        self._explicit_config = config

    @property
    def config(self) -> LLMConfig:
        return self._explicit_config or LLMConfig.from_env()

    def readiness(self) -> dict[str, Any]:
        """Inspect provider/model/key readiness without revealing secrets."""
        cfg = self.config
        issues: list[str] = []

        if cfg.provider not in SUPPORTED_PROVIDERS:
            issues.append(
                f"Unsupported LLM_PROVIDER '{cfg.provider}'. Use one of: {sorted(SUPPORTED_PROVIDERS)}."
            )

        key_required = cfg.provider != "ollama"
        key_configured = not _is_placeholder_key(cfg.api_key)
        if key_required and not key_configured:
            issues.append(
                f"LLM_API_KEY is missing or still set to a placeholder for provider '{cfg.provider}'."
            )

        if not cfg.model:
            issues.append("MODEL_NAME is empty. Set it in my_jarvis/.env.")

        if cfg.provider == "openai_compatible" and not cfg.base_url:
            issues.append("LLM_BASE_URL is required when LLM_PROVIDER=openai_compatible.")

        return {
            "provider": cfg.provider,
            "model": cfg.model or None,
            "base_url": cfg.base_url or None,
            "api_key_required": key_required,
            "api_key_configured": key_configured,
            "ready": len(issues) == 0,
            "issues": issues,
        }

    def _validate_before_call(self, cfg: LLMConfig) -> None:
        status = self.readiness()
        if status["ready"]:
            return

        if cfg.provider not in SUPPORTED_PROVIDERS:
            raise LLMClientError(
                f"Unsupported LLM_PROVIDER '{cfg.provider}'.",
                code="invalid_provider",
                hint=f"Set LLM_PROVIDER in my_jarvis/.env to one of: {', '.join(sorted(SUPPORTED_PROVIDERS))}.",
                status_code=400,
            )
        if cfg.provider != "ollama" and _is_placeholder_key(cfg.api_key):
            raise LLMClientError(
                f"API key is not configured for provider '{cfg.provider}'.",
                code="missing_api_key",
                hint="Copy config.example.env to .env and set a valid LLM_API_KEY (never hardcode keys in source).",
                status_code=503,
            )
        raise LLMClientError(
            " ".join(status["issues"]),
            code="misconfigured_llm",
            hint="Check LLM_PROVIDER, MODEL_NAME, and LLM_BASE_URL in my_jarvis/.env.",
            status_code=503,
        )

    def _handle_http_error(self, response: httpx.Response, cfg: LLMConfig) -> None:
        status = response.status_code
        raw_detail = ""
        try:
            err_json = response.json()
            if isinstance(err_json, dict):
                nested = err_json.get("error")
                if isinstance(nested, dict):
                    raw_detail = str(nested.get("message") or nested)
                elif nested:
                    raw_detail = str(nested)
                else:
                    raw_detail = str(err_json.get("message") or err_json)
        except ValueError:
            raw_detail = response.text

        detail = _sanitize_error_detail(raw_detail, cfg.api_key)

        if status in (401, 403):
            raise LLMClientError(
                f"Authentication failed for provider '{cfg.provider}' (HTTP {status}). {detail}".strip(),
                code="auth_failed",
                hint="Verify LLM_API_KEY in .env is valid, active, and has access to the configured model.",
                status_code=502,
            )
        if status == 404:
            raise LLMClientError(
                f"Model '{cfg.model}' or endpoint not found on provider '{cfg.provider}' (HTTP 404). {detail}".strip(),
                code="model_not_found",
                hint=f"Verify MODEL_NAME ('{cfg.model}') and LLM_BASE_URL ('{cfg.base_url}') in .env.",
                status_code=502,
            )
        if status == 429:
            raise LLMClientError(
                f"Rate limit or quota exceeded for provider '{cfg.provider}' (HTTP 429). {detail}".strip(),
                code="rate_limited",
                hint="Retry shortly, check provider billing/quota, or switch MODEL_NAME.",
                status_code=429,
            )
        if status >= 500:
            raise LLMClientError(
                f"Provider '{cfg.provider}' returned server error HTTP {status}. {detail}".strip(),
                code="provider_unavailable",
                hint="Upstream LLM service is temporarily failing; retry in a moment.",
                status_code=503,
            )
        raise LLMClientError(
            f"Provider '{cfg.provider}' rejected request (HTTP {status}). {detail}".strip(),
            code="provider_request_failed",
            hint="Inspect MODEL_NAME, request length, and provider parameter compatibility.",
            status_code=502,
        )

    async def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        *,
        temperature: float | None = None,
    ) -> dict[str, Any]:
        """Send a chat request to the configured provider and return normalized output."""
        cfg = self.config
        self._validate_before_call(cfg)
        temp = cfg.temperature if temperature is None else temperature

        try:
            async with httpx.AsyncClient(timeout=cfg.timeout_seconds) as client:
                if cfg.provider == "gemini":
                    return await self._call_gemini(client, cfg, system_prompt, messages, temp)
                if cfg.provider in ("openai", "openai_compatible"):
                    return await self._call_openai_style(client, cfg, system_prompt, messages, temp)
                if cfg.provider == "anthropic":
                    return await self._call_anthropic(client, cfg, system_prompt, messages, temp)
                if cfg.provider == "ollama":
                    return await self._call_ollama(client, cfg, system_prompt, messages, temp)
        except LLMClientError:
            raise
        except httpx.TimeoutException as exc:
            raise LLMClientError(
                f"Request to '{cfg.provider}' timed out after {cfg.timeout_seconds:.0f}s.",
                code="network_timeout",
                hint="Check internet connectivity or increase LLM_TIMEOUT_SECONDS in .env.",
                status_code=504,
            ) from exc
        except httpx.ConnectError as exc:
            hint = (
                "Ensure Ollama is running locally (`ollama serve`) and LLM_BASE_URL is reachable."
                if cfg.provider == "ollama"
                else "Check your network connection, DNS, firewall, and LLM_BASE_URL in .env."
            )
            raise LLMClientError(
                f"Unable to reach '{cfg.provider}' at '{cfg.base_url}'.",
                code="network_unreachable",
                hint=hint,
                status_code=503,
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMClientError(
                f"HTTP transport error calling '{cfg.provider}': {_sanitize_error_detail(str(exc), cfg.api_key)}",
                code="network_error",
                hint="Retry the request or verify LLM_BASE_URL.",
                status_code=502,
            ) from exc

        raise LLMClientError(
            f"Unsupported LLM_PROVIDER '{cfg.provider}'.",
            code="invalid_provider",
            status_code=400,
        )

    async def _call_gemini(
        self,
        client: httpx.AsyncClient,
        cfg: LLMConfig,
        system_prompt: str,
        messages: list[dict[str, str]],
        temperature: float,
    ) -> dict[str, Any]:
        model_id = cfg.model.removeprefix("models/").strip()
        url = f"{cfg.base_url}/v1beta/models/{model_id}:generateContent"
        contents = [
            {
                "role": "model" if m.get("role") == "assistant" else "user",
                "parts": [{"text": str(m.get("content", ""))}],
            }
            for m in messages
            if str(m.get("content", "")).strip()
        ]
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "generationConfig": {"temperature": temperature},
        }
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": cfg.api_key,
        }
        response = await client.post(url, json=payload, headers=headers)
        if response.status_code >= 400:
            self._handle_http_error(response, cfg)

        data = response.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise LLMClientError(
                "Gemini returned no completion candidates.",
                code="empty_response",
                hint="Prompt may have been blocked by safety filters or model returned empty output.",
                status_code=502,
            )
        parts = candidates[0].get("content", {}).get("parts") or []
        text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict)).strip()
        if not text:
            raise LLMClientError(
                "Gemini returned an empty text response.",
                code="empty_response",
                status_code=502,
            )
        return {
            "content": text,
            "provider": cfg.provider,
            "model": cfg.model,
            "usage": data.get("usageMetadata"),
        }

    async def _call_openai_style(
        self,
        client: httpx.AsyncClient,
        cfg: LLMConfig,
        system_prompt: str,
        messages: list[dict[str, str]],
        temperature: float,
    ) -> dict[str, Any]:
        url = f"{cfg.base_url}/chat/completions"
        full_messages = [{"role": "system", "content": system_prompt}] + [
            {"role": m.get("role", "user"), "content": str(m.get("content", ""))}
            for m in messages
            if str(m.get("content", "")).strip()
        ]
        payload: dict[str, Any] = {
            "model": cfg.model,
            "messages": full_messages,
            "temperature": temperature,
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg.api_key}",
        }
        response = await client.post(url, json=payload, headers=headers)
        if response.status_code >= 400:
            self._handle_http_error(response, cfg)

        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise LLMClientError(
                f"{cfg.provider} returned no choices.",
                code="empty_response",
                status_code=502,
            )
        text = str(choices[0].get("message", {}).get("content", "")).strip()
        if not text:
            raise LLMClientError(
                f"{cfg.provider} returned an empty message.",
                code="empty_response",
                status_code=502,
            )
        return {
            "content": text,
            "provider": cfg.provider,
            "model": cfg.model,
            "usage": data.get("usage"),
        }

    async def _call_anthropic(
        self,
        client: httpx.AsyncClient,
        cfg: LLMConfig,
        system_prompt: str,
        messages: list[dict[str, str]],
        temperature: float,
    ) -> dict[str, Any]:
        url = f"{cfg.base_url}/messages"
        payload: dict[str, Any] = {
            "model": cfg.model,
            "max_tokens": 2048,
            "system": system_prompt,
            "temperature": temperature,
            "messages": [
                {
                    "role": "assistant" if m.get("role") == "assistant" else "user",
                    "content": str(m.get("content", "")),
                }
                for m in messages
                if str(m.get("content", "")).strip()
            ],
        }
        headers = {
            "Content-Type": "application/json",
            "x-api-key": cfg.api_key,
            "anthropic-version": "2023-06-01",
        }
        response = await client.post(url, json=payload, headers=headers)
        if response.status_code >= 400:
            self._handle_http_error(response, cfg)

        data = response.json()
        blocks = data.get("content") or []
        text = "".join(
            str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        ).strip()
        if not text:
            raise LLMClientError(
                "Anthropic returned an empty response.",
                code="empty_response",
                status_code=502,
            )
        return {
            "content": text,
            "provider": cfg.provider,
            "model": cfg.model,
            "usage": data.get("usage"),
        }

    async def _call_ollama(
        self,
        client: httpx.AsyncClient,
        cfg: LLMConfig,
        system_prompt: str,
        messages: list[dict[str, str]],
        temperature: float,
    ) -> dict[str, Any]:
        url = f"{cfg.base_url}/api/chat"
        full_messages = [{"role": "system", "content": system_prompt}] + [
            {"role": m.get("role", "user"), "content": str(m.get("content", ""))}
            for m in messages
            if str(m.get("content", "")).strip()
        ]
        payload: dict[str, Any] = {
            "model": cfg.model,
            "messages": full_messages,
            "stream": False,
            "options": {"temperature": temperature},
        }
        response = await client.post(url, json=payload)
        if response.status_code >= 400:
            self._handle_http_error(response, cfg)

        data = response.json()
        text = str(data.get("message", {}).get("content", "")).strip()
        if not text:
            raise LLMClientError(
                "Ollama returned an empty response.",
                code="empty_response",
                hint=f"Ensure model '{cfg.model}' is pulled locally (`ollama pull {cfg.model}`).",
                status_code=502,
            )
        return {
            "content": text,
            "provider": cfg.provider,
            "model": cfg.model,
            "usage": {
                "prompt_eval_count": data.get("prompt_eval_count"),
                "eval_count": data.get("eval_count"),
            },
        }
