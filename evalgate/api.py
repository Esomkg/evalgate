import logging
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, Request
from pydantic import BaseModel, StringConstraints

from evalgate import __version__
from evalgate.config import get_settings
from evalgate.index import VectorIndex
from evalgate.prompts import load_prompt
from evalgate.providers.embeddings import build_embedder
from evalgate.providers.llm import build_llm
from evalgate.rag import RAGPipeline

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("evalgate")


class AskRequest(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=1000)]


class Source(BaseModel):
    n: int
    id: str
    title: str
    url: str
    score: float


class AskResponse(BaseModel):
    answer: str
    sources: list[Source]
    prompt_version: str
    model_id: str
    input_tokens: int
    output_tokens: int
    latency_ms: float


def build_pipeline() -> RAGPipeline:
    s = get_settings()
    index = VectorIndex.load_or_build(s.corpus_path, s.index_dir, build_embedder(s))
    prompt = load_prompt(s.prompts_dir, s.prompt_name, s.prompt_version)
    return RAGPipeline(index, build_llm(s), prompt, s.top_k)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pipeline = build_pipeline()
    log.info("pipeline ready: %d chunks", len(app.state.pipeline.index.chunks))
    yield


app = FastAPI(title="EvalGate", version=__version__, lifespan=lifespan)


@app.get("/health")
def health(request: Request) -> dict:
    p: RAGPipeline = request.app.state.pipeline
    return {
        "status": "ok",
        "version": __version__,
        "prompt_version": f"{p.prompt.name}/{p.prompt.version}",
        "model_id": p.llm.model_id,
        "embedder": p.index.embedder.name,
        "chunks": len(p.index.chunks),
    }


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest, request: Request) -> AskResponse:
    result = request.app.state.pipeline.answer(body.question)
    log.info(
        "ask prompt=%s model=%s in_tokens=%d out_tokens=%d latency_ms=%.0f",
        result.prompt_version,
        result.model_id,
        result.input_tokens,
        result.output_tokens,
        result.latency_ms,
    )
    return AskResponse(**{k: v for k, v in result.__dict__.items() if k != "contexts"})
