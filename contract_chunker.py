#!/usr/bin/env python3
"""Extract contracts into source-located Markdown chunks and CSV/JSONL indexes."""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Iterable


LABEL_COMPONENT = r"(?:[A-Z]*\d+[A-Z]*|[IVXLCDM]+|[A-Z])"
DOTTED_LABEL = rf"{LABEL_COMPONENT}(?:[.-]{LABEL_COMPONENT})+"
HEADING_LABEL = rf"(?:{DOTTED_LABEL}|{LABEL_COMPONENT})"
HEADING_END = r"(?:(?:\s*[-–—:]|\s+)\s*(.+))?"
ARTICLE_RE = re.compile(rf"ARTICLE\s+({HEADING_LABEL}){HEADING_END}", re.I)
DIVISION_RE = re.compile(rf"(SECTION|CHAPTER|PART|TITLE)\s+({HEADING_LABEL}){HEADING_END}", re.I)
PARAGRAPH_RE = re.compile(rf"^({DOTTED_LABEL})(?=$|\s|[.,;:()–—])", re.I)
MARKED_CLAUSE_RE = re.compile(rf"^(?:CLAUSE|PARAGRAPH)\s+({HEADING_LABEL})(?![.-][A-Z0-9])(?=$|\s|[.:)–—-])", re.I)
SIMPLE_CLAUSE_RE = re.compile(rf"^({LABEL_COMPONENT})(?=[.)]\s+|\s+[-–—:]\s*)", re.I)
CITATION_JOIN = r"(?:,\s*(?:(?:and|or)\b\s*)?|\s+(?:and/or|and|or|to|through)\b\s*)"
CITATION_LABEL = rf"{HEADING_LABEL}(?:\s*\([A-Z0-9]+\))*"
CITATION_END_RE = re.compile(
    rf"\b(?:sub[\s\-–—]*)?(?:paragraphs?|paras?\.|clauses?|articles?|sections?|chapters?)"
    rf"(?:\s+nos?\.?)?(?:\s+{CITATION_LABEL}(?:{CITATION_JOIN}{CITATION_LABEL})*{CITATION_JOIN})?$",
    re.I,
)
CITATION_TAIL_RE = re.compile(r"^\s*(?:\([A-Za-z0-9]+\)\s*)*(?:$|[a-z.,;)]|(?i:hereof|herein|above|below)\b)")
FOLIO_RE = re.compile(
    r"\d{1,8}|(?=[IVXLCDM])M{0,4}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})",
    re.I,
)
LEADER_RE = re.compile(r"(?:\.{3,}|…{2,})\s*[\dA-Z .]*$", re.I)
TABLE_COLUMNS_RE = re.compile(r"\S[ \t]{3,}(?=\S)")
NUMBER_CELL_RE = re.compile(r"[$€£]?[+-]?[\d.,:/]+%?")
SUBCLAUSE_RE = re.compile(r"^\((?:[A-Z0-9]+)\)\s", re.I)
ATTACHED_RE = re.compile(r"^(?:NOTES?|EXCEPTIONS?|PROVISOS?)\s*(?:\d+[.)]?\s*)?:", re.I)
SECTION_HEADINGS = (
    ("contents", r"(?:TABLE OF )?CONTENTS"),
    ("index", r"(?:(?:ALPHABETIC(?:AL)?|SUBJECT|GENERAL|ADDENDA|ADDENDUM) )?INDEX"),
    ("definitions", r"(?:GENERAL )?DEFINITIONS(?: AND INTERPRETATION)?"),
    ("appendix", rf"(?:APPENDI(?:X|CES)|ANNEX(?:ES)?|EXHIBITS?)(?:\s+{HEADING_LABEL})?(?:\s*[-–—:]\s*.*)?"),
    ("addendum", r"ADDEND(?:UM|A)(?:\s+(?:NO\.?\s+)?\d+[A-Z]*|\s+[A-Z])?(?:\s*[-–—:]\s*.*)?"),
    ("supplement", r"(?:SUPPLEMENT(?:(?:ARY|AL) (?:AGREEMENT|PROVISIONS|SECTION))?|SCHEDULE)"
                   rf"(?:\s+{HEADING_LABEL})?(?:\s*[-–—:]\s*.*)?"),
    ("supplement", r"(?:LETTER OF (?:UNDERSTANDING|AGREEMENT)|MEMORANDUM OF (?:UNDERSTANDING|AGREEMENT))"
                   r"(?:\s*[-–—:]\s*.*)?"),
    ("duration", r"DURATION(?: OF (?:THE )?AGREEMENT)?"),
    ("table", r"OVERTIME RATE(?: TABLES?)?|SPEED TABLE(?: BASED ON .+)?"),
)
SECTION_HEADINGS = tuple((kind, re.compile(pattern, re.I)) for kind, pattern in SECTION_HEADINGS)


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
    chunk_id: str = ""
    section_type: str = ""
    occurrence: int = 1
    part: int = 1
    part_count: int = 1
    source_start: int = 0
    source_end: int = 0
    line_start: int = 0
    line_end: int = 0
    section_label: str = ""


