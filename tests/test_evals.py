from types import SimpleNamespace

from evalgate.evals import GoldItem, check_thresholds, generation_metrics, retrieval_metrics
from evalgate.index import VectorIndex
from evalgate.providers.embeddings import FakeEmbedder


def test_retrieval_metrics(fake_env):
    index = VectorIndex.build(fake_env.corpus_path, FakeEmbedder())
    items = [
        GoldItem("a", "how often can my landlord increase rent", "", ["https://www.gov.uk/rent-increases"]),
        GoldItem("b", "best mortgage", "", [], expect_refusal=True),
    ]
    m = retrieval_metrics(index, items, k=2)
    assert m["hit_rate_at_k"] == 1.0 and m["mrr"] == 1.0
    assert len(m["items"]) == 1


def test_check_thresholds_handles_latency_direction():
    results = {"generation": {"faithfulness": 0.9, "p95_latency_ms": 9000}}
    thresholds = {"generation": {"faithfulness": 0.85, "p95_latency_ms": 8000}}
    failures = check_thresholds(results, thresholds)
    assert len(failures) == 1 and "p95_latency_ms" in failures[0]


class _Pipeline:
    def __init__(self, text):
        self.text = text

    def answer(self, question):
        sources = [{"n": i} for i in range(1, 5)]
        return SimpleNamespace(
            answer=self.text,
            sources=sources,
            contexts=["ctx"],
            model_id="m",
            input_tokens=1,
            output_tokens=1,
            latency_ms=1.0,
        )


class _Judge:
    def __init__(self, verdict):
        self.verdict = verdict

    def generate(self, system, user):
        return SimpleNamespace(text=self.verdict)


def _row(answer, verdict='{"faithfulness": 1, "correctness": 1, "refused": false}'):
    items = [GoldItem("a", "q", "ref", []), GoldItem("r", "q", "", [], expect_refusal=True)]
    rows = generation_metrics(_Pipeline(answer), _Judge(verdict), items, {})["items"]
    return {r["id"]: r for r in rows}


def test_judge_refusal_verdict_wins_over_keywords():
    assert _row("If you don't know your rate, it is 4% [1].")["r"]["refused"] is False


def test_citation_must_reference_retrieved_passage():
    assert _row("Yes [2].")["a"]["cited"] is True
    assert _row("Yes [9].")["a"]["cited"] is False
