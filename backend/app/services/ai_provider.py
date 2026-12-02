import abc
import asyncio
import json
import logging
import os
import re
from typing import Any, AsyncIterator, Dict, List, Optional, Type, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.core.config import settings

logger = logging.getLogger("forma.ai_provider")

T = TypeVar("T", bound=BaseModel)


def extract_json_from_text(raw: str) -> Dict[str, Any]:
    """
    Robustly extracts a JSON object from an LLM response that may include
    markdown code fences, reasoning preamble, or trailing commentary.
    """
    if not raw or not raw.strip():
        raise ValueError("Empty response received from AI provider.")

    text = raw.strip()

    # Strip ```json ... ``` or ``` ... ``` fences
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
        return {"data": parsed}
    except json.JSONDecodeError:
        pass

    # Balanced brace scan for outermost JSON object
    start = text.find("{")
    if start == -1:
        raise ValueError(f"No JSON object found in LLM output: {text[:160]}")

    depth = 0
    in_string = False
    escape = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if not in_string:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidate = text[start : idx + 1]
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        return parsed
                    return {"data": parsed}

    raise ValueError("Malformed JSON object in LLM output.")


def strip_code_fences(raw: str) -> str:
    """Removes surrounding markdown fences if an LLM wrapped generated code."""
    text = (raw or "").strip()
    match = re.match(r"^```[a-zA-Z0-9_-]*\s*\n([\s\S]*?)\n```$", text)
    if match:
        return match.group(1).rstrip() + "\n"
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2:
            return "\n".join(lines[1:-1]).rstrip() + "\n"
    return text


