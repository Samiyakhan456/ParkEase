"""Identity request and response models. Write models reject unknown fields (spec 16.3)."""

import re
import uuid
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, model_validator

from app.core.auth import Role

PASSWORD_MIN_LENGTH = 10  # spec 2.3
PASSWORD_MAX_LENGTH = 128
E164 = re.compile(r"^\+[1-9]\d{7,14}$")

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Phone = Annotated[
    str,
    StringConstraints(strip_whitespace=True, pattern=E164.pattern),
    Field(examples=["+919876543210"]),
]
NewPassword = Annotated[
    str, StringConstraints(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)
]
AnyPassword = Annotated[str, StringConstraints(min_length=1, max_length=PASSWORD_MAX_LENGTH)]
Identifier = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=3, max_length=254),
    Field(description="Email address or E.164 phone number", examples=["asha@example.com"]),
]


class _WriteModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RegisterRequest(_WriteModel):
    name: Name
    email: EmailStr | None = None
    phone: Phone | None = None
    password: NewPassword

    @model_validator(mode="after")
    def _email_or_phone(self) -> Self:
        if self.email is None and self.phone is None:
            raise ValueError("Give an email address or a phone number")
        if self.email is not None:
            self.email = self.email.lower()
        return self


class LoginRequest(_WriteModel):
    identifier: Identifier
    password: AnyPassword


class OtpVerifyRequest(_WriteModel):
    code: Annotated[str, StringConstraints(pattern=r"^\d{6}$")]


class ForgotPasswordRequest(_WriteModel):
    identifier: Identifier


class ResetPasswordRequest(_WriteModel):
    token: Annotated[str, StringConstraints(min_length=20, max_length=200)]
    new_password: NewPassword


class UpdateMeRequest(_WriteModel):
    """Changing email, phone or password needs `current_password` (AUTH-R3)."""

    name: Name | None = None
    email: EmailStr | None = None
    phone: Phone | None = None
    new_password: NewPassword | None = None
    current_password: AnyPassword | None = None

    @model_validator(mode="after")
    def _lowercase_email(self) -> Self:
        if self.email is not None:
            self.email = self.email.lower()
        return self


class DeactivateRequest(_WriteModel):
    current_password: AnyPassword


class SuspendRequest(_WriteModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class UserResponse(BaseModel):
    id: uuid.UUID
    name: str
    email: str | None
    phone: str | None
    roles: list[Role]
    status: Literal["ACTIVE", "SUSPENDED", "DEACTIVATED"]
    verification_status: str
    phone_verified_at: datetime | None
    email_verified_at: datetime | None
    created_at: datetime


class AdminUserResponse(UserResponse):
    suspended_reason: str | None


class AdminUserPage(BaseModel):
    items: list[AdminUserResponse]
    limit: int
    offset: int
    total: int


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - not a secret
    expires_in: int = Field(description="Seconds until the access token expires")
    user: UserResponse


class OtpSentResponse(BaseModel):
    expires_in_seconds: int


class AcceptedResponse(BaseModel):
    detail: str
