"""Shared values and input models for the v0.3 boundary."""

from datetime import UTC, datetime
from enum import Enum
from typing import Annotated, Literal, Self

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator, model_validator

from ..common import unique_ids

ID = Annotated[str, StringConstraints(pattern=r"^\S+$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Count = Annotated[int, Field(strict=True, ge=0)]
ErrorStage = Literal["discovery", "exploration", "profiling", "analysis", "service"]


class ContractModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", validate_default=True, revalidate_instances="always", hide_input_in_errors=True
    )


class RequestContract(ContractModel):
    schema_version: Literal["v0.3"]
    request_id: ID


class Status(str, Enum):
    SUCCESS = "success"
    LIMITED = "limited"
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"


class ErrorDetail(ContractModel):
    stage: ErrorStage
    code: ID
    message: Text
    retryable: bool
    source_id: ID | None = None
    query_id: ID | None = None

    @model_validator(mode="after")
    def validate_reference_kind(self) -> Self:
        if self.query_id is not None and self.stage != "discovery":
            raise ValueError("Only Discovery errors may reference a query")
        if self.source_id is not None and self.stage in {"discovery", "service"}:
            raise ValueError("Discovery and service errors cannot reference an acquired source")
        return self


def validate_stage_errors(errors: list[ErrorDetail], stage: ErrorStage, *, source_ids: set[str] | None = None):
    if any(error.stage != stage for error in errors):
        raise ValueError(f"{stage} errors must originate in the {stage} stage")
    records = {(error.code, error.message, error.retryable, error.source_id, error.query_id) for error in errors}
    if len(records) != len(errors):
        raise ValueError(f"{stage} errors contain duplicate records")
    if source_ids is not None and any(
        error.source_id is not None and error.source_id not in source_ids for error in errors
    ):
        raise ValueError(f"{stage} error references an unknown acquired source")


class SubjectInput(ContractModel):
    name: Text
    organization: Text
    email: SecretStr = Field(exclude=True, repr=False)

    @field_validator("email")
    @classmethod
    def validate_address(cls, value: SecretStr) -> SecretStr:
        address = value.get_secret_value()
        try:
            validate_email(address, check_deliverability=False, allow_display_name=False)
        except EmailNotValidError:
            raise ValueError("Expected one email address") from None
        # The library's normalized result is unsuitable for exact comparison.
        return value


class SubjectRef(ContractModel):
    subject_id: ID
    name: Text
    organization: Text


def require_refs(references, known_ids, label):
    if len(set(references)) != len(references) or not set(references) <= known_ids:
        raise ValueError(f"{label} contains duplicate or unknown references")


def require_same_request(left: RequestContract, right: RequestContract):
    if left.request_id != right.request_id:
        raise ValueError("Contracts must belong to the same request")


def utc_instant(value: datetime) -> datetime:
    # Python's comparison of datetimes sharing a tzinfo ignores fold.
    try:
        return value.astimezone(UTC)
    except OverflowError:
        raise ValueError("Timestamp is outside the supported UTC range") from None
