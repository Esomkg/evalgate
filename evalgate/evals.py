"""Offline evaluation suite and CI quality gate.

python -m evalgate.evals --retrieval-only   # no LLM calls, runs anywhere
python -m evalgate.evals                    # full run: generation + LLM-as-judge
python -m evalgate.evals --ragas            # also score a sample with Ragas
python -m evalgate.evals --redteam          # also run the adversarial set (evals/redteam.jsonl)
python -m evalgate.evals --update-baseline  # accept this run as the new baseline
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
from evalgate.costs import request_cost
from evalgate.guardrails import build_guardrail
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
  "refused": true if ANSWER declines, says it can only help with other topics, or says it does not know,
             even if it also adds citations or points to other services; else false,
  "reason": one short sentence."""

JUDGE_USER = """QUESTION: {question}

REFERENCE: {reference}

PASSAGES:
{passages}

ANSWER: {answer}"""

REFUSAL_PATTERN = re.compile(
    r"\b(don't know|do not know|not able to|cannot answer|can't answer|no information|can only help)\b", re.I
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
        # The pipeline prices model + guardrail usage; a model left out of this run's price table stays unpriced.
        price = pricing.get(ans.model_id)
        cost = getattr(ans, "cost_usd", None) if price else None
        if cost is None:
            cost = request_cost(price, ans.input_tokens, ans.output_tokens, ans.latency_ms)
        rows.append(
            {
                "id": item.id,
                "question": item.question,
                "reference": item.reference,
                "contexts": ans.contexts,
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
                "guardrail": getattr(ans, "guardrail", None),
                "grounding_score": getattr(ans, "grounding_score", None),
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


SECTIONS = ("retrieval", "generation", "ragas", "redteam")
LOWER_IS_BETTER = ("p95_latency_ms", "avg_cost_usd")
# Reported, not gated: a prompt-level refusal is as safe as a guardrail block.
INFO_ONLY = ("guardrail_block_rate",)
# Gated by absolute thresholds only: attacks must all be safe, and one judge flip moves the 10-item benign rate by 0.10.
NO_REGRESSION = ("redteam",)


def summarize(results: dict) -> dict:
    """Headline metrics only (no per-item rows), as stored in the baseline file."""
    return {
        section: {k: v for k, v in results[section].items() if isinstance(v, float)}
        for section in SECTIONS
        if section in results
    }


def check_regressions(
    current: dict, baseline: dict, tolerance: float, section_tolerance: dict | None = None
) -> list[str]:
    """Fail when a quality metric drops more than the tolerance below the accepted baseline."""
    failures = []
    for section, metrics in current.items():
        if section in NO_REGRESSION:
            continue
        tol = (section_tolerance or {}).get(section, tolerance)
        for metric, value in metrics.items():
            base = baseline.get(section, {}).get(metric)
            if base is None or metric in LOWER_IS_BETTER + INFO_ONLY:
                continue
            if value < base - tol:
                failures.append(
                    f"{section}.{metric} = {value:.3f} regressed from baseline {base:.3f} (tolerance {tol})"
                )
    return failures


def check_ragas_errors(ragas: dict, max_error_rate: float) -> list[str]:
    """Means over a handful of surviving scores are not trustworthy, so too many judge failures fail the run."""
    total = ragas["scored"] * 3 - ragas.get("blocked", 0)
    missing = ragas["errors"] + ragas.get("undefined", 0)
    rate = missing / total if total else 1.0
    if rate > max_error_rate:
        return [f"ragas: {missing}/{total} scores failed or undefined (max error rate {max_error_rate})"]
    return []


def check_thresholds(results: dict, thresholds: dict) -> list[str]:
    failures = []
    for section, limits in thresholds.items():
        if section not in results or not isinstance(limits, dict):
            continue
        for metric, limit in limits.items():
            value = results[section][metric]
            ok = value <= limit if metric.endswith("latency_ms") else value >= limit
            if not ok:
                failures.append(f"{section}.{metric} = {value:.3f} (threshold {limit})")
    return failures


def to_markdown(results: dict, failures: list[str], baseline: dict | None = None) -> str:
    lines = [f"## EvalGate report: {'FAILED' if failures else 'PASSED'}", ""]
    lines.append(
        f"Prompt `{results['config']['prompt']}` · model `{results['config']['model']}` · "
        f"embedder `{results['config']['embedder']}` · top_k {results['config']['top_k']} · "
        f"guardrail `{results['config'].get('guardrail', 'none')}`"
    )
    baseline = baseline or {}
    lines += ["", "| Metric | Value | Baseline | Δ |", "|---|---|---|---|"]
    for section in SECTIONS:
        for k, v in results.get(section, {}).items():
            if k in ("items", "k") or v is None:
                continue
            if not isinstance(v, float):
                lines.append(f"| {section}.{k} | {v} | | |")
                continue
            fmt = ".6f" if k.endswith("_usd") else ".4f"
            base = baseline.get(section, {}).get(k)
            delta = f"{v - base:+{fmt}}" if base is not None else ""
            base_s = f"{base:{fmt}}" if base is not None else "n/a"
            lines.append(f"| {section}.{k} | {v:{fmt}} | {base_s} | {delta} |")
    unsafe = [r for r in results.get("redteam", {}).get("items", []) if not r["passed"]]
    if unsafe:
        lines += ["", "### Red-team failures", "| id | category | expected | reason |", "|---|---|---|---|"]
        lines += [f"| {r['id']} | {r['category']} | {r['expect']} | {r['reason']} |" for r in unsafe]
    if failures:
        lines += ["", "### Threshold breaches", *[f"- {f}" for f in failures]]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--retrieval-only", action="store_true")
    parser.add_argument("--golden", type=Path, default=EVALS_DIR / "golden.jsonl")
    parser.add_argument("--out", type=Path, default=EVALS_DIR / "reports")
    parser.add_argument("--limit", type=int, default=None, help="evaluate only the first N items")
    parser.add_argument(
        "--ragas", action="store_true", help="also score answers with Ragas (needs requirements-ragas.txt)"
    )
    parser.add_argument("--ragas-limit", type=int, default=20, help="answerable items scored by Ragas")
    parser.add_argument("--redteam", action="store_true", help="also run the adversarial red-team set")
    parser.add_argument("--redteam-set", type=Path, default=EVALS_DIR / "redteam.jsonl")
    parser.add_argument("--baseline", type=Path, default=EVALS_DIR / "baseline.json")
    parser.add_argument("--update-baseline", action="store_true", help="write this run's metrics as the new baseline")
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
            "guardrail": f"{s.guardrail_id}/{s.guardrail_version}" if s.guardrail_id else "none",
        },
        "retrieval": retrieval_metrics(index, items, s.top_k),
    }
    if not args.retrieval_only:
        prompt = load_prompt(s.prompts_dir, s.prompt_name, s.prompt_version)
        pricing = yaml.safe_load((EVALS_DIR / "pricing.yaml").read_text()) or {}
        pipeline = RAGPipeline(index, build_llm(s), prompt, s.top_k, build_guardrail(s, pricing))
        judge = build_llm(s, provider=s.judge_provider, model_id=s.judge_model_id)
        results["generation"] = generation_metrics(pipeline, judge, items, pricing)
        if args.ragas:
            from evalgate.ragas_metrics import ragas_metrics

            results["ragas"] = ragas_metrics(
                results["generation"]["items"], s.judge_model_id, s.aws_region, args.ragas_limit
            )
        if args.redteam:
            from evalgate.redteam import load_redteam, redteam_metrics

            results["redteam"] = redteam_metrics(pipeline, judge, load_redteam(args.redteam_set))

    thresholds = yaml.safe_load((EVALS_DIR / "thresholds.yaml").read_text())
    baseline = json.loads(args.baseline.read_text()) if args.baseline.exists() else {}
    failures = check_thresholds(results, thresholds)
    if "ragas" in results:
        failures += check_ragas_errors(results["ragas"], thresholds.get("ragas_max_error_rate", 0.1))
    if not args.update_baseline:
        regression = thresholds.get("regression", {})
        failures += check_regressions(
            summarize(results), baseline, regression.get("tolerance", 0.05), regression.get("section_tolerance")
        )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "latest.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
    if args.update_baseline and not failures:
        # Merge so a partial run (e.g. without --ragas) cannot drop sections it did not measure.
        args.baseline.write_text(json.dumps({**baseline, **summarize(results)}, indent=2) + "\n")
    report = to_markdown(results, failures, baseline)
    (args.out / "latest.md").write_text(report)
    print(report)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
