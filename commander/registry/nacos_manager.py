import atexit
import json
import math
import os
import socket
import threading
import time
from datetime import datetime, timezone

import nacos
import requests

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# Registry timestamps are always UTC so instances on different hosts compare
# heartbeat freshness without applying local timezone offsets.
def utc_now_iso():
    return datetime.now(timezone.utc).isoformat()


# The local file is optional; values already supplied by the service manager
# remain authoritative through setdefault semantics.
def load_env_file(path=os.path.join(PROJECT_ROOT, ".env")):
    if not os.path.exists(path):
        return

    with open(path, "r", encoding="utf-8") as env_file:
        for raw_line in env_file:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue

            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


class NacosRegistry:
    # Keep this scheduling contract small because Nacos limits instance
    # metadata, while the UI still needs status, capacity, and heartbeat data.
    DEFAULT_CLUSTER_NAME = "DEFAULT"
    MAX_METADATA_JSON_LENGTH = 1000
    SCHEDULING_METADATA_KEYS = (
        "role",
        "status",
        "skill_ids",
        "agent_run_state",
        "task_execution_status",
        "active_tasks",
        "max_concurrent_tasks",
        "available_task_slots",
        "heartbeat_ts",
        "heartbeat_at",
        "circuit_state",
        "circuit_failure_count",
        "circuit_open_until_ts",
        "circuit_opened_at_ts",
    )
    # Resource and quality telemetry are part of the frozen scheduling
    # evidence. Keep them ahead of optional endpoint/model descriptions when
    # the Nacos metadata payload needs compacting.
    PRIORITY_TELEMETRY_KEYS = (
        "resource_monitor_available",
        "resource_cpu_percent",
        "resource_memory_percent",
        "resource_gpu_available",
        "resource_gpu_percent",
        "resource_sampled_at",
        "quality_success_rate",
        "quality_avg_latency_ms",
        "quality_tasks_completed",
        "quality_tasks_failed",
    )

    @staticmethod
    def _nacos_metadata(metadata):
        """Convert runtime metrics to Nacos' Map[str, str] wire contract."""
        # Nacos accepts strings only, so normalize primitive values and encode
        # structured values before either transport path is called.
        normalized = {}
        for key, value in dict(metadata or {}).items():
            if value is None:
                continue
            if isinstance(value, bool):
                normalized[str(key)] = "true" if value else "false"
            elif isinstance(value, str):
                normalized[str(key)] = value
            elif isinstance(value, (int, float)):
                if isinstance(value, float) and not math.isfinite(value):
                    continue
                normalized[str(key)] = str(value)
            else:
                normalized[str(key)] = json.dumps(
                    value,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
        return NacosRegistry._compact_metadata(normalized)

    @classmethod
    def _compact_metadata(cls, metadata):
        """Fit metadata under Nacos' strict 1024-character instance limit."""
        # Preserve scheduling fields first; optional display fields are added
        # only when the complete serialized payload still fits the limit.
        def serialized_length(value):
            # nacos-sdk-python serializes metadata with ensure_ascii=True.
            return len(json.dumps(value, ensure_ascii=True))

        if serialized_length(metadata) <= cls.MAX_METADATA_JSON_LENGTH:
            return metadata

        compact = {}
        for key in cls.SCHEDULING_METADATA_KEYS:
            if key in metadata:
                compact[key] = metadata[key]
        for key, value in metadata.items():
            if key.startswith(("lease_", "unavailable_")):
                compact[key] = value

        # Preserve the fields used by SchedulingPolicy and the quality
        # scorer before optional model cards, endpoints, and descriptions.
        for key in cls.PRIORITY_TELEMETRY_KEYS:
            if key not in metadata:
                continue
            candidate = {**compact, key: metadata[key]}
            if serialized_length(candidate) <= cls.MAX_METADATA_JSON_LENGTH:
                compact[key] = metadata[key]

        # skill_ids is the dispatch contract. The verbose localized `skills`
        # description is optional and is the largest field on TIA agents.
        for key, value in metadata.items():
            if key in compact or key == "skills":
                continue
            candidate = {**compact, key: value}
            if serialized_length(candidate) <= cls.MAX_METADATA_JSON_LENGTH:
                compact[key] = value

        if serialized_length(compact) > cls.MAX_METADATA_JSON_LENGTH:
            raise ValueError("Required Nacos scheduling metadata exceeds the safe limit")
        return compact

    def __init__(self, server_addresses=None, namespace=None):
        # One registry owns its supervisors so shutdown can stop every thread
        # without requiring global state shared by independent Agent processes.
        load_env_file()
        if server_addresses is None:
            server_addresses = os.environ.get("NACOS_ADDR", "127.0.0.1:8848")
        if namespace is None:
            namespace = os.environ.get("NACOS_NAMESPACE", "public")

        self.server_addresses = server_addresses
        self.namespace = namespace
        log_dir = os.environ.get(
            "NACOS_LOG_DIR",
            os.path.join(PROJECT_ROOT, ".a2a_state", "nacos_logs"),
        )
        self.client = nacos.NacosClient(
            server_addresses,
            namespace=namespace,
            logDir=log_dir,
        )
        self.http = requests.Session()
        self.http.trust_env = False
        self.default_heartbeat_interval = float(os.environ.get("A2A_HEARTBEAT_INTERVAL", "5"))
        self.heartbeat_grace_seconds = float(
            os.environ.get(
                "A2A_HEARTBEAT_GRACE_SECONDS",
                # LLM/RAG calls can legitimately occupy an agent for tens of
                # seconds. A missed metadata refresh is not immediate proof
                # that the service has failed.
                str(max(45.0, self.default_heartbeat_interval * 3.0 + 5.0)),
            )
        )
        # A missed metadata refresh is not immediate proof of failure: model
        # calls can legitimately occupy an Agent for longer than one beat.
        self._heartbeat_supervisors = {}
        self._heartbeat_lock = threading.Lock()
        atexit.register(self.close)

    def register_service(
        self,
        service_name,
        ip,
        port,
        metadata=None,
        heartbeat_interval=None,
        ephemeral=True,
        cluster_name=None,
        group_name="DEFAULT_GROUP",
        metadata_provider=None,
    ):
        # Registration writes an initial beat and then starts a supervisor for
        # ephemeral instances so discovery sees live metadata immediately.
        cluster_name = self._normalize_cluster_name(cluster_name)
        if metadata is None:
            metadata = {}
        metadata = dict(metadata)
        metadata.setdefault("heartbeat_ts", int(time.time()))
        metadata.setdefault("heartbeat_at", utc_now_iso())
        metadata = self._nacos_metadata(metadata)

        if heartbeat_interval is None:
            heartbeat_interval = self.default_heartbeat_interval

        try:
            # Prefer the SDK because it preserves the configured namespace;
            # the HTTP fallback below supports older or partially available
            # Nacos deployments used by the offline demonstration.
            self.client.add_naming_instance(
                service_name,
                ip,
                port,
                cluster_name=cluster_name,
                metadata=metadata,
                ephemeral=ephemeral,
                group_name=group_name,
                heartbeat_interval=None,
            )
            print(f"Registered {service_name} at {ip}:{port} via SDK")
        except Exception as sdk_error:
            # Keep registration observable while allowing the alternate
            # transport to make the same instance available for discovery.
            print(f"Nacos SDK register failed for {service_name}: {sdk_error}. Trying HTTP fallback.")
            self._register_service_http(
                service_name,
                ip,
                port,
                metadata,
                ephemeral=ephemeral,
                cluster_name=cluster_name,
                group_name=group_name,
            )

        if ephemeral and heartbeat_interval and heartbeat_interval > 0:
            # Administrative/non-ephemeral records are caller-owned and do not
            # need a background heartbeat thread.
            self._start_heartbeat(
                service_name=service_name,
                ip=ip,
                port=port,
                metadata=metadata,
                heartbeat_interval=float(heartbeat_interval),
                cluster_name=cluster_name,
                group_name=group_name,
                ephemeral=ephemeral,
                metadata_provider=metadata_provider,
            )

    def _register_service_sdk(self, service_name, ip, port, metadata, ephemeral=True, cluster_name=None, group_name="DEFAULT_GROUP"):
        # Keep an SDK-only helper for callers that want the native client and
        # do not need the fallback behavior of register_service.
        try:
            self.client.add_naming_instance(
                service_name,
                ip,
                port,
                cluster_name=cluster_name,
                metadata=metadata,
                ephemeral=ephemeral,
                group_name=group_name,
                heartbeat_interval=None,
            )
            print(f"Registered {service_name} at {ip}:{port}")
        except Exception as e:
            print(f"Failed to register service {service_name}: {e}")
            raise

    def discover_service(self, service_name, required_tags=None):
        # Discovery removes stale rows before lease selection, so an Agent that
        # stopped beating cannot win a new task during the grace window.
        try:
            instances = self._discover_service_http(service_name)
            return self._filter_instances(instances, required_tags)
        except Exception as http_error:
            # The SDK fallback preserves availability when the HTTP endpoint is
            # briefly unavailable but the Nacos client connection is healthy.
            print(f"Nacos HTTP discovery failed for {service_name}: {http_error}. Trying SDK fallback.")
            try:
                instances = self.client.list_naming_instance(service_name)
                return self._filter_instances(instances, required_tags)
            except Exception as sdk_error:
                print(f"Discovery error: {sdk_error}")
                return []

    def find_instance(self, service_name, target):
        """Return the latest registry snapshot for a specific instance."""
        # Failover evidence needs the raw instance, including healthy and
        # metadata fields, rather than the filtered candidate list.
        target_ip = str(target.get("ip"))
        target_port = str(target.get("port"))
        try:
            instances = self._discover_service_http(service_name)
        except Exception as http_error:
            print(f"Nacos HTTP instance lookup failed for {service_name}: {http_error}. Trying SDK fallback.")
            try:
                instances = self.client.list_naming_instance(service_name)
            except Exception as sdk_error:
                print(f"Instance lookup error: {sdk_error}")
                return None

        for instance in instances.get("hosts", []):
            if str(instance.get("ip")) == target_ip and str(instance.get("port")) == target_port:
                return instance
        return None

    def is_instance_fresh(self, instance):
        # Keep freshness public so Commander and the monitoring UI share the
        # exact same heartbeat interpretation.
        return self._is_instance_fresh(instance)

    def _base_url(self):
        # Use the first configured address; the runtime currently supplies one
        # address, while comma-separated values remain deterministic here.
        # Use the first configured Nacos address. The project passes a single address today.
        address = self.server_addresses.split(",")[0].strip()
        if not address.startswith(("http://", "https://")):
            address = f"http://{address}"
        return f"{address}/nacos/v1/ns"

    def _namespace_params(self):
        # Public is represented by an empty namespaceId in Nacos HTTP APIs;
        # non-public namespaces must be sent explicitly on each request.
        # Nacos' built-in public namespace uses an empty namespaceId in the HTTP API.
        if self.namespace and self.namespace != "public":
            return {"namespaceId": self.namespace}
        return {}

    @staticmethod
    def _normalize_cluster_name(value):
        # Empty values would create a different logical pool, so normalize
        # them before both registration and discovery.
        if value is None:
            return NacosRegistry.DEFAULT_CLUSTER_NAME
        normalized = str(value).strip()
        if not normalized or normalized.lower() in {"none", "null"}:
            return NacosRegistry.DEFAULT_CLUSTER_NAME
        return normalized

    def _heartbeat_key(self, service_name, ip, port):
        # Include the endpoint so same-role Agent instances keep independent
        # supervisors and monitoring observations.
        return f"{service_name}#{ip}#{port}"

    def heartbeat_observation(self, service_name, ip, port) -> dict | None:
        # This read-only snapshot feeds live monitoring without exposing the
        # supervisor's mutable state to UI callers.
        key = self._heartbeat_key(service_name, ip, port)
        with self._heartbeat_lock:
            supervisor = self._heartbeat_supervisors.get(key)
        return supervisor.observation() if supervisor is not None else None

    def _register_service_http(self, service_name, ip, port, metadata, ephemeral=True, cluster_name=None, group_name="DEFAULT_GROUP"):
        # Mirror the SDK fields in the fallback request so either transport
        # yields the same discoverable instance shape.
        cluster_name = self._normalize_cluster_name(cluster_name)
        params = {
            "serviceName": service_name,
            "ip": ip,
            "port": port,
            "metadata": json.dumps(metadata, separators=(",", ":")),
            "ephemeral": "true" if ephemeral else "false",
            **self._namespace_params(),
        }
        if cluster_name is not None:
            params["clusterName"] = cluster_name
        if group_name:
            params["groupName"] = group_name
        response = self.http.post(f"{self._base_url()}/instance", params=params, timeout=5)
        response.raise_for_status()
        print(f"Registered {service_name} at {ip}:{port} via HTTP fallback")

    def update_instance_metadata(
        self,
        service_name,
        instance,
        metadata_updates=None,
        remove_keys=None,
    ):
        # Lease state and heartbeat timestamps are updated together so a UI
        # observer never sees a fresh beat paired with stale capacity data.
        ip = instance.get("ip")
        port = instance.get("port")
        cluster_name = self._normalize_cluster_name(
            instance.get("clusterName") or instance.get("cluster_name")
        )
        group_name = instance.get("groupName") or instance.get("group_name") or "DEFAULT_GROUP"
        ephemeral = instance.get("ephemeral", True)
        metadata = dict(instance.get("metadata", {}) or {})
        metadata.update(metadata_updates or {})
        for key in remove_keys or []:
            metadata.pop(key, None)
        metadata["heartbeat_ts"] = int(time.time())
        metadata["heartbeat_at"] = utc_now_iso()
        metadata = self._nacos_metadata(metadata)

        try:
            # Different Nacos versions expose different metadata update paths;
            # try the SDK first and retain the HTTP fallback for compatibility.
            self.client.modify_naming_instance(
                service_name,
                ip,
                port,
                cluster_name=cluster_name,
                metadata=metadata,
                ephemeral=ephemeral,
                group_name=group_name,
            )
        except Exception as sdk_error:
            # Keep the failure visible while allowing the alternate transport
            # to preserve the caller's metadata update contract.
            print(
                f"Nacos SDK metadata update failed for {service_name} at "
                f"{ip}:{port}: {sdk_error}. Trying HTTP fallback."
            )
            self._update_instance_metadata_http(
                service_name,
                ip,
                port,
                metadata,
                ephemeral=ephemeral,
                cluster_name=cluster_name,
                group_name=group_name,
            )

        instance["metadata"] = metadata
        # Keep the local supervisor in sync or its next beat could overwrite
        # newly acquired lease metadata with an older in-memory copy.
        self._update_heartbeat_metadata(service_name, ip, port, metadata)
        return metadata

    def _update_instance_metadata_http(
        self,
        service_name,
        ip,
        port,
        metadata,
        ephemeral=True,
        cluster_name=None,
        group_name="DEFAULT_GROUP",
    ):
        # Nacos 2.x deployments may expose PUT and POST behavior differently;
        # the caller receives one consistent update operation either way.
        cluster_name = self._normalize_cluster_name(cluster_name)
        params = {
            "serviceName": service_name,
            "ip": ip,
            "port": port,
            "metadata": json.dumps(metadata, separators=(",", ":")),
            "ephemeral": "true" if ephemeral else "false",
            "groupName": group_name,
            **self._namespace_params(),
        }
        if cluster_name is not None:
            params["clusterName"] = cluster_name
        response = self.http.put(f"{self._base_url()}/instance", params=params, timeout=5)
        try:
            response.raise_for_status()
        except requests.RequestException as update_error:
            # A standalone server can lack a leader for the metadata Raft
            # group. Re-registering the same ephemeral endpoint is idempotent.
            # Some standalone Nacos 2.x deployments have no leader for the
            # naming_instance_metadata Raft group. Registering the same
            # instance is idempotent and updates its metadata without that path.
            register_response = self.http.post(
                f"{self._base_url()}/instance",
                params=params,
                timeout=5,
            )
            try:
                register_response.raise_for_status()
            except requests.RequestException:
                raise update_error

    def _update_heartbeat_metadata(self, service_name, ip, port, metadata):
        # Metadata updates originate in lease code, while beats originate in a
        # supervisor thread; this bridge keeps both views synchronized.
        heartbeat_key = self._heartbeat_key(service_name, ip, port)
        with self._heartbeat_lock:
            supervisor = self._heartbeat_supervisors.get(heartbeat_key)
        if supervisor:
            supervisor.update_metadata(metadata)

    def _send_heartbeat_http(self, service_name, ip, port, cluster_name=None, weight=1.0, metadata=None, ephemeral=True, group_name="DEFAULT_GROUP"):
        # Keep the beat payload explicit because Nacos interprets cluster and
        # metadata fields differently from the registration request.
        cluster_name = self._normalize_cluster_name(cluster_name)
        beat_data = {
            "serviceName": service_name,
            "ip": ip,
            "port": port,
            "weight": weight,
            "ephemeral": ephemeral,
        }
        if cluster_name is not None:
            beat_data["cluster"] = cluster_name
        if metadata is not None:
            beat_data["metadata"] = metadata

        params = {
            "serviceName": service_name,
            "beat": json.dumps(beat_data),
            "groupName": group_name,
            **self._namespace_params(),
        }
        response = self.http.put(f"{self._base_url()}/instance/beat", params=params, timeout=5)
        response.raise_for_status()
        return response.json()

    def send_heartbeat(self, service_name, ip, port, cluster_name=None, weight=1.0, metadata=None, ephemeral=True, group_name="DEFAULT_GROUP"):
        # Each beat carries both a numeric timestamp and a monotonic-ish
        # sequence value so operators can see whether observations advance.
        cluster_name = self._normalize_cluster_name(cluster_name)
        heartbeat_metadata = dict(metadata or {})
        heartbeat_metadata["heartbeat_ts"] = int(time.time())
        heartbeat_metadata["beat_seq"] = str(int(time.time() * 1000))
        heartbeat_metadata["heartbeat_at"] = utc_now_iso()
        heartbeat_metadata = self._nacos_metadata(heartbeat_metadata)

        # Prefer the plain HTTP beat API with an explicit timeout: the legacy
        # SDK send_heartbeat path has been observed to hang indefinitely under
        # load, silently killing the heartbeat thread and evicting the agent
        # from discovery mid-workflow.
        try:
            # The bounded HTTP call avoids a blocked SDK thread stopping all
            # future heartbeats during a temporary Nacos overload.
            return self._send_heartbeat_http(
                service_name,
                ip,
                port,
                cluster_name=cluster_name,
                weight=weight,
                metadata=heartbeat_metadata,
                ephemeral=ephemeral,
                group_name=group_name,
            )
        except Exception as http_error:
            # Retain SDK compatibility for deployments where HTTP beat is not
            # enabled, but re-raise the HTTP error if both transports fail.
            print(f"Nacos HTTP heartbeat failed for {service_name}: {http_error}. Trying SDK fallback.")
            try:
                return self.client.send_heartbeat(
                    service_name,
                    ip,
                    port,
                    cluster_name=cluster_name,
                    weight=weight,
                    metadata=heartbeat_metadata,
                    ephemeral=ephemeral,
                    group_name=group_name,
                )
            except Exception as sdk_error:
                print(f"Nacos SDK heartbeat also failed for {service_name}: {sdk_error}")
                raise http_error

    def _start_heartbeat(
        self,
        service_name,
        ip,
        port,
        metadata,
        heartbeat_interval,
        cluster_name=None,
        group_name="DEFAULT_GROUP",
        ephemeral=True,
        metadata_provider=None,
    ):
        # Replacing an existing supervisor first prevents duplicate beats for
        # the same endpoint after a service is re-registered.
        supervisor = AgentHeartbeatSupervisor(
            registry=self,
            service_name=service_name,
            ip=ip,
            port=port,
            metadata=metadata,
            heartbeat_interval=heartbeat_interval,
            cluster_name=cluster_name,
            group_name=group_name,
            ephemeral=ephemeral,
            metadata_provider=metadata_provider,
        )

        heartbeat_key = self._heartbeat_key(service_name, ip, port)
        with self._heartbeat_lock:
            existing = self._heartbeat_supervisors.get(heartbeat_key)
            if existing:
                # Stop the old thread before publishing the new one so the
                # registry never has two local owners of one heartbeat key.
                existing.stop()
            self._heartbeat_supervisors[heartbeat_key] = supervisor

        supervisor.start()
        return supervisor

    def close(self):
        # Shutdown is idempotent: clear the map before stopping threads so an
        # atexit callback cannot race with an explicit service shutdown.
        with self._heartbeat_lock:
            supervisors = list(self._heartbeat_supervisors.values())
            self._heartbeat_supervisors.clear()

        for supervisor in supervisors:
            supervisor.stop()

    @staticmethod
    def _parse_heartbeat_ts(metadata):
        # Accept both epoch seconds and ISO-8601 values because older Agents
        # used last_heartbeat while newer Agents publish heartbeat_ts.
        if not metadata:
            return None

        heartbeat_ts = metadata.get("heartbeat_ts") or metadata.get("last_heartbeat")
        if heartbeat_ts is None:
            return None

        try:
            return float(heartbeat_ts)
        except (TypeError, ValueError):
            try:
                normalized = str(heartbeat_ts).replace("Z", "+00:00")
                return datetime.fromisoformat(normalized).timestamp()
            except Exception:
                return None

    def _is_instance_fresh(self, instance):
        # Ephemeral rows use Nacos' health flag; persistent rows need a local
        # timestamp check because Nacos does not expire them automatically.
        if instance.get("ephemeral") is True:
            return bool(instance.get("enabled", True)) and bool(
                instance.get("healthy", False)
            )
        metadata = instance.get("metadata", {}) or {}
        heartbeat_ts = self._parse_heartbeat_ts(metadata)
        if heartbeat_ts is None:
            return False
        return (time.time() - heartbeat_ts) <= self.heartbeat_grace_seconds

    def _discover_service_http(self, service_name):
        # Keep discovery transport small and raw; filtering is shared by SDK
        # and HTTP paths so candidate counts remain comparable in the UI.
        params = {
            "serviceName": service_name,
            **self._namespace_params(),
        }
        response = self.http.get(f"{self._base_url()}/instance/list", params=params, timeout=5)
        response.raise_for_status()
        return response.json()

    def _filter_instances(self, instances, required_tags=None):
        # Prefer healthy rows, but retain enabled rows as a fallback for Nacos
        # versions that omit the healthy flag during startup propagation.
        enabled_instances = [i for i in instances.get("hosts", []) if i.get("enabled", True)]
        healthy_instances = [i for i in enabled_instances if i.get("healthy")]
        candidate_instances = healthy_instances or enabled_instances
        candidate_instances = [i for i in candidate_instances if self._is_instance_fresh(i)]

        if not required_tags:
            return candidate_instances

        # Apply the role/skill contract after freshness filtering; this keeps a
        # stale but correctly tagged instance from re-entering the candidate set.
        matched = []
        for inst in candidate_instances:
            meta = inst.get("metadata", {})
            match = True
            for k, v in required_tags.items():
                if meta.get(k) != v:
                    match = False
                    break
            if match:
                matched.append(inst)
        return matched

def get_host_ip():
    # Prefer an explicit service IP in containers and VMs; socket probing is a
    # fallback for local development where no address was configured.
    configured = os.environ.get("A2A_SERVICE_IP") or os.environ.get("SERVICE_IP")
    if configured:
        return configured.strip()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('10.255.255.255', 1))
        IP = s.getsockname()[0]
    except Exception:
        IP = '127.0.0.1'
    finally:
        s.close()
    return IP


