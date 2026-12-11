"""Host request and response models. Write models reject unknown fields (spec 16.3).

Sensitive values (identity number, bank account number) are accepted in requests but appear in
responses only masked (`XXXX1234`, HOST-F4).
"""

import uuid
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

HostStatus = Literal[
    "NOT_SUBMITTED", "PENDING", "UNDER_REVIEW", "VERIFIED", "REJECTED", "SUSPENDED"
]
DocumentType = Literal["IDENTITY", "OWNERSHIP", "OTHER"]
# What still stands between a host and submission (HOST-F2, F3, F4, F5).
Requirement = Literal[
    "contact_verification",
    "identity_document",
    "identity_number",
    "bank_account",
    "ownership_declaration",
]


def _compact(value: object) -> object:
    """Drop spaces and dashes people type in long numbers ("1234 5678 9012")."""
    if isinstance(value, str):
        return "".join(ch for ch in value if ch not in " -").upper()
    return value


IdentityNumber = Annotated[
    str,
    BeforeValidator(_compact),
    StringConstraints(pattern=r"^[A-Z0-9]{6,20}$"),
    Field(description="Government identity number (e.g. PAN or Aadhaar)", examples=["ABCDE1234F"]),
]
BankAccountNumber = Annotated[
    str,
    BeforeValidator(_compact),
    StringConstraints(pattern=r"^\d{9,18}$"),
    Field(examples=["50100012345678"]),
]
Ifsc = Annotated[
    str,
    StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Z]{4}0[A-Z0-9]{6}$"),
    Field(description="Indian Financial System Code of the branch", examples=["HDFC0001234"]),
]
HolderName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class _WriteModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BankAccountDetails(_WriteModel):
    account_holder_name: HolderName
    account_number: BankAccountNumber
    ifsc: Ifsc


class VerificationDetailsRequest(_WriteModel):
    """HOST-F2/F4/F5. Submitting (or resubmitting) sends the profile to the admin queue."""

    identity_number: IdentityNumber
    bank_account: BankAccountDetails
    ownership_declaration: bool = Field(
        description="I own these spaces or am authorised to rent them out (must be true)"
    )
    ownership_declaration_text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=10, max_length=2000)
    ]


class HostReviewRequest(_WriteModel):
    action: Literal["start_review", "verify", "reject"]
    reason: Reason | None = Field(default=None, description="Required to reject")

    @model_validator(mode="after")
    def _reason_for_rejection(self) -> Self:
        if self.action == "reject" and self.reason is None:
            raise ValueError("A reason is required to reject a host")
        return self


class HostSuspendRequest(_WriteModel):
    reason: Reason


class HostCommissionRequest(_WriteModel):
    """EARN-R2: the host's own commission rate in basis points, or null for the platform
    default. Both fields are required, so a missing rate is never read as "default"."""

    commission_bps: Annotated[int, Field(ge=0, le=10_000)] | None
    reason: Reason


class BankAccountView(BaseModel):
    account_holder_name: str
    account_number_masked: str = Field(examples=["XXXX5678"])
    ifsc: str


class HostDocumentResponse(BaseModel):
    id: uuid.UUID
    doc_type: DocumentType
    content_type: str
    size_bytes: int
    uploaded_at: datetime


class HostResponse(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    verification_status: HostStatus
    can_publish_listings: bool = Field(description="True when verified (HOST-R1)")
    missing_for_submission: list[Requirement]
    identity_number_masked: str | None
    bank_account: BankAccountView | None
    ownership_declaration: bool
    ownership_declaration_text: str | None
    rejection_reason: str | None = Field(description="Why it was last rejected or suspended")
    verified_at: datetime | None
    documents: list[HostDocumentResponse]
    created_at: datetime
    updated_at: datetime


class HostContact(BaseModel):
    name: str
    email: str | None
    phone: str | None
    phone_verified_at: datetime | None
    email_verified_at: datetime | None


class AdminHostResponse(HostResponse):
    contact: HostContact | None
    commission_bps: int | None


class AdminHostPage(BaseModel):
    items: list[AdminHostResponse]
    limit: int
    offset: int
