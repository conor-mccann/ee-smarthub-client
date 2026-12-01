from dataclasses import dataclass


@dataclass
class Host:
    """A device known to the SmartHub."""

    mac_address: str
    ip_address: str = ""
    hostname: str = ""
    user_friendly_name: str = ""
    # The router's own flag. It can stay set long after a device has left.
    active: bool = False
    # Whether the device appears in the router's network map, which drops
    # departed devices promptly.
    connected: bool = False
    interface_type: str = ""
    frequency_band: str | None = None
    bytes_sent: int = 0
    bytes_received: int = 0

    @property
    def name(self) -> str:
        """Return the best available name for the device."""
        return self.user_friendly_name or self.hostname or self.mac_address

    @property
    def online(self) -> bool:
        """Whether the device is currently on the network.

        True only if the router calls it ``active`` and it is in the network map.
        """
        return self.active and self.connected
