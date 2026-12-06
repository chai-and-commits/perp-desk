import os

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://desk:desk@localhost:5433/desk_test")


@pytest.fixture(scope="session")
def db():
    """Migrated test database. Tests using it are marked @pytest.mark.db."""
    from desk.db import migrate

    migrate()
    yield
