"""USP protobuf encoding and decoding for Get requests and responses."""

import logging
import re
import uuid

from .exceptions import ProtocolError
from .models import Host
from .proto.usp import Body, Get, Header, HeaderMsgType, Msg, Request
from .proto.usp_record import (
    MqttConnectRecord,
    MqttConnectRecordMqttVersion,
    NoSessionContextRecord,
    Record,
    RecordPayloadSecurity,
)

logger = logging.getLogger(__name__)

CONTROLLER_ID = "usp-gui-admin"
AGENT_ID_PREFIX = "os::012345-"
HOST_PATH = "Device.Hosts.Host."
TOPOLOGY_PATH = "Device.IEEE1905.AL.NetworkTopology."

_RECORD_VERSION = "1.4"
_HOST_PATH_RE = re.compile(rf"^({re.escape(HOST_PATH)}\d+\.)")

# The network map entries that hold a MAC: client devices hanging off the hub or
# an extender, and the IP address of the hub or an extender itself.
_CLIENT = "NonIEEE1905Neighbor"
_NODE = "IPv4Address"
_TOPOLOGY_MAC_FIELDS = {_CLIENT: "NeighborInterfaceId", _NODE: "MACAddress"}
_TOPOLOGY_ENTRY_RE = re.compile(
    rf"^{re.escape(TOPOLOGY_PATH)}IEEE1905Device\.\d+\.({_CLIENT}|{_NODE})\.\d+\.$"
)

_FREQUENCY_BANDS = {"Radio.1": "2.4GHz", "Radio.2": "5GHz"}


def build_connect_record(serial: str, subscribe_topic: str) -> bytes:
    """Build the USP MqttConnectRecord that tells the Agent our reply topic."""
    return _build_record(
        serial,
        mqtt_connect=MqttConnectRecord(
            version=MqttConnectRecordMqttVersion.V3_1_1,
            subscribed_topic=subscribe_topic,
        ),
    )


def build_get_request(serial: str, *paths: str) -> tuple[str, bytes]:
    """Build a Record-framed USP Get request for the given paths.

    Returns the request's ``msg_id`` (used to match the response) and the
    encoded Record.
    """
    msg_id = str(uuid.uuid4())
    msg = Msg(
        header=Header(msg_id=msg_id, msg_type=HeaderMsgType.GET),
        body=Body(request=Request(get=Get(param_paths=list(paths), max_depth=0))),
    )
    record = _build_record(
        serial, no_session_context=NoSessionContextRecord(payload=bytes(msg))
    )
    return msg_id, record


def _build_record(serial: str, **payload) -> bytes:
    """Frame a payload (``no_session_context=`` or ``mqtt_connect=``) in a Record."""
    record = Record(
        version=_RECORD_VERSION,
        to_id=AGENT_ID_PREFIX + serial,
        from_id=CONTROLLER_ID,
        payload_security=RecordPayloadSecurity.PLAINTEXT,
        **payload,
    )
    return bytes(record)


def response_msg_id(data: bytes) -> str | None:
    """Return the USP ``msg_id`` of a Record-framed message, or None if unparsable."""
    try:
        msg = _parse_msg(data)
    except ProtocolError:
        return None
    return msg.header.msg_id if msg.header is not None else None


def parse_hosts_response(data: bytes) -> list[Host]:
    """Parse the GetResponse to a request for HOST_PATH and TOPOLOGY_PATH.

    A host is ``connected`` if its MAC is in the network map.

    Raises ProtocolError on USP errors, malformed responses, or a network map
    that lists no client devices.
    """
    resolved = _resolved_paths(data)
    present_macs = _present_macs(resolved)

    # Group resolved paths by host (e.g. Device.Hosts.Host.1.)
    # so sub-paths like WANStats get merged into the parent host.
    grouped: dict[str, dict[str, str]] = {}
    for path, params in resolved:
        if match := _HOST_PATH_RE.match(path):
            grouped.setdefault(match.group(1), {}).update(params)

    hosts = []
    for prefix, params in grouped.items():
        host = _params_to_host(params, present_macs)
        if host is None:
            logger.warning("Skipping %s — no PhysAddress (MAC) found", prefix)
        else:
            hosts.append(host)
    logger.debug("Parsed %d host(s) from %d path group(s)", len(hosts), len(grouped))
    return hosts


def _resolved_paths(data: bytes) -> list[tuple[str, dict[str, str]]]:
    """Return the (path, parameters) pairs of a Record-framed USP GetResponse.

    Raises ProtocolError on USP errors or malformed responses.
    """
    msg = _parse_msg(data)

    if msg.body is not None and msg.body.error is not None:
        err = msg.body.error
        raise ProtocolError(f"USP error {err.err_code}: {err.err_msg}")

    if (
        msg.body is None
        or msg.body.response is None
        or msg.body.response.get_resp is None
    ):
        raise ProtocolError("Response missing expected get_resp structure")

    resolved = []
    for req_path_result in msg.body.response.get_resp.req_path_results:
        if req_path_result.err_code != 0:
            raise ProtocolError(
                f"USP error {req_path_result.err_code}: {req_path_result.err_msg}"
            )
        resolved.extend(
            (result.resolved_path, result.result_params)
            for result in req_path_result.resolved_path_results
        )
    return resolved


def _parse_msg(data: bytes) -> Msg:
    """Decode a Record-framed USP message.

    Raises ProtocolError if it can't be decoded.
    """
    try:
        record = Record().parse(data)
        if record.no_session_context is None:
            msg = None
        else:
            msg = Msg().parse(record.no_session_context.payload)
    except Exception as exc:
        raise ProtocolError(f"Could not decode USP message: {exc!r}") from exc
    if msg is None:
        raise ProtocolError("Record missing no_session_context")
    return msg


def _present_macs(resolved: list[tuple[str, dict[str, str]]]) -> set[str]:
    """Return the lowercase MACs of the clients, hub and extenders in the map.

    Raises ProtocolError if the map lists no client devices: it can't tell which
    hosts are present, and treating it as "nobody is" would mark every host as
    departed.
    """
    macs: dict[str, set[str]] = {_CLIENT: set(), _NODE: set()}
    for path, params in resolved:
        if match := _TOPOLOGY_ENTRY_RE.match(path):
            kind = match.group(1)
            if mac := params.get(_TOPOLOGY_MAC_FIELDS[kind], "").lower():
                macs[kind].add(mac)
    if not macs[_CLIENT]:
        raise ProtocolError("Network map lists no client devices")
    return macs[_CLIENT] | macs[_NODE]


def _params_to_host(params: dict[str, str], present_macs: set[str]) -> Host | None:
    mac = params.get("PhysAddress")
    if not mac:
        return None

    return Host(
        mac_address=mac,
        ip_address=params.get("IPAddress", ""),
        hostname=params.get("HostName", ""),
        user_friendly_name=params.get("X_BT-COM_UserHostName", ""),
        active=params.get("Active", "0") == "1",
        connected=mac.lower() in present_macs,
        interface_type=params.get("InterfaceType", ""),
        frequency_band=_extract_frequency(params.get("Layer1Interface", "")),
        bytes_sent=_safe_int(params.get("BytesSent", "")),
        bytes_received=_safe_int(params.get("BytesReceived", "")),
    )


def _extract_frequency(layer1_interface: str) -> str | None:
    for key, band in _FREQUENCY_BANDS.items():
        if key in layer1_interface:
            return band
    return None


def _safe_int(value: str) -> int:
    try:
        return int(value)
    except (ValueError, TypeError):
        return 0
