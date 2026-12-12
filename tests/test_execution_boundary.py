from pathlib import Path
from unittest.mock import Mock

import pytest
from docker import APIClient
from docker.models.containers import Container

from agent.tools import sandbox_tools
from agent.tools.control_gateway import ControlSession
from core.config import settings
from core.payment_endpoint import capture_payment_endpoint


def managed_target():
    target = Mock()
    target.id = "approved-container-id"
    target.name = "adservice"
    target.attrs = {"Config": {"Labels": {"rca.managed": "online-boutique"}},
                    "NetworkSettings": {"Networks": {"boutique-sim": {}}}}
    return target


def session(script="adservice/throttle.sh", target="adservice"):
    client = Mock()
    client.containers.get.return_value = managed_target()
    return ControlSession(client, settings.sops_dir / script, target, 30), client


def test_operation_grant_is_targeted_and_replay_does_not_repeat_action():
    control, client = session()
    first = control.authorize(control.token, "throttle_cpu")
    assert control.authorize(control.token, "throttle_cpu") == first
    client.containers.get.return_value.update.assert_called_once_with(cpu_period=100_000, cpu_quota=50_000)
    assert client.containers.get.call_args.args == ("approved-container-id",)


def test_cpu_throttle_serializes_through_the_installed_docker_sdk(monkeypatch):
    control, client = session()
    original = client.containers.get.return_value
    # Keep the real SDK validation and serialization, without contacting Docker.
    with APIClient(version="1.45") as api:
        response = Mock()
        response.json.return_value = {"Warnings": []}
        post = Mock(return_value=response)
        monkeypatch.setattr(api, "_post_json", post)
        target = Container(
            attrs={"Id": original.id, "Name": "/adservice", **original.attrs},
            client=Mock(api=api),
        )
        monkeypatch.setattr(target, "reload", Mock())
        client.containers.get.return_value = target

        result = control.authorize(control.token, "throttle_cpu")

        assert result == {"success": True, "action": "throttle_cpu", "target": "adservice"}
        post.assert_called_once()
        assert post.call_args.args[0].endswith("/containers/approved-container-id/update")
        assert post.call_args.kwargs["data"] == {"CpuPeriod": 100_000, "CpuQuota": 50_000}


@pytest.mark.parametrize("token,operation", [("wrong", "throttle_cpu"), (None, "restart")])
def test_wrong_credentials_or_operation_are_denied(token, operation):
    control, client = session()
    with pytest.raises(PermissionError):
        control.authorize(token or control.token, operation)
    client.containers.get.return_value.update.assert_not_called()


def test_sop_cannot_target_a_different_service():
    with pytest.raises(ValueError, match="not authorized"):
        session(target="frontend")


def test_unmanaged_container_is_rejected():
    client = Mock()
    client.containers.get.return_value.attrs = {"Config": {"Labels": {}}}
    with pytest.raises(ValueError, match="not owned"):
        ControlSession(client, settings.sops_dir / "adservice/throttle.sh", "adservice", 30)


def test_expired_or_revoked_grant_cannot_execute():
    control, client = session()
    control.deadline = 0
    with pytest.raises(PermissionError):
        control.authorize(control.token, "throttle_cpu")
    client.containers.get.return_value.update.assert_not_called()


def test_uncertain_operation_is_not_repeated():
    control, client = session()
    client.containers.get.return_value.update.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        control.authorize(control.token, "throttle_cpu")
    assert control.authorize(control.token, "throttle_cpu")["success"] is False
    assert client.containers.get.return_value.update.call_count == 1


def test_partition_repair_reconnects_only_after_restart():
    control, client = session(script="container/restart.sh", target="paymentservice")
    target = client.containers.get.return_value
    target.name = "paymentservice"
    target.attrs["NetworkSettings"]["Networks"] = {}
    order = []
    target.restart.side_effect = lambda **kwargs: order.append("restart")
    client.networks.get.return_value.connect.side_effect = lambda *args, **kwargs: order.append("connect")
    assert control.authorize(control.token, "restart")["success"]
    assert order == ["restart", "connect"]
    client.networks.get.return_value.connect.assert_called_once_with(target, aliases=["paymentservice"])


