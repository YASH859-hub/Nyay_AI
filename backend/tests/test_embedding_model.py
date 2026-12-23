from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, Integer, Text, Uuid, inspect
from sqlalchemy.orm import configure_mappers

from backend.app.database.base import Base
from backend.app.models import HistoricalGrievance, HistoricalGrievanceEmbedding


def test_embedding_model_inherits_shared_base_and_table_metadata():
    assert issubclass(HistoricalGrievanceEmbedding, Base)
    table = HistoricalGrievanceEmbedding.__table__
    assert table.schema == "app"
    assert table.name == "grievance_history_embeddings"
    assert [col.name for col in table.primary_key.columns] == ["id"]


def test_embedding_model_columns_and_types():
    mapper = inspect(HistoricalGrievanceEmbedding)
    expected_columns = {
        "id",
        "grievance_id",
        "embedding",
        "embedding_model",
        "model_version",
        "preprocessing_version",
        "embedding_dimension",
        "content_hash",
        "created_at",
        "updated_at",
    }
    assert set(mapper.columns.keys()) == expected_columns
    for name in expected_columns:
        assert mapper.columns[name].nullable is False

    assert isinstance(mapper.columns.id.type, Uuid)
    assert isinstance(mapper.columns.grievance_id.type, Text)
    assert isinstance(mapper.columns.embedding.type, Vector)
    assert mapper.columns.embedding.type.dim == 768
    assert isinstance(mapper.columns.embedding_dimension.type, Integer)
    assert isinstance(mapper.columns.created_at.type, DateTime)
    assert mapper.columns.created_at.type.timezone is True
    assert isinstance(mapper.columns.updated_at.type, DateTime)
    assert mapper.columns.updated_at.type.timezone is True
    assert mapper.column_attrs.embedding.deferred is True


def test_embedding_model_foreign_key_constraints_and_indexes():
    table = HistoricalGrievanceEmbedding.__table__
    fks = list(table.columns.grievance_id.foreign_keys)
    assert len(fks) == 1
    assert fks[0].column.table.fullname == "app.mock_grievance_history"
    assert fks[0].column.name == "grievance_id"
    assert (fks[0].ondelete or "").upper() == "RESTRICT"

    unique_cols = {
        tuple(c.name for c in constraint.columns)
        for constraint in table.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert (
        "grievance_id",
        "embedding_model",
        "model_version",
        "preprocessing_version",
    ) in unique_cols

    check_sql = " ".join(
        str(c.sqltext) for c in table.constraints if hasattr(c, "sqltext")
    )
    assert "embedding_dimension = 768" in check_sql
    assert "embedding_model" in check_sql
    assert "model_version" in check_sql
    assert "preprocessing_version" in check_sql
    assert "content_hash" in check_sql

    index_names = {idx.name: [c.name for c in idx.columns] for idx in table.indexes}
    assert index_names["grievance_history_embeddings_contract_lookup_idx"] == [
        "embedding_model",
        "model_version",
        "preprocessing_version",
        "grievance_id",
    ]


def test_embedding_relationship_is_lazy_raise_and_repr_never_leaks_vector():
    configure_mappers()
    rel = HistoricalGrievanceEmbedding.__mapper__.relationships.grievance
    assert rel.lazy == "raise"
    assert rel.cascade.delete is False
    assert "embeddings" not in HistoricalGrievance.__mapper__.relationships

    entity = HistoricalGrievanceEmbedding(
        grievance_id="H0001",
        embedding=[1.0] + [0.0] * 767,
        embedding_model="intfloat/multilingual-e5-base",
        model_version="rev-1",
        preprocessing_version="v1",
        embedding_dimension=768,
        content_hash="a" * 64,
    )
    rendered = repr(entity)
    assert "H0001" in rendered
    assert "0.0, 0.0" not in rendered
    assert "aaaa" not in rendered
