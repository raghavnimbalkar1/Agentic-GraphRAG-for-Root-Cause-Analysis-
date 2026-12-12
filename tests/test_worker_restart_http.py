"""Opt-in public HTTP and SIGKILL acceptance on isolated journals."""

import json
import os
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep

import httpx
import pytest

from core.agent_status import worker_admission
from core.operation_journal import JournalDenied, OperationJournal
from core.registry import DEFAULT_DEPLOYMENT
from tests.test_operation_journal import identity

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    os.getenv("RCA_LIVE_WORKER_TESTS") != "1", reason="Loopback worker restart checks are opt-in")]
ENV = DEFAULT_DEPLOYMENT.environment_id
HELD = "INC-fixture"


def wait_for(check, child):
    deadline = monotonic() + 10
    while monotonic() < deadline and child.poll() is None:
        result = check()
        if result is not None:
            return result
        sleep(0.05)
    raise AssertionError(f"Timed out waiting for worker checkpoint (exit={child.poll()})")


@contextmanager
def server(tmp_path, phase, *, log_name=None):
    audit = tmp_path / "evidence"
    audit.mkdir(exist_ok=True)
    name = log_name or phase
    port_file = tmp_path / f"{name}.port.json"
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "NEO4J_PASSWORD": "synthetic",
           "LLM_PROVIDER": "groq", "AUDIT_DIR": str(audit), "SOPS_DIR": str(tmp_path / "sops"),
           "PYTHONPATH": str(Path(__file__).resolve().parents[1]), "PYTHON_DOTENV_DISABLED": "1"}
    log_path = tmp_path / f"{name}.log"
    with log_path.open("wb") as log:
        child = subprocess.Popen([sys.executable, "-m", "tests.worker_restart_server",
                                 str(audit), phase, str(port_file)], cwd=tmp_path, env=env,
                                stdout=log, stderr=subprocess.STDOUT)
        try:
            port = wait_for(lambda: json.loads(port_file.read_text())["port"] if port_file.exists() else None, child)
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=3, trust_env=False) as http:
                def healthy():
                    try:
                        return True if http.get("/health").json() == {"status": "ok"} else None
                    except (httpx.HTTPError, ValueError):
                        return None

                wait_for(healthy, child)
                yield child, http, port
        except Exception as error:
            error.add_note(log_path.read_text(errors="replace")[-2200:])
            raise
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=3)


def deliver(http, alert_id, *, timeout=3):
    return http.post("/alert", json={"alert_id": alert_id, "service": "paymentservice",
                                   "error_type": "CONNECTION_REFUSED", "message": "isolated fixture"}, timeout=timeout)


def lines(path):
    return path.read_text().splitlines() if path.exists() else []


@pytest.mark.parametrize("phase", [
    "before_decision", "during_execution", "after_effect", "during_verification", "after_report",
])
def test_http_worker_kill_retains_hold_and_denies_replay(tmp_path, phase):
    audit = tmp_path / "evidence"
    journal = OperationJournal(audit / "controlled_operations.sqlite")
    entered = audit / "checkpoint.json"
    effects = [] if phase in {"before_decision", "during_execution"} else [HELD]
    with server(tmp_path, phase) as (child, http, port), ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(deliver, http, HELD, timeout=25)
        try:
            assert wait_for(lambda: json.loads(entered.read_text()) if entered.exists() else None, child) == {"phase": phase}
            assert worker_admission(port) == "worker_hold"
            assert http.get(f"/incidents/{HELD}").json()["status"] == "IN_PROGRESS"
            if phase == "after_effect":
                with server(tmp_path, "restart", log_name="competing") as (_, other, _):
                    denied = deliver(other, "INC-competing")
                    assert denied.status_code == 409 and denied.json()["detail"] == "writer_active"
            assert lines(audit / "effects.txt") == effects
        finally:
            if child.poll() is None:
                child.kill()
            assert child.wait(timeout=5) == -signal.SIGKILL
        with pytest.raises(httpx.RemoteProtocolError):
            first.result(timeout=5)

    with server(tmp_path, "restart") as (_, http, port):
        assert worker_admission(port) == "worker_hold"
        result = http.get(f"/incidents/{HELD}").json()
        assert result["worker_review_required"] is True
        assert result["status"] == ("RESOLVED" if phase == "after_report" else "REVIEW_REQUIRED")
        repeat = deliver(http, HELD)
        assert repeat.status_code == (200 if phase == "after_report" else 409)
        if phase == "after_report":
            assert repeat.json()["worker_review_required"] is True
        refused = deliver(http, "INC-new")
        assert refused.status_code == 409 and refused.json()["detail"] == "worker_review_required"
        with pytest.raises(JournalDenied, match="worker_review_required"):
            journal.reserve(identity(environment_id=ENV), {})
        assert lines(audit / "runs.txt") == [HELD]
        current = journal.pending_worker(ENV)
        reviewed = journal.acknowledge_worker(ENV, HELD, expected_started_at=current["started_at"], approve_review=True)
        assert reviewed["execution_authorized"] is False
        assert worker_admission(port) == "clear"
        assert deliver(http, HELD).status_code == (200 if phase == "after_report" else 409)
        assert deliver(http, "INC-new").status_code == 409
        assert deliver(http, "INC-after-review").json()["status"] == "ESCALATED"
        assert worker_admission(port) == "clear"
    assert lines(audit / "runs.txt") == [HELD, "INC-after-review"]
    assert lines(audit / "effects.txt") == effects
