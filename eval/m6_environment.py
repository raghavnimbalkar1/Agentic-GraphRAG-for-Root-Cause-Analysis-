"""Capture an owned M6 testbed configuration without reconfiguring its runtime."""

import argparse
import json
import platform
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from core.config import settings
from core.registry import DEFAULT_DEPLOYMENT as REGISTRY
from core.telemetry import collector_status, fresh_service_statuses
from eval.shadow_campaign import _digest
from eval.shadow_replay import _write_new
from graph.graph_client import GraphClient
from graph.procedure_catalog import capture_procedure_catalog

ROOT = Path(__file__).resolve().parents[1]
WORKLOAD_SOURCES = ("simulation/docker-compose.yml", "simulation/application_canary.py", "simulation/symptom_monitor.py")


def _loadgenerator_profile(config):
    allowed = ("USERS", "FRONTEND_ADDR")
    selected = {key: value for entry in config["Env"] for key, _, value in [entry.partition("=")] if key in allowed}
    users = selected.get("USERS", "")
    front = selected.get("FRONTEND_ADDR")
    if not 1 <= len(users) <= 3 or not users.isascii() or not users.isdecimal() or not 1 <= int(users) <= 500 or front != "frontend:8080":
        raise ValueError("Live loadgenerator settings do not match the reviewed local workload adapter")
    return {"concurrent_users": int(users), "target_is_owned_frontend": True}


def image_snapshot(client, *, registry=REGISTRY):
    configurations = {}
    loopback_bindings = {"127.0.0.1", "::1"}
    for name, service in sorted(registry.by_name.items()):
        item = client.containers.get(service.container_name)
        config = item.attrs["Config"]
        host = item.attrs["HostConfig"]
        net = item.attrs["NetworkSettings"]
        if (item.name != service.container_name or (config["Labels"] or {}).get(registry.ownership_label) != registry.ownership_value
                or registry.network not in net["Networks"] or item.attrs["State"]["Status"] != "running"):
            raise ValueError("The reviewed running deployment does not match runtime ownership")
        if name == "frontend":
            front = net["Ports"].get(f"{service.port}/tcp") or []
            bindings = {row["HostIp"] for row in front if row["HostPort"] == "8080"}
            if not bindings or not bindings & (loopback_bindings | {"0.0.0.0", "::"}):
                raise ValueError("The configured canary cannot target the owned frontend")
        configurations[name] = {"image_id": item.attrs["Image"], "architecture": item.image.attrs["Architecture"],
            "memory_limit_bytes": host["Memory"], "cpu_quota": host["CpuQuota"], "cpu_period": host["CpuPeriod"],
            "cpu_nanos": host["NanoCpus"]}
        if name == "loadgenerator":
            configurations[name]["load_profile"] = _loadgenerator_profile(config)
    return configurations


def _probe_status():
    collector = collector_status(max_age=30)
    evidence = collector.get("evidence_store", {})
    return {"observe_only_ready": collector["state"] == "observe_only", "graph_synced": collector["graph_synced"],
        "retains_component_evidence": evidence.get("enabled") is True and evidence.get("state") == "ready",
        "automatic_delivery_enabled": collector["delivery_enabled"]}


def capture(client, graph, *, workload_settings_id):
    statuses = fresh_service_statuses(graph.get_service_snapshot(), max_age=30)
    topology = graph.get_dependency_topology()
    catalog = capture_procedure_catalog(graph)
    images = image_snapshot(client)
    environment = {"registry_digest": REGISTRY.digest, "topology_digest": _digest(topology), "catalog_digest": catalog.digest,
        "services": images, "docker_server_version": client.version()["Version"], "cpu_architecture": platform.machine()}
    workload = {"settings_id": workload_settings_id,
        "source_sha256": {name: sha256((ROOT / name).read_bytes()).hexdigest() for name in WORKLOAD_SOURCES},
        "loadgenerator_image": images["loadgenerator"]["image_id"], "load_profile": images["loadgenerator"]["load_profile"]}
    probe = _probe_status()
    return {"schema_version": 1, "kind": "m6-local-environment-capture",
        "environment": environment, "environment_digest": _digest(environment), "workload": workload,
        "workload_digest": _digest(workload), "probe_readiness": probe,
        "fresh_graph_healthy_services": sum(status == "HEALTHY" for status in statuses.values()),
        "workload_configuration_independently_reviewed": False,
        "physical_trial_ready": False, "execution_authorized": False}


def main():
    import re

    import docker

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workload-settings-id", required=True, help="Opaque, non-secret reviewed profile label")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", args.workload_settings_id):
        parser.error("A short lowercase workload profile label is required")
    endpoint = urlsplit(settings.neo4j_uri)
    if endpoint.scheme != "bolt" or endpoint.hostname not in {"localhost", "127.0.0.1", "::1"} or not settings.docker_host.startswith("unix:///"):
        parser.error("Only local Neo4j and the local Docker socket are permitted")
    with closing(docker.DockerClient(base_url=settings.docker_host, timeout=10)) as client:
        graph = GraphClient()
        try:
            result = capture(client, graph, workload_settings_id=args.workload_settings_id)
        finally:
            graph.close()
    _write_new(args.output, result)
    print(json.dumps({key: result[key] for key in ("environment_digest", "workload_digest", "probe_readiness",
        "fresh_graph_healthy_services", "physical_trial_ready")}))


if __name__ == "__main__":
    main()
