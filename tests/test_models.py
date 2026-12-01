import pytest

from ee_smarthub.models import Host


@pytest.mark.parametrize(
    ("active", "connected", "online"),
    [
        (True, True, True),
        (True, False, False),
        (False, True, False),
        (False, False, False),
    ],
)
def test_online_needs_active_and_connected(active, connected, online):
    host = Host(mac_address="AA:BB:CC:DD:EE:FF", active=active, connected=connected)

    assert host.online is online


def test_name_prefers_friendly_name_then_hostname_then_mac():
    host = Host(mac_address="AA:BB:CC:DD:EE:FF")
    assert host.name == "AA:BB:CC:DD:EE:FF"
    host.hostname = "phone"
    assert host.name == "phone"
    host.user_friendly_name = "My Phone"
    assert host.name == "My Phone"
