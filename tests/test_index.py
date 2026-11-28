import pytest

from evalgate.index import VectorIndex
from evalgate.providers.embeddings import FakeEmbedder


def test_search_ranks_relevant_chunk_first(fake_env):
    index = VectorIndex.build(fake_env.corpus_path, FakeEmbedder())
    hits = index.search("how often can my landlord increase rent", k=2)
    assert hits[0].chunk.id == "c1"
    assert hits[0].score >= hits[1].score


def test_save_load_roundtrip(fake_env):
    index = VectorIndex.build(fake_env.corpus_path, FakeEmbedder())
    index.save(fake_env.index_dir)
    loaded = VectorIndex.load(fake_env.index_dir, FakeEmbedder())
    assert [c.id for c in loaded.chunks] == [c.id for c in index.chunks]


def test_load_rejects_mismatched_embedder(fake_env):
    VectorIndex.build(fake_env.corpus_path, FakeEmbedder()).save(fake_env.index_dir)
    other = FakeEmbedder()
    other.name = "other"
    with pytest.raises(ValueError):
        VectorIndex.load(fake_env.index_dir, other)
