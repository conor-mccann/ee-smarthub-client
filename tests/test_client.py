from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from usp_builders import host_entry, neighbor, usp_error, usp_response

from ee_smarthub.client import SmartHubClient
from ee_smarthub.exceptions import (
    AuthenticationError,
    CommunicationError,
    ProtocolError,
)
from ee_smarthub.proto.usp import Msg
from ee_smarthub.proto.usp_record import Record

_SERIAL = "CP2231TEST"


def _mock_response(*, json_data=None, status=200, json_error=None):
    """Create a mock aiohttp response context manager."""
    mock_resp = AsyncMock()
    mock_resp.status = status
    if json_error:
        mock_resp.json = AsyncMock(side_effect=json_error)
    else:
        mock_resp.json = AsyncMock(return_value=json_data)
    mock_resp.raise_for_status = MagicMock()
    if status >= 400:
        mock_resp.raise_for_status = MagicMock(
            side_effect=aiohttp.ClientResponseError(
                request_info=MagicMock(), history=(), status=status
            )
        )
    mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_resp.__aexit__ = AsyncMock(return_value=False)
    return mock_resp


def _mock_session(mock_resp=None, *, get_error=None):
    """Create a mock aiohttp session."""
    session = MagicMock()
    if get_error:
        session.get = MagicMock(side_effect=get_error)
    else:
        session.get = MagicMock(return_value=mock_resp)
    return session


@pytest.mark.asyncio
async def test_validate_connection():
    session = MagicMock()
    client = SmartHubClient("192.168.1.1", "secret", session)

    with (
        patch.object(
            client, "_fetch_serial", new_callable=AsyncMock, return_value=_SERIAL
        ),
        patch(
            "ee_smarthub.client.check_credentials", new_callable=AsyncMock
        ) as mock_creds,
    ):
        serial = await client.validate_connection()

    assert serial == _SERIAL
    mock_creds.assert_called_once_with("192.168.1.1", "secret", timeout=10.0)


@pytest.mark.asyncio
async def test_validate_connection_serial_failure():
    session = _mock_session(get_error=aiohttp.ClientError("Connection refused"))

    client = SmartHubClient("192.168.1.1", "secret", session)
    with pytest.raises(CommunicationError, match="Failed to fetch serial number"):
        await client.validate_connection()


@pytest.mark.asyncio
async def test_validate_connection_auth_failure():
    session = MagicMock()
    client = SmartHubClient("192.168.1.1", "secret", session)

    with (
        patch.object(
            client, "_fetch_serial", new_callable=AsyncMock, return_value=_SERIAL
        ),
        patch(
            "ee_smarthub.client.check_credentials",
            new_callable=AsyncMock,
            side_effect=AuthenticationError("Router rejected MQTT connection"),
        ),
        pytest.raises(AuthenticationError, match="Router rejected MQTT connection"),
    ):
        await client.validate_connection()


async def _get_hosts(response):
    """Run get_hosts() with the router's reply to the one request it makes."""
    client = SmartHubClient("192.168.1.1", "secret", MagicMock())
    with (
        patch.object(
            client, "_fetch_serial", new_callable=AsyncMock, return_value=_SERIAL
        ),
        patch(
            "ee_smarthub.client.send_request",
            new_callable=AsyncMock,
            side_effect=[response],
        ) as mock_send,
    ):
        hosts = await client.get_hosts()
    return hosts, mock_send


def _requested_paths(send_call) -> list[str]:
    record = Record().parse(send_call.args[3])
    msg = Msg().parse(record.no_session_context.payload)
    return list(msg.body.request.get.param_paths)


