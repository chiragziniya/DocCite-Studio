from pathlib import Path

import pytest
from alembic import command

from app.database import alembic_config, create_db_engine, ensure_schema_is_current
from tests.conftest import make_settings, migrate


def test_migrations_match_the_models_and_can_be_reversed(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    url = settings.database_url.get_secret_value()
    engine = create_db_engine(url)
    with pytest.raises(RuntimeError, match="alembic upgrade head"):
        ensure_schema_is_current(engine)
    migrate(settings)
    ensure_schema_is_current(engine)
    config = alembic_config()
    config.attributes["database_url"] = url
    config.attributes["configure_logging"] = False
    command.check(config)  # fails when a model change has no migration
    command.downgrade(config, "base")