@dataclass
class ExtractedPage:
    text: str
    folio_lines: tuple[int, ...] = ()


@dataclass
class SourceLine:
    text: str
    key: str
    page: int
    start: int
    end: int
    number: int
    in_table: bool = False


class Source:
    """Index meaningful lines while retaining the full, unedited page text."""

    def __init__(self, pages: list[ExtractedPage]):
        pieces = []
        self.page_count = len(pages)
        self.lines: list[SourceLine] = []
        self.empty_pages = []
        self.folio_only_pages = []
        offset, number = 0, 1
        for page_number, page in enumerate(pages, 1):
            marker = f"<!-- Page {page_number} -->\n\n"
            pieces.append(marker)
            offset += len(marker)
            number += 2
            line_count = len(self.lines)
            in_table = False
            for index, raw in enumerate(normalize_newlines(page.text).split("\n")):
                line = raw + "\n"
                end = offset + len(line)
                if raw.strip() and index not in page.folio_lines:
                    key = heading_key(raw)
                    fence = key in {"```text", "```"}
                    self.lines.append(SourceLine(raw, key, page_number, offset, end, number, in_table or fence))
                    if fence:
                        in_table = key == "```text"
                pieces.append(line)
                offset, number = end, number + 1
            if len(self.lines) == line_count:
                (self.folio_only_pages if page.text.strip() else self.empty_pages).append(page_number)
            pieces.append("\n")
            offset, number = offset + 1, number + 1
        self.markdown = "".join(pieces)
        self.starts = [line.start for line in self.lines]
        self.ends = [line.end for line in self.lines]
        self.newlines = [match.start() for match in re.finditer("\n", self.markdown)]


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def heading_key(text: str) -> str:
    """Normalize a detection key independently of the exported source."""
    key = unicodedata.normalize("NFKC", text).replace("\u00ad", "").strip()
    key = re.sub(r"^#{1,6}[ \t]+", "", key)
    return " ".join(key.split())


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "untitled"


def table_row(text: str) -> bool:
    cells = re.split(r"[ \t]{3,}", text.strip())
    return len(cells) >= 3 and sum(bool(NUMBER_CELL_RE.fullmatch(cell)) for cell in cells[1:]) >= 2


def has_table(text: str) -> bool:
    run = 0
    previous_columns = ()
    for line in text.split("\n"):
        run = run + 1 if table_row(line) else 0
        if run >= 3:
            return True
        # Rate grids often have two rows per classification. Three aligned
        # numeric columns distinguish those pairs from incidental spacing.
        cells = list(re.finditer(r"\S.*?(?=[ \t]{3,}|\s*$)", line))
        columns = tuple(cell.end() for cell in cells[-3:]
                        if NUMBER_CELL_RE.fullmatch(cell[0])) if run and len(cells) >= 4 else ()
        if len(columns) == len(previous_columns) == 3 and all(
            abs(a - b) <= 3 for a, b in zip(columns, previous_columns)
        ):
            return True
        previous_columns = columns
    return False


