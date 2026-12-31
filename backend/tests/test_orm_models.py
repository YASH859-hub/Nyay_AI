import datetime

from sqlalchemy import Boolean, Date, Integer, Text, inspect
from sqlalchemy.orm import configure_mappers

from backend.app.database.base import Base
from backend.app.models import Department, GrievanceCategory, HistoricalGrievance, Taluka


def test_models_import_without_credentials_and_share_base():
    assert issubclass(Department, Base)
    assert issubclass(GrievanceCategory, Base)
    assert issubclass(HistoricalGrievance, Base)
    assert issubclass(Taluka, Base)


def test_model_tables_and_primary_keys():
    expected = {
        Department: ("app", "department_directory", "department_id"),
        GrievanceCategory: ("app", "grievance_category_master", "category_id"),
        HistoricalGrievance: ("app", "mock_grievance_history", "grievance_id"),
        Taluka: ("app", "talukas", "name"),
    }
    for model, (schema, table, pk) in expected.items():
        assert model.__table__.schema == schema
        assert model.__tablename__ == table
        assert [column.name for column in model.__table__.primary_key.columns] == [pk]
    assert {model.__table__.fullname for model in expected} == {
        "app.department_directory",
        "app.grievance_category_master",
        "app.mock_grievance_history",
        "app.talukas",
    }


def test_required_optional_and_column_types():
    department = inspect(Department)
    assert {"department_id", "department_name", "is_real_contact"} <= set(department.columns.keys())
    assert department.columns.department_id.nullable is False
    assert department.columns.department_name.nullable is False
    assert department.columns.contact_email_demo.nullable is True
    assert isinstance(department.columns.is_real_contact.type, Boolean)

    category = inspect(GrievanceCategory)
    assert isinstance(category.columns.sla_days.type, Integer)
    assert isinstance(category.columns.sensitive.type, Boolean)
    assert isinstance(category.columns.identity_hiding.type, Boolean)
    assert isinstance(category.columns.default_priority.type, Text)

    history = inspect(HistoricalGrievance)
    assert isinstance(history.columns.submission_date.type, Date)
    assert isinstance(history.columns.resolution_date.type, Date)
    assert history.columns.resolution_date.nullable is True
    assert history.columns.resolution_text.nullable is True
    assert isinstance(history.columns.ai_auto_closed.type, Boolean)

    assert inspect(Taluka).columns.name.nullable is False


def test_expected_columns_are_mapped_without_extra_columns():
    expected = {
        Department: {
            "department_id", "department_name", "service_scope", "jurisdiction_type",
            "jurisdiction_mapping", "contact_email_demo", "contact_channel",
            "mock_webhook_id", "is_real_contact", "notes",
        },
        GrievanceCategory: {
            "category_id", "category", "subcategory", "responsible_department_id",
            "responsible_department", "default_assignee", "sla_days", "sensitive",
            "identity_hiding", "default_priority", "auto_resolution_allowed", "policy_note",
        },
        HistoricalGrievance: {
            "grievance_id", "complaint_text", "category_id", "category", "subcategory",
            "department_id", "broad_location_taluka", "broad_location_locality",
            "submission_date", "resolution_date", "status", "resolution_text",
            "citizen_feedback", "priority", "sla_days", "sensitive", "identity_hiding",
            "resolution_actor", "ai_auto_closed", "data_origin",
        },
        Taluka: {"name"},
    }
    for model, names in expected.items():
        assert set(model.__table__.columns.keys()) == names


def test_foreign_keys_and_constraints():
    category_fks = list(inspect(GrievanceCategory).columns.responsible_department_id.foreign_keys)
    assert any(fk.column.table.fullname == "app.department_directory" for fk in category_fks)

    history = inspect(HistoricalGrievance)
    assert {fk.column.table.fullname for column in history.columns for fk in column.foreign_keys} == {
        "app.grievance_category_master",
        "app.department_directory",
        "app.talukas",
    }
    check_text = " ".join(
        str(constraint.sqltext)
        for constraint in HistoricalGrievance.__table__.constraints
        if hasattr(constraint, "sqltext")
    )
    assert "resolution_date" in check_text
    assert "data_origin" in check_text
    assert "sla_days" in check_text


def test_mappers_configure_and_sensitive_repr_is_safe():
    configure_mappers()
    history = HistoricalGrievance(
        grievance_id="GTEST",
        complaint_text="private complaint",
        resolution_text="private resolution",
        citizen_feedback="private feedback",
    )
    text = repr(history)
    assert "GTEST" in text
    assert "private" not in text
