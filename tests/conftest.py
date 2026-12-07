from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from radar_leads.config import PROJECT_ROOT, SECRET_KEYS, load_config
from radar_leads.db import apply_migrations, connect

FIXTURES = Path(__file__).parent / "fixtures"


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.t = start or datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.t

    def advance(self, **kw: float) -> None:
        self.t = self.t + timedelta(**kw)


@pytest.fixture(autouse=True)
def _sem_chaves_de_verdade(monkeypatch):
    """Nenhum teste usa chave real: se o .env tiver sido carregado no processo, as chaves somem aqui. Teste que
    precisa de chave define uma falsa com monkeypatch.setenv."""
    for k in SECRET_KEYS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def cfg(tmp_path):
    data = tmp_path / "data"
    return load_config(
        PROJECT_ROOT,
        local_file="__sem_config_local_nos_testes__.yaml",
        overrides={"app": {"data_dir": str(data), "db_path": str(data / "radar.db")}},
    )


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "test.db")
    apply_migrations(c)
    yield c
    c.close()


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES
