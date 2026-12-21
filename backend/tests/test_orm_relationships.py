from sqlalchemy.orm import configure_mappers

from backend.app.models import Department, GrievanceCategory, HistoricalGrievance, Taluka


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
