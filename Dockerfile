FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    FASTEMBED_CACHE_PATH=/opt/fastembed \
    EVALGATE_EMBEDDING_PROVIDER=local
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY evalgate ./evalgate
COPY prompts ./prompts
COPY evals/pricing.yaml ./evals/
COPY data/corpus.jsonl data/sources.yaml ./data/
# Bake the embedding model and vector index into the image so startup is fast and offline.
RUN python -m evalgate.index

RUN useradd --create-home app && chown -R app /app /opt/fastembed
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"
CMD ["uvicorn", "evalgate.api:app", "--host", "0.0.0.0", "--port", "8000"]
