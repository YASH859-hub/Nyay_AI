from __future__ import annotations

from collections.abc import Callable, Iterable
import threading
from typing import Annotated

from fastapi import Depends, Path, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from ..core.exceptions import AuthenticationError, DatabaseConfigurationError
from ..core.security import SupabaseJwtVerifier, create_jwt_verifier
from ..database.session import get_session_factory
from ..repositories.identity import IdentityRepository
from ..schemas.auth import AuthenticatedUserContext, VerifiedTokenClaims
from ..schemas.identity import DepartmentRole, PlatformRole
from ..services.authentication import AuthenticationService
from ..services.authorization import AuthorizationService
from .dependencies import get_reference_db

_BEARER_SCHEME = HTTPBearer(
    auto_error=False,
    scheme_name="HTTPBearer",
    description="Supabase Auth user access token (Authorization: Bearer <token>).",
)
_VERIFIER_LOCK = threading.Lock()
_VERIFIER_STATE: tuple[Settings, SupabaseJwtVerifier] | None = None


def reset_jwt_verifier_cache() -> None:
    global _VERIFIER_STATE
    with _VERIFIER_LOCK:
        _VERIFIER_STATE = None


def get_jwt_verifier() -> SupabaseJwtVerifier:
    global _VERIFIER_STATE
    settings = get_settings()
    with _VERIFIER_LOCK:
        if _VERIFIER_STATE is None or _VERIFIER_STATE[0] is not settings:
            _VERIFIER_STATE = (settings, create_jwt_verifier(settings))
        return _VERIFIER_STATE[1]


def extract_bearer_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(_BEARER_SCHEME)],
) -> str:
    if credentials is None:
        raise AuthenticationError("Authentication credentials were not provided.")
    if credentials.scheme.casefold() != "bearer":
        raise AuthenticationError("Bearer authentication scheme is required.")
    token = credentials.credentials
    if not token or token.strip() != token or any(ch.isspace() for ch in token):
        raise AuthenticationError("Authentication bearer token is invalid.")
    return token


def get_verified_token_claims(
    token: Annotated[str, Depends(extract_bearer_token)],
    verifier: Annotated[SupabaseJwtVerifier, Depends(get_jwt_verifier)],
) -> VerifiedTokenClaims:
    return verifier.verify_access_token(token)


def get_identity_repository(
    session: Annotated[Session, Depends(get_reference_db)],
) -> IdentityRepository:
    return IdentityRepository(session)


def get_authentication_service(
    verifier: Annotated[SupabaseJwtVerifier, Depends(get_jwt_verifier)],
    identity_repository: Annotated[
        IdentityRepository,
        Depends(get_identity_repository),
    ],
) -> AuthenticationService:
    return AuthenticationService(verifier, identity_repository)


def get_current_user(
    claims: Annotated[VerifiedTokenClaims, Depends(get_verified_token_claims)],
    authentication_service: Annotated[
        AuthenticationService,
        Depends(get_authentication_service),
    ],
) -> AuthenticatedUserContext:
    return authentication_service.resolve_user_context(claims)


def require_authenticated_user(
    current_user: Annotated[AuthenticatedUserContext, Depends(get_current_user)],
) -> AuthenticatedUserContext:
    return AuthorizationService.require_active(current_user)


def require_active_user(
    current_user: Annotated[AuthenticatedUserContext, Depends(get_current_user)],
) -> AuthenticatedUserContext:
    return AuthorizationService.require_active(current_user)


def require_citizen(
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
) -> AuthenticatedUserContext:
    return AuthorizationService.require_citizen(current_user)


