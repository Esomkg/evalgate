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


def test_load_or_build_rebuilds_when_corpus_changes(fake_env):
    VectorIndex.load_or_build(fake_env.corpus_path, fake_env.index_dir, FakeEmbedder())
    lines = fake_env.corpus_path.read_text().splitlines()
    fake_env.corpus_path.write_text("\n".join(lines[:-1]) + "\n")
    index = VectorIndex.load_or_build(fake_env.corpus_path, fake_env.index_dir, FakeEmbedder())
    assert len(index.chunks) == len(lines) - 1
