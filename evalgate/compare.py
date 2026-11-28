"""Compare candidate answer models on the golden set: same retriever, prompt, judge and gate.

    python -m evalgate.compare bedrock:eu.amazon.nova-micro-v1:0 ollama:qwen2.5:3b --limit 40

A candidate is `provider:model_id`. `--limit N` keeps the first N answerable questions plus every
refusal case, so safety is always measured. Writes evals/reports/compare.{md,json} after every
candidate; `--resume` keeps candidates already in compare.json instead of re-running them.
"""

import argparse
import json
from pathlib import Path

import yaml

from evalgate.config import get_settings
from evalgate.evals import EVALS_DIR, GoldItem, check_thresholds, generation_metrics, load_golden
from evalgate.index import VectorIndex
from evalgate.prompts import load_prompt
from evalgate.providers.embeddings import build_embedder
from evalgate.providers.llm import build_llm
from evalgate.rag import RAGPipeline

SUMMARY_KEYS = ("faithfulness", "correctness", "citation_rate", "refusal_accuracy", "p95_latency_ms", "avg_cost_usd")


def parse_candidate(spec: str) -> tuple[str, str]:
    provider, _, model_id = spec.partition(":")
    if provider not in ("bedrock", "ollama", "fake") or (provider != "fake" and not model_id):
        raise argparse.ArgumentTypeError(f"expected provider:model_id, got {spec!r}")
    return provider, model_id


def sample(items: list[GoldItem], limit: int | None) -> list[GoldItem]:
    if limit is None:
        return items
    answerable = [i for i in items if not i.expect_refusal]
    return answerable[:limit] + [i for i in items if i.expect_refusal]


def summarize_candidate(name: str, gen: dict, gate: dict) -> dict:
    failures = check_thresholds({"generation": gen}, {"generation": gate})
    return {
        "candidate": name,
        **{k: gen[k] for k in SUMMARY_KEYS},
        "passes_gate": not failures,
        "failures": failures,
    }


def to_markdown(rows: list[dict], n_items: int, judge: str) -> str:
    lines = [
        f"## EvalGate model comparison ({n_items} questions, judge `{judge}`)",
        "",
        "| Candidate | Faithfulness | Correctness | Citation | Refusal | p95 latency | $ / 1k requests | Gate |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        cost = f"{r['avg_cost_usd'] * 1000:.4f}" if r["avg_cost_usd"] is not None else "n/a"
        lines.append(
            f"| `{r['candidate']}` | {r['faithfulness']:.3f} | {r['correctness']:.3f} | {r['citation_rate']:.3f} | "
            f"{r['refusal_accuracy']:.3f} | {r['p95_latency_ms']:.0f} ms | {cost} | "
            f"{'pass' if r['passes_gate'] else 'FAIL'} |"
        )
    failing = [r for r in rows if r["failures"]]
    if failing:
        lines += ["", "### Gate failures"]
        lines += [f"- `{r['candidate']}`: {'; '.join(r['failures'])}" for r in failing]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("candidates", nargs="+", type=parse_candidate, metavar="provider:model_id")
    parser.add_argument("--golden", type=Path, default=EVALS_DIR / "golden.jsonl")
    parser.add_argument("--limit", type=int, default=None, help="first N answerable questions + all refusal cases")
    parser.add_argument("--out", type=Path, default=EVALS_DIR / "reports")
    parser.add_argument("--resume", action="store_true", help="reuse candidates already in compare.json")
    parser.add_argument(
        "--no-hourly-pricing",
        action="store_true",
        help="report self-hosted cost as n/a (the hourly rate in pricing.yaml is for a different machine)",
    )
    args = parser.parse_args()

    s = get_settings()
    items = sample(load_golden(args.golden), args.limit)
    index = VectorIndex.load_or_build(s.corpus_path, s.index_dir, build_embedder(s))
    prompt = load_prompt(s.prompts_dir, s.prompt_name, s.prompt_version)
    judge = build_llm(s, provider=s.judge_provider, model_id=s.judge_model_id)
    pricing = yaml.safe_load((EVALS_DIR / "pricing.yaml").read_text()) or {}
    if args.no_hourly_pricing:
        pricing = {k: v for k, v in pricing.items() if "hourly_usd" not in v}
    gate = yaml.safe_load((EVALS_DIR / "thresholds.yaml").read_text())["generation"]

    args.out.mkdir(parents=True, exist_ok=True)
    out_json = args.out / "compare.json"
    previous = json.loads(out_json.read_text()) if args.resume and out_json.exists() else {}
    conditions = {
        "prompt": f"{prompt.name}/{prompt.version}",
        "judge": s.judge_model_id,
        "question_ids": [i.id for i in items],
    }
    # Only reuse scores measured under identical conditions, or the table would mix benchmarks.
    same = all(previous.get(k) == v for k, v in conditions.items())
    if previous and not same:
        print("--resume: previous run used a different prompt, judge or question set; re-running all", flush=True)
    done = {r["candidate"]: r for r in previous.get("summary", [])} if same else {}
    rows, details = [], {}
    for provider, model_id in args.candidates:
        name = f"{provider}:{model_id}"
        if name in done:
            rows.append(done[name])
            details[name] = previous["items"][name]
        else:
            pipeline = RAGPipeline(index, build_llm(s, provider, model_id), prompt, s.top_k)
            gen = generation_metrics(pipeline, judge, items, pricing)
            rows.append(summarize_candidate(name, gen, gate))
            details[name] = gen["items"]
        # Write after every candidate so a crash late in a long run keeps the finished ones.
        report = to_markdown(rows, len(items), s.judge_model_id)
        (args.out / "compare.md").write_text(report)
        payload = {**conditions, "summary": rows, "items": details}
        out_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
        print(f"{name}: done", flush=True)
    print(report)


if __name__ == "__main__":
    main()
