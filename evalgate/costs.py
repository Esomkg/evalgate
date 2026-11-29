from functools import lru_cache
from pathlib import Path

import yaml


def request_cost(price: dict | None, input_tokens: int, output_tokens: int, latency_ms: float) -> float | None:
    """Token-priced APIs bill per token; self-hosted models cost the instance-time a request occupies."""
    if not price:
        return None
    if "hourly_usd" in price:
        return latency_ms / 3_600_000 * price["hourly_usd"]
    return (input_tokens * price["input"] + output_tokens * price["output"]) / 1e6


@lru_cache
def load_pricing(path: Path) -> dict:
    return (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
