"""Additive status and operator-action contract for backend state views."""

from __future__ import annotations


CONTRACT_VERSION = 1
_REVIEW_STATUSES = frozenset({
    "unknown", "needs_review", "waiting_verification", "waiting_source",
    "auth_required", "stale", "agent_offline",
})
_ACTIONS = {
    "delivery": {
        "failed": ("retry",), "unknown": ("reconcile",),
        "needs_review": ("review",),
    },
    "transfer": {
        "unknown": ("reconcile",), "aborted": ("review",),
        "waiting_verification": ("check",),
        "needs_review": ("review",), "failed": ("review",),
    },
    "followup": {
        "waiting_source": ("search_source",),
        "needs_review": ("review",), "auth_required": ("reconnect",),
    },
    "notification": {
        "waiting_verification": ("check",), "needs_review": ("review",),
        "unknown": ("reconcile",), "failed": ("review",),
    },
}


def describe(domain: str, status: str, *, message: str = "", error_code: str = "") -> dict:
    """Return a stable operator-facing projection for one existing status."""
    if not isinstance(domain, str) or not domain.strip():
        raise ValueError("状态域不能为空")
    if not isinstance(status, str) or not status.strip():
        raise ValueError("状态不能为空")
    return {
        "version": CONTRACT_VERSION,
        "domain": domain,
        "status": status,
        "needs_review": status in _REVIEW_STATUSES,
        "actions": list(_ACTIONS.get(domain, {}).get(status, ())),
        "message": message if isinstance(message, str) else "",
        "error_code": error_code if isinstance(error_code, str) else "",
    }


def attach(value: dict, domain: str, *, status_key: str = "status",
           message_key: str = "message", error_key: str = "error_code") -> dict:
    """Attach ``state`` without removing or changing existing response fields."""
    if not isinstance(value, dict):
        raise TypeError("状态对象必须是字典")
    result = dict(value)
    result["state"] = describe(
        domain,
        result.get(status_key, ""),
        message=result.get(message_key, ""),
        error_code=result.get(error_key, ""),
    )
    return result
