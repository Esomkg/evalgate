import time
from dataclasses import dataclass
from typing import Protocol

import httpx

from evalgate.config import Settings


@dataclass
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int
    latency_ms: float
    model_id: str


class LLM(Protocol):
    model_id: str

    def generate(self, system: str, user: str) -> LLMResponse: ...


class BedrockLLM:
    """Any Bedrock chat model (Claude, Nova, Llama, ...) via the Converse API."""

    def __init__(self, model_id: str, region: str, max_tokens: int, temperature: float):
        import boto3
        from botocore.config import Config

        self.model_id = model_id
        self.max_tokens = max_tokens
        self.temperature = temperature
        # Adaptive retries back off on ThrottlingException; low default quotas make this essential for eval runs.
        retries = Config(retries={"mode": "adaptive", "max_attempts": 10})
        self._client = boto3.client("bedrock-runtime", region_name=region, config=retries)

    def _converse(self, system: str, user: str, throttle_waits: int = 4) -> tuple[dict, float]:
        from botocore.exceptions import ClientError

        for attempt in range(throttle_waits + 1):
            start = time.perf_counter()
            try:
                resp = self._client.converse(
                    modelId=self.model_id,
                    system=[{"text": system}],
                    messages=[{"role": "user", "content": [{"text": user}]}],
                    inferenceConfig={"maxTokens": self.max_tokens, "temperature": self.temperature},
                )
                # Latency of the successful call only, so quota waits don't masquerade as model latency.
                return resp, (time.perf_counter() - start) * 1000
            except ClientError as exc:
                # botocore's own retries give up within seconds; per-minute quotas need a longer pause.
                if exc.response["Error"]["Code"] != "ThrottlingException" or attempt == throttle_waits:
                    raise
                time.sleep(15 * (attempt + 1))
        raise AssertionError("unreachable")

    def generate(self, system: str, user: str) -> LLMResponse:
        resp, latency_ms = self._converse(system, user)
        text = "".join(b.get("text", "") for b in resp["output"]["message"]["content"])
        usage = resp.get("usage", {})
        return LLMResponse(
            text=text,
            input_tokens=usage.get("inputTokens", 0),
            output_tokens=usage.get("outputTokens", 0),
            latency_ms=latency_ms,
            model_id=self.model_id,
        )


class OllamaLLM:
    """Local development model served by Ollama."""

    def __init__(self, model_id: str, url: str, max_tokens: int, temperature: float):
        self.model_id = model_id
        self.url = url.rstrip("/")
        self.max_tokens = max_tokens
        self.temperature = temperature

    def generate(self, system: str, user: str) -> LLMResponse:
        start = time.perf_counter()
        resp = httpx.post(
            f"{self.url}/api/chat",
            json={
                "model": self.model_id,
                "stream": False,
                "options": {"temperature": self.temperature, "num_predict": self.max_tokens},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
            timeout=120,
        )
        resp.raise_for_status()
        data = resp.json()
        return LLMResponse(
            text=data["message"]["content"],
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
            latency_ms=(time.perf_counter() - start) * 1000,
            model_id=self.model_id,
        )


class FakeLLM:
    """Deterministic model for tests: echoes the first context passage."""

    model_id = "fake"

    def generate(self, system: str, user: str) -> LLMResponse:
        marker = "[1]"
        idx = user.find(marker)
        text = user[idx : idx + 300] if idx != -1 else "I don't know."
        return LLMResponse(text, len(user) // 4, len(text) // 4, 0.0, self.model_id)


def build_llm(settings: Settings, provider: str | None = None, model_id: str | None = None) -> LLM:
    provider = provider or settings.llm_provider
    model_id = model_id or settings.llm_model_id
    if provider == "bedrock":
        return BedrockLLM(model_id, settings.aws_region, settings.llm_max_tokens, settings.llm_temperature)
    if provider == "ollama":
        return OllamaLLM(model_id, settings.ollama_url, settings.llm_max_tokens, settings.llm_temperature)
    if provider == "fake":
        return FakeLLM()
    raise ValueError(f"unknown llm provider: {provider}")
