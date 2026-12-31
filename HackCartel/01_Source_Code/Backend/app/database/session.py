from threading import RLock

from sqlalchemy.orm import Session, sessionmaker

from ..core.config import Settings
from .connection import get_engine

_session_factory: sessionmaker[Session] | None = None
_lock = RLock()


def get_session_factory(settings: Settings | None = None) -> sessionmaker[Session]:
    global _session_factory
    with _lock:
        if _session_factory is None:
            _session_factory = sessionmaker(
                bind=get_engine(settings),
                autoflush=False,
                expire_on_commit=False,
            )
        return _session_factory


def clear_session_factory() -> None:
    global _session_factory
    with _lock:
        _session_factory = None


def get_db():
    """Yield one request-scoped session; callers control transaction commits."""
    session = get_session_factory()()
    try:
        yield session
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
