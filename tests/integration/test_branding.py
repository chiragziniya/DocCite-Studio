from tests.conftest import Studio

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
)


def test_default_name_is_doccite_studio(studio: Studio) -> None:
    overview = studio.client.get("/")
    assert overview.status_code == 200
    assert "DocCite Studio" in overview.text
    assert "OpenRAG Studio" not in overview.text
    studio.post("/api/auth/logout")
    login = studio.client.get("/login")
    assert login.status_code == 200
    assert "DocCite Studio" in login.text


def test_owner_can_change_the_name_and_logo(studio: Studio) -> None:
    renamed = studio.request("PATCH", "/api/settings/branding", json={"app_name": "My Library"})
    assert renamed.status_code == 200
    assert renamed.json()["app_name"] == "My Library"
    assert "My Library" in studio.client.get("/").text

    uploaded = studio.post("/api/settings/logo", files={"file": ("logo.png", PNG, "image/png")})
    assert uploaded.status_code == 200
    assert uploaded.json()["has_logo"] is True
    logo = studio.client.get("/branding/logo")
    assert logo.status_code == 200
    assert logo.headers["content-type"].startswith("image/png")
    assert logo.content == PNG
    assert 'src="/branding/logo"' in studio.client.get("/").text

    cleared = studio.request("DELETE", "/api/settings/logo")
    assert cleared.status_code == 200
    assert cleared.json()["has_logo"] is False


def test_logo_upload_rejects_svg_and_requires_sign_in(studio: Studio) -> None:
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'
    rejected = studio.post("/api/settings/logo", files={"file": ("logo.svg", svg, "image/svg+xml")})
    assert rejected.status_code == 422
    studio.client.cookies.clear()
    denied = studio.post("/api/settings/logo", files={"file": ("logo.png", PNG, "image/png")})
    assert denied.status_code == 401
