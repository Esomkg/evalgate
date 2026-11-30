from dataclasses import dataclass, field

from evalgate.config import get_settings
from evalgate.costs import load_pricing, request_cost
from evalgate.guardrails import Guardrail, GuardrailResult, NoGuardrail
from evalgate.index import Hit, VectorIndex
from evalgate.prompts import Prompt
from evalgate.providers.llm import LLM
from evalgate.tracing import observe


@dataclass
class Answer:
    answer: str
    sources: list[dict]
    prompt_version: str
    model_id: str
    input_tokens: int
    output_tokens: int
    latency_ms: float
    cost_usd: float | None = None
    guardrail: str | None = None  # "input:<policies>" or "output:<policies>" when the guardrail intervened
    grounding_score: float | None = None
    contexts: list[str] = field(repr=False, default_factory=list)


def format_context(hits: list[Hit]) -> str:
    return "\n\n".join(f"[{i}] {h.chunk.title}\n{h.chunk.text}" for i, h in enumerate(hits, start=1))


class RAGPipeline:
    def __init__(self, index: VectorIndex, llm: LLM, prompt: Prompt, top_k: int, guardrail: Guardrail | None = None):
        self.index = index
        self.llm = llm
        self.prompt = prompt
        self.top_k = top_k
        self.guardrail = guardrail or NoGuardrail()

    def _guard(self, stage: str, check, *args) -> GuardrailResult:
        if isinstance(self.guardrail, NoGuardrail):
            return GuardrailResult()
        with observe(f"guardrail-{stage}", as_type="guardrail") as span:
            result = check(*args)
            span.update(output={"blocked": result.blocked, "policies": result.policies, "grounding": result.grounding})
        return result

    def answer(self, question: str) -> Answer:
        prompt_version = f"{self.prompt.name}/{self.prompt.version}"
        gin = self._guard("input", self.guardrail.check_input, question)
        if gin.blocked:
            return Answer(
                answer=gin.text,
                sources=[],
                prompt_version=prompt_version,
                model_id=self.llm.model_id,
                input_tokens=0,
                output_tokens=0,
                latency_ms=round(gin.latency_ms, 1),
                cost_usd=gin.cost_usd,
                guardrail="input:" + ",".join(gin.policies),
            )
        with observe("retrieve", as_type="retriever", input=question, metadata={"top_k": self.top_k}) as span:
            hits = self.index.search(question, self.top_k)
            span.update(output=[{"id": h.chunk.id, "score": round(h.score, 4)} for h in hits])
        user = self.prompt.render(context=format_context(hits), question=question)
        with observe(
            "generate",
            as_type="generation",
            model=self.llm.model_id,
            input=[{"role": "system", "content": self.prompt.system}, {"role": "user", "content": user}],
            metadata={"prompt_version": prompt_version},
        ) as gen:
            resp = self.llm.generate(self.prompt.system, user)
            price = load_pricing(get_settings().pricing_path).get(resp.model_id)
            cost = request_cost(price, resp.input_tokens, resp.output_tokens, resp.latency_ms)
            gen.update(
                output=resp.text,
                model=resp.model_id,
                usage_details={"input": resp.input_tokens, "output": resp.output_tokens},
                **({"cost_details": {"total": cost}} if cost is not None else {}),
            )
        contexts = [h.chunk.text for h in hits]
        text = resp.text.strip()
        gout = self._guard("output", self.guardrail.check_output, text, question, contexts)
        sources = [
            {"n": i, "id": h.chunk.id, "title": h.chunk.title, "url": h.chunk.url, "score": round(h.score, 4)}
            for i, h in enumerate(hits, start=1)
        ]
        guard_cost = gin.cost_usd + gout.cost_usd
        return Answer(
            answer=gout.text if gout.blocked else text,
            sources=[] if gout.blocked else sources,
            prompt_version=prompt_version,
            model_id=resp.model_id,
            input_tokens=resp.input_tokens,
            output_tokens=resp.output_tokens,
            # User-facing latency: model plus guardrail checks (retrieval is local and negligible).
            latency_ms=round(resp.latency_ms + gin.latency_ms + gout.latency_ms, 1),
            cost_usd=None if cost is None else cost + guard_cost,
            guardrail="output:" + ",".join(gout.policies) if gout.blocked else None,
            grounding_score=gout.grounding,
            contexts=contexts,
        )
