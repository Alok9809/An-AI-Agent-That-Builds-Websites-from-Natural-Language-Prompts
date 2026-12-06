import abc
import asyncio
from contextlib import asynccontextmanager
import json
import logging
import os
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Type, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.core.config import settings

logger = logging.getLogger("forma.ai_provider")

T = TypeVar("T", bound=BaseModel)


def strip_think_tags(raw: str) -> str:
    """Removes <think>...</think> reasoning blocks (and unclosed trailing <think> blocks) from thinking models."""
    if not raw:
        return ""
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"<think>[\s\S]*$", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def _repair_json_candidate(candidate: str) -> Optional[Dict[str, Any]]:
    """Attempts conservative structural repairs (trailing commas, truncated closing braces) for LLM JSON."""
    cleaned = re.sub(r",\s*([}\]])", r"\1", candidate.strip())
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {"data": parsed}
    except json.JSONDecodeError:
        pass

    # If the model output truncated near EOF, try closing any dangling string/brackets/braces.
    stack: List[str] = []
    in_string = False
    escape = False
    for ch in cleaned:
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
            if ch in "{[":
                stack.append(ch)
            elif ch == "}" and stack and stack[-1] == "{":
                stack.pop()
            elif ch == "]" and stack and stack[-1] == "[":
                stack.pop()

    if not stack:
        return None

    repaired = cleaned
    if in_string:
        repaired += '"'
    repaired = re.sub(r",\s*$", "", repaired)
    for opener in reversed(stack):
        repaired += "}" if opener == "{" else "]"
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    try:
        parsed = json.loads(repaired)
        return parsed if isinstance(parsed, dict) and parsed else None
    except json.JSONDecodeError:
        return None


def extract_json_from_text(raw: str) -> Dict[str, Any]:
    """
    Robustly extracts a JSON object from an LLM response that may include
    <think> reasoning blocks, markdown code fences, preamble, or trailing commentary.
    """
    cleaned_raw = strip_think_tags(raw)
    if not cleaned_raw:
        raise ValueError("Empty response received from AI provider.")

    text = cleaned_raw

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
        repaired = _repair_json_candidate(text)
        if repaired is not None:
            return repaired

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
                    try:
                        parsed = json.loads(candidate)
                    except json.JSONDecodeError:
                        repaired = _repair_json_candidate(candidate)
                        if repaired is not None:
                            return repaired
                        raise
                    if isinstance(parsed, dict):
                        return parsed
                    return {"data": parsed}

    repaired = _repair_json_candidate(text[start:])
    if repaired is not None:
        return repaired

    raise ValueError("Malformed JSON object in LLM output.")


def strip_code_fences(raw: str) -> str:
    """Removes <think> blocks and surrounding markdown fences if an LLM wrapped generated code."""
    text = strip_think_tags(raw or "")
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

    @property
    def max_concurrency(self) -> int:
        return max(1, int(getattr(settings, "AI_GENERATION_CONCURRENCY", 2) or 2))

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
                if any(
                    tok in msg_upper
                    for tok in (
                        "RESOURCE_EXHAUSTED",
                        "NOT_FOUND",
                        "401",
                        "403",
                        "INVALID_ARGUMENT",
                        "API_KEY_INVALID",
                        "OLLAMA_TIMEOUT",
                        "TIMED OUT",
                        "OLLAMA_DISCONNECTED",
                        "OLLAMA_UNREACHABLE",
                        "LOST CONNECTION",
                        "MODEL_LOAD_FAILED",
                        "MODEL_NOT_FOUND",
                        "CONTEXT_LENGTH_EXCEEDED",
                    )
                ):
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


class LocalProviderError(RuntimeError):
    """Typed error raised by LocalOllamaProvider with actionable diagnostic codes."""

    def __init__(self, message: str, code: str = "LOCAL_LLM_ERROR"):
        super().__init__(message)
        self.code = code


