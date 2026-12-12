"""Local payment endpoint identity for an explicitly approved Compose rehearsal."""

from datetime import datetime, timezone
from enum import StrEnum
from ipaddress import IPv4Address, IPv4Network, ip_interface

from pydantic import AwareDatetime, Field

from core.procedure_contracts import FrozenModel
from core.registry import DEFAULT_DEPLOYMENT as REGISTRY

PAYMENT = "paymentservice"
PAYMENT_RESTART = "Payment_Restart_SOP"
ENDPOINT_MAX_AGE_SECONDS = 600


class PaymentEndpointFailure(StrEnum):
    OWNER_MISMATCH = "payment_endpoint_owner_mismatch"
    NETWORK_MISMATCH = "payment_endpoint_network_mismatch"
    ADDRESS_INVALID = "payment_endpoint_address_invalid"
    BASELINE_UNSUPPORTED = "payment_endpoint_baseline_not_supported"
    NOT_DETACHED = "payment_is_not_detached"
    INVENTORY_UNAVAILABLE = "payment_endpoint_inventory_unavailable"
    INVENTORY_INVALID = "payment_endpoint_inventory_invalid"
    ADDRESS_IN_USE = "payment_address_in_use"
    NOT_RESTORED = "payment_endpoint_not_restored"
    INSPECTION_FAILED = "payment_endpoint_inspection_failed"


class PaymentEndpointError(ValueError):
    """Allowlisted endpoint refusal, without raw Docker response data."""

    def __init__(self, category: PaymentEndpointFailure):
        self.category = PaymentEndpointFailure(category)
        super().__init__(self.category.value)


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
        raise PaymentEndpointError(PaymentEndpointFailure.OWNER_MISMATCH)


def _network(client, identifier, address):
    net = client.networks.get(identifier)
    net.reload()
    attrs = net.attrs
    if (net.id != identifier or net.name != REGISTRY.network or attrs.get("Driver") != "bridge"
            or attrs.get("EnableIPv6") is not False
            or (attrs.get("Labels") or {}).get("com.docker.compose.network") != REGISTRY.network):
        raise PaymentEndpointError(PaymentEndpointFailure.NETWORK_MISMATCH)
    configs = (attrs.get("IPAM") or {}).get("Config") or []
    try:
        subnets = [(IPv4Network(row["Subnet"]), row.get("Gateway")) for row in configs]
    except (KeyError, AttributeError, TypeError, ValueError):
        raise PaymentEndpointError(PaymentEndpointFailure.ADDRESS_INVALID) from None
    if (len(subnets) != 1 or address not in subnets[0][0]
            or address in {subnets[0][0].network_address, subnets[0][0].broadcast_address}
            or str(address) == subnets[0][1]):
        raise PaymentEndpointError(PaymentEndpointFailure.ADDRESS_INVALID)
    return net


def capture_payment_endpoint(client):
    target = client.containers.get(REGISTRY.by_name[PAYMENT].container_name)
    target.reload()
    _owned(target, target.id)
    links = target.attrs["NetworkSettings"]["Networks"]
    endpoint = links[REGISTRY.network]
    if set(links) != {REGISTRY.network} or set(endpoint.get("Aliases") or []) != {PAYMENT}:
        raise PaymentEndpointError(PaymentEndpointFailure.BASELINE_UNSUPPORTED)
    saved = PaymentEndpoint(instance_id=target.id, network_id=endpoint["NetworkID"],
                            ipv4=endpoint["IPAddress"], captured_at=datetime.now(timezone.utc))
    _network(client, saved.network_id, saved.ipv4)
    return saved


def check_payment_reconnect(client, target, saved):
    """Refuse changed/occupied endpoints. Never detach the other occupant."""
    _owned(target, saved.instance_id)
    if target.attrs["NetworkSettings"]["Networks"] != {}:
        raise PaymentEndpointError(PaymentEndpointFailure.NOT_DETACHED)
    net = _network(client, saved.network_id, saved.ipv4)
    endpoints = net.attrs.get("Containers")
    if not isinstance(endpoints, dict):
        raise PaymentEndpointError(PaymentEndpointFailure.INVENTORY_UNAVAILABLE)
    if saved.instance_id in endpoints:
        raise PaymentEndpointError(PaymentEndpointFailure.NOT_DETACHED)
    try:
        occupied = any(row.get("IPv4Address") and ip_interface(row["IPv4Address"]).ip == saved.ipv4
                       for row in endpoints.values())
    except (AttributeError, TypeError, ValueError):
        raise PaymentEndpointError(PaymentEndpointFailure.INVENTORY_INVALID) from None
    if occupied:
        raise PaymentEndpointError(PaymentEndpointFailure.ADDRESS_IN_USE)
    return net


def confirm_payment_endpoint(target, saved):
    target.reload()
    _owned(target, saved.instance_id)
    links = target.attrs["NetworkSettings"]["Networks"]
    endpoint = links.get(REGISTRY.network, {})
    if (set(links) != {REGISTRY.network} or endpoint.get("NetworkID") != saved.network_id
            or endpoint.get("IPAddress") != str(saved.ipv4) or set(endpoint.get("Aliases") or []) != {PAYMENT}):
        raise PaymentEndpointError(PaymentEndpointFailure.NOT_RESTORED)
