import os
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_tmp}/test.db"
os.environ.setdefault("LLM_BACKEND", "fake")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.llm import LLM, get_llm  # noqa: E402
from app.llm.backends import FakeBackend  # noqa: E402
from app.main import app  # noqa: E402

SAMPLE = Path(__file__).resolve().parent.parent / "sample"


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield


@pytest.fixture
def settings():
    s = get_settings().model_copy()
    s.daily_budget_usd = 0.25
    return s


@pytest.fixture
def fake():
    return FakeBackend()


@pytest.fixture
def llm(fake, settings):
    return LLM(fake, settings)


@pytest.fixture
def db():
    s = SessionLocal()
    yield s
    s.close()


@pytest.fixture
def client(llm):
    app.dependency_overrides[get_llm] = lambda: llm
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def sample():
    return {p.stem: p.read_text() for p in SAMPLE.iterdir()}