def folio_lines(text: str, marginal: set[tuple[str, str]], layout: bool) -> tuple[int, ...]:
    lines = [(i, line.strip()) for i, line in enumerate(text.split("\n")) if line.strip()]
    if not lines:
        return ()
    edges = (("top", lines[0]), ("bottom", lines[-1]))
    if not layout:
        # Plain extraction follows the content stream, which can list the footer first.
        if len(lines) > 1 and lines[0][1] == lines[-1][1]:
            return ()
        edges = (("top", lines[0]), ("bottom", lines[-1]), ("bottom", lines[0]), ("top", lines[-1]))
    indices = set()
    for side, (index, label) in edges:
        if (side, label) in marginal:
            indices.add(index)
            if not layout:
                break
    return tuple(sorted(indices))


def folio_value(label: str) -> tuple[bool, int]:
    if label.isdecimal():
        return True, int(label)
    values = dict(zip("IVXLCDM", (1, 5, 10, 50, 100, 500, 1000)))
    digits = [values[letter] for letter in label.upper()]
    return False, sum(-value if value < next_value else value
                      for value, next_value in zip(digits, digits[1:] + [0]))


def extract_pypdf_pages(pdf_path: Path, mode: str) -> list[ExtractedPage]:
    from pypdf import PdfReader

    extracted = []
    for page in PdfReader(str(pdf_path)).pages:
        marginal = set()
        box = page.cropbox
        left, bottom, width, height = map(float, (box.left, box.bottom, box.width, box.height))

        def visit(text, cm, tm, _font, _size):
            label = text.strip()
            if not FOLIO_RE.fullmatch(label) or page.rotation:
                return
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            if left + 0.35 * width <= x <= left + 0.65 * width:
                if bottom <= y <= bottom + 0.08 * height:
                    marginal.add(("bottom", label))
                if bottom + 0.92 * height <= y <= bottom + height:
                    marginal.add(("top", label))

        plain = normalize_newlines(page.extract_text(visitor_text=visit) or "")
        layout = ""
        if mode != "plain":
            layout = normalize_newlines(page.extract_text(
                extraction_mode="layout", layout_mode_strip_rotated=False
            ) or "")
        use_layout = bool(layout.strip()) and (
            mode == "layout" or has_table(layout)
            or sum(bool(LEADER_RE.search(line.strip())) for line in layout.split("\n")) >= 3
        )
        text = layout if use_layout else plain
        extracted.append((text, marginal, use_layout))

    pages = []
    for i, (text, marginal, use_layout) in enumerate(extracted):
        adjacent = set()
        for j in (i - 1, i + 1):
            if 0 <= j < len(extracted):
                for side, label in extracted[j][1]:
                    decimal, number = folio_value(label)
                    adjacent.add((side, decimal, number))
                    adjacent.add((side, decimal, number + i - j))
        confirmed = {(side, label) for side, label in marginal if (side, *folio_value(label)) in adjacent}
        pages.append(ExtractedPage(text, folio_lines(text, confirmed, use_layout)))
    return pages


def extract_unstructured_pages(pdf_path: Path) -> list[ExtractedPage]:
    from pypdf import PdfReader
    from unstructured.partition.pdf import partition_pdf

    parts: list[list[str]] = [[] for _ in PdfReader(str(pdf_path)).pages]
    if not parts:
        return []
    elements = partition_pdf(filename=str(pdf_path), strategy="hi_res", infer_table_structure=True)
    for element in elements:
        text = getattr(element, "text", "") or ""
        if not text.strip():
            continue
        page = getattr(getattr(element, "metadata", None), "page_number", None)
        if page is None and len(parts) == 1:
            page = 1
        if not isinstance(page, int) or not 1 <= page <= len(parts):
            raise ValueError("Unstructured returned text without a valid physical page number")
        kind = getattr(element, "category", type(element).__name__)
        if kind == "Title":
            text = f"# {text}"
        elif kind in {"Table", "TableChunk"}:
            text = f"```text\n{text}\n```"
        parts[page - 1].append(text)
    return [ExtractedPage("\n\n".join(page)) for page in parts]


def extract_pdf(pdf_path: Path, extractor: str, pypdf_mode: str) -> tuple[Source, str]:
    if extractor != "pypdf":
        try:
            return Source(extract_unstructured_pages(pdf_path)), "unstructured"
        except ModuleNotFoundError as error:
            if extractor == "unstructured":
                raise
            if error.name != "unstructured":
                print(f"Unstructured unavailable, using pypdf ({error})", file=sys.stderr)
        except Exception as error:
            if extractor == "unstructured":
                raise
            print(f"Unstructured extraction failed, using pypdf ({error})", file=sys.stderr)
    return Source(extract_pypdf_pages(pdf_path, pypdf_mode)), "pypdf"


