import datetime
import math
import uuid

import pytest
from pydantic import ValidationError

from backend.app.schemas.embedding import (
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    EmbeddingContract,
    EmbeddingCreate,
    EmbeddingMetadata,
    EmbeddingSearchRequest,
    EmbeddingSearchResponse,
    EmbeddingSearchResult,
    build_canonical_passage,
    compute_content_hash,
    format_passage_input,
    format_query_input,
    normalize_embedding_text,
    validate_embedding_vector,
)


def _unit(idx: int = 0, dims: int = 768) -> list[float]:
    vec = [0.0] * dims
    vec[idx] = 1.0
    return vec


def test_valid_768_dimensional_vector_accepted():
    result = validate_embedding_vector(_unit(0, 768))
    assert len(result) == 768
    assert result[0] == 1.0


@pytest.mark.parametrize("dims", [0, 767, 769])
def test_wrong_vector_dimensions_rejected(dims):
    vec = [1.0] + [0.0] * (dims - 1) if dims > 0 else []
    with pytest.raises(ValueError):
        validate_embedding_vector(vec)


def test_zero_vector_rejected():
    with pytest.raises(ValueError, match="non-zero"):
        validate_embedding_vector([0.0] * 768)


@pytest.mark.parametrize("bad_value", [math.nan, math.inf, -math.inf])
def test_non_finite_vector_values_rejected(bad_value):
    vec = _unit()
    vec[5] = bad_value
    with pytest.raises(ValueError, match="finite"):
        validate_embedding_vector(vec)


@pytest.mark.parametrize("bad_element", ["0.5", True, None, object()])
def test_invalid_numeric_vector_element_rejected(bad_element):
    vec: list = _unit()
    vec[3] = bad_element
    with pytest.raises(ValueError, match="numeric"):
        validate_embedding_vector(vec)


@pytest.mark.parametrize("scale", [2.0, 0.5])
def test_unnormalized_vector_rejected_when_normalization_required(scale):
    vec = [scale] + [0.0] * 767
    with pytest.raises(ValueError, match="normalized"):
        validate_embedding_vector(vec, require_normalized=True)


def test_model_contract_validation():
    contract = EmbeddingContract(
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version="e5-rev-2026-01",
        preprocessing_version=DEFAULT_PREPROCESSING_VERSION,
        embedding_dimension=768,
    )
    assert contract.embedding_dimension == 768

    with pytest.raises(ValidationError):
        EmbeddingContract(model_version="   ")

    with pytest.raises(ValidationError):
        EmbeddingContract(
            embedding_model="sentence-transformers/all-MiniLM-L6-v2",
            model_version="v1",
        )

    with pytest.raises(ValidationError):
        EmbeddingContract(
            model_version="v1",
            preprocessing_version="v99",
        )

    with pytest.raises(ValidationError):
        EmbeddingContract(
            model_version="v1",
            embedding_dimension=384,
        )


def test_content_hash_determinism_and_indic_script_preservation():
    marathi = "  पाणी   पुरवठा बंद आहे  "
    hindi = "पानी की समस्या है"
    assert normalize_embedding_text(marathi) == "पाणी पुरवठा बंद आहे"
    assert normalize_embedding_text(hindi) == "पानी की समस्या है"

    p1 = build_canonical_passage(marathi)
    p2 = format_passage_input("पाणी पुरवठा बंद आहे")
    assert p1 == p2 == "passage: पाणी पुरवठा बंद आहे"
    assert format_query_input(hindi) == "query: पानी की समस्या है"

    digest1 = compute_content_hash(p1)
    digest2 = compute_content_hash(p2)
    assert digest1 == digest2
    assert len(digest1) == 64

    changed = build_canonical_passage("पाणी पुरवठा तीन दिवसांपासून बंद आहे")
    assert compute_content_hash(changed) != digest1


def test_search_request_defaults_and_bounds():
    req = EmbeddingSearchRequest(
        query_embedding=_unit(),
        model_version="rev-1",
    )
    assert req.top_k == 5
    assert req.completed_only is True

    for invalid_k in (0, -1, 21, True):
        with pytest.raises(ValidationError):
            EmbeddingSearchRequest(
                query_embedding=_unit(),
                model_version="rev-1",
                top_k=invalid_k,
            )

    for invalid_sim in (-1.01, 1.01, math.nan, math.inf, True):
        with pytest.raises(ValidationError):
            EmbeddingSearchRequest(
                query_embedding=_unit(),
                model_version="rev-1",
                min_similarity=invalid_sim,
            )

    # Negative cosine similarity in [-1.0, 1.0] is valid.
    neg_req = EmbeddingSearchRequest(
        query_embedding=_unit(),
        model_version="rev-1",
        min_similarity=-0.5,
    )
    assert neg_req.min_similarity == -0.5

    # Reject datetime for date-only fields.
    with pytest.raises(ValidationError):
        EmbeddingSearchRequest(
            query_embedding=_unit(),
            model_version="rev-1",
            submission_date_from=datetime.datetime(2026, 1, 1, 12, 0),
        )


def test_raw_vectors_are_excluded_from_serialization_and_repr():
    vec = [0.6, 0.8] + [0.0] * 766
    create = EmbeddingCreate(
        grievance_id="H0001",
        embedding=vec,
        model_version="rev-1",
        content_hash="a" * 64,
    )
    assert "embedding" not in create.model_dump()
    assert "0.6" not in create.model_dump_json()
    assert "0.6" not in repr(create)

    req = EmbeddingSearchRequest(
        query_embedding=vec,
        model_version="rev-1",
    )
    assert "query_embedding" not in req.model_dump()
    assert "0.6" not in req.model_dump_json()
    assert "0.6" not in repr(req)

    meta = EmbeddingMetadata(
        id=uuid.uuid4(),
        grievance_id="H0001",
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version="rev-1",
        preprocessing_version="v1",
        embedding_dimension=768,
        content_hash="a" * 64,
        created_at=datetime.datetime.now(datetime.timezone.utc),
        updated_at=datetime.datetime.now(datetime.timezone.utc),
    )
    assert "embedding" not in meta.model_dump()

    res = EmbeddingSearchResult(
        grievance_id="H0001",
        category_id="C001",
        category="Water",
        subcategory="Supply",
        department_id="D001",
        taluka="Nanded",
        similarity_score=0.8,
        cosine_distance=0.2,
        submission_date=datetime.date(2026, 1, 1),
        resolution_date=datetime.date(2026, 1, 4),
        resolution_days=3,
        sla_days=5,
        resolution_status="COMPLETED",
        priority="MEDIUM",
        has_resolution_evidence=True,
        evidence_reference="history:H0001",
    )
    resp = EmbeddingSearchResponse(
        items=(res,),
        returned_count=1,
        requested_top_k=5,
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        model_version="rev-1",
        preprocessing_version="v1",
        completed_only=True,
    )
    assert "embedding" not in resp.model_dump()
    assert "embedding" not in resp.items[0].model_dump()
    assert "0.6" not in resp.model_dump_json()
