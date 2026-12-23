from datetime import UTC, datetime
import logging
import uuid

from pydantic import BaseModel

from backend.app.models import DepartmentMembership, Profile
from backend.app.schemas.auth import (
    AuthenticatedUserContext,
    CurrentUserResponse,
    DepartmentMembershipSummary,
    VerifiedTokenClaims,
)
from backend.app.schemas.identity import (
    DepartmentMembershipRecord,
    DepartmentRole,
    PlatformRole,
    PreferredLanguage,
    ProfileRecord,
)

CANARY_USER_UUID = uuid.UUID("11111111-2222-3333-4444-555555555555")
CANARY_SESSION_UUID = uuid.UUID("66666666-7777-8888-9999-aaaaaaaaaaaa")
CANARY_RECORD_UUID = uuid.UUID("bbbbbbbb-cccc-dddd-eeee-ffffffffffff")
CANARY_DISPLAY_NAME = "Canary Citizen FullName"
CANARY_TALUKA_NAME = "CanaryTalukaSecret"
CANARY_DEPARTMENT_ID = "DEPT_CANARY_42"
CANARY_ISSUER = "https://canary-project-ref.supabase.co/auth/v1"


def _build_canary_models():
    now = datetime.now(UTC)
    claims = VerifiedTokenClaims(
        subject=CANARY_USER_UUID,
        issuer=CANARY_ISSUER,
        audience="authenticated",
        role="authenticated",
        issued_at=now,
        expires_at=now,
        session_id=CANARY_SESSION_UUID,
        aal="aal1",
    )
    membership_summary = DepartmentMembershipSummary(
        department_id=CANARY_DEPARTMENT_ID,
        department_role=DepartmentRole.OFFICER,
    )
    ctx = AuthenticatedUserContext(
        user_id=CANARY_USER_UUID,
        display_name=CANARY_DISPLAY_NAME,
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name=CANARY_TALUKA_NAME,
        is_active=True,
        department_memberships=(membership_summary,),
        session_id=CANARY_SESSION_UUID,
    )
    resp = ctx.to_current_user_response()
    return claims, membership_summary, ctx, resp


def _all_canaries() -> tuple[str, ...]:
    return (
        str(CANARY_USER_UUID),
        str(CANARY_SESSION_UUID),
        str(CANARY_RECORD_UUID),
        CANARY_DISPLAY_NAME,
        CANARY_TALUKA_NAME,
        CANARY_DEPARTMENT_ID,
        "canary-project-ref",
    )


def test_identity_models_and_schemas_do_not_expose_secrets_or_pii_fields():
    profile_cols = set(Profile.__table__.columns.keys())
    membership_cols = set(DepartmentMembership.__table__.columns.keys())
    assert "email" not in profile_cols
    assert "phone" not in profile_cols
    assert "encrypted_password" not in profile_cols
    assert "user_metadata" not in profile_cols
    assert "raw_app_meta_data" not in profile_cols
    assert "email" not in membership_cols

    response_fields = set(CurrentUserResponse.model_fields.keys())
    assert response_fields == {
        "user_id",
        "display_name",
        "platform_role",
        "preferred_language",
        "taluka_name",
        "is_active",
        "department_memberships",
    }


def test_auth_schema_repr_and_str_and_format_redact_identity_canaries():
    # PRIV-REG-01..07 & PRIV-REG-15
    claims, membership_summary, ctx, resp = _build_canary_models()
    now = datetime.now(UTC)
    profile_rec = ProfileRecord(
        id=CANARY_RECORD_UUID,
        display_name=CANARY_DISPLAY_NAME,
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name=CANARY_TALUKA_NAME,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    membership_rec = DepartmentMembershipRecord(
        id=CANARY_RECORD_UUID,
        user_id=CANARY_USER_UUID,
        department_id=CANARY_DEPARTMENT_ID,
        department_role=DepartmentRole.OFFICER,
        is_active=True,
        created_at=now,
        updated_at=now,
    )

    for obj in (claims, membership_summary, ctx, resp, profile_rec, membership_rec):
        formatted = [
            repr(obj),
            str(obj),
            f"{obj}",
            f"{obj!r}",
            "%s" % obj,
            "%r" % obj,
        ]
        for text in formatted:
            for canary in _all_canaries():
                assert canary not in text

    assert "role='authenticated'" in repr(claims)
    assert "platform_role='STAFF'" in str(ctx)
    assert "platform_role='STAFF'" in repr(resp)
    assert "department_role='OFFICER'" in str(membership_summary)


def test_logging_collections_nested_models_and_exceptions_preserve_redaction(caplog):
    # PRIV-REG-08..11
    claims, membership_summary, ctx, resp = _build_canary_models()

    class _NestedDiagnosticEnvelope(BaseModel):
        claims: VerifiedTokenClaims
        context: AuthenticatedUserContext
        response: CurrentUserResponse
        memberships: tuple[DepartmentMembershipSummary, ...]

    envelope = _NestedDiagnosticEnvelope(
        claims=claims,
        context=ctx,
        response=resp,
        memberships=(membership_summary,),
    )
    collection = [claims, ctx, resp, {"nested": (claims, ctx, resp)}]
    diag_exc = RuntimeError("Diagnostic failure", claims, ctx, resp)

    logger = logging.getLogger("nyay.tests.auth.privacy")
    with caplog.at_level(logging.INFO, logger=logger.name):
        logger.info("Claims=%s Context=%r Response=%s", claims, ctx, resp)
        logger.info("Nested=%s", envelope)

    rendered_surfaces = [
        repr(collection),
        str(collection),
        repr(envelope),
        str(envelope),
        str(diag_exc),
        repr(diag_exc),
        caplog.text,
    ]
    for surface in rendered_surfaces:
        for canary in _all_canaries():
            assert canary not in surface


def test_authorized_json_serialization_preserves_user_id_and_values_after_redaction():
    # PRIV-REG-12, PRIV-REG-13, PRIV-REG-14, PRIV-REG-17
    claims, _, ctx, resp = _build_canary_models()
    _ = (repr(claims), str(claims), repr(ctx), str(ctx), repr(resp), str(resp))

    dumped = resp.model_dump(mode="json")
    assert dumped == {
        "user_id": str(CANARY_USER_UUID),
        "display_name": CANARY_DISPLAY_NAME,
        "platform_role": "STAFF",
        "preferred_language": "en",
        "taluka_name": CANARY_TALUKA_NAME,
        "is_active": True,
        "department_memberships": [
            {
                "department_id": CANARY_DEPARTMENT_ID,
                "department_role": "OFFICER",
            }
        ],
    }
    for forbidden in ("session_id", "access_token", "refresh_token", "issuer", "aal"):
        assert forbidden not in dumped

    assert ctx.user_id == CANARY_USER_UUID
    assert ctx.has_department_role(CANARY_DEPARTMENT_ID)
