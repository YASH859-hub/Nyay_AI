import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from ..core.exceptions import DatabaseConfigurationError
from ..database.health import check_database_connection

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/api/v1/health/database")
def database_health():
    try:
        check_database_connection()
    except DatabaseConfigurationError as error:
        logger.warning("Database health check unavailable (%s)", error.code)
        return JSONResponse(
            status_code=503,
            content={"status": "unhealthy", "database": "unavailable"},
        )
    except SQLAlchemyError:
        logger.warning("Database health check unavailable (connection)")
        return JSONResponse(
            status_code=503,
            content={"status": "unhealthy", "database": "unavailable"},
        )
    return {"status": "healthy", "database": "connected"}
