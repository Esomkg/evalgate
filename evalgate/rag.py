from dataclasses import dataclass, field

from evalgate.index import Hit, VectorIndex
from evalgate.prompts import Prompt
from evalgate.providers.llm import LLM


@dataclass
class Answer:
    answer: str
    sources: list[dict]
    prompt_version: str
    model_id: str
    input_tokens: int
    output_tokens: int
    latency_ms: float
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
        hits = self.index.search(question, self.top_k)
        user = self.prompt.render(context=format_context(hits), question=question)
        resp = self.llm.generate(self.prompt.system, user)
        return Answer(
            answer=resp.text.strip(),
            sources=[
                {"n": i, "id": h.chunk.id, "title": h.chunk.title, "url": h.chunk.url, "score": round(h.score, 4)}
                for i, h in enumerate(hits, start=1)
            ],
            prompt_version=f"{self.prompt.name}/{self.prompt.version}",
            model_id=resp.model_id,
            input_tokens=resp.input_tokens,
            output_tokens=resp.output_tokens,
            latency_ms=round(resp.latency_ms, 1),
            contexts=[h.chunk.text for h in hits],
        )
