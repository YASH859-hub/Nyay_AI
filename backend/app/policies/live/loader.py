"""Deterministic Policy Package Loader & Validator for V1 baseline and V2-V4 snapshots.

Validates complete replacement snapshots strictly against schema, referential integrity,
taluka membership, synthetic-only contact rules, safe auto-resolution constraints,
and ZIP archive safety limits. Never ingests ``policy_cases.csv`` into runtime tables.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import zipfile

from ...schemas.live_policy import PolicyValidationErrorItem
from .contracts import DynamicFieldDefinition, DynamicFieldType, EvidenceMode

REQUIRED_SNAPSHOT_FILES = (
    "department_directory.csv",
    "grievance_category_master.csv",
    "local_rules.csv",
    "fields.csv",
)

SUPPORTED_PRIORITIES = frozenset({"LOW", "MEDIUM", "HIGH", "CRITICAL"})
CANONICAL_NANDED_TALUKAS: frozenset[str] = frozenset(
    {
        "Ardhapur",
        "Bhokar",
        "Biloli",
        "Degloor",
        "Dharmabad",
        "Hadgaon",
        "Himayatnagar",
        "Kandhar",
        "Kinwat",
        "Loha",
        "Mahur",
        "Mudkhed",
        "Mukhed",
        "Naigaon",
        "Nanded",
        "Umri",
    }
)

MAX_ZIP_COMPRESSED_BYTES = 5 * 1024 * 1024  # 5 MiB
MAX_ZIP_UNCOMPRESSED_BYTES = 20 * 1024 * 1024  # 20 MiB
MAX_ZIP_ENTRIES = 128

OFFICIAL_VERSION_COMPLETENESS: dict[str, dict[str, object]] = {
    "V2": {
        "department_count": 28,
        "required_department_ids": tuple(f"D{i:03d}" for i in range(1, 29)),
        "category_count": 40,
        "required_category_ids": tuple(f"C{i:03d}" for i in range(1, 41)),
        "local_rule_count": 160,
    },
    "V3": {
        "department_count": 28,
        "required_department_ids": tuple(f"D{i:03d}" for i in range(1, 29)),
        "category_count": 50,
        "required_category_ids": tuple(f"C{i:03d}" for i in range(1, 51)),
        "local_rule_count": 200,
    },
    "V4": {
        "department_count": 28,
        "required_department_ids": tuple(f"D{i:03d}" for i in range(1, 29)),
        "category_count": 60,
        "required_category_ids": tuple(f"C{i:03d}" for i in range(1, 61)),
        "local_rule_count": 240,
    },
}


def validate_snapshot_completeness(
    snapshot: PolicySnapshot,
) -> tuple[PolicyValidationErrorItem, ...]:
    """Enforce official replacement snapshot ID sets and completeness counts for V2-V4."""
    spec = OFFICIAL_VERSION_COMPLETENESS.get(snapshot.policy_version)
    if spec is None:
        return ()

    errors: list[PolicyValidationErrorItem] = []
    req_depts: tuple[str, ...] = spec["required_department_ids"]  # type: ignore[assignment]
    exp_dept_count: int = spec["department_count"]  # type: ignore[assignment]
    missing_depts = [d for d in req_depts if d not in snapshot.departments]
    for dept_id in missing_depts[:10]:
        errors.append(
            PolicyValidationErrorItem(
                file="department_directory.csv",
                line=None,
                identifier=dept_id,
                code="MISSING_REQUIRED_DEPARTMENT",
                message=(
                    f"Required department {dept_id} is missing from "
                    f"{snapshot.policy_version} replacement snapshot."
                ),
            )
        )
    if len(snapshot.departments) != exp_dept_count:
        errors.append(
            PolicyValidationErrorItem(
                file="department_directory.csv",
                line=None,
                identifier=snapshot.policy_version,
                code="INCOMPLETE_DEPARTMENT_SET",
                message=(
                    f"{snapshot.policy_version} requires {exp_dept_count} departments, "
                    f"found {len(snapshot.departments)}."
                ),
            )
        )

    req_cats: tuple[str, ...] = spec["required_category_ids"]  # type: ignore[assignment]
    exp_cat_count: int = spec["category_count"]  # type: ignore[assignment]
    missing_cats = [c for c in req_cats if c not in snapshot.categories]
    for cat_id in missing_cats[:10]:
        errors.append(
            PolicyValidationErrorItem(
                file="grievance_category_master.csv",
                line=None,
                identifier=cat_id,
                code="MISSING_REQUIRED_CATEGORY",
                message=(
                    f"Required category {cat_id} is missing from "
                    f"{snapshot.policy_version} replacement snapshot."
                ),
            )
        )
    if len(snapshot.categories) != exp_cat_count:
        errors.append(
            PolicyValidationErrorItem(
                file="grievance_category_master.csv",
                line=None,
                identifier=snapshot.policy_version,
                code="INCOMPLETE_CATEGORY_SET",
                message=(
                    f"{snapshot.policy_version} requires {exp_cat_count} categories, "
                    f"found {len(snapshot.categories)}."
                ),
            )
        )

    exp_rules_count: int = spec["local_rule_count"]  # type: ignore[assignment]
    if len(snapshot.local_rules) != exp_rules_count:
        errors.append(
            PolicyValidationErrorItem(
                file="local_rules.csv",
                line=None,
                identifier=snapshot.policy_version,
                code="INCOMPLETE_LOCAL_RULES",
                message=(
                    f"{snapshot.policy_version} requires {exp_rules_count} local rules, "
                    f"found {len(snapshot.local_rules)}."
                ),
            )
        )

    return tuple(errors)

_FIELD_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_INT_RANGE_RE = re.compile(r"^(-?[0-9]+)\.\.(-?[0-9]+)$")
_REAL_CONTACT_DOMAINS = (
    ".gov.in",
    ".nic.in",
    "@gmail.com",
    "@yahoo.com",
    "@outlook.com",
    "@hotmail.com",
)
_PHONE_CONTACT_RE = re.compile(r"(?:\+91[\s-]?|0)?[6-9]\d{9}")


@dataclass(frozen=True)
class PolicyDepartmentRecord:
    department_id: str
    department_name: str
    service_scope: str
    jurisdiction_type: str
    jurisdiction_mapping: str
    contact_email_demo: str | None
    contact_channel: str | None
    mock_webhook_id: str | None
    is_real_contact: bool
    notes: str | None


@dataclass(frozen=True)
class PolicyCategoryRecord:
    category_id: str
    category: str
    subcategory: str
    responsible_department_id: str
    responsible_department: str
    default_assignee: str
    sla_days: int
    sensitive: bool
    identity_hiding: bool
    default_priority: str
    auto_resolution_allowed: bool
    policy_note: str
    required_field_ids: tuple[str, ...]
    evidence_mode: EvidenceMode
    supervisor_hours: int
    senior_officer_hours: int


@dataclass(frozen=True)
class PolicyLocalRuleRecord:
    category_id: str
    taluka_name: str
    department_id: str
    sla_days: int
    require_review: bool


@dataclass(frozen=True)
class PolicySnapshot:
    """Validated, immutable complete replacement policy snapshot."""

    policy_version: str
    snapshot_fingerprint: str
    departments: dict[str, PolicyDepartmentRecord]
    categories: dict[str, PolicyCategoryRecord]
    local_rules: dict[tuple[str, str], PolicyLocalRuleRecord]
    fields: dict[str, DynamicFieldDefinition]
    department_assignees: dict[str, str]


@dataclass(frozen=True)
class PolicyLoadResult:
    valid: bool
    requested_version: str
    snapshot: PolicySnapshot | None
    errors: tuple[PolicyValidationErrorItem, ...]


def _parse_csv_bool(raw: str | None) -> bool | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if cleaned == "True":
        return True
    if cleaned == "False":
        return False
    return None


def _parse_positive_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned or not re.fullmatch(r"[0-9]+", cleaned):
        return None
    val = int(cleaned)
    return val if val > 0 else None


def _has_real_contact_indicator(text: str | None) -> bool:
    if not text:
        return False
    lowered = text.casefold()
    if any(dom in lowered for dom in _REAL_CONTACT_DOMAINS):
        return True
    if _PHONE_CONTACT_RE.search(text):
        return True
    return False


def compute_snapshot_fingerprint(
    *,
    policy_version: str,
    departments: dict[str, PolicyDepartmentRecord],
    categories: dict[str, PolicyCategoryRecord],
    local_rules: dict[tuple[str, str], PolicyLocalRuleRecord],
    fields: dict[str, DynamicFieldDefinition],
) -> str:
    """Compute deterministic SHA-256 over canonicalized operational snapshot records."""
    canonical = {
        "policy_version": policy_version,
        "departments": [
            {
                "department_id": d.department_id,
                "department_name": d.department_name,
                "service_scope": d.service_scope,
                "jurisdiction_type": d.jurisdiction_type,
                "jurisdiction_mapping": d.jurisdiction_mapping,
                "contact_email_demo": d.contact_email_demo,
                "contact_channel": d.contact_channel,
                "mock_webhook_id": d.mock_webhook_id,
                "is_real_contact": d.is_real_contact,
                "notes": d.notes,
            }
            for d in sorted(departments.values(), key=lambda x: x.department_id)
        ],
        "fields": [
            f.model_dump(mode="json")
            for f in sorted(fields.values(), key=lambda x: x.field_id)
        ],
        "categories": [
            {
                "category_id": c.category_id,
                "category": c.category,
                "subcategory": c.subcategory,
                "responsible_department_id": c.responsible_department_id,
                "responsible_department": c.responsible_department,
                "default_assignee": c.default_assignee,
                "sla_days": c.sla_days,
                "sensitive": c.sensitive,
                "identity_hiding": c.identity_hiding,
                "default_priority": c.default_priority,
                "auto_resolution_allowed": c.auto_resolution_allowed,
                "policy_note": c.policy_note,
                "required_field_ids": list(c.required_field_ids),
                "evidence_mode": c.evidence_mode.value,
                "supervisor_hours": c.supervisor_hours,
                "senior_officer_hours": c.senior_officer_hours,
            }
            for c in sorted(categories.values(), key=lambda x: x.category_id)
        ],
        "local_rules": [
            {
                "category_id": r.category_id,
                "taluka_name": r.taluka_name,
                "department_id": r.department_id,
                "sla_days": r.sla_days,
                "require_review": r.require_review,
            }
            for r in sorted(local_rules.values(), key=lambda x: (x.category_id, x.taluka_name))
        ],
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def load_policy_snapshot_from_csv_texts(
    *,
    policy_version: str,
    csv_texts: dict[str, str],
    allowed_talukas: frozenset[str] = CANONICAL_NANDED_TALUKAS,
    require_all_four_files: bool = True,
    enforce_completeness: bool = False,
) -> PolicyLoadResult:
    """Parse and strictly validate a complete replacement policy snapshot from CSV texts."""
    version_clean = policy_version.strip()
    errors: list[PolicyValidationErrorItem] = []

    if not version_clean or not re.fullmatch(r"V[1-9][0-9]*", version_clean):
        errors.append(
            PolicyValidationErrorItem(
                file="snapshot",
                line=None,
                identifier=policy_version,
                code="INVALID_POLICY_VERSION",
                message="Policy version must match V1, V2, V3, V4, etc.",
            )
        )
        return PolicyLoadResult(
            valid=False,
            requested_version=policy_version,
            snapshot=None,
            errors=tuple(errors),
        )

    required_files = (
        REQUIRED_SNAPSHOT_FILES
        if require_all_four_files
        else ("department_directory.csv", "grievance_category_master.csv")
    )
    for fname in required_files:
        if fname not in csv_texts:
            errors.append(
                PolicyValidationErrorItem(
                    file=fname,
                    line=None,
                    identifier=None,
                    code="MISSING_REQUIRED_FILE",
                    message=f"Required configuration file {fname} is missing.",
                )
            )
    if errors:
        return PolicyLoadResult(
            valid=False,
            requested_version=version_clean,
            snapshot=None,
            errors=tuple(errors),
        )

    # ------------------------------------------------------------------
    # 1. department_directory.csv
    # ------------------------------------------------------------------
    departments: dict[str, PolicyDepartmentRecord] = {}
    seen_dept_names: set[str] = set()
    dept_file = "department_directory.csv"
    dept_reader = csv.DictReader(io.StringIO(csv_texts[dept_file].lstrip("\ufeff")))
    dept_required_cols = {
        "department_id",
        "department_name",
        "service_scope",
        "jurisdiction_type",
        "jurisdiction_mapping",
        "is_real_contact",
    }
    dept_headers = set(dept_reader.fieldnames or ())
    missing_dept_cols = sorted(dept_required_cols - dept_headers)
    if missing_dept_cols:
        errors.append(
            PolicyValidationErrorItem(
                file=dept_file,
                line=1,
                identifier=None,
                code="MISSING_REQUIRED_COLUMN",
                message=f"Missing required column(s): {', '.join(missing_dept_cols)}.",
            )
        )
    else:
        for row in dept_reader:
            line_no = dept_reader.line_num
            dept_id = (row.get("department_id") or "").strip()
            dept_name = (row.get("department_name") or "").strip()
            if not dept_id:
                errors.append(
                    PolicyValidationErrorItem(
                        file=dept_file,
                        line=line_no,
                        identifier=None,
                        code="MISSING_DEPARTMENT_ID",
                        message="department_id must not be blank.",
                    )
                )
                continue
            if dept_id in departments:
                errors.append(
                    PolicyValidationErrorItem(
                        file=dept_file,
                        line=line_no,
                        identifier=dept_id,
                        code="DUPLICATE_DEPARTMENT_ID",
                        message=f"Duplicate department_id {dept_id}.",
                    )
                )
                continue
            if not dept_name:
                errors.append(
                    PolicyValidationErrorItem(
                        file=dept_file,
                        line=line_no,
                        identifier=dept_id,
                        code="MISSING_DEPARTMENT_NAME",
                        message="department_name must not be blank.",
                    )
                )
                continue
            if dept_name.casefold() in seen_dept_names:
                errors.append(
                    PolicyValidationErrorItem(
                        file=dept_file,
                        line=line_no,
                        identifier=dept_id,
                        code="DUPLICATE_DEPARTMENT_NAME",
                        message=f"Duplicate department_name {dept_name!r}.",
                    )
                )
                continue
            is_real = _parse_csv_bool(row.get("is_real_contact"))
            if is_real is None:
                errors.append(
                    PolicyValidationErrorItem(
                        file=dept_file,
                        line=line_no,
                        identifier=dept_id,
                        code="INVALID_BOOLEAN",
                        message="is_real_contact must be True or False.",
                    )
                )
                continue
            if is_real is True:
                errors.append(
                    PolicyValidationErrorItem(
                        file=dept_file,
                        line=line_no,
                        identifier=dept_id,
                        code="REAL_CONTACT_FORBIDDEN",
                        message="Directory entries must remain synthetic (is_real_contact must be False).",
                    )
                )
                continue
            email_demo = (row.get("contact_email_demo") or "").strip() or None
            contact_channel = (row.get("contact_channel") or "").strip() or None
            mock_webhook = (row.get("mock_webhook_id") or "").strip() or None
            notes = (row.get("notes") or "").strip() or None
            if _has_real_contact_indicator(email_demo) or _has_real_contact_indicator(contact_channel):
                errors.append(
                    PolicyValidationErrorItem(
                        file=dept_file,
                        line=line_no,
                        identifier=dept_id,
                        code="REAL_CONTACT_FORBIDDEN",
                        message="Real email domains or phone numbers are forbidden in synthetic directory entries.",
                    )
                )
                continue
            seen_dept_names.add(dept_name.casefold())
            departments[dept_id] = PolicyDepartmentRecord(
                department_id=dept_id,
                department_name=dept_name,
                service_scope=(row.get("service_scope") or "").strip() or dept_name,
                jurisdiction_type=(row.get("jurisdiction_type") or "").strip() or "District-wide",
                jurisdiction_mapping=(row.get("jurisdiction_mapping") or "").strip() or "Nanded",
                contact_email_demo=email_demo,
                contact_channel=contact_channel,
                mock_webhook_id=mock_webhook,
                is_real_contact=False,
                notes=notes,
            )

    # ------------------------------------------------------------------
    # 2. fields.csv
    # ------------------------------------------------------------------
    fields: dict[str, DynamicFieldDefinition] = {}
    if "fields.csv" in csv_texts:
        fields_file = "fields.csv"
        fields_reader = csv.DictReader(io.StringIO(csv_texts[fields_file].lstrip("\ufeff")))
        fields_required_cols = {"field_id", "prompt", "type", "constraint"}
        missing_field_cols = sorted(fields_required_cols - set(fields_reader.fieldnames or ()))
        if missing_field_cols:
            errors.append(
                PolicyValidationErrorItem(
                    file=fields_file,
                    line=1,
                    identifier=None,
                    code="MISSING_REQUIRED_COLUMN",
                    message=f"Missing required column(s): {', '.join(missing_field_cols)}.",
                )
            )
        else:
            for row in fields_reader:
                line_no = fields_reader.line_num
                fid = (row.get("field_id") or "").strip()
                prompt = (row.get("prompt") or "").strip()
                ftype_raw = (row.get("type") or "").strip()
                constraint = (row.get("constraint") or "").strip()
                if not fid or not _FIELD_ID_RE.fullmatch(fid):
                    errors.append(
                        PolicyValidationErrorItem(
                            file=fields_file,
                            line=line_no,
                            identifier=fid or None,
                            code="INVALID_FIELD_ID",
                            message=f"Invalid field_id {fid!r}.",
                        )
                    )
                    continue
                if fid in fields:
                    errors.append(
                        PolicyValidationErrorItem(
                            file=fields_file,
                            line=line_no,
                            identifier=fid,
                            code="DUPLICATE_FIELD_ID",
                            message=f"Duplicate field_id {fid}.",
                        )
                    )
                    continue
                if not prompt:
                    errors.append(
                        PolicyValidationErrorItem(
                            file=fields_file,
                            line=line_no,
                            identifier=fid,
                            code="MISSING_FIELD_PROMPT",
                            message=f"Field {fid} requires a nonblank prompt.",
                        )
                    )
                    continue
                try:
                    ftype = DynamicFieldType(ftype_raw)
                except ValueError:
                    errors.append(
                        PolicyValidationErrorItem(
                            file=fields_file,
                            line=line_no,
                            identifier=fid,
                            code="INVALID_FIELD_TYPE",
                            message=f"Unsupported field type {ftype_raw!r} for {fid}.",
                        )
                    )
                    continue

                min_val: int | None = None
                max_val: int | None = None
                options: tuple[str, ...] = ()
                if ftype is DynamicFieldType.INTEGER:
                    m = _INT_RANGE_RE.fullmatch(constraint)
                    if not m:
                        errors.append(
                            PolicyValidationErrorItem(
                                file=fields_file,
                                line=line_no,
                                identifier=fid,
                                code="INVALID_INTEGER_RANGE",
                                message=f"Integer field {fid} requires min..max range, got {constraint!r}.",
                            )
                        )
                        continue
                    min_val, max_val = int(m.group(1)), int(m.group(2))
                    if min_val > max_val:
                        errors.append(
                            PolicyValidationErrorItem(
                                file=fields_file,
                                line=line_no,
                                identifier=fid,
                                code="INVALID_INTEGER_RANGE",
                                message=f"Integer field {fid} minimum ({min_val}) exceeds maximum ({max_val}).",
                            )
                        )
                        continue
                elif ftype is DynamicFieldType.ENUM:
                    raw_opts = [opt.strip() for opt in constraint.split("|")]
                    if not raw_opts or any(not opt for opt in raw_opts) or len(set(raw_opts)) != len(raw_opts):
                        errors.append(
                            PolicyValidationErrorItem(
                                file=fields_file,
                                line=line_no,
                                identifier=fid,
                                code="INVALID_ENUM_DEFINITION",
                                message=f"Enum field {fid} requires unique nonblank pipe-separated options.",
                            )
                        )
                        continue
                    options = tuple(raw_opts)
                else:
                    if constraint:
                        errors.append(
                            PolicyValidationErrorItem(
                                file=fields_file,
                                line=line_no,
                                identifier=fid,
                                code="INVALID_FIELD_CONSTRAINT",
                                message=f"Field {fid} of type {ftype.value} must not have a constraint.",
                            )
                        )
                        continue

                fields[fid] = DynamicFieldDefinition(
                    field_id=fid,
                    prompt=prompt,
                    type=ftype,
                    required=True,
                    minimum=min_val,
                    maximum=max_val,
                    options=options,
                )

    # ------------------------------------------------------------------
    # 3. grievance_category_master.csv
    # ------------------------------------------------------------------
    categories: dict[str, PolicyCategoryRecord] = {}
    cat_file = "grievance_category_master.csv"
    cat_reader = csv.DictReader(io.StringIO(csv_texts[cat_file].lstrip("\ufeff")))
    cat_headers = set(cat_reader.fieldnames or ())
    cat_required_cols = {
        "category_id",
        "category",
        "subcategory",
        "responsible_department_id",
        "responsible_department",
        "default_assignee",
        "sla_days",
        "sensitive",
        "identity_hiding",
        "default_priority",
        "auto_resolution_allowed",
        "policy_note",
    }
    ver_num = int(version_clean[1:])
    if require_all_four_files:
        cat_required_cols = cat_required_cols | {"required_fields"}
    if ver_num >= 3:
        cat_required_cols = cat_required_cols | {"evidence_mode"}
    if ver_num >= 4:
        cat_required_cols = cat_required_cols | {"escalation_hours"}
    missing_cat_cols = sorted(cat_required_cols - cat_headers)
    has_evidence_mode_col = "evidence_mode" in cat_headers
    has_escalation_col = "escalation_hours" in cat_headers

    if missing_cat_cols:
        errors.append(
            PolicyValidationErrorItem(
                file=cat_file,
                line=1,
                identifier=None,
                code="MISSING_REQUIRED_COLUMN",
                message=f"Missing required column(s): {', '.join(missing_cat_cols)}.",
            )
        )
    else:
        for row in cat_reader:
            line_no = cat_reader.line_num
            cid = (row.get("category_id") or "").strip()
            if not cid:
                errors.append(
                    PolicyValidationErrorItem(
                        file=cat_file,
                        line=line_no,
                        identifier=None,
                        code="MISSING_CATEGORY_ID",
                        message="category_id must not be blank.",
                    )
                )
                continue
            if cid in categories:
                errors.append(
                    PolicyValidationErrorItem(
                        file=cat_file,
                        line=line_no,
                        identifier=cid,
                        code="DUPLICATE_CATEGORY_ID",
                        message=f"Duplicate category_id {cid}.",
                    )
                )
                continue

            row_ok = True
            dept_id = (row.get("responsible_department_id") or "").strip()
            if dept_id not in departments:
                errors.append(
                    PolicyValidationErrorItem(
                        file=cat_file,
                        line=line_no,
                        identifier=cid,
                        code="UNKNOWN_DEPARTMENT",
                        message=f"Department {dept_id} does not exist.",
                    )
                )
                row_ok = False

            sla_days = _parse_positive_int(row.get("sla_days"))
            if sla_days is None:
                errors.append(
                    PolicyValidationErrorItem(
                        file=cat_file,
                        line=line_no,
                        identifier=cid,
                        code="INVALID_SLA_DAYS",
                        message=f"Category {cid} sla_days must be a positive integer.",
                    )
                )
                row_ok = False

            sensitive = _parse_csv_bool(row.get("sensitive"))
            identity_hiding = _parse_csv_bool(row.get("identity_hiding"))
            auto_allowed = _parse_csv_bool(row.get("auto_resolution_allowed"))
            if sensitive is None or identity_hiding is None or auto_allowed is None:
                errors.append(
                    PolicyValidationErrorItem(
                        file=cat_file,
                        line=line_no,
                        identifier=cid,
                        code="INVALID_BOOLEAN",
                        message=f"Category {cid} boolean flags must be True or False.",
                    )
                )
                row_ok = False
            elif (sensitive or identity_hiding) and auto_allowed:
                errors.append(
                    PolicyValidationErrorItem(
                        file=cat_file,
                        line=line_no,
                        identifier=cid,
                        code="UNSAFE_AUTO_RESOLUTION",
                        message=f"Protected category {cid} cannot allow automatic resolution.",
                    )
                )
                row_ok = False

            priority = (row.get("default_priority") or "").strip().upper()
            if priority not in SUPPORTED_PRIORITIES:
                errors.append(
                    PolicyValidationErrorItem(
                        file=cat_file,
                        line=line_no,
                        identifier=cid,
                        code="INVALID_PRIORITY",
                        message=f"Category {cid} has unsupported priority {priority!r}.",
                    )
                )
                row_ok = False

            req_fields_raw = (row.get("required_fields") or "").strip()
            req_field_ids: list[str] = []
            if req_fields_raw:
                for token in req_fields_raw.split("|"):
                    fid = token.strip()
                    if not fid:
                        errors.append(
                            PolicyValidationErrorItem(
                                file=cat_file,
                                line=line_no,
                                identifier=cid,
                                code="INVALID_REQUIRED_FIELDS",
                                message=f"Category {cid} contains an empty required_fields entry.",
                            )
                        )
                        row_ok = False
                    elif fid not in fields:
                        errors.append(
                            PolicyValidationErrorItem(
                                file=cat_file,
                                line=line_no,
                                identifier=cid,
                                code="UNKNOWN_FIELD",
                                message=f"Field {fid} does not exist in fields.csv.",
                            )
                        )
                        row_ok = False
                    elif fid in req_field_ids:
                        errors.append(
                            PolicyValidationErrorItem(
                                file=cat_file,
                                line=line_no,
                                identifier=cid,
                                code="DUPLICATE_REQUIRED_FIELD",
                                message=f"Category {cid} lists duplicate required field {fid}.",
                            )
                        )
                        row_ok = False
                    else:
                        req_field_ids.append(fid)

            ev_mode = EvidenceMode.ORIGINAL
            if has_evidence_mode_col:
                ev_raw = (row.get("evidence_mode") or "").strip()
                if ev_raw == EvidenceMode.BEFORE_AFTER.value:
                    ev_mode = EvidenceMode.BEFORE_AFTER
                elif ev_raw == EvidenceMode.OFFICER_NOTE.value:
                    ev_mode = EvidenceMode.OFFICER_NOTE
                else:
                    errors.append(
                        PolicyValidationErrorItem(
                            file=cat_file,
                            line=line_no,
                            identifier=cid,
                            code="INVALID_EVIDENCE_MODE",
                            message=f"Category {cid} has invalid evidence_mode {ev_raw!r}.",
                        )
                    )
                    row_ok = False

            sup_hours, senior_hours = 24, 12
            if has_escalation_col:
                esc_raw = (row.get("escalation_hours") or "").strip()
                parts = esc_raw.split("|")
                if len(parts) != 2:
                    errors.append(
                        PolicyValidationErrorItem(
                            file=cat_file,
                            line=line_no,
                            identifier=cid,
                            code="INVALID_ESCALATION_HOURS",
                            message=f"Category {cid} escalation_hours must be 'supervisor|senior', got {esc_raw!r}.",
                        )
                    )
                    row_ok = False
                else:
                    parsed_sup = _parse_positive_int(parts[0])
                    parsed_sen = _parse_positive_int(parts[1])
                    if parsed_sup is None or parsed_sen is None:
                        errors.append(
                            PolicyValidationErrorItem(
                                file=cat_file,
                                line=line_no,
                                identifier=cid,
                                code="INVALID_ESCALATION_HOURS",
                                message=f"Category {cid} escalation_hours values must be positive integers.",
                            )
                        )
                        row_ok = False
                    else:
                        sup_hours, senior_hours = parsed_sup, parsed_sen

            if not row_ok:
                continue

            assert sla_days is not None
            assert sensitive is not None and identity_hiding is not None and auto_allowed is not None
            dept_rec = departments[dept_id]
            categories[cid] = PolicyCategoryRecord(
                category_id=cid,
                category=(row.get("category") or "").strip(),
                subcategory=(row.get("subcategory") or "").strip(),
                responsible_department_id=dept_id,
                responsible_department=(row.get("responsible_department") or "").strip() or dept_rec.department_name,
                default_assignee=(row.get("default_assignee") or "").strip()
                or f"{dept_rec.department_name} - Duty Officer (Demo)",
                sla_days=sla_days,
                sensitive=sensitive,
                identity_hiding=identity_hiding,
                default_priority=priority,
                auto_resolution_allowed=auto_allowed,
                policy_note=(row.get("policy_note") or "").strip(),
                required_field_ids=tuple(req_field_ids),
                evidence_mode=ev_mode,
                supervisor_hours=sup_hours,
                senior_officer_hours=senior_hours,
            )

    # ------------------------------------------------------------------
    # 4. local_rules.csv
    # ------------------------------------------------------------------
    local_rules: dict[tuple[str, str], PolicyLocalRuleRecord] = {}
    if "local_rules.csv" in csv_texts:
        rules_file = "local_rules.csv"
        rules_reader = csv.DictReader(io.StringIO(csv_texts[rules_file].lstrip("\ufeff")))
        rules_required_cols = {"category_id", "taluka", "department_id", "sla_days", "require_review"}
        missing_rule_cols = sorted(rules_required_cols - set(rules_reader.fieldnames or ()))
        if missing_rule_cols:
            errors.append(
                PolicyValidationErrorItem(
                    file=rules_file,
                    line=1,
                    identifier=None,
                    code="MISSING_REQUIRED_COLUMN",
                    message=f"Missing required column(s): {', '.join(missing_rule_cols)}.",
                )
            )
        else:
            for row in rules_reader:
                line_no = rules_reader.line_num
                cid = (row.get("category_id") or "").strip()
                taluka = (row.get("taluka") or "").strip()
                dept_id = (row.get("department_id") or "").strip()
                rule_ident = f"{cid}:{taluka}"
                rule_ok = True
                if cid not in categories:
                    errors.append(
                        PolicyValidationErrorItem(
                            file=rules_file,
                            line=line_no,
                            identifier=rule_ident,
                            code="UNKNOWN_CATEGORY",
                            message=f"Category {cid} does not exist in grievance_category_master.csv.",
                        )
                    )
                    rule_ok = False
                if taluka not in allowed_talukas:
                    errors.append(
                        PolicyValidationErrorItem(
                            file=rules_file,
                            line=line_no,
                            identifier=rule_ident,
                            code="INVALID_TALUKA",
                            message=f"Taluka {taluka!r} is not a supported Nanded district taluka.",
                        )
                    )
                    rule_ok = False
                if dept_id not in departments:
                    errors.append(
                        PolicyValidationErrorItem(
                            file=rules_file,
                            line=line_no,
                            identifier=rule_ident,
                            code="UNKNOWN_DEPARTMENT",
                            message=f"Department {dept_id} does not exist.",
                        )
                    )
                    rule_ok = False
                sla_days = _parse_positive_int(row.get("sla_days"))
                if sla_days is None:
                    errors.append(
                        PolicyValidationErrorItem(
                            file=rules_file,
                            line=line_no,
                            identifier=rule_ident,
                            code="INVALID_SLA_DAYS",
                            message=f"Local rule {rule_ident} sla_days must be a positive integer.",
                        )
                    )
                    rule_ok = False
                req_rev = _parse_csv_bool(row.get("require_review"))
                if req_rev is None:
                    errors.append(
                        PolicyValidationErrorItem(
                            file=rules_file,
                            line=line_no,
                            identifier=rule_ident,
                            code="INVALID_BOOLEAN",
                            message=f"Local rule {rule_ident} require_review must be True or False.",
                        )
                    )
                    rule_ok = False

                key = (cid, taluka)
                if key in local_rules:
                    errors.append(
                        PolicyValidationErrorItem(
                            file=rules_file,
                            line=line_no,
                            identifier=rule_ident,
                            code="DUPLICATE_LOCAL_RULE",
                            message=f"Duplicate local rule for ({cid}, {taluka}).",
                        )
                    )
                    rule_ok = False

                if not rule_ok:
                    continue
                assert sla_days is not None and req_rev is not None
                local_rules[key] = PolicyLocalRuleRecord(
                    category_id=cid,
                    taluka_name=taluka,
                    department_id=dept_id,
                    sla_days=sla_days,
                    require_review=req_rev,
                )

    if errors:
        return PolicyLoadResult(
            valid=False,
            requested_version=version_clean,
            snapshot=None,
            errors=tuple(errors),
        )

    dept_assignees: dict[str, str] = {
        dept_id: f"{dept.department_name} - Duty Officer (Demo)"
        for dept_id, dept in departments.items()
    }
    for cat in categories.values():
        if cat.responsible_department_id in dept_assignees and cat.default_assignee:
            dept_assignees[cat.responsible_department_id] = cat.default_assignee

    fp = compute_snapshot_fingerprint(
        policy_version=version_clean,
        departments=departments,
        categories=categories,
        local_rules=local_rules,
        fields=fields,
    )
    snapshot = PolicySnapshot(
        policy_version=version_clean,
        snapshot_fingerprint=fp,
        departments=departments,
        categories=categories,
        local_rules=local_rules,
        fields=fields,
        department_assignees=dept_assignees,
    )
    if enforce_completeness:
        comp_errors = validate_snapshot_completeness(snapshot)
        if comp_errors:
            return PolicyLoadResult(
                valid=False,
                requested_version=version_clean,
                snapshot=None,
                errors=comp_errors,
            )
    return PolicyLoadResult(
        valid=True,
        requested_version=version_clean,
        snapshot=snapshot,
        errors=(),
    )


def load_policy_snapshot_from_dir(
    directory: Path | str,
    *,
    policy_version: str | None = None,
    allowed_talukas: frozenset[str] = CANONICAL_NANDED_TALUKAS,
    require_all_four_files: bool = True,
    enforce_completeness: bool = False,
) -> PolicyLoadResult:
    """Load and validate a complete replacement policy snapshot from a folder."""
    base = Path(directory)
    version = policy_version or base.name
    csv_texts: dict[str, str] = {}
    for fname in REQUIRED_SNAPSHOT_FILES:
        fpath = base / fname
        if fpath.is_file():
            csv_texts[fname] = fpath.read_text(encoding="utf-8-sig")
    return load_policy_snapshot_from_csv_texts(
        policy_version=version,
        csv_texts=csv_texts,
        allowed_talukas=allowed_talukas,
        require_all_four_files=require_all_four_files,
        enforce_completeness=enforce_completeness,
    )


def load_v1_baseline_snapshot(
    raw_data_dir: Path | str | None = None,
) -> PolicySnapshot:
    """Load the original V1 baseline CSVs from data/raw without modifying them."""
    base = (
        Path(raw_data_dir)
        if raw_data_dir is not None
        else Path(__file__).resolve().parents[4] / "data" / "raw"
    )
    res = load_policy_snapshot_from_dir(
        base,
        policy_version="V1",
        require_all_four_files=False,
    )
    if not res.valid or res.snapshot is None:
        raise RuntimeError(f"Failed to load baseline V1 snapshot: {res.errors}")
    return res.snapshot


def load_policy_snapshot_from_zip(
    zip_bytes: bytes,
    *,
    requested_version: str,
    allowed_talukas: frozenset[str] = CANONICAL_NANDED_TALUKAS,
    enforce_completeness: bool = False,
) -> PolicyLoadResult:
    """Safely extract and validate one policy version snapshot from an uploaded ZIP archive.

    Guards against path traversal, symlinks, zip bombs, ambiguous duplicate entries,
    and automatically ignores ``policy_cases.csv`` evaluation files.
    """
    version_clean = requested_version.strip()
    if len(zip_bytes) > MAX_ZIP_COMPRESSED_BYTES:
        return PolicyLoadResult(
            valid=False,
            requested_version=version_clean,
            snapshot=None,
            errors=(
                PolicyValidationErrorItem(
                    file="archive",
                    line=None,
                    identifier=None,
                    code="ARCHIVE_TOO_LARGE",
                    message=f"Archive exceeds maximum compressed size of {MAX_ZIP_COMPRESSED_BYTES} bytes.",
                ),
            ),
        )

    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r")
    except zipfile.BadZipFile:
        return PolicyLoadResult(
            valid=False,
            requested_version=version_clean,
            snapshot=None,
            errors=(
                PolicyValidationErrorItem(
                    file="archive",
                    line=None,
                    identifier=None,
                    code="INVALID_ARCHIVE",
                    message="Uploaded file is not a valid ZIP archive.",
                ),
            ),
        )

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            return PolicyLoadResult(
                valid=False,
                requested_version=version_clean,
                snapshot=None,
                errors=(
                    PolicyValidationErrorItem(
                        file="archive",
                        line=None,
                        identifier=None,
                        code="ARCHIVE_TOO_MANY_ENTRIES",
                        message=f"Archive exceeds maximum entry count ({MAX_ZIP_ENTRIES}).",
                    ),
                ),
            )

        total_uncompressed = 0
        # Map candidate directory prefix -> {basename: ZipInfo}
        folders: dict[str, dict[str, zipfile.ZipInfo]] = {}

        for info in infos:
            raw_name = info.filename
            # Reject backslashes, absolute paths, drive letters, traversal, or symlinks
            if "\\" in raw_name or raw_name.startswith("/") or ":" in raw_name:
                return PolicyLoadResult(
                    valid=False,
                    requested_version=version_clean,
                    snapshot=None,
                    errors=(
                        PolicyValidationErrorItem(
                            file="archive",
                            line=None,
                            identifier=raw_name[:120],
                            code="UNSAFE_ARCHIVE_PATH",
                            message="Archive entry contains disallowed path syntax.",
                        ),
                    ),
                )
            posix = PurePosixPath(raw_name)
            if ".." in posix.parts:
                return PolicyLoadResult(
                    valid=False,
                    requested_version=version_clean,
                    snapshot=None,
                    errors=(
                        PolicyValidationErrorItem(
                            file="archive",
                            line=None,
                            identifier=raw_name[:120],
                            code="UNSAFE_ARCHIVE_PATH",
                            message="Archive entry contains path traversal segments.",
                        ),
                    ),
                )
            # Check UNIX symlink mode bits (0o120000)
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                return PolicyLoadResult(
                    valid=False,
                    requested_version=version_clean,
                    snapshot=None,
                    errors=(
                        PolicyValidationErrorItem(
                            file="archive",
                            line=None,
                            identifier=raw_name[:120],
                            code="UNSAFE_ARCHIVE_SYMLINK",
                            message="Symbolic links are forbidden in policy archives.",
                        ),
                    ),
                )
            if info.is_dir():
                continue

            total_uncompressed += info.file_size
            if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                return PolicyLoadResult(
                    valid=False,
                    requested_version=version_clean,
                    snapshot=None,
                    errors=(
                        PolicyValidationErrorItem(
                            file="archive",
                            line=None,
                            identifier=None,
                            code="ARCHIVE_EXPANSION_LIMIT",
                            message="Archive uncompressed size exceeds maximum limit.",
                        ),
                    ),
                )

            # Skip macOS junk and evaluation files
            if "__MACOSX" in posix.parts or posix.name == "policy_cases.csv":
                continue
            if posix.name not in REQUIRED_SNAPSHOT_FILES:
                continue

            parent_key = "" if str(posix.parent) == "." else str(posix.parent)
            bucket = folders.setdefault(parent_key, {})
            if posix.name in bucket:
                return PolicyLoadResult(
                    valid=False,
                    requested_version=version_clean,
                    snapshot=None,
                    errors=(
                        PolicyValidationErrorItem(
                            file=posix.name,
                            line=None,
                            identifier=raw_name[:120],
                            code="AMBIGUOUS_ARCHIVE_ENTRY",
                            message=f"Duplicate operational file {posix.name} found in archive.",
                        ),
                    ),
                )
            bucket[posix.name] = info

        if not folders:
            return PolicyLoadResult(
                valid=False,
                requested_version=version_clean,
                snapshot=None,
                errors=(
                    PolicyValidationErrorItem(
                        file="archive",
                        line=None,
                        identifier=None,
                        code="MISSING_REQUIRED_FILE",
                        message="Archive contains none of the required policy CSV files.",
                    ),
                ),
            )

        # Select folder: exact version folder match (e.g. "V3" or "HackFusion_Policy_Updates/V3")
        selected_bucket: dict[str, zipfile.ZipInfo] | None = None
        matching_version_folders = [
            key
            for key in folders
            if key and PurePosixPath(key).name == version_clean
        ]
        if len(matching_version_folders) == 1:
            selected_bucket = folders[matching_version_folders[0]]
        elif len(matching_version_folders) > 1:
            return PolicyLoadResult(
                valid=False,
                requested_version=version_clean,
                snapshot=None,
                errors=(
                    PolicyValidationErrorItem(
                        file="archive",
                        line=None,
                        identifier=version_clean,
                        code="AMBIGUOUS_ARCHIVE_VERSION",
                        message=f"Multiple folders match requested version {version_clean}.",
                    ),
                ),
            )
        elif len(folders) == 1:
            only_key = next(iter(folders))
            # Allow flat root archive ("") or a single wrapper folder whose name is not a conflicting version
            only_name = PurePosixPath(only_key).name if only_key else ""
            if only_name and re.fullmatch(r"V[1-9][0-9]*", only_name) and only_name != version_clean:
                return PolicyLoadResult(
                    valid=False,
                    requested_version=version_clean,
                    snapshot=None,
                    errors=(
                        PolicyValidationErrorItem(
                            file="archive",
                            line=None,
                            identifier=version_clean,
                            code="VERSION_FOLDER_MISMATCH",
                            message=f"Archive contains {only_name} but requested version was {version_clean}.",
                        ),
                    ),
                )
            selected_bucket = folders[only_key]
        else:
            return PolicyLoadResult(
                valid=False,
                requested_version=version_clean,
                snapshot=None,
                errors=(
                    PolicyValidationErrorItem(
                        file="archive",
                        line=None,
                        identifier=version_clean,
                        code="VERSION_NOT_FOUND",
                        message=f"Requested version folder {version_clean} was not found in archive.",
                    ),
                ),
            )

        csv_texts: dict[str, str] = {}
        extracted_bytes = 0
        for fname, info in selected_bucket.items():
            raw = zf.read(info)
            extracted_bytes += len(raw)
            if extracted_bytes > MAX_ZIP_UNCOMPRESSED_BYTES:
                return PolicyLoadResult(
                    valid=False,
                    requested_version=version_clean,
                    snapshot=None,
                    errors=(
                        PolicyValidationErrorItem(
                            file=fname,
                            line=None,
                            identifier=None,
                            code="ARCHIVE_EXPANSION_LIMIT",
                            message="Archive exceeded uncompressed byte limit during extraction.",
                        ),
                    ),
                )
            try:
                csv_texts[fname] = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                return PolicyLoadResult(
                    valid=False,
                    requested_version=version_clean,
                    snapshot=None,
                    errors=(
                        PolicyValidationErrorItem(
                            file=fname,
                            line=None,
                            identifier=None,
                            code="INVALID_ENCODING",
                            message=f"File {fname} must be UTF-8 encoded.",
                        ),
                    ),
                )

    return load_policy_snapshot_from_csv_texts(
        policy_version=version_clean,
        csv_texts=csv_texts,
        allowed_talukas=allowed_talukas,
        require_all_four_files=True,
        enforce_completeness=enforce_completeness,
    )
