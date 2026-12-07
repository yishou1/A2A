"""Combine the shared binding manifest with verified runtime availability."""
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path


@lru_cache(maxsize=1)
def definition():
    raw = (Path(__file__).resolve().parents[4] / "config" / "agent-algorithm-toolboxes.json").read_bytes()
    return json.loads(raw), sha256(raw).hexdigest()


def build_agent_toolboxes(catalog, backend):
    from amos_platform.data.scenario_capabilities import functional_agents
    data, digest = definition()
    roles = {row["agent_id"]: row for row in functional_agents()}
    api_ready = (isinstance(backend, dict) and not backend.get("error")
                 and backend.get("execution_supported") is True and backend.get("definition_digest") == digest)
    backend_ids = {row.get("agent_id"): set(row.get("algorithm_ids", [])) for row in backend.get("agents", [])} if isinstance(backend, dict) else {}
    agents = []
    for binding in data["agents"]:
        agent = roles[binding["agent_id"]]
        workflow_ids = {ident for skill in agent.get("skills", []) for ident in skill.get("primary", []) + skill.get("supporting", [])}
        rows = []
        for algorithm_id in dict.fromkeys(binding["algorithm_ids"]):
            packages = [row for row in catalog.get("algorithms", []) if row.get("algorithm_id") == algorithm_id]
            package = next((row for row in packages if row.get("runtime_status") == "ready"), packages[0] if packages else {})
            bound = api_ready and algorithm_id in backend_ids.get(binding["agent_id"], set())
            ready = bound and package.get("runtime_status") == "ready" and not (package.get("backend_type") == "onnx" and not package.get("onnx_runtime_available"))
            rows.append({"algorithm_id": algorithm_id, **deepcopy(data["algorithms"][algorithm_id]),
                         "primary": algorithm_id in binding["primary_ids"],
                         "binding": "workflow" if algorithm_id in workflow_ids else "shared",
                         "callable": bool(ready), "runtime_status": package.get("runtime_status", "unregistered"),
                         "version": package.get("version"), "backend_type": package.get("backend_type"),
                         "unavailable_reason": None if ready else ("共享调用入口未就绪" if not bound else "算法服务未就绪"),
                         "run_endpoint": "/api/v1/a2a/agents/" + binding["agent_id"] + "/algorithms/" + algorithm_id + "/run"})
        agents.append({"agent_id": agent["agent_id"], "name": agent["name"],
                       "responsibilities": agent["responsibilities"], "backend_roles": agent["backend_roles"],
                       "configured_count": len(rows), "callable_count": sum(row["callable"] for row in rows),
                       "minimum_met": len(rows) >= data["minimum_algorithms"], "algorithms": rows})
    return {"schema_version": "amos.agent-toolboxes.v1", "definition_digest": digest,
            "minimum_algorithms": data["minimum_algorithms"], "execution_gateway_ready": api_ready,
            "status": "ready" if api_ready and all(row["callable_count"] >= data["minimum_algorithms"] for row in agents) else "degraded",
            "agents": agents}
