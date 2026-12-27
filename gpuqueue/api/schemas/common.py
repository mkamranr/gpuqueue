"""Schemas shared by every endpoint."""

from typing import Any, Final

from pydantic import BaseModel


class ErrorBody(BaseModel):
    code: str
    """Stable and machine-readable."""
    message: str
    details: dict[str, Any] = {}


class ErrorResponse(BaseModel):
    error: ErrorBody


DENIED: Final[dict[int | str, dict[str, Any]]] = {
    401: {"model": ErrorResponse, "description": "No valid key was sent."},
    403: {"model": ErrorResponse, "description": "The key's role does not allow this."},
}


class Pagination(BaseModel):
    total: int
    limit: int
    offset: int
