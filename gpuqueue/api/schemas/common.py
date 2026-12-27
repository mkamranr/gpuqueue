"""Schemas shared by every endpoint."""

from typing import Any

from pydantic import BaseModel


class ErrorBody(BaseModel):
    code: str
    """Stable and machine-readable."""
    message: str
    details: dict[str, Any] = {}


class ErrorResponse(BaseModel):
    error: ErrorBody


class Pagination(BaseModel):
    total: int
    limit: int
    offset: int