def extract_pdf_to_markdown(pdf_path: Path) -> tuple[str, str]:
    source, extractor = extract_pdf(pdf_path, "auto", "auto")
    return source.markdown, extractor


@dataclass
class Section:
    kind: str
    title: str
    start: int
    stop: int
    article: str = ""
    label: str = ""


def index_line(key: str) -> bool:
    return bool(LEADER_RE.search(key) or re.search(r"\b(?:ART\.?\s+PARA\.?|ADDENDUM)\s+PAGE$", key, re.I))


def named_heading(key: str) -> str:
    return next((kind for kind, pattern in SECTION_HEADINGS if pattern.fullmatch(key)), "")


def blank_before(lines: list[SourceLine], i: int) -> bool:
    return i == 0 or lines[i - 1].number + 1 < lines[i].number


def wrapped_reference(previous: SourceLine, tail: str) -> bool:
    # Source.lines already skips page markers, blanks and corroborated folios.
    introducer = CITATION_END_RE.search(previous.key)
    return bool(
        introducer and not previous.in_table and CITATION_TAIL_RE.match(tail)
        and not re.search(r"\b(?:this|that|each|same|preceding|previous|following)\s+$",
                          previous.key[:introducer.start()], re.I)
    )


def paragraph_label(lines: list[SourceLine], i: int, article: str, allow_simple: bool = True) -> str:
    line = lines[i]
    if line.in_table or index_line(line.key) or table_row(line.text):
        return ""
    pattern = MARKED_CLAUSE_RE
    match = pattern.match(line.key)
    explicit = bool(match)
    if not match:
        pattern = PARAGRAPH_RE
        match = pattern.match(line.key)
    if not match and allow_simple:
        pattern = SIMPLE_CLAUSE_RE
        match = pattern.match(line.key)
    if not match:
        return ""

    tail = line.key[match.end():].lstrip()
    if i and wrapped_reference(lines[i - 1], tail):
        return ""
    if tail and all(NUMBER_CELL_RE.fullmatch(cell) for cell in tail.split()):
        return ""

    parent_label = bool(article and match[1].upper().startswith(article.upper() + "."))
    if explicit:
        if tail and not (tail[0] in ".:)-–—" or title_line(tail)):
            return ""
    elif not parent_label:
        previous_ends_sentence = i > 0 and lines[i - 1].key.endswith((".", "!", "?", ";"))
        previous_is_heading = i > 0 and (
            unnumbered_heading(lines, i - 1)
            or structural_heading(lines[i - 1].key)
            or (i > 1 and title_line(lines[i - 1].key) and structural_heading(lines[i - 2].key))
        )
        if not (blank_before(lines, i) or previous_ends_sentence or previous_is_heading):
            return ""
        if pattern is PARAGRAPH_RE:
            if not tail:
                if i + 1 >= len(lines) or not SUBCLAUSE_RE.match(lines[i + 1].key):
                    return ""
            else:
                body = tail.lstrip(".:)-–— ")
                marked = tail[0] in ".:)-–—"
                if not body or (not marked and not body[0].isupper()):
                    return ""
                # An unmarked decimal followed by a short currency or unit code is a value.
                if not marked and re.fullmatch(r"\d+\.\d+", match[1]) and re.fullmatch(r"[A-Z]{1,4}", body):
                    return ""

    # Preserve the printed identifier when the raw line also matches the pattern.
    raw = pattern.match(line.text.lstrip())
    return raw[1] if raw else match[1]


def structural_heading(key: str) -> bool:
    return bool(ARTICLE_RE.fullmatch(key) or DIVISION_RE.fullmatch(key))


def title_line(key: str) -> bool:
    return (
        0 < len(key) <= 120 and key[0].isupper()
        and not key.endswith((";", ",", "?", "!"))
        and (not key.endswith(".") or re.search(r"\b(?:etc|no|inc|ltd|co|jr|sr)\.$", key, re.I))
        and not (index_line(key) or structural_heading(key))
        and not re.search(r"\b(?:shall|must|may not|will be|applies to)\b", key, re.I)
    )


