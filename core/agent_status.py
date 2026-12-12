"""Read the loopback worker admission projection without invoking the graph."""

import httpx


def worker_admission(port: int) -> str:
    try:
        response = httpx.get(f"http://127.0.0.1:{port}/admission", timeout=2, trust_env=False)
        if response.status_code == 200:
            payload = response.json()
            state = payload.get("worker_admission") if isinstance(payload, dict) else None
            if isinstance(state, str) and state in {"clear", "worker_hold", "controlled_hold", "capacity", "unavailable"}:
                return state
    except (httpx.HTTPError, ValueError):
        pass
    return "unavailable"