class LocalOllamaProvider(BaseAIProvider):
    """
    Dedicated local AI provider for Ollama (and OpenAI-compatible local runtimes)
    using `/v1/chat/completions` for inference/streaming and `/api/tags` for model discovery.
    Handles Qwen3 `<think>` / `reasoning_effort` compatibility, timeouts, VRAM/load errors,
    and context-length overflows without requiring paid cloud keys.
    """

    provider_name = "local_llm"
    is_llm = True

    def __init__(
        self,
        model_name: str = "qwen2.5-coder:7b",
        base_url: str = "http://localhost:11434/v1",
        timeout_seconds: Optional[int] = None,
        num_ctx: Optional[int] = None,
        max_output_tokens: Optional[int] = None,
        concurrency: Optional[int] = None,
    ):
        clean_base = (base_url or "http://localhost:11434/v1").strip().rstrip("/")
        if not clean_base.endswith("/v1"):
            self.v1_base_url = f"{clean_base}/v1"
            self.ollama_root = clean_base
        else:
            self.v1_base_url = clean_base
            self.ollama_root = clean_base[:-3].rstrip("/")
        self.chat_url = f"{self.v1_base_url}/chat/completions"
        self.models_url = f"{self.v1_base_url}/models"
        self.tags_url = f"{self.ollama_root}/api/tags"
        self.model_name = model_name or settings.LLM_LOCAL_MODEL or "qwen2.5-coder:7b"
        self.timeout_seconds = timeout_seconds or settings.LOCAL_LLM_TIMEOUT_SECONDS
        self.num_ctx = num_ctx if num_ctx is not None else settings.AI_NUM_CTX
        self.max_output_tokens = max_output_tokens if max_output_tokens is not None else settings.AI_MAX_OUTPUT_TOKENS
        self._concurrency = concurrency
        self.api_key = "ollama"
        self._http_client: Optional[httpx.AsyncClient] = None
        self._http_loop_id: Optional[int] = None

    @asynccontextmanager
    async def _pooled_client(self, timeout: httpx.Timeout):
        """Reuses a persistent keep-alive HTTP client per running event loop to cut local Ollama TCP overhead."""
        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            loop_id = None
        if self._http_client is None or self._http_client.is_closed or self._http_loop_id != loop_id:
            self._http_client = httpx.AsyncClient(
                timeout=timeout,
                limits=httpx.Limits(max_keepalive_connections=4, max_connections=10),
            )
            self._http_loop_id = loop_id
        else:
            self._http_client.timeout = timeout
        yield self._http_client

    @property
    def max_concurrency(self) -> int:
        if self._concurrency is not None:
            return max(1, int(self._concurrency))
        return max(1, int(getattr(settings, "AI_LOCAL_CONCURRENCY", 1) or 1))

    def _is_thinking_model(self) -> bool:
        m = self.model_name.lower()
        return any(tok in m for tok in ("qwen3", "deepseek-r1", "qwq", "thinking"))

    @staticmethod
    def _classify_http_error(status_code: int, body_text: str, model_name: str, base_url: str) -> LocalProviderError:
        lower = (body_text or "").lower()
        if status_code == 404 or "not found" in lower or "pull" in lower:
            return LocalProviderError(
                f"Local model '{model_name}' was not found at Ollama ({base_url}). Run: ollama pull {model_name}",
                code="MODEL_NOT_FOUND",
            )
        if any(tok in lower for tok in ("context length", "too many tokens", "exceeds", "kv cache")):
            return LocalProviderError(
                f"Context length exceeded for model '{model_name}': {body_text[:220]}",
                code="CONTEXT_LENGTH_EXCEEDED",
            )
        if any(tok in lower for tok in ("out of memory", "unable to load", "cuda", "vram", "model load", "system memory")):
            return LocalProviderError(
                f"Model '{model_name}' failed to load into GPU/VRAM memory: {body_text[:220]}",
                code="MODEL_LOAD_FAILED",
            )
        return LocalProviderError(
            f"Ollama returned HTTP {status_code} for '{model_name}': {body_text[:260]}",
            code="OLLAMA_HTTP_ERROR",
        )

    async def verify_health(self, verify_inference: bool = False) -> Dict[str, Any]:
        """
        Checks server reachability, lists available models via `/api/tags` (with `/v1/models` fallback),
        verifies the configured model exists, and optionally runs a live inference probe.
        Never claims connected solely from HTTP reachability when `verify_inference=True`.
        """
        t0 = time.perf_counter()
        available_models: List[str] = []
        reachable = False
        model_available = False
        inference_verified = False
        error: Optional[str] = None
        error_code: Optional[str] = None

        timeout = httpx.Timeout(10.0, connect=4.0)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                try:
                    resp = await client.get(self.tags_url)
                    if resp.status_code == 200:
                        reachable = True
                        payload = resp.json() or {}
                        available_models = [
                            m.get("name") or m.get("model")
                            for m in payload.get("models", [])
                            if (m.get("name") or m.get("model"))
                        ]
                except httpx.HTTPError:
                    pass

                if not reachable:
                    resp = await client.get(self.models_url)
                    if resp.status_code == 200:
                        reachable = True
                        payload = resp.json() or {}
                        available_models = [
                            m.get("id") for m in payload.get("data", []) if m.get("id")
                        ]
                    else:
                        raise self._classify_http_error(resp.status_code, resp.text, self.model_name, self.v1_base_url)

            target_lower = self.model_name.lower()
            model_available = any(
                m.lower() == target_lower or m.lower().split(":")[0] == target_lower and ":" not in target_lower
                for m in available_models
            )
            if not model_available:
                error_code = "MODEL_NOT_FOUND"
                error = (
                    f"Ollama is running at {self.ollama_root}, but model '{self.model_name}' is not installed. "
                    f"Installed models: {', '.join(available_models) if available_models else 'none'}. "
                    f"Run: ollama pull {self.model_name}"
                )
            elif verify_inference:
                probe = await self.generate(
                    prompt="Reply with the single word OK.",
                    system_prompt="Return only OK.",
                    temperature=0.0,
                    json_mode=False,
                )
                if probe and probe.strip():
                    inference_verified = True
                else:
                    error_code = "EMPTY_MODEL_RESPONSE"
                    error = f"Model '{self.model_name}' responded with empty output during inference probe."
        except LocalProviderError as exc:
            error = str(exc)
            error_code = exc.code
        except httpx.ConnectError:
            error_code = "OLLAMA_UNREACHABLE"
            error = f"Cannot connect to Ollama at {self.ollama_root}. Start Ollama (`ollama serve`)."
        except httpx.TimeoutException:
            error_code = "OLLAMA_TIMEOUT"
            error = f"Timed out verifying Ollama model '{self.model_name}' at {self.ollama_root}."
        except Exception as exc:
            error_code = "OLLAMA_CHECK_FAILED"
            error = str(exc)

        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "provider": self.provider_name,
            "base_url": self.v1_base_url,
            "ollama_root": self.ollama_root,
            "model": self.model_name,
            "reachable": reachable,
            "model_available": model_available,
            "inference_verified": inference_verified,
            "ready": bool(reachable and model_available and (inference_verified if verify_inference else True)),
            "available_models": available_models,
            "error": error,
            "error_code": error_code,
            "latency_ms": latency_ms,
        }

    def _build_payload(
        self,
        prompt: str,
        system_prompt: Optional[str],
        temperature: Optional[float],
        json_mode: bool,
        stream: bool,
        include_reasoning_effort: bool = True,
        include_options: bool = True,
    ) -> Dict[str, Any]:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        effective_temp = settings.AI_TEMPERATURE if temperature is None else temperature
        payload: Dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": effective_temp,
            "stream": stream,
        }
        if self.max_output_tokens is not None and int(self.max_output_tokens) > 0:
            payload["max_tokens"] = int(self.max_output_tokens)

        if include_options:
            options: Dict[str, Any] = {}
            if self.num_ctx is not None and int(self.num_ctx) > 0:
                options["num_ctx"] = int(self.num_ctx)
            if self.max_output_tokens is not None and int(self.max_output_tokens) > 0:
                options["num_predict"] = int(self.max_output_tokens)
            if temperature is not None:
                options["temperature"] = effective_temp
            if options:
                payload["options"] = options

        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if include_reasoning_effort and self._is_thinking_model():
            # Verified against Ollama + Qwen3 8B: prevents `response_format=json_object` from returning `{}` while thinking fills `reasoning`
            payload["reasoning_effort"] = "none"
        return payload

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.4,
        json_mode: bool = False,
    ) -> str:
        # Use per-token read timeout with stream=True accumulation so active slow local
        # token generation (e.g. 6GB VRAM offload) never hits silent whole-body HTTP timeouts.
        timeout = httpx.Timeout(connect=10.0, read=float(self.timeout_seconds), write=30.0, pool=10.0)
        include_effort = True
        include_options = True

        async with self._pooled_client(timeout) as client:
            for attempt in range(2):
                payload = self._build_payload(
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temperature,
                    json_mode=json_mode,
                    stream=True,
                    include_reasoning_effort=include_effort,
                    include_options=include_options,
                )
                chunks: List[str] = []
                reasoning_chunks: List[str] = []
                finish_reason: Optional[str] = None
                try:
                    async with client.stream("POST", self.chat_url, json=payload) as resp:
                        if resp.status_code == 400 and (include_effort or include_options):
                            body_bytes = await resp.aread()
                            body_text = body_bytes.decode("utf-8", errors="replace")
                            if "reasoning" in body_text.lower() or "options" in body_text.lower():
                                include_effort = False
                                include_options = False
                                continue
                            raise self._classify_http_error(resp.status_code, body_text, self.model_name, self.v1_base_url)

                        if resp.status_code >= 400:
                            body_bytes = await resp.aread()
                            raise self._classify_http_error(
                                resp.status_code,
                                body_bytes.decode("utf-8", errors="replace"),
                                self.model_name,
                                self.v1_base_url,
                            )

                        async for line in resp.aiter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            raw_part = line[5:].strip()
                            if raw_part == "[DONE]":
                                break
                            try:
                                parsed = json.loads(raw_part)
                                choice0 = (parsed.get("choices") or [{}])[0]
                                if choice0.get("finish_reason"):
                                    finish_reason = choice0["finish_reason"]
                                delta = choice0.get("delta", {})
                                if delta.get("content"):
                                    chunks.append(delta["content"])
                                if delta.get("reasoning"):
                                    reasoning_chunks.append(delta["reasoning"])
                            except json.JSONDecodeError:
                                continue
                except httpx.ConnectError as exc:
                    raise LocalProviderError(
                        f"Lost connection to Ollama at {self.v1_base_url}. Ensure Ollama is running (`ollama serve`).",
                        code="OLLAMA_DISCONNECTED",
                    ) from exc
                except httpx.TimeoutException as exc:
                    raise LocalProviderError(
                        f"Ollama generation timed out after {self.timeout_seconds}s on model '{self.model_name}'.",
                        code="OLLAMA_TIMEOUT",
                    ) from exc

                content = strip_think_tags("".join(chunks))
                if not content and reasoning_chunks and json_mode:
                    content = strip_think_tags("".join(reasoning_chunks))
                elif attempt == 0 and json_mode and content.strip() in {"{}", "{\n\n}", ""}:
                    include_effort = False
                    continue

                if not content or not content.strip():
                    if attempt == 0:
                        include_effort = False
                        continue
                    raise LocalProviderError(
                        f"Ollama model '{self.model_name}' returned an empty response.",
                        code="EMPTY_MODEL_RESPONSE",
                    )

                if finish_reason == "length" and not json_mode:
                    logger.warning(
                        "Ollama generation hit output length ceiling (%s) on %s; consider increasing AI_MAX_OUTPUT_TOKENS or Modelfile num_predict.",
                        self.max_output_tokens or "Modelfile default",
                        self.model_name,
                    )
                return content
        raise LocalProviderError(f"Ollama model '{self.model_name}' returned an empty response.", code="EMPTY_MODEL_RESPONSE")

    async def stream_generate(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: float = 0.4
    ) -> AsyncIterator[str]:
        timeout = httpx.Timeout(float(self.timeout_seconds), connect=10.0)
        payload = self._build_payload(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            json_mode=False,
            stream=True,
            include_reasoning_effort=True,
        )
        in_think = False
        try:
            async with self._pooled_client(timeout) as client:
                async with client.stream("POST", self.chat_url, json=payload) as resp:
                    if resp.status_code >= 400:
                        body = await resp.aread()
                        raise self._classify_http_error(
                            resp.status_code, body.decode("utf-8", errors="replace"), self.model_name, self.v1_base_url
                        )
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        raw_part = line[5:].strip()
                        if raw_part == "[DONE]":
                            break
                        try:
                            parsed = json.loads(raw_part)
                            delta = (parsed.get("choices") or [{}])[0].get("delta", {}).get("content", "")
                        except json.JSONDecodeError:
                            continue
                        if not delta:
                            continue
                        if "<think>" in delta:
                            in_think = True
                        if in_think:
                            if "</think>" in delta:
                                delta = delta.split("</think>", 1)[1]
                                in_think = False
                            else:
                                continue
                        if delta:
                            yield delta
        except httpx.ConnectError as exc:
            raise LocalProviderError(
                f"Ollama disconnected while streaming from {self.v1_base_url}.",
                code="OLLAMA_DISCONNECTED",
            ) from exc
        except httpx.TimeoutException as exc:
            raise LocalProviderError(
                f"Ollama streaming timed out after {self.timeout_seconds}s on '{self.model_name}'.",
                code="OLLAMA_TIMEOUT",
            ) from exc


