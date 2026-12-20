"""Masked previews: ToolContext.card_args replaces the card copy, never tool_args."""
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from dharahil.client import DharaHILClient
from dharahil.context import ToolContext
from dharahil.redaction import MASK, redact

ARGS = {"to": "adam@example.com", "body": "made-up private text", "password": "made-up"}
PREVIEWS = {"to": "ad***@example.com", "body": "20 characters", "password": "ma***up"}


@pytest.fixture
def client():
    return DharaHILClient(
        base_url="http://test:4990", api_key="test-key", tenant_id="tid", app_id="aid", environment="dev",
    )


def _http(*payloads):
    mock = AsyncMock()
    responses = []
    for data in payloads:
        resp = MagicMock()
        resp.json.return_value = data
        responses.append(resp)
    mock.post.side_effect = responses
    mock.__aenter__.return_value = mock
    return mock


async def _sent(client, context):
    mock = _http({"action": "ALLOW", "request_id": None})
    with patch("dharahil.client.httpx.AsyncClient", return_value=mock):
        await client.before_execute("send_email", ARGS, context)
    return mock.post.call_args.kwargs["json"]


@pytest.mark.asyncio
async def test_without_card_args_payload_is_unchanged(client):
    ctx = {"agent_id": "bot", "run_id": "r1"}
    payload = await _sent(client, ctx)
    assert json.dumps(payload["tool_args_redacted"]) == json.dumps(redact(ARGS)[0])
    assert "card_args" not in payload
    assert json.dumps(payload) == json.dumps(await _sent(client, ToolContext(**ctx, step_id="step")))


@pytest.mark.asyncio
@pytest.mark.parametrize("context", [
    {"run_id": "r1", "card_args": PREVIEWS},
    ToolContext(agent_id="bot", run_id="r1", card_args=PREVIEWS),
])
async def test_card_args_replace_card_copy_only(client, context):
    payload = await _sent(client, context)
    assert payload["tool_args_redacted"] == {**PREVIEWS, "password": MASK}
    assert payload["tool_args"] == ARGS


@pytest.mark.asyncio
async def test_partial_card_args_keeps_every_argument(client):
    payload = await _sent(client, {"run_id": "r1", "card_args": {"body": PREVIEWS["body"]}})
    assert payload["tool_args_redacted"] == {**redact(ARGS)[0], "body": PREVIEWS["body"]}
    assert payload["tool_args"] == ARGS


def test_to_dict_includes_card_args_only_when_set():
    assert ToolContext(agent_id="a", run_id="r", card_args=PREVIEWS).to_dict()["card_args"] == PREVIEWS
    assert "card_args" not in ToolContext(agent_id="a", run_id="r").to_dict()


@pytest.mark.asyncio
async def test_approval_loop_revision_keeps_unchanged_previews(client):
    mock = _http(
        {"request_id": "req-1"},
        {"request_id": "req-1", "version": 2, "status": "AUTO_ALLOWED"},
    )
    client.wait_for_decision = AsyncMock(
        return_value={"status": "REVISE_REQUESTED", "last_decision": "revise"}
    )

    async def on_revise(args, _input, _patch):
        args["body"] = "new made-up text"  # in place, on purpose
        return args

    with patch("dharahil.client.httpx.AsyncClient", return_value=mock):
        await client.run_approval_loop(
            tool_name="send_email", tool_args=dict(ARGS),
            context=ToolContext(agent_id="bot", run_id="r1", card_args=PREVIEWS),
            on_revise=on_revise,
        )

    update = mock.post.call_args.kwargs["json"]
    assert update["updated_tool_args_redacted"] == {
        "to": PREVIEWS["to"], "body": "new made-up text", "password": MASK,
    }
    assert update["updated_tool_args"] == {**ARGS, "body": "new made-up text"}


@pytest.mark.asyncio
async def test_langgraph_revision_keeps_unchanged_previews(client):
    pytest.importorskip("langgraph")
    from dharahil.langgraph_adapter import wrap_tool_with_dharahil

    mock = _http(
        {"request_id": "req-1"},
        {"request_id": "req-1", "version": 2, "status": "AUTO_ALLOWED"},
    )
    revise = {"decision": "revise", "updated_args": {"body": "new made-up text"}}
    with patch("dharahil.client.httpx.AsyncClient", return_value=mock), \
            patch("dharahil.langgraph_adapter.interrupt", return_value=revise):
        wrapped = wrap_tool_with_dharahil(AsyncMock(), dhara_client=client, tool_name="send_email")
        await wrapped(**ARGS, _dhara_context={"card_args": PREVIEWS})

    update = mock.post.call_args.kwargs["json"]
    assert update["updated_tool_args_redacted"] == {
        "to": PREVIEWS["to"], "body": "new made-up text", "password": MASK,
    }
