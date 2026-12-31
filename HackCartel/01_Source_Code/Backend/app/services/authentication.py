from __future__ import annotations

from sqlalchemy.exc import (
    DataError,
    DBAPIError,
    DisconnectionError,
    IntegrityError,
    InterfaceError,
    OperationalError,
    SQLAlchemyError,
    TimeoutError,
)

from ..core.exceptions import AuthorizationError
from ..core.security import SupabaseJwtVerifier
from ..repositories.identity import IdentityRepository
from ..repositories.pagination import (
    RepositoryIntegrityError,
    RepositoryUnavailableError,
    RepositoryValidationError,
)
from ..schemas.auth import (
    AuthenticatedUserContext,
    DepartmentMembershipSummary,
    VerifiedTokenClaims,
)
from ..schemas.identity import (
    DepartmentRole,
    PlatformRole,
    PreferredLanguage,
)
from .exceptions import ServiceDataIntegrityError, ServiceUnavailableError


class AuthenticationService:
    """Authenticate verified Supabase subjects against application identity records."""

    def __init__(
        self,
        jwt_verifier: SupabaseJwtVerifier,
        identity_repository: IdentityRepository,
    ) -> None:
        self._jwt_verifier = jwt_verifier
        self._identity_repository = identity_repository

    def verify_bearer_token(self, token: str) -> VerifiedTokenClaims:
        return self._jwt_verifier.verify_access_token(token)

    def resolve_user_context(
        self,
        claims: VerifiedTokenClaims,
    ) -> AuthenticatedUserContext:
        try:
            loaded = self._identity_repository.get_profile_with_active_memberships(
                claims.subject
            )
        except RepositoryValidationError as exc:
            raise ServiceDataIntegrityError(
                "Authenticated user identifier is invalid."
            ) from exc
        except RepositoryUnavailableError as exc:
            raise ServiceUnavailableError(
                "The identity service is currently unavailable."
            ) from exc
        except RepositoryIntegrityError as exc:
            raise ServiceDataIntegrityError(
                "Authenticated user record failed integrity validation."
            ) from exc
        except SQLAlchemyError as exc:
            if isinstance(
                exc,
                (
                    OperationalError,
                    InterfaceError,
                    TimeoutError,
                    DisconnectionError,
                ),
            ) or (
                isinstance(exc, DBAPIError)
                and getattr(exc, "connection_invalidated", False)
            ):
                raise ServiceUnavailableError(
                    "The identity service is currently unavailable."
                ) from exc
            if isinstance(exc, (IntegrityError, DataError)):
                raise ServiceDataIntegrityError(
                    "Authenticated user record failed integrity validation."
                ) from exc
            raise

        if loaded is None:
            raise AuthorizationError("Authenticated user profile is missing.")

        profile, memberships = loaded
        if not profile.is_active:
            raise AuthorizationError("Authenticated user profile is inactive.")

        try:
            platform_role = PlatformRole(profile.platform_role)
            preferred_language = PreferredLanguage(profile.preferred_language)
        except ValueError as exc:
            raise ServiceDataIntegrityError(
                "Authenticated user profile contains an invalid role or language."
            ) from exc

        membership_summaries: list[DepartmentMembershipSummary] = []
        for membership in memberships:
            if not membership.is_active:
                continue
            try:
                department_role = DepartmentRole(membership.department_role)
            except ValueError as exc:
                raise ServiceDataIntegrityError(
                    "Authenticated department membership contains an invalid role."
                ) from exc
            membership_summaries.append(
                DepartmentMembershipSummary(
                    department_id=membership.department_id,
                    department_role=department_role,
                )
            )

        if platform_role == PlatformRole.CITIZEN and membership_summaries:
            raise AuthorizationError(
                "Citizen profile cannot hold active department memberships."
            )

        return AuthenticatedUserContext(
            user_id=profile.id,
            display_name=profile.display_name,
            platform_role=platform_role,
            preferred_language=preferred_language,
            taluka_name=profile.taluka_name,
            is_active=True,
            department_memberships=tuple(membership_summaries),
            session_id=claims.session_id,
        )

    def authenticate(self, token: str) -> AuthenticatedUserContext:
        claims = self.verify_bearer_token(token)
        return self.resolve_user_context(claims)
