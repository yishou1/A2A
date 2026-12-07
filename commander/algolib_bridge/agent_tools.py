"""Role-bound shared algorithm tools, separate from default workflow selection."""
from copy import deepcopy
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import uuid

from algolib_bridge.client import AlgorithmLibraryClient, AlgorithmLibraryError, AlgorithmRunCall
from algolib_bridge.config import AlgolibSettings


@lru_cache(maxsize=1)
def load_toolbox_definition():
    path = Path(__file__).resolve().parents[2] / "config" / "agent-algorithm-toolboxes.json"
    raw = path.read_bytes()
    definition = json.loads(raw)
    minimum = definition["minimum_algorithms"]
    ids = set()
    for row in definition["agents"]:
        if row["agent_id"] in ids:
            raise ValueError("Duplicate Agent toolbox")
        ids.add(row["agent_id"])
        algorithms = row["algorithm_ids"]
        if len(set(algorithms)) != len(algorithms) or len(algorithms) < minimum:
            raise ValueError("Agent toolbox must contain distinct algorithms meeting its minimum")
        if not set(algorithms) <= definition["algorithms"].keys() or not set(row["primary_ids"]) <= set(algorithms):
            raise ValueError("Invalid toolbox algorithm reference")
    return definition, sha256(raw).hexdigest()


class AgentAlgorithmTools:
    """A1-A6 can invoke these tools with the existing algorithm input contracts.

    This does not widen the LLM's task-specific whitelist or change defaults.
    Each explicit tool invocation is checked against the Agent binding and the
    active AlgoLib registry before forwarding to the existing /run endpoint.
    """

    def __init__(self, client=None):
        settings = replace(AlgolibSettings.load(), transport="gateway", backend="algolib",
                           base_url=os.environ.get("ALGOLIB_BASE_URL", "http://127.0.0.1:8088").rstrip("/"),
                           enable_llm=False, fallback_local=False)
        self.client = client or AlgorithmLibraryClient(settings)

    def describe(self):
        definition, digest = load_toolbox_definition()
        return {"schema_version": definition["schema_version"], "definition_digest": digest,
                "execution_supported": True, "agents": deepcopy(definition["agents"])}

    def run(self, agent_id, algorithm_id, *, inputs, params=None, version=None, backend_type=None):
        definition, _ = load_toolbox_definition()
        agent = next((item for item in definition["agents"] if item["agent_id"] == agent_id), None)
        if agent is None:
            raise KeyError("Unknown Agent")
        if algorithm_id not in agent["algorithm_ids"]:
            raise PermissionError("Algorithm is not bound to this Agent")
        if not isinstance(inputs, dict) or (params is not None and not isinstance(params, dict)):
            raise ValueError("Algorithm inputs and params must be objects")
        # The real library returns active package metadata without a status
        # field. Ask the registry to filter, rather than inventing that field.
        candidates = [item for item in self.client.list_algorithms(active_only=True)
                      if item.get("algorithm_id") == algorithm_id and str(item.get("status", "active")).lower() == "active"
                      and (version is None or item.get("version") == version)
                      and (backend_type is None or item.get("backend_type") == backend_type)]
        if not candidates:
            raise ValueError("The selected algorithm package is not active")
        package = next((item for item in candidates if item.get("backend_type") == "python_http_service"), candidates[0])
        request_id = "agent-tool-" + agent_id + "-" + uuid.uuid4().hex
        call = AlgorithmRunCall(algorithm_id=algorithm_id, version=package["version"],
                                backend_type=package["backend_type"], inputs=deepcopy(inputs),
                                params=deepcopy(params or {}), reason="explicit_shared_agent_tool")
        result = self.client.run_algorithm(request_id=request_id, trace_id=request_id, call=call)
        if not result.get("ok"):
            raise AlgorithmLibraryError(str(result.get("error") or "Algorithm execution failed"))
        return {"agent_id": agent_id, "algorithm_id": algorithm_id, "request_id": request_id,
                "execution_source": "shared_agent_tool", "result": result}
