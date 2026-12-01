"""Builders for Record-framed USP messages, as the router would send them."""

from ee_smarthub._usp import HOST_PATH, TOPOLOGY_PATH
from ee_smarthub.proto.usp import (
    Body,
    Error,
    GetResp,
    GetRespRequestedPathResult,
    GetRespResolvedPathResult,
    Header,
    HeaderMsgType,
    Msg,
    Response,
)
from ee_smarthub.proto.usp_record import (
    NoSessionContextRecord,
    Record,
    RecordPayloadSecurity,
)

TOPOLOGY = TOPOLOGY_PATH + "IEEE1905Device."


def usp_record(
    body: Body | None = None,
    *,
    msg_type: HeaderMsgType = HeaderMsgType.GET_RESP,
    msg_id: str = "test-1",
) -> bytes:
    """Frame a USP message body in a Record."""
    msg = Msg(header=Header(msg_id=msg_id, msg_type=msg_type), body=body)
    return bytes(
        Record(
            version="1.4",
            to_id="controller",
            from_id="agent",
            payload_security=RecordPayloadSecurity.PLAINTEXT,
            no_session_context=NoSessionContextRecord(payload=bytes(msg)),
        )
    )


def usp_response(
    *resolved: tuple[str, dict[str, str]],
    hosts_error: tuple[int, str] = (0, ""),
    map_error: tuple[int, str] = (0, ""),
) -> bytes:
    """Build the GetResp to a request for the host table and the network map.

    Like the router, it holds one result per requested path. Each (path,
    parameters) entry goes under the path it belongs to.
    """
    unmatched = [
        path for path, _ in resolved if not path.startswith((HOST_PATH, TOPOLOGY_PATH))
    ]
    assert not unmatched, f"entries under neither requested path: {unmatched}"
    results = []
    for requested, (err_code, err_msg) in (
        (HOST_PATH, hosts_error),
        (TOPOLOGY_PATH, map_error),
    ):
        results.append(
            GetRespRequestedPathResult(
                requested_path=requested,
                err_code=err_code,
                err_msg=err_msg,
                resolved_path_results=[
                    GetRespResolvedPathResult(resolved_path=path, result_params=params)
                    for path, params in resolved
                    if path.startswith(requested)
                ],
            )
        )
    return usp_record(
        Body(response=Response(get_resp=GetResp(req_path_results=results)))
    )


def usp_error(err_code: int, err_msg: str) -> bytes:
    """Build a message-level USP Error."""
    return usp_record(
        Body(error=Error(err_code=err_code, err_msg=err_msg)),
        msg_type=HeaderMsgType.ERROR,
    )


def host_entry(index: int, params: dict[str, str], sub_path: str = "") -> tuple:
    """A ``Device.Hosts.Host.<index>.`` result."""
    return f"{HOST_PATH}{index}.{sub_path}", params


def topology_entry(path: str, params: dict[str, str]) -> tuple:
    """A result below ``IEEE1905Device.``, e.g. ``"1.NonIEEE1905Neighbor.1."``."""
    return TOPOLOGY + path, params


def neighbor(mac: str, device: int = 1, index: int = 1) -> tuple:
    """A client device in the network map."""
    return topology_entry(
        f"{device}.NonIEEE1905Neighbor.{index}.", {"NeighborInterfaceId": mac}
    )