@pytest.fixture
def payment_bridge():
    client, target, network = Mock(), managed_target(), Mock()
    target.id, target.name = "a" * 64, "paymentservice"
    target.attrs["State"] = {"Running": True, "Paused": False}
    network.id, network.name = "b" * 64, "boutique-sim"
    network.attrs = {"Driver": "bridge", "EnableIPv6": False, "IPAM": {"Config": [
        {"Subnet": "172.21.0.0/16", "Gateway": "172.21.0.1"}]}, "Containers": {},
        "Labels": {"com.docker.compose.network": network.name}}
    links = target.attrs["NetworkSettings"]["Networks"]
    links[network.name] = {"NetworkID": network.id, "IPAddress": "172.21.0.3", "Aliases": [target.name]}
    client.containers.get.return_value, client.networks.get.return_value = target, network
    saved = capture_payment_endpoint(client)
    links.clear()
    control = ControlSession(client, settings.sops_dir / "container/restart.sh", target.name, 30, payment_endpoint=saved)
    return control, target, network, links


def test_partition_restart_reattaches_original_ipv4_once(payment_bridge):
    control, target, network, links = payment_bridge

    def attach(container, *, ipv4_address, aliases):
        assert container is target
        target.restart.assert_called_once_with(timeout=5)
        links[network.name] = {"NetworkID": network.id, "IPAddress": ipv4_address, "Aliases": aliases}

    network.connect.side_effect = attach
    first = control.authorize(control.token, "restart")
    assert first["success"] and control.authorize(control.token, "restart") == first
    network.connect.assert_called_once_with(target, aliases=["paymentservice"], ipv4_address="172.21.0.3")
    control.client.networks.get.assert_called_with(network.id)


@pytest.mark.parametrize("condition,reason", [
    ("occupied", "payment_address_in_use"),
    ("after_restart", "payment_address_in_use"),
    ("attached", "payment_is_not_detached"),
    ("wrong_network", "payment_endpoint_network_mismatch"),
    ("wrong_instance", "payment_endpoint_owner_mismatch"),
    ("unexpected_ip", "payment_endpoint_not_restored"),
])
def test_partition_binding_rejects_runtime_drift(payment_bridge, condition, reason):
    control, target, network, links = payment_bridge

    def occupy(**_):
        network.attrs["Containers"]["c" * 64] = {"IPv4Address": "172.21.0.3/16"}

    if condition == "occupied":
        occupy()
    elif condition == "after_restart":
        target.restart.side_effect = occupy
    elif condition == "attached":
        links["another-network"] = {}
    elif condition == "wrong_network":
        network.id = "c" * 64
    elif condition == "wrong_instance":
        target.id = "c" * 64
    else:
        links_on_connect = {"NetworkID": network.id, "IPAddress": "172.21.0.4", "Aliases": [target.name]}
        network.connect.side_effect = lambda *a, **k: links.update({network.name: links_on_connect})
    with pytest.raises(ValueError, match=reason):
        control.authorize(control.token, "restart")
    assert not control.authorize(control.token, "restart")["success"]
    assert target.restart.call_count == int(condition in {"after_restart", "unexpected_ip"})
    assert network.connect.call_count == int(condition == "unexpected_ip")
    network.disconnect.assert_not_called()


def sandbox(monkeypatch, failure=None):
    client = Mock()
    client.containers.get.return_value = managed_target()
    execution = client.containers.run.return_value
    execution.wait.return_value = {"StatusCode": 0}
    execution.logs.return_value = b"{}"
    if failure:
        execution.logs.side_effect = failure
    monkeypatch.setattr(sandbox_tools, "_docker_client", lambda: client)
    result = sandbox_tools.execute_sop(str(settings.sops_dir / "redis/config_reset.sh"), "bash",
                                       env_vars={"TARGET_CONTAINER": "redis-cart"})
    return result, client, execution


def test_sandbox_is_nonroot_without_socket_or_extra_capabilities(monkeypatch):
    result, client, execution = sandbox(monkeypatch)
    assert result.success
    arguments = client.containers.run.call_args.kwargs
    assert arguments["user"] == "1000:1000"
    assert arguments["cap_drop"] == ["ALL"]
    assert "cap_add" not in arguments
    assert all("docker.sock" not in path for path in arguments["volumes"])
    execution.remove.assert_called_once_with(force=True)


def test_log_failure_still_cleans_up(monkeypatch):
    result, client, execution = sandbox(monkeypatch, RuntimeError("failed logs"))
    assert not result.success
    execution.remove.assert_called_once_with(force=True)


def test_high_risk_policy_cannot_execute_automatically(monkeypatch):
    docker = Mock(side_effect=AssertionError("Must be rejected before Docker"))
    monkeypatch.setattr(sandbox_tools, "_docker_client", docker)
    result = sandbox_tools.execute_sop(str(settings.sops_dir / "redis/config_reset.sh"), "bash", "HIGH")
    assert not result.success
    docker.assert_not_called()


def test_injector_has_no_operational_graph_access():
    source = (Path(__file__).parents[1] / "simulation/fault_injector.py").read_text()
    assert "GraphClient" not in source
    assert "_update_graph_status" not in source
