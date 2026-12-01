import pytest
from usp_builders import (
    host_entry,
    neighbor,
    topology_entry,
    usp_error,
    usp_record,
    usp_response,
)

from ee_smarthub._usp import (
    CONTROLLER_ID,
    _extract_frequency,
    _params_to_host,
    _safe_int,
    build_connect_record,
    build_get_request,
    parse_hosts_response,
    response_msg_id,
)
from ee_smarthub.exceptions import ProtocolError
from ee_smarthub.models import Host
from ee_smarthub.proto.usp import Body, HeaderMsgType, Msg, Response
from ee_smarthub.proto.usp_record import NoSessionContextRecord, Record

MAC = "AA:BB:CC:DD:EE:FF"

# The map must list at least one device to be usable.
_SOMEONE = neighbor("00:00:00:00:00:01")

# A Record whose USP message ends mid-field.
_UNDECODABLE = bytes(
    Record(
        version="1.4",
        no_session_context=NoSessionContextRecord(payload=b"\x0a\xff\xff"),
    )
)


def test_build_get_request_round_trips():
    msg_id, data = build_get_request("SERIAL", "Device.Hosts.Host.", "Device.Other.")
    record = Record().parse(data)
    assert record.to_id == "os::012345-SERIAL"
    assert record.from_id == CONTROLLER_ID
    assert record.no_session_context is not None

    msg = Msg().parse(record.no_session_context.payload)
    assert msg.header is not None
    assert msg.header.msg_id == msg_id
    assert msg.header.msg_type == HeaderMsgType.GET
    assert msg.body is not None
    assert msg.body.request is not None
    assert msg.body.request.get is not None
    assert msg.body.request.get.param_paths == ["Device.Hosts.Host.", "Device.Other."]


def test_build_connect_record():
    topic = "/SERIAL123/usp/admin/response"

    record = Record().parse(build_connect_record("SERIAL123", topic))

    assert record.to_id == "os::012345-SERIAL123"
    assert record.from_id == CONTROLLER_ID
    assert record.mqtt_connect is not None
    assert record.mqtt_connect.subscribed_topic == topic


def test_response_msg_id_from_response():
    assert response_msg_id(usp_response()) == "test-1"


def test_response_msg_id_round_trips_request():
    msg_id, data = build_get_request("SERIAL", "Device.Hosts.Host.")
    assert response_msg_id(data) == msg_id


@pytest.mark.parametrize(
    "data", [b"\xff\xff\xff", bytes(Record(version="1.4", to_id="a", from_id="b"))]
)
def test_response_msg_id_unusable(data):
    assert response_msg_id(data) is None


def test_parse_hosts():
    data = usp_response(
        host_entry(1, {"PhysAddress": "AA:BB:CC:DD:EE:01", "IPAddress": "10.0.0.1"}),
        host_entry(2, {"PhysAddress": "AA:BB:CC:DD:EE:02", "Active": "1"}),
        neighbor("aa:bb:cc:dd:ee:02"),
    )

    hosts = parse_hosts_response(data)

    assert [(h.mac_address, h.ip_address, h.active, h.connected) for h in hosts] == [
        ("AA:BB:CC:DD:EE:01", "10.0.0.1", False, False),
        ("AA:BB:CC:DD:EE:02", "", True, True),
    ]


def test_parse_hosts_merges_sub_paths():
    """WANStats sub-paths should merge into the parent host."""
    data = usp_response(
        host_entry(1, {"PhysAddress": MAC}),
        host_entry(1, {"BytesSent": "500", "BytesReceived": "1000"}, "WANStats."),
        _SOMEONE,
    )

    (host,) = parse_hosts_response(data)

    assert (host.bytes_sent, host.bytes_received) == (500, 1000)


def test_parse_hosts_skips_host_without_mac():
    data = usp_response(
        host_entry(1, {"IPAddress": "192.168.1.10"}),
        host_entry(2, {"PhysAddress": MAC}),
        _SOMEONE,
    )

    assert [h.mac_address for h in parse_hosts_response(data)] == [MAC]


def test_parse_hosts_empty_host_table():
    assert parse_hosts_response(usp_response(_SOMEONE)) == []


