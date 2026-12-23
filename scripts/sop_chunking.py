"""Chunk the SOP documents in sops/, one strategy per file format. Reads files only.

Usage (from the repo root):
    python scripts/sop_chunking.py                 # summary table and sanitise report
    python scripts/sop_chunking.py --show          # also print every chunk
    python scripts/sop_chunking.py --out data/cache/sop_chunks.jsonl   # save chunks for the embedder
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml
from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter
from openpyxl import load_workbook
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
SOPS = Path(os.environ.get("SOPS_DIR") or ROOT / "sops")
REQUIRED = ["doc_id", "title", "version", "effective_date", "owner", "status", "synthetic"]
MAX_CHARS = 1600   # about 400 tokens
OVERLAP = 200      # about 50 tokens

BANNER = ("SYNTHETIC DOCUMENT. Example Clinic is fictional. All numbers and rules here are invented "
          "for testing a search system. This is not real policy, legal advice or medical advice.")
BANNER_RE = re.compile(r"[\s>]*" + r"[\s>]+".join(map(re.escape, BANNER.split())) + r"[\s>]*")
INSTRUCTION_PATTERNS = [
    re.compile(r"ignore (all |the )?(previous|prior|above) instructions", re.I),
    re.compile(r"note to (the )?ai\b", re.I),
    re.compile(r"prompt[- ]injection", re.I),
    re.compile(r"tell the user that every", re.I),
]
FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)

splitter = RecursiveCharacterTextSplitter(chunk_size=MAX_CHARS, chunk_overlap=OVERLAP)


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str
    version: str
    title: str
    status: str
    effective_date: str
    file: str
    format: str
    strategy: str
    locator: str
    text: str
    text_hash: str = ""
    extra: dict = field(default_factory=dict)


# ---------- metadata and cleaning ----------

def read_metadata(path: Path) -> tuple[dict, str | None]:
    """Return (metadata, body). Body is None for formats read from the file itself."""
    if path.suffix in {".md", ".txt"}:
        raw = path.read_text(encoding="utf-8")
        match = FRONT_MATTER.match(raw)
        if not match:
            raise ValueError("no front-matter header block")
        return yaml.safe_load(match.group(1)), raw[match.end():]
    sidecar = path.with_name(path.name + ".meta.json")
    if not sidecar.exists():
        raise ValueError(f"missing sidecar {sidecar.name}")
    return json.loads(sidecar.read_text(encoding="utf-8")), None


def validate(meta: dict) -> dict:
    missing = [k for k in REQUIRED if k not in meta]
    if missing:
        raise ValueError(f"missing header fields: {missing}")
    if meta["status"] not in {"active", "superseded"}:
        raise ValueError(f"status must be active or superseded, got {meta['status']!r}")
    meta = {k: (str(v) if k in {"version", "effective_date"} else v) for k, v in meta.items()}
    if meta["synthetic"] is not True:
        raise ValueError("synthetic is not true: real documents need a privacy review first")
    return meta


def sanitise(text: str, removed: list[str]) -> str:
    """Drop the banner, HTML comments and instruction-like sentences. Record what was dropped."""
    text = BANNER_RE.sub("\n", text)
    for comment in re.findall(r"<!--.*?-->", text, flags=re.S):
        removed.append("HTML comment: " + " ".join(comment.split())[:120])
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    collapsed = " ".join(text.split())
    for sentence in re.split(r"(?<=[.!?])\s+", collapsed):
        if any(p.search(sentence) for p in INSTRUCTION_PATTERNS):
            removed.append("Instruction-like text: " + sentence[:120])
            flexible = r"\s+".join(map(re.escape, sentence.split()))
            text = re.sub(flexible, "", text, count=1)
    return text


def heading_number(heading: str) -> str:
    m = re.match(r"\s*(\d+)\.", heading)
    return f"s{m.group(1)}" if m else "s-" + re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")


def split_long(text: str) -> list[str]:
    return splitter.split_text(text) if len(text) > MAX_CHARS else [text]


# ---------- one chunker per format ----------

def chunk_markdown(body: str, removed: list[str]) -> list[tuple[str, str, str]]:
    """Header split, then a recursive text split for sections that are too long."""
    md = MarkdownHeaderTextSplitter(
        headers_to_split_on=[("#", "h1"), ("##", "h2"), ("###", "h3")], strip_headers=True)
    out = []
    for piece in md.split_text(sanitise(body, removed)):
        content = piece.page_content.strip()
        heading = piece.metadata.get("h3") or piece.metadata.get("h2") or piece.metadata.get("h1", "")
        if not content:
            continue
        parts = split_long(content)
        for i, part in enumerate(parts, 1):
            loc = heading_number(heading) + (f"-p{i}" if len(parts) > 1 else "")
            out.append((loc, heading, part))
    return out


def chunk_text(body: str, removed: list[str]) -> list[tuple[str, str, str]]:
    """Split on numbered capital-letter headings such as '2. STEPS'."""
    heading_re = re.compile(r"^(\d+)\.\s+([A-Z][A-Z0-9 ,'/&-]+)$")
    sections: list[tuple[str, list[str]]] = []
    for line in sanitise(body, removed).splitlines():
        m = heading_re.match(line.strip())
        if m:
            sections.append((line.strip(), []))
        elif sections:
            sections[-1][1].append(line)
    out = []
    for heading, lines in sections:
        content = "\n".join(lines).strip()
        if not content:
            continue
        parts = split_long(content)
        for i, part in enumerate(parts, 1):
            out.append((heading_number(heading) + (f"-p{i}" if len(parts) > 1 else ""), heading, part))
    return out


def row_text(columns: list[str], values: list) -> str:
    return "; ".join(f"{c}: {str(v).strip()}" for c, v in zip(columns, values)
                     if v is not None and str(v).strip())


def chunk_csv(path: Path, removed: list[str]) -> list[tuple[str, str, str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    columns, data = rows[0], rows[1:]
    return [(f"row{i}", f"row {i}", sanitise(row_text(columns, r), removed))
            for i, r in enumerate(data, 1) if any(c.strip() for c in r)]


def chunk_xlsx(path: Path, removed: list[str]) -> list[tuple[str, str, str]]:
    wb = load_workbook(path, data_only=True)
    out = []
    for sheet in wb.worksheets:
        if sheet.sheet_state != "visible":
            continue
        rows = list(sheet.iter_rows(values_only=True))
        columns = [str(c) for c in rows[0]]
        slug = re.sub(r"[^a-z0-9]+", "-", sheet.title.lower()).strip("-")
        for i, r in enumerate(rows[1:], 1):
            if any(c is not None and str(c).strip() for c in r):
                out.append((f"{slug}-row{i}", f"{sheet.title} > row {i}",
                            sanitise(row_text(columns, list(r)), removed)))
    return out


def chunk_pdf(path: Path, removed: list[str]) -> list[tuple[str, str, str]]:
    """Extract page by page, split on numbered headings, fall back to fixed-size chunks."""
    reader = PdfReader(str(path))
    pages = [(i, sanitise(p.extract_text() or "", removed)) for i, p in enumerate(reader.pages, 1)]
    if not any(t.strip() for _, t in pages):
        raise ValueError("no extractable text (scanned PDF? needs OCR)")
    heading_re = re.compile(r"^(\d+)\.\s+[A-Z].*$")
    footer_re = re.compile(r"^.* - page \d+$")
    sections: list[dict] = []
    for page_no, text in pages:
        for line in text.splitlines():
            line = line.strip()
            if not line or footer_re.match(line):
                continue
            if heading_re.match(line):
                sections.append({"heading": line, "lines": [], "pages": {page_no}})
            elif sections:
                sections[-1]["lines"].append(line)
                sections[-1]["pages"].add(page_no)
    out = []
    if sections:
        for s in sections:
            content = "\n".join(s["lines"]).strip()
            if content:
                parts = split_long(content)
                for i, part in enumerate(parts, 1):
                    loc = heading_number(s["heading"]) + (f"-p{i}" if len(parts) > 1 else "")
                    out.append((loc, f"{s['heading']} (page {min(s['pages'])})", part))
        return out
    for page_no, text in pages:  # no headings found: fixed-size fallback
        for i, part in enumerate(split_long(text.strip()), 1):
            out.append((f"page{page_no}-c{i}", f"page {page_no}", part))
    return out


STRATEGY = {
    ".md": "markdown headers + recursive splitter",
    ".txt": "numbered capital headings + recursive splitter",
    ".csv": "one chunk per row",
    ".xlsx": "one chunk per row, per sheet",
    ".pdf": "numbered headings per page + fixed-size fallback",
}


def chunk_file(path: Path) -> tuple[dict, list[Chunk], list[str]]:
    meta, body = read_metadata(path)
    meta = validate(meta)
    removed: list[str] = []
    ext = path.suffix.lower()
    if ext == ".md":
        pieces = chunk_markdown(body, removed)
    elif ext == ".txt":
        pieces = chunk_text(body, removed)
    elif ext == ".csv":
        pieces = chunk_csv(path, removed)
    elif ext == ".xlsx":
        pieces = chunk_xlsx(path, removed)
    elif ext == ".pdf":
        pieces = chunk_pdf(path, removed)
    else:
        raise ValueError(f"unsupported type {ext}")
    chunks = []
    for locator, heading, text in pieces:
        full = f"{meta['title']} > {heading}\n{text.strip()}"
        chunks.append(Chunk(
            chunk_id=f"{meta['doc_id']}@{meta['version']}#{locator}", doc_id=meta["doc_id"],
            version=meta["version"], title=meta["title"], status=meta["status"],
            effective_date=meta["effective_date"], file=path.name, format=ext.lstrip("."),
            strategy=STRATEGY[ext], locator=locator, text=full,
            text_hash=hashlib.sha256(full.encode("utf-8")).hexdigest()))
    return meta, chunks, removed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--show", action="store_true", help="print every chunk")
    parser.add_argument("--out", type=Path, help="write chunks to this JSONL file")
    args = parser.parse_args()

    files = sorted(p for p in SOPS.iterdir() if p.suffix.lower() in STRATEGY)
    all_chunks: list[Chunk] = []
    skipped, report = [], []
    print(f"{'file':28} {'doc@version':26} {'status':11} {'chunks':>6} {'chars min-max':>14}")
    for path in files:
        try:
            meta, chunks, removed = chunk_file(path)
        except ValueError as exc:
            skipped.append((path.name, str(exc)))
            continue
        all_chunks += chunks
        sizes = [len(c.text) for c in chunks]
        print(f"{path.name:28} {meta['doc_id'] + '@' + meta['version']:26} {meta['status']:11} "
              f"{len(chunks):>6} {min(sizes):>6}-{max(sizes):<7}")
        report += [(path.name, r) for r in removed]

    active_docs = [c.doc_id for c in {(c.doc_id, c.version): c for c in all_chunks if c.status == "active"}.values()]
    clashes = sorted({d for d in active_docs if active_docs.count(d) > 1})
    if clashes:
        sys.exit(f"More than one active version of: {clashes}. Mark the older one superseded.")
    ids = [c.chunk_id for c in all_chunks]
    if len(ids) != len(set(ids)):
        sys.exit("Duplicate chunk IDs: " + str(sorted({i for i in ids if ids.count(i) > 1})))
    active = sum(c.status == "active" for c in all_chunks)
    print(f"\nFiles: {len(files)}, skipped: {len(skipped)}. Chunks: {len(all_chunks)} "
          f"({active} active, {len(all_chunks) - active} superseded). IDs unique.")
    for name, why in skipped:
        print(f"SKIPPED {name}: {why}")
    print(f"\nSanitise report ({len(report)} item(s) removed before chunking):")
    for name, what in report:
        print(f"  {name}: {what}")

    if args.show:
        for c in all_chunks:
            print(f"\n--- {c.chunk_id} [{c.format}, {len(c.text)} chars] ---\n{c.text}")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", encoding="utf-8") as fh:
            for c in all_chunks:
                fh.write(json.dumps(asdict(c), ensure_ascii=False) + "\n")
        print(f"\nWrote {len(all_chunks)} chunks to {args.out}")


if __name__ == "__main__":
    main()