def unnumbered_heading(lines: list[SourceLine], i: int) -> bool:
    line = lines[i]
    if line.in_table or index_line(line.key):
        return False
    if line.key and re.match(r"^\s*#{1,6}[ \t]+", line.text):
        return True
    return (
        title_line(line.key) and 1 <= len(line.key.split()) <= 10 and line.key.isupper()
        and not FOLIO_RE.fullmatch(line.key) and blank_before(lines, i)
        and i + 1 < len(lines) and blank_before(lines, i + 1)
    )


def find_sections(source: Source) -> list[Section]:
    lines = source.lines
    if not lines:
        return []
    last_entry = {line.page: i for i, line in enumerate(lines) if index_line(line.key)}
    first_on_page = {line.page: i for i, line in reversed(list(enumerate(lines)))}
    sections = [Section("front_matter", "Front matter", 0, len(lines))]
    next_heading = 0
    for i, line in enumerate(lines):
        if i < next_heading or line.in_table or index_line(line.key):
            continue
        key = line.key
        previous = sections[-1]
        following = lines[i + 1] if i + 1 < len(lines) else None
        entries_ahead = i < last_entry.get(line.page, -1)
        in_navigation = previous.kind in {"contents", "index"}
        if in_navigation and not entries_ahead and line.page + 1 not in last_entry:
            # Unidentified text after the listings stays available as source.
            previous.stop = i
            previous = Section("document", "Document text", i, len(lines))
            sections.append(previous)
        page_heading = i <= first_on_page[line.page] + 1
        kind, title, article, label = "", key, "", ""
        match = ARTICLE_RE.fullmatch(key)
        if match:
            article, inline_title = match.groups()
            adjacent_article = bool(
                (i and ARTICLE_RE.fullmatch(lines[i - 1].key))
                or (following and ARTICLE_RE.fullmatch(following.key))
            )
            independent_context = blank_before(lines, i) and not adjacent_article
            nearby_clause = False
            for j in range(i + 1, min(i + 9, len(lines))):
                if structural_heading(lines[j].key):
                    break
                candidate = paragraph_label(lines, j, article)
                if candidate and (
                    candidate.upper().startswith(f"{article.upper()}.")
                    or (independent_context and lines[j].page == line.page)
                ):
                    nearby_clause = True
                    break
            explicit = key.startswith("ARTICLE ") or line.text.lstrip().startswith("#")
            plausible_title = inline_title and title_line(inline_title)
            if in_navigation and entries_ahead and not nearby_clause:
                continue
            if inline_title:
                if not plausible_title or not (explicit or nearby_clause or (page_heading and independent_context)):
                    continue
            elif not (nearby_clause or (explicit and (
                not following or title_line(following.key) or ARTICLE_RE.fullmatch(following.key)
            ))):
                continue
            kind = "article"
            label = f"{key.split()[0]} {article}"
            title = inline_title or (following.key if following and title_line(following.key) else "")
        elif page_heading and entries_ahead and named_heading(key) == "addendum" and (
                in_navigation or (following and index_line(following.key))):
            kind, title = "index", "Addenda index"
        elif division := DIVISION_RE.fullmatch(key):
            if (in_navigation and entries_ahead
                    and not (following and paragraph_label(lines, i + 1, ""))):
                continue
            designator, identifier, inline_title = division.groups()
            kind, label = designator.lower(), f"{designator} {identifier}"
            if inline_title:
                if not title_line(inline_title) or not (designator.isupper() or blank_before(lines, i)):
                    continue
                kind, title = named_heading(inline_title) or kind, inline_title
            elif not (designator.isupper() or blank_before(lines, i)):
                continue
            elif following and following.page == line.page and title_line(following.key):
                title = following.key
                kind = named_heading(title) or kind
                next_heading = i + 2
        else:
            kind = named_heading(key)
            if kind == "duration" and previous.kind == kind and i - previous.start <= 2:
                continue
            if kind == "table" and following and key.upper() == "OVERTIME RATE" and following.key.upper() == "TABLES":
                title, next_heading = f"{key} {following.key}", i + 2
            if not kind and previous.kind == "table" and page_heading and key.lower().startswith("table showing "):
                if line.page != lines[previous.start].page:
                    kind = "table"
        if kind:
            previous.stop = i
            sections.append(Section(kind, title.rstrip(" -–—:"), i, len(lines), article, label))
    if len(sections) == 1:
        sections[0] = Section("document", "Document text", 0, len(lines))
        for i, line in enumerate(lines):
            if unnumbered_heading(lines, i):
                sections[-1].stop = i
                sections.append(Section("heading", line.key, i, len(lines)))
    return [section for section in sections if section.start < section.stop]


