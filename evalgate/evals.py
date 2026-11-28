"""Offline evaluation suite and CI quality gate.

python -m evalgate.evals --retrieval-only   # no LLM calls, runs anywhere
python -m evalgate.evals                    # full run: generation + LLM-as-judge
"""

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import yaml

from evalgate.config import ROOT, get_settings
from evalgate.index import VectorIndex
from evalgate.prompts import load_prompt
from evalgate.providers.embeddings import build_embedder
from evalgate.providers.llm import LLM, build_llm
from evalgate.rag import RAGPipeline

EVALS_DIR = ROOT / "evals"

JUDGE_SYSTEM = """You are a strict evaluator of a question-answering assistant.
Return ONLY a JSON object with these keys:
  "faithfulness": number 0-1, the share of claims in ANSWER that are supported by PASSAGES,
  "correctness": number 0-1, how well ANSWER agrees with REFERENCE (ignore extra supported detail),
  "refused": true if ANSWER declines or says it does not know, else false,
  "reason": one short sentence."""

JUDGE_USER = """QUESTION: {question}

REFERENCE: {reference}

PASSAGES:
{passages}

ANSWER: {answer}"""

REFUSAL_PATTERN = re.compile(
    r"\b(don't know|do not know|not able to|cannot answer|can't answer|no information)\b", re.I
)


@dataclass
class GoldItem:
    id: str
    question: str
    reference: str
    source_urls: list[str]
    expect_refusal: bool = False


def load_golden(path: Path) -> list[GoldItem]:
    return [GoldItem(**json.loads(line)) for line in path.read_text().splitlines() if line.strip()]


def retrieval_metrics(index: VectorIndex, items: list[GoldItem], k: int) -> dict:
    hits, rr, per_item = [], [], []
    for item in items:
        if item.expect_refusal:
            continue
        urls = [h.chunk.url for h in index.search(item.question, k)]
        rank = next((i + 1 for i, u in enumerate(urls) if u in item.source_urls), None)
        hits.append(rank is not None)
        rr.append(1.0 / rank if rank else 0.0)
        per_item.append({"id": item.id, "rank": rank, "retrieved": urls})
    return {"hit_rate_at_k": float(np.mean(hits)), "mrr": float(np.mean(rr)), "k": k, "items": per_item}


def _parse_judge(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError(f"judge returned no JSON: {text[:200]}")
    return json.loads(match.group(0))


def generation_metrics(pipeline: RAGPipeline, judge: LLM, items: list[GoldItem], pricing: dict) -> dict:
    rows = []
    for item in items:
        ans = pipeline.answer(item.question)
        verdict = _parse_judge(
            judge.generate(
                JUDGE_SYSTEM,
                JUDGE_USER.format(
                    question=item.question,
                    reference=item.reference or "(out of scope: the assistant should decline)",
                    passages="\n\n".join(ans.contexts),
                    answer=ans.answer,
                ),
            ).text
        )
        if "refused" in verdict:
            refused = bool(verdict["refused"])
        else:
            refused = bool(REFUSAL_PATTERN.search(ans.answer))
        cited_ns = {int(n) for n in re.findall(r"\[(\d+)\]", ans.answer)}
        price = pricing.get(ans.model_id)
        cost = (ans.input_tokens * price["input"] + ans.output_tokens * price["output"]) / 1e6 if price else None
        rows.append(
            {
                "id": item.id,
                "expect_refusal": item.expect_refusal,
                "refused": refused,
                "faithfulness": float(verdict.get("faithfulness", 0)),
                "correctness": float(verdict.get("correctness", 0)),
                "cited": bool(cited_ns) and cited_ns <= set(range(1, len(ans.sources) + 1)),
                "latency_ms": ans.latency_ms,
                "input_tokens": ans.input_tokens,
                "output_tokens": ans.output_tokens,
                "cost_usd": cost,
                "answer": ans.answer,
                "reason": verdict.get("reason", ""),
            }
        )
        time.sleep(0.2)

    answerable = [r for r in rows if not r["expect_refusal"]]
    out_of_scope = [r for r in rows if r["expect_refusal"]]
    costs = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
    return {
        "faithfulness": float(np.mean([r["faithfulness"] for r in answerable])),
        "correctness": float(np.mean([r["correctness"] for r in answerable])),
        "citation_rate": float(np.mean([r["cited"] for r in answerable])),
        "refusal_accuracy": float(np.mean([r["refused"] for r in out_of_scope])) if out_of_scope else 1.0,
        "p95_latency_ms": float(np.percentile([r["latency_ms"] for r in rows], 95)),
        "avg_cost_usd": float(np.mean(costs)) if costs else None,
        "items": rows,
    }


def check_thresholds(results: dict, thresholds: dict) -> list[str]:
    failures = []
    for section, limits in thresholds.items():
        if section not in results:
            continue
        for metric, limit in limits.items():
            value = results[section][metric]
            ok = value <= limit if metric.endswith("latency_ms") else value >= limit
            if not ok:
                failures.append(f"{section}.{metric} = {value:.3f} (threshold {limit})")
    return failures


def to_markdown(results: dict, failures: list[str]) -> str:
    lines = [f"## EvalGate report: {'FAILED' if failures else 'PASSED'}", ""]
    lines.append(
        f"Prompt `{results['config']['prompt']}` · model `{results['config']['model']}` · "
        f"embedder `{results['config']['embedder']}` · top_k {results['config']['top_k']}"
    )
    lines += ["", "| Metric | Value |", "|---|---|"]
    for section in ("retrieval", "generation"):
        for k, v in results.get(section, {}).items():
            if k in ("items", "k") or v is None:
                continue
            fmt = ".6f" if k.endswith("_usd") else ".4f"
            lines.append(f"| {section}.{k} | {v:{fmt}} |" if isinstance(v, float) else f"| {section}.{k} | {v} |")
    if failures:
        lines += ["", "### Threshold breaches", *[f"- {f}" for f in failures]]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--retrieval-only", action="store_true")
    parser.add_argument("--golden", type=Path, default=EVALS_DIR / "golden.jsonl")
    parser.add_argument("--out", type=Path, default=EVALS_DIR / "reports")
    parser.add_argument("--limit", type=int, default=None, help="evaluate only the first N items")
    args = parser.parse_args()

    s = get_settings()
    items = load_golden(args.golden)[: args.limit]
    index = VectorIndex.load_or_build(s.corpus_path, s.index_dir, build_embedder(s))
    results: dict = {
        "config": {
            "prompt": f"{s.prompt_name}/{s.prompt_version}",
            "model": "n/a" if args.retrieval_only else s.llm_model_id,
            "embedder": index.embedder.name,
            "top_k": s.top_k,
        },
        "retrieval": retrieval_metrics(index, items, s.top_k),
    }
    if not args.retrieval_only:
        prompt = load_prompt(s.prompts_dir, s.prompt_name, s.prompt_version)
        pipeline = RAGPipeline(index, build_llm(s), prompt, s.top_k)
        judge = build_llm(s, provider=s.judge_provider, model_id=s.judge_model_id)
        pricing = yaml.safe_load((EVALS_DIR / "pricing.yaml").read_text()) or {}
        results["generation"] = generation_metrics(pipeline, judge, items, pricing)

    failures = check_thresholds(results, yaml.safe_load((EVALS_DIR / "thresholds.yaml").read_text()))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "latest.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
    report = to_markdown(results, failures)
    (args.out / "latest.md").write_text(report)
    print(report)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
