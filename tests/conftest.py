# tests/conftest.py
import pytest
from sqlalchemy.orm import Session

from app.database import engine


@pytest.fixture
def db():
    """
    A session inside a transaction that is always rolled back,
    so tests never leave data in the database.
    """
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()
