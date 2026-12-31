import io
import zipfile
from pathlib import Path

import docx
import pytest
from docx.oxml import OxmlElement
from pypdf import PdfReader, PdfWriter

from app.errors import DocumentError
from app.rag.chunking import split_units
from app.rag.loaders import LoadLimits, SourceUnit, check_content, load_document
from tests.conftest import EXAMPLES

LIMITS = LoadLimits(max_pdf_pages=200, max_chars=1_000_000)


def load(source_type: str, content: bytes, tmp_path: Path, limits: LoadLimits = LIMITS):
    path = tmp_path / "source"
    path.write_bytes(content)
    return load_document(source_type, path, limits)


def error_code(source_type: str, content: bytes, tmp_path: Path, limits: LoadLimits = LIMITS):
    with pytest.raises(DocumentError) as caught:
        load(source_type, content, tmp_path, limits)
    return caught.value.code


def upload_error(source_type: str, content: bytes, tmp_path: Path) -> str:
    path = tmp_path / "source"
    path.write_bytes(content)
    with pytest.raises(DocumentError) as caught:
        check_content(source_type, path)
    return caught.value.code


def blank_pdf(pages: int = 1, password: str | None = None) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(200, 200)
    if password:
        writer.encrypt(password)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_pdf_keeps_page_numbers() -> None:
    units = load_document("pdf", EXAMPLES / "equipment-policy.pdf", LIMITS)
    assert [(unit.unit, unit.number) for unit in units] == [("Page", 1), ("Page", 2)]
    assert "within 14 days" in units[1].text
    assert "within 14 days" not in units[0].text


def test_pdf_problems_are_reported(tmp_path: Path) -> None:
    assert error_code("pdf", blank_pdf(), tmp_path) == "no_text"
    assert error_code("pdf", blank_pdf(password="secret"), tmp_path) == "pdf_protected"
    assert error_code("pdf", blank_pdf(3), tmp_path, LoadLimits(2, 1000)) == "too_many_pages"
    assert error_code("pdf", b"%PDF-1.7\ngarbage", tmp_path) == "malformed_file"
    assert upload_error("pdf", b"MZ\x90 not a pdf", tmp_path) == "content_mismatch"


def test_pdf_with_empty_user_password_is_readable(tmp_path: Path) -> None:
    writer = PdfWriter(clone_from=PdfReader(EXAMPLES / "equipment-policy.pdf"))
    writer.encrypt(user_password="", owner_password="owner")
    buffer = io.BytesIO()
    writer.write(buffer)
    assert len(load("pdf", buffer.getvalue(), tmp_path)) == 2


def test_docx_keeps_order_sections_and_tables() -> None:
    units = load_document("docx", EXAMPLES / "onboarding.docx", LIMITS)
    training = next(unit for unit in units if "Safety training" in unit.text)
    assert (training.section, training.unit, training.number) == ("First week", "Paragraph", 4)
    table = units[-1]
    assert (table.section, table.unit, table.number) == ("Contacts", "Table", 1)
    assert "Payroll | 225" in table.text


def test_docx_uses_the_page_breaks_word_saved(tmp_path: Path) -> None:
    document = docx.Document()
    for text in ("one", "two", "three"):
        document.add_paragraph(text)
    plain = tmp_path / "plain.docx"
    document.save(str(plain))
    assert {unit.page for unit in load_document("docx", plain, LIMITS)} == {None}

    mark = OxmlElement("w:lastRenderedPageBreak")
    document.paragraphs[1].runs[0]._r.append(mark)  # the page ends within "two"
    document.add_table(1, 1).cell(0, 0).text = "four"
    paged = tmp_path / "paged.docx"
    document.save(str(paged))
    units = load_document("docx", paged, LIMITS)
    assert [unit.page for unit in units] == [1, 1, 2, 2]
    locators = [draft.locator for draft in split_units(units, 100, 0)]
    assert locators == ["About page 1 · Paragraphs 1–3", "About page 2 · Table 1"]


def _zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def test_unsafe_docx_archives_are_rejected(tmp_path: Path) -> None:
    parts = {"[Content_Types].xml": b"<x/>", "word/document.xml": b"<x/>"}
    assert upload_error("docx", b"PK not a zip", tmp_path) == "content_mismatch"
    assert upload_error("docx", _zip({"a.txt": b"a"}), tmp_path) == "content_mismatch"
    macros = _zip(parts | {"word/vbaProject.bin": b"x"})
    assert upload_error("docx", macros, tmp_path) == "macros_not_allowed"
    bomb = _zip(parts | {"word/media/a": b"\0" * 30_000_000})
    assert upload_error("docx", bomb, tmp_path) == "archive_too_large"
    many = _zip(parts | {f"word/{n}": b"" for n in range(2_001)})
    assert upload_error("docx", many, tmp_path) == "archive_too_large"


def test_malformed_docx_is_reported(tmp_path: Path) -> None:
    content = _zip({"[Content_Types].xml": b"<broken", "word/document.xml": b"<broken"})
    assert error_code("docx", content, tmp_path) == "malformed_file"


def test_markdown_sections_ignore_code_fences(tmp_path: Path) -> None:
    text = b"intro\n# One\nalpha\n```\n# not a heading\n```\n## Two ##\nbeta\n"
    units = load("md", text, tmp_path)
    assert [(unit.section, unit.number) for unit in units] == [(None, 1), ("One", 2), ("Two", 7)]
    assert "# not a heading" in units[1].text


def test_text_encodings(tmp_path: Path) -> None:
    assert load("txt", "\ufeffGrüße\r\nZeile".encode(), tmp_path)[0].text == "Grüße\nZeile"
    assert error_code("txt", "Grüße".encode("latin-1"), tmp_path) == "invalid_encoding"
    assert error_code("txt", b"a\x00b", tmp_path) == "binary_content"
    assert error_code("txt", b" \n\t ", tmp_path) == "no_text"
    assert upload_error("txt", b"", tmp_path) == "empty_file"


def test_extracted_text_is_limited(tmp_path: Path) -> None:
    assert error_code("txt", b"a" * 101, tmp_path, LoadLimits(1, 100)) == "too_much_text"


def test_csv_rows_match_spreadsheet_numbering(tmp_path: Path) -> None:
    units = load("csv", b'name,note\nA,"two\nlines"\n\nB,=1+1\nC\n', tmp_path)
    assert units == [
        SourceUnit("name: A\nnote: two\nlines", "Row", 2, mergeable=True),
        SourceUnit("name: B\nnote: =1+1", "Row", 4, mergeable=True),
        SourceUnit("name: C", "Row", 5, mergeable=True),
    ]


@pytest.mark.parametrize(
    "content", [b"a,b\n1,2,3\n", b'a,b\n"open,2\n', b"\n1,2\n", b"a\n" + b"x" * 60_000]
)
def test_malformed_csv(tmp_path: Path, content: bytes) -> None:
    assert error_code("csv", content, tmp_path) == "malformed_file"
