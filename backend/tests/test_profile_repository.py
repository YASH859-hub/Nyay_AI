from __future__ import annotations

from datetime import UTC, datetime
import uuid

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from backend.app.database.base import Base
from backend.app.models import Department, DepartmentMembership, Profile, Taluka
from backend.app.repositories.pagination import (
    RepositoryIntegrityError,
    RepositoryUnavailableError,
    RepositoryValidationError,
)
from backend.app.repositories.profile import ProfileRepository


def _sqlite_session():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        execution_options={"schema_translate_map": {"app": None}},
    )

    @event.listens_for(engine, "connect")
    def _shims(dbapi_connection, _record):
        dbapi_connection.create_function(
            "btrim",
            1,
            lambda v: v.strip() if v is not None else None,
        )
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(
        engine,
        tables=[
            Department.__table__,
            Taluka.__table__,
            Profile.__table__,
            DepartmentMembership.__table__,
        ],
    )
    return engine, Session(engine)


def test_profile_repository_update_and_unchanged_and_role_guards():
    engine, session = _sqlite_session()
    try:
        citizen_id = uuid.uuid4()
        staff_id = uuid.uuid4()
        inactive_id = uuid.uuid4()
        now = datetime.now(UTC)

        session.add_all([Taluka(name="Nanded"), Taluka(name="Mukhed")])
        session.add_all(
            [
                Profile(
                    id=citizen_id,
                    display_name=None,
                    platform_role="CITIZEN",
                    preferred_language="mr",
                    taluka_name=None,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
                Profile(
                    id=staff_id,
                    display_name="Officer",
                    platform_role="STAFF",
                    preferred_language="en",
                    taluka_name=None,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
                Profile(
                    id=inactive_id,
                    display_name="Inactive",
                    platform_role="CITIZEN",
                    preferred_language="mr",
                    taluka_name=None,
                    is_active=False,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        session.commit()

        repo = ProfileRepository(session)
        r1 = repo.update_citizen_profile(
            citizen_id,
            updates={"display_name": "Rahul Patil", "taluka_name": "Nanded"},
        )
        assert r1.status == "updated"
        assert r1.profile is not None
        assert r1.profile.display_name == "Rahul Patil"
        assert r1.profile.taluka_name == "Nanded"
        repo.commit()

        # Matching submitted values produce unchanged outcome without writing
        r_same = repo.update_citizen_profile(
            citizen_id,
            updates={"display_name": "Rahul Patil"},
        )
        assert r_same.status == "unchanged"

        # Missing, staff, and inactive profiles cannot update
        assert repo.update_citizen_profile(uuid.uuid4(), updates={"display_name": "X"}).status == "missing"
        assert repo.update_citizen_profile(staff_id, updates={"display_name": "X"}).status == "forbidden"
        assert repo.update_citizen_profile(inactive_id, updates={"display_name": "X"}).status == "forbidden"

        # Validation guards reject invalid UUID, empty dict, or disallowed keys
        with pytest.raises(RepositoryValidationError):
            repo.update_citizen_profile("bad-uuid", updates={"display_name": "Rahul"})  # type: ignore[arg-type]
        with pytest.raises(RepositoryValidationError):
            repo.update_citizen_profile(citizen_id, updates={})
        with pytest.raises(RepositoryValidationError):
            repo.update_citizen_profile(citizen_id, updates={"platform_role": "ADMIN"})
    finally:
        session.close()
        engine.dispose()


def test_profile_repository_classifies_operational_and_integrity_errors(monkeypatch):
    engine, session = _sqlite_session()
    try:
        repo = ProfileRepository(session)
        monkeypatch.setattr(
            session,
            "execute",
            lambda *_a, **_k: (_ for _ in ()).throw(OperationalError("SELECT", {}, Exception("down"))),
        )
        with pytest.raises(RepositoryUnavailableError):
            repo.update_citizen_profile(uuid.uuid4(), updates={"display_name": "Rahul"})
        monkeypatch.undo()

        monkeypatch.setattr(
            session,
            "execute",
            lambda *_a, **_k: (_ for _ in ()).throw(IntegrityError("UPDATE", {}, Exception("fk"))),
        )
        with pytest.raises(RepositoryIntegrityError):
            repo.update_citizen_profile(uuid.uuid4(), updates={"display_name": "Rahul"})
    finally:
        session.close()
        engine.dispose()