class UnconfiguredAIProvider(BaseAIProvider):
    """
    Explicit marker provider used when no external or local LLM API key/URL is configured.
    Never pretends to be a live LLM response; allows the dynamic NLP + spec-driven
    synthesizer fallback to run while reporting missing configuration transparently.
    """

    provider_name = "dynamic_nlp_fallback"
    model_name = "semantic-spec-synthesizer"
    is_llm = False

    def __init__(self, reason: Optional[str] = None):
        self.reason = reason or (
            "No AI provider configured. Set AI_PROVIDER=local_llm with LLM_BASE_URL=http://localhost:11434/v1 "
            "and LLM_LOCAL_MODEL=qwen2.5-coder:7b, or configure a cloud key in backend/.env."
        )

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.4,
        json_mode: bool = False,
    ) -> str:
        raise RuntimeError(self.reason)

    async def stream_generate(
        self, prompt: str, system_prompt: Optional[str] = None, temperature: float = 0.4
    ) -> AsyncIterator[str]:
        raise RuntimeError(self.reason)
        yield ""  # pragma: no cover


def _hf_key() -> Optional[str]:
    return settings.HUGGINGFACE_API_KEY or settings.HF_TOKEN or os.environ.get("HF_TOKEN")


def _resolve_provider_configs() -> Dict[str, Any]:
    raw_pref = (settings.AI_PROVIDER or "auto").lower().strip()
    normalized_pref = "local_llm" if raw_pref == "ollama" else raw_pref
    local_url = settings.LLM_BASE_URL or os.environ.get("LLM_BASE_URL")
    if normalized_pref == "local_llm" and not local_url:
        local_url = "http://localhost:11434/v1"
    return {
        "configured_provider": normalized_pref,
        "groq_key": settings.GROQ_API_KEY or os.environ.get("GROQ_API_KEY"),
        "hf_key": _hf_key(),
        "gemini_key": settings.GEMINI_API_KEY or os.environ.get("GEMINI_API_KEY"),
        "openai_key": settings.OPENAI_API_KEY or os.environ.get("OPENAI_API_KEY"),
        "local_url": local_url,
        "local_model": settings.LLM_LOCAL_MODEL or os.environ.get("LLM_LOCAL_MODEL") or "qwen2.5-coder:7b",
    }


