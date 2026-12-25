from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Literal

from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, Float, bindparam, func, literal_column, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..models import GrievanceCategory, HistoricalGrievance, HistoricalGrievanceEmbedding
from ..schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    MAX_EMBEDDING_BATCH_SIZE,
    EmbeddingBatchResult,
    EmbeddingContract,
    EmbeddingCoverage,
    EmbeddingCreate,
    EmbeddingIngestionCandidate,
    EmbeddingMetadata,
    EmbeddingSearchRequest,
    EmbeddingSearchResult,
    AuthoritativeEmbeddingSource,
    build_canonical_passage,
    compute_content_hash,
    sanitize_grievance_text,
)
from ._support import one_or_none, require_text, row_one, rows_all, scalar
from .pagination import (
    MAX_PAGE_SIZE,
    RepositoryDatabaseError,
    RepositoryValidationError,
)
from .taluka import TalukaRepository

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _eligible_history_conditions() -> tuple:
    """Enforce authoritative category and historical privacy flags."""
    return (
        GrievanceCategory.sensitive.is_(False),
        GrievanceCategory.identity_hiding.is_(False),
        HistoricalGrievance.sensitive.is_(False),
        HistoricalGrievance.identity_hiding.is_(False),
    )


def _validate_window(limit: int, offset: int) -> tuple[int, int]:
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
        raise RepositoryValidationError(
            f"limit must be an integer between 1 and {MAX_PAGE_SIZE}."
        )
    if type(offset) is not int or offset < 0:
        raise RepositoryValidationError("offset must be a non-negative integer.")
    return limit, offset


