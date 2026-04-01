# Contract Chunker

Deterministic PDF preprocessor for contracts, collective agreements, policies, and similar legal-ish documents before RAG.

It extracts a PDF to reviewable Markdown, splits it into one file per `ARTICLE`, and can also generate smaller files per numbered paragraph such as `78.2` or `51.11`.

This was built to improve retrieval quality in tools like AnythingLLM, where generic chunking can split clause headers, tables, and exceptions in awkward places.

## Why this exists

Legal and contract PDFs often break badly under generic RAG chunking:

- article headers get separated from the clause text
- table rows lose their surrounding context
- end-of-document sections can get swallowed into the last clause
- retrieved chunks are often “close” but not exact

This tool uses deterministic structure-aware splitting so each output file is more self-contained.

## Features

- Extracts PDF text to reviewable Markdown
- Supports **Unstructured** for richer PDF parsing
- Falls back to **pypdf** if Unstructured is not installed or fails
- Splits into one Markdown file per `ARTICLE`
- Optionally splits into one Markdown file per numbered paragraph like `78.2`
- Keeps page markers so clauses can still be traced back to the original document
- Writes JSONL and CSV indexes for inspection or downstream use

## Install

### Option 1: lightweight fallback only
python -m pip install pypdf

### Option 2: better PDF extraction with Unstructured
python -m pip install "unstructured[pdf]" pypdf

### For maximum compatibility with PDF/image handling, Unstructured also recommends system packages such as:
sudo apt install -y libmagic-dev poppler-utils tesseract-ocr

### Usage
python contract_chunker.py input.pdf --out ./contract_chunks --paragraph-files

### Output
The tool generates:

00_full_extracted.md — full extracted text for review
articles/ — one Markdown file per article
paragraphs/ — one Markdown file per numbered paragraph
contract_chunks.jsonl — machine-readable index
contract_chunks.csv — spreadsheet-friendly index
README.md — summary of the run
Example workflow with AnythingLLM

### Recommended:

upload files from paragraphs/ for precise clause retrieval
upload selected articles/ files for broader context
keep 00_full_extracted.md for manual review, not retrieval

This generally works better than embedding one giant contract PDF and hoping the retriever preserves the document structure.

Notes on Unstructured vs pypdf

This script tries Unstructured first and falls back to pypdf automatically.

Unstructured can preserve more document structure and supports PDF partitioning strategies like auto, fast, hi_res, and ocr_only
pypdf is simpler and lighter, but often good enough for text-based PDFs

If you were previously using the Unstructured website, local open-source results may differ. The Unstructured docs explicitly position the open-source library as a prototyping tool, while their UI/API are the higher-quality production path.

### Current limitations
This is deterministic, not semantic
It does not yet emit one file per table row
It assumes article/paragraph numbering follows reasonably consistent patterns
Weird scans or heavily graphical PDFs may still need manual cleanup
