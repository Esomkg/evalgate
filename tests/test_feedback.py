import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from evalgate import online
from evalgate.api import app
from evalgate.feedback import merge_candidates, promote, read_jsonl, write_jsonl


def test_ask_returns_request_id_and_feedback_is_recorded(fake_env, capsys):
    with TestClient(app) as client:
        body = client.post("/ask", json={"question": "How long does my landlord have to answer about a pet?"}).json()
        rid = body["request_id"]
        stored = app.state.store.items[rid]
        assert stored["question"].startswith("How long")
        assert stored["contexts"] and stored["source_urls"][0] == "https://www.gov.uk/pets"

        resp = client.post("/feedback", json={"request_id": rid, "rating": "down", "comment": "too vague"})
        assert resp.status_code == 200
        assert stored["rating"] == "down" and stored["comment"] == "too vague"

    emf = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith('{"_aws"')]
    assert emf[-1]["ThumbsDown"] == 1 and emf[-1]["ThumbsUp"] == 0 and emf[-1]["RequestId"] == rid


def test_feedback_rejects_unknown_ids_and_bad_ratings(fake_env):
    with TestClient(app) as client:
        assert client.post("/feedback", json={"request_id": "nope", "rating": "up"}).status_code == 404
        rid = client.post("/ask", json={"question": "Can I keep a pet?"}).json()["request_id"]
        assert client.post("/feedback", json={"request_id": rid, "rating": "meh"}).status_code == 422


def test_ask_still_answers_when_storage_fails(fake_env):
    class Broken:
        def put(self, record):
            raise RuntimeError("dynamodb down")

    with TestClient(app) as client:
        app.state.store = Broken()
        assert client.post("/ask", json={"question": "Can I keep a pet?"}).status_code == 200


class FakeTable:
    def __init__(self, items):
        self.items = {i["request_id"]: dict(i) for i in items}

    def scan(self, **kwargs):
        return {"Items": [dict(i) for i in self.items.values()]}

    def get_item(self, Key):
        item = self.items.get(Key["request_id"])
        return {"Item": dict(item)} if item else {}

    def update_item(self, Key, ExpressionAttributeValues, **kwargs):
        self.items[Key["request_id"]].update(judge=ExpressionAttributeValues[":j"])
        self.items[Key["request_id"]]["judged_at"] = ExpressionAttributeValues[":t"]


class FakeAWS:
    def __init__(self, reply="{}"):
        self.reply, self.calls = reply, []

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        return {"output": {"message": {"content": [{"text": self.reply}]}}}

    def put_metric_data(self, **kwargs):
        self.calls.append(kwargs)

    def put_object(self, **kwargs):
        self.calls.append(kwargs)


def _row(rid, **kw):
    return {
        "request_id": rid,
        "created_at": "2026-01-02T01:00:00+00:00",
        "question": f"question {rid}?",
        "answer": "Your landlord must protect your deposit [1].",
        "contexts": ["Deposits must be protected within 30 days."],
        "source_urls": ["https://www.gov.uk/deposits"],
        **kw,
    }


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("JUDGE_MODEL_ID", "judge")
    monkeypatch.setenv("FEEDBACK_BUCKET", "bucket")
    fakes = {"bedrock-runtime": FakeAWS(), "cloudwatch": FakeAWS(), "s3": FakeAWS()}
    monkeypatch.setattr(online, "_clients", fakes)
    return fakes


def test_collect_takes_every_thumbs_down_and_a_sample(aws):
    rows = [_row(f"id{i}") for i in range(200)] + [_row("old", created_at="2000-01-01")]
    rows.insert(0, _row("bad", rating="down", rated_at="2026-01-02T02:00:00+00:00"))
    rows.append(_row("after-cutoff", rating="down", rated_at="2026-01-02T06:30:00+00:00"))
    rows.append(_row("late", rating="down", created_at="2025-12-01", rated_at="2026-01-02T05:00:00+00:00"))
    rows.append(_row("done", rating="down", created_at="2025-12-01", rated_at="2025-12-02"))
    rows.append(_row("judged", rating="down", rated_at="2026-01-02T03:00:00+00:00", judge={"faithfulness": 0.9}))
    rows.append(_row("tomorrow", created_at="2026-01-02T06:00:00+00:00"))
    aws["table"] = FakeTable(rows)
    params = {"until": "2026-01-02T06:00:00Z", "sample_rate": 0.25, "max_items": 500}
    out = online.collect({"input": params})
    assert out["since"] == "2026-01-01T06:00:00+00:00"
    assert out["items"][:3] == ["bad", "late", "judged"]
    assert not {"old", "done", "tomorrow", "after-cutoff"} & set(out["items"])
    assert 20 < len(out["items"]) < 80  # ~25% of 200
    assert out == online.collect({"input": params})  # deterministic