def test_network_map_collects_clients_and_nodes():
    hosts = [
        host_entry(n, {"PhysAddress": f"AA:BB:CC:DD:EE:0{n}"}) for n in range(1, 6)
    ]
    data = usp_response(
        *hosts,
        neighbor("AA:BB:CC:DD:EE:01"),
        neighbor("aa:bb:cc:dd:ee:02", device=2, index=4),
        topology_entry("2.IPv4Address.1.", {"MACAddress": "AA:BB:CC:DD:EE:03"}),
        # Other entries and blank values are ignored.
        topology_entry("2.Interface.1.", {"InterfaceId": "AA:BB:CC:DD:EE:04"}),
        topology_entry("2.IPv4Address.1.Foo.1.", {"MACAddress": "AA:BB:CC:DD:EE:05"}),
        neighbor("", index=2),
    )

    connected = {h.mac_address[-2:]: h.connected for h in parse_hosts_response(data)}

    assert connected == {
        "01": True,
        "02": True,
        "03": True,
        "04": False,
        "05": False,
    }


@pytest.mark.parametrize(
    "map_entries",
    [
        [],
        [neighbor("")],
        # The hub lists itself even when no client is connected.
        [topology_entry("1.IPv4Address.1.", {"MACAddress": "AA:BB:CC:DD:EE:99"})],
    ],
    ids=["empty", "blank-client", "hub-only"],
)
def test_network_map_without_clients_is_an_error(map_entries):
    data = usp_response(host_entry(1, {"PhysAddress": MAC}), *map_entries)

    with pytest.raises(ProtocolError, match="no client devices"):
        parse_hosts_response(data)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (usp_error(7012, "Invalid path"), "USP error 7012"),
        (
            usp_response(
                host_entry(1, {"PhysAddress": MAC}),
                _SOMEONE,
                map_error=(7012, "Invalid path"),
            ),
            "USP error 7012",
        ),
        (
            usp_response(_SOMEONE, hosts_error=(7012, "Invalid path")),
            "USP error 7012",
        ),
        (usp_record(Body(response=Response())), "missing expected get_resp"),
        (usp_record(), "missing expected get_resp"),
        (bytes(Record(version="1.4", to_id="a", from_id="b")), "no_session_context"),
        (_UNDECODABLE, "Could not decode"),
    ],
    ids=[
        "message-error",
        "map-path-error",
        "hosts-path-error",
        "no-get-resp",
        "no-body",
        "no-session-context",
        "garbage",
    ],
)
def test_parse_hosts_raises_protocol_error(data, message):
    with pytest.raises(ProtocolError, match=message):
        parse_hosts_response(data)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("42", 42), ("0", 0), ("", 0), ("abc", 0), (None, 0)],
)
def test_safe_int(value, expected):
    assert _safe_int(value) == expected


@pytest.mark.parametrize(
    ("layer1", "band"),
    [
        ("Device.WiFi.Radio.1.Interface", "2.4GHz"),
        ("Device.WiFi.Radio.2.Interface", "5GHz"),
        ("Device.WiFi.Radio.3.Interface", None),
        ("Device.Ethernet.Interface.1", None),
        ("", None),
    ],
)
def test_extract_frequency(layer1, band):
    assert _extract_frequency(layer1) == band


def test_params_to_host_full():
    params = {
        "PhysAddress": MAC,
        "IPAddress": "192.168.1.10",
        "HostName": "phone",
        "X_BT-COM_UserHostName": "My Phone",
        "Active": "1",
        "InterfaceType": "Wi-Fi",
        "Layer1Interface": "Device.WiFi.Radio.2.Interface",
        "BytesSent": "1024",
        "BytesReceived": "2048",
    }

    assert _params_to_host(params, {MAC.lower()}) == Host(
        mac_address=MAC,
        ip_address="192.168.1.10",
        hostname="phone",
        user_friendly_name="My Phone",
        active=True,
        connected=True,
        interface_type="Wi-Fi",
        frequency_band="5GHz",
        bytes_sent=1024,
        bytes_received=2048,
    )


def test_params_to_host_minimal():
    assert _params_to_host({"PhysAddress": MAC}, set()) == Host(mac_address=MAC)


@pytest.mark.parametrize("params", [{"IPAddress": "192.168.1.1"}, {"PhysAddress": ""}])
def test_params_to_host_without_mac(params):
    assert _params_to_host(params, set()) is None


@pytest.mark.parametrize(
    ("active", "present", "connected"),
    [
        ("1", {MAC.lower()}, True),
        # Marked active by the router but gone from the network map.
        ("1", set(), False),
        # In the map without the active flag.
        ("0", {MAC.lower()}, True),
    ],
)
def test_params_to_host_connected_comes_from_the_map(active, present, connected):
    host = _params_to_host({"PhysAddress": MAC, "Active": active}, present)

    assert host is not None
    assert host.active is (active == "1")
    assert host.connected is connected
