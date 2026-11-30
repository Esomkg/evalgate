import json
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from evalgate import metrics, tracing
from evalgate.api import app
from evalgate.config import get_settings
from evalgate.rag import Answer


def answer(text="Your landlord must protect it [1].", cost=0.00003):
    return Answer(text, [], "answer/v2", "m", 100, 20, 812.5, cost_usd=cost)


def test_emf_record_shape():
    rec = metrics.record_answer(answer(), "bedrock", fallback=False, trace_id="t1")
    spec = rec["_aws"]["CloudWatchMetrics"][0]
    assert spec["Namespace"] == "EvalGate"
    assert spec["Dimensions"] == [["Route"], []]
    names = {m["Name"] for m in spec["Metrics"]}
    assert names == {
        "Requests",
        "Errors",
        "LatencyMs",
        "InputTokens",
        "OutputTokens",
        "CostUSD",
        "Refused",
        "Fallback",
        "GuardrailBlocked",
    }
    assert all(name in rec for name in names)  # EMF requires each metric value at the top level
    assert rec["Route"] == "bedrock" and rec["TraceId"] == "t1" and rec["Refused"] == 0


def test_emf_refusal_fallback_and_unpriced():
    rec = metrics.record_answer(answer("I can only help with renting questions.", cost=None), "x", fallback=True)
    assert rec["Refused"] == 1 and rec["Fallback"] == 1
    assert "CostUSD" not in rec and "CostUSD" not in {m["Name"] for m in rec["_aws"]["CloudWatchMetrics"][0]["Metrics"]}


def test_ask_emits_one_metric_line(fake_env, capsys):
    with TestClient(app) as client:
        body = client.post("/ask", json={"question": "How long does my landlord have to answer about a pet?"}).json()
    assert body["trace_id"] is None and body["cost_usd"] is None
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith('{"_aws"')]
    assert len(lines) == 1 and lines[0]["Requests"] == 1 and lines[0]["Errors"] == 0


def test_ask_failure_emits_error_metric(fake_env, capsys, monkeypatch):
    with TestClient(app, raise_server_exceptions=False) as client:
        router = client.app.state.router
        p = router.pipelines[router.primary.name]
        monkeypatch.setattr(p.llm, "generate", lambda *a: (_ for _ in ()).throw(TimeoutError("bedrock")))
        assert client.post("/ask", json={"question": "pets?"}).status_code == 500
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith('{"_aws"')]
    assert lines[-1]["Errors"] == 1 and lines[-1]["ErrorType"] == "TimeoutError"


class FakeObservation:
    def __init__(self, log, name):
        self.log, self.name, self.trace_id = log, name, "trace-123"

    def update(self, **kw):
        self.log.append((self.name, "update", sorted(kw)))

    def update_trace(self, **kw):
        self.log.append((self.name, "update_trace", sorted(kw)))


class FakeLangfuse:
    def __init__(self):
        self.log = []

    @contextmanager
    def start_as_current_observation(self, name, as_type, **kw):
        self.log.append((name, "start", as_type))
        yield FakeObservation(self.log, name)

    def shutdown(self):
        self.log.append(("client", "shutdown", None))


@pytest.fixture
def fake_langfuse(monkeypatch):
    lf = FakeLangfuse()
    monkeypatch.setattr(tracing, "_client", lf)
    monkeypatch.setattr(tracing, "_initialised", True)
    return lf


def test_ask_trace_has_retrieval_and_generation(fake_env, fake_langfuse):
    with TestClient(app) as client:
        body = client.post("/ask", json={"question": "Can I keep a pet?"}, headers={"X-EvalGate-User": "u1"}).json()
    assert body["trace_id"] == "trace-123"
    starts = [(name, kind) for name, event, kind in fake_langfuse.log if event == "start"]
    assert starts == [("ask", "span"), ("retrieve", "retriever"), ("generate", "generation")]
    gen_update = next(kw for name, event, kw in fake_langfuse.log if name == "generate" and event == "update")
    assert "usage_details" in gen_update
    assert ("client", "shutdown", None) in fake_langfuse.log


def test_tracing_disabled_without_keys(fake_env, monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    get_settings.cache_clear()
    monkeypatch.setattr(tracing, "_client", None)
    monkeypatch.setattr(tracing, "_initialised", False)
    with tracing.observe("x") as obs:
        obs.update(output="ignored")
    assert tracing.client() is None


def test_langfuse_keys_read_from_dotenv(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    (tmp_path / ".env").write_text("LANGFUSE_PUBLIC_KEY=pk-lf-x\nLANGFUSE_SECRET_KEY=sk-lf-y\n")
    get_settings.cache_clear()
    s = get_settings()
    assert (s.langfuse_public_key, s.langfuse_secret_key) == ("pk-lf-x", "sk-lf-y")
    get_settings.cache_clear()