def require_citizen_released(
    request: Request,
    verifier: Annotated[SupabaseJwtVerifier, Depends(get_jwt_verifier)],
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Security(_BEARER_SCHEME),
    ] = None,
) -> AuthenticatedUserContext:
    """Resolve and verify active citizen identity using a short-lived DB session closed before return."""
    overrides = getattr(request.app, "dependency_overrides", {}) or {}
    if get_current_user in overrides:
        current_user = overrides[get_current_user]()
        return AuthorizationService.require_citizen(
            AuthorizationService.require_active(current_user)
        )

    token = extract_bearer_token(credentials)
    if get_verified_token_claims in overrides:
        claims = overrides[get_verified_token_claims]()
    else:
        claims = verifier.verify_access_token(token)

    if get_reference_db in overrides:
        gen = overrides[get_reference_db]()
        session = next(gen)
        try:
            current_user = AuthenticationService(
                verifier, IdentityRepository(session)
            ).resolve_user_context(claims)
        finally:
            try:
                gen.close()
            except Exception:
                pass
    else:
        session = get_session_factory()()
        try:
            conn = session.connection()
            conn.execute(text("SET TRANSACTION READ ONLY"))
            read_only = conn.execute(text("SHOW transaction_read_only")).scalar_one()
            if read_only != "on":
                raise DatabaseConfigurationError(
                    "The authentication transaction could not be set read-only."
                )
            current_user = AuthenticationService(
                verifier, IdentityRepository(session)
            ).resolve_user_context(claims)
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    return AuthorizationService.require_citizen(
        AuthorizationService.require_active(current_user)
    )


def require_staff(
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
) -> AuthenticatedUserContext:
    return AuthorizationService.require_staff(current_user, allow_admin=True)


def require_admin(
    current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
) -> AuthenticatedUserContext:
    return AuthorizationService.require_admin(current_user)


def require_platform_roles(
    *allowed_roles: PlatformRole,
) -> Callable[[AuthenticatedUserContext], AuthenticatedUserContext]:
    allowed = tuple(allowed_roles)

    def _dependency(
        current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
    ) -> AuthenticatedUserContext:
        return AuthorizationService.require_platform_roles(current_user, allowed)

    return _dependency


def require_department_membership(
    department_id: str | None = None,
    *,
    allowed_roles: Iterable[DepartmentRole] | None = None,
) -> Callable[..., AuthenticatedUserContext]:
    roles = tuple(allowed_roles) if allowed_roles is not None else None

    if department_id is not None:
        fixed_department_id = department_id

        def _fixed_dependency(
            current_user: Annotated[
                AuthenticatedUserContext,
                Depends(require_active_user),
            ],
        ) -> AuthenticatedUserContext:
            return AuthorizationService.require_department_membership(
                current_user,
                fixed_department_id,
                allowed_roles=roles,
            )

        return _fixed_dependency

    def _path_dependency(
        department_id: Annotated[str, Path(min_length=1, max_length=100)],
        current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
    ) -> AuthenticatedUserContext:
        return AuthorizationService.require_department_membership(
            current_user,
            department_id,
            allowed_roles=roles,
        )

    return _path_dependency


def require_department_officer(
    department_id: str | None = None,
    *,
    allow_supervisor: bool = False,
) -> Callable[..., AuthenticatedUserContext]:
    roles = (
        (DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR)
        if allow_supervisor
        else (DepartmentRole.OFFICER,)
    )
    return require_department_membership(department_id, allowed_roles=roles)


def require_department_supervisor(
    department_id: str | None = None,
) -> Callable[..., AuthenticatedUserContext]:
    return require_department_membership(
        department_id,
        allowed_roles=(DepartmentRole.SUPERVISOR,),
    )


def require_any_department_role(
    *,
    allowed_roles: Iterable[DepartmentRole] | None = None,
) -> Callable[[AuthenticatedUserContext], AuthenticatedUserContext]:
    roles = tuple(allowed_roles) if allowed_roles is not None else None

    def _dependency(
        current_user: Annotated[AuthenticatedUserContext, Depends(require_active_user)],
    ) -> AuthenticatedUserContext:
        return AuthorizationService.require_any_department_role(
            current_user,
            allowed_roles=roles,
        )

    return _dependency