def _metadata_from_row(row) -> EmbeddingMetadata:
    return EmbeddingMetadata(
        id=row.id,
        grievance_id=row.grievance_id,
        embedding_model=row.embedding_model,
        model_version=row.model_version,
        preprocessing_version=row.preprocessing_version,
        embedding_dimension=row.embedding_dimension,
        content_hash=row.content_hash,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class HistoricalEmbeddingRepository:
    """PostgreSQL + pgvector storage and privacy-filtered retrieval repository."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._vector_operator_schema: str | None = None
        self._vector_in_search_path: bool | None = None

    def _resolve_vector_operator(self) -> tuple[str | None, bool]:
        """Inspect pgvector extension placement for safe operator resolution."""
        if self._vector_in_search_path is not None:
            return self._vector_operator_schema, self._vector_in_search_path

        # Offline unit tests may pass lightweight fake sessions without get_bind().
        get_bind = getattr(self._session, "get_bind", None)
        if not callable(get_bind):
            self._vector_operator_schema = None
            self._vector_in_search_path = True
            return None, True

        try:
            with self._session.no_autoflush:
                row = self._session.execute(
                    text("""
                        SELECT n.nspname AS ext_schema,
                               n.nspname = ANY (pg_catalog.current_schemas(false)) AS in_search_path
                        FROM pg_catalog.pg_extension e
                        JOIN pg_catalog.pg_namespace n
                          ON n.oid = e.extnamespace
                        WHERE e.extname = 'vector'
                    """)
                ).one_or_none()
        except SQLAlchemyError:
            raise RepositoryDatabaseError(
                "Unable to inspect vector extension configuration."
            ) from None

        if row is None:
            raise RepositoryDatabaseError("pgvector extension is not installed.")

        ext_schema = str(row.ext_schema)
        if not _IDENTIFIER_RE.fullmatch(ext_schema):
            raise RepositoryDatabaseError("Invalid vector extension schema name.")

        self._vector_operator_schema = ext_schema
        self._vector_in_search_path = bool(row.in_search_path)
        return self._vector_operator_schema, self._vector_in_search_path

    def _cosine_distance_expr(self, query_embedding: tuple[float, ...]):
        ext_schema, in_search_path = self._resolve_vector_operator()
        vector_param = bindparam(
            "query_embedding",
            list(query_embedding),
            type_=Vector(DEFAULT_EMBEDDING_DIMENSION),
        )
        if in_search_path or ext_schema is None:
            return HistoricalGrievanceEmbedding.embedding.cosine_distance(vector_param)
        return HistoricalGrievanceEmbedding.embedding.op(
            f"OPERATOR({ext_schema}.<=>)",
            return_type=Float,
        )(vector_param)

    def _embedding_changed_expr(self, excluded_embedding):
        ext_schema, in_search_path = self._resolve_vector_operator()
        if in_search_path or ext_schema is None:
            return HistoricalGrievanceEmbedding.embedding.is_distinct_from(
                excluded_embedding
            )
        return HistoricalGrievanceEmbedding.embedding.op(
            f"OPERATOR({ext_schema}.<>)",
            return_type=Boolean,
        )(excluded_embedding)

    def _contract_filters(self, contract: EmbeddingContract) -> tuple:
        return (
            HistoricalGrievanceEmbedding.embedding_model == contract.embedding_model,
            HistoricalGrievanceEmbedding.model_version == contract.model_version,
            HistoricalGrievanceEmbedding.preprocessing_version
            == contract.preprocessing_version,
            HistoricalGrievanceEmbedding.embedding_dimension
            == contract.embedding_dimension,
        )

    def get_metadata_by_grievance_id(
        self,
        grievance_id: str,
        contract: EmbeddingContract,
    ) -> EmbeddingMetadata | None:
        grievance_id = require_text(grievance_id, "grievance_id")
        statement = (
            select(
                HistoricalGrievanceEmbedding.id,
                HistoricalGrievanceEmbedding.grievance_id,
                HistoricalGrievanceEmbedding.embedding_model,
                HistoricalGrievanceEmbedding.model_version,
                HistoricalGrievanceEmbedding.preprocessing_version,
                HistoricalGrievanceEmbedding.embedding_dimension,
                HistoricalGrievanceEmbedding.content_hash,
                HistoricalGrievanceEmbedding.created_at,
                HistoricalGrievanceEmbedding.updated_at,
            )
            .join(
                HistoricalGrievance,
                HistoricalGrievance.grievance_id
                == HistoricalGrievanceEmbedding.grievance_id,
            )
            .join(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .where(
                HistoricalGrievanceEmbedding.grievance_id == grievance_id,
                *self._contract_filters(contract),
                *_eligible_history_conditions(),
            )
        )
        rows = rows_all(self._session, statement.limit(1))
        return _metadata_from_row(rows[0]) if rows else None

    def embedding_exists(
        self,
        grievance_id: str,
        contract: EmbeddingContract,
    ) -> bool:
        grievance_id = require_text(grievance_id, "grievance_id")
        statement = select(
            select(HistoricalGrievanceEmbedding.id)
            .join(
                HistoricalGrievance,
                HistoricalGrievance.grievance_id
                == HistoricalGrievanceEmbedding.grievance_id,
            )
            .join(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .where(
                HistoricalGrievanceEmbedding.grievance_id == grievance_id,
                *self._contract_filters(contract),
                *_eligible_history_conditions(),
            )
            .exists()
        )
        return bool(scalar(self._session, statement))

    def get_missing_embedding_candidates(
        self,
        contract: EmbeddingContract,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[EmbeddingIngestionCandidate, ...]:
        limit, offset = _validate_window(limit, offset)
        statement = (
            select(
                HistoricalGrievance.grievance_id,
                HistoricalGrievance.category_id,
                HistoricalGrievance.department_id,
                HistoricalGrievance.broad_location_taluka,
                HistoricalGrievance.submission_date,
                HistoricalGrievance.resolution_date,
                HistoricalGrievance.complaint_text,
            )
            .join(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .outerjoin(
                HistoricalGrievanceEmbedding,
                (
                    HistoricalGrievanceEmbedding.grievance_id
                    == HistoricalGrievance.grievance_id
                )
                & (
                    HistoricalGrievanceEmbedding.embedding_model
                    == contract.embedding_model
                )
                & (
                    HistoricalGrievanceEmbedding.model_version
                    == contract.model_version
                )
                & (
                    HistoricalGrievanceEmbedding.preprocessing_version
                    == contract.preprocessing_version
                ),
            )
            .where(
                *_eligible_history_conditions(),
                HistoricalGrievanceEmbedding.id.is_(None),
            )
            .order_by(
                HistoricalGrievance.submission_date.desc(),
                HistoricalGrievance.grievance_id.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
        rows = rows_all(self._session, statement)
        candidates: list[EmbeddingIngestionCandidate] = []
        for row in rows:
            sanitized = sanitize_grievance_text(row.complaint_text)
            passage = build_canonical_passage(
                sanitized,
                sanitize=False,
                preprocessing_version=contract.preprocessing_version,
            )
            content_hash = compute_content_hash(passage)
            candidates.append(
                EmbeddingIngestionCandidate(
                    grievance_id=row.grievance_id,
                    category_id=row.category_id,
                    department_id=row.department_id,
                    taluka=row.broad_location_taluka,
                    submission_date=row.submission_date,
                    resolution_date=row.resolution_date,
                    sanitized_complaint_text=sanitized,
                    canonical_passage=passage,
                    content_hash=content_hash,
                    existing_content_hash=None,
                    is_stale=False,
                )
            )
        return tuple(candidates)

    def scan_stale_embedding_candidates(
        self,
        contract: EmbeddingContract,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[tuple[EmbeddingIngestionCandidate, ...], int]:
        """Inspect a bounded window of embedded eligible grievances for content-hash drift.

        Returns ``(stale_candidates, scanned_row_count)`` so callers paginate on the
        number of underlying rows inspected rather than the number of stale rows returned.
        """
        limit, offset = _validate_window(limit, offset)
        statement = (
            select(
                HistoricalGrievance.grievance_id,
                HistoricalGrievance.category_id,
                HistoricalGrievance.department_id,
                HistoricalGrievance.broad_location_taluka,
                HistoricalGrievance.submission_date,
                HistoricalGrievance.resolution_date,
                HistoricalGrievance.complaint_text,
                HistoricalGrievanceEmbedding.content_hash,
            )
            .join(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .join(
                HistoricalGrievanceEmbedding,
                HistoricalGrievanceEmbedding.grievance_id
                == HistoricalGrievance.grievance_id,
            )
            .where(
                *_eligible_history_conditions(),
                *self._contract_filters(contract),
            )
            .order_by(HistoricalGrievance.grievance_id.asc())
            .limit(limit)
            .offset(offset)
        )
        rows = rows_all(self._session, statement)
        stale: list[EmbeddingIngestionCandidate] = []
        for row in rows:
            sanitized = sanitize_grievance_text(row.complaint_text)
            passage = build_canonical_passage(
                sanitized,
                sanitize=False,
                preprocessing_version=contract.preprocessing_version,
            )
            expected_hash = compute_content_hash(passage)
            if expected_hash != row.content_hash:
                stale.append(
                    EmbeddingIngestionCandidate(
                        grievance_id=row.grievance_id,
                        category_id=row.category_id,
                        department_id=row.department_id,
                        taluka=row.broad_location_taluka,
                        submission_date=row.submission_date,
                        resolution_date=row.resolution_date,
                        sanitized_complaint_text=sanitized,
                        canonical_passage=passage,
                        content_hash=expected_hash,
                        existing_content_hash=row.content_hash,
                        is_stale=True,
                    )
                )
        return tuple(stale), len(rows)

    def get_stale_embedding_candidates(
        self,
        contract: EmbeddingContract,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[EmbeddingIngestionCandidate, ...]:
        """Inspect a bounded window of embedded eligible grievances for content-hash drift."""
        stale, _ = self.scan_stale_embedding_candidates(contract, limit=limit, offset=offset)
        return stale

    def get_authoritative_embedding_sources(
        self,
        grievance_ids: Sequence[str],
        contract: EmbeddingContract,
    ) -> dict[str, AuthoritativeEmbeddingSource]:
        """Fetch authoritative privacy, completion, and content-hash metadata by ID.

        Covers existing, missing, stale, fresh, and ineligible IDs in one bounded query.
        Never returns raw complaint text, raw resolution text, or vectors.
        """
        if not grievance_ids:
            return {}
        unique_ids = tuple(dict.fromkeys(require_text(gid, "grievance_id") for gid in grievance_ids))
        if len(unique_ids) > MAX_EMBEDDING_BATCH_SIZE:
            raise RepositoryValidationError(
                f"Authoritative lookup batch size must not exceed {MAX_EMBEDDING_BATCH_SIZE}."
            )

        statement = (
            select(
                HistoricalGrievance.grievance_id,
                HistoricalGrievance.category_id,
                HistoricalGrievance.department_id,
                HistoricalGrievance.broad_location_taluka,
                HistoricalGrievance.submission_date,
                HistoricalGrievance.resolution_date,
                HistoricalGrievance.resolution_text,
                HistoricalGrievance.complaint_text,
                HistoricalGrievance.sensitive.label("history_sensitive"),
                HistoricalGrievance.identity_hiding.label("history_identity_hiding"),
                GrievanceCategory.category_id.label("master_category_id"),
                GrievanceCategory.sensitive.label("category_sensitive"),
                GrievanceCategory.identity_hiding.label("category_identity_hiding"),
            )
            .outerjoin(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .where(HistoricalGrievance.grievance_id.in_(unique_ids))
        )
        rows = rows_all(self._session, statement)
        out: dict[str, AuthoritativeEmbeddingSource] = {}
        for row in rows:
            is_eligible = (
                row.master_category_id is not None
                and row.category_sensitive is False
                and row.category_identity_hiding is False
                and row.history_sensitive is False
                and row.history_identity_hiding is False
            )
            has_resolution = bool(
                row.resolution_date is not None
                and isinstance(row.resolution_text, str)
                and row.resolution_text.strip()
            )
            content_hash: str | None = None
            if is_eligible and isinstance(row.complaint_text, str) and row.complaint_text.strip():
                sanitized = sanitize_grievance_text(row.complaint_text)
                passage = build_canonical_passage(
                    sanitized,
                    sanitize=False,
                    preprocessing_version=contract.preprocessing_version,
                )
                content_hash = compute_content_hash(passage)

            out[row.grievance_id] = AuthoritativeEmbeddingSource(
                grievance_id=row.grievance_id,
                category_id=row.category_id,
                department_id=row.department_id,
                taluka=row.broad_location_taluka,
                submission_date=row.submission_date,
                resolution_date=row.resolution_date,
                is_eligible=is_eligible,
                is_completed=row.resolution_date is not None,
                has_resolution_evidence=has_resolution,
                content_hash=content_hash,
            )
        return out

    def _validate_eligible_grievance_ids(self, grievance_ids: Sequence[str]) -> None:
        unique_ids = tuple(dict.fromkeys(grievance_ids))
        statement = (
            select(
                HistoricalGrievance.grievance_id,
                HistoricalGrievance.sensitive.label("history_sensitive"),
                HistoricalGrievance.identity_hiding.label("history_identity_hiding"),
                GrievanceCategory.sensitive.label("category_sensitive"),
                GrievanceCategory.identity_hiding.label("category_identity_hiding"),
            )
            .outerjoin(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .where(HistoricalGrievance.grievance_id.in_(unique_ids))
        )
        rows = rows_all(self._session, statement)
        by_id = {row.grievance_id: row for row in rows}
        for grievance_id in unique_ids:
            row = by_id.get(grievance_id)
            if row is None:
                raise RepositoryValidationError(
                    f"Unknown historical grievance_id: {grievance_id}."
                )
            if (
                row.category_sensitive is not False
                or row.category_identity_hiding is not False
                or row.history_sensitive is not False
                or row.history_identity_hiding is not False
            ):
                raise RepositoryValidationError(
                    "Historical grievance is excluded from default embedding ingestion by policy."
                )

    def upsert_embedding(
        self,
        payload: EmbeddingCreate,
    ) -> tuple[EmbeddingMetadata, Literal["inserted", "updated", "unchanged"]]:
        contract = EmbeddingContract(
            embedding_model=payload.embedding_model,
            model_version=payload.model_version,
            preprocessing_version=payload.preprocessing_version,
            embedding_dimension=payload.embedding_dimension,
        )
        self._validate_eligible_grievance_ids((payload.grievance_id,))

        insert_stmt = pg_insert(HistoricalGrievanceEmbedding).values(
            grievance_id=payload.grievance_id,
            embedding=list(payload.embedding),
            embedding_model=payload.embedding_model,
            model_version=payload.model_version,
            preprocessing_version=payload.preprocessing_version,
            embedding_dimension=payload.embedding_dimension,
            content_hash=payload.content_hash,
        )
        upsert_stmt = (
            insert_stmt.on_conflict_do_update(
                constraint="grievance_history_embeddings_contract_key",
                set_={
                    "embedding": insert_stmt.excluded.embedding,
                    "content_hash": insert_stmt.excluded.content_hash,
                    "embedding_dimension": insert_stmt.excluded.embedding_dimension,
                    "updated_at": func.now(),
                },
                where=(
                    HistoricalGrievanceEmbedding.content_hash.is_distinct_from(
                        insert_stmt.excluded.content_hash
                    )
                    | self._embedding_changed_expr(insert_stmt.excluded.embedding)
                ),
            )
            .returning(
                HistoricalGrievanceEmbedding.id,
                HistoricalGrievanceEmbedding.grievance_id,
                HistoricalGrievanceEmbedding.embedding_model,
                HistoricalGrievanceEmbedding.model_version,
                HistoricalGrievanceEmbedding.preprocessing_version,
                HistoricalGrievanceEmbedding.embedding_dimension,
                HistoricalGrievanceEmbedding.content_hash,
                HistoricalGrievanceEmbedding.created_at,
                HistoricalGrievanceEmbedding.updated_at,
                literal_column("xmax = 0").label("was_inserted"),
            )
        )

        try:
            returned = self._session.execute(upsert_stmt).all()
        except SQLAlchemyError:
            raise RepositoryDatabaseError("Embedding upsert failed.") from None

        if returned:
            row = returned[0]
            outcome: Literal["inserted", "updated"] = (
                "inserted" if row.was_inserted else "updated"
            )
            return _metadata_from_row(row), outcome

        existing = self.get_metadata_by_grievance_id(payload.grievance_id, contract)
        if existing is None:
            raise RepositoryDatabaseError(
                "Embedding record could not be retrieved after conflict suppression."
            )
        return existing, "unchanged"

    def upsert_embeddings_batch(
        self,
        items: Sequence[EmbeddingCreate],
    ) -> EmbeddingBatchResult:
        if not items:
            raise RepositoryValidationError("Embedding batch must not be empty.")
        if len(items) > MAX_EMBEDDING_BATCH_SIZE:
            raise RepositoryValidationError(
                f"Embedding batch size must not exceed {MAX_EMBEDDING_BATCH_SIZE}."
            )

        first = items[0]
        contract = EmbeddingContract(
            embedding_model=first.embedding_model,
            model_version=first.model_version,
            preprocessing_version=first.preprocessing_version,
            embedding_dimension=first.embedding_dimension,
        )
        seen_keys: set[tuple[str, str, str, str]] = set()
        for item in items:
            if (
                item.embedding_model != contract.embedding_model
                or item.model_version != contract.model_version
                or item.preprocessing_version != contract.preprocessing_version
                or item.embedding_dimension != contract.embedding_dimension
            ):
                raise RepositoryValidationError(
                    "All items in an embedding batch must share the same model contract."
                )
            key = (
                item.grievance_id,
                item.embedding_model,
                item.model_version,
                item.preprocessing_version,
            )
            if key in seen_keys:
                raise RepositoryValidationError(
                    f"Duplicate grievance_id in embedding batch: {item.grievance_id}."
                )
            seen_keys.add(key)

        self._validate_eligible_grievance_ids([item.grievance_id for item in items])

        values = [
            {
                "grievance_id": item.grievance_id,
                "embedding": list(item.embedding),
                "embedding_model": item.embedding_model,
                "model_version": item.model_version,
                "preprocessing_version": item.preprocessing_version,
                "embedding_dimension": item.embedding_dimension,
                "content_hash": item.content_hash,
            }
            for item in items
        ]
        insert_stmt = pg_insert(HistoricalGrievanceEmbedding).values(values)
        upsert_stmt = (
            insert_stmt.on_conflict_do_update(
                constraint="grievance_history_embeddings_contract_key",
                set_={
                    "embedding": insert_stmt.excluded.embedding,
                    "content_hash": insert_stmt.excluded.content_hash,
                    "embedding_dimension": insert_stmt.excluded.embedding_dimension,
                    "updated_at": func.now(),
                },
                where=(
                    HistoricalGrievanceEmbedding.content_hash.is_distinct_from(
                        insert_stmt.excluded.content_hash
                    )
                    | self._embedding_changed_expr(insert_stmt.excluded.embedding)
                ),
            )
            .returning(
                HistoricalGrievanceEmbedding.grievance_id,
                literal_column("xmax = 0").label("was_inserted"),
            )
        )

        try:
            returned = self._session.execute(upsert_stmt).all()
        except SQLAlchemyError:
            raise RepositoryDatabaseError("Embedding batch upsert failed.") from None

        inserted_count = sum(1 for row in returned if row.was_inserted)
        updated_count = sum(1 for row in returned if not row.was_inserted)
        unchanged_count = len(items) - len(returned)
        return EmbeddingBatchResult(
            total_submitted=len(items),
            inserted_count=inserted_count,
            updated_count=updated_count,
            unchanged_count=unchanged_count,
            atomic=True,
            embedding_model=contract.embedding_model,
            model_version=contract.model_version,
            preprocessing_version=contract.preprocessing_version,
        )

    def search_similar_history(
        self,
        request: EmbeddingSearchRequest,
    ) -> tuple[EmbeddingSearchResult, ...]:
        contract = EmbeddingContract(
            embedding_model=request.embedding_model,
            model_version=request.model_version,
            preprocessing_version=request.preprocessing_version,
        )

        # Enforce allowlists BEFORE cosine distance ordering and LIMIT (FIX-01).
        if request.allowed_departments is not None:
            if not request.allowed_departments:
                return ()
            if (
                request.department_id is not None
                and request.department_id not in request.allowed_departments
            ):
                return ()

        canonical_taluka: str | None = None
        taluka_repo = TalukaRepository(self._session)
        if request.taluka is not None:
            match = taluka_repo.get_by_name(request.taluka)
            if match is None:
                raise RepositoryValidationError(
                    "The requested taluka is not in the master."
                )
            canonical_taluka = match.name

        canonical_allowed_talukas: frozenset[str] | None = None
        if request.allowed_talukas is not None:
            if not request.allowed_talukas:
                return ()
            resolved_talukas: set[str] = set()
            for raw_taluka in sorted(request.allowed_talukas):
                match = taluka_repo.get_by_name(raw_taluka)
                if match is not None:
                    resolved_talukas.add(match.name)
            if not resolved_talukas:
                return ()
            canonical_allowed_talukas = frozenset(resolved_talukas)
            if canonical_taluka is not None and canonical_taluka not in canonical_allowed_talukas:
                return ()

        distance_expr = self._cosine_distance_expr(request.query_embedding)
        has_resolution_expr = (
            HistoricalGrievance.resolution_date.is_not(None)
            & HistoricalGrievance.resolution_text.is_not(None)
            & text("app.mock_grievance_history.resolution_text ~ '[^[:space:]]'")
        )

        conditions = [
            *self._contract_filters(contract),
            *_eligible_history_conditions(),
        ]
        if request.allowed_departments is not None:
            conditions.append(
                HistoricalGrievance.department_id.in_(sorted(request.allowed_departments))
            )
        if canonical_allowed_talukas is not None:
            conditions.append(
                HistoricalGrievance.broad_location_taluka.in_(sorted(canonical_allowed_talukas))
            )
        if request.category_id is not None:
            conditions.append(
                HistoricalGrievance.category_id == request.category_id
            )
        if request.department_id is not None:
            conditions.append(
                HistoricalGrievance.department_id == request.department_id
            )
        if canonical_taluka is not None:
            conditions.append(
                HistoricalGrievance.broad_location_taluka == canonical_taluka
            )
        if request.completed_only:
            conditions.append(has_resolution_expr)
        if request.submission_date_from is not None:
            conditions.append(
                HistoricalGrievance.submission_date >= request.submission_date_from
            )
        if request.submission_date_to is not None:
            conditions.append(
                HistoricalGrievance.submission_date <= request.submission_date_to
            )
        if request.min_similarity is not None:
            max_distance = 1.0 - request.min_similarity
            conditions.append(distance_expr <= max_distance)

        statement = (
            select(
                HistoricalGrievance.grievance_id,
                HistoricalGrievance.category_id,
                HistoricalGrievance.category,
                HistoricalGrievance.subcategory,
                HistoricalGrievance.department_id,
                HistoricalGrievance.broad_location_taluka,
                HistoricalGrievance.submission_date,
                HistoricalGrievance.resolution_date,
                HistoricalGrievance.sla_days,
                HistoricalGrievance.priority,
                has_resolution_expr.label("has_resolution_evidence"),
                distance_expr.label("cosine_distance"),
            )
            .select_from(HistoricalGrievanceEmbedding)
            .join(
                HistoricalGrievance,
                HistoricalGrievance.grievance_id
                == HistoricalGrievanceEmbedding.grievance_id,
            )
            .join(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .where(*conditions)
            .order_by(
                distance_expr.asc(),
                HistoricalGrievance.grievance_id.asc(),
            )
            .limit(request.top_k)
        )

        rows = rows_all(self._session, statement)
        results: list[EmbeddingSearchResult] = []
        for row in rows:
            raw_distance = float(row.cosine_distance)
            clamped_distance = max(0.0, min(2.0, raw_distance))
            similarity = max(-1.0, min(1.0, 1.0 - raw_distance))
            resolution_days = (
                (row.resolution_date - row.submission_date).days
                if row.resolution_date is not None
                else None
            )
            results.append(
                EmbeddingSearchResult(
                    grievance_id=row.grievance_id,
                    category_id=row.category_id,
                    category=row.category,
                    subcategory=row.subcategory,
                    department_id=row.department_id,
                    taluka=row.broad_location_taluka,
                    similarity_score=similarity,
                    cosine_distance=clamped_distance,
                    submission_date=row.submission_date,
                    resolution_date=row.resolution_date,
                    resolution_days=resolution_days,
                    sla_days=row.sla_days,
                    resolution_status=(
                        "COMPLETED" if row.resolution_date is not None else "INCOMPLETE"
                    ),
                    priority=row.priority,
                    has_resolution_evidence=bool(row.has_resolution_evidence),
                    evidence_reference=f"history:{row.grievance_id}",
                )
            )
        return tuple(results)

    def count_embeddings(
        self,
        contract: EmbeddingContract | None = None,
    ) -> int:
        statement = select(func.count(HistoricalGrievanceEmbedding.id))
        if contract is not None:
            statement = statement.where(*self._contract_filters(contract))
        result = scalar(self._session, statement)
        if result is None:
            raise RepositoryDatabaseError("Embedding count query returned no result.")
        return int(result)

    def _count_stale_eligible_embeddings(self, contract: EmbeddingContract) -> int:
        stale_count = 0
        offset = 0
        while True:
            statement = (
                select(
                    HistoricalGrievance.complaint_text,
                    HistoricalGrievanceEmbedding.content_hash,
                )
                .join(
                    GrievanceCategory,
                    GrievanceCategory.category_id == HistoricalGrievance.category_id,
                )
                .join(
                    HistoricalGrievanceEmbedding,
                    HistoricalGrievanceEmbedding.grievance_id
                    == HistoricalGrievance.grievance_id,
                )
                .where(
                    *_eligible_history_conditions(),
                    *self._contract_filters(contract),
                )
                .order_by(HistoricalGrievance.grievance_id.asc())
                .limit(MAX_PAGE_SIZE)
                .offset(offset)
            )
            rows = rows_all(self._session, statement)
            if not rows:
                break
            for row in rows:
                passage = build_canonical_passage(
                    row.complaint_text,
                    sanitize=True,
                    preprocessing_version=contract.preprocessing_version,
                )
                if compute_content_hash(passage) != row.content_hash:
                    stale_count += 1
            if len(rows) < MAX_PAGE_SIZE:
                break
            offset += MAX_PAGE_SIZE
        return stale_count

    def get_embedding_coverage(
        self,
        contract: EmbeddingContract,
        *,
        include_stale: bool = False,
    ) -> EmbeddingCoverage:
        total_stmt = select(func.count(HistoricalGrievance.grievance_id))
        eligible_stmt = (
            select(func.count(HistoricalGrievance.grievance_id))
            .join(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .where(*_eligible_history_conditions())
        )
        embedded_eligible_stmt = (
            select(func.count(HistoricalGrievanceEmbedding.id))
            .select_from(HistoricalGrievanceEmbedding)
            .join(
                HistoricalGrievance,
                HistoricalGrievance.grievance_id
                == HistoricalGrievanceEmbedding.grievance_id,
            )
            .join(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .where(
                *_eligible_history_conditions(),
                *self._contract_filters(contract),
            )
        )

        total = int(scalar(self._session, total_stmt) or 0)
        eligible = int(scalar(self._session, eligible_stmt) or 0)
        embedded_eligible = int(scalar(self._session, embedded_eligible_stmt) or 0)
        excluded = max(0, total - eligible)
        missing = max(0, eligible - embedded_eligible)
        coverage = (
            (Decimal(embedded_eligible) * Decimal(100) / Decimal(eligible)).quantize(
                Decimal("0.01")
            )
            if eligible > 0
            else None
        )
        stale = (
            self._count_stale_eligible_embeddings(contract) if include_stale else None
        )
        return EmbeddingCoverage(
            total_historical_grievances=total,
            eligible_historical_grievances=eligible,
            excluded_historical_grievances=excluded,
            embedded_eligible_grievances=embedded_eligible,
            missing_eligible_grievances=missing,
            coverage_percentage=coverage,
            stale_eligible_grievances=stale,
            embedding_model=contract.embedding_model,
            model_version=contract.model_version,
            preprocessing_version=contract.preprocessing_version,
        )
