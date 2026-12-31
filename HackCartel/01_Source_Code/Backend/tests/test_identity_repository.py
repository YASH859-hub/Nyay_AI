from __future__ import annotations

from datetime import UTC, datetime
import uuid

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from backend.app.database.base import Base
from backend.app.models import (
    Department,
    DepartmentMembership,
    Profile,
    Taluka,
)
from backend.app.repositories.identity import IdentityRepository
from backend.app.repositories.pagination import RepositoryValidationError


def _sqlite_identity_session():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        execution_options={"schema_translate_map": {"app": None}},
    )

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record):
        dbapi_connection.create_function(
            "btrim",
            1,
            lambda value: value.strip() if value is not None else None,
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
    session = Session(engine)
    return engine, session


def test_identity_repository_loads_profile_and_only_active_memberships():
    engine, session = _sqlite_identity_session()
    try:
        now = datetime.now(UTC)
        user_id = uuid.uuid4()
        session.add(Taluka(name="Mukhed"))
        session.add_all(
            [
                Department(
                    department_id="D001",
                    department_name="Dept One",
                    service_scope="District",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All 16 talukas: Mukhed",
                    is_real_contact=False,
                ),
                Department(
                    department_id="D002",
                    department_name="Dept Two",
                    service_scope="District",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All 16 talukas: Mukhed",
                    is_real_contact=False,
                ),
            ]
        )
        session.add(
            Profile(
                id=user_id,
                display_name="Staff Officer",
                platform_role="STAFF",
                preferred_language="mr",
                taluka_name="Mukhed",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        session.add_all(
            [
                DepartmentMembership(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    department_id="D001",
                    department_role="OFFICER",
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
                DepartmentMembership(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    department_id="D002",
                    department_role="SUPERVISOR",
                    is_active=False,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        session.commit()

        repo = IdentityRepository(session)
        loaded = repo.get_profile_with_active_memberships(user_id)
        assert loaded is not None
        profile, memberships = loaded
        assert profile.id == user_id
        assert profile.platform_role == "STAFF"
        assert len(memberships) == 1
        assert memberships[0].department_id == "D001"
        assert memberships[0].department_role == "OFFICER"

        assert repo.get_active_membership_for_department(user_id, "D001") is not None
        assert repo.get_active_membership_for_department(user_id, "D002") is None
        assert repo.get_profile_with_active_memberships(uuid.uuid4()) is None
    finally:
        session.close()
        engine.dispose()


def test_identity_repository_validates_inputs_and_is_read_only():
    engine, session = _sqlite_identity_session()
    try:
        repo = IdentityRepository(session)
        with pytest.raises(RepositoryValidationError):
            repo.get_profile_by_id("not-a-uuid")  # type: ignore[arg-type]
        with pytest.raises(RepositoryValidationError):
            repo.get_active_membership_for_department(uuid.uuid4(), "   ")
        assert not hasattr(repo, "create_profile")
        assert not hasattr(repo, "update_profile")
        assert not hasattr(repo, "delete_profile")
    finally:
        session.close()
        engine.dispose()
