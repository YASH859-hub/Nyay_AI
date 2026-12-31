from __future__ import annotations

import uuid

from pydantic import ValidationError
import pytest

from backend.app.schemas.grievance import CitizenGrievanceDetail, StaffGrievanceDetail
from backend.app.schemas.grievance_feedback import (
    GrievanceConfirmResolutionRequest,
    GrievanceDisputeResolutionRequest,
    GrievanceReopenRequest,
)
from backend.app.schemas.grievance_workflow import DepartmentWorkloadSummary


def test_feedback_request_schemas_and_strict_validation():
    res_id = uuid.uuid4()

    # Valid confirmations (EN / MR / HI + optional rating boundaries 1 & 5)
    c1 = GrievanceConfirmResolutionRequest(
        resolution_id=res_id,
        expected_version=4,
        rating=1,
        comment="  काम वेळेत पूर्ण झाले आहे.  ",
    )
    c5 = GrievanceConfirmResolutionRequest(
        resolution_id=res_id,
        expected_version=4,
        rating=5,
        comment="समस्या का समाधान पूर्णतः हो गया।\nधन्यवाद",
    )
    c_min = GrievanceConfirmResolutionRequest(resolution_id=res_id, expected_version=1)
    assert c1.rating == 1 and c1.comment == "काम वेळेत पूर्ण झाले आहे."
    assert c5.rating == 5 and "\n" in (c5.comment or "")
    assert c_min.rating is None and c_min.comment is None
    assert "काम वेळेत" not in repr(c1)

    # Reject invalid ratings (0, 6, bool, float, string)
    for bad_rating in (0, 6, True, False, 4.5, "5"):
        with pytest.raises(ValidationError):
            GrievanceConfirmResolutionRequest(
                resolution_id=res_id,
                expected_version=4,
                rating=bad_rating,  # type: ignore[arg-type]
            )

    # Reject invalid comment length or control chars
    with pytest.raises(ValidationError):
        GrievanceConfirmResolutionRequest(
            resolution_id=res_id,
            expected_version=4,
            comment="a" * 1001,
        )
    with pytest.raises(ValidationError):
        GrievanceConfirmResolutionRequest(
            resolution_id=res_id,
            expected_version=4,
            comment="bad\x00comment",
        )

    # Reject extra unexpected JSON fields
    with pytest.raises(ValidationError):
        GrievanceConfirmResolutionRequest.model_validate(
            {
                "resolution_id": str(res_id),
                "expected_version": 4,
                "citizen_id": str(uuid.uuid4()),
            }
        )

    # Reject invalid version including booleans
    for bad_ver in (0, -1, True):
        with pytest.raises(ValidationError):
            GrievanceDisputeResolutionRequest(
                resolution_id=res_id,
                expected_version=bad_ver,  # type: ignore[arg-type]
                reason="Valid mandatory dispute reason text.",
            )

    # Dispute & Reopen mandatory reason checks (blank, < 10 chars, > 2000 chars, control chars, Unicode)
    for req_cls in (GrievanceDisputeResolutionRequest, GrievanceReopenRequest):
        valid_mr = req_cls(
            resolution_id=res_id,
            expected_version=4,
            reason="  रस्त्यावरील खड्डे अजूनही तसेच आहेत, त्वरित दुरुस्ती करा.  ",
        )
        assert valid_mr.reason.startswith("रस्त्यावरील")
        assert "खड्डे" not in repr(valid_mr)

        for bad_reason in ("", "   \n  ", "Too short", "x" * 2001, "Bad\x07reason text"):
            with pytest.raises(ValidationError):
                req_cls(resolution_id=res_id, expected_version=4, reason=bad_reason)

        with pytest.raises(ValidationError):
            req_cls.model_validate(
                {
                    "resolution_id": str(res_id),
                    "expected_version": 4,
                    "reason": "Valid reason long enough here",
                    "extra_field": "unexpected",
                }
            )

    # Ensure backward-compatible defaults on extended detail/workload models
    assert "available_actions" in CitizenGrievanceDetail.model_fields
    assert "latest_reopening" in StaffGrievanceDetail.model_fields
    assert "reopened_count" in DepartmentWorkloadSummary.model_fields
    assert "closed_count" in DepartmentWorkloadSummary.model_fields
