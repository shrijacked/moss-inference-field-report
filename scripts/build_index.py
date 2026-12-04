"""Chunk the Moss inference docs and build the fieldreport index, plus three canaries."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from moss import DocumentInfo, MossClient

from mossfr.config import ROOT, load_config
from mossfr.redact import make_redactor

SNAPSHOT = ROOT / ".research" / "llms-full.txt"
OUT = ROOT / "results" / "index_build.json"

CANARIES = [
    ("canary-zephyr-window", "The Zephyr-9 gateway maintenance window is every Thursday at 03:40 UTC."),
    ("canary-orchid-limit", "The Orchid plan allows 17 concurrent sessions per workspace."),
    ("canary-quill-port", "The Quill relay listens on port 48213."),
]


def pages(text: str) -> list[tuple[str, str, str]]:
    """Return (title, url, body) for the inference docs we keep."""
    lines = text.splitlines()
    found: list[tuple[str, str, str]] = []
    i = 0
    while i < len(lines) - 1:
        if lines[i].startswith("# ") and lines[i + 1].startswith("Source: "):
            title = lines[i][2:].strip()
            url = lines[i + 1][len("Source: ") :].strip()
            i += 2
            body: list[str] = []
            while i < len(lines):
                if i + 1 < len(lines) and lines[i].startswith("# ") and lines[i + 1].startswith("Source: "):
                    break
                body.append(lines[i])
                i += 1
            if keep(url):
                found.append((title, url, "\n".join(body).strip()))
            continue
        i += 1
    return found


def keep(url: str) -> bool:
    inference = "/docs/inference/" in url or url.rstrip("/").endswith("/docs/inference/sdks")
    reference = "/docs/api-reference/v1/inference/" in url
    if not inference and not reference:
        return False
    if "/sdks/" in url and "/docs/inference/sdks/python" not in url:
        return False
    return True


def pieces_of(section: str, limit: int = 1500) -> list[str]:
    if len(section) <= limit:
        return [section]
    blocks = section.split("\n\n")
    out: list[str] = []
    buf = ""
    for block in blocks:
        if len(block) > limit:
            if buf:
                out.append(buf)
                buf = ""
            for start in range(0, len(block), limit):
                out.append(block[start : start + limit])
            continue
        candidate = block if not buf else buf + "\n\n" + block
        if len(candidate) <= limit:
            buf = candidate
        else:
            if buf:
                out.append(buf)
            buf = block
    if buf:
        out.append(buf)
    return out


def chunks_for(title: str, url: str, body: str, start: int) -> tuple[list[tuple[str, str]], int]:
    """Return (id, text) chunks and the next running number.

    The number is global. Two pages can share the same last two path parts
    (`inference/models` appears twice), and a per-page counter would collide.
    """
    lines = body.splitlines()
    sections: list[tuple[str, list[str]]] = [("Overview", [])]
    for line in lines:
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        else:
            sections[-1][1].append(line)
    path = [p for p in url.split("/") if p][-2:]
    stem = "-".join(path)
    docs: list[tuple[str, str]] = []
    n = start
    for heading, raw_lines in sections:
        text_body = "\n".join(raw_lines).strip()
        full = f"{title} - {heading}\n{text_body}".strip()
        for piece in pieces_of(full):
            if len(piece) < 80:
                continue
            n += 1
            docs.append((f"{stem}--{n}", piece))
    return docs, n


def collect() -> list[DocumentInfo]:
    found = pages(SNAPSHOT.read_text(encoding="utf-8"))
    docs: list[DocumentInfo] = []
    n = 0
    for title, url, body in found:
        chunk_docs, n = chunks_for(title, url, body, n)
        for doc_id, text in chunk_docs:
            docs.append(DocumentInfo(id=doc_id, text=text, metadata={"url": url, "title": title}))
    ids = [d.id for d in docs]
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate document ids")
    for doc_id, text in CANARIES:
        docs.append(DocumentInfo(id=doc_id, text=text, metadata={"url": "canary", "title": "canary"}))
    return docs


def write_facts(facts: dict) -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"facts": facts}, indent=1) + "\n", encoding="utf-8")


async def build(docs: list[DocumentInfo], cfg) -> None:
    redact = make_redactor(cfg.project_id, cfg.project_key)
    client = MossClient(cfg.project_id, cfg.project_key)
    existing = await client.list_indexes()
    names = [item.name for item in existing]
    print("existing indexes:", ", ".join(names) if names else "(none)")
    if any(item.name == cfg.index for item in existing):
        raise SystemExit(f"index {cfg.index} already exists; not overwriting")
    started = time.perf_counter()
    try:
        result = await client.create_index(cfg.index, docs, model_id="moss-minilm")
    except Exception as exc:
        raise SystemExit(redact(f"{type(exc).__name__}: {exc}")) from None
    seconds = round(time.perf_counter() - started, 2)
    doc_count = getattr(result, "doc_count", None)
    print("doc_count", doc_count, "build_seconds", seconds)
    if doc_count != len(docs):
        raise SystemExit(f"doc_count {doc_count} != {len(docs)}")
    pages_n = len({d.metadata["url"] for d in docs if d.metadata.get("url") != "canary"})
    chunks = len(docs) - len(CANARIES)
    chars = sum(len(d.text) for d in docs)
    write_facts({
        "pages": pages_n,
        "chunks": chunks,
        "canaries": len(CANARIES),
        "total_chars": chars,
        "build_seconds": seconds,
    })


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    cfg = load_config()
    docs = collect()
    page_urls = []
    seen = set()
    for doc in docs:
        url = doc.metadata.get("url")
        if url and url != "canary" and url not in seen:
            seen.add(url)
            page_urls.append(url)
    chunks = len(docs) - len(CANARIES)
    print(f"pages {len(page_urls)}")
    for url in page_urls:
        print(url)
    print(f"chunks {chunks} canaries {len(CANARIES)} total_chars {sum(len(d.text) for d in docs)}")
    facts = {
        "pages": len(page_urls),
        "chunks": chunks,
        "canaries": len(CANARIES),
        "total_chars": sum(len(d.text) for d in docs),
    }
    if args.dry_run:
        write_facts(facts)
        return
    if not 150 <= chunks <= 230:
        raise SystemExit(f"chunk count {chunks} is outside 150-230; fix the chunker before building")
    asyncio.run(build(docs, cfg))


if __name__ == "__main__":
    main()
