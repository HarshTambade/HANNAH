"""Errors whose message is safe to show to the caller."""
from __future__ import annotations


class ServiceError(Exception):
    def __init__(self, status: int, message: str, code: str, *, retry_after: int | None = None):
        super().__init__(message)
        self.status, self.message, self.code, self.retry_after = status, message, code, retry_after
