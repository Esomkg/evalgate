import hashlib
import json
from typing import Protocol

import numpy as np

from evalgate.config import Settings


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> np.ndarray: ...


def _normalise(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return vectors / np.clip(norms, 1e-12, None)


class LocalEmbedder:
    """Open-source embedding model run on CPU with ONNX Runtime (fastembed)."""

    def __init__(self, model_id: str):
        from fastembed import TextEmbedding

        self.name = f"local:{model_id}"
        self._model = TextEmbedding(model_name=model_id)

    def embed(self, texts: list[str]) -> np.ndarray:
        return _normalise(np.array(list(self._model.embed(texts)), dtype=np.float32))


class BedrockEmbedder:
    """Amazon Titan Text Embeddings V2 (or another Bedrock embedding model)."""

    def __init__(self, model_id: str, region: str, dimensions: int = 1024):
        import boto3

        self.name = f"bedrock:{model_id}:{dimensions}"
        self.model_id = model_id
        self.dimensions = dimensions
        self._client = boto3.client("bedrock-runtime", region_name=region)

    def embed(self, texts: list[str]) -> np.ndarray:
        vectors = []
        for text in texts:
            resp = self._client.invoke_model(
                modelId=self.model_id,
                body=json.dumps({"inputText": text, "dimensions": self.dimensions, "normalize": True}),
            )
            vectors.append(json.loads(resp["body"].read())["embedding"])
        return _normalise(np.array(vectors, dtype=np.float32))


class FakeEmbedder:
    """Bag-of-words hashing embedder for fast, offline tests."""

    name = "fake:hash-256"

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), 256), dtype=np.float32)
        for i, text in enumerate(texts):
            for token in text.lower().split():
                out[i, int(hashlib.md5(token.encode()).hexdigest(), 16) % 256] += 1.0
        return _normalise(out)


def build_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "local":
        return LocalEmbedder(settings.embedding_model_id)
    if settings.embedding_provider == "bedrock":
        return BedrockEmbedder(settings.embedding_model_id, settings.aws_region)
    if settings.embedding_provider == "fake":
        return FakeEmbedder()
    raise ValueError(f"unknown embedding provider: {settings.embedding_provider}")
