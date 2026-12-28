"""Domain errors shared by all backend layers."""

from __future__ import annotations

from typing import Any


class ExplorerError(Exception):
    status_code = 400
    code = "explorer_error"

    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class InvalidInputError(ExplorerError):
    status_code = 422
    code = "invalid_input"


class RawFormatError(ExplorerError):
    status_code = 422
    code = "invalid_raw_data"


class NotFoundError(ExplorerError):
    status_code = 404
    code = "not_found"


class ConflictError(ExplorerError):
    status_code = 409
    code = "conflict"


class QueryLimitError(ExplorerError):
    status_code = 413
    code = "query_limit_exceeded"


class StorageInconsistencyError(ExplorerError):
    status_code = 500
    code = "storage_inconsistency"


class CatalogUnavailableError(ExplorerError):
    status_code = 503
    code = "catalog_unavailable"
