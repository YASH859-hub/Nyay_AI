"""Read the synthetic pack once. Discard all contact fields before serving."""
import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

RAW = Path(__file__).resolve().parents[3] / "data" / "raw"


class Category(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, str_min_length=1, frozen=True)
    category_id: str
    category: str
    subcategory: str
    responsible_department_id: str
    default_assignee: str
    sla_days: int = Field(gt=0)
    sensitive: bool
    identity_hiding: bool
    auto_resolution_allowed: bool
    default_priority: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    policy_note: str

    @field_validator("sensitive", "identity_hiding", "auto_resolution_allowed", mode="before")
    @classmethod
    def flag(cls, value):
        if type(value) is bool:
            return value
        if str(value).lower() not in ("true", "false"):
            raise ValueError("Expected True or False")
        return value.lower() == "true"


def read_table(path, key):
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        for row in reader:
            identifier = (row.get(key) or "").strip()
            if not identifier or identifier in rows or None in row or None in row.values():
                raise ValueError(f"{path.name} line {reader.line_num}: invalid row or duplicate key")
            rows[identifier] = row
    if not rows:
        raise ValueError(f"{path.name}: no records")
    return rows


@dataclass
class Catalog:
    categories: dict[str, Category]
    departments: dict[str, str]
    history_count: int


def load_catalog(folder=RAW):
    directory = read_table(folder / "department_directory.csv", "department_id")
    departments = {}
    for key, row in directory.items():
        if row["is_real_contact"].lower() != "false" or not row["department_name"].strip():
            raise ValueError(f"Invalid synthetic department {key}")
        departments[key] = row["department_name"]
    master = read_table(folder / "grievance_category_master.csv", "category_id")
    categories = {key: Category.model_validate(row) for key, row in master.items()}
    for key, policy in categories.items():
        if policy.responsible_department_id not in departments:
            raise ValueError(f"Missing department for {key}")
    history = read_table(folder / "mock_grievance_history.csv", "grievance_id")
    for key, row in history.items():
        if row["category_id"] not in categories or row["department_id"] not in departments:
            raise ValueError(f"Unmapped history record {key}")
    return Catalog(categories, departments, len(history))
