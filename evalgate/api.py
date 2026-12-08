import logging
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, StringConstraints

from evalgate import __version__, metrics, tracing
from evalgate.config import get_settings
from evalgate.feedback import InteractionStore, build_store, interaction
from evalgate.index import VectorIndex
from evalgate.prompts import load_prompt
from evalgate.providers.embeddings import build_embedder
from evalgate.router import Router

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
    cost_usd: float | None
    route: str
    fallback: bool
    guardrail: str | None = None
    grounding_score: float | None = None
    trace_id: str | None = None
    request_id: str


class FeedbackRequest(BaseModel):
    request_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    rating: Literal["up", "down"]
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""


def build_router() -> Router:
    s = get_settings()
    index = VectorIndex.load_or_build(s.corpus_path, s.index_dir, build_embedder(s))
    prompt = load_prompt(s.prompts_dir, s.prompt_name, s.prompt_version)
    return Router.build(s, index, prompt)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.router = build_router()
    app.state.store = build_store(get_settings())
    p = app.state.router.pipelines[app.state.router.primary.name]
    log.info("pipeline ready: %d chunks, routes=%s", len(p.index.chunks), [r.name for r in app.state.router.routes])
    yield
    tracing.shutdown()


app = FastAPI(title="EvalGate", version=__version__, lifespan=lifespan)


@app.get("/health")
def health(request: Request) -> dict:
    router: Router = request.app.state.router
    p = router.pipelines[router.primary.name]
    return {
        "status": "ok",
        "version": __version__,
        "prompt_version": f"{p.prompt.name}/{p.prompt.version}",
        "model_id": p.llm.model_id,
        "embedder": p.index.embedder.name,
        "chunks": len(p.index.chunks),
        "routes": [{"name": r.name, "model_id": r.model_id, "weight": r.weight} for r in router.routes],
    }


@app.post("/ask", response_model=AskResponse)
def ask(
    body: AskRequest,
    request: Request,
    x_evalgate_user: Annotated[str | None, Header(description="sticky A/B assignment key")] = None,
) -> AskResponse:
    router: Router = request.app.state.router
    request_id = uuid.uuid4().hex
    with tracing.observe("ask", input=body.question) as root:
        try:
            result, route, fallback = router.answer(body.question, x_evalgate_user)
        except Exception as e:
            metrics.record_error(router.primary.name, e)
            raise
        root.update(
            output=result.answer,
            metadata={
                "route": route.name,
                "fallback": fallback,
                "model_id": result.model_id,
                "guardrail": result.guardrail,
                "request_id": request_id,
            },
        )
        tags = [route.name, result.prompt_version] + (["guardrail-blocked"] if result.guardrail else [])
        root.update_trace(user_id=x_evalgate_user, tags=tags)
        trace_id = root.trace_id
    metrics.record_answer(result, route.name, fallback, trace_id, request_id)
    store: InteractionStore = request.app.state.store
    try:
        store.put(interaction(request_id, body.question, result, route.name, fallback, trace_id))
    except Exception:
        # Feedback storage is best effort: never fail an answer because it could not be saved.
        log.exception("could not store interaction %s", request_id)
    fields = {k: v for k, v in result.__dict__.items() if k != "contexts"}
    return AskResponse(**fields, route=route.name, fallback=fallback, trace_id=trace_id, request_id=request_id)


@app.post("/feedback")
def feedback(body: FeedbackRequest, request: Request) -> dict:
    """Thumbs up/down on an earlier /ask answer, by its request_id."""
    store: InteractionStore = request.app.state.store
    record = store.rate(body.request_id, body.rating, body.comment)
    if record is None:
        raise HTTPException(status_code=404, detail="unknown request_id")
    metrics.record_feedback(record.get("route") or "unknown", body.rating, body.request_id)
    tracing.score(record.get("trace_id"), "user-feedback", 1.0 if body.rating == "up" else 0.0, body.comment)
    return {"status": "recorded", "request_id": body.request_id, "rating": body.rating}
