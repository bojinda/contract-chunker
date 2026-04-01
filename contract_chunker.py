#!/usr/bin/env python3
"""Contract PDF preprocessor for RAG.

What it does
------------
1. Extracts text from a PDF using Unstructured if available, otherwise pypdf.
2. Writes a reviewable full-markdown extraction.
3. Splits the extraction into one Markdown file per ARTICLE.
4. Optionally writes smaller paragraph/subparagraph files.
5. Writes CSV/JSONL indexes you can inspect or ingest elsewhere.

This is meant as a deterministic preprocessor before uploading files to AnythingLLM.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterable, List, Optional


ARTICLE_HEADING_RE = re.compile(r"^ARTICLE\s+(\d+[A-Z]?)\s*$", re.MULTILINE)
PARAGRAPH_RE = re.compile(r"^(\d+(?:\.\d+)+)\b", re.MULTILINE)
SUBPARA_RE = re.compile(r"^\(([a-z])\)\b", re.MULTILINE)
PAGE_MARKER_RE = re.compile(r"^<!--\s*Page\s+(\d+)\s*-->$", re.MULTILINE)
ROMAN_NUMERAL_RE = re.compile(r"^(?=[ivxlcdmIVXLCDM]+$)[ivxlcdmIVXLCDM]+$")
PURE_NUMBER_RE = re.compile(r"^\d+$")
PARAGRAPH_START_RE = re.compile(r'^\d+[A-Z]?\.\d+\b', re.MULTILINE)
ARTICLE_START_RE = re.compile(r'^ARTICLE\s+\d+[A-Z]?\b', re.MULTILINE)
SECTION_START_RE = re.compile(r'^SECTION\s+[IVXLC]+\b', re.MULTILINE)

HARD_STOP_RE = re.compile(
    r'^(?:TABLE OF CONTENTS|ALPHABETIC INDEX|DURATION OF AGREEMENT|OVERTIME RATE(?: TABLES)?|ADDENDA)\b',
    re.MULTILINE
)

@dataclass
class ChunkRecord:
    file_name: str
    article: str
    title: str
    chunk_type: str
    paragraph: str = ""
    source_pdf: str = ""
    page_start: int = 0
    page_end: int = 0
    text: str = ""

def next_boundary_pos(text: str, start_pos: int, patterns: list[re.Pattern]) -> int:
    candidates: List[int] = []
    for rx in patterns:
        m = rx.search(text, start_pos)
        if m:
            candidates.append(m.start())
    return min(candidates) if candidates else len(text)

def slugify(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    text = re.sub(r"-+", "-", text).strip("-")
    return text or "untitled"


def clean_line(line: str) -> str:
    line = line.replace("\u00ad", "")  # soft hyphen
    line = line.replace("\uf0b7", "-")
    line = re.sub(r"\s+", " ", line).strip()
    return line


def is_noise_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if PURE_NUMBER_RE.fullmatch(stripped):
        return True
    if ROMAN_NUMERAL_RE.fullmatch(stripped):
        return True
    # common table-of-contents/page footer noise patterns
    if re.fullmatch(r"[xivlcdm]+", stripped.lower()):
        return True
    return False


def normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [clean_line(line) for line in text.splitlines()]

    cleaned: List[str] = []
    prev_blank = False
    for line in lines:
        if is_noise_line(line):
            continue
        if not line:
            if not prev_blank:
                cleaned.append("")
            prev_blank = True
            continue
        cleaned.append(line)
        prev_blank = False

    out = "\n".join(cleaned)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip() + "\n"


def extract_with_unstructured(pdf_path: Path) -> str:
    from unstructured.partition.pdf import partition_pdf  # type: ignore

    elements = partition_pdf(
        filename=str(pdf_path),
        strategy="hi_res",
        skip_infer_table_types=False,
    )

    parts: List[str] = []
    current_page: Optional[int] = None
    for el in elements:
        text = getattr(el, "text", "") or ""
        text = text.strip()
        if not text:
            continue

        metadata = getattr(el, "metadata", None)
        page_number = getattr(metadata, "page_number", None)
        if page_number and page_number != current_page:
            parts.append(f"<!-- Page {page_number} -->")
            current_page = page_number

        el_type = el.__class__.__name__
        if el_type == "Title":
            parts.append(f"# {text}")
        elif el_type in {"Table", "TableChunk"}:
            parts.append("```text")
            parts.append(text)
            parts.append("```")
        else:
            parts.append(text)

    return normalize_text("\n\n".join(parts))


def extract_with_pypdf(pdf_path: Path) -> str:
    from pypdf import PdfReader  # type: ignore

    reader = PdfReader(str(pdf_path))
    parts: List[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        parts.append(f"<!-- Page {idx} -->")
        text = page.extract_text() or ""
        parts.append(text)
    return normalize_text("\n\n".join(parts))


def extract_pdf_to_markdown(pdf_path: Path) -> tuple[str, str]:
    try:
        import unstructured  # type: ignore  # noqa: F401
        return extract_with_unstructured(pdf_path), "unstructured"
    except Exception:
        return extract_with_pypdf(pdf_path), "pypdf"


@dataclass
class ArticleSection:
    article: str
    title: str
    content: str
    start_pos: int
    end_pos: int
    page_start: int
    page_end: int


def page_number_at(text: str, pos: int) -> int:
    page = 0
    for m in PAGE_MARKER_RE.finditer(text):
        if m.start() <= pos:
            page = int(m.group(1))
        else:
            break
    return page


def infer_article_title(body: str) -> str:
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("<!-- Page"):
            continue
        if line.startswith("#"):
            line = line.lstrip("# ").strip()
        # skip obvious paragraph numbering / notes / headings that are too generic
        if re.match(r"^\d+(?:\.\d+)+\b", line):
            continue
        if re.match(r"^\([a-z]\)", line):
            continue
        if line.upper().startswith("ARTICLE "):
            continue
        return line
    return ""


def split_articles(text: str) -> List[ArticleSection]:
    matches = list(ARTICLE_HEADING_RE.finditer(text))
    articles: List[ArticleSection] = []
    for i, m in enumerate(matches):
        article = m.group(1)
        start = m.start()
        search_from = m.end()
        end = next_boundary_pos(
            text,
            search_from,
            [ARTICLE_START_RE, SECTION_START_RE, HARD_STOP_RE]
        )
        section = text[start:end].strip()
        body = section[m.end() - m.start():].strip()
        title = infer_article_title(body)
        page_start = page_number_at(text, start)
        page_end = page_number_at(text, end)
        articles.append(
            ArticleSection(
                article=article,
                title=title,
                content=section + "\n",
                start_pos=start,
                end_pos=end,
                page_start=page_start,
                page_end=page_end,
            )
        )
    return articles


@dataclass
class ParagraphChunk:
    paragraph_id: str
    text: str


def split_paragraphs(article_text: str) -> List[ParagraphChunk]:
    matches = list(PARAGRAPH_RE.finditer(article_text))
    if not matches:
        return []

    out: List[ParagraphChunk] = []
    for i, m in enumerate(matches):
        pid = m.group(1)
        start = m.start()

        search_from = m.end()
        end = next_boundary_pos(
            article_text,
            search_from,
            [PARAGRAPH_START_RE, ARTICLE_START_RE, SECTION_START_RE, HARD_STOP_RE]
        )

        chunk = article_text[start:end].strip()
        out.append(ParagraphChunk(paragraph_id=pid, text=chunk + "\n"))

    return out


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_indexes(out_dir: Path, records: Iterable[ChunkRecord]) -> None:
    records = list(records)
    jsonl_path = out_dir / "contract_chunks.jsonl"
    csv_path = out_dir / "contract_chunks.csv"

    with jsonl_path.open("w", encoding="utf-8") as f:
        for rec in records:
            payload = asdict(rec)
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

    fieldnames = list(asdict(records[0]).keys()) if records else [
        "file_name", "article", "title", "chunk_type", "paragraph", "source_pdf", "page_start", "page_end", "text"
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for rec in records:
            writer.writerow(asdict(rec))


def build_readme(out_dir: Path, source_pdf: Path, extractor: str, articles: List[ArticleSection], paragraph_count: int) -> None:
    readme = f"""# Contract chunker output

