# tests/conftest.py
import pytest
from sqlalchemy import text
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
    # if the network drops mid-test, the server ends the session instead of keeping its locks for hours
    connection.execute(text("SET LOCAL idle_in_transaction_session_timeout = '60s'"))
    connection.execute(text("SET LOCAL lock_timeout = '20s'"))
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()
