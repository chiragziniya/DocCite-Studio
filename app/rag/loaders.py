"""Turn a document into source units: pieces of text that still know where they came from.

Each loader yields units in reading order. Units are never merged here, because a citation
such as "Page 3" or "Rows 4–9" is only possible while the position is still attached.
"""

import csv
import io
import re
import unicodedata
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from app.errors import DocumentError

# DOCX files are ZIP archives; these limits stop decompression bombs before parsing.
MAX_ZIP_ENTRIES = 2_000
MAX_ZIP_UNCOMPRESSED = 200 * 1024 * 1024
MAX_ZIP_RATIO = 200
MAX_CSV_FIELD = 50_000
MAX_CSV_COLUMNS = 500

SUPPORTED_EXTENSIONS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".md": "md",
    ".markdown": "md",
    ".txt": "txt",
    ".csv": "csv",
}


@dataclass(frozen=True)
class SourceUnit:
    """One page, paragraph, table, section or row.

    ``unit`` and ``number`` describe the position, e.g. ("Page", 3) or ("Row", 12). For
    ("Line", n) the text spans several lines and ``number`` is the first of them.
    ``mergeable`` marks small units that chunking may pack together.
    """

    text: str
    unit: str
    number: int
    section: str | None = None
    mergeable: bool = False
    page: int | None = None  # approximate, see _start_pages()


@dataclass(frozen=True)
class LoadLimits:
    max_pdf_pages: int
    max_chars: int


def normalize_text(text: str) -> str:
    """Canonical Unicode and newlines, without control characters databases reject."""
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    return "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch) != "Cc")


def decode_text(data: bytes) -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DocumentError(
            "invalid_encoding", "The file is not valid UTF-8. Save it as UTF-8 and try again."
        ) from exc
    if "\x00" in text:
        raise DocumentError("binary_content", "The file contains binary data, not text.")
    return text


def check_content(source_type: str, path: Path) -> None:
    """Cheap checks at upload time, so an obviously wrong file is rejected immediately."""
    with path.open("rb") as handle:
        head = handle.read(1024)
    if not head:
        raise DocumentError("empty_file", "The file is empty.")
    if source_type == "pdf":
        if b"%PDF-" not in head:
            raise DocumentError("content_mismatch", "The file is not a PDF.")
    elif source_type == "docx":
        _check_docx_archive(path)
    else:
        decode_text(path.read_bytes())