class BaseAIProvider(abc.ABC):
    provider_name: str = "base"
    model_name: str = "unknown"
    is_llm: bool = True

    @abc.abstractmethod
    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.4,
        json_mode: bool = False,
    ) -> str:
        pass

    @abc.abstractmethod
    async def stream_generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.4,
    ) -> AsyncIterator[str]:
        pass

    async def generate_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema_model: Optional[Type[T]] = None,
        temperature: float = 0.2,
        max_retries: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Generates structured JSON from the LLM with automatic retries,
        JSON fence extraction, and optional Pydantic schema validation.
        """
        retries = settings.AI_MAX_RETRIES if max_retries is None else max_retries
        last_error: Optional[Exception] = None
        current_prompt = prompt

        for attempt in range(retries + 1):
            try:
                raw = await self.generate(
                    prompt=current_prompt,
                    system_prompt=system_prompt,
                    temperature=temperature,
                    json_mode=True,
                )
                data = extract_json_from_text(raw)
                if schema_model is not None:
                    validated = schema_model.model_validate(data)
                    return validated.model_dump()
                return data
            except (ValueError, json.JSONDecodeError, ValidationError, Exception) as exc:
                last_error = exc
                logger.warning(
                    "Structured JSON attempt %d/%d failed on %s: %s",
                    attempt + 1,
                    retries + 1,
                    self.provider_name,
                    exc,
                )
                msg_upper = str(exc).upper()
                if any(tok in msg_upper for tok in ("RESOURCE_EXHAUSTED", "NOT_FOUND", "401", "403", "INVALID_ARGUMENT", "API_KEY_INVALID")):
                    break
                if attempt < retries:
                    current_prompt = (
                        f"{prompt}\n\nPREVIOUS OUTPUT FAILED VALIDATION WITH ERROR:\n{exc}\n"
                        "Return ONLY a single valid JSON object matching the exact schema, with no markdown fences or extra text."
                    )
                    await asyncio.sleep(0.5 * (attempt + 1))

        raise RuntimeError(f"AI JSON generation failed after {retries + 1} attempts: {last_error}")


class GroqProvider(BaseAIProvider):
    provider_name = "groq"
    is_llm = True

    def __init__(self, api_key: str, model_name: str = "llama-3.3-70b-versatile"):
        from groq import AsyncGroq

        self.api_key = api_key
        self.model_name = model_name
        self.client = AsyncGroq(api_key=api_key, timeout=settings.AI_TIMEOUT_SECONDS)

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.4,
        json_mode: bool = False,
    ) -> str:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        kwargs: Dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": 8192,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        response = await self.client.chat.completions.create(**kwargs)
        return response.choices[0].message.content or ""

    async def stream_generate(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: float = 0.4
    ) -> AsyncIterator[str]:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        stream = await self.client.chat.completions.create(
            model=self.model_name,
            messages=messages,
            temperature=temperature,
            stream=True,
        )
        async for chunk in stream:
            delta = chunk.choices[0].delta.content if chunk.choices else ""
            if delta:
                yield delta


class HuggingFaceProvider(BaseAIProvider):
    provider_name = "huggingface"
    is_llm = True

    def __init__(self, api_key: str, model_name: str = "Qwen/Qwen2.5-Coder-32B-Instruct"):
        self.api_key = api_key
        self.model_name = model_name
        self.endpoint = "https://router.huggingface.co/v1/chat/completions"

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.4,
        json_mode: bool = False,
    ) -> str:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        payload: Dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": 6000,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=settings.AI_TIMEOUT_SECONDS) as client:
            resp = await client.post(self.endpoint, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"] or ""

    async def stream_generate(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: float = 0.4
    ) -> AsyncIterator[str]:
        full = await self.generate(prompt, system_prompt=system_prompt, temperature=temperature)
        for i in range(0, len(full), 200):
            yield full[i : i + 200]
            await asyncio.sleep(0.01)


class GeminiProvider(BaseAIProvider):
    provider_name = "gemini"
    is_llm = True

    def __init__(self, api_key: str, model_name: str = "gemini-3.8-flash"):
        from google import genai

        self.api_key = api_key
        self.model_name = model_name
        self.client = genai.Client(api_key=api_key)

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.4,
        json_mode: bool = False,
    ) -> str:
        from google.genai import types

        cfg_kwargs: Dict[str, Any] = {
            "temperature": temperature,
            "system_instruction": system_prompt,
        }
        if json_mode:
            cfg_kwargs["response_mime_type"] = "application/json"

        config = types.GenerateContentConfig(**cfg_kwargs)
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                response = await self.client.aio.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=config,
                )
                return response.text or ""
            except Exception as exc:
                last_exc = exc
                msg = str(exc).upper()
                if (
                    attempt < 2
                    and "RESOURCE_EXHAUSTED" not in msg
                    and ("503" in msg or "UNAVAILABLE" in msg or "DEADLINE_EXCEEDED" in msg)
                ):
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                raise
        raise last_exc  # pragma: no cover

    async def stream_generate(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: float = 0.4
    ) -> AsyncIterator[str]:
        from google.genai import types

        config = types.GenerateContentConfig(
            temperature=temperature,
            system_instruction=system_prompt,
        )
        async for chunk in await self.client.aio.models.generate_content_stream(
            model=self.model_name,
            contents=prompt,
            config=config,
        ):
            if chunk.text:
                yield chunk.text


class OpenAIProvider(BaseAIProvider):
    provider_name = "openai"
    is_llm = True

    def __init__(
        self,
        api_key: str,
        model_name: str = "gpt-4o-mini",
        base_url: Optional[str] = None,
        provider_label: str = "openai",
    ):
        import openai

        self.api_key = api_key
        self.model_name = model_name
        self.provider_name = provider_label
        self.client = openai.AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=settings.AI_TIMEOUT_SECONDS,
        )

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.4,
        json_mode: bool = False,
    ) -> str:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        kwargs: Dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": temperature,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        response = await self.client.chat.completions.create(**kwargs)
        return response.choices[0].message.content or ""

    async def stream_generate(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: float = 0.4
    ) -> AsyncIterator[str]:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        stream = await self.client.chat.completions.create(
            model=self.model_name,
            messages=messages,
            temperature=temperature,
            stream=True,
        )
        async for chunk in stream:
            delta = chunk.choices[0].delta.content if chunk.choices else ""
            if delta:
                yield delta


class UnconfiguredAIProvider(BaseAIProvider):
    """
    Explicit marker provider used when no external or local LLM API key/URL is configured.
    Never pretends to be a live LLM response; allows the dynamic NLP + spec-driven
    synthesizer fallback to run while reporting missing configuration transparently.
    """

    provider_name = "dynamic_nlp_fallback"
    model_name = "semantic-spec-synthesizer"
    is_llm = False

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.4,
        json_mode: bool = False,
    ) -> str:
        raise RuntimeError(
            "No external LLM API key configured. Set GROQ_API_KEY, HUGGINGFACE_API_KEY, "
            "GEMINI_API_KEY, OPENAI_API_KEY, or LLM_BASE_URL in backend/.env."
        )

    async def stream_generate(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: float = 0.4
    ) -> AsyncIterator[str]:
        raise RuntimeError("No external LLM API key configured.")
        yield ""  # pragma: no cover


def _hf_key() -> Optional[str]:
    return settings.HUGGINGFACE_API_KEY or settings.HF_TOKEN or os.environ.get("HF_TOKEN")


def get_provider_diagnostics() -> Dict[str, Any]:
    groq_key = settings.GROQ_API_KEY or os.environ.get("GROQ_API_KEY")
    hf_key = _hf_key()
    gemini_key = settings.GEMINI_API_KEY or os.environ.get("GEMINI_API_KEY")
    openai_key = settings.OPENAI_API_KEY or os.environ.get("OPENAI_API_KEY")
    local_url = settings.LLM_BASE_URL or os.environ.get("LLM_BASE_URL")

    provider = get_ai_provider()
    llm_configured = provider.is_llm

    missing_notice = None
    if not llm_configured:
        missing_notice = (
            "External LLM API key is not configured in backend/.env. Running dynamic "
            "semantic specification & multi-file synthesizer fallback. Configure "
            "GROQ_API_KEY, HUGGINGFACE_API_KEY, GEMINI_API_KEY, OPENAI_API_KEY, or "
            "LLM_BASE_URL for full autonomous LLM code generation."
        )

    return {
        "configured_provider": settings.AI_PROVIDER,
        "active_provider": provider.provider_name,
        "active_model": provider.model_name,
        "llm_configured": llm_configured,
        "missing_configuration": missing_notice,
        "providers": {
            "groq": {"ready": bool(groq_key), "model": settings.GROQ_MODEL},
            "huggingface": {"ready": bool(hf_key), "model": settings.HUGGINGFACE_MODEL},
            "gemini": {"ready": bool(gemini_key), "model": settings.GEMINI_MODEL},
            "openai": {"ready": bool(openai_key), "model": settings.OPENAI_MODEL},
            "local_llm": {"ready": bool(local_url), "model": settings.LLM_LOCAL_MODEL},
        },
        "streaming_supported": True,
        "output_modes": ["react", "html"],
    }


def get_ai_provider(preferred: Optional[str] = None) -> BaseAIProvider:
    provider_type = (preferred or settings.AI_PROVIDER or "auto").lower().strip()

    groq_key = settings.GROQ_API_KEY or os.environ.get("GROQ_API_KEY")
    hf_key = _hf_key()
    gemini_key = settings.GEMINI_API_KEY or os.environ.get("GEMINI_API_KEY")
    openai_key = settings.OPENAI_API_KEY or os.environ.get("OPENAI_API_KEY")
    local_url = settings.LLM_BASE_URL or os.environ.get("LLM_BASE_URL")

    factories: List[tuple[str, Any]] = [
        ("groq", lambda: GroqProvider(api_key=groq_key, model_name=settings.GROQ_MODEL) if groq_key else None),
        ("huggingface", lambda: HuggingFaceProvider(api_key=hf_key, model_name=settings.HUGGINGFACE_MODEL) if hf_key else None),
        ("gemini", lambda: GeminiProvider(api_key=gemini_key, model_name=settings.GEMINI_MODEL) if gemini_key else None),
        ("openai", lambda: OpenAIProvider(api_key=openai_key, model_name=settings.OPENAI_MODEL) if openai_key else None),
        ("local_llm", lambda: OpenAIProvider(api_key="local-llm", model_name=settings.LLM_LOCAL_MODEL, base_url=local_url, provider_label="local_llm") if local_url else None),
    ]

    if provider_type != "auto":
        for name, factory in factories:
            if name == provider_type:
                instance = factory()
                if instance is not None:
                    return instance

    for name, factory in factories:
        instance = factory()
        if instance is not None:
            logger.info("Using AI provider '%s' (model=%s)", name, instance.model_name)
            return instance

    logger.info("No LLM API keys found. Using UnconfiguredAIProvider with dynamic semantic fallback.")
    return UnconfiguredAIProvider()