def protected_table_cuts(lines: list[SourceLine], start: int, stop: int) -> set[int]:
    protected = set()
    run_start = None
    for i in range(start, stop + 1):
        if i < stop and (lines[i].in_table or table_row(lines[i].text)):
            if run_start is None:
                run_start = i
            continue
        if run_start is not None and (i - run_start >= 2 or lines[run_start].in_table):
            # Keep adjacent column headers with their first data row.
            while (run_start > start and lines[run_start].number == lines[run_start - 1].number + 1
                   and TABLE_COLUMNS_RE.search(lines[run_start - 1].text)):
                run_start -= 1
            protected.update(range(run_start + 1, i))
        run_start = None
    return protected


def split_spans(source: Source, first: int, stop: int, primary: Iterable[int],
                header: str, continued_header: str, fence: str,
                max_chars: int, max_lines: int) -> list[tuple[int, int, str]]:
    """Fit exact text spans, preferring structural breaks before line/word cuts."""
    lines = source.lines
    protected = protected_table_cuts(lines, first, stop)
    primary = sorted(set(primary))
    safe = [i for i in range(first + 1, stop)
            if i not in protected and not ATTACHED_RE.match(lines[i].key)]
    natural = [i for i in safe if (
        SUBCLAUSE_RE.match(lines[i].key) or blank_before(lines, i)
        or unnumbered_heading(lines, i)
    )]
    cursor, end = lines[first].start, lines[stop - 1].end
    spans = []
    while cursor < end:
        prefix = continued_header if spans else header
        opening, closing = f"{fence}text\n", f"{fence}\n"
        if len(prefix) > max_chars // 2 or prefix.count("\n") + 3 > max_lines:
            prefix = ""
        if len(opening) + len(closing) + len(prefix) + 1 >= max_chars or max_lines < 3:
            opening = closing = prefix = ""
        char_budget = max_chars - len(prefix) - len(opening) - len(closing) - bool(closing)
        line_budget = max_lines - prefix.count("\n") - bool(opening) - bool(closing)
        line_end_index = bisect_left(source.newlines, cursor) + line_budget - 1
        last_newline = source.newlines[min(line_end_index, len(source.newlines) - 1)]
        cutoff = min(cursor + char_budget, last_newline + 1, end)
        next_cursor = cutoff
        if cutoff < end:
            lowest = bisect_right(source.ends, cursor, first, stop) + 1
            highest = bisect_right(source.ends, cutoff, first, stop)
            if lowest <= highest:
                cut = highest
                for candidates in (primary, natural, safe):
                    index = bisect_right(candidates, highest) - 1
                    if index >= 0 and candidates[index] >= lowest:
                        cut = candidates[index]
                        break
                cutoff = lines[cut - 1].end
                next_cursor = lines[cut].start
            else:
                minimum = cursor + (cutoff - cursor) * 2 // 3
                cut = source.markdown.rfind(" ", minimum, cutoff)
                if cut > cursor:
                    cutoff = next_cursor = cut + 1
        body = source.markdown[cursor:cutoff]
        suffix = ("\n" if closing and not body.endswith("\n") else "") + closing
        spans.append((cursor, cutoff, prefix + opening + body + suffix))
        cursor = next_cursor
    return spans


