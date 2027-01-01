"""Audit writing service — the single entry point for trail records.

``record_audit`` is deliberately best-effort: an audit failure must never
break the library operation it observes (borrowing a book matters more than
recording that it was borrowed). Failures are logged for operators.

Action slugs registered here keep naming consistent across call sites.
"""

from __future__ import annotations

import logging

from apps.audit.models import AuditLog

logger = logging.getLogger("library.audit")

# ---------------------------------------------------------------------------
# Action slug registry (dotted: <domain>.<object>.<verb>)
# ---------------------------------------------------------------------------
BOOK_CREATED = "catalog.book.created"
BOOK_UPDATED = "catalog.book.updated"
BOOK_ARCHIVED = "catalog.book.archived"
BOOK_RESTORED = "catalog.book.restored"
COPY_CREATED = "catalog.copy.created"
COPY_STATUS_CHANGED = "catalog.copy.status_changed"

MEMBER_REGISTERED = "members.member.registered"
MEMBER_SUSPENDED = "members.member.suspended"
MEMBER_REACTIVATED = "members.member.reactivated"
MEMBER_EXTENDED = "members.member.extended"

LOAN_ISSUED = "circulation.loan.issued"
LOAN_RETURNED = "circulation.loan.returned"
LOAN_RENEWED = "circulation.loan.renewed"
RESERVATION_CREATED = "circulation.reservation.created"
RESERVATION_CANCELLED = "circulation.reservation.cancelled"
RESERVATION_READY = "circulation.reservation.ready"
RESERVATION_EXPIRED = "circulation.reservation.expired"

FINE_ASSESSED = "finance.fine.assessed"
FINE_UPDATED = "finance.fine.updated"
FINE_VOIDED = "finance.fine.voided"
PAYMENT_RECORDED = "finance.payment.recorded"
PAYMENT_REVERSED = "finance.payment.reversed"

IMPORT_COMMITTED = "imports.batch.committed"

AUTH_LOGIN_FAILED = "auth.login_failed"


def _clean_detail(detail: dict | None) -> dict:
    """Keep details small and JSON-safe; no nested structures, no secrets."""
    if not detail:
        return {}
    cleaned: dict = {}
    for key, value in list(detail.items())[:20]:
        try:
            cleaned[str(key)[:64]] = str(value)[:200]
        except Exception:  # noqa: BLE001 - detail must never break recording
            continue
    return cleaned


def record_audit(
    *,
    action: str,
    actor=None,
    obj=None,
    object_type: str = "",
    object_id: str = "",
    object_repr: str = "",
    detail: dict | None = None,
) -> None:
    """Record one audit event. Never raises.

    ``obj`` fills object_type/id/repr from a model instance when not given
    explicitly. ``actor`` is the responsible User (None for system events).
    """
    try:
        if obj is not None:
            object_type = object_type or type(obj)._meta.label
            object_id = object_id or str(getattr(obj, "pk", ""))
            object_repr = object_repr or str(obj)
        AuditLog.objects.create(
            actor=actor if getattr(actor, "pk", None) else None,
            action=action[:64],
            object_type=object_type[:64],
            object_id=object_id[:64],
            object_repr=object_repr[:200],
            detail=_clean_detail(detail),
        )
    except Exception:  # noqa: BLE001 - auditing must never break the caller
        logger.warning("Audit record failed for action %s.", action)
