"""Online evaluation of live answers: the steps of the daily Step Functions job (infra/terraform/feedback.tf).

Runs in Lambda with only the standard library and boto3, so it ships as this file plus evalgate/__init__.py.

  collect    ids of answers since the last run: every thumbs-down plus a sample of the rest
  judge      the judge model scores one answer for faithfulness to its passages and relevance to the question
  summarize  online-quality metrics to CloudWatch; poorly rated or scored answers to S3 as golden-set candidates
"""

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import boto3
from botocore.config import Config

NAMESPACE = "EvalGate"

JUDGE_SYSTEM = """You are a strict evaluator of an assistant that answers questions about renting privately in England.
There is no reference answer. Return ONLY a JSON object with these keys:
  "faithfulness": number 0-1, the share of claims in ANSWER that are supported by PASSAGES (1 if it makes no claims),
  "relevance": number 0-1, how directly ANSWER addresses QUESTION (a refusal of an out-of-scope question is 1),
  "refused": true if ANSWER declines or says it does not know; else false,
  "reason": one short sentence."""

JUDGE_USER = """QUESTION: {question}

PASSAGES:
{passages}

ANSWER: {answer}"""

_clients: dict = {}


def _client(name: str):
    if name not in _clients:
        retries = Config(retries={"mode": "adaptive", "max_attempts": 10})
        _clients[name] = boto3.client(name, region_name=os.environ.get("AWS_REGION", "eu-north-1"), config=retries)
    return _clients[name]


def table():
    if "table" not in _clients:
        _clients["table"] = boto3.resource("dynamodb").Table(os.environ["FEEDBACK_TABLE"])
    return _clients["table"]


def _setting(event: dict, key: str, default: str) -> str:
    return str((event.get("input") or {}).get(key, os.environ.get(key.upper(), default)))


