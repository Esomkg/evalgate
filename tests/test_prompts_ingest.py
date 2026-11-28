from evalgate.config import ROOT
from evalgate.ingest import CHUNK_CHARS, _sections, _split
from evalgate.prompts import list_versions, load_prompt


def test_prompt_renders_context_and_question():
    prompt = load_prompt(ROOT / "prompts", "answer", "v1")
    text = prompt.render(context="[1] passage", question="Q?")
    assert "[1] passage" in text and "Q?" in text
    assert {"v1", "v2"} <= set(list_versions(ROOT / "prompts", "answer"))


def test_sections_split_on_headings():
    html = "<p>Intro.</p><h2>Rent</h2><p>Pay rent.</p><ul><li>Item one</li></ul>"
    sections = _sections(html, "Guide")
    assert sections == [("Guide", "Intro."), ("Guide - Rent", "Pay rent. Item one")]


def test_split_respects_chunk_size():
    text = "This is a sentence. " * 300
    chunks = _split(text)
    assert len(chunks) > 1
    assert all(len(c) <= CHUNK_CHARS for c in chunks)
