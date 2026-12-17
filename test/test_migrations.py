from alembic.config import Config
from conftest import PROJECT_ROOT

from alembic import command


def test_models_match_migrations(infrastructure: dict[str, str]) -> None:
    command.check(Config(str(PROJECT_ROOT / "alembic.ini")))
