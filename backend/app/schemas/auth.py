"""Pydantic schemas for authentication, user identity, and auth error responses."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.security import validate_password_policy


class SignupRequest(BaseModel):
    """Public fan registration payload (rejects unknown fields including role)."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    name: str = Field(min_length=1, max_length=120)

    @field_validator("password")
    @classmethod
    def check_password(cls, value: str) -> str:
        return validate_password_policy(value)

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Name cannot be blank.")
        return cleaned


class LoginRequest(BaseModel):
    """Email/password login payload."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UserPublicResponse(BaseModel):
    """Safe public representation of a user (never exposes password_hash)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    name: str
    role: Literal["fan", "admin"]


class AuthResponse(BaseModel):
    """Response payload for signup and login endpoints."""

    token: str
    user: UserPublicResponse


class ErrorResponse(BaseModel):
    """Standard sanitized error response payload."""

    detail: str


class WsTicketRequest(BaseModel):
    """Optional match binding when minting a short-lived WebSocket ticket."""

    model_config = ConfigDict(extra="forbid")

    match_id: str | None = Field(default=None, min_length=1, max_length=160)


class WsTicketResponse(BaseModel):
    """Opaque single-use ticket for browser WebSocket handshake authentication."""

    ticket: str
    expires_in: int
