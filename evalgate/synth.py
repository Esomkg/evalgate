"""Draft new golden-set candidates from corpus chunks with an LLM.

python -m evalgate.synth --n 80 --out evals/candidates.jsonl

Candidates are drafts: review each one (question realistic? reference correct
and fully supported by the chunk?) before copying it into evals/golden.jsonl.
"""

import argparse
import json
import random
import re
import time
from collections import defaultdict
from pathlib import Path

from evalgate.config import ROOT, get_settings
from evalgate.index import Chunk
from evalgate.providers.llm import LLM, build_llm

SYNTH_SYSTEM = """You write evaluation questions for an assistant that answers UK private renting questions.
Given one PASSAGE from GOV.UK, write ONE question a real tenant might ask that the passage fully answers.
Write it in plain, everyday language, as the tenant would phrase it, without quoting the passage.
Return ONLY a JSON object: {"question": "...", "reference": "a 1-2 sentence answer using only facts in the passage"}.
If the passage has no tenant-relevant fact (navigation text, contents lists), return {"skip": true}."""


def load_chunks(path: Path) -> list[Chunk]:
    return [Chunk(**json.loads(line)) for line in path.read_text().splitlines() if line.strip()]


def sample_chunks(chunks: list[Chunk], n: int, seed: int = 7) -> list[Chunk]:
    """Round-robin across source pages so small pages are covered, not just the longest guides."""
    rng = random.Random(seed)
    by_url: dict[str, list[Chunk]] = defaultdict(list)
    for c in chunks:
        if len(c.text) >= 200:
            by_url[c.url].append(c)
    for group in by_url.values():
        rng.shuffle(group)
    urls = sorted(by_url)
    picked: list[Chunk] = []
    while len(picked) < n and any(by_url.values()):
        for url in urls:
            if by_url[url] and len(picked) < n:
                picked.append(by_url[url].pop())
    return picked


def draft(llm: LLM, chunk: Chunk) -> dict | None:
    text = llm.generate(SYNTH_SYSTEM, f"PAGE: {chunk.title}\n\nPASSAGE:\n{chunk.text}").text
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    if data.get("skip") or not data.get("question") or not data.get("reference"):
        return None
    return {"question": data["question"].strip(), "reference": data["reference"].strip(), "source_urls": [chunk.url]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--n", type=int, default=80)
    parser.add_argument("--out", type=Path, default=ROOT / "evals" / "candidates.jsonl")
    args = parser.parse_args()

    s = get_settings()
    llm = build_llm(s, provider=s.judge_provider, model_id=s.judge_model_id)
    rows = []
    for i, chunk in enumerate(sample_chunks(load_chunks(s.corpus_path), args.n)):
        row = draft(llm, chunk)
        if row:
            rows.append({"id": f"cand{i:03d}", **row, "chunk_id": chunk.id})
        time.sleep(0.5)
    args.out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    print(f"wrote {len(rows)} candidates to {args.out}")


if __name__ == "__main__":
    main()
