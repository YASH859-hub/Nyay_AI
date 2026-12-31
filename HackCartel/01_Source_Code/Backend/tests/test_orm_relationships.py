from datetime import date

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from backend.app.database.base import Base
from sqlalchemy.orm import configure_mappers

from backend.app.models import Department, GrievanceCategory, HistoricalGrievance, Taluka
from scripts.verify_orm import _verify_relationship_loading


def test_relationship_cardinality_and_back_populates():
    configure_mappers()
    department = Department.__mapper__.relationships
    category = GrievanceCategory.__mapper__.relationships
    history = HistoricalGrievance.__mapper__.relationships
    taluka = Taluka.__mapper__.relationships

    assert department.categories.uselist is True
    assert department.categories.back_populates == "department"
    assert department.historical_grievances.uselist is True
    assert department.historical_grievances.back_populates == "department"

    assert category.department.uselist is False
    assert category.department.back_populates == "categories"
    assert category.historical_grievances.uselist is True
    assert category.historical_grievances.back_populates == "category_master"

    assert history.category_master.uselist is False
    assert history.category_master.back_populates == "historical_grievances"
    assert history.department.uselist is False
    assert history.department.back_populates == "historical_grievances"
    assert history.taluka.uselist is False
    assert history.taluka.back_populates == "historical_grievances"

    assert taluka.historical_grievances.uselist is True
    assert taluka.historical_grievances.back_populates == "taluka"


def test_relationships_use_raise_loading_and_no_cascades():
    configure_mappers()
    relationships = (
        Department.__mapper__.relationships,
        GrievanceCategory.__mapper__.relationships,
        HistoricalGrievance.__mapper__.relationships,
        Taluka.__mapper__.relationships,
    )
    for mapper_relationships in relationships:
        for relationship in mapper_relationships:
            assert relationship.lazy == "raise"
            assert relationship.cascade.delete is False
            assert relationship.cascade.delete_orphan is False


def test_verification_relationship_queries_project_only_safe_columns():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def attach_app_schema(connection, record):
        del record
        connection.execute("ATTACH DATABASE ':memory:' AS app")

    Base.metadata.create_all(
        engine,
        tables=[
            Department.__table__,
            GrievanceCategory.__table__,
            HistoricalGrievance.__table__,
            Taluka.__table__,
        ],
    )
    with Session(engine) as session:
        department = Department(
            department_id="D_CANARY",
            department_name="Synthetic department",
            service_scope="Synthetic scope",
            jurisdiction_type="DISTRICT",
            jurisdiction_mapping="Synthetic mapping",
            contact_email_demo="contact-canary@example.invalid",
            contact_channel="synthetic-channel",
            mock_webhook_id="webhook-canary",
            is_real_contact=False,
            notes="private contact note",
        )
        category = GrievanceCategory(
            category_id="C_CANARY",
            category="Synthetic category",
            subcategory="Synthetic subcategory",
            responsible_department_id="D_CANARY",
            responsible_department="Synthetic department",
            default_assignee="Synthetic assignee",
            sla_days=3,
            sensitive=False,
            identity_hiding=False,
            default_priority="LOW",
            auto_resolution_allowed=False,
            policy_note="Synthetic policy",
        )
        taluka = Taluka(name="Synthetic Taluka")
        grievance = HistoricalGrievance(
            grievance_id="G_CANARY",
            complaint_text="CANARY_COMPLAINT_TEXT",
            category_id="C_CANARY",
            category="Synthetic category",
            subcategory="Synthetic subcategory",
            department_id="D_CANARY",
            broad_location_taluka="Synthetic Taluka",
            broad_location_locality=None,
            submission_date=date(2026, 1, 1),
            resolution_date=None,
            status="OPEN",
            resolution_text="CANARY_RESOLUTION_TEXT",
            citizen_feedback="CANARY_CITIZEN_FEEDBACK",
            priority="LOW",
            sla_days=3,
            sensitive=False,
            identity_hiding=False,
            resolution_actor=None,
            ai_auto_closed=False,
            data_origin="SYNTHETIC_DEMO",
        )
        session.add_all((department, category, taluka, grievance))
        session.commit()

        statements = []
        assert _verify_relationship_loading(session, engine, statements)
        assert statements
        combined_sql = "\n".join(statements).lower()
        for field in (
            "complaint_text",
            "resolution_text",
            "citizen_feedback",
            "contact_email_demo",
            "contact_channel",
            "mock_webhook_id",
            "notes",
        ):
            assert field not in combined_sql
        assert "canary" not in combined_sql
