from evalgate.evals import GoldItem, check_thresholds, retrieval_metrics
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
