"""Typed "not approved" errors. All subclass RuntimeError for backward compatibility."""
from __future__ import annotations

from typing import Optional


class NotApproved(RuntimeError):
    """The tool did not run because it was not approved."""

    def __init__(
        self, message: str, *, tool_name: Optional[str] = None, request_id: Optional[str] = None
    ) -> None:
        super().__init__(message)
        self.tool_name = tool_name
        self.request_id = request_id


class Rejected(NotApproved):
    """A human rejected the request."""

    def __init__(
        self,
        message: str,
        *,
        tool_name: Optional[str] = None,
        request_id: Optional[str] = None,
        note: Optional[str] = None,
    ) -> None:
        super().__init__(message, tool_name=tool_name, request_id=request_id)
        self.note = note


class Denied(NotApproved):
    """Policy denied the call."""


class NotExecutable(NotApproved):
    """The gateway status does not permit execution (for example, expired)."""

    def __init__(
        self,
        message: str,
        *,
        tool_name: Optional[str] = None,
        request_id: Optional[str] = None,
        status: Optional[str] = None,
    ) -> None:
        super().__init__(message, tool_name=tool_name, request_id=request_id)
        self.status = status
