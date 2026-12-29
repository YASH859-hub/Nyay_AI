"""Dynamic answer validation engine driven strictly by active fields.csv definitions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from typing import Any

from .contracts import (
    DynamicAnswerValidationResult,
    DynamicFieldDefinition,
    DynamicFieldType,
    FieldValidationCode,
    FieldValidationIssue,
)


def validate_dynamic_answers(
    required_fields: Sequence[DynamicFieldDefinition],
    raw_answers: Mapping[str, Any] | str | None,
    *,
    reject_unknown_fields: bool = False,
) -> DynamicAnswerValidationResult:
    """Validate citizen-supplied answers against active ``DynamicFieldDefinition`` objects.

    Rules:
    - If ``raw_answers`` is a JSON string, parse with ``json.loads`` and require a JSON object.
    - Required fields preserve the exact order declared on the category.
    - ``text``: JSON string, nonempty after trimming.
    - ``integer``: real JSON whole number (not ``bool``, not ``str``, not fractional ``float``)
      within inclusive ``[minimum, maximum]``.
    - ``boolean``: real JSON boolean (``True`` or ``False``; ``False`` is valid, never missing).
    - ``enum``: exact string matching one of ``options``.
    - Missing fields and invalid fields are reported separately without losing valid answers.
    """
    required_by_id = {f.field_id: f for f in required_fields}

    parsed_answers: Mapping[str, Any]
    if raw_answers is None:
        parsed_answers = {}
    elif isinstance(raw_answers, str):
        stripped = raw_answers.strip()
        if not stripped:
            parsed_answers = {}
        else:
            try:
                loaded = json.loads(stripped)
            except json.JSONDecodeError:
                return DynamicAnswerValidationResult(
                    valid=False,
                    normalized_answers={},
                    missing_fields=tuple(f.field_id for f in required_fields if f.required),
                    invalid_fields=(
                        FieldValidationIssue(
                            field_id="__answers__",
                            code=FieldValidationCode.INVALID_ANSWER_OBJECT,
                            message="answers must be a valid JSON object.",
                        ),
                    ),
                    requires_follow_up=True,
                )
            if not isinstance(loaded, dict):
                return DynamicAnswerValidationResult(
                    valid=False,
                    normalized_answers={},
                    missing_fields=tuple(f.field_id for f in required_fields if f.required),
                    invalid_fields=(
                        FieldValidationIssue(
                            field_id="__answers__",
                            code=FieldValidationCode.INVALID_ANSWER_OBJECT,
                            message="answers must be a JSON object.",
                        ),
                    ),
                    requires_follow_up=True,
                )
            parsed_answers = loaded
    elif isinstance(raw_answers, Mapping):
        parsed_answers = raw_answers
    else:
        return DynamicAnswerValidationResult(
            valid=False,
            normalized_answers={},
            missing_fields=tuple(f.field_id for f in required_fields if f.required),
            invalid_fields=(
                FieldValidationIssue(
                    field_id="__answers__",
                    code=FieldValidationCode.INVALID_ANSWER_OBJECT,
                    message="answers must be a JSON object.",
                ),
            ),
            requires_follow_up=True,
        )

    normalized: dict[str, str | int | bool] = {}
    missing: list[str] = []
    invalid: list[FieldValidationIssue] = []

    for field in required_fields:
        if field.field_id not in parsed_answers:
            if field.required:
                missing.append(field.field_id)
            continue

        val = parsed_answers[field.field_id]
        if val is None:
            # Explicit null for a present key: treat as invalid value for typed field
            if field.type is DynamicFieldType.TEXT:
                code = FieldValidationCode.INVALID_TEXT
                msg = f"{field.field_id} must be a non-empty text string."
            elif field.type is DynamicFieldType.INTEGER:
                code = FieldValidationCode.INVALID_INTEGER
                msg = f"{field.field_id} must be a whole integer."
            elif field.type is DynamicFieldType.BOOLEAN:
                code = FieldValidationCode.INVALID_BOOLEAN
                msg = f"{field.field_id} must be true or false."
            else:
                code = FieldValidationCode.INVALID_ENUM
                msg = f"{field.field_id} must be one of: {', '.join(field.options)}."
            invalid.append(FieldValidationIssue(field_id=field.field_id, code=code, message=msg))
            continue

        if field.type is DynamicFieldType.TEXT:
            if not isinstance(val, str) or not val.strip():
                invalid.append(
                    FieldValidationIssue(
                        field_id=field.field_id,
                        code=FieldValidationCode.INVALID_TEXT,
                        message=f"{field.field_id} must be a non-empty text string.",
                    )
                )
            else:
                normalized[field.field_id] = val.strip()

        elif field.type is DynamicFieldType.INTEGER:
            if isinstance(val, bool) or not isinstance(val, int):
                invalid.append(
                    FieldValidationIssue(
                        field_id=field.field_id,
                        code=FieldValidationCode.INVALID_INTEGER,
                        message=f"{field.field_id} must be a whole JSON integer.",
                    )
                )
            elif (
                (field.minimum is not None and val < field.minimum)
                or (field.maximum is not None and val > field.maximum)
            ):
                invalid.append(
                    FieldValidationIssue(
                        field_id=field.field_id,
                        code=FieldValidationCode.INTEGER_OUT_OF_RANGE,
                        message=(
                            f"{field.field_id} must be between {field.minimum} and {field.maximum}."
                        ),
                    )
                )
            else:
                normalized[field.field_id] = val

        elif field.type is DynamicFieldType.BOOLEAN:
            if not isinstance(val, bool):
                invalid.append(
                    FieldValidationIssue(
                        field_id=field.field_id,
                        code=FieldValidationCode.INVALID_BOOLEAN,
                        message=f"{field.field_id} must be a JSON boolean (true or false).",
                    )
                )
            else:
                normalized[field.field_id] = val

        elif field.type is DynamicFieldType.ENUM:
            if not isinstance(val, str) or val not in field.options:
                invalid.append(
                    FieldValidationIssue(
                        field_id=field.field_id,
                        code=FieldValidationCode.INVALID_ENUM,
                        message=f"{field.field_id} must be one of: {', '.join(field.options)}.",
                    )
                )
            else:
                normalized[field.field_id] = val

    if reject_unknown_fields:
        for key in sorted(parsed_answers.keys()):
            if key not in required_by_id:
                invalid.append(
                    FieldValidationIssue(
                        field_id=str(key)[:64] or "__unknown__",
                        code=FieldValidationCode.UNKNOWN_FIELD,
                        message=f"Field {key!r} is not part of the active schema for this category.",
                    )
                )

    requires_follow_up = bool(missing or invalid)
    return DynamicAnswerValidationResult(
        valid=not requires_follow_up,
        normalized_answers=normalized,
        missing_fields=tuple(missing),
        invalid_fields=tuple(invalid),
        requires_follow_up=requires_follow_up,
    )
