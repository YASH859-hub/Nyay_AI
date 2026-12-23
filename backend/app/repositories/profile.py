from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, load_only

from ..models.profile import Profile
from ._support import one_or_none
from .pagination import RepositoryValidationError, translate_sqlalchemy_error

_UPDATABLE_CITIZEN_FIELDS = frozenset(
    {"display_name", "preferred_language", "taluka_name"}
)


@dataclass(frozen=True, slots=True)
class CitizenProfileUpdateResult:
    status: Literal["updated", "unchanged", "missing", "forbidden"]
    profile: Profile | None = None

    def __repr__(self) -> str:
        return f"CitizenProfileUpdateResult(status={self.status!r})"

    __str__ = __repr__


class ProfileRepository:
    """Controlled profile repository supporting citizen reads and locked atomic updates."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_profile_by_id(self, user_id: UUID) -> Profile | None:
        if not isinstance(user_id, UUID):
            raise RepositoryValidationError("user_id must be a valid UUID.")
        statement = (
            select(Profile)
            .options(
                load_only(
                    Profile.id,
                    Profile.display_name,
                    Profile.platform_role,
                    Profile.preferred_language,
                    Profile.taluka_name,
                    Profile.is_active,
                    Profile.created_at,
                    Profile.updated_at,
                )
            )
            .where(Profile.id == user_id)
        )
        return one_or_none(self._session, statement)

    def update_citizen_profile(
        self,
        user_id: UUID,
        *,
        updates: Mapping[str, Any],
    ) -> CitizenProfileUpdateResult:
        if not isinstance(user_id, UUID):
            raise RepositoryValidationError("user_id must be a valid UUID.")
        if not updates:
            raise RepositoryValidationError("At least one profile field must be provided.")
        disallowed = set(updates.keys()) - _UPDATABLE_CITIZEN_FIELDS
        if disallowed:
            raise RepositoryValidationError("Unsupported profile update fields supplied.")

        clean_updates = {key: updates[key] for key in updates}
        lock_stmt = (
            select(Profile)
            .options(
                load_only(
                    Profile.id,
                    Profile.display_name,
                    Profile.platform_role,
                    Profile.preferred_language,
                    Profile.taluka_name,
                    Profile.is_active,
                    Profile.created_at,
                    Profile.updated_at,
                )
            )
            .where(Profile.id == user_id)
            .with_for_update()
        )
        try:
            with self._session.no_autoflush:
                locked = self._session.execute(lock_stmt).scalar_one_or_none()
                if locked is None:
                    return CitizenProfileUpdateResult(status="missing")
                if not locked.is_active or locked.platform_role != "CITIZEN":
                    return CitizenProfileUpdateResult(status="forbidden")

                changed = {
                    field: value
                    for field, value in clean_updates.items()
                    if getattr(locked, field) != value
                }
                if not changed:
                    return CitizenProfileUpdateResult(
                        status="unchanged",
                        profile=locked,
                    )

                # Refresh identity column changes via conditional atomic UPDATE ... RETURNING
                self._session.expunge(locked)
                update_stmt = (
                    update(Profile)
                    .where(
                        Profile.id == user_id,
                        Profile.platform_role == "CITIZEN",
                        Profile.is_active.is_(True),
                    )
                    .values(**changed)
                    .returning(Profile)
                )
                updated_profile = self._session.execute(update_stmt).scalar_one_or_none()
                if updated_profile is None:
                    return CitizenProfileUpdateResult(status="forbidden")
                return CitizenProfileUpdateResult(
                    status="updated",
                    profile=updated_profile,
                )
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def commit(self) -> None:
        try:
            self._session.commit()
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None
