import pytest

from app import cli
from app.services.container import Services
from tests.conftest import make_settings, migrate
from tests.fakes import FakeEmbeddings


def test_status_and_rebuild(tmp_path, monkeypatch, capsys) -> None:
    settings = make_settings(tmp_path)
    migrate(settings)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "Services", lambda s: Services(s, embeddings=FakeEmbeddings()))
    for command in ("status", "rebuild"):
        monkeypatch.setattr("sys.argv", ["cli", command])
        assert cli.main() == 0
    output = capsys.readouterr().out
    assert "chroma:openrag-" in output and "0 failed" in output


def test_unmigrated_database_is_explained(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings(tmp_path))
    monkeypatch.setattr("sys.argv", ["cli", "status"])
    assert cli.main() == 2
    assert "alembic upgrade head" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        monkeypatch.setattr("sys.argv", ["cli", "drop"])
        cli.main()
