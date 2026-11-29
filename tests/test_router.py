import json
from collections import Counter

import pytest
from fastapi.testclient import TestClient

from evalgate.api import app
from evalgate.config import get_settings
from evalgate.router import Route, Router, parse_routes


class _Pipeline:
    def __init__(self, name, fail=False):
        self.name, self.fail = name, fail

    def answer(self, question):
        if self.fail:
            raise RuntimeError("model server down")
        return self.name


def _router(weights, fail=()):
    routes = [Route(n, "fake", "", w) for n, w in weights.items()]
    return Router(routes, {n: _Pipeline(n, n in fail) for n in weights})


def test_weighted_split_and_sticky_keys():
    router = _router({"a": 0.9, "b": 0.1})
    counts = Counter(router.pick(f"user-{i}").name for i in range(5000))
    assert 0.07 < counts["b"] / 5000 < 0.13
    assert {router.pick("alice").name for _ in range(20)} == {router.pick("alice").name}


def test_zero_weight_route_never_picked():
    router = _router({"a": 1.0, "b": 0.0})
    assert {router.pick(f"u{i}").name for i in range(500)} == {"a"}


def test_falls_back_to_primary_when_candidate_fails():
    router = _router({"a": 0.0, "b": 1.0}, fail={"b"})
    answer, route, fallback = router.answer("q")
    assert (answer, route.name, fallback) == ("a", "a", True)


def test_primary_failure_is_raised():
    router = _router({"a": 1.0}, fail={"a"})
    with pytest.raises(RuntimeError):
        router.answer("q")


def test_parse_routes_validates(fake_env, monkeypatch):
    assert [r.name for r in parse_routes(get_settings())] == ["primary"]
    monkeypatch.setenv("EVALGATE_ROUTES", json.dumps([{"name": "x", "provider": "fake", "model_id": "", "weight": 0}]))
    get_settings.cache_clear()
    with pytest.raises(ValueError):
        parse_routes(get_settings())


def test_empty_route_model_id_uses_deployed_model(fake_env, monkeypatch):
    monkeypatch.setenv("EVALGATE_LLM_MODEL_ID", "tested-model")
    monkeypatch.setenv("EVALGATE_ROUTES", json.dumps([{"name": "x", "provider": "fake", "model_id": "", "weight": 1}]))
    get_settings.cache_clear()
    assert parse_routes(get_settings())[0].model_id == "tested-model"


def test_api_reports_route(fake_env, monkeypatch):
    routes = [
        {"name": "control", "provider": "fake", "model_id": "", "weight": 0.5},
        {"name": "candidate", "provider": "fake", "model_id": "", "weight": 0.5},
    ]
    monkeypatch.setenv("EVALGATE_ROUTES", json.dumps(routes))
    get_settings.cache_clear()
    with TestClient(app) as client:
        assert [r["name"] for r in client.get("/health").json()["routes"]] == ["control", "candidate"]
        seen = {
            client.post("/ask", json={"question": "pet request?"}, headers={"X-EvalGate-User": f"u{i}"}).json()["route"]
            for i in range(30)
        }
        assert seen == {"control", "candidate"}


def test_ollama_retries_dropped_connection(monkeypatch):
    import httpx

    from evalgate.providers import llm as llm_mod

    calls = []

    def fake_post(url, json, timeout):
        calls.append(url)
        if len(calls) == 1:
            raise httpx.RemoteProtocolError("Server disconnected")
        return httpx.Response(
            200,
            json={"message": {"content": "ok [1]"}, "prompt_eval_count": 5, "eval_count": 2},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(llm_mod.httpx, "post", fake_post)
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    resp = llm_mod.OllamaLLM("m", "http://x", 64, 0.0).generate("sys", "user")
    assert (resp.text, resp.input_tokens, len(calls)) == ("ok [1]", 5, 2)
