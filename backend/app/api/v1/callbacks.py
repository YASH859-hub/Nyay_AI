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


@router.post(
    "/n8n",
    status_code=status.HTTP_200_OK,
    response_model=N8NCallbackAckResponse,
    responses={
        401: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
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
) -> N8NCallbackAckResponse:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    raw_body = await request.body()
    with open_writable_session() as session:
        service = build_service(session)
        return service.process_raw_callback(raw_body)
