"""The workload capture exports only reviewed configuration values."""

import pytest

from eval.m6_environment import _loadgenerator_profile


def test_only_workload_allowlist_is_projected():
    assert _loadgenerator_profile({"Env": ["PRIVATE=secret", "USERS=5", "FRONTEND_ADDR=frontend:8080"]}) == {
        "concurrent_users": 5, "target_is_owned_frontend": True}


@pytest.mark.parametrize("env", [["USERS=5", "FRONTEND_ADDR=unreviewed"], ["USERS=0", "FRONTEND_ADDR=frontend:8080"],
    ["USERS=secret", "FRONTEND_ADDR=frontend:8080"], ["USERS=5"]])
def test_unreviewed_workload_is_not_frozen(env):
    with pytest.raises(ValueError, match="reviewed local workload"):
        _loadgenerator_profile({"Env": env})
