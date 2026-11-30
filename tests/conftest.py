import json

import pytest

from evalgate.config import get_settings

CORPUS = [
    {
        "id": "c0",
        "title": "Deposits",
        "url": "https://www.gov.uk/deposits",
        "text": "Your landlord must protect your deposit in a government-approved scheme within 30 days.",
    },
    {
        "id": "c1",
        "title": "Rent increases",
        "url": "https://www.gov.uk/rent-increases",
        "text": "Your landlord can only increase your rent once a year with 2 months notice.",
    },
    {
        "id": "c2",
        "title": "Pets",
        "url": "https://www.gov.uk/pets",
        "text": "Your landlord has 28 days to respond to a request to keep a pet.",
    },
]


@pytest.fixture
def fake_env(tmp_path, monkeypatch):
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text("\n".join(json.dumps(c) for c in CORPUS))
    monkeypatch.setenv("EVALGATE_LLM_PROVIDER", "fake")
    monkeypatch.setenv("EVALGATE_EMBEDDING_PROVIDER", "fake")
    monkeypatch.setenv("EVALGATE_CORPUS_PATH", str(corpus))
    monkeypatch.setenv("EVALGATE_INDEX_DIR", str(tmp_path / "index"))
    monkeypatch.setenv("EVALGATE_TOP_K", "2")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "")  # ignore any local .env keys
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "")
    monkeypatch.setenv("EVALGATE_GUARDRAIL_ID", "")
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()
