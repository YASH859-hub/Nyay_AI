from __future__ import annotations

from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from ..core.exceptions import AuthorizationError
from ..repositories.pagination import (
    RepositoryDatabaseError,
    RepositoryIntegrityError,
    RepositoryUnavailableError,
    RepositoryValidationError,
)
from ..repositories.profile import ProfileRepository
from ..repositories.taluka import TalukaRepository
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.identity import PlatformRole, PreferredLanguage
from ..schemas.profile import (
    CitizenProfileResponse,
    CitizenProfileUpdateRequest,
    MissingProfileField,
    normalize_display_name,
)
from .authorization import AuthorizationService
from .exceptions import (
    ServiceDataIntegrityError,
    ServiceUnavailableError,
    ServiceValidationError,
)

_SUPPORTED_LANGUAGES = frozenset(lang.value for lang in PreferredLanguage)


def compute_missing_profile_fields(
    *,
    display_name: str | None,
    preferred_language: str | None,
    taluka_is_valid: bool,
) -> tuple[MissingProfileField, ...]:
    missing: list[MissingProfileField] = []

    valid_display_name = False
    if isinstance(display_name, str):
        try:
            normalize_display_name(display_name)
            valid_display_name = True
        except ValueError:
            valid_display_name = False
    if not valid_display_name:
        missing.append("display_name")

    if not isinstance(preferred_language, str) or preferred_language not in _SUPPORTED_LANGUAGES:
        missing.append("preferred_language")

    if not taluka_is_valid:
        missing.append("taluka_name")

    return tuple(missing)


class ProfileService:
    """Citizen profile retrieval, completion calculation, and controlled updates."""

    def __init__(
        self,
        profile_repository: ProfileRepository,
        taluka_repository: TalukaRepository,
    ) -> None:
        self._profiles = profile_repository
        self._talukas = taluka_repository

    def _translate_repo_error(self, exc: Exception) -> Exception:
        if isinstance(exc, RepositoryValidationError):
            return ServiceValidationError("Profile input is invalid.")
        if isinstance(exc, RepositoryIntegrityError):
            return ServiceDataIntegrityError("Profile violates database constraints.")
        if isinstance(exc, RepositoryUnavailableError):
            return ServiceUnavailableError("Profile service is unavailable.")
        if isinstance(exc, RepositoryDatabaseError):
            return exc
        if isinstance(exc, SQLAlchemyError):
            return ServiceUnavailableError("Profile service is unavailable.")
        return exc

    def _resolve_canonical_taluka(self, taluka_name: str) -> str | None:
        try:
            taluka = self._talukas.get_by_name(taluka_name)
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            if isinstance(exc, RepositoryValidationError):
                raise ServiceValidationError("Taluka name is invalid or ambiguous.") from None
            raise self._translate_repo_error(exc) from None
        return taluka.name if taluka is not None else None

    def _build_response(self, profile: Any) -> CitizenProfileResponse:
        canonical_taluka: str | None = None
        taluka_is_valid = False
        if isinstance(profile.taluka_name, str) and profile.taluka_name.strip():
            canonical_taluka = self._resolve_canonical_taluka(profile.taluka_name)
            taluka_is_valid = canonical_taluka is not None

        missing = compute_missing_profile_fields(
            display_name=profile.display_name,
            preferred_language=profile.preferred_language,
            taluka_is_valid=taluka_is_valid,
        )
        try:
            language = PreferredLanguage(profile.preferred_language)
        except ValueError as exc:
            raise ServiceDataIntegrityError(
                "Stored preferred_language is unsupported."
            ) from exc

        return CitizenProfileResponse(
            user_id=profile.id,
            display_name=profile.display_name,
            preferred_language=language,
            taluka_name=canonical_taluka,
            profile_complete=len(missing) == 0,
            missing_fields=missing,
        )

    def get_my_profile(
        self,
        current_user: AuthenticatedUserContext,
    ) -> CitizenProfileResponse:
        citizen = AuthorizationService.require_citizen(current_user)
        try:
            profile = self._profiles.get_profile_by_id(citizen.user_id)
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None

        if profile is None:
            raise AuthorizationError("Authenticated user profile is missing.")
        if not profile.is_active or profile.platform_role != PlatformRole.CITIZEN.value:
            raise AuthorizationError("Authenticated account is not an active citizen.")
        return self._build_response(profile)

    def update_my_profile(
        self,
        current_user: AuthenticatedUserContext,
        payload: CitizenProfileUpdateRequest,
    ) -> CitizenProfileResponse:
        citizen = AuthorizationService.require_citizen(current_user)
        updates: dict[str, Any] = {}

        if "display_name" in payload.model_fields_set and payload.display_name is not None:
            updates["display_name"] = payload.display_name
        if (
            "preferred_language" in payload.model_fields_set
            and payload.preferred_language is not None
        ):
            updates["preferred_language"] = payload.preferred_language.value
        if "taluka_name" in payload.model_fields_set and payload.taluka_name is not None:
            canonical_taluka = self._resolve_canonical_taluka(payload.taluka_name)
            if canonical_taluka is None:
                raise ServiceValidationError("Taluka name was not found.")
            updates["taluka_name"] = canonical_taluka

        if not updates:
            raise ServiceValidationError("At least one profile field must be provided.")

        try:
            result = self._profiles.update_citizen_profile(
                citizen.user_id,
                updates=updates,
            )
            if result.status in {"missing", "forbidden"} or result.profile is None:
                raise AuthorizationError(
                    "Authenticated account cannot update a citizen profile."
                )
            response = self._build_response(result.profile)
            if result.status == "updated":
                self._profiles.commit()
        except (RepositoryValidationError, RepositoryDatabaseError, SQLAlchemyError) as exc:
            raise self._translate_repo_error(exc) from None

        return response
