"""Authenticated machine-to-machine n8n webhook callback endpoint."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...repositories.notification import NotificationRepository
from ...schemas.api import ApiErrorResponse
from ...schemas.notification import N8NCallbackAckResponse
from ...services.exceptions import GrievanceApplicationError, ServiceValidationError
from ...services.notification_callbacks import NotificationCallbackService
from ..dependencies import get_writable_session_opener, reject_detail_query

router = APIRouter(prefix="/callbacks", tags=["Callbacks"])


def _build_callback_service(session: Session) -> NotificationCallbackService:
    return NotificationCallbackService(
        NotificationRepository(session),
        settings=get_settings(),
    )


def get_callback_service_builder() -> Callable[[Session], NotificationCallbackService]:
    return _build_callback_service


def get_callback_max_bytes() -> int:
    return get_settings().notification_callback_max_bytes


async def _read_bounded_callback_body(request: Request, max_bytes: int) -> bytes:
    """Enforce bounded request body limits BEFORE opening a database session."""
    raw_content_length = request.headers.get("content-length")
    if raw_content_length is not None:
        try:
            declared_length = int(raw_content_length)
        except ValueError:
            raise ServiceValidationError("Invalid Content-Length header.") from None
        if declared_length < 0:
            raise ServiceValidationError("Invalid Content-Length header.")
        if declared_length > max_bytes:
            raise GrievanceApplicationError(
                "Callback request exceeds maximum allowed size.",
                status_code=413,
                error_code="PAYLOAD_TOO_LARGE",
            )

    chunks: list[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise GrievanceApplicationError(
                "Callback request exceeds maximum allowed size.",
                status_code=413,
                error_code="PAYLOAD_TOO_LARGE",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "/n8n",
    status_code=status.HTTP_200_OK,
    response_model=N8NCallbackAckResponse,
    responses={
        401: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        409: {"model": ApiErrorResponse},
        413: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
    summary="Receive HMAC-signed n8n delivery callback confirmation",
    description=(
        "Verifies an HMAC-SHA256 signed callback envelope from n8n/simulator using "
        "N8N_CALLBACK_SECRET and a 5-minute timestamp freshness window, applying "
        "monotonic idempotent delivery status updates in app.notification_deliveries."
    ),
    operation_id="receiveN8nDeliveryCallback",
)
async def receive_n8n_callback(
    request: Request,
    response: Response,
    _: Annotated[None, Depends(reject_detail_query)],
    open_writable_session: Annotated[
        Callable[[], AbstractContextManager[Session]],
        Depends(get_writable_session_opener),
    ],
    build_service: Annotated[
        Callable[[Session], NotificationCallbackService],
        Depends(get_callback_service_builder),
    ],
    max_bytes: Annotated[int, Depends(get_callback_max_bytes)],
) -> N8NCallbackAckResponse:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    raw_body = await _read_bounded_callback_body(request, max_bytes)
    with open_writable_session() as session:
        service = build_service(session)
        return service.process_raw_callback(raw_body)
