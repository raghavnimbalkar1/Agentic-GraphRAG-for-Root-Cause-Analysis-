"""Local preflight for offline setup, observe-only sensing, or live delivery."""

import argparse
import json
from pathlib import Path
import sys
import httpx


def api_reachability() -> bool:
    from core.config import settings
    try:
        response = httpx.get(f"http://127.0.0.1:{settings.alert_listen_port}/health",
                             timeout=3, trust_env=False)
        return response.status_code == 200 and response.json() == {"status": "ok"}
    except (httpx.HTTPError, ValueError):
        return False


def control_reachability(client) -> bool:
    from agent.tools.control_gateway import ControlSession
    from core.config import settings
    from core.health import NETWORK
    probe = None
    program = (
        "import os,urllib.request,urllib.error; "
        "r=urllib.request.Request(os.environ['RCA_CONTROL_URL'],data=b'{\"operation\":\"restart\"}',"
        "headers={'Authorization':'Bearer invalid-preflight-token'},method='POST'); "
        "\ntry: urllib.request.urlopen(r,timeout=5); raise SystemExit(1)"
        "\nexcept urllib.error.HTTPError as e: raise SystemExit(0 if e.code==403 else 1)"
    )
    try:
        with ControlSession(client, settings.sops_dir / "container/restart.sh", "frontend", 20) as control:
            try:
                probe = client.containers.run(
                    settings.sop_executor_image, ["python3", "-c", program],
                    environment={"RCA_CONTROL_URL": control["RCA_CONTROL_URL"]}, network=NETWORK,
                    extra_hosts={"host.docker.internal": "host-gateway"},
                    detach=True, remove=False, user="1000:1000", read_only=True,
                    cap_drop=["ALL"], security_opt=["no-new-privileges"], mem_limit="128m",
                    pids_limit=32, nano_cpus=250_000_000, labels={"rca.role": "preflight"},
                )
                return probe.wait(timeout=10).get("StatusCode") == 0
            finally:
                if probe is not None:
                    probe.remove(force=True)
    except Exception:
        return False


def check(live: bool) -> dict:
    root = Path(__file__).resolve().parents[1]
    result = {"python_compatible": sys.version_info >= (3, 11), "env_file": (root / ".env").is_file(),
              "executor_definition": (root / "sop-executor" / "Dockerfile").is_file()}
    if not live:
        result["live_checks"] = "not_requested"
        return result
    import docker
    from core.agent_status import worker_admission
    from core.config import settings
    from core.health import SERVICES, observe_many
    from graph.graph_client import GraphClient
    from simulation.incident_tracking import collector_ready
    from core.telemetry import collector_status
    client = None
    try:
        client = docker.DockerClient(base_url=settings.docker_host, timeout=5)
        result["docker"] = bool(client.ping())
        observations = observe_many(client, SERVICES)
        result["service_health"] = {name: item.status for name, item in observations.items()}
        result["all_services_healthy"] = len(observations) == len(SERVICES) and all(item.healthy for item in observations.values())
        result["managed_targets"] = all(client.containers.get(name).attrs.get("Config", {}).get("Labels", {}).get("rca.managed") == "online-boutique" for name in SERVICES)
        result["restricted_control_reachable"] = control_reachability(client)
    except Exception as exc:
        result.update(docker=False, docker_error=type(exc).__name__, restricted_control_reachable=False)
    finally:
        if client is not None:
            client.close()
    try:
        graph = GraphClient()
        result["neo4j"] = graph.health_check()
        result["catalog_counts"] = graph.node_counts()
        graph.close()
    except Exception as exc:
        result.update(neo4j=False, graph_error=type(exc).__name__)
    result["collector_fresh"] = collector_ready(require_delivery=False)
    result["alert_delivery_enabled"] = collector_ready()
    result["collector"] = collector_status()
    result["api_reachable"] = api_reachability()
    result["worker_admission"] = worker_admission(settings.alert_listen_port) if result["api_reachable"] else "unavailable"
    result["llm_connectivity"] = "not_probed_no_paid_call"
    return result


def observe_only_baseline() -> dict:
    from core.agent_status import worker_admission
    from core.config import settings
    from core.registry import DEFAULT_DEPLOYMENT
    from core.telemetry import collector_status, fresh_service_statuses
    from graph.graph_client import GraphClient

    telemetry = collector_status()
    api = api_reachability()
    result = {
        "profile": "observe_only", "api_reachable": api,
        "worker_admission": worker_admission(settings.alert_listen_port) if api else "unavailable",
        "collector_state": telemetry["state"], "delivery_enabled": telemetry["delivery_enabled"],
        "collector_ready": (telemetry.get("schema_version") == 2 and telemetry["state"] == "observe_only"
                            and telemetry["sensing_ready"] and telemetry["graph_synced"]
                            and telemetry["delivery_enabled"] is False),
        "storefront_http": None, "healthy_services": 0, "expected_services": len(DEFAULT_DEPLOYMENT.by_name),
        "all_services_healthy": False, "checkout": "not_run", "llm_connectivity": "not_probed_no_paid_call",
    }
    try:
        result["storefront_http"] = httpx.get("http://127.0.0.1:8080/", timeout=3, trust_env=False).status_code
    except httpx.HTTPError:
        pass
    graph = None
    try:
        graph = GraphClient()
        statuses = fresh_service_statuses(graph.get_service_snapshot(), max_age=30)
        expected = set(DEFAULT_DEPLOYMENT.by_name)
        result["healthy_services"] = sum(statuses.get(service) == "HEALTHY" for service in expected)
        result["all_services_healthy"] = set(statuses) == expected and set(statuses.values()) == {"HEALTHY"}
    except Exception as exc:
        result["graph_error"] = type(exc).__name__
    finally:
        if graph is not None:
            graph.close()
    result["ready"] = (api and result["worker_admission"] == "clear" and result["collector_ready"]
                       and result["storefront_http"] == 200 and result["all_services_healthy"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--live", action="store_true")
    profile.add_argument("--observe-only", action="store_true",
                         help="Check the observable baseline without checkout or Docker operations")
    args = parser.parse_args()
    if args.observe_only:
        result = observe_only_baseline()
        print(json.dumps(result, indent=2))
        raise SystemExit(0 if result["ready"] else 1)
    result = check(args.live)
    print(json.dumps(result, indent=2))
    required = ["python_compatible", "env_file", "executor_definition"]
    if args.live:
        required += ["docker", "neo4j", "all_services_healthy", "managed_targets", "restricted_control_reachable", "collector_fresh", "alert_delivery_enabled", "api_reachable"]
    ready = all(result.get(key, False) for key in required)
    raise SystemExit(0 if ready and (not args.live or result["worker_admission"] == "clear") else 1)


if __name__ == "__main__":
    main()
