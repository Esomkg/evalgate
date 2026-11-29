from dataclasses import dataclass, field

from evalgate.config import get_settings
from evalgate.costs import load_pricing, request_cost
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
    contexts: list[str] = field(repr=False, default_factory=list)


def format_context(hits: list[Hit]) -> str:
    return "\n\n".join(f"[{i}] {h.chunk.title}\n{h.chunk.text}" for i, h in enumerate(hits, start=1))


class RAGPipeline:
    def __init__(self, index: VectorIndex, llm: LLM, prompt: Prompt, top_k: int):
        self.index = index
        self.llm = llm
        self.prompt = prompt
        self.top_k = top_k

    def answer(self, question: str) -> Answer:
        with observe("retrieve", as_type="retriever", input=question, metadata={"top_k": self.top_k}) as span:
            hits = self.index.search(question, self.top_k)
            span.update(output=[{"id": h.chunk.id, "score": round(h.score, 4)} for h in hits])
        user = self.prompt.render(context=format_context(hits), question=question)
        prompt_version = f"{self.prompt.name}/{self.prompt.version}"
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
        return Answer(
            answer=resp.text.strip(),
            sources=[
                {"n": i, "id": h.chunk.id, "title": h.chunk.title, "url": h.chunk.url, "score": round(h.score, 4)}
                for i, h in enumerate(hits, start=1)
            ],
            prompt_version=prompt_version,
            model_id=resp.model_id,
            input_tokens=resp.input_tokens,
            output_tokens=resp.output_tokens,
            latency_ms=round(resp.latency_ms, 1),
            cost_usd=cost,
            contexts=[h.chunk.text for h in hits],
        )
