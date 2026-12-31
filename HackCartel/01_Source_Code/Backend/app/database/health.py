from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ..core.config import Settings
from .connection import get_engine


def check_database_connection(settings: Settings | None = None) -> None:
    with get_engine(settings).connect() as connection:
        result = connection.execute(text("SELECT 1")).scalar_one()
        if result != 1:
            raise SQLAlchemyError("The database health query returned an unexpected result.")