class AgentHeartbeatSupervisor(threading.Thread):
    # A supervisor isolates periodic registry I/O from the Agent request
    # thread, so a slow beat cannot block task execution.
    def __init__(
        self,
        registry: NacosRegistry,
        service_name: str,
        ip: str,
        port: int,
        metadata=None,
        heartbeat_interval: float = 5.0,
        cluster_name=None,
        group_name: str = "DEFAULT_GROUP",
        ephemeral: bool = True,
        metadata_provider=None,
    ):
        # The interval is stored as a float because acceptance runs use a
        # documented 10-second period while local demos may use fractions.
        super().__init__(daemon=True)
        self.registry = registry
        self.service_name = service_name
        self.ip = ip
        self.port = port
        self.metadata = dict(metadata or {})
        self.heartbeat_interval = float(heartbeat_interval)
        self.cluster_name = cluster_name
        self.group_name = group_name
        self.ephemeral = ephemeral
        self.metadata_provider = metadata_provider
        self._stop_event = threading.Event()
        self._metadata_lock = threading.Lock()
        self._last_success_at = None

    def observation(self) -> dict:
        # Return immutable scalar values for monitoring; callers never receive
        # the mutable metadata dictionary owned by the worker thread.
        with self._metadata_lock:
            return {"last_success_at": self._last_success_at, "interval_sec": self.heartbeat_interval}

    def update_metadata(self, metadata):
        # Lease updates replace the snapshot atomically between beats.
        with self._metadata_lock:
            self.metadata = dict(metadata or {})

    def _metadata_for_heartbeat(self):
        # Merge three sources in order: local state, latest registry state,
        # then resource-provider state. The reconciliation step resolves any
        # conflicting active-task counts before serialization.
        with self._metadata_lock:
            heartbeat_metadata = dict(self.metadata)

        latest_metadata = {}
        finder = getattr(self.registry, "find_instance", None)
        if finder is not None:
            # Pull remote lease fields so the next beat cannot erase a lease
            # written by another Commander process.
            try:
                latest = finder(
                    self.service_name,
                    {"ip": self.ip, "port": self.port},
                )
            except Exception:
                latest = None
            if latest:
                latest_metadata = dict(latest.get("metadata", {}) or {})
                heartbeat_metadata.update(latest_metadata)

        provider_metadata = {}
        if self.metadata_provider is not None:
            # Resource collection is optional; a monitor exception is recorded
            # as metadata instead of stopping liveness reporting.
            try:
                provider_metadata = self.metadata_provider() or {}
            except Exception as exc:
                provider_metadata = {
                    "resource_monitor_available": "false",
                    "resource_monitor_error": str(exc),
                }
            heartbeat_metadata.update(provider_metadata)

        heartbeat_metadata = self._reconcile_scheduler_state(
            heartbeat_metadata,
            latest_metadata,
            provider_metadata,
        )

        heartbeat_metadata["heartbeat_ts"] = int(time.time())
        heartbeat_metadata["heartbeat_at"] = utc_now_iso()
        return heartbeat_metadata

    @staticmethod
    def _metadata_int(metadata, key, default=0):
        # Metadata comes from JSON and may be numeric strings; normalize it in
        # one place before comparing capacity or task counts.
        try:
            return int(float(metadata.get(key, default)))
        except (TypeError, ValueError):
            return default

    @classmethod
    def _reconcile_scheduler_state(cls, metadata, latest, provider):
        # A lease is authoritative for busy state even when the local provider
        # has not observed the task yet; this avoids reporting false idleness.
        reconciled = dict(metadata)
        scheduler_keys = {
            key: value
            for key, value in latest.items()
            if key.startswith("lease_") or key.startswith("unavailable_")
        }
        reconciled.update(scheduler_keys)

        local_active = cls._metadata_int(provider, "active_tasks", 0)
        scheduler_active = cls._metadata_int(latest, "active_tasks", 0)
        has_lease = any(
            key.startswith("lease_") and str(value).strip()
            for key, value in latest.items()
        )
        unavailable = (
            # Preserve an explicit unavailable state through the reconciliation
            # so dispatch cannot immediately reuse a circuit-open Agent.
            str(latest.get("status", "")).lower() == "unavailable"
            or any(key.startswith("unavailable_") for key in latest)
        )
        active_tasks = (
            max(local_active, scheduler_active, 1)
            if has_lease
            else local_active
        )
        max_concurrent = max(
            1,
            cls._metadata_int(
                provider or latest,
                "max_concurrent_tasks",
                cls._metadata_int(latest, "max_concurrent_tasks", 1),
            ),
        )

        reconciled["active_tasks"] = str(active_tasks)
        reconciled["max_concurrent_tasks"] = str(max_concurrent)
        reconciled["available_task_slots"] = str(max(0, max_concurrent - active_tasks))
        if unavailable:
            reconciled["status"] = "unavailable"
            reconciled["task_execution_status"] = "unavailable"
        elif active_tasks <= 0:
            reconciled["status"] = "idle"
            reconciled["task_execution_status"] = "idle"
        else:
            # Saturated is distinct from busy: it tells the selector that a
            # healthy instance has no remaining concurrent task slots.
            reconciled["status"] = "busy"
            reconciled["task_execution_status"] = (
                "saturated" if active_tasks >= max_concurrent else "busy"
            )
        return reconciled

    def run(self):
        # The loop sends one beat immediately, then waits exactly one interval;
        # this makes the first observation available without an initial delay.
        heartbeat_key = f"{self.service_name}#{self.ip}#{self.port}"
        print(
            f"[HEARTBEAT] started for {heartbeat_key} every {self.heartbeat_interval:.1f}s"
        )
        while not self._stop_event.is_set():
            try:
                # Build metadata outside the send call so provider failures are
                # handled as an empty-but-valid liveness beat.
                heartbeat_metadata = self._metadata_for_heartbeat()
            except Exception as exc:
                # Metadata collection must never kill the beat loop; send an
                # empty beat so liveness is preserved and retry next cycle.
                print(f"[HEARTBEAT] metadata collection failed for {heartbeat_key}: {exc}")
                heartbeat_metadata = {
                    "heartbeat_ts": int(time.time()),
                    "heartbeat_at": utc_now_iso(),
                }

            try:
                # Only accepted Nacos receipts advance last_success_at; a
                # transport response alone is not treated as a successful beat.
                receipt = self.registry.send_heartbeat(
                    self.service_name,
                    self.ip,
                    self.port,
                    cluster_name=self.cluster_name,
                    metadata=heartbeat_metadata,
                    ephemeral=self.ephemeral,
                    group_name=self.group_name,
                )
                if receipt is not False and (not isinstance(receipt, dict) or (
                    receipt.get("code") in (None, 0, 10200, "0", "10200")
                    and receipt.get("success") is not False and receipt.get("status") not in ("error", "failed")
                )):
                    with self._metadata_lock:
                        self._last_success_at = time.time()
            except Exception as exc:
                # Keep retrying on the next cycle; the supervisor itself is the
                # evidence that heartbeat monitoring remains active.
                print(f"[HEARTBEAT] failed for {heartbeat_key}: {exc}")

            if self._stop_event.wait(self.heartbeat_interval):
                break

        print(f"[HEARTBEAT] stopped for {heartbeat_key}")

    def stop(self):
        # Event-based stop lets the wait return immediately instead of waiting
        # for the remainder of a long heartbeat interval.
        self._stop_event.set()
