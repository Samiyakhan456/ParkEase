"""Risk API models (spec 8.14)."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

FlagStatus = Literal["OPEN", "REVIEWED", "DISMISSED", "ACTIONED"]
SubjectType = Literal["user", "host", "booking", "scanner"]


class RiskFlagResponse(BaseModel):
    id: uuid.UUID
    rule_code: str
    subject_type: SubjectType
    subject_id: uuid.UUID
    score: int = Field(description="0 to 100: how strongly the rule matched")
    details: dict[str, Any] | None
    hits: int = Field(description="Events that matched while the flag was open")
    status: FlagStatus
    source: Literal["RULE", "ML"]
    reviewed_by: uuid.UUID | None
    review_note: str | None
    created_at: datetime
    updated_at: datetime
    reviewed_at: datetime | None


class RiskFlagPage(BaseModel):
    items: list[RiskFlagResponse]
    limit: int
    offset: int
    total: int


class ReviewRequest(BaseModel):
    """dismiss: not a problem (DISMISSED); confirm: a real problem, no action (REVIEWED);
    suspend_subject: suspend the account behind it (ACTIONED; RISK-F4)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    action: Literal["dismiss", "confirm", "suspend_subject"]
    note: str = Field(min_length=3, max_length=300)
