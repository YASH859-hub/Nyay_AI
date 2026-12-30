from fastapi import APIRouter

from .admin import router as admin_router
from .ai import router as ai_router
from .auth import router as auth_router
from .callbacks import router as callbacks_router
from .categories import router as categories_router
from .department_tasks import grievance_tasks_router, tasks_router
from .departments import router as departments_router
from .evidence import (
    attachment_evidence_router,
    grievance_evidence_router,
    staff_evidence_router,
)
from .followups import (
    citizen_followups_router,
    grievance_followups_router,
    staff_followups_router,
)
from .grievance_feedback import router as grievance_feedback_router
from .grievance_workflow import department_workflow_router, staff_workflow_router
from .grievances import router as grievances_router
from .hotspots import hotspots_router
from .location import router as location_router
from .policies import (
    admin_policies_router,
    grievance_policy_router,
    policies_router,
)
from .profiles import router as profiles_router
from .staff_grievances import router as staff_grievances_router
from .staff_notifications import router as staff_notifications_router
from .talukas import router as talukas_router

router = APIRouter()
router.include_router(admin_router)
router.include_router(ai_router)
router.include_router(auth_router)
router.include_router(callbacks_router)
router.include_router(attachment_evidence_router)
router.include_router(categories_router)
router.include_router(grievance_tasks_router)
router.include_router(tasks_router)
router.include_router(departments_router)
router.include_router(department_workflow_router)
router.include_router(grievance_evidence_router)
router.include_router(grievance_feedback_router)
router.include_router(citizen_followups_router)
router.include_router(grievance_followups_router)
router.include_router(grievances_router)
router.include_router(hotspots_router)
router.include_router(location_router)
router.include_router(policies_router)
router.include_router(grievance_policy_router)
router.include_router(admin_policies_router)
router.include_router(profiles_router)
router.include_router(staff_evidence_router)
router.include_router(staff_followups_router)
router.include_router(staff_grievances_router)
router.include_router(staff_notifications_router)
router.include_router(staff_workflow_router)
router.include_router(talukas_router)
