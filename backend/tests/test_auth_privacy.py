from datetime import UTC, datetime
import uuid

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


def test_repr_outputs_redact_display_names_and_metadata():
    uid = uuid.uuid4()
    now = datetime.now(UTC)

    profile_rec = ProfileRecord(
        id=uid,
        display_name="Sensitive Citizen Name",
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name="Mukhed",
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    assert "Sensitive Citizen Name" not in repr(profile_rec)

    ctx = AuthenticatedUserContext(
        user_id=uid,
        display_name="Sensitive Citizen Name",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Nanded",
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(
                department_id="D001",
                department_role=DepartmentRole.OFFICER,
            ),
        ),
    )
    assert "Sensitive Citizen Name" not in repr(ctx)

    resp = ctx.to_current_user_response()
    assert "Sensitive Citizen Name" not in repr(resp)

    claims = VerifiedTokenClaims(
        subject=uid,
        issuer="https://private-project-ref.supabase.co/auth/v1",
        audience="authenticated",
        role="authenticated",
        issued_at=now,
        expires_at=now,
    )
    assert "private-project-ref" not in repr(claims)

    membership_rec = DepartmentMembershipRecord(
        id=uuid.uuid4(),
        user_id=uid,
        department_id="D001",
        department_role=DepartmentRole.OFFICER,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    assert "OFFICER" in repr(membership_rec)
