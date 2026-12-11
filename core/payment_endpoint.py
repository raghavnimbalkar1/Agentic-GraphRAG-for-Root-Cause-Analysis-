"""Local payment endpoint identity for an explicitly approved Compose rehearsal."""

from datetime import datetime, timezone
from ipaddress import IPv4Address, IPv4Network, ip_interface

from pydantic import AwareDatetime, Field

from core.procedure_contracts import FrozenModel
from core.registry import DEFAULT_DEPLOYMENT as REGISTRY

PAYMENT = "paymentservice"
PAYMENT_RESTART = "Payment_Restart_SOP"
ENDPOINT_MAX_AGE_SECONDS = 600


class PaymentEndpoint(FrozenModel):
    instance_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    network_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    ipv4: IPv4Address
    captured_at: AwareDatetime

    def is_current(self, now: datetime) -> bool:
        return 0 <= (now - self.captured_at).total_seconds() < ENDPOINT_MAX_AGE_SECONDS


def _owned(target, expected_instance):
    state = target.attrs.get("State", {})
    if (target.name != REGISTRY.by_name[PAYMENT].container_name or target.id != expected_instance
            or (target.attrs.get("Config", {}).get("Labels") or {}).get(REGISTRY.ownership_label) != REGISTRY.ownership_value
            or state.get("Running") is not True or state.get("Paused") is not False):
        raise ValueError("payment_endpoint_owner_mismatch")


def _network(client, identifier, address):
    net = client.networks.get(identifier)
    net.reload()
    attrs = net.attrs
    if (net.id != identifier or net.name != REGISTRY.network or attrs.get("Driver") != "bridge"
            or attrs.get("EnableIPv6") is not False
            or (attrs.get("Labels") or {}).get("com.docker.compose.network") != REGISTRY.network):
        raise ValueError("payment_endpoint_network_mismatch")
    configs = (attrs.get("IPAM") or {}).get("Config") or []
    subnets = [(IPv4Network(row["Subnet"]), row.get("Gateway")) for row in configs]
    if (len(subnets) != 1 or address not in subnets[0][0]
            or address in {subnets[0][0].network_address, subnets[0][0].broadcast_address}
            or str(address) == subnets[0][1]):
        raise ValueError("payment_endpoint_address_invalid")
    return net


def capture_payment_endpoint(client):
    target = client.containers.get(REGISTRY.by_name[PAYMENT].container_name)
    target.reload()
    _owned(target, target.id)
    links = target.attrs["NetworkSettings"]["Networks"]
    endpoint = links[REGISTRY.network]
    if set(links) != {REGISTRY.network} or set(endpoint.get("Aliases") or []) != {PAYMENT}:
        raise ValueError("payment_endpoint_baseline_not_supported")
    saved = PaymentEndpoint(instance_id=target.id, network_id=endpoint["NetworkID"],
                            ipv4=endpoint["IPAddress"], captured_at=datetime.now(timezone.utc))
    _network(client, saved.network_id, saved.ipv4)
    return saved


def check_payment_reconnect(client, target, saved):
    """Refuse changed/occupied endpoints. Never detach the other occupant."""
    _owned(target, saved.instance_id)
    if target.attrs["NetworkSettings"]["Networks"] != {}:
        raise ValueError("payment_is_not_detached")
    net = _network(client, saved.network_id, saved.ipv4)
    endpoints = net.attrs.get("Containers")
    if not isinstance(endpoints, dict):
        raise ValueError("payment_endpoint_inventory_unavailable")
    if saved.instance_id in endpoints or any(
            row.get("IPv4Address") and ip_interface(row["IPv4Address"]).ip == saved.ipv4 for row in endpoints.values()):
        raise ValueError("payment_address_in_use")
    return net


def confirm_payment_endpoint(target, saved):
    target.reload()
    _owned(target, saved.instance_id)
    links = target.attrs["NetworkSettings"]["Networks"]
    endpoint = links.get(REGISTRY.network, {})
    if (set(links) != {REGISTRY.network} or endpoint.get("NetworkID") != saved.network_id
            or endpoint.get("IPAddress") != str(saved.ipv4) or set(endpoint.get("Aliases") or []) != {PAYMENT}):
        raise ValueError("payment_endpoint_not_restored")
