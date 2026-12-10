"""Host tables (spec 7.2). Private to the Host module."""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base

HOST_STATUSES = ("NOT_SUBMITTED", "PENDING", "UNDER_REVIEW", "VERIFIED", "REJECTED", "SUSPENDED")
DOCUMENT_TYPES = ("IDENTITY", "OWNERSHIP", "OTHER")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Host(Base):
    __tablename__ = "hosts"
    __table_args__ = (
        CheckConstraint(_in("verification_status", HOST_STATUSES), name="verification_status"),
        CheckConstraint("commission_bps IS NULL OR commission_bps BETWEEN 0 AND 10000", "bps"),
        Index("hosts_verification_status_idx", "verification_status", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), unique=True)
    verification_status: Mapped[str] = mapped_column(
        Text, server_default="NOT_SUBMITTED", default="NOT_SUBMITTED"
    )
    # Fernet ciphertexts (app.core.crypto); the API only ever returns masked forms.
    bank_account_reference_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    identity_number_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    ownership_declaration: Mapped[bool] = mapped_column(server_default="false", default=False)
    ownership_declaration_text: Mapped[str | None] = mapped_column(Text)
    commission_bps: Mapped[int | None]  # NULL = platform default
    # The reason for the latest REJECTED or SUSPENDED status, shown to the host (D18).
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    documents: Mapped[list["HostDocument"]] = relationship(
        back_populates="host", order_by="HostDocument.uploaded_at", lazy="selectin"
    )


class HostDocument(Base):
    __tablename__ = "host_documents"
    __table_args__ = (
        CheckConstraint(_in("doc_type", DOCUMENT_TYPES), name="doc_type"),
        Index("host_documents_host_idx", "host_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    host_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hosts.id"))
    doc_type: Mapped[str] = mapped_column(Text)
    # Key in the private storage root: a random name, never the uploaded file name.
    storage_path: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int]
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    host: Mapped[Host] = relationship(back_populates="documents")
