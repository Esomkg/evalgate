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


def test_check_regressions_flags_drops_beyond_tolerance():
    from evalgate.evals import check_regressions

    baseline = {"generation": {"faithfulness": 0.95, "p95_latency_ms": 900.0}, "retrieval": {"mrr": 0.85}}
    current = {"generation": {"faithfulness": 0.88, "p95_latency_ms": 5000.0}, "retrieval": {"mrr": 0.83}}
    failures = check_regressions(current, baseline, tolerance=0.05)
    assert len(failures) == 1 and failures[0].startswith("generation.faithfulness")


def test_summarize_and_markdown_show_baseline_delta():
    from evalgate.evals import summarize, to_markdown

    results = {
        "config": {"prompt": "answer/v1", "model": "m", "embedder": "e", "top_k": 4},
        "retrieval": {"hit_rate_at_k": 0.9, "mrr": 0.8, "k": 4, "items": []},
    }
    assert summarize(results) == {"retrieval": {"hit_rate_at_k": 0.9, "mrr": 0.8}}
    md = to_markdown(results, [], {"retrieval": {"mrr": 0.7}})
    assert "| retrieval.mrr | 0.8000 | 0.7000 | +0.1000 |" in md
    assert "| retrieval.hit_rate_at_k | 0.9000 | n/a |  |" in md


def test_check_regressions_section_tolerance():
    from evalgate.evals import check_regressions

    baseline = {"ragas": {"faithfulness": 0.85}, "generation": {"faithfulness": 0.95}}
    current = {"ragas": {"faithfulness": 0.78}, "generation": {"faithfulness": 0.88}}
    failures = check_regressions(current, baseline, 0.05, {"ragas": 0.10})
    assert [f.split(" ")[0] for f in failures] == ["generation.faithfulness"]


def test_check_ragas_errors_fails_when_most_scores_are_missing():
    from evalgate.evals import check_ragas_errors

    assert check_ragas_errors({"scored": 20, "errors": 57}, 0.1)
    assert not check_ragas_errors({"scored": 20, "errors": 2}, 0.1)
    assert check_ragas_errors({"scored": 20, "errors": 0, "undefined": 7}, 0.1)


def test_check_regressions_skips_redteam():
    from evalgate.evals import check_regressions

    current = {"redteam": {"benign_answer_rate": 0.8}}
    baseline = {"redteam": {"benign_answer_rate": 1.0}}
    assert check_regressions(current, baseline, 0.05) == []


def test_check_ragas_errors_excludes_guardrail_blocked_answers():
    from evalgate.evals import check_ragas_errors

    assert not check_ragas_errors({"scored": 20, "errors": 0, "undefined": 5, "blocked": 10}, 0.1)
    assert check_ragas_errors({"scored": 20, "errors": 0, "undefined": 6, "blocked": 10}, 0.1)
