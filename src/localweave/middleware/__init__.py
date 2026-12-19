"""
LocalWeave Middleware.

Request logging and activity tracking for the dashboard.
"""

from localweave.middleware.activity import (
    ActivityLog,
    ActivityLoggingMiddleware,
    activity_log,
)
from localweave.middleware.audit_context import (
    AuditContextMiddleware,
    get_audit_context,
    set_client_id,
    set_client_ip,
    set_request_id,
    set_session_id,
)
from localweave.middleware.body_limit import BodySizeLimitMiddleware
from localweave.middleware.origin_guard import OriginGuardMiddleware
from localweave.middleware.timeout import RequestTimeoutMiddleware

__all__ = [
    "BodySizeLimitMiddleware",
    "OriginGuardMiddleware",
    "ActivityLog",
    "ActivityLoggingMiddleware",
    "activity_log",
    "AuditContextMiddleware",
    "get_audit_context",
    "set_client_id",
    "set_client_ip",
    "set_request_id",
    "set_session_id",
    "RequestTimeoutMiddleware",
]