def sampled(request_id: str, rate: float) -> bool:
    """Deterministic per request, so a re-run of the same window judges the same answers."""
    return int(hashlib.sha256(request_id.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF < rate


def is_poor(result: dict, threshold: float) -> bool:
    if result.get("rating") == "down":
        return True
    return any(result.get(m) is not None and result[m] < threshold for m in ("faithfulness", "relevance"))


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def collect(event: dict) -> dict:
    hours = float(_setting(event, "lookback_hours", "24"))
    rate = float(_setting(event, "sample_rate", "0.2"))
    limit = int(_setting(event, "max_items", "50"))
    # The scheduler passes its scheduled time (a fixed UTC hour), so consecutive runs cover back-to-back windows.
    raw = _setting(event, "until", "")
    end = datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else datetime.now(timezone.utc)
    since, until = _iso(end - timedelta(hours=hours)), _iso(end)
    # A scan is fine at demo volume: items expire after feedback_ttl_days, so the table stays small.
    rows: list[dict] = []
    kwargs = {
        "ProjectionExpression": "#id, #at, #r, #rt",
        "ExpressionAttributeNames": {"#id": "request_id", "#at": "created_at", "#r": "rating", "#rt": "rated_at"},
    }
    while True:
        page = table().scan(**kwargs)
        rows += page.get("Items", [])
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def in_window(r: dict, key: str) -> bool:
        return since <= (r.get(key) or "") < until

    fresh = [r for r in rows if in_window(r, "created_at")]
    # A thumbs-down counts in the window it was given, even on an older (possibly already judged) answer.
    down = [r["request_id"] for r in rows if r.get("rating") == "down" and (r in fresh or in_window(r, "rated_at"))]
    rest = [r["request_id"] for r in fresh if r.get("rating") != "down" and sampled(r["request_id"], rate)]
    return {
        "since": since,
        "until": until,
        "seen": len(fresh),
        "thumbs_down": len(down),
        "items": (down + rest)[:limit],
        "input": event.get("input") or {},  # passed on so summarize sees the same overrides
    }


def parse_verdict(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError(f"judge returned no JSON: {text[:200]}")
    raw = json.loads(match.group(0))
    clamp = lambda v: min(max(float(v), 0.0), 1.0)  # noqa: E731
    return {
        "faithfulness": clamp(raw.get("faithfulness", 0)),
        "relevance": clamp(raw.get("relevance", 0)),
        "refused": bool(raw.get("refused", False)),
        "reason": str(raw.get("reason", ""))[:500],
    }


def judge(event: dict) -> dict:
    rid = event["request_id"]
    item = table().get_item(Key={"request_id": rid}).get("Item")
    if not item:
        return {"request_id": rid, "missing": True}
    out = {"request_id": rid, "rating": item.get("rating"), "faithfulness": None, "relevance": None}
    if item.get("judge"):
        # Judged by an earlier run (a rerun of a failed window, or a later thumbs-down): reuse the verdict.
        return {**out, **{m: float(v) for m, v in item["judge"].items() if m in ("faithfulness", "relevance")}}
    if item.get("guardrail"):
        # The guardrail replaced the answer with fixed text, so there is no generation to score.
        verdict = {"blocked": item["guardrail"]}
    else:
        try:
            resp = _client("bedrock-runtime").converse(
                modelId=os.environ["JUDGE_MODEL_ID"],
                system=[{"text": JUDGE_SYSTEM}],
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "text": JUDGE_USER.format(
                                    question=item["question"],
                                    passages="\n\n".join(item.get("contexts") or []) or "(none)",
                                    answer=item["answer"],
                                )
                            }
                        ],
                    }
                ],
                inferenceConfig={"maxTokens": 300, "temperature": 0.0},
            )
            verdict = parse_verdict("".join(b.get("text", "") for b in resp["output"]["message"]["content"]))
        except Exception as exc:  # one bad item must not fail the whole run
            return {**out, "error": f"{type(exc).__name__}: {exc}"[:300]}
        out.update(faithfulness=verdict["faithfulness"], relevance=verdict["relevance"])
    table().update_item(
        Key={"request_id": rid},
        UpdateExpression="SET judge = :j, judged_at = :t",
        ExpressionAttributeValues={
            ":j": json.loads(json.dumps(verdict), parse_float=Decimal),
            ":t": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
    )
    return out


def _plain(obj):
    return json.loads(json.dumps(obj, default=lambda d: float(d) if isinstance(d, Decimal) else str(d)))


def candidate(item: dict) -> dict:
    """A golden-set row for a human to finish: write `reference` and `source_urls`, then `evalgate.feedback promote`."""
    item = _plain(item)
    return {
        "id": "fb-" + item["request_id"][:12],
        "question": item["question"],
        "reference": "",
        "source_urls": [],
        "expect_refusal": False,
        "review": {
            k: item.get(k)
            for k in (
                "request_id",
                "created_at",
                "answer",
                "source_urls",
                "model_id",
                "prompt_version",
                "version",
                "guardrail",
                "rating",
                "comment",
                "judge",
            )
        },
    }


def summarize(event: dict) -> dict:
    threshold = float(_setting(event, "poor_threshold", "0.7"))
    results = [r for r in event.get("results") or [] if not r.get("missing")]
    judged = [r for r in results if r.get("faithfulness") is not None]
    poor = [r for r in results if is_poor(r, threshold)]
    summary = {
        "OnlineJudged": len(judged),
        "OnlineThumbsDown": sum(r.get("rating") == "down" for r in results),
        "OnlinePoorAnswers": len(poor),
        "OnlineJudgeErrors": sum("error" in r for r in results),
    }
    if judged:
        summary["OnlineFaithfulness"] = round(sum(r["faithfulness"] for r in judged) / len(judged), 4)
        summary["OnlineRelevance"] = round(sum(r["relevance"] for r in judged) / len(judged), 4)
    if results:
        _client("cloudwatch").put_metric_data(
            Namespace=NAMESPACE,
            MetricData=[
                {"MetricName": k, "Value": v, "Unit": "None" if isinstance(v, float) else "Count"}
                for k, v in summary.items()
            ],
        )
    key = None
    rows = [candidate(i) for r in poor if (i := table().get_item(Key={"request_id": r["request_id"]}).get("Item"))]
    if rows:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        key = f"candidates/{day}/{event.get('execution', 'manual')}.jsonl"
        body = "".join(json.dumps(r) + "\n" for r in rows)
        _client("s3").put_object(Bucket=os.environ["FEEDBACK_BUCKET"], Key=key, Body=body.encode())
    return {**summary, "candidates": len(rows), "candidates_key": key}


STEPS = {"collect": collect, "judge": judge, "summarize": summarize}


def handler(event: dict, context=None) -> dict:
    return STEPS[event["step"]](event)
