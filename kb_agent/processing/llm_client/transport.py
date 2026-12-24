"""HTTP-транспорт, circuit breaker и retry LLMClient (выделено в v0.8.0)."""

from __future__ import annotations

import json
import random
import threading
import time
from collections.abc import Iterator

import httpx

from kb_agent.processing.llm_client.base import LLMClientBase
from kb_agent.processing.llm_client.models import LLMResponse
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.processing.llm_client")

# Статусы, при которых имеет смысл повторить запрос
_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class LLMTransportMixin(LLMClientBase):
    """Постоянный httpx.Client, circuit breaker, complete и complete_stream."""

    def _get_client_lock(self) -> threading.Lock:
        lock = getattr(self, "_client_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._client_lock = lock
        return lock

    def _get_http_client(self) -> httpx.Client:
        """Возвращает постоянный httpx.Client (потокобезопасно)."""
        with self._get_client_lock():
            if self._http_client is None:
                self._http_client = httpx.Client(timeout=self.timeout, trust_env=False)
            return self._http_client

    def close(self) -> None:
        """Закрывает постоянный HTTP-клиент (потокобезопасно)."""
        with self._get_client_lock():
            client = self._http_client
            self._http_client = None
        if client is not None:
            client.close()

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        # Локальные провайдеры (Ollama, local, custom на loopback) не должны
        # получать внешний API-ключ в заголовке Authorization.
        if self.api_key and not self.is_local:
            headers["Authorization"] = f"Bearer {self.api_key}"
        # OpenRouter рекомендует передавать источник запроса
        if self.provider == "openrouter":
            headers["HTTP-Referer"] = "https://github.com/DenisZakharov2/personal-kb-agent"
            headers["X-Title"] = "personal-kb-agent"
        return headers

    def _record_success(self) -> None:
        """Сбрасывает circuit breaker после успешного запроса."""
        with self._circuit_lock:
            if self.circuit_failures > 0 or self.circuit_open:
                logger.info("LLM (%s): запрос успешен, circuit breaker сброшен", self.provider)
            self.circuit_failures = 0
            self.circuit_open = False
            self.circuit_opened_at = None

    def _record_failure(self) -> None:
        """Инкрементирует счётчик неудач и открывает circuit breaker при превышении лимита."""
        with self._circuit_lock:
            self.circuit_failures += 1
            if self.circuit_failures >= self.max_circuit_failures and not self.circuit_open:
                self.circuit_open = True
                self.circuit_opened_at = time.time()
                logger.warning(
                    "LLM (%s): circuit breaker открыт после %s неудач подряд",
                    self.provider,
                    self.circuit_failures,
                )

    def _circuit_remaining(self, now: float) -> float | None:
        """Возвращает остаток блокировки circuit breaker или ``None``, если можно идти."""
        with self._circuit_lock:
            if not self.circuit_open:
                return None
            opened_at = self.circuit_opened_at or now
            elapsed = now - opened_at
            if elapsed >= self.circuit_reset_after:
                # Half-open: пробуем ещё один запрос, если успеет — сбросим circuit.
                self.circuit_open = False
                self.circuit_failures = 0
                self.circuit_opened_at = None
                logger.info("LLM (%s): circuit breaker half-open, пробный запрос", self.provider)
                return None
            return self.circuit_reset_after - elapsed

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Обёртка с OTel-span (no-op без extra otel) вокруг _complete_impl."""
        from kb_agent.utils.observability import llm_span

        with llm_span("llm.complete", model=model or self.model, provider=self.provider):
            return self._complete_impl(
                messages, model=model, temperature=temperature, max_tokens=max_tokens
            )

    def _complete_impl(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Отправляет запрос к LLM API и возвращает ответ.

        messages — список {role, content}. Первое сообщение должно быть system.
        Исходный текст материала передаётся как user-сообщение, изолированное
        от системных инструкций. При 429/5xx и сетевых ошибках запрос
        повторяется (KB_LLM_MAX_RETRIES, экспоненциальная пауза).
        """
        model = model or self.model
        temperature = temperature if temperature is not None else self.temperature
        max_tokens = max_tokens or self.max_tokens

        # Политика приватности (6.2): в локальном режиме внешние провайдеры
        # запрещены — запрос не выполняется вовсе.
        policy_error = self.privacy_policy_error()
        if policy_error:
            logger.error("%s", policy_error)
            self.last_response = LLMResponse(
                text="",
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error=policy_error,
            )
            return self.last_response

        if not self.api_key and self.provider not in ("ollama", "local", "custom"):
            self.last_response = LLMResponse(
                text="",
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error="API ключ LLM не задан",
            )
            return self.last_response

        # LLM-as-judge (опционально): сообщения, помеченные сканером, второй
        # проверкой отдаём LLM-судье; BLOCK или сбой сканера (fail-closed) —
        # запрос не выполняется. В judge передаём уже отредактированный текст.
        judge_active = self.llm_judge_enabled and not self._is_in_judge_call()
        suspicious: list[str] = []
        try:
            prepared_messages = self._prepare_messages(messages)
            if judge_active:
                from kb_agent.utils.prompt_security import prompt_scanner

                for index, message in enumerate(messages):
                    if (message.get("role") or "").strip().lower() == "system":
                        continue
                    raw_content = str(message.get("content") or "")
                    if prompt_scanner.scan(raw_content)[0]:
                        continue
                    # В judge передаём уже отредактированный (redacted) текст,
                    # но детектируем подозрительные сообщения по исходным данным.
                    prepared_content = str(prepared_messages[index].get("content") or "")
                    suspicious.append(prepared_content)
        except Exception as exc:
            if not judge_active:
                raise
            logger.error("Ошибка prompt_scanner при включённом LLM-judge (fail-closed): %s", exc)
            self.last_response = LLMResponse(
                text="",
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error="Ошибка проверки безопасности prompt_scanner (fail-closed)",
            )
            return self.last_response

        if judge_active and suspicious and not self._llm_judge_allows("\n\n".join(suspicious)):
            logger.warning("LLM-judge заблокировал запрос с признаками prompt injection")
            self.last_response = LLMResponse(
                text="",
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error="LLM-judge заблокировал запрос с признаками prompt injection",
            )
            return self.last_response

        # Circuit breaker: если открыт, проверяем, не прошло ли время сброса.
        remaining = self._circuit_remaining(time.time())
        if remaining is not None:
            self.last_response = LLMResponse(
                text="",
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error=f"LLM circuit breaker открыт (повтор через {remaining:.0f} с)",
            )
            return self.last_response

        payload = {
            "model": model,
            "messages": prepared_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        url = f"{self.base_url}/chat/completions"
        headers = self._headers()
        attempts = self.max_retries + 1
        start = time.time()
        last_error = ""

        client = self._get_http_client()
        for attempt in range(attempts):
            try:
                resp = client.post(url, headers=headers, json=payload)
                latency_ms = (time.time() - start) * 1000

                if resp.status_code in _RETRYABLE_STATUS and attempt + 1 < attempts:
                    last_error = f"HTTP {resp.status_code}"
                    logger.warning(
                        "LLM (%s): %s, повтор %s/%s",
                        self.provider,
                        last_error,
                        attempt + 1,
                        attempts - 1,
                    )
                    retry_after = resp.headers.get("Retry-After")
                    delay = 0.5 * (2**attempt) + random.uniform(0, 0.5)
                    if retry_after:
                        try:
                            delay = max(0.1, min(float(retry_after), 60.0))
                        except ValueError:
                            pass
                    time.sleep(delay)
                    continue

                if resp.status_code != 200:
                    logger.error("LLM ошибка %s: %s", resp.status_code, resp.text[:500])
                    if resp.status_code in _RETRYABLE_STATUS or resp.status_code >= 500:
                        self._record_failure()
                    self.last_response = LLMResponse(
                        text="",
                        model=model,
                        prompt_tokens=0,
                        completion_tokens=0,
                        latency_ms=latency_ms,
                        error=f"HTTP {resp.status_code}: {resp.text[:200]}",
                    )
                    return self.last_response

                data = resp.json()
                choices = data.get("choices") or []
                if not choices:
                    raise ValueError("LLM вернул пустой список choices")
                choice = choices[0] or {}
                text = (choice.get("message") or {}).get("content") or ""
                usage = data.get("usage") or {}
                self.last_response = LLMResponse(
                    text=text,
                    model=model,
                    prompt_tokens=usage.get("prompt_tokens", 0),
                    completion_tokens=usage.get("completion_tokens", 0),
                    latency_ms=latency_ms,
                )
                self._record_success()
                return self.last_response
            except Exception as exc:
                last_error = str(exc)
                if attempt + 1 < attempts:
                    logger.warning(
                        "LLM (%s): %s, повтор %s/%s",
                        self.provider,
                        last_error,
                        attempt + 1,
                        attempts - 1,
                    )
                    time.sleep(0.5 * (2**attempt) + random.uniform(0, 0.5))
                    continue
                logger.exception("Ошибка при вызове LLM API")
                self._record_failure()
                self.last_response = LLMResponse(
                    text="",
                    model=model,
                    prompt_tokens=0,
                    completion_tokens=0,
                    latency_ms=(time.time() - start) * 1000,
                    error=last_error,
                )
                return self.last_response

        # Недостижимо (цикл всегда возвращает результат), но нужно для типизации
        self.last_response = LLMResponse(
            text="",
            model=model,
            prompt_tokens=0,
            completion_tokens=0,
            latency_ms=(time.time() - start) * 1000,
            error=last_error or "неизвестная ошибка",
        )
        return self.last_response

    def complete_stream(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Iterator[str]:
        """Потоковый запрос к LLM: yield-ит кусочки текста ответа (SSE).

        Политика приватности и проверка ключа — как в complete(); при
        запрете/ошибке генератор пуст, причина — в self.last_response.error.
        """
        model = model or self.model
        from kb_agent.utils.observability import llm_span

        with llm_span("llm.complete_stream", model=model, provider=self.provider):
            yield from self._complete_stream_impl(
                messages, model=model, temperature=temperature, max_tokens=max_tokens
            )

    def _complete_stream_impl(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Iterator[str]:
        """Внутренняя реализация потокового запроса (вызывается из llm_span)."""
        model = model or self.model
        temperature = temperature if temperature is not None else self.temperature
        max_tokens = max_tokens or self.max_tokens
        policy_error = self.privacy_policy_error()
        if policy_error:
            self.last_response = LLMResponse(
                text="",
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error=policy_error,
            )
            return
        if not self.api_key and self.provider not in ("ollama", "local", "custom"):
            self.last_response = LLMResponse(
                text="",
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error="API ключ LLM не задан",
            )
            return

        # LLM-as-judge: подозрительные пользовательские сообщения второй
        # проверкой отдаём LLM-судье; BLOCK или сбой сканера (fail-closed) —
        # поток не стартует. В judge передаём уже отредактированный текст.
        judge_active = self.llm_judge_enabled and not self._is_in_judge_call()
        suspicious: list[str] = []
        try:
            prepared_messages = self._prepare_messages(messages)
            if judge_active:
                from kb_agent.utils.prompt_security import prompt_scanner

                for index, message in enumerate(messages):
                    if (message.get("role") or "").strip().lower() == "system":
                        continue
                    raw_content = str(message.get("content") or "")
                    if prompt_scanner.scan(raw_content)[0]:
                        continue
                    suspicious.append(str(prepared_messages[index].get("content") or ""))
        except Exception as exc:
            if not judge_active:
                raise
            logger.error("Ошибка prompt_scanner при включённом LLM-judge (fail-closed): %s", exc)
            self.last_response = LLMResponse(
                text="",
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error="Ошибка проверки безопасности prompt_scanner (fail-closed)",
            )
            return
        if judge_active and suspicious and not self._llm_judge_allows("\n\n".join(suspicious)):
            logger.warning("LLM-judge заблокировал потоковый запрос с признаками prompt injection")
            self.last_response = LLMResponse(
                text="",
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error="LLM-judge заблокировал запрос с признаками prompt injection",
            )
            return

        remaining = self._circuit_remaining(time.time())
        if remaining is not None:
            self.last_response = LLMResponse(
                text="",
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error="LLM circuit breaker открыт",
            )
            return
        payload = {
            "model": model,
            "messages": prepared_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        url = f"{self.base_url}/chat/completions"
        parts: list[str] = []
        start = time.time()
        try:
            client = self._get_http_client()
            with client.stream("POST", url, headers=self._headers(), json=payload) as resp:
                if resp.status_code != 200:
                    body = resp.read().decode("utf-8", errors="replace")[:200]
                    self._record_failure()
                    self.last_response = LLMResponse(
                        text="",
                        model=model,
                        prompt_tokens=0,
                        completion_tokens=0,
                        latency_ms=(time.time() - start) * 1000,
                        error=f"HTTP {resp.status_code}: {body}",
                    )
                    return
                for line in resp.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_text = line[5:].strip()
                    if data_text == "[DONE]":
                        break
                    try:
                        chunk_json = json.loads(data_text)
                        delta = (
                            chunk_json.get("choices", [{}])[0].get("delta", {}).get("content", "")
                        )
                    except (ValueError, IndexError, AttributeError):
                        continue
                    if delta:
                        parts.append(str(delta))
                        yield str(delta)
        except httpx.HTTPError as exc:
            self._record_failure()
            self.last_response = LLMResponse(
                text="".join(parts),
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=(time.time() - start) * 1000,
                error=str(exc),
            )
            return
        self._record_success()
        self.last_response = LLMResponse(
            text="".join(parts),
            model=model,
            prompt_tokens=0,
            completion_tokens=0,
            latency_ms=(time.time() - start) * 1000,
        )
