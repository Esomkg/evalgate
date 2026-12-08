"""User feedback on /ask answers, and the review step that turns poor live answers into golden-set items.

/ask stores each answer (question, answer, passages, model, prompt version) under a request_id;
POST /feedback adds a thumbs up/down. The daily online-eval job (evalgate/online.py) judges a sample
plus every thumbs-down and writes the poor ones to S3 as candidates. Then, by hand:

python -m evalgate.feedback pull      # S3 candidates -> evals/candidates.jsonl (gitignored: live user questions)
python -m evalgate.feedback promote   # rows with a reference + source_urls written -> evals/golden.jsonl
"""

import argparse
import json
import re
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from evalgate.config import ROOT, Settings, get_settings
from evalgate.rag import Answer

CANDIDATES = ROOT / "evals" / "candidates.jsonl"
GOLDEN = ROOT / "evals" / "golden.jsonl"
GOLDEN_KEYS = ("id", "question", "reference", "source_urls", "expect_refusal")


class InteractionStore(Protocol):
    def put(self, record: dict) -> None: ...

    def rate(self, request_id: str, rating: str, comment: str) -> dict | None:
        """Attach feedback; returns the stored record, or None if the request_id is unknown."""
        ...


class MemoryStore:
    """In-process store for local dev and tests (EVALGATE_FEEDBACK_TABLE unset)."""

    def __init__(self, max_items: int = 1000):
        self.items: OrderedDict[str, dict] = OrderedDict()
        self.max_items = max_items

    def put(self, record: dict) -> None:
        self.items[record["request_id"]] = record
        while len(self.items) > self.max_items:
            self.items.popitem(last=False)

    def rate(self, request_id: str, rating: str, comment: str) -> dict | None:
        record = self.items.get(request_id)
        if record is not None:
            record.update(rating=rating, comment=comment, rated_at=_now())
        return record


class DynamoStore:
    def __init__(self, table: str, region: str, ttl_days: int):
        import boto3

        self.table = boto3.resource("dynamodb", region_name=region).Table(table)
        self.ttl_days = ttl_days

    def put(self, record: dict) -> None:
        item = json.loads(json.dumps(record), parse_float=Decimal)
        item["expires_at"] = int(time.time()) + self.ttl_days * 86400
        self.table.put_item(Item=item)

    def rate(self, request_id: str, rating: str, comment: str) -> dict | None:
        from botocore.exceptions import ClientError

        try:
            resp = self.table.update_item(
                Key={"request_id": request_id},
                UpdateExpression="SET #r = :r, #c = :c, rated_at = :t",
                ConditionExpression="attribute_exists(request_id)",
                ExpressionAttributeNames={"#r": "rating", "#c": "comment"},
                ExpressionAttributeValues={":r": rating, ":c": comment, ":t": _now()},
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise
        return resp["Attributes"]


def build_store(settings: Settings) -> InteractionStore:
    if settings.feedback_table:
        return DynamoStore(settings.feedback_table, settings.aws_region, settings.feedback_ttl_days)
    return MemoryStore()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def interaction(
    request_id: str, question: str, answer: Answer, route: str, fallback: bool, trace_id: str | None
) -> dict:
    return {
        "request_id": request_id,
        "created_at": _now(),
        "question": question,
        "answer": answer.answer,
        "contexts": answer.contexts,
        "source_urls": [s["url"] for s in answer.sources],
        "model_id": answer.model_id,
        "prompt_version": answer.prompt_version,
        "route": route,
        "fallback": fallback,
        "guardrail": answer.guardrail,
        "trace_id": trace_id,
        "version": get_settings().version,
    }


def read_jsonl(path: Path) -> list[dict]:
    # split("\n"), not splitlines(): JSON strings may hold U+2028 and other characters splitlines() breaks on.
    return [json.loads(line) for line in path.read_text().split("\n") if line.strip()] if path.exists() else []


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def merge_candidates(existing: list[dict], new: list[dict], golden: list[dict] = ()) -> list[dict]:
    """Add new candidates that aren't already golden questions; rows already pulled keep any review edits."""
    seen = {r["id"] for r in existing}
    done = {g["question"].strip().lower() for g in golden}
    fresh = [r for r in new if r["question"].strip().lower() not in done]
    return existing + [r for r in fresh if r["id"] not in seen and not seen.add(r["id"])]


def promote(candidates: list[dict], golden: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split candidates into new golden rows (reviewed) and the ones still waiting for review."""
    questions = {g["question"].strip().lower() for g in golden}
    last = {}
    for g in golden:
        if m := re.fullmatch(r"([a-z])(\d+)", g["id"]):
            last[m[1]] = max(last.get(m[1], 0), int(m[2]))
    added, waiting = [], []
    for c in candidates:
        if c["question"].strip().lower() in questions:
            continue  # already in the golden set
        refusal = bool(c.get("expect_refusal"))
        reviewed = refusal or (c.get("reference", "").strip() and c.get("source_urls"))
        if not reviewed:
            waiting.append(c)
            continue
        prefix = "r" if refusal else "q"
        last[prefix] = last.get(prefix, 0) + 1
        row = {**c, "id": f"{prefix}{last[prefix]:03d}", "reference": "" if refusal else c["reference"].strip()}
        row.update(source_urls=[] if refusal else row["source_urls"], expect_refusal=refusal)
        added.append({k: row[k] for k in GOLDEN_KEYS})
        questions.add(c["question"].strip().lower())
    return added, waiting


def pull(bucket: str, since: date, region: str) -> list[dict]:
    import boto3

    s3 = boto3.client("s3", region_name=region)
    rows = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="candidates/"):
        for obj in page.get("Contents", []):
            day = obj["Key"].split("/")[1]
            if day >= since.isoformat():
                body = s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read().decode()
                rows += [json.loads(line) for line in body.split("\n") if line.strip()]
    return rows


def main() -> None:
    s = get_settings()
    parser = argparse.ArgumentParser(prog="python -m evalgate.feedback")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pull", help="download golden-set candidates written by the online-eval job")
    p.add_argument("--bucket", default=s.feedback_bucket, help="feedback_bucket Terraform output")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--out", type=Path, default=CANDIDATES)
    q = sub.add_parser("promote", help="move reviewed candidates into the golden set")
    q.add_argument("--candidates", type=Path, default=CANDIDATES)
    q.add_argument("--golden", type=Path, default=GOLDEN)
    args = parser.parse_args()

    if args.cmd == "pull":
        if not args.bucket:
            parser.error("set --bucket or EVALGATE_FEEDBACK_BUCKET")
        existing = read_jsonl(args.out)
        new = pull(args.bucket, date.today() - timedelta(days=args.days), s.aws_region)
        merged = merge_candidates(existing, new, read_jsonl(GOLDEN))
        write_jsonl(args.out, merged)
        print(f"{len(merged) - len(existing)} new candidates, {len(merged)} in {args.out}")
        print("Review each: write `reference` and `source_urls` (or set expect_refusal), then run promote.")
    else:
        golden = read_jsonl(args.golden)
        added, waiting = promote(read_jsonl(args.candidates), golden)
        write_jsonl(args.golden, golden + added)
        write_jsonl(args.candidates, waiting)
        print(f"promoted {len(added)} to {args.golden}: {', '.join(r['id'] for r in added) or '-'}")
        print(f"{len(waiting)} candidates still need a reference")


if __name__ == "__main__":
    main()