Source PDF: `{source_pdf.name}`
Extractor used: `{extractor}`
Articles detected: `{len(articles)}`
Paragraph files detected: `{paragraph_count}`

## Suggested AnythingLLM workflow

- Upload files from the `articles/` folder instead of only the full PDF.
- For high-value sections, also upload files from `paragraphs/`.
- Keep article/paragraph labels in the text so each chunk is self-contained.
- Prefer Markdown files over a single giant text dump.

## Generated files

- `00_full_extracted.md` — full extracted text for manual review
- `articles/` — one Markdown file per Article
- `paragraphs/` — optional smaller files per numbered paragraph
- `contract_chunks.jsonl` — machine-readable chunk index
- `contract_chunks.csv` — spreadsheet-friendly chunk index
"""
    write_text(out_dir / "README.md", readme)


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract and split a contract PDF into article markdown files.")
    parser.add_argument("pdf", type=Path, help="Path to the source PDF")
    parser.add_argument("--out", type=Path, default=Path("contract_output"), help="Output directory")
    parser.add_argument(
        "--paragraph-files",
        action="store_true",
        help="Also write one file per numbered paragraph (e.g. 78.2, 51.11)",
    )
    args = parser.parse_args()

    pdf_path: Path = args.pdf
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    extracted_md, extractor = extract_pdf_to_markdown(pdf_path)
    write_text(out_dir / "00_full_extracted.md", extracted_md)

    articles = split_articles(extracted_md)
    if not articles:
        print("No ARTICLE headings detected. Inspect 00_full_extracted.md and adjust the regex if needed.", file=sys.stderr)
        return 1

    records: List[ChunkRecord] = []
    paragraph_count = 0

    for art in articles:
        title_slug = slugify(art.title)[:60] if art.title else "untitled"
        article_file = f"article-{art.article}-{title_slug}.md"
        write_text(out_dir / "articles" / article_file, art.content)
        records.append(
            ChunkRecord(
                file_name=article_file,
                article=art.article,
                title=art.title,
                chunk_type="article",
                source_pdf=pdf_path.name,
                page_start=art.page_start,
                page_end=art.page_end,
                text=art.content,
            )
        )

        if args.paragraph_files:
            paras = split_paragraphs(art.content)
            for para in paras:
                paragraph_count += 1
                para_file = f"article-{art.article}-{slugify(para.paragraph_id)}.md"
                # Add article/title header so each smaller file is self-contained.
                para_text = (
                    f"# Article {art.article} — {art.title or 'Untitled'}\n\n"
                    f"## Paragraph {para.paragraph_id}\n\n"
                    f"{para.text}"
                )
                write_text(out_dir / "paragraphs" / para_file, para_text)
                records.append(
                    ChunkRecord(
                        file_name=para_file,
                        article=art.article,
                        title=art.title,
                        chunk_type="paragraph",
                        paragraph=para.paragraph_id,
                        source_pdf=pdf_path.name,
                        page_start=art.page_start,
                        page_end=art.page_end,
                        text=para_text,
                    )
                )

    write_indexes(out_dir, records)
    build_readme(out_dir, pdf_path, extractor, articles, paragraph_count)

    print(f"Wrote output to: {out_dir}")
    print(f"Extractor used: {extractor}")
    print(f"Articles detected: {len(articles)}")
    print(f"Paragraph files detected: {paragraph_count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
