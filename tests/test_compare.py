import argparse

import pytest

from evalgate.compare import parse_candidate, sample, summarize_candidate, to_markdown
from evalgate.evals import GoldItem, request_cost


def test_request_cost_token_and_hourly_pricing():
    assert request_cost({"input": 1.0, "output": 2.0}, 1_000_000, 500_000, 999) == pytest.approx(2.0)
    assert request_cost({"hourly_usd": 3.6}, 10, 10, 1000) == pytest.approx(0.001)
    assert request_cost(None, 10, 10, 1000) is None


def test_parse_candidate():
    assert parse_candidate("ollama:qwen2.5:3b") == ("ollama", "qwen2.5:3b")
    with pytest.raises(argparse.ArgumentTypeError):
        parse_candidate("bedrock")


def test_sample_keeps_all_refusals():
    items = [GoldItem(f"q{i}", "q", "r", [], False) for i in range(5)] + [GoldItem("r1", "q", None, [], True)]
    assert [i.id for i in sample(items, 2)] == ["q0", "q1", "r1"]


def test_summary_marks_gate_failures_in_markdown():
    gen = {
        "faithfulness": 0.9,
        "correctness": 0.9,
        "citation_rate": 1.0,
        "refusal_accuracy": 0.5,
        "p95_latency_ms": 100.0,
        "avg_cost_usd": 0.00002,
    }
    row = summarize_candidate("ollama:x", gen, {"refusal_accuracy": 1.0})
    assert not row["passes_gate"]
    md = to_markdown([row], 10, "judge")
    assert "| `ollama:x` |" in md and "FAIL" in md and "0.0200" in md
