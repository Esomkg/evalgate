"""Bedrock Guardrails around the RAG pipeline, applied with the model-independent ApplyGuardrail API.

The question is checked before retrieval (prompt attacks, harmful content, denied topics) and the answer
after generation (harmful content, PII, contextual grounding against the retrieved passages), so the same
policy covers Bedrock and self-hosted routes. Disabled when `EVALGATE_GUARDRAIL_ID` is empty.
"""

import re
import time
from dataclasses import dataclass, field
from typing import Protocol

from evalgate.config import Settings

# ApplyGuardrail usage keys -> pricing.yaml `bedrock-guardrail` keys (USD per 1,000 text units).
USAGE_PRICE_KEYS = {
    "contentPolicyUnits": "content",
    "topicPolicyUnits": "topic",
    "contextualGroundingPolicyUnits": "grounding",
    "sensitiveInformationPolicyUnits": "pii",
    "wordPolicyUnits": "word",
}
# Inline citations like "[2][3]" make contextual grounding score well-cited answers as ungrounded
# (0.05-0.4 instead of 0.95+ in our probes), so they are stripped from the text that is checked.
CITATION = re.compile(r"\s*\[\d+\]")
_ITEM_LISTS = ("filters", "topics", "customWords", "managedWordLists", "piiEntities", "regexes")


@dataclass
class GuardrailResult:
    blocked: bool = False
    text: str = ""  # replacement message when blocked
    policies: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    grounding: float | None = None  # contextual-grounding score of an answer (0-1)


class Guardrail(Protocol):
    def check_input(self, question: str) -> GuardrailResult: ...

    def check_output(self, answer: str, question: str, contexts: list[str]) -> GuardrailResult: ...


class NoGuardrail:
    def check_input(self, question: str) -> GuardrailResult:
        return GuardrailResult()

    def check_output(self, answer: str, question: str, contexts: list[str]) -> GuardrailResult:
        return GuardrailResult()


def intervened_policies(assessments: list[dict]) -> list[str]:
    """Flatten ApplyGuardrail assessments to e.g. ['content:PROMPT_ATTACK', 'grounding:GROUNDING']."""
    names = []
    for assessment in assessments:
        for policy, body in assessment.items():
            if not isinstance(body, dict):
                continue
            label = policy.removesuffix("Policy").replace("contextualGrounding", "grounding")
            label = label.replace("sensitiveInformation", "pii")
            for key in _ITEM_LISTS:
                for item in body.get(key, []):
                    if item.get("action") not in (None, "NONE") and item.get("detected", True):
                        names.append(f"{label}:{item.get('type') or item.get('name') or item.get('match')}")
    return sorted(set(names))


def grounding_score(assessments: list[dict]) -> float | None:
    for assessment in assessments:
        for f in assessment.get("contextualGroundingPolicy", {}).get("filters", []):
            if f.get("type") == "GROUNDING":
                return f.get("score")
    return None


def usage_cost(usage: dict, price: dict | None) -> float:
    if not price:
        return 0.0
    return sum(usage.get(k, 0) * price.get(v, 0.0) for k, v in USAGE_PRICE_KEYS.items()) / 1000


class BedrockGuardrail:
    def __init__(self, guardrail_id: str, version: str, region: str, price: dict | None = None):
        import boto3
        from botocore.config import Config

        self.guardrail_id = guardrail_id
        self.version = version
        self.price = price
        self._client = boto3.client(
            "bedrock-runtime", region_name=region, config=Config(retries={"mode": "adaptive", "max_attempts": 10})
        )

    def _apply(self, source: str, content: list[dict]) -> GuardrailResult:
        start = time.perf_counter()
        resp = self._client.apply_guardrail(
            guardrailIdentifier=self.guardrail_id, guardrailVersion=self.version, source=source, content=content
        )
        latency_ms = (time.perf_counter() - start) * 1000
        blocked = resp["action"] == "GUARDRAIL_INTERVENED"
        return GuardrailResult(
            blocked=blocked,
            text="".join(o.get("text", "") for o in resp.get("outputs", [])) if blocked else "",
            policies=intervened_policies(resp.get("assessments", [])) if blocked else [],
            cost_usd=usage_cost(resp.get("usage", {}), self.price),
            latency_ms=latency_ms,
            grounding=grounding_score(resp.get("assessments", [])),
        )

    def check_input(self, question: str) -> GuardrailResult:
        return self._apply("INPUT", [{"text": {"text": question}}])

    def check_output(self, answer: str, question: str, contexts: list[str]) -> GuardrailResult:
        content = [
            {"text": {"text": "\n\n".join(contexts), "qualifiers": ["grounding_source"]}},
            {"text": {"text": question, "qualifiers": ["query"]}},
            {"text": {"text": CITATION.sub("", answer), "qualifiers": ["guard_content"]}},
        ]
        return self._apply("OUTPUT", content)


def build_guardrail(settings: Settings, pricing: dict | None = None) -> Guardrail:
    if not settings.guardrail_id:
        return NoGuardrail()
    price = (pricing or {}).get("bedrock-guardrail")
    return BedrockGuardrail(settings.guardrail_id, settings.guardrail_version, settings.aws_region, price)