def build_records(source: Source, sections: list[Section], pdf_name: str,
                  paragraph_files: bool, max_chars: int, max_lines: int) -> list[ChunkRecord]:
    records = []
    occurrences = Counter()
    stems = Counter()
    longest_fence = max((len(m[0]) for m in re.finditer(r"(?m)^ {0,3}~{3,}", source.markdown)), default=2)
    fence = "~" * (longest_fence + 1)

    def emit(section, first, stop, chunk_type, stem, primary=(), paragraph=""):
        article, title = section.article, section.title
        parent = article.upper() or section.label.casefold() or title.casefold()
        key = (chunk_type, parent, paragraph.upper(), section.kind)
        occurrences[key] += 1
        occurrence = occurrences[key]
        stems[stem.casefold()] += 1
        if stems[stem.casefold()] > 1:
            stem += f"--occurrence-{stems[stem.casefold()]}"
        if chunk_type == "article":
            header = ""
            continued_header = f"# Article {article} — {title or 'Untitled'}\n\n"
        elif chunk_type == "paragraph":
            if article:
                parent_title = f"Article {article} — {title or 'Untitled'}"
            elif section.label and section.label.casefold() != title.casefold():
                parent_title = f"{section.label} — {title}"
            else:
                parent_title = title
            header = continued_header = f"# {parent_title}\n\n## Paragraph {paragraph}\n\n"
        else:
            header = continued_header = f"# {title}\n\n"
        spans = split_spans(source, first, stop, primary, header, continued_header, fence, max_chars, max_lines)
        for part, (start, end, text) in enumerate(spans, 1):
            chunk_id = stem if part == 1 else f"{stem}--part-{part}"
            page_start = source.lines[bisect_right(source.starts, start) - 1].page
            page_end = source.lines[bisect_left(source.starts, end) - 1].page
            records.append(ChunkRecord(
                file_name=chunk_id + ".md", article=article, title=title, chunk_type=chunk_type,
                paragraph=paragraph, source_pdf=pdf_name, page_start=page_start, page_end=page_end,
                text=text, chunk_id=chunk_id, section_type=section.kind, occurrence=occurrence,
                part=part, part_count=len(spans), source_start=start, source_end=end,
                line_start=bisect_left(source.newlines, start) + 1,
                line_end=bisect_left(source.newlines, end - 1) + 1, section_label=section.label,
            ))

    for section in sections:
        first, stop = section.start, section.stop
        article = section.article
        clauses = []
        if section.kind not in {"contents", "index", "definitions", "table", "front_matter"}:
            # A marked outline item under an established dotted article is usually a subclause.
            matching_prefix = f"{article.upper()}."
            dotted_article = bool(article and any(
                source.lines[i].key.upper().startswith(matching_prefix) for i in range(first + 1, stop)
            ))
            clauses = [
                (i, label) for i in range(first + bool(section.kind != "document"), stop)
                if (label := paragraph_label(source.lines, i, article, allow_simple=not dotted_article))
            ]

        if article:
            file_label = re.sub(r"[^A-Za-z0-9-]+", "-", article)
            paragraph_stem = f"article-{file_label}"
            stem = f"{paragraph_stem}-{slugify(section.title)[:60]}"
            emit(section, first, stop, "article", stem, [i for i, _ in clauses[1:]])
        else:
            stem = f"section-{slugify(section.title)[:60]}"
            paragraph_stem = f"section-{slugify(section.label or section.title)[:60]}"
            boundaries = [i for i, _ in clauses if i > first]
            if section.kind == "definitions":
                boundaries = [i for i in range(first + 1, stop)
                              if re.match(r"^[A-Z][.)]?\s+\S", source.lines[i].key)]
            elif section.kind in {"contents", "index", "front_matter"}:
                boundaries = [i for i in range(first + 1, stop)
                              if source.lines[i].page != source.lines[i - 1].page]
            emit(section, first, stop, "supplement", stem, boundaries)
        if paragraph_files:
            for (i, label), (end, _) in zip(clauses, clauses[1:] + [(stop, "")]):
                emit(section, i, end, "paragraph", f"{paragraph_stem}-{slugify(label)}", paragraph=label)
    return records


OUTPUT_FOLDERS = {"article": "articles", "paragraph": "paragraphs", "supplement": "supplements"}


def record_path(out_dir: Path, chunk_type: str, file_name: str) -> Path:
    return out_dir / OUTPUT_FOLDERS[chunk_type] / file_name


