from __future__ import annotations

import copy
from typing import Any, Callable, Dict, Awaitable

try:  # LangGraph >= 0.2.57 (and all 1.x) export interrupt from langgraph.types
    from langgraph.types import interrupt
except ImportError:  # pragma: no cover - older LangGraph
    from langgraph.graph import interrupt  # type: ignore[no-redef]

from .client import DharaHILClient, card_copy
from .errors import Denied, NotExecutable, Rejected
from .interceptor import InterceptorAction


ToolCallable = Callable[..., Awaitable[Any]]

_EXECUTABLE = {"APPROVED", "AUTO_ALLOWED"}


async def _confirmed_args(client: DharaHILClient, request_id: str, tool_name: str) -> Dict[str, Any] | None:
    """Return the approved args from the gateway, or raise if it has not approved."""
    state = await client.get_request(request_id)
    status = state.get("status")
    if status not in _EXECUTABLE:
        raise NotExecutable(
            f"DharaHIL has not approved request {request_id} (status={status}); refusing to execute",
            tool_name=tool_name,
            request_id=request_id,
            status=status,
        )
    return state.get("approved_args")


def wrap_tool_with_dharahil(
    tool: ToolCallable,
    *,
    dhara_client: DharaHILClient,
    tool_name: str,
) -> ToolCallable:
    """
    Wrap a LangGraph tool callable so that DharaHIL intercepts execution.

    The wrapper handles the full approval lifecycle including revisions:

    1. Calls ``before_execute`` — if ALLOW, runs immediately; if DENY, raises ``Denied``.
    2. If REQUIRE_APPROVAL, pauses via ``interrupt()`` with the request details.
    3. The orchestrator resumes the graph with a decision payload:
       - ``{"decision": "approve"}`` or ``{"decision": "edit"}`` → confirm the
         gateway status is APPROVED, then execute with the gateway's
         ``approved_args`` (a human may have edited them)
       - ``{"decision": "reject", "note": "..."}`` → raise ``Rejected``
       - ``{"decision": "revise", "revise_input": "...", "updated_args": {...}}``
         → submit updated proposal, then pause again for the next decision
    4. Revision loop repeats until the human approves or rejects.

    Usage::

        wrapped = wrap_tool_with_dharahil(send_email, dhara_client=client, tool_name="send_email")
    """

    async def wrapped_tool(*args: Any, **kwargs: Any) -> Any:
        context: Dict[str, Any] = kwargs.pop("_dhara_context", {})

        original_args = copy.deepcopy(kwargs)
        result = await dhara_client.before_execute(tool_name, kwargs, context)

        if result.action == InterceptorAction.ALLOW:
            return await tool(*args, **kwargs)
        if result.action == InterceptorAction.DENY:
            raise Denied(
                f"DharaHIL denied tool {tool_name}: {result.reason}",
                tool_name=tool_name,
                request_id=result.request_id,
            )

        # REQUIRE_APPROVAL: enter the approval / revision loop.
        request_id = result.request_id
        current_version = 1  # initial version from create_request

        # Track which (request_id, version_from) transitions have been
        # submitted.  On LangGraph replay, previous interrupt() calls
        # return instantly, but submit_proposal_update() would re-execute
        # as a side effect.  This set prevents duplicate POSTs.
        submitted_versions: set[tuple[str, int]] = set()

        # First interrupt: tell the orchestrator we need approval.
        pause_payload = {
            "request_id": request_id,
            "tool_name": tool_name,
            "context": context,
            "expires_at": result.expires_at,
            "type": "approval_required",
        }
        decision_payload = interrupt(pause_payload)

        while True:
            decision = decision_payload.get("decision")

            if decision in ("approve", "edit"):
                # The gateway, not the resume payload, is the source of truth:
                # confirm it recorded the approval and run the exact args the
                # human approved (they may have edited them).
                approved = await _confirmed_args(dhara_client, request_id, tool_name)
                if approved is not None:
                    kwargs.clear()
                    kwargs.update(approved)
                elif decision_payload.get("updated_args"):
                    kwargs.update(decision_payload["updated_args"])
                return await tool(*args, **kwargs)

            if decision == "reject":
                raise Rejected(
                    f"Tool {tool_name} rejected by human: {decision_payload.get('note')}",
                    tool_name=tool_name,
                    request_id=request_id,
                    note=decision_payload.get("note"),
                )

            if decision == "revise":
                # The human wants changes. Extract revision instructions.
                revise_input = decision_payload.get("revise_input", "")
                revise_patch = decision_payload.get("revise_patch", {})
                updated_args = decision_payload.get("updated_args")
                updated_ctx_summary = decision_payload.get("updated_context_summary")

                if updated_args:
                    kwargs.update(updated_args)

                    # Guard against LangGraph replay: skip if we already
                    # submitted this version transition.
                    submit_key = (request_id, current_version)
                    if submit_key not in submitted_versions:
                        redacted_args = card_copy(kwargs, original_args, context.get("card_args"))
                        proposal_resp = await dhara_client.submit_proposal_update(
                            request_id,
                            version_from=current_version,
                            updated_tool_name=tool_name,
                            updated_tool_args=kwargs,
                            updated_tool_args_redacted=redacted_args,
                            updated_context_summary=updated_ctx_summary or context.get("context_summary", ""),
                            updated_risk_level=context.get("risk_level", "MEDIUM"),
                            tags=context.get("tags", []),
                        )
                        current_version = proposal_resp.get("version", current_version + 1)
                        submitted_versions.add(submit_key)

                        # Check if re-evaluated policy auto-resolved.
                        new_status = proposal_resp.get("status")
                        if new_status == "AUTO_ALLOWED":
                            return await tool(*args, **kwargs)
                        if new_status == "AUTO_DENIED":
                            raise Denied(
                                f"DharaHIL denied revised tool {tool_name}: policy auto-denied",
                                tool_name=tool_name,
                                request_id=request_id,
                            )
                    else:
                        # Replay: version was already submitted, just bump.
                        current_version += 1

                    # Still needs approval — interrupt again.
                    pause_payload = {
                        "request_id": request_id,
                        "tool_name": tool_name,
                        "context": context,
                        "expires_at": result.expires_at,
                        "version": current_version,
                        "type": "revised_proposal_pending",
                    }
                    decision_payload = interrupt(pause_payload)
                    continue

                # No updated_args yet — ask the orchestrator to compute them.
                # Interrupt with the revision instructions so the agent can act.
                revision_payload = {
                    "request_id": request_id,
                    "tool_name": tool_name,
                    "context": context,
                    "expires_at": result.expires_at,
                    "version": current_version,
                    "type": "revision_requested",
                    "revise_input": revise_input,
                    "revise_patch": revise_patch,
                    "current_args": dict(kwargs),
                }
                decision_payload = interrupt(revision_payload)
                continue

            raise RuntimeError(f"Invalid decision '{decision}' from DharaHIL")

    return wrapped_tool
