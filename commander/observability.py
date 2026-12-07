from __future__ import annotations

import json
import os
import traceback
from copy import deepcopy
from typing import Any, Dict, Optional

from workflow_state_store import utc_now_iso


def exception_diagnostics(exc: BaseException, *, limit: Optional[int] = None) -> Dict[str, Any]:
    """Build a bounded, serializable server-side exception record."""
    if limit is None:
        limit = int(os.environ.get("A2A_TRACEBACK_MAX_CHARS", "20000"))
    formatted = "".join(
        traceback.TracebackException.from_exception(exc, capture_locals=False).format()
    )
    if limit > 0 and len(formatted) > limit:
        formatted = f"{formatted[:limit]}\n... traceback truncated ..."
    return {
        "error": str(exc),
        "error_type": type(exc).__name__,
        "traceback": formatted,
    }


def build_trace_event(event_type: str, **fields: Any) -> Dict[str, Any]:
    event = {
        "ts": utc_now_iso(),
        "event_type": event_type,
    }
    event.update({key: deepcopy(value) for key, value in fields.items() if value is not None})
    return event


def log_event(event_type: str, **fields: Any) -> Dict[str, Any]:
    event = build_trace_event(event_type, **fields)
    print(f"[A2A_EVENT] {json.dumps(event, ensure_ascii=False, sort_keys=True)}")
    return event


def append_trace(
    context: Dict[str, Any],
    event_type: str,
    *,
    limit: Optional[int] = 500,
    **fields: Any,
) -> Dict[str, Any]:
    event = build_trace_event(event_type, **fields)
    trace = list(context.get("trace", []))
    trace.append(event)
    if limit and len(trace) > limit:
        trace = trace[-limit:]
    context["trace"] = trace
    if event_type == "agent_selection_decided":
        # Keep dispatch-time decisions after the ordinary trace tail rotates.
        context.setdefault("selection_events", []).append(deepcopy(event))
    recovery_types = {
        "agent_heartbeat_lost", "agent_marked_unavailable", "agent_failover_reassigning",
        "agent_late_response_ignored", "agent_call_attempt", "agent_call_completed", "agent_result_applied",
    }
    impacted = any(row.get("work_item") == fields.get("work_item")
                   for row in context.get("recovery_events", []))
    if event_type in recovery_types and (impacted or event_type in {
        "agent_heartbeat_lost", "agent_marked_unavailable", "agent_failover_reassigning"
    }):
        # Separate compact evidence survives the ordinary 500-event trace tail.
        context.setdefault("recovery_events", []).append({
            key: deepcopy(value) for key, value in event.items()
            if key in {"ts", "event_type", "workflow_id", "work_item", "role", "target",
                       "failed_target", "status", "error", "attempt", "demo_injected"}
        })
    try:
        from opentelemetry import trace as otel_trace

        span = otel_trace.get_current_span()
        if span and span.is_recording():
            span.add_event(event_type, {
                key: value
                for key, value in fields.items()
                if isinstance(value, (str, bool, int, float))
            })
    except Exception:
        pass
    return event