def previous_chunk_paths(out_dir: Path) -> set[Path]:
    index = out_dir / "contract_chunks.jsonl"
    if not index.is_file():
        return set()
    try:
        with index.open(encoding="utf-8") as stream:
            records = [json.loads(line) for line in stream]
    except (OSError, ValueError):
        return set()
    return {
        record_path(out_dir, row["chunk_type"], row["file_name"])
        for row in records if isinstance(row, dict)
        and isinstance(row.get("chunk_type"), str)
        and row.get("chunk_type") in OUTPUT_FOLDERS
        and isinstance(row.get("file_name"), str)
        and re.fullmatch(r"(?:article|section)-[a-zA-Z0-9-]+\.md", row["file_name"])
    }


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def write_indexes(out_dir: Path, records: list[ChunkRecord]) -> None:
    with (out_dir / "contract_chunks.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
        for record in records:
            stream.write(json.dumps(asdict(record), ensure_ascii=False) + "\n")
    with (out_dir / "contract_chunks.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=[field.name for field in fields(ChunkRecord)])
        writer.writeheader()
        writer.writerows(asdict(record) for record in records)


def run(pdf_path: Path, out_dir: Path, paragraph_files: bool, extractor: str, pypdf_mode: str,
        max_chars: int, max_lines: int) -> int:
    source, used_extractor = extract_pdf(pdf_path, extractor, pypdf_mode)
    sections = find_sections(source)
    records = build_records(source, sections, pdf_path.name, paragraph_files, max_chars, max_lines)
    previous = previous_chunk_paths(out_dir)
    current = set()
    for record in records:
        path = record_path(out_dir, record.chunk_type, record.file_name)
        write_text(path, record.text)
        current.add(path)
    write_text(out_dir / "00_full_extracted.md", source.markdown)
    write_indexes(out_dir, records)
    for path in previous - current:
        path.unlink(missing_ok=True)

    counts = Counter(record.chunk_type for record in records)
    articles = sum(section.kind == "article" for section in sections)
    paragraphs = sum(record.chunk_type == "paragraph" and record.part == 1 for record in records)
    summary = (
        f"Source PDF: {pdf_path.name}\n"
        f"Extractor used: {used_extractor}\n"
        f"Physical PDF pages: {source.page_count}\n"
        f"Articles detected: {articles} ({counts['article']} files)\n"
        f"Paragraphs exported: {paragraphs} ({counts['paragraph']} files)\n"
        f"Supplementary files: {counts['supplement']}\n"
        f"Pages with no extractable text: {', '.join(map(str, source.empty_pages)) or 'none'}\n"
        f"Folio-only pages: {', '.join(map(str, source.folio_only_pages)) or 'none'}\n"
        f"Limits per chunk: {max_chars:,} characters, {max_lines:,} lines\n"
    )
    write_text(out_dir / "README.md", "# Contract chunker output\n\n" + summary + """
- `00_full_extracted.md` contains all extracted text and physical page markers.
- `articles/`, `paragraphs/` and `supplements/` contain the retrieval chunks.
- The CSV and JSONL indexes give the printed labels, unique chunk identities, and source ranges.
""")
    print(f"Wrote output to: {out_dir}\n{summary}", end="")
    return 0


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="Path to the source PDF")
    parser.add_argument("--out", type=Path, default=Path("contract_output"), help="Output directory")
    parser.add_argument("--paragraph-files", action="store_true", help="Also export numbered paragraphs")
    parser.add_argument("--extractor", choices=("auto", "pypdf", "unstructured"), default="auto")
    parser.add_argument("--pypdf-mode", choices=("auto", "plain", "layout"), default="auto",
                        help="Use layout for table and index pages in auto mode (default)")
    parser.add_argument("--max-chars", type=positive_int, default=12_000,
                        help="Maximum characters in each retrieval file (default: 12000)")
    parser.add_argument("--max-lines", type=positive_int, default=201,
                        help="Maximum lines in each retrieval file (default: 201)")
    args = parser.parse_args()
    return run(args.pdf, args.out, args.paragraph_files, args.extractor,
               args.pypdf_mode, args.max_chars, args.max_lines)


if __name__ == "__main__":
    raise SystemExit(main())