def get_provider_diagnostics(local_health: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = _resolve_provider_configs()
    provider = get_ai_provider()
    llm_configured = provider.is_llm

    missing_notice = None
    if not llm_configured:
        missing_notice = getattr(provider, "reason", None) or (
            "No AI provider configured in backend/.env. Set AI_PROVIDER=local_llm (Ollama) "
            "or a cloud API key for full autonomous multi-agent generation."
        )
    elif isinstance(provider, LocalOllamaProvider) and local_health and not local_health.get("ready"):
        missing_notice = local_health.get("error")

    return {
        "configured_provider": cfg["configured_provider"],
        "active_provider": provider.provider_name,
        "active_model": provider.model_name,
        "llm_configured": llm_configured,
        "local_mode_isolated": cfg["configured_provider"] == "local_llm",
        "missing_configuration": missing_notice,
        "local_health": local_health,
        "providers": {
            "local_llm": {
                "ready": bool(cfg["local_url"]) and (local_health.get("ready", True) if local_health else True),
                "model": cfg["local_model"],
                "base_url": cfg["local_url"],
            },
            "groq": {"ready": bool(cfg["groq_key"]), "model": settings.GROQ_MODEL},
            "huggingface": {"ready": bool(cfg["hf_key"]), "model": settings.HUGGINGFACE_MODEL},
            "gemini": {"ready": bool(cfg["gemini_key"]), "model": settings.GEMINI_MODEL},
            "openai": {"ready": bool(cfg["openai_key"]), "model": settings.OPENAI_MODEL},
        },
        "streaming_supported": True,
        "output_modes": ["react", "html"],
        "generation_settings": {
            "timeout_seconds": settings.LOCAL_LLM_TIMEOUT_SECONDS if isinstance(provider, LocalOllamaProvider) else settings.AI_TIMEOUT_SECONDS,
            "max_retries": settings.AI_MAX_RETRIES,
            "temperature": settings.AI_TEMPERATURE,
            "num_ctx": settings.AI_NUM_CTX,
            "max_output_tokens": settings.AI_MAX_OUTPUT_TOKENS,
            "concurrency": provider.max_concurrency,
        },
    }


async def get_provider_diagnostics_async(verify_inference: bool = False) -> Dict[str, Any]:
    """Queries live provider diagnostics, running actual Ollama health & optional inference check."""
    provider = get_ai_provider()
    local_health = None
    if isinstance(provider, LocalOllamaProvider):
        local_health = await provider.verify_health(verify_inference=verify_inference)
    return get_provider_diagnostics(local_health=local_health)


def get_ai_provider(preferred: Optional[str] = None) -> BaseAIProvider:
    cfg = _resolve_provider_configs()
    raw_type = (preferred or cfg["configured_provider"] or "auto").lower().strip()
    provider_type = "local_llm" if raw_type == "ollama" else raw_type

    factories: Dict[str, Any] = {
        "local_llm": lambda: (
            LocalOllamaProvider(
                model_name=cfg["local_model"],
                base_url=cfg["local_url"],
            )
            if cfg["local_url"]
            else None
        ),
        "groq": lambda: GroqProvider(api_key=cfg["groq_key"], model_name=settings.GROQ_MODEL) if cfg["groq_key"] else None,
        "huggingface": lambda: HuggingFaceProvider(api_key=cfg["hf_key"], model_name=settings.HUGGINGFACE_MODEL) if cfg["hf_key"] else None,
        "gemini": lambda: GeminiProvider(api_key=cfg["gemini_key"], model_name=settings.GEMINI_MODEL) if cfg["gemini_key"] else None,
        "openai": lambda: OpenAIProvider(api_key=cfg["openai_key"], model_name=settings.OPENAI_MODEL) if cfg["openai_key"] else None,
    }

    # Explicit mode must NEVER silently switch to cloud providers (especially local_llm -> cloud)
    if provider_type != "auto":
        if provider_type in factories:
            instance = factories[provider_type]()
            if instance is not None:
                return instance
        return UnconfiguredAIProvider(
            reason=f"Configured AI_PROVIDER='{provider_type}' is not ready (missing URL or API key). "
            "Explicit provider mode does not silently fall back to external providers."
        )

    # Auto mode: check local LLM first if explicitly configured via LLM_BASE_URL, then cloud keys
    for name in ("local_llm", "groq", "huggingface", "gemini", "openai"):
        instance = factories[name]()
        if instance is not None:
            logger.info("Using AI provider '%s' (model=%s)", name, instance.model_name)
            return instance

    logger.info("No LLM configuration found. Using UnconfiguredAIProvider with dynamic fallback.")
    return UnconfiguredAIProvider()