@pytest.mark.asyncio
async def test_get_hosts_asks_for_hosts_and_map_in_one_request():
    reply = usp_response(
        host_entry(1, {"PhysAddress": "AA:BB:CC:DD:EE:01", "Active": "1"}),
        host_entry(2, {"PhysAddress": "AA:BB:CC:DD:EE:02", "Active": "1"}),
        host_entry(3, {"PhysAddress": "AA:BB:CC:DD:EE:03", "Active": "0"}),
        neighbor("aa:bb:cc:dd:ee:01"),
        neighbor("AA:BB:CC:DD:EE:03", index=2),
    )

    hosts, mock_send = await _get_hosts(reply)

    assert [(h.active, h.connected) for h in hosts] == [
        (True, True),
        (True, False),  # the departed phone: still active, not in the map
        (False, True),
    ]
    mock_send.assert_awaited_once()
    assert _requested_paths(mock_send.call_args) == [
        "Device.Hosts.Host.",
        "Device.IEEE1905.AL.NetworkTopology.",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        usp_response(host_entry(1, {"PhysAddress": "AA:BB:CC:DD:EE:01"})),
        usp_error(7012, "Invalid path"),
        b"\xff\xff\xff",
    ],
    ids=["no-map", "rejected", "garbage"],
)
async def test_get_hosts_requires_a_usable_response(reply):
    with pytest.raises(ProtocolError):
        await _get_hosts(reply)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [CommunicationError, AuthenticationError])
async def test_get_hosts_transport_errors_propagate(error):
    client = SmartHubClient("192.168.1.1", "secret", MagicMock())
    with (
        patch.object(
            client, "_fetch_serial", new_callable=AsyncMock, return_value=_SERIAL
        ),
        patch(
            "ee_smarthub.client.send_request",
            new_callable=AsyncMock,
            side_effect=error("no"),
        ),
        pytest.raises(error),
    ):
        await client.get_hosts()


@pytest.mark.asyncio
async def test_fetch_serial():
    resp = _mock_response(json_data={"SerialNumber": _SERIAL})
    session = _mock_session(resp)

    client = SmartHubClient("192.168.1.1", "secret", session)
    serial = await client._fetch_serial()

    assert serial == _SERIAL
    session.get.assert_called_once()
    args, kwargs = session.get.call_args
    assert args == ("https://192.168.1.1/config.json",)
    assert kwargs["ssl"] is False
    assert kwargs["timeout"].total == 10.0


@pytest.mark.asyncio
async def test_fetch_serial_http_error():
    session = _mock_session(get_error=aiohttp.ClientError("Connection refused"))

    client = SmartHubClient("192.168.1.1", "secret", session)
    with pytest.raises(CommunicationError, match="Failed to fetch serial number"):
        await client._fetch_serial()


@pytest.mark.asyncio
async def test_fetch_serial_timeout():
    session = _mock_session(get_error=TimeoutError())

    client = SmartHubClient("192.168.1.1", "secret", session)
    with pytest.raises(CommunicationError, match="Failed to fetch serial number"):
        await client._fetch_serial()


@pytest.mark.asyncio
async def test_fetch_serial_custom_timeout():
    resp = _mock_response(json_data={"SerialNumber": _SERIAL})
    session = _mock_session(resp)

    client = SmartHubClient("192.168.1.1", "secret", session, timeout=3.0)
    await client._fetch_serial()

    assert session.get.call_args.kwargs["timeout"].total == 3.0


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [[], "text", None, 42])
async def test_fetch_serial_non_object_json(payload):
    resp = _mock_response(json_data=payload)
    session = _mock_session(resp)

    client = SmartHubClient("192.168.1.1", "secret", session)
    with pytest.raises(ProtocolError, match="expected a JSON object"):
        await client._fetch_serial()


@pytest.mark.asyncio
async def test_fetch_serial_http_status_error():
    resp = _mock_response(status=404)
    session = _mock_session(resp)

    client = SmartHubClient("192.168.1.1", "secret", session)
    with pytest.raises(CommunicationError, match="Failed to fetch serial number"):
        await client._fetch_serial()


@pytest.mark.asyncio
async def test_fetch_serial_invalid_json():
    resp = _mock_response(json_error=ValueError("No JSON"))
    session = _mock_session(resp)

    client = SmartHubClient("192.168.1.1", "secret", session)
    with pytest.raises(ProtocolError, match="Invalid JSON response"):
        await client._fetch_serial()


@pytest.mark.asyncio
async def test_fetch_serial_missing_serial():
    resp = _mock_response(json_data={"SomeOtherKey": "value"})
    session = _mock_session(resp)

    client = SmartHubClient("192.168.1.1", "secret", session)
    with pytest.raises(ProtocolError, match="SerialNumber missing"):
        await client._fetch_serial()
