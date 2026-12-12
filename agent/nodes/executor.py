"""
agent/nodes/executor.py

Layer 4: Secure Execution Sandbox

Phase 5 — real execution. Replaces the Phase 4 stub.

Resolves the SOP script's path to an absolute host path (Neo4j stores
container-relative paths like "/sops/redis/restart.sh"; this gets mapped
to the actual project directory on the host running the agent), then
calls sandbox_tools.execute_sop() to run it in an isolated container.
"""

from __future__ import annotations

from pathlib import Path
from time import monotonic
import docker

from core import get_logger, settings
from agent.state import AgentState
from agent.tools.sandbox_tools import execute_sop

log = get_logger(__name__)

# Neo4j stores paths like "/sops/redis/restart.sh" (container-style).
# Map that prefix to the actual project sops/ directory on the host.
PROJECT_ROOT = Path(__file__).resolve().parents[2]   # agent/nodes/ -> project root
SOPS_ROOT    = settings.sops_dir.resolve()


def _resolve_host_path(neo4j_script_path: str) -> str:
    """
    Converts a Neo4j-stored path like "/sops/redis/restart.sh" into the
    actual absolute path on the host filesystem.
    """
    relative = neo4j_script_path.lstrip("/")
    if relative.startswith("sops/"):
        relative = relative[len("sops/"):]
    root = SOPS_ROOT.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("SOP must be an existing file inside the approved sops directory")
    return str(path)


def run_sop(state: AgentState) -> AgentState:
    """
    Execute the currently retrieved SOP script inside the Docker sandbox.
    """
    skill       = state.get("current_skill", "unknown")
    script_path = state.get("current_script", "")
    script_type = state.get("current_script_type", "bash")
    timeout = state.get("current_timeout", 30)

    def work_budget_exhausted():
        deadline = state.get("work_deadline")
        return deadline is not None and monotonic() + timeout >= deadline

    if work_budget_exhausted():
        return {**state, "error_message": "Incident work budget does not cover SOP execution"}

    if not script_path:
        log.error("executor_no_script_path", skill=skill)
        history = list(state.get("execution_history", []))
        return {**state, "execution_history": history}

    try:
        host_path = _resolve_host_path(script_path)
    except ValueError as exc:
        return {**state, "error_message": str(exc), "llm_decision": "escalate"}

    from core.health import observe_many
    client = None
    try:
        root = state.get("root_cause_node")
        client = docker.DockerClient(base_url=settings.docker_host, timeout=5)
        observed = observe_many(client, [root]).get(root)
        condition = state.get("root_condition") or state.get("current_trigger")
        if observed is None or observed.status != condition:
            raise ValueError("Root fault changed or cannot be independently confirmed; review required")
    except Exception as exc:
        return {**state, "error_message": f"Execution preflight failed: {exc}", "llm_decision": "escalate"}
    finally:
        if client is not None:
            client.close()

    log.info(
        "executor_invoking_sandbox",
        skill=skill,
        neo4j_path=script_path,
        host_path=host_path,
        script_type=script_type,
    )

    # Build env vars the script needs. For redis scripts, point at the
    # actual running container/network names from the simulation stack.
    env_vars = {
        "TARGET_CONTAINER": state.get("root_cause_node", ""),
        "REDIS_HOST":        state.get("root_cause_node", "redis-cart"),
        "REDIS_PORT":        "6379",
        "RCA_INCIDENT_ID":   state.get("alert_id", ""),
    }

    if work_budget_exhausted():
        return {**state, "error_message": "Incident work budget expired during execution preflight"}
    result = execute_sop(
        script_path=host_path,
        script_type=script_type,
        risk_level=state.get("current_risk_level", "LOW"),
        env_vars=env_vars,
        timeout=timeout,
    )

    # Attach the actual skill name (sandbox_tools doesn't know it)
    result.skill_name = skill
    result.attempt = state.get("attempt_count", 0) + 1

    log.info(
        "executor_sandbox_result",
        skill=skill,
        exit_code=result.exit_code,
        success=result.success,
        duration_s=result.duration_s,
    )

    history = list(state.get("execution_history", []))
    history.append(result)
    from agent.tools.control_gateway import SCRIPT_OPERATIONS
    controlled = Path(host_path).relative_to(SOPS_ROOT).as_posix() in SCRIPT_OPERATIONS
    error = None
    if not result.sandbox_cleaned:
        error = "Executor container cleanup failed; further execution stopped"
    elif controlled and not result.success:
        error = "Controlled operation unsuccessful or uncertain; review required before further execution"

    return {
        **state,
        "execution_history": history,
        "error_message": error,
    }
