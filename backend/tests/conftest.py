import os
import tempfile

os.environ.setdefault("ODOSENSE_DB", f"sqlite:///{tempfile.mkdtemp()}/test.db")

import pytest
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy import create_engine

from app.db import Base, init_db


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as s:
        yield s
    Base.metadata.drop_all(engine)


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient

    from app.db import get_session
    from app.main import app

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override():
        with factory() as s:
            yield s

    app.dependency_overrides[get_session] = override
    test_client = TestClient(app)
    test_client.session_factory = factory
    yield test_client
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
