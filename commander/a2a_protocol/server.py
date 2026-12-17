from fastapi import FastAPI, Depends, HTTPException, Header, Response
from fastapi.responses import JSONResponse, StreamingResponse
import uvicorn
import asyncio
import json
import os
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from urllib.parse import urljoin
from starlette.concurrency import run_in_threadpool

from a2a_protocol.messages import (
    build_task_error_response,
    build_task_response,
    is_success_response,
)
from observability import exception_diagnostics, log_event
from resource_monitor import ResourceMonitor, utc_now_iso
from model_registry import ModelRegistry
from idempotency_store import IdempotencyStore
from a2a_protocol.task_store import AsyncTaskStore
from protocol_contracts import (
    ContractValidationError,
    PROTOCOL_VERSION,
    validate_task_payload,
    validate_task_response,
)
from skill_catalog import enrich_skill_contract, professional_skills_for_role
from distributed_coordination.agent_state import AgentCoordinationStore
from bounded_cache import BoundedLRUCache, env_positive_int, process_rss_bytes


DEFAULT_ASYNC_SKILLS = {
    "decision_planning_analysis",
    "compliance_authorization",
    "compliance_authorization_analysis",
    "plan_strike_control",
}

def verify_token(authorization: str = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return authorization.split("Bearer ")[1]

DEFAULT_ROLE_SKILLS = {
    "recon": [
        {
            "id": "scan_beach_defenses",
            "name": "Beach Defense Reconnaissance",
            "description": "探测/侦察滩头防御、敌方阵地和环境信息。",
            "tags": ["recon", "reconnaissance", "detect", "探测", "侦察"],
        }
    ],
    "artillery": [
        {
            "id": "suppress_beach_sector_A",
            "name": "Artillery Suppression",
            "description": "对指定区域执行火力压制并返回打击结果。",
            "tags": ["artillery", "suppression", "firepower", "火力压制"],
        }
    ],
    "evaluator": [
        {
            "id": "evaluate_strike",
            "name": "Strike Evaluation",
            "description": "评估侦察和火力压制结果，给出效果评分。",
            "tags": ["evaluate", "assessment", "score", "评估"],
        }
    ],
    "assault": [
        {
            "id": "capture_beachhead",
            "name": "Beachhead Assault",
            "description": "执行突击占领任务并返回突击结果。",
            "tags": ["assault", "capture", "突击", "占领"],
        }
    ],
    "execution_control": [
        {
            "id": "generate_execution_commands",
            "name": "Execution Control Planning",
            "description": "基于态势与规则生成可执行 strike/assault 指令。",
            "tags": ["execution_control", "planning", "command", "执行控制"],
        },
        {
            "id": "plan_strike_control",
            "name": "Strike Execution Control",
            "description": "火力压制阶段：关联规则 + 运动预测，生成 strike 指令。",
            "tags": ["execution_control", "strike", "planning", "火力控制"],
        },
        {
            "id": "plan_assault_control",
            "name": "Assault Execution Control",
            "description": "突击阶段：关联规则 + 运动预测，生成 assault 指令。",
            "tags": ["execution_control", "assault", "planning", "突击控制"],
        },
    ],
    "closed_loop": [
        {
            "id": "closed_loop_optimization",
            "name": "Closed Loop Optimization",
            "description": "执行闭环评估与优化并返回结构化结果。",
            "tags": ["closed_loop", "optimization", "闭环", "优化"],
        }
    ],
}


def default_skills_for_role(role: str) -> list[dict]:
    """Return the built-in demo skills plus the professional capability skills."""
    skills = [enrich_skill_contract(skill) for skill in DEFAULT_ROLE_SKILLS.get(role, [])]
    known_ids = {skill.get("id") for skill in skills}
    for professional in professional_skills_for_role(role):
        if professional.get("id") not in known_ids:
            skills.append(enrich_skill_contract(professional))
    return skills


def skill_tokens(skills: list[dict]) -> list[str]:
    tokens = []
    for skill in skills or []:
        for value in [
            skill.get("id"),
            skill.get("name"),
            skill.get("description"),
            *(skill.get("tags") or []),
        ]:
            if value:
                tokens.append(str(value))
    seen = set()
    unique = []
    for token in tokens:
        key = token.lower()
        if key not in seen:
            seen.add(key)
            unique.append(token)
    return unique


def skills_metadata(skills: list[dict]) -> dict:
    skill_ids = [str(skill.get("id")) for skill in skills or [] if skill.get("id")]
    return {
        "skill_ids": ",".join(skill_ids),
        "skills": ",".join(skill_tokens(skills)),
    }


class A2ABaseAgent:
    def __init__(
        self,
        name: str,
        description: str,
        role: str,
        port: int,
        skills: list[dict] = None,
        resource_monitor=None,
        models=None,
        idempotency_db_path: str | None = None,
        idempotency_namespace: str | None = None,
        max_concurrent_tasks: int | None = None,
        coordination_client_factory=None,
    ):
        self.name = name
        self.description = description
        self.role = role
        self.port = port
        self.skills = (
            [enrich_skill_contract(skill) for skill in skills]
            if skills is not None
            else default_skills_for_role(role)
        )
        self.started_at = time.time()
        self.ready = True
        self.heartbeat_status_provider = None
        self.resource_monitor = resource_monitor or ResourceMonitor()
        configured_concurrency = (
            max_concurrent_tasks
            if max_concurrent_tasks is not None
            else os.environ.get("A2A_AGENT_MAX_CONCURRENT_TASKS", "1")
        )
        self.max_concurrent_tasks = max(1, int(configured_concurrency))
        self.model_registry = models if isinstance(models, ModelRegistry) else ModelRegistry(models)
        state_db = idempotency_db_path or os.environ.get(
            "A2A_AGENT_STATE_DB",
            os.path.join(".a2a_state", "agent_idempotency.db"),
        )
        self.idempotency_store = IdempotencyStore(
            state_db,
            namespace=idempotency_namespace or f"{self.name}:{self.port}",
        )
        task_db = os.environ.get("A2A_AGENT_TASK_DB")
        if not task_db:
            task_db = os.path.join(os.path.dirname(state_db), "agent_tasks.db")
        self.async_task_store = AsyncTaskStore(
            task_db,
            namespace=idempotency_namespace or f"{self.name}:{self.port}",
        )
        configured_async_skills = os.environ.get("A2A_ASYNC_SKILLS")
        self.async_skill_ids = {
            item.strip()
            for item in (
                configured_async_skills.split(",")
                if configured_async_skills is not None
                else DEFAULT_ASYNC_SKILLS
            )
            if item.strip()
        }
        self.async_queue_max = env_positive_int("A2A_ASYNC_QUEUE_MAX", 32)
        self._async_queue = None
        self._async_worker_task = None
        self._async_recovered = False
        self._task_response_cache = BoundedLRUCache(
            max_items=env_positive_int("A2A_AGENT_RESPONSE_CACHE_MAX_ITEMS", 64),
            max_bytes=env_positive_int(
                "A2A_AGENT_RESPONSE_CACHE_MAX_BYTES", 32 * 1024 * 1024
            ),
        )
        self._stream_response_cache = BoundedLRUCache(
            max_items=env_positive_int("A2A_AGENT_STREAM_CACHE_MAX_ITEMS", 32),
            max_bytes=env_positive_int(
                "A2A_AGENT_STREAM_CACHE_MAX_BYTES", 8 * 1024 * 1024
            ),
        )
        self._workflow_work_lists = BoundedLRUCache(
            max_items=env_positive_int("A2A_AGENT_WORK_LIST_MAX_ITEMS", 32),
            max_bytes=env_positive_int(
                "A2A_AGENT_WORK_LIST_MAX_BYTES", 8 * 1024 * 1024
            ),
        )
        self._recovery_notices = []
        self._inflight_tasks = {}
        self._metrics = {
            "tasks_received": 0,
            "tasks_completed": 0,
            "tasks_failed": 0,
            "stream_requests": 0,
            "cache_hits": 0,
            "active_tasks": 0,
            "total_duration_ms": 0.0,
            "last_error": None,
            "last_work_item": None,
        }
        self._last_error_details = None
        self._state_lock = threading.RLock()
        self.coordination_client_factory = coordination_client_factory
        self.coordination_store = AgentCoordinationStore(
            f"{self.name}@{self.port}",
            self._coordination_resource_state,
        )
        self.app = FastAPI(title=name)
        self.setup_routes()

    def get_agent_card(self):
        auth_server_base = os.environ.get("A2A_AUTH_SERVER_BASE", "http://127.0.0.1:8080")
        auth_server_base = auth_server_base.rstrip("/") + "/"
        card = {
            "protocolVersion": PROTOCOL_VERSION,
            "name": self.name,
            "description": self.description,
            "role": self.role,
            "skills": deepcopy(self.skills),
            "models": self.model_registry.list_models(),
            "securitySchemes": {
                "openIdConnect": {
                    "type": "openIdConnect",
                    "authorizationUrl": urljoin(auth_server_base, "auth"),
                    "tokenUrl": urljoin(auth_server_base, "post")
                }
            },
            "sendMessageEndpoint": "/sendMessage",
            "sendMessageStreamEndpoint": "/sendMessageStream",
            "workListEndpoint": "/workflows/{workflow_id}/work-list",
            "workflowCleanupEndpoint": "/workflows/{workflow_id}/cache",
            "healthEndpoint": "/health",
            "readyEndpoint": "/ready",
            "metricsEndpoint": "/metrics",
            "resourcesEndpoint": "/resources",
            "modelsEndpoint": "/models",
            "recoveryEndpoint": "/recovery/notify",
            "coordinationEndpoint": "/coordination/cbba",
            "maxConcurrentTasks": self.max_concurrent_tasks,
            "supportsAsyncTasks": bool(self.async_skill_ids),
            "asyncSkills": sorted(self.async_skill_ids),
            "taskStatusEndpoint": "/tasks/{task_id}",
        }
        if self.skills:
            card["skills"] = self.skills
        return card

    async def handle_message(self, payload: dict):
        return {
            "task_id": self._task_id_from_payload(payload),
            "status": "Accepted",
            "message": f"{self.name} received task {payload.get('command')}"
        }

    def skill_definition(self, skill_id: str | None) -> dict | None:
        if not skill_id:
            return None
        return next(
            (skill for skill in self.skills if skill.get("id") == skill_id),
            None,
        )

    def execute_task(self, payload):
        output_hint = payload.get("output_hint") or "result"
        message = f"{self.name} completed command={payload.get('command')}"
        output = {output_hint: self._default_output_value(output_hint, payload)}
        return output, message

    def _default_output_value(self, output_hint, payload):
        if output_hint == "recon_report":
            sector = payload.get("input", {}).get("sector", "unknown sector")
            return f"{sector} is heavily fortified with overlapping defensive positions."
        if output_hint == "strike_result":
            coordinates = payload.get("input", {}).get("coordinates", "unknown coordinates")
            return f"Suppression barrage executed on {coordinates}."
        if output_hint == "eval_score":
            if payload.get("input", {}).get("mock_eval_score") is None:
                return {"assessment_status": "insufficient_data", "missing_fields": ["mock_eval_score"]}
            return int(payload.get("input", {}).get("mock_eval_score"))
        if output_hint == "assault_result":
            coordinates = payload.get("input", {}).get("coordinates", "unknown coordinates")
            return f"Assault unit captured objective at {coordinates}."
        if output_hint == "intelligence_packet":
            return {
                "packet_id": "mock-packet",
                "mission_id": payload.get("workflow_id", "WF-MOCK"),
                "summary": "mock tactical intelligence",
                "targets": [],
            }
        return f"{self.name} completed {payload.get('command')}"

    async def execute_stream(self, payload):
        # 默认的流式状态汇报
        yield f"data: {json.dumps({'status': 'Working', 'message': f'{self.name} processing stream'})}\n\n"
        await asyncio.sleep(1)
        output, message = self.execute_task(payload)
        yield f"data: {json.dumps({'status': 'Completed', 'message': message, 'output': output})}\n\n"

    def _work_item_from_payload(self, payload):
        return payload.get("work_item") or payload.get("task_id", "work-item-001")

    def _capture_work_list(self, payload):
        workflow_id = payload.get("workflow_id")
        work_list = payload.get("work_list")
        if workflow_id and isinstance(work_list, list):
            with self._state_lock:
                self._workflow_work_lists[workflow_id] = deepcopy(work_list)

    def get_work_list(self, workflow_id):
        with self._state_lock:
            return deepcopy(self._workflow_work_lists.get(workflow_id, []))

    def cleanup_workflow(self, workflow_id: str) -> dict:
        """Release workflow-scoped transient state after Commander finishes."""
        key = str(workflow_id or "").strip()
        if not key:
            return {"workflow_id": key, "removed": 0}
        with self._state_lock:
            removed = int(self._workflow_work_lists.pop(key, None) is not None)
            removed += self._task_response_cache.remove_if(
                lambda work_item, value: (
                    str(work_item).startswith(f"{key}:")
                    or (
                        isinstance(value, dict)
                        and str(value.get("workflow_id") or "") == key
                    )
                )
            )
            removed += self._stream_response_cache.remove_if(
                lambda work_item, _value: str(work_item).startswith(f"{key}:")
            )
        return {"workflow_id": key, "removed": removed}

    def cache_metrics(self) -> dict:
        return {
            "task_responses": self._task_response_cache.stats(),
            "stream_responses": self._stream_response_cache.stats(),
            "workflow_work_lists": self._workflow_work_lists.stats(),
            "idempotency": self.idempotency_store.stats(),
        }

    def metrics_snapshot(self):
        with self._state_lock:
            snapshot = deepcopy(self._metrics)
        resource_snapshot = self.resource_snapshot()
        snapshot.update(
            {
                "agent": self.name,
                "role": self.role,
                "port": self.port,
                "ready": self.ready,
                "uptime_seconds": round(time.time() - self.started_at, 3),
                "resources": resource_snapshot,
                "cache": self.cache_metrics(),
                "process_rss_bytes": process_rss_bytes(),
            }
        )
        return snapshot

    def resource_snapshot(self):
        return self.resource_monitor.snapshot()

    def heartbeat_metadata(self):
        metadata = dict(self.resource_monitor.heartbeat_metadata())
        metadata.update(self.model_registry.metadata())
        with self._state_lock:
            active_tasks = self._metrics["active_tasks"]
            completed = self._metrics["tasks_completed"]
            failed = self._metrics["tasks_failed"]
            total = completed + failed
            success_rate = completed / total if total else 1.0
            average_latency = self._metrics["total_duration_ms"] / total if total else 0.0
        metadata["agent_run_state"] = "ready" if self.ready else "not_ready"
        metadata["status"] = "busy" if active_tasks > 0 else "idle"
        metadata["task_execution_status"] = self._task_execution_status(active_tasks)
        metadata["active_tasks"] = str(active_tasks)
        metadata["max_concurrent_tasks"] = str(self.max_concurrent_tasks)
        metadata["available_task_slots"] = str(max(0, self.max_concurrent_tasks - active_tasks))
        metadata["quality_tasks_completed"] = str(completed)
        metadata["quality_tasks_failed"] = str(failed)
        metadata["quality_success_rate"] = round(success_rate, 6)
        metadata["quality_avg_latency_ms"] = round(average_latency, 3)
        return metadata

    def _coordination_resource_state(self) -> dict:
        metadata = self.heartbeat_metadata()
        cpu = float(metadata.get("resource_cpu_percent") or 0.0)
        memory = float(metadata.get("resource_memory_percent") or 0.0)
        active = int(float(metadata.get("active_tasks") or 0))
        maximum = max(1, int(float(metadata.get("max_concurrent_tasks") or 1)))
        skills = [
            str(skill.get("id"))
            for skill in self.skills
            if isinstance(skill, dict) and skill.get("id")
        ]
        role_types = {
            "artillery": ["artillery", "strike", "fire"],
            "assault": ["assault", "strike"],
            "recon": ["recon", "sensor", "isr"],
        }
        return {
            "role": self.role,
            "resource_types": role_types.get(self.role, [self.role]),
            "capabilities": skills,
            "skills": skills,
            "available": bool(self.ready),
            "ready": bool(self.ready),
            "status": metadata.get("agent_run_state", "ready"),
            "active_tasks": active,
            "max_concurrent_tasks": maximum,
            "available_task_slots": max(0, maximum - active),
            "load": active / maximum,
            "readiness": max(0.0, min(1.0, 1.0 - ((cpu + memory) / 200.0))),
            "resource_cpu_percent": cpu,
            "resource_memory_percent": memory,
        }

    def handle_coordination_message(self, payload: dict) -> dict:
        """Process CBBA control traffic outside task/workflow execution state."""
        message_type = str(payload.get("message_type") or "").lower()
        if message_type != "synchronize":
            return self.coordination_store.handle(payload)

        coordination_id = str(payload.get("coordination_id") or "")
        active_agent_ids = payload.get("active_agent_ids") or []
        round_index = int(payload.get("round") or 0)
        peer_results = []
        for peer in sorted(
            payload.get("peers") or [],
            key=lambda item: str(item.get("agent_id") or f"{item.get('ip')}:{item.get('port')}"),
        ):
            try:
                if self.coordination_client_factory is not None:
                    client = self.coordination_client_factory(peer)
                else:
                    from a2a_protocol.client import A2AClient

                    client = A2AClient(peer.get("ip"), peer.get("port"))
                state = client.exchange_coordination(
                    {
                        "schema_version": payload.get("schema_version"),
                        "message_type": "state_request",
                        "coordination_id": coordination_id,
                        "sender_agent_id": f"{self.name}@{self.port}",
                        "round": round_index,
                    }
                )
                self.coordination_store.merge(
                    {
                        "message_type": "merge",
                        "coordination_id": coordination_id,
                        "round": round_index,
                        "active_agent_ids": active_agent_ids,
                        "winner_table": state.get("winner_table") or {},
                    }
                )
                peer_results.append(
                    {"agent_id": peer.get("agent_id"), "received": True}
                )
            except Exception as exc:
                peer_results.append(
                    {
                        "agent_id": peer.get("agent_id"),
                        "received": False,
                        "error": str(exc),
                    }
                )
        state = self.coordination_store.reconcile(
            {
                "message_type": "reconcile",
                "coordination_id": coordination_id,
                "round": round_index,
                "active_agent_ids": active_agent_ids,
            }
        )
        state["peer_exchange"] = peer_results
        return state

    def _task_execution_status(self, active_tasks: int) -> str:
        if active_tasks <= 0:
            return "idle"
        if active_tasks >= self.max_concurrent_tasks:
            return "saturated"
        return "busy"

    def notify_recovery(self, notice: dict) -> dict:
        """Handle a scheduler recovery notification after topology/plan changes.

        The scheduler calls this after rebuilding the topology or re-planning
        tasks so the Agent knows to continue executing.
        """
        notice = notice or {}
        record = {
            "received_at": utc_now_iso(),
            "workflow_id": notice.get("workflow_id"),
            "action": notice.get("action", "resume"),
            "reason": notice.get("reason"),
            "detail": deepcopy(notice.get("detail")) if notice.get("detail") else None,
        }
        with self._state_lock:
            self._recovery_notices.append(record)
            if len(self._recovery_notices) > 100:
                self._recovery_notices = self._recovery_notices[-100:]
            if notice.get("reset_cache"):
                workflow_id = notice.get("workflow_id")
                if workflow_id:
                    self._task_response_cache.remove_if(
                        lambda _key, value: (
                            isinstance(value, dict)
                            and value.get("workflow_id") == workflow_id
                        )
                    )
                    self._stream_response_cache.clear()
                else:
                    self._task_response_cache.clear()
                    self._stream_response_cache.clear()
        # Recovery notifications always return the Agent to a ready state so it
        # can resume executing the re-planned workflow.
        self.ready = True
        log_event(
            "agent_recovery_notified",
            agent=self.name,
            role=self.role,
            workflow_id=record["workflow_id"],
            action=record["action"],
        )
        return {
            "acknowledged": True,
            "agent": self.name,
            "role": self.role,
            "ready": self.ready,
            "recovery": record,
        }

    def recovery_notices(self) -> list:
        with self._state_lock:
            return deepcopy(self._recovery_notices)

    def can_accept_task(self):
        with self._state_lock:
            return self._can_accept_task_locked()

    def _can_accept_task_locked(self):
        if not self.ready:
            return False, "agent is not ready", "AGENT_NOT_READY"
        if self._metrics["active_tasks"] >= self.max_concurrent_tasks:
            return False, "agent task capacity is full", "AGENT_RESOURCE_EXHAUSTED"
        return True, None, None

    def _reserve_task_capacity(self, work_item: str):
        with self._state_lock:
            accepted, error, error_code = self._can_accept_task_locked()
            if not accepted:
                return False, error, error_code
            self._metrics["tasks_received"] += 1
            self._metrics["active_tasks"] += 1
            self._metrics["last_work_item"] = work_item
            return True, None, None

    def _release_task_capacity(self):
        with self._state_lock:
            self._metrics["active_tasks"] = max(0, self._metrics["active_tasks"] - 1)

    def _async_skill_enabled(self, skill_id: str | None) -> bool:
        return bool(skill_id and skill_id in self.async_skill_ids)

    def _async_receipt(self, record: dict, *, ack_latency_ms: float | None = None) -> dict:
        response = record.get("response")
        if response and record.get("status") in {"completed", "failed", "expired"}:
            result = deepcopy(response)
            result.setdefault("task_id", record["task_id"])
            return result
        queue_wait_ms = 0.0
        if record.get("created_at"):
            try:
                created_at = datetime.fromisoformat(record["created_at"])
                queue_wait_ms = max(
                    0.0,
                    (datetime.now(timezone.utc) - created_at).total_seconds() * 1000,
                )
            except (TypeError, ValueError):
                queue_wait_ms = 0.0
        metrics = {"queue_wait_ms": round(queue_wait_ms, 3)}
        if ack_latency_ms is not None:
            metrics["ack_latency_ms"] = round(ack_latency_ms, 3)
        return build_task_response(
            workflow_id=record["payload"].get("workflow_id"),
            work_item=record["work_item"],
            agent=self.name,
            role=self.role,
            command=record["payload"].get("command"),
            status=record.get("status") or "submitted",
            metrics=metrics,
            message="请求已接收，正在处理中",
            extra={
                "task_id": record["task_id"],
                "accepted": True,
                "polling_url": f"/tasks/{record['task_id']}",
            },
        )

    async def _ensure_async_worker(self):
        if self._async_queue is None:
            self._async_queue = asyncio.Queue(maxsize=self.async_queue_max)
        if self._async_worker_task is None or self._async_worker_task.done():
            self._async_worker_task = asyncio.create_task(self._async_worker_loop())
        if not self._async_recovered:
            self._async_recovered = True
            for record in self.async_task_store.pending(self.async_queue_max):
                try:
                    self._async_queue.put_nowait(record["task_id"])
                except asyncio.QueueFull:
                    break

    async def _async_worker_loop(self):
        while True:
            task_id = await self._async_queue.get()
            record = None
            try:
                record = self.async_task_store.mark_working(task_id)
                if record is None or record.get("status") in {"completed", "failed", "expired"}:
                    continue
                payload = record["payload"]
                skill_id = (
                    payload.get("required_skill")
                    or next(iter(payload.get("required_skills") or []), None)
                    or payload.get("command")
                )
                response = await self._send_message_idempotently(
                    payload,
                    skill_id,
                    record["work_item"],
                )
                response = deepcopy(response)
                response["task_id"] = task_id
                status = "completed" if is_success_response(response) else "failed"
                self.async_task_store.finish(task_id, status, response)
            except Exception as exc:
                payload = (record or {}).get("payload") or {}
                response = build_task_error_response(
                    workflow_id=payload.get("workflow_id"),
                    work_item=(record or {}).get("work_item") or self._work_item_from_payload(payload),
                    agent=self.name,
                    role=self.role,
                    command=payload.get("command"),
                    error=str(exc),
                    error_code=getattr(exc, "code", "ASYNC_TASK_ERROR"),
                )
                response["task_id"] = task_id
                self.async_task_store.finish(task_id, "failed", response)
                log_event(
                    "agent_async_task_failed",
                    agent=self.name,
                    role=self.role,
                    task_id=task_id,
                    work_item=(record or {}).get("work_item"),
                    **exception_diagnostics(exc),
                )
            finally:
                self._async_queue.task_done()

    async def _submit_async_task(self, payload: dict, skill_id: str, work_item: str):
        await self._ensure_async_worker()
        existing = self.async_task_store.get_by_work_item(work_item)
        if existing is not None:
            status_code = 200 if existing.get("status") in {"completed", "failed", "expired"} else 202
            return JSONResponse(
                status_code=status_code,
                content=self._async_receipt(existing),
            )
        if self._async_queue.full():
            response = build_task_error_response(
                workflow_id=payload.get("workflow_id"),
                work_item=work_item,
                agent=self.name,
                role=self.role,
                command=payload.get("command"),
                error="async task queue is full",
                error_code="ASYNC_QUEUE_FULL",
            )
            return JSONResponse(status_code=503, content=response)
        started = time.perf_counter()
        record, _created = self.async_task_store.create_or_get(work_item, payload)
        try:
            self._async_queue.put_nowait(record["task_id"])
        except asyncio.QueueFull:
            response = build_task_error_response(
                workflow_id=payload.get("workflow_id"),
                work_item=work_item,
                agent=self.name,
                role=self.role,
                command=payload.get("command"),
                error="async task queue is full",
                error_code="ASYNC_QUEUE_FULL",
            )
            self.async_task_store.finish(record["task_id"], "failed", response)
            return JSONResponse(status_code=503, content=response)
        receipt = self._async_receipt(
            record,
            ack_latency_ms=(time.perf_counter() - started) * 1000,
        )
        return JSONResponse(status_code=202, content=receipt)

    def last_error_diagnostics(self):
        with self._state_lock:
            return deepcopy(self._last_error_details)

    async def _send_message_idempotently(self, payload: dict, skill_id: str, work_item: str):
        """Share in-flight work for duplicate work items within this process."""
        loop = asyncio.get_running_loop()
        with self._state_lock:
            future = self._inflight_tasks.get(work_item)
            is_owner = future is None
            if is_owner:
                future = loop.create_future()
                self._inflight_tasks[work_item] = future

        if not is_owner:
            response = deepcopy(await asyncio.shield(future))
            with self._state_lock:
                self._metrics["cache_hits"] += 1
            if is_success_response(response):
                response["cached"] = True
            return response

        try:
            response = await self._process_send_message(payload, skill_id, work_item)
            if not future.done():
                future.set_result(deepcopy(response))
            return response
        except BaseException:
            if not future.done():
                future.cancel()
            raise
        finally:
            with self._state_lock:
                if self._inflight_tasks.get(work_item) is future:
                    self._inflight_tasks.pop(work_item, None)

    async def _process_send_message(self, payload: dict, skill_id: str, work_item: str):
        started = time.perf_counter()
        with self._state_lock:
            cached_response = self._task_response_cache.get(work_item)
        if cached_response is None:
            cached_response = self.idempotency_store.get(work_item)
        if cached_response is not None and not is_success_response(cached_response):
            with self._state_lock:
                self._task_response_cache.pop(work_item, None)
            self.idempotency_store.delete(work_item)
            cached_response = None
        if cached_response is not None:
            try:
                validate_task_response(
                    payload,
                    cached_response,
                    self.skill_definition(skill_id),
                )
            except ContractValidationError:
                with self._state_lock:
                    self._task_response_cache.pop(work_item, None)
                self.idempotency_store.delete(work_item)
                cached_response = None
        if cached_response is not None:
            with self._state_lock:
                self._metrics["cache_hits"] += 1
            cached = deepcopy(cached_response)
            cached["cached"] = True
            return cached

        accepted, error, error_code = self._reserve_task_capacity(work_item)
        if not accepted:
            return build_task_error_response(
                workflow_id=payload.get("workflow_id"),
                work_item=work_item,
                agent=self.name,
                role=self.role,
                command=payload.get("command"),
                error=error,
                error_code=error_code,
            )
        try:
            algorithm_started = time.perf_counter()
            output, message = await run_in_threadpool(self.execute_task, payload)
            algorithm_duration_ms = round(
                (time.perf_counter() - algorithm_started) * 1000, 3
            )
            response = build_task_response(
                workflow_id=payload.get("workflow_id"),
                work_item=work_item,
                agent=self.name,
                role=self.role,
                command=payload.get("command"),
                status="completed",
                output=output,
                metrics={
                    "latency_ms": algorithm_duration_ms,
                    "duration_ms": algorithm_duration_ms,
                    "algorithm_execution_ms": algorithm_duration_ms,
                },
                message=message,
                work_list_size=len(self.get_work_list(payload.get("workflow_id"))),
                extra={
                    key: output[key]
                    for key in (
                        "agent_response",
                        "selected_algorithms",
                        "warnings",
                        "rag_evidence",
                    )
                    if isinstance(output, dict) and key in output
                },
            )
            validate_task_response(payload, response, self.skill_definition(skill_id))
            service_duration_ms = round((time.perf_counter() - started) * 1000, 3)
            response["metrics"].update(
                {
                    "latency_ms": service_duration_ms,
                    "duration_ms": service_duration_ms,
                }
            )
            persistence_started = time.perf_counter()
            self.idempotency_store.put(work_item, response)
            persistence_duration_ms = round(
                (time.perf_counter() - persistence_started) * 1000, 3
            )
            total_duration_ms = round((time.perf_counter() - started) * 1000, 3)
            response["metrics"].update(
                {
                    "latency_ms": total_duration_ms,
                    "duration_ms": total_duration_ms,
                    "idempotency_write_ms": persistence_duration_ms,
                }
            )
            with self._state_lock:
                self._metrics["tasks_completed"] += 1
                self._metrics["total_duration_ms"] += total_duration_ms
                self._task_response_cache[work_item] = response
            return response
        except Exception as exc:
            diagnostics = exception_diagnostics(exc)
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            task_response = getattr(exc, "task_response", None)
            if isinstance(task_response, dict):
                response = deepcopy(task_response)
                response.setdefault("metrics", {})
                response["metrics"].update(
                    {
                        "latency_ms": duration_ms,
                        "duration_ms": duration_ms,
                    }
                )
                response.setdefault(
                    "error_code",
                    getattr(exc, "code", "AGENT_BUSINESS_ERROR"),
                )
            else:
                response = build_task_error_response(
                    workflow_id=payload.get("workflow_id"),
                    work_item=work_item,
                    agent=self.name,
                    role=self.role,
                    command=payload.get("command"),
                    error=str(exc),
                    error_code=getattr(exc, "code", "AGENT_BUSINESS_ERROR"),
                    metrics={
                        "latency_ms": duration_ms,
                        "duration_ms": duration_ms,
                    },
                )
            with self._state_lock:
                self._metrics["tasks_failed"] += 1
                self._metrics["total_duration_ms"] += duration_ms
                self._metrics["last_error"] = str(exc)
                self._last_error_details = diagnostics
            log_event(
                "agent_task_failed",
                agent=self.name,
                role=self.role,
                workflow_id=payload.get("workflow_id"),
                work_item=work_item,
                **diagnostics,
            )
            return response
        finally:
            self._release_task_capacity()

    async def _replay_stream(self, cached_events):
        for event in cached_events:
            yield event

    async def _cached_stream(self, payload):
        self._capture_work_list(payload)
        work_item = self._work_item_from_payload(payload)
        with self._state_lock:
            cached_events = self._stream_response_cache.get(work_item)
        if cached_events is not None:
            async for event in self._replay_stream(cached_events):
                yield event
            return

        buffered_events = []
        async for event in self.execute_stream(payload):
            buffered_events.append(event)
            yield event
        with self._state_lock:
            self._stream_response_cache[work_item] = buffered_events

    def setup_routes(self):
        @self.app.get("/health/heartbeat")
        async def heartbeat_health():
            observation = self.heartbeat_status_provider() if self.heartbeat_status_provider else None
            return {"role": self.role, "heartbeat": observation}

        @self.app.get("/health")
        def health():
            resources = self.resource_snapshot()
            return {
                "status": "ok",
                "agent": self.name,
                "role": self.role,
                "uptime_seconds": round(time.time() - self.started_at, 3),
                "resource_monitor_available": resources.get("monitor_available"),
                "process_rss_bytes": process_rss_bytes(),
                "cache": self.cache_metrics(),
            }

        @self.app.get("/ready")
        async def ready():
            with self._state_lock:
                active_tasks = self._metrics["active_tasks"]
            resources = self.resource_snapshot()
            return {
                "ready": self.ready,
                "agent": self.name,
                "role": self.role,
                "active_tasks": active_tasks,
                "max_concurrent_tasks": self.max_concurrent_tasks,
                "available_task_slots": max(0, self.max_concurrent_tasks - active_tasks),
                "task_execution_status": self._task_execution_status(active_tasks),
                "manual_ready": self.ready,
                "resource_monitor_available": resources.get("monitor_available"),
            }

        @self.app.post("/lifecycle/ready")
        async def set_ready(payload: dict):
            self.ready = bool(payload.get("ready", True))
            return {
                "ready": self.ready,
                "agent": self.name,
                "role": self.role,
            }

        @self.app.get("/metrics")
        async def metrics():
            return self.metrics_snapshot()

        @self.app.get("/resources")
        async def resources():
            return {
                "agent": self.name,
                "role": self.role,
                "port": self.port,
                **self.resource_snapshot(),
            }

        @self.app.get("/models")
        async def models():
            return {
                "agent": self.name,
                "role": self.role,
                **self.model_registry.snapshot(),
            }

        @self.app.post("/recovery/notify")
        async def recovery_notify(payload: dict):
            return self.notify_recovery(payload)

        @self.app.post("/coordination/cbba")
        async def coordinate_cbba(payload: dict, token: str = Depends(verify_token)):
            try:
                return self.handle_coordination_message(payload)
            except (KeyError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        @self.app.get("/recovery/status")
        async def recovery_status():
            notices = self.recovery_notices()
            return {
                "agent": self.name,
                "role": self.role,
                "ready": self.ready,
                "recovery_notices": notices,
                "last_recovery": notices[-1] if notices else None,
            }

        @self.app.get("/.well-known/agent-card")
        async def agent_card():
            return self.get_agent_card()

        @self.app.get("/workflows/{workflow_id}/work-list")
        async def workflow_work_list(workflow_id: str):
            return {
                "workflow_id": workflow_id,
                "agent": self.name,
                "role": self.role,
                "work_list": self.get_work_list(workflow_id),
            }

        @self.app.delete("/workflows/{workflow_id}/cache")
        async def cleanup_workflow_cache(workflow_id: str):
            return self.cleanup_workflow(workflow_id)

        @self.app.get("/tasks/{task_id}")
        async def get_async_task(task_id: str, token: str = Depends(verify_token)):
            record = self.async_task_store.get(task_id)
            if record is None:
                raise HTTPException(status_code=404, detail="task not found")
            return self._async_receipt(record)

        @self.app.post("/sendMessage")
        async def send_message(
            payload: dict,
            response: Response = None,
            token: str = Depends(verify_token),
        ):
            skill_id = (
                payload.get("required_skill")
                or next(iter(payload.get("required_skills") or []), None)
                or payload.get("command")
            )
            try:
                payload = validate_task_payload(payload, self.skill_definition(skill_id))
            except ContractValidationError as exc:
                return build_task_error_response(
                    workflow_id=payload.get("workflow_id"),
                    work_item=self._work_item_from_payload(payload),
                    agent=self.name,
                    role=self.role,
                    command=payload.get("command"),
                    error=str(exc),
                    error_code=exc.code,
                )
            self._capture_work_list(payload)
            work_item = self._work_item_from_payload(payload)
            if self._async_skill_enabled(skill_id):
                # Direct endpoint calls are used by the existing in-process
                # business tests and local adapters. Keep their historical
                # synchronous return contract; real HTTP requests receive a
                # durable async receipt (the framework injects Response).
                if response is None:
                    return await self._send_message_idempotently(payload, skill_id, work_item)
                return await self._submit_async_task(payload, skill_id, work_item)
            return await self._send_message_idempotently(payload, skill_id, work_item)
        
        @self.app.post("/sendMessageStream")
        async def send_message_stream(payload: dict, token: str = Depends(verify_token)):
            skill_id = (
                payload.get("required_skill")
                or next(iter(payload.get("required_skills") or []), None)
                or payload.get("command")
            )
            try:
                payload = validate_task_payload(payload, self.skill_definition(skill_id))
            except ContractValidationError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            work_item = self._work_item_from_payload(payload)
            accepted, error, error_code = self._reserve_task_capacity(work_item)
            if not accepted:
                raise HTTPException(status_code=503, detail={"error": error, "error_code": error_code})
            with self._state_lock:
                self._metrics["stream_requests"] += 1

            async def capacity_guarded_stream():
                try:
                    async for event in self._cached_stream(payload):
                        yield event
                finally:
                    self._release_task_capacity()

            return StreamingResponse(capacity_guarded_stream(), media_type="text/event-stream")

    def start(self):
        uvicorn.run(self.app, host="0.0.0.0", port=self.port)
