from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from algolib_bridge.agent_tools import AgentAlgorithmTools, load_toolbox_definition
from algolib_bridge.client import AlgorithmLibraryError
from commander_agent.manager_api import build_workflow_manager_app


def tools():
    client = Mock()
    client.list_algorithms.return_value = [
        {"algorithm_id": "clustering_engine", "version": "1.0.0", "backend_type": "python_http_service", "status": "active"},
        {"algorithm_id": "clustering_engine", "version": "2.0.0", "backend_type": "onnx", "status": "disabled"},
    ]
    client.run_algorithm.return_value = {"ok": True, "outputs": {"clusters": [[0, 1]]}}
    return AgentAlgorithmTools(client), client


def test_six_toolboxes_are_distinct_and_exceed_minimum_without_changing_default_bindings():
    definition, _ = load_toolbox_definition()
    assert [len(row["algorithm_ids"]) for row in definition["agents"]] == [12, 10, 10, 11, 9, 10]
    assert {row["agent_id"] for row in definition["agents"]} == {"A1", "A2", "A3", "A4", "A5", "A6"}
    for row in definition["agents"]:
        assert len(set(row["algorithm_ids"])) == len(row["algorithm_ids"])
        assert len(row["algorithm_ids"]) >= definition["minimum_algorithms"]
    service, _ = tools()
    first = service.describe()
    first["agents"][0]["algorithm_ids"].clear()
    assert service.describe()["agents"][0]["algorithm_ids"]


def test_role_whitelist_rejects_before_network_and_inactive_packages_cannot_run():
    service, client = tools()
    with pytest.raises(PermissionError):
        service.run("A5", "battlefield_rtdetr_detector", inputs={})
    with pytest.raises(KeyError):
        service.run("other", "clustering_engine", inputs={})
    client.list_algorithms.assert_not_called()
    with pytest.raises(ValueError):
        service.run("A3", "clustering_engine", inputs={}, version="2.0.0")
    client.run_algorithm.assert_not_called()


def test_real_client_contract_is_forwarded_with_server_selected_package():
    service, client = tools()
    inputs = {"points": [[0, 0], [1, 1]]}
    expected = deepcopy(inputs)
    result = service.run("A3", "clustering_engine", inputs=inputs, params={"eps": 1.0})
    assert result["result"]["outputs"]["clusters"] == [[0, 1]]
    call = client.run_algorithm.call_args.kwargs["call"]
    assert (call.algorithm_id, call.version, call.backend_type) == ("clustering_engine", "1.0.0", "python_http_service")
    call.inputs["points"].clear()
    assert inputs == expected
    assert result["request_id"].startswith("agent-tool-A3-")
    client.run_algorithm.return_value = {"ok": False, "error": {"code": "INVALID_INPUT"}}
    with pytest.raises(AlgorithmLibraryError):
        service.run("A3", "clustering_engine", inputs={})


def test_active_catalog_metadata_without_status_is_supported():
    service, client = tools()
    client.list_algorithms.return_value[0].pop("status")
    assert service.run("A3", "clustering_engine", inputs={})["result"]["ok"]
    client.list_algorithms.assert_called_once_with(active_only=True)


def test_manager_api_exposes_tool_permissions_and_preserves_failures():
    app = build_workflow_manager_app(manager=SimpleNamespace(shutdown=lambda: None))
    service, client = tools()
    app.state.agent_algorithm_tools = service
    with TestClient(app) as http:
        assert http.get("/agent-toolboxes").json()["execution_supported"] is True
        assert http.post("/agents/A5/algorithms/battlefield_rtdetr_detector/run", json={"inputs": {}}).status_code == 403
        assert http.post("/agents/A3/algorithms/clustering_engine/run", json={"inputs": []}).status_code == 422
        response = http.post("/agents/A3/algorithms/clustering_engine/run", json={"inputs": {"points": [[0, 0]]}})
        assert response.status_code == 200
        assert response.json()["agent_id"] == "A3"
        client.run_algorithm.return_value = {"ok": False, "error": "bad payload"}
        assert http.post("/agents/A3/algorithms/clustering_engine/run", json={"inputs": {}}).status_code == 502
