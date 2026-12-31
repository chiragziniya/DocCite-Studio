"""The parts of the interface that are rendered on the server."""

import re
from collections.abc import Callable

import pytest

from app.api.pages import SETTINGS_SECTIONS
from tests.conftest import Studio


@pytest.mark.parametrize("panel", [section[0] for section in SETTINGS_SECTIONS])
def test_settings_panels(studio: Studio, panel: str) -> None:
    assert f'href="/settings/{panel}"' in studio.client.get("/settings").text
    page = studio.client.get(f"/settings/{panel}")
    assert page.status_code == 200
    assert re.search(rf'href="/settings/{panel}" aria-current="page"', page.text)


def test_unknown_settings_panel(studio: Studio) -> None:
    assert studio.client.get("/settings/billing").status_code == 404


def test_appearance_page_has_a_custom_colour_picker(studio: Studio) -> None:
    page = studio.client.get("/settings/appearance")
    assert page.status_code == 200
    assert 'id="accent-picker"' in page.text
    assert 'type="color"' in page.text


def test_every_icon_exists(studio: Studio) -> None:
    sprite = studio.client.get("/static/vendor/icons.svg").text
    studio.add_text("Lanterns", "The lantern is on the shelf.")
    conversation = studio.ask("Where is the lantern?")[0][1]["conversation_id"]
    paths = ["/", "/knowledge", "/chat", f"/chat/{conversation}", "/settings"]
    paths += [f"/settings/{section[0]}" for section in SETTINGS_SECTIONS]
    for path in paths:
        used = set(re.findall(r"icons\.svg#([\w-]+)", studio.client.get(path).text))
        assert used, path
        assert not {name for name in used if f'id="{name}"' not in sprite}, path


def test_library_counts_by_status(studio: Studio) -> None:
    studio.add_text("Lanterns", "The lantern is on the shelf.")
    studio.upload("empty.pdf", b"%PDF-1.4 broken")
    studio.add_text("Kettles", "The kettle is in the kitchen.")
    page = studio.client.get("/partials/knowledge").text
    counts = dict(re.findall(r'data-status="(\w*)".*?class="count">(\d+)<', page))
    assert counts[""] == str(int(counts["ready"]) + int(counts["failed"]))
    assert counts["ready"] == "2"


def test_conversation_search_and_previews(studio: Studio) -> None:
    studio.add_text("Lanterns", "The lantern is on the shelf.")
    studio.chat.pieces = ["On the shelf."]
    studio.ask("Where is the lantern?")
    studio.ask("Who owns the lantern?")
    everything = studio.client.get("/partials/conversations").text
    assert "Where is" in everything and "Who owns" in everything
    assert "On the shelf" in everything
    found = studio.client.get("/partials/conversations", params={"q": "OWNS"}).text
    assert "Who owns" in found and "Where is" not in found
    assert "No matches" in studio.client.get("/partials/conversations?q=%25").text


def test_setup_steps_disappear_when_done(start: Callable[..., Studio]) -> None:
    studio = start()
    studio.set_up()
    assert "Get started" in studio.client.get("/").text
    studio.add_text("Lanterns", "The lantern is on the shelf.")
    studio.ask("Where is the lantern?")
    assert "Get started" not in studio.client.get("/").text
