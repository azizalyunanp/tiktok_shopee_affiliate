from __future__ import annotations

import os

import pytest

import config
import db


def _testing_url(url: str) -> str:
    """Ubah URL database produksi menjadi database tes (`<nama>_testing`)."""
    override = os.getenv("TEST_DATABASE_URL")
    if override:
        return override
    base, _, name = url.rpartition("/")
    name = name.split("?")[0]
    return f"{base}/{name}_testing"


# Wajib jalan sebelum tes pertama menyentuh DB.
config.DATABASE_URL = _testing_url(config.DATABASE_URL)


@pytest.fixture(scope="session", autouse=True)
def _schema():
    db.init_db()
    yield


@pytest.fixture(autouse=True)
def _clean_tables():
    db.truncate_all()
    yield
    db.truncate_all()
