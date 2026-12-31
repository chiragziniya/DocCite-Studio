import uuid
from itertools import pairwise

import pytest

from app.rag.chunking import chunk_id, split_units
from app.rag.loaders import SourceUnit


def rows(count: int, size: int = 30) -> list[SourceUnit]:
    return [SourceUnit(f"{n}:".ljust(size, "x"), "Row", n, mergeable=True) for n in range(2, count)]


@pytest.mark.parametrize(("size", "overlap"), [(0, 0), (100, 100), (100, -1)])
def test_invalid_sizes(size: int, overlap: int) -> None:
    with pytest.raises(ValueError):
        split_units([SourceUnit("text", "Page", 1)], size, overlap)


def test_ids_are_deterministic_and_unique() -> None:
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    assert chunk_id(first, 0) == chunk_id(first, 0)
    assert len({chunk_id(first, 0), chunk_id(first, 1), chunk_id(second, 0)}) == 3


def test_long_text_overlaps_and_stays_within_the_limit() -> None:
    text = " ".join(f"word{n}" for n in range(300))
    chunks = split_units([SourceUnit(text, "Page", 7)], 200, 50)
    assert len(chunks) > 5
    assert all(len(chunk.text) <= 200 and chunk.locator == "Page 7" for chunk in chunks)
    for before, after in pairwise(chunks):
        assert after.text.split()[0] in before.text


def test_no_overlap_loses_nothing() -> None:
    text = "One sentence here. " * 40
    chunks = split_units([SourceUnit(text, "Page", 1)], 100, 0)
    assert "".join("".join(c.text for c in chunks).split()) == "".join(text.split())


def test_line_locators_point_at_the_text() -> None:
    lines = [f"line {n} " + "x" * 20 for n in range(1, 41)]
    chunks = split_units([SourceUnit("\n".join(lines), "Line", 1, "Intro")], 150, 40)
    for chunk in chunks:
        first = int(chunk.text.split()[1])
        assert chunk.locator.startswith(f"Intro · Lines {first}–")


def test_rows_are_packed_whole_with_a_range() -> None:
    chunks = split_units(rows(12), 100, 40)
    assert [chunk.locator for chunk in chunks][:3] == ["Rows 2–4", "Rows 4–6", "Rows 6–8"]
    assert all(len(chunk.text) <= 100 for chunk in chunks)
    # Every row is complete wherever it appears.
    assert all(len(part) == 30 for chunk in chunks for part in chunk.text.split("\n\n"))


def test_oversized_row_is_split_between_its_neighbours() -> None:
    units = [
        SourceUnit("small", "Row", 2, mergeable=True),
        SourceUnit("y " * 150, "Row", 3, mergeable=True),
        SourceUnit("tail", "Row", 4, mergeable=True),
    ]
    locators = [chunk.locator for chunk in split_units(units, 100, 10)]
    assert (locators[0], locators[-1]) == ("Row 2", "Row 4")
    assert set(locators[1:-1]) == {"Row 3"}


def test_sections_are_not_mixed_and_blank_chunks_are_dropped() -> None:
    units = [
        SourceUnit("a", "Paragraph", 1, "One", mergeable=True),
        SourceUnit("b", "Paragraph", 2, "Two", mergeable=True),
        SourceUnit("   \n ", "Page", 3),
    ]
    chunks = split_units(units, 100, 10)
    assert [chunk.locator for chunk in chunks] == ["One · Paragraph 1", "Two · Paragraph 2"]
