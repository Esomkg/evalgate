from functools import lru_cache
from pathlib import Path

from pydantic import Field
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

    # Bedrock guardrail (infra/terraform/guardrails.tf); empty id = no guardrail.
    guardrail_id: str = ""
    guardrail_version: str = "DRAFT"
    version: str = "dev"  # deployed image tag, so canary and stable requests can be told apart in logs

    # Feedback loop (infra/terraform/feedback.tf); empty table = keep interactions in memory (local dev).
    feedback_table: str = ""
    feedback_ttl_days: int = 90
    feedback_bucket: str = ""  # where the online-eval job writes golden-set candidates

    prompt_name: str = "answer"
    prompt_version: str = "v2"
    top_k: int = 4

    corpus_path: Path = ROOT / "data" / "corpus.jsonl"
    index_dir: Path = ROOT / "data" / "index"
    prompts_dir: Path = ROOT / "prompts"
    pricing_path: Path = ROOT / "evals" / "pricing.yaml"

    # Langfuse's own variable names (no EVALGATE_ prefix), read from the environment or .env.
    langfuse_public_key: str = Field("", validation_alias="LANGFUSE_PUBLIC_KEY")
    langfuse_secret_key: str = Field("", validation_alias="LANGFUSE_SECRET_KEY")
    langfuse_host: str = Field("https://cloud.langfuse.com", validation_alias="LANGFUSE_HOST")


@lru_cache
def get_settings() -> Settings:
    return Settings()
