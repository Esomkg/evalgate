"""Fetch GOV.UK guidance via the Content API and split it into retrievable chunks."""

import argparse
import json
import re
from pathlib import Path

import httpx
import yaml
from bs4 import BeautifulSoup

from evalgate.config import ROOT, get_settings

CHUNK_CHARS = 1200
OVERLAP_CHARS = 200


def _sections(html: str, page_title: str) -> list[tuple[str, str]]:
    """Split an HTML body into (heading, text) sections on h2/h3 boundaries."""
    soup = BeautifulSoup(html, "html.parser")
    sections: list[tuple[str, str]] = []
    heading, buf = page_title, []
    for el in soup.find_all(["h2", "h3", "p", "li", "td", "th"]):
        if el.name in ("h2", "h3"):
            if buf:
                sections.append((heading, " ".join(buf)))
            heading, buf = f"{page_title} - {el.get_text(' ', strip=True)}", []
        elif el.find_parent("li") is None or el.name == "li":
            text = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
            if text:
                buf.append(text)
    if buf:
        sections.append((heading, " ".join(buf)))
    return sections


def _split(text: str) -> list[str]:
    if len(text) <= CHUNK_CHARS:
        return [text]
    chunks, start = [], 0
    while start < len(text):
        end = min(start + CHUNK_CHARS, len(text))
        if end < len(text):
            cut = text.rfind(". ", start + CHUNK_CHARS // 2, end)
            end = cut + 1 if cut != -1 else end
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - OVERLAP_CHARS, start + 1)
    return chunks


def fetch_page(client: httpx.Client, base_url: str, path: str) -> list[dict]:
    resp = client.get(f"{base_url}/api/content{path}")
    resp.raise_for_status()
    doc = resp.json()
    title, details = doc["title"], doc.get("details", {})
    parts = details.get("parts") or [{"title": "", "slug": "", "body": details.get("body", "")}]
    chunks = []
    for part in parts:
        url = f"{base_url}{path}" + (f"/{part['slug']}" if part.get("slug") else "")
        part_title = f"{title}: {part['title']}" if part.get("title") else title
        for heading, text in _sections(part.get("body", ""), part_title):
            for piece in _split(text):
                chunks.append({"title": heading, "url": url, "text": piece})
    return chunks


def ingest(sources: Path, out: Path) -> int:
    cfg = yaml.safe_load(sources.read_text())
    records: list[dict] = []
    with httpx.Client(timeout=30, follow_redirects=True) as client:
        for path in cfg["pages"]:
            records.extend(fetch_page(client, cfg["base_url"], path))
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as f:
        for i, rec in enumerate(records):
            f.write(json.dumps({"id": f"c{i:04d}", **rec}, ensure_ascii=False) + "\n")
    return len(records)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, default=ROOT / "data" / "sources.yaml")
    parser.add_argument("--out", type=Path, default=get_settings().corpus_path)
    args = parser.parse_args()
    n = ingest(args.sources, args.out)
    print(f"wrote {n} chunks to {args.out}")


if __name__ == "__main__":
    main()