def test_judge_scores_and_records_verdict(aws):
    aws["table"] = FakeTable([_row("a", rating="down")])
    aws["bedrock-runtime"].reply = 'Sure: {"faithfulness": 1.4, "relevance": 0.5, "refused": false, "reason": "ok"}'
    out = online.judge({"request_id": "a"})
    assert out == {"request_id": "a", "rating": "down", "faithfulness": 1.0, "relevance": 0.5}
    assert aws["table"].items["a"]["judge"]["relevance"] == Decimal("0.5")
    assert "Deposits must be protected" in aws["bedrock-runtime"].calls[0]["messages"][0]["content"][0]["text"]


def test_judge_reuses_an_earlier_verdict(aws):
    aws["table"] = FakeTable([_row("a", rating="down", judge={"faithfulness": Decimal("0.4"), "relevance": 1})])
    assert online.judge({"request_id": "a"}) == {
        "request_id": "a",
        "rating": "down",
        "faithfulness": 0.4,
        "relevance": 1.0,
    }
    assert not aws["bedrock-runtime"].calls


def test_judge_skips_guardrail_blocks_and_survives_bad_output(aws):
    aws["table"] = FakeTable([_row("g", guardrail="output:grounding:GROUNDING"), _row("x")])
    assert online.judge({"request_id": "g"})["faithfulness"] is None
    assert not aws["bedrock-runtime"].calls
    aws["bedrock-runtime"].reply = "no json here"
    assert "error" in online.judge({"request_id": "x"})
    assert online.judge({"request_id": "missing"})["missing"]


def test_summarize_publishes_metrics_and_candidates(aws):
    aws["table"] = FakeTable([_row("good"), _row("weak"), _row("down", rating="down", comment="wrong")])
    results = [
        {"request_id": "good", "faithfulness": 1.0, "relevance": 1.0},
        {"request_id": "weak", "faithfulness": 0.4, "relevance": 1.0},
        {"request_id": "down", "rating": "down", "faithfulness": 0.9, "relevance": 0.9},
    ]
    out = online.summarize({"results": results, "execution": "run1", "input": {}})
    assert out["OnlineJudged"] == 3 and out["OnlinePoorAnswers"] == 2 and out["candidates"] == 2
    assert out["OnlineFaithfulness"] == pytest.approx(0.7667, abs=1e-4)
    put = aws["s3"].calls[0]
    assert put["Key"].endswith("/run1.jsonl")
    rows = [json.loads(line) for line in put["Body"].decode().splitlines()]
    assert {r["review"]["request_id"] for r in rows} == {"weak", "down"}
    assert rows[0]["reference"] == "" and rows[0]["source_urls"] == []
    names = {m["MetricName"] for m in aws["cloudwatch"].calls[0]["MetricData"]}
    assert {"OnlineFaithfulness", "OnlinePoorAnswers"} <= names


def test_summarize_with_nothing_to_judge_is_quiet(aws):
    aws["table"] = FakeTable([])
    assert online.summarize({"results": []})["candidates_key"] is None
    assert not aws["cloudwatch"].calls and not aws["s3"].calls


def test_promote_moves_only_reviewed_candidates():
    golden = [
        {"id": "q098", "question": "Old?", "reference": "x", "source_urls": ["u"]},
        {"id": "r012", "question": "Mortgage?", "reference": "", "source_urls": [], "expect_refusal": True},
    ]
    candidates = [
        {"id": "fb-1", "question": "New?", "reference": " Yes. ", "source_urls": ["u"], "review": {}},
        {"id": "fb-2", "question": "Unreviewed?", "reference": "", "source_urls": []},
        {"id": "fb-3", "question": "Stock tips?", "reference": "", "source_urls": [], "expect_refusal": True},
        {"id": "fb-4", "question": "old?", "reference": "dup", "source_urls": ["u"]},
        {"id": "fb-5", "question": "Old? ", "reference": "", "source_urls": []},
    ]
    added, waiting = promote(candidates, golden)
    assert added == [
        {"id": "q099", "question": "New?", "reference": "Yes.", "source_urls": ["u"], "expect_refusal": False},
        {"id": "r013", "question": "Stock tips?", "reference": "", "source_urls": [], "expect_refusal": True},
    ]
    assert [c["id"] for c in waiting] == ["fb-2"]


def test_merge_candidates_keeps_review_edits():
    existing = [{"id": "fb-1", "question": "A?", "reference": "edited"}]
    new = [{"id": "fb-1", "question": "A?", "reference": ""}, {"id": "fb-2", "question": "B?"}]
    new += [{"id": "fb-2", "question": "B?"}, {"id": "fb-3", "question": "promoted already?"}]
    merged = merge_candidates(existing, new, golden=[{"question": "Promoted already?"}])
    assert merged == [existing[0], {"id": "fb-2", "question": "B?"}]


def test_jsonl_round_trips_unicode_line_separators(tmp_path):
    rows = [{"id": "fb-1", "question": "Pasted\u2028question\u0085?"}, {"id": "fb-2"}]
    write_jsonl(tmp_path / "c.jsonl", rows)
    assert read_jsonl(tmp_path / "c.jsonl") == rows
