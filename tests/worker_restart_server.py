"""Isolated HTTP worker fixture: real routing and persistence, simulated effects only."""

import os
import socket
import sys
from pathlib import Path
from threading import Event

import uvicorn

from agent import graph, main
from agent.nodes import evaluator
from core.audit import write_json_atomic
from core.schemas import ExecutionResult


class LocalGraph:
    def health_check(self):
        return True

    def node_counts(self):
        return {}

    def update_service_status(self, *_args):
        pass

    def close(self):
        pass


def configure(root, phase):
    def pause(checkpoint):
        if phase == checkpoint:
            write_json_atomic(root / "checkpoint.json", {"phase": phase})
            Event().wait(30)
            raise RuntimeError("Fixture checkpoint was not interrupted")

    def append(name, value):
        with (root / name).open("a") as out:
            out.write(value + "\n")
            out.flush()
            os.fsync(out.fileno())

    def retrieve(state):
        append("runs.txt", state["alert_id"])
        return {"root_cause_node": "paymentservice", "dependency_chain": ["paymentservice"],
                "root_condition": "CONNECTION_REFUSED", "current_skill": "Payment_Restart_SOP"}

    def decide(_state):
        pause("before_decision")
        return {"llm_decision": "escalate" if phase == "restart" else "execute"}

    def execute(state):
        pause("during_execution")
        append("effects.txt", state["alert_id"])
        pause("after_effect")
        return {"execution_history": [ExecutionResult(
            skill_name="Payment_Restart_SOP", script_path="synthetic", exit_code=0, attempt=1,
            success=True, sandbox_cleaned=True)]}

    def verify(scope):
        pause("during_verification")
        return {service: {"healthy": True} for service in scope}

    def report(state):
        result = evaluator.generate_report(state)
        pause("after_report")
        return result

    main.GraphClient = evaluator.GraphClient = LocalGraph
    graph.retrieve_context = retrieve
    graph.llm_decide = decide
    graph.run_sop = execute
    graph.generate_report = report
    evaluator.verify_incident = verify
    main.agent_graph = graph.build_graph().compile()


if __name__ == "__main__":
    root, phase, port_file = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    if main.settings.audit_dir != root:
        raise ValueError("Isolated audit directory required")
    configure(root, phase)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        write_json_atomic(port_file, {"port": listener.getsockname()[1]})
        uvicorn.Server(uvicorn.Config(main.app, log_level="critical", access_log=False)).run(sockets=[listener])
