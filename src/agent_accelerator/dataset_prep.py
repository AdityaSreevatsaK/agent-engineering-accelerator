"""Offline draft preparation and structural coverage checks, not ground-truth approval."""

import csv
import io
import json
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from agent_accelerator.dataset import DEFAULT_DATASET_MAX_BYTES, Case, has_effective_assertion, load_dataset

_CSV_REQUIRED = {"id", "input"}
_CSV_ALLOWED = _CSV_REQUIRED | {"expected_output", "category"}


@dataclass(frozen=True)
class DatasetReview:
    total: int
    covered: int
    uncovered: int
    repeated_inputs: int
    empty_inputs: int


def review_cases(cases: list[Case]) -> DatasetReview:
    covered = sum(has_effective_assertion(case) for case in cases)
    counts = Counter(case.input for case in cases)
    return DatasetReview(
        total=len(cases),
        covered=covered,
        uncovered=len(cases) - covered,
        repeated_inputs=sum(count - 1 for count in counts.values()),
        empty_inputs=sum(not case.input.strip() for case in cases),
    )


def _read_source(path: Path) -> str:
    with path.open("rb") as handle:
        raw = handle.read(DEFAULT_DATASET_MAX_BYTES + 1)
    if len(raw) > DEFAULT_DATASET_MAX_BYTES:
        raise ValueError("source exceeds the dataset byte limit")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("source must be valid UTF-8") from None


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_nonfinite(value: str) -> Any:
    raise ValueError("non-finite JSON number")


def _csv_rows(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        headers = reader.fieldnames or []
        if (
            len(headers) != len(set(headers))
            or not _CSV_REQUIRED <= set(headers)
            or set(headers) - _CSV_ALLOWED
        ):
            raise ValueError("CSV requires id,input; optional columns: expected_output,category")
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"invalid CSV column count near line {reader.line_num}")
            item: dict[str, Any] = {"id": row["id"], "input": row["input"]}
            if row.get("expected_output") not in (None, ""):
                item["expected_output"] = row["expected_output"]
            if row.get("category"):
                item["metadata"] = {"category": row["category"]}
            rows.append(item)
    except csv.Error:
        raise ValueError("malformed CSV or field exceeds parser limit") from None
    return rows


def import_cases(path: Path) -> list[Case]:
    suffix = path.suffix.lower()
    if suffix == ".jsonl":
        cases = load_dataset(path)
    elif suffix in (".csv", ".json"):
        text = _read_source(path)
        if suffix == ".csv":
            rows = _csv_rows(text)
        else:
            try:
                rows = json.loads(
                    text, object_pairs_hook=_reject_duplicate_keys, parse_constant=_reject_nonfinite,
                )
            except (ValueError, RecursionError):
                raise ValueError("source must be valid JSON with unique keys and finite numbers") from None
            if not isinstance(rows, list):
                raise ValueError("JSON source must contain an array of case objects")
        cases = []
        for index, row in enumerate(rows, start=1):
            try:
                cases.append(Case.model_validate(row))
            except ValidationError:
                raise ValueError(f"invalid source case at record {index}") from None
    else:
        raise ValueError("source format must be CSV, JSON or JSONL")
    if not cases:
        raise ValueError("source contains no cases")
    if any(not case.id.strip() for case in cases):
        raise ValueError("case IDs must not be empty")
    if len({case.id for case in cases}) != len(cases):
        raise ValueError("duplicate case IDs")
    return cases


def write_draft(path: Path, cases: list[Case]) -> None:
    """Write a new local draft only; reject linked paths and existing targets."""
    if path.suffix.lower() != ".jsonl":
        raise ValueError("draft output must use .jsonl")
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("draft output must not traverse symbolic links")
    if not path.parent.is_dir():
        raise ValueError("draft output directory must already exist")
    # Validate the entire serialised output before opening the destination.
    payload = bytearray()
    for case in cases:
        line = case.model_dump_json(exclude_unset=True).encode("utf-8") + b"\n"
        if len(payload) + len(line) > DEFAULT_DATASET_MAX_BYTES:
            raise ValueError("draft exceeds the dataset byte limit")
        payload.extend(line)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
    except BaseException:
        # Only remove the newly created file; never overwrite existing drafts.
        path.unlink(missing_ok=True)
        raise
