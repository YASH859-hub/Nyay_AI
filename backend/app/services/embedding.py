from __future__ import annotations

import datetime
from collections.abc import Sequence
from contextlib import contextmanager

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, SessionTransactionOrigin

from ..repositories.embedding import HistoricalEmbeddingRepository
from ..repositories.pagination import (
    RepositoryDatabaseError,
    RepositoryValidationError,
)
from ..schemas.embedding import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    DEFAULT_TOP_K,
    AuthoritativeEmbeddingSource,
    EmbeddingBatchResult,
    EmbeddingContract,
    EmbeddingCoverage,
    EmbeddingCreate,
    EmbeddingIngestionCandidate,
    EmbeddingMetadata,
    EmbeddingSearchRequest,
    EmbeddingSearchResponse,
    build_canonical_passage,
    compute_content_hash,
    format_query_input,
)
from .exceptions import (
    ServiceUnavailableError,
    ServiceValidationError,
)


class HistoricalEmbeddingService:
    """Trusted-internal application service for historical vector storage and retrieval."""

    def __init__(self, embedding_repository: HistoricalEmbeddingRepository) -> None:
        self._embeddings = embedding_repository

    @contextmanager
    def _ingestion_transaction(self):
        session = getattr(self._embeddings, "_session", None)
        get_tx = getattr(session, "get_transaction", None)
        if not isinstance(session, Session) or not callable(get_tx):
            yield
            return

        current_tx = get_tx()
        if current_tx is None:
            with session.begin():
                yield
            return

        if current_tx.origin == SessionTransactionOrigin.AUTOBEGIN:
            try:
                with session.begin_nested():
                    yield
                session.commit()
            except BaseException:
                session.rollback()
                raise
            return

        # Caller already opened an explicit transaction (BEGIN / BEGIN_NESTED).
        with session.begin_nested():
            yield

    def validate_embedding_contract(
        self,
        *,
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        model_version: str,
        preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
        embedding_dimension: int = DEFAULT_EMBEDDING_DIMENSION,
    ) -> EmbeddingContract:
        try:
            return EmbeddingContract(
                embedding_model=embedding_model,
                model_version=model_version,
                preprocessing_version=preprocessing_version,
                embedding_dimension=embedding_dimension,
            )
        except (ValidationError, ValueError):
            raise ServiceValidationError("Embedding contract is invalid.") from None

    @staticmethod
    def prepare_passage(
        raw_text: str,
        *,
        sanitize: bool = True,
        preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    ) -> tuple[str, str]:
        try:
            passage = build_canonical_passage(
                raw_text,
                sanitize=sanitize,
                preprocessing_version=preprocessing_version,
            )
            return passage, compute_content_hash(passage)
        except ValueError:
            raise ServiceValidationError("Source text for passage preparation is invalid.") from None

    @staticmethod
    def prepare_query(
        raw_text: str,
        *,
        preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    ) -> str:
        try:
            return format_query_input(
                raw_text,
                preprocessing_version=preprocessing_version,
            )
        except ValueError:
            raise ServiceValidationError("Query text is invalid.") from None

    def get_embedding_metadata(
        self,
        *,
        grievance_id: str,
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        model_version: str,
        preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    ) -> EmbeddingMetadata | None:
        contract = self.validate_embedding_contract(
            embedding_model=embedding_model,
            model_version=model_version,
            preprocessing_version=preprocessing_version,
        )
        try:
            return self._embeddings.get_metadata_by_grievance_id(
                grievance_id,
                contract,
            )
        except RepositoryValidationError:
            raise ServiceValidationError("Invalid grievance_id or embedding contract.") from None
        except (RepositoryDatabaseError, SQLAlchemyError):
            raise ServiceUnavailableError("Embedding service is unavailable.") from None

    def store_embedding(
        self,
        *,
        grievance_id: str,
        embedding: Sequence[float],
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        model_version: str,
        preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
        content_hash: str,
        embedding_dimension: int = DEFAULT_EMBEDDING_DIMENSION,
        require_normalized: bool = True,
    ) -> EmbeddingMetadata:
        try:
            payload = EmbeddingCreate(
                grievance_id=grievance_id,
                embedding=embedding,
                embedding_model=embedding_model,
                model_version=model_version,
                preprocessing_version=preprocessing_version,
                embedding_dimension=embedding_dimension,
                content_hash=content_hash,
                require_normalized=require_normalized,
            )
        except (ValidationError, ValueError):
            raise ServiceValidationError("Embedding payload failed contract validation.") from None

        try:
            with self._ingestion_transaction():
                metadata, _ = self._embeddings.upsert_embedding(payload)
            return metadata
        except RepositoryValidationError:
            raise ServiceValidationError(
                "Historical grievance is missing or excluded from embedding storage."
            ) from None
        except (RepositoryDatabaseError, SQLAlchemyError):
            raise ServiceUnavailableError("Embedding storage service is unavailable.") from None

    def store_embedding_batch(
        self,
        items: Sequence[EmbeddingCreate],
    ) -> EmbeddingBatchResult:
        if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
            raise ServiceValidationError("Embedding batch must be a sequence.")
        validated_items: list[EmbeddingCreate] = []
        try:
            for item in items:
                if isinstance(item, EmbeddingCreate):
                    validated_items.append(item)
                else:
                    validated_items.append(EmbeddingCreate.model_validate(item))
        except (ValidationError, ValueError):
            raise ServiceValidationError("One or more embedding batch items are invalid.") from None

        try:
            with self._ingestion_transaction():
                return self._embeddings.upsert_embeddings_batch(validated_items)
        except RepositoryValidationError:
            raise ServiceValidationError(
                "Embedding batch violates contract, uniqueness, or eligibility rules."
            ) from None
        except (RepositoryDatabaseError, SQLAlchemyError):
            raise ServiceUnavailableError("Embedding storage service is unavailable.") from None

    def search_similar_cases(
        self,
        *,
        query_embedding: Sequence[float],
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        model_version: str,
        preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
        top_k: int = DEFAULT_TOP_K,
        min_similarity: float | None = None,
        category_id: str | None = None,
        department_id: str | None = None,
        taluka: str | None = None,
        allowed_departments: frozenset[str] | None = None,
        allowed_talukas: frozenset[str] | None = None,
        completed_only: bool = True,
        submission_date_from: datetime.date | None = None,
        submission_date_to: datetime.date | None = None,
        require_normalized: bool = True,
    ) -> EmbeddingSearchResponse:
        try:
            request = EmbeddingSearchRequest(
                query_embedding=query_embedding,
                embedding_model=embedding_model,
                model_version=model_version,
                preprocessing_version=preprocessing_version,
                top_k=top_k,
                min_similarity=min_similarity,
                category_id=category_id,
                department_id=department_id,
                taluka=taluka,
                allowed_departments=allowed_departments,
                allowed_talukas=allowed_talukas,
                completed_only=completed_only,
                submission_date_from=submission_date_from,
                submission_date_to=submission_date_to,
                require_normalized=require_normalized,
            )
        except (ValidationError, ValueError):
            raise ServiceValidationError("Semantic search request is invalid.") from None

        try:
            items = self._embeddings.search_similar_history(request)
        except RepositoryValidationError:
            raise ServiceValidationError("Semantic search filters are invalid.") from None
        except (RepositoryDatabaseError, SQLAlchemyError):
            raise ServiceUnavailableError("Semantic retrieval service is unavailable.") from None

        return EmbeddingSearchResponse(
            items=items,
            returned_count=len(items),
            requested_top_k=request.top_k,
            embedding_model=request.embedding_model,
            model_version=request.model_version,
            preprocessing_version=request.preprocessing_version,
            completed_only=request.completed_only,
        )

    def get_embedding_coverage(
        self,
        *,
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        model_version: str,
        preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
        include_stale: bool = False,
    ) -> EmbeddingCoverage:
        contract = self.validate_embedding_contract(
            embedding_model=embedding_model,
            model_version=model_version,
            preprocessing_version=preprocessing_version,
        )
        try:
            return self._embeddings.get_embedding_coverage(
                contract,
                include_stale=include_stale,
            )
        except RepositoryValidationError:
            raise ServiceValidationError("Embedding coverage request is invalid.") from None
        except (RepositoryDatabaseError, SQLAlchemyError):
            raise ServiceUnavailableError("Embedding service is unavailable.") from None

    def get_missing_candidates(
        self,
        *,
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        model_version: str,
        preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[EmbeddingIngestionCandidate, ...]:
        contract = self.validate_embedding_contract(
            embedding_model=embedding_model,
            model_version=model_version,
            preprocessing_version=preprocessing_version,
        )
        try:
            return self._embeddings.get_missing_embedding_candidates(
                contract,
                limit=limit,
                offset=offset,
            )
        except RepositoryValidationError:
            raise ServiceValidationError("Candidate pagination parameters are invalid.") from None
        except (RepositoryDatabaseError, SQLAlchemyError):
            raise ServiceUnavailableError("Embedding service is unavailable.") from None

    def scan_embedding_freshness(
        self,
        *,
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        model_version: str,
        preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[tuple[EmbeddingIngestionCandidate, ...], int]:
        contract = self.validate_embedding_contract(
            embedding_model=embedding_model,
            model_version=model_version,
            preprocessing_version=preprocessing_version,
        )
        try:
            return self._embeddings.scan_stale_embedding_candidates(
                contract,
                limit=limit,
                offset=offset,
            )
        except RepositoryValidationError:
            raise ServiceValidationError("Freshness check parameters are invalid.") from None
        except (RepositoryDatabaseError, SQLAlchemyError):
            raise ServiceUnavailableError("Embedding service is unavailable.") from None

    def get_authoritative_embedding_sources(
        self,
        grievance_ids: Sequence[str],
        *,
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        model_version: str,
        preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    ) -> dict[str, AuthoritativeEmbeddingSource]:
        contract = self.validate_embedding_contract(
            embedding_model=embedding_model,
            model_version=model_version,
            preprocessing_version=preprocessing_version,
        )
        try:
            return self._embeddings.get_authoritative_embedding_sources(
                grievance_ids,
                contract,
            )
        except RepositoryValidationError:
            raise ServiceValidationError("Authoritative embedding source lookup is invalid.") from None
        except (RepositoryDatabaseError, SQLAlchemyError):
            raise ServiceUnavailableError("Embedding service is unavailable.") from None

    def check_embedding_freshness(
        self,
        *,
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        model_version: str,
        preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[EmbeddingIngestionCandidate, ...]:
        contract = self.validate_embedding_contract(
            embedding_model=embedding_model,
            model_version=model_version,
            preprocessing_version=preprocessing_version,
        )
        try:
            return self._embeddings.get_stale_embedding_candidates(
                contract,
                limit=limit,
                offset=offset,
            )
        except RepositoryValidationError:
            raise ServiceValidationError("Freshness check parameters are invalid.") from None
        except (RepositoryDatabaseError, SQLAlchemyError):
            raise ServiceUnavailableError("Embedding service is unavailable.") from None
