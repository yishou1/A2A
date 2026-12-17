import requests
import sseclient
from typing import Dict, Any

import time

from a2a_protocol.messages import is_in_progress_response, is_success_response


class A2AClientError(RuntimeError):
    def __init__(self, message: str, response_payload=None):
        super().__init__(message)
        self.response_payload = response_payload or {}


class A2AClient:
    def __init__(self, target_ip, target_port, timeout=5, stream_timeout=30):
        self.base_url = f"http://{target_ip}:{target_port}"
        self.agent_card = None
        self.jwt_token = None
        self.timeout = timeout
        self.stream_timeout = stream_timeout
        self.http = requests.Session()
        self.http.trust_env = False
    
    def discover(self):
        """1. Agent Discovery: GET /.well-known/agent-card"""
        url = f"{self.base_url}/.well-known/agent-card"
        res = self.http.get(url, timeout=self.timeout)
        res.raise_for_status()
        self.agent_card = res.json()
        return self.agent_card

    def authenticate(self, client_id="commander", client_secret="secret"):
        """2. Authentication: Parse Agent Card and request JWT"""
        if not self.agent_card:
            self.discover()
            
        schemes = self.agent_card.get("securitySchemes", {})
        oidc = schemes.get("openIdConnect")
        if oidc:
            token_url = oidc.get("tokenUrl")
            auth_res = self.http.post(token_url, json={"client_id": client_id}, timeout=self.timeout)
            auth_res.raise_for_status()
            self.jwt_token = "mock-jwt-token-abcd"
            return self.jwt_token
        raise Exception("openIdConnect not found in agent card")

    def send_message(self, task_payload: Dict[str, Any]):
        """3. sendMessage API"""
        if not self.jwt_token:
            self.authenticate()
            
        url = f'{self.base_url}{self.agent_card.get("sendMessageEndpoint", "/sendMessage")}'
        headers = {"Authorization": f"Bearer {self.jwt_token}"}
        res = self.http.post(url, json=task_payload, headers=headers, timeout=self.timeout)
        res.raise_for_status()
        payload = res.json()
        if not is_success_response(payload) and not is_in_progress_response(payload):
            raise A2AClientError(
                payload.get("error") or payload.get("message") or "Agent returned failed response",
                response_payload=payload,
            )
        return payload

    def get_task(self, task_id: str):
        """Fetch the durable status of an asynchronous A2A task."""
        if not self.jwt_token:
            self.authenticate()
        endpoint = (self.agent_card or {}).get("taskStatusEndpoint", "/tasks/{task_id}")
        url = f"{self.base_url}{endpoint.replace('{task_id}', str(task_id))}"
        headers = {"Authorization": f"Bearer {self.jwt_token}"}
        res = self.http.get(url, headers=headers, timeout=self.timeout)
        res.raise_for_status()
        return res.json()

    def wait_for_task(self, task_id: str, timeout_seconds: float = 60.0, poll_interval: float = 0.2):
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        while True:
            payload = self.get_task(task_id)
            status = str(payload.get("status") or "").lower()
            if status not in {"submitted", "working"}:
                return payload
            if time.monotonic() >= deadline:
                raise A2AClientError("Timed out waiting for asynchronous task", payload)
            time.sleep(max(0.05, float(poll_interval)))

    def send_message_stream(self, task_payload: Dict[str, Any]):
        """4. sendMessageStream API using SSE"""
        if not self.jwt_token:
            self.authenticate()
            
        url = f'{self.base_url}{self.agent_card.get("sendMessageStreamEndpoint", "/sendMessageStream")}'
        headers = {
            "Authorization": f"Bearer {self.jwt_token}",
            "Accept": "text/event-stream"
        }
        res = self.http.post(url, json=task_payload, headers=headers, stream=True, timeout=self.stream_timeout)
        res.raise_for_status()
        client = sseclient.SSEClient(res)
        for event in client.events():
            if event.data:
                yield event.data

    def get_resources(self):
        """State reporting: GET /resources for CPU/GPU/memory/energy/network."""
        endpoint = (self.agent_card or {}).get("resourcesEndpoint", "/resources")
        res = self.http.get(f"{self.base_url}{endpoint}", timeout=self.timeout)
        res.raise_for_status()
        return res.json()

    def get_models(self):
        """Dynamic discovery: GET /models for the deployed algorithm models."""
        endpoint = (self.agent_card or {}).get("modelsEndpoint", "/models")
        res = self.http.get(f"{self.base_url}{endpoint}", timeout=self.timeout)
        res.raise_for_status()
        return res.json()

    def notify_recovery(self, notice: Dict[str, Any]):
        """Recovery notification: POST /recovery/notify after re-planning."""
        endpoint = (self.agent_card or {}).get("recoveryEndpoint", "/recovery/notify")
        res = self.http.post(f"{self.base_url}{endpoint}", json=notice, timeout=self.timeout)
        res.raise_for_status()
        return res.json()

    def cleanup_workflow(self, workflow_id: str):
        """Release transient Agent state for a terminal workflow."""
        endpoint = (self.agent_card or {}).get(
            "workflowCleanupEndpoint", "/workflows/{workflow_id}/cache"
        ).replace("{workflow_id}", str(workflow_id))
        res = self.http.delete(f"{self.base_url}{endpoint}", timeout=self.timeout)
        res.raise_for_status()
        return res.json()

    def exchange_coordination(self, message: Dict[str, Any]):
        """Exchange an Agent-local CBBA message over the existing A2A channel."""
        if not self.jwt_token:
            self.authenticate()
        endpoint = (self.agent_card or {}).get(
            "coordinationEndpoint", "/coordination/cbba"
        )
        headers = {"Authorization": f"Bearer {self.jwt_token}"}
        res = self.http.post(
            f"{self.base_url}{endpoint}",
            json=message,
            headers=headers,
            timeout=self.timeout,
        )
        res.raise_for_status()
        return res.json()
