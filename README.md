# Contract Chunker

A lightweight PDF preprocessor for contracts, collective agreements and policies. It exports source-located Markdown chunks and CSV and JSONL indexes for retrieval or review.

## Install and run

```sh
python -m pip install pypdf
python contract_chunker.py input.pdf --out contract_output --paragraph-files
```

For optional OCR and PDF partitioning, install `unstructured[pdf]` alongside pypdf. The default extractor tries Unstructured first and falls back to pypdf. Use `--extractor pypdf` or `--extractor unstructured` to select one explicitly.

The pypdf path uses layout extraction on detected tabular and index pages and plain extraction elsewhere. Use `--pypdf-mode layout` to keep fixed-width alignment throughout, or `--pypdf-mode plain` to use content-stream order throughout.

Each retrieval file defaults to a maximum of 12,000 characters and 201 lines, including its Markdown context. Set `--max-chars` and `--max-lines` to change the limits. Splits prefer complete clauses, section boundaries and table blocks. For a block that cannot fit, a continuation uses the available line or character boundary and repeats its heading when space permits.

## Output

| Path | Contents |
| --- | --- |
| `00_full_extracted.md` | Full extracted text with a physical page marker for each PDF page |
| `articles/` | Article files, with continuation parts for oversized articles |
| `paragraphs/` | Optional numbered clauses, including independent, Roman and mixed labels such as `22A.1` |
| `supplements/` | Chapters, sections, front matter, indexes, definitions, schedules, exhibits, appendices and general prose |
| `contract_chunks.jsonl`, `contract_chunks.csv` | Equivalent records for the retrieval files |
| `README.md` | Run totals, active limits and pages that yielded no text or only a printed folio |

Use the article and supplementary files for document-wide retrieval. Include the optional paragraph files when you need narrower clause matches. Article and paragraph files overlap by design.

The original index fields are retained. `section_label` records a recognized article, chapter or section designator as printed. `article` and `paragraph` carry the clause labels, which can repeat. Use `chunk_id` or `file_name` as the unique record key. The first occurrence keeps the original filename pattern. Repeated filenames receive `--occurrence-N` and continuations receive `--part-N`. The `occurrence`, `part`, `part_count` and `section_type` fields provide grouping and classification.

`page_start` and `page_end` are inclusive, 1-based physical PDF pages of the chunk body. `source_start` and `source_end` are zero-based Unicode character offsets into `00_full_extracted.md`, with an exclusive end. `line_start` and `line_end` are inclusive, 1-based lines in that file. The source offsets exclude generated chunk headings and fences. Internal page markers and printed folios can occur inside a source span.

## Extraction limits

Recognition uses heading words, punctuation, line breaks and nearby text. Articles, chapters and sections can use Arabic, Roman or mixed labels. Clauses can use independent numbering. An explicit label or a clear block boundary helps distinguish them from wrapped references, decimal values and table entries.

When reliable headings are absent, the tool exports bounded document chunks. It prefers paragraph breaks and then uses lines or partial lines as needed. Ambiguous headings and values remain in the surrounding text.

Printed text and spacing returned by the extractor are preserved separately from the heading detection rules. Marginal folios corroborated by neighboring pages are retained in the full extraction and excluded from chunk boundaries. A page with no extractable text may still contain images or scanned content.

PDF text order, ligatures, and glyph positioning can affect the output. Fixed-width table text keeps columns where the PDF permits it. Complex layouts such as merged cells may need visual verification. The pypdf path has no OCR.

Run the fictional regression fixtures with `python -m unittest -v`.