def _check_docx_archive(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
    except (zipfile.BadZipFile, OSError) as exc:
        raise DocumentError("content_mismatch", "The file is not a valid DOCX document.") from exc
    names = {entry.filename for entry in entries}
    if "word/document.xml" not in names or "[Content_Types].xml" not in names:
        raise DocumentError("content_mismatch", "The file is not a valid DOCX document.")
    if any(name.lower().endswith("vbaproject.bin") for name in names):
        raise DocumentError("macros_not_allowed", "Documents containing macros are not accepted.")
    expanded = sum(entry.file_size for entry in entries)
    packed = sum(entry.compress_size for entry in entries) or 1
    if (
        len(entries) > MAX_ZIP_ENTRIES
        or expanded > MAX_ZIP_UNCOMPRESSED
        # Small XML files compress very well, so the ratio only matters at some size.
        or (expanded > 10 * 1024 * 1024 and expanded / packed > MAX_ZIP_RATIO)
    ):
        raise DocumentError("archive_too_large", "The DOCX expands to an unsafe size.")


def load_pdf(path: Path, limits: LoadLimits) -> Iterator[SourceUnit]:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(path)
        # Many PDFs are "encrypted" with an empty user password and open for everyone.
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocumentError(
                "pdf_protected", "The PDF is password-protected. Remove the password first."
            )
        page_count = len(reader.pages)
        if page_count > limits.max_pdf_pages:
            raise DocumentError(
                "too_many_pages",
                f"The PDF has {page_count} pages; the limit is {limits.max_pdf_pages}.",
            )
        for number, page in enumerate(reader.pages, start=1):
            yield SourceUnit(page.extract_text() or "", "Page", number)
    except DocumentError:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        # pypdf surfaces damaged structures as many different built-in exceptions.
        raise DocumentError("malformed_file", "The PDF is damaged and could not be read.") from exc


def load_docx(path: Path, limits: LoadLimits) -> Iterator[SourceUnit]:
    import docx
    from docx.table import Table

    _check_docx_archive(path)
    try:
        document = docx.Document(str(path))
        section: str | None = None
        paragraph_number = table_number = 0
        pages = _start_pages(document.element.body)
        for block in document.iter_inner_content():
            page = pages.get(block._element)
            if isinstance(block, Table):
                table_number += 1
                yield SourceUnit(_table_text(block), "Table", table_number, section, page=page)
                continue
            text = block.text.strip()
            if not text:
                continue
            paragraph_number += 1
            style = (block.style.name or "") if block.style else ""
            if style.startswith("Heading") or style == "Title":
                section = text[:120]
            yield SourceUnit(
                text, "Paragraph", paragraph_number, section, mergeable=True, page=page
            )
    except (KeyError, ValueError, AttributeError, SyntaxError, zipfile.BadZipFile) as exc:
        # lxml's XMLSyntaxError derives from SyntaxError.
        raise DocumentError("malformed_file", "The DOCX is damaged and could not be read.") from exc


def _start_pages(body: Any) -> dict[Any, int]:
    """The page on which each top-level block starts, as Word laid it out when last saving.

    A DOCX has no fixed pages, but Word stores where its page breaks fell. Other programs
    may not, and may lay the document out differently, so the numbers are shown as
    approximate and left out when the file has no such marks.
    """
    from docx.oxml.ns import qn

    mark, text = qn("w:lastRenderedPageBreak"), qn("w:t")
    if next(body.iter(mark), None) is None:
        return {}
    pages: dict[Any, int] = {}
    page = 1
    for block in body:
        for element in block.iter(mark, text):
            if element.tag == mark:
                page += 1
            else:
                pages.setdefault(block, page)
    return pages


def _table_text(table: object) -> str:
    rows = []
    for row in table.rows:  # type: ignore[attr-defined]
        cells: list[str] = []
        previous = None
        for cell in row.cells:
            # python-docx returns a merged cell once per column it spans.
            if cell._tc is not previous:
                cells.append(" ".join(cell.text.split()))
            previous = cell._tc
        if any(cells):
            rows.append(" | ".join(cells))
    return "\n".join(rows)


def load_text(path: Path, limits: LoadLimits) -> Iterator[SourceUnit]:
    yield from text_units(decode_text(path.read_bytes()))


def text_units(text: str) -> Iterator[SourceUnit]:
    yield SourceUnit(text, "Line", 1)


def load_markdown(path: Path, limits: LoadLimits) -> Iterator[SourceUnit]:
    """One unit per heading. The heading stays in the text: it is useful for search."""
    text = normalize_text(decode_text(path.read_bytes()))
    section: str | None = None
    start = 1
    buffer: list[str] = []
    fence: str | None = None
    for number, line in enumerate(text.split("\n"), start=1):
        marker = re.match(r"\s{0,3}(`{3,}|~{3,})", line)
        if marker:
            # "# comment" inside a code fence is not a heading.
            if fence is None:
                fence = marker[1]
            elif marker[1].startswith(fence):
                fence = None
        heading = re.match(r"#{1,6}\s+(.+?)\s*#*\s*$", line) if fence is None else None
        if heading:
            if buffer:
                yield SourceUnit("\n".join(buffer), "Line", start, section)
            section, start, buffer = heading[1][:120], number, []
        buffer.append(line)
    yield SourceUnit("\n".join(buffer), "Line", start, section)


def load_csv(path: Path, limits: LoadLimits) -> Iterator[SourceUnit]:
    """One unit per record, written as "column: value" so a row makes sense on its own.

    Row numbers match a spreadsheet: the header is row 1. Values are only ever text;
    formulas are never evaluated.
    """
    csv.field_size_limit(MAX_CSV_FIELD)
    reader = csv.reader(io.StringIO(decode_text(path.read_bytes()), newline=""), strict=True)
    try:
        header = next(reader, None)
        if not header or not any(name.strip() for name in header):
            raise DocumentError("malformed_file", "The CSV needs a header row in its first line.")
        if len(header) > MAX_CSV_COLUMNS:
            raise DocumentError("too_many_columns", f"The limit is {MAX_CSV_COLUMNS} columns.")
        names = [name.strip() or f"Column {i}" for i, name in enumerate(header, start=1)]
        for number, row in enumerate(reader, start=2):
            if len(row) > len(names):
                raise DocumentError(
                    "malformed_file",
                    f"CSV row {number} has {len(row)} fields but the header has {len(names)}.",
                )
            fields = [
                f"{name}: {value.strip()}"
                for name, value in zip(names, row, strict=False)
                if value.strip()
            ]
            if fields:
                yield SourceUnit("\n".join(fields), "Row", number, mergeable=True)
    except csv.Error as exc:
        raise DocumentError(
            "malformed_file", f"The CSV could not be parsed near line {reader.line_num}."
        ) from exc


Loader = Callable[[Path, LoadLimits], Iterable[SourceUnit]]

LOADERS: dict[str, Loader] = {
    "pdf": load_pdf,
    "docx": load_docx,
    "md": load_markdown,
    "txt": load_text,
    "csv": load_csv,
}


def collect_units(
    source_type: str, units: Iterable[SourceUnit], max_chars: int
) -> list[SourceUnit]:
    """Normalize units, drop blank ones and stop as soon as the size limit is exceeded."""
    result: list[SourceUnit] = []
    total = 0
    for unit in units:
        text = normalize_text(unit.text)
        total += len(text)
        if total > max_chars:
            raise DocumentError(
                "too_much_text", f"The document has more than {max_chars:,} characters of text."
            )
        if text.strip():
            result.append(replace(unit, text=text))
    if not result:
        if source_type == "pdf":
            raise DocumentError(
                "no_text",
                "No text found. This looks like a scanned PDF; run OCR on it and upload it again.",
            )
        raise DocumentError("no_text", "The document contains no text.")
    return result


def load_document(source_type: str, path: Path, limits: LoadLimits) -> list[SourceUnit]:
    return collect_units(source_type, LOADERS[source_type](path, limits), limits.max_chars)
