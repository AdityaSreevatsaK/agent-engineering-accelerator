"""Versioned JSONL dataset format: one evaluation case per line."""

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

DATASET_FORMAT_VERSION = 1
DEFAULT_DATASET_MAX_BYTES = 64 * 1024 * 1024


class ExpectedToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    match: Literal["exact", "subset"] = "exact"


class ExpectedToolArgs(BaseModel):
    """Some call to `tool` has at least these arguments (a subset match)."""

    model_config = ConfigDict(extra="forbid")

    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


class Case(BaseModel):
    """One evaluation case. Every expectation is optional; only the ones present are checked."""

    model_config = ConfigDict(extra="forbid")

    id: str
    input: str
    expected_output: str | None = None
    output_contains: list[str] | None = None
    output_not_contains: list[str] | None = None
    expected_json_schema: dict[str, Any] | None = None
    # None means "not checked"; an empty list means "no tool may be called".
    expected_tool_calls: list[ExpectedToolCall] | None = None
    allow_extra_tool_calls: bool = False
    # Trajectory checks: independent of expected_tool_calls, each scored separately.
    expected_tools: list[str] | None = None  # each called at least once
    tool_order: list[str] | None = None  # called in this relative order; other calls may interleave
    forbidden_tools: list[str] | None = None  # none of them called
    max_tool_calls: int | None = Field(default=None, ge=0)
    expected_tool_args: list[ExpectedToolArgs] | None = None
    # None means "not checked", but an interrupted run fails unless this is true. LangGraph only.
    expect_interrupt: bool | None = None
    config: dict[str, Any] | None = None  # LangGraph only: merged into the run's "configurable"
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("expected_json_schema")
    @classmethod
    def validate_expected_json_schema(cls, schema: dict[str, Any] | None) -> dict[str, Any] | None:
        """Reject unusable JSON Schemas before an agent or a paid provider runs."""
        if schema is not None:
            try:
                validator_for(schema).check_schema(schema)
            except SchemaError as exc:
                raise ValueError(f"invalid JSON Schema: {exc.message}") from exc
        return schema


def load_dataset(path: Path, *, max_bytes: int = DEFAULT_DATASET_MAX_BYTES) -> list[Case]:
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("dataset byte limit must be a positive integer")
    with path.open("rb") as handle:
        raw = handle.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"{path}: dataset exceeds the {max_bytes}-byte limit")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{path}: dataset is not valid UTF-8") from None
    cases: list[Case] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            cases.append(Case.model_validate_json(line))
        except ValidationError as exc:
            # Error messages and unknown field names can contain raw case content.
            error = exc.errors(include_input=False, include_context=False, include_url=False)[0]
            location = error["loc"]
            field = location[0] if location and location[0] in Case.model_fields else None
            reason = error["type"]
            if field == "expected_json_schema" and reason == "value_error":
                reason = "invalid JSON Schema"
            detail = f"{field}: {reason}" if field else reason
            raise ValueError(f"{path}:{line_no}: invalid case: {detail}") from None
    ids = [c.id for c in cases]
    duplicate_count = sum(count > 1 for count in Counter(ids).values())
    if duplicate_count:
        raise ValueError(f"{path}: duplicate case ids ({duplicate_count} distinct duplicates)")
    if not cases:
        raise ValueError(f"{path}: dataset is empty")
    return cases


def has_effective_assertion(case: Case) -> bool:
    """Whether a case declares at least one non-vacuous deterministic assertion."""
    return (
        case.expected_output is not None
        or any(value.strip() for value in case.output_contains or [])
        or any(value.strip() for value in case.output_not_contains or [])
        or bool(case.expected_json_schema)
        or (case.expected_tool_calls is not None and (
            bool(case.expected_tool_calls) or not case.allow_extra_tool_calls
        ))
        or bool(case.expected_tools or case.tool_order or case.forbidden_tools or case.expected_tool_args)
        or case.max_tool_calls is not None
        or case.expect_interrupt is not None
    )


def dataset_sha256(path: Path) -> str:
    """Line endings are normalized so a Windows checkout (CRLF) hashes the same as the committed file (LF)."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def case_from_metadata(metadata: dict[str, Any]) -> Case:
    return Case.model_validate(metadata["case"])


def case_to_metadata(case: Case) -> dict[str, Any]:
    return {"case": json.loads(case.model_dump_json())}
