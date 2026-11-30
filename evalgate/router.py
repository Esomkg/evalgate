"""Weighted A/B routing between answer models, with fallback to the primary route."""

import hashlib
import json
import logging
import random
from dataclasses import dataclass

from evalgate.config import Settings
from evalgate.costs import load_pricing
from evalgate.guardrails import build_guardrail
from evalgate.index import VectorIndex
from evalgate.prompts import Prompt
from evalgate.providers.llm import build_llm
from evalgate.rag import Answer, RAGPipeline

log = logging.getLogger("evalgate.router")


@dataclass
class Route:
    name: str
    provider: str
    model_id: str
    weight: float


def parse_routes(settings: Settings) -> list[Route]:
    """`EVALGATE_ROUTES` is a JSON list of {name, provider, model_id, weight}; the first entry is the primary.

    An empty model_id falls back to `llm_model_id`.
    """
    if not settings.routes.strip():
        return [Route("primary", settings.llm_provider, settings.llm_model_id, 1.0)]
    routes = [Route(**r) for r in json.loads(settings.routes)]
    for r in routes:
        # Empty model_id means "the deployed llm_model_id", so CI's deploy override reaches the route too.
        r.model_id = r.model_id or settings.llm_model_id
    if not routes or any(r.weight < 0 for r in routes) or sum(r.weight for r in routes) <= 0:
        raise ValueError("EVALGATE_ROUTES needs at least one route and positive total weight")
    if len({r.name for r in routes}) != len(routes):
        raise ValueError("EVALGATE_ROUTES names must be unique")
    return routes


class Router:
    def __init__(self, routes: list[Route], pipelines: dict[str, RAGPipeline]):
        self.routes = routes
        self.pipelines = pipelines
        self.primary = routes[0]

    @classmethod
    def build(cls, settings: Settings, index: VectorIndex, prompt: Prompt) -> "Router":
        routes = parse_routes(settings)
        guardrail = build_guardrail(settings, load_pricing(settings.pricing_path))
        pipelines = {
            r.name: RAGPipeline(index, build_llm(settings, r.provider, r.model_id), prompt, settings.top_k, guardrail)
            for r in routes
        }
        return cls(routes, pipelines)

    def pick(self, key: str | None = None) -> Route:
        """Hash a caller key so the same user keeps the same variant; otherwise pick at random."""
        total = sum(r.weight for r in self.routes)
        if key:
            point = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) / 0x100000000 * total
        else:
            point = random.random() * total
        for r in self.routes:
            point -= r.weight
            if point < 0:
                return r
        return self.routes[-1]

    def answer(self, question: str, key: str | None = None) -> tuple[Answer, Route, bool]:
        route = self.pick(key)
        try:
            return self.pipelines[route.name].answer(question), route, False
        except Exception:
            if route is self.primary:
                raise
            log.exception("route %s failed; falling back to %s", route.name, self.primary.name)
            return self.pipelines[self.primary.name].answer(question), self.primary, True
