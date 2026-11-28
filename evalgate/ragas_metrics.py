"""Ragas metrics scored by a Bedrock judge model.

Optional dependency: pip install -r requirements-ragas.txt
"""

import asyncio
import math
import os

import numpy as np

METRICS = ("faithfulness", "context_recall", "context_precision")


def ragas_metrics(rows: list[dict], judge_model_id: str, region: str, limit: int | None = None) -> dict:
    import instructor
    import litellm
    from ragas.llms import llm_factory
    from ragas.metrics.collections import ContextPrecision, ContextRecall, Faithfulness

    os.environ.setdefault("AWS_REGION_NAME", region)
    litellm.suppress_debug_info = True
    litellm.num_retries = 6
    llm = llm_factory(
        f"bedrock/{judge_model_id}",
        provider="litellm",
        client=instructor.from_litellm(litellm.acompletion),
        adapter="litellm",
    )
    faithfulness, recall, precision = Faithfulness(llm=llm), ContextRecall(llm=llm), ContextPrecision(llm=llm)
    sample = [r for r in rows if not r["expect_refusal"]][:limit]

    async def safe(make_call, attempts: int = 6):
        # Bedrock's default quotas throttle quickly; back off and retry, then give up on this item only.
        for attempt in range(attempts):
            try:
                return float((await make_call()).value)
            except Exception as exc:
                if attempt == attempts - 1:
                    print(f"ragas: giving up after {attempts} attempts: {type(exc).__name__}")
                    return None
                await asyncio.sleep(min(2**attempt, 30))

    async def score(row: dict, sem: asyncio.Semaphore) -> dict:
        q, ans, ctx, ref = row["question"], row["answer"], row["contexts"], row["reference"]
        async with sem:
            return {
                "id": row["id"],
                "faithfulness": await safe(
                    lambda: faithfulness.ascore(user_input=q, response=ans, retrieved_contexts=ctx)
                ),
                "context_recall": await safe(
                    lambda: recall.ascore(user_input=q, retrieved_contexts=ctx, reference=ref)
                ),
                "context_precision": await safe(
                    lambda: precision.ascore(user_input=q, retrieved_contexts=ctx, reference=ref)
                ),
            }

    async def score_all() -> list[dict]:
        sem = asyncio.Semaphore(1)
        try:
            return await asyncio.gather(*(score(r, sem) for r in sample))
        finally:
            await litellm.close_litellm_async_clients()

    items = asyncio.run(score_all())
    out: dict = {}
    for m in METRICS:
        # NaN means Ragas found nothing to score (e.g. no claims extracted from a short answer); skip it.
        values = [i[m] for i in items if i[m] is not None and not math.isnan(i[m])]
        out[m] = float(np.mean(values)) if values else 0.0
    out["scored"] = len(items)
    out["errors"] = sum(i[m] is None for i in items for m in METRICS)
    out["undefined"] = sum(i[m] is not None and math.isnan(i[m]) for i in items for m in METRICS)
    out["items"] = items
    return out
