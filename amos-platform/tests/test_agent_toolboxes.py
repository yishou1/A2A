from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from amos_platform.data.agent_toolboxes import build_agent_toolboxes, definition


def data():
    spec, digest = definition()
    catalog = {"algorithms": [{"algorithm_id": ident, "version": "1.0.0", "backend_type": "python_http_service", "runtime_status": "ready"}
                              for ident in spec["algorithms"]]}
    backend = {"execution_supported": True, "definition_digest": digest, "agents": deepcopy(spec["agents"])}
    return spec, catalog, backend


def test_live_counts_use_unique_healthy_bound_algorithms_and_config_has_no_eight_item_cap():
    spec, catalog, backend = data()
    catalog["algorithms"].append(deepcopy(catalog["algorithms"][0]))
    view = build_agent_toolboxes(catalog, backend)
    assert view["status"] == "ready"
    assert [agent["configured_count"] for agent in view["agents"]] == [12, 10, 10, 11, 9, 10]
    assert [agent["callable_count"] for agent in view["agents"]] == [12, 10, 10, 11, 9, 10]
    catalog["algorithms"][0]["runtime_status"] = "unavailable"
    catalog["algorithms"][-1]["runtime_status"] = "unavailable"
    assert build_agent_toolboxes(catalog, backend)["agents"][0]["callable_count"] == 11
    catalog["algorithms"] = []
    offline = build_agent_toolboxes(catalog, backend)
    assert all(agent["callable_count"] == 0 and agent["configured_count"] >= 8 for agent in offline["agents"])


def test_missing_execution_gateway_and_mismatched_definitions_never_claim_callable():
    _, catalog, backend = data()
    for invalid in ({"error": True}, {**backend, "definition_digest": "wrong"}, {**backend, "execution_supported": False}):
        view = build_agent_toolboxes(catalog, invalid)
        assert not view["execution_gateway_ready"]
        assert all(agent["callable_count"] == 0 for agent in view["agents"])
    backend["agents"][0]["algorithm_ids"].remove("clustering_engine")
    a1 = build_agent_toolboxes(catalog, backend)["agents"][0]
    assert a1["callable_count"] == 11
    assert all(not row.get("used") for row in a1["algorithms"])


def test_amos_routes_forward_only_tool_contract_and_expose_proxy_errors(monkeypatch):
    from flask import Flask, Blueprint
    from amos_platform.api.routes import a2a_routes
    bridge = SimpleNamespace(get_agent_toolboxes=Mock(return_value={"agents": []}),
                             run_agent_tool=Mock(return_value={"agent_id": "A3", "result": {"ok": True}}))
    monkeypatch.setattr(a2a_routes, "get_bridge", lambda: bridge)
    app = Flask(__name__)
    bp = Blueprint("tools-test", __name__)
    a2a_routes.register_a2a_routes(bp)
    app.register_blueprint(bp)
    http = app.test_client()
    assert http.get("/api/v1/a2a/agent-toolboxes").status_code == 200
    url = "/api/v1/a2a/agents/A3/algorithms/clustering_engine/run"
    assert http.post(url, json={"inputs": []}).status_code == 400
    assert http.post(url, json={"inputs": {}, "url": "untrusted", "params": {}}).status_code == 200
    bridge.run_agent_tool.assert_called_once_with("A3", "clustering_engine", {"inputs": {}, "params": {}})
    bridge.run_agent_tool.return_value = {"error": True, "code": 503, "detail": "offline"}
    assert http.post(url, json={"inputs": {}}).status_code == 503
