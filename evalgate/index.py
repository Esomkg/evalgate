"""In-memory vector index persisted to disk. Swapped for pgvector in a later milestone."""

import argparse
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from evalgate.config import get_settings
from evalgate.providers.embeddings import Embedder, build_embedder


@dataclass
class Chunk:
    id: str
    title: str
    url: str
    text: str


@dataclass
class Hit:
    chunk: Chunk
    score: float


def corpus_digest(corpus_path: Path) -> str:
    return hashlib.sha256(corpus_path.read_bytes()).hexdigest()


class VectorIndex:
    def __init__(self, chunks: list[Chunk], vectors: np.ndarray, embedder: Embedder, corpus_sha256: str | None = None):
        self.chunks = chunks
        self.vectors = vectors
        self.embedder = embedder
        self.corpus_sha256 = corpus_sha256

    @classmethod
    def build(cls, corpus_path: Path, embedder: Embedder, batch_size: int = 64) -> "VectorIndex":
        chunks = [Chunk(**json.loads(line)) for line in corpus_path.read_text().splitlines() if line]
        texts = [f"{c.title}\n{c.text}" for c in chunks]
        vectors = np.vstack([embedder.embed(texts[i : i + batch_size]) for i in range(0, len(texts), batch_size)])
        return cls(chunks, vectors, embedder, corpus_digest(corpus_path))

    def save(self, index_dir: Path) -> None:
        index_dir.mkdir(parents=True, exist_ok=True)
        np.save(index_dir / "vectors.npy", self.vectors)
        meta = {
            "embedder": self.embedder.name,
            "corpus_sha256": self.corpus_sha256,
            "chunks": [c.__dict__ for c in self.chunks],
        }
        (index_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False))

    @classmethod
    def load(cls, index_dir: Path, embedder: Embedder) -> "VectorIndex":
        meta = json.loads((index_dir / "meta.json").read_text())
        if meta["embedder"] != embedder.name:
            raise ValueError(f"index built with {meta['embedder']}, but embedder is {embedder.name}; rebuild it")
        chunks = [Chunk(**c) for c in meta["chunks"]]
        return cls(chunks, np.load(index_dir / "vectors.npy"), embedder, meta.get("corpus_sha256"))

    @classmethod
    def load_or_build(cls, corpus_path: Path, index_dir: Path, embedder: Embedder) -> "VectorIndex":
        try:
            index = cls.load(index_dir, embedder)
            if index.corpus_sha256 == corpus_digest(corpus_path):
                return index
        except (FileNotFoundError, ValueError):
            pass
        index = cls.build(corpus_path, embedder)
        index.save(index_dir)
        return index

    def search(self, query: str, k: int) -> list[Hit]:
        q = self.embedder.embed([query])[0]
        scores = self.vectors @ q
        top = np.argsort(-scores)[:k]
        return [Hit(self.chunks[i], float(scores[i])) for i in top]


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the vector index from the corpus.")
    parser.parse_args()
    s = get_settings()
    index = VectorIndex.build(s.corpus_path, build_embedder(s))
    index.save(s.index_dir)
    print(f"indexed {len(index.chunks)} chunks with {index.embedder.name} -> {s.index_dir}")


if __name__ == "__main__":
    main()
