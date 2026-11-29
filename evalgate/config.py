from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EVALGATE_", env_file=".env", extra="ignore", str_strip_whitespace=True
    )

    aws_region: str = "eu-north-1"

    llm_provider: str = "bedrock"  # bedrock | ollama | fake
    llm_model_id: str = "eu.amazon.nova-micro-v1:0"
    llm_max_tokens: int = 512
    llm_temperature: float = 0.0
    ollama_url: str = "http://localhost:11434"
    routes: str = ""  # JSON A/B routes, see evalgate/router.py; empty = llm_provider/llm_model_id only

    embedding_provider: str = "local"  # local | bedrock | fake
    embedding_model_id: str = "BAAI/bge-small-en-v1.5"

    judge_provider: str = "bedrock"
    judge_model_id: str = "eu.amazon.nova-lite-v1:0"

    prompt_name: str = "answer"
    prompt_version: str = "v2"
    top_k: int = 4

    corpus_path: Path = ROOT / "data" / "corpus.jsonl"
    index_dir: Path = ROOT / "data" / "index"
    prompts_dir: Path = ROOT / "prompts"
    pricing_path: Path = ROOT / "evals" / "pricing.yaml"


@lru_cache
def get_settings() -> Settings:
    return Settings()
