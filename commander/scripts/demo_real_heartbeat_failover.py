from __future__ import annotations

import argparse
import contextlib
import ctypes
import io
import json
import math
import os
import platform
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
import uvicorn


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from a2a_protocol.server import A2ABaseAgent  # noqa: E402
from commander_agent.main import CommanderAgent, load_env_file  # noqa: E402
from protocol_contracts import PROTOCOL_VERSION  # noqa: E402
from registry.nacos_manager import NacosRegistry, get_host_ip  # noqa: E402


SERVICE_NAME = "A2A-Real-Heartbeat-Demo"
PRIMARY_PORT = 18316
BACKUP_PORT = 18317
OUTPUT_ROOT = PROJECT_ROOT / ".a2a_state" / "real_heartbeat_demo"


# 演练注册表只改变同角色候选的稳定排序，不改变生产调度策略。
class PriorityRegistry(NacosRegistry):
    # 让主实例优先获得任务，故障后备用实例仍可被同一角色发现。
    def discover_service(self, service_name, required_tags=None):
        instances = super().discover_service(service_name, required_tags)
        return sorted(
            instances,
            key=lambda item: int(
                (item.get("metadata") or {}).get("demo_priority", 999)
            ),
        )


# 记录每次真实心跳的序号和 UTC 时间，供三周期证据计算使用。
class LoggedHeartbeatRegistry(NacosRegistry):
    def __init__(self, *args, **kwargs):
        # 子进程各自维护计数，避免跨轮次或跨实例共享状态。
        super().__init__(*args, **kwargs)
        self.heartbeat_count = 0
        self.last_heartbeat_at = None

    def send_heartbeat(self, *args, **kwargs):
        # 先完成真实 Nacos beat，再写日志；日志不会伪造注册成功。
        result = super().send_heartbeat(*args, **kwargs)
        self.heartbeat_count += 1
        self.last_heartbeat_at = datetime.now(timezone.utc).isoformat()
        print(
            f"[REAL_HEARTBEAT] count={self.heartbeat_count} "
            f"service={args[0]} port={args[2]} at={self.last_heartbeat_at}",
            flush=True,
        )
        return result


# 该 Agent 只负责提供可观测的长任务，不替换真实 A2A HTTP 处理链。
class RealHeartbeatAgent(A2ABaseAgent):
    def __init__(self, name, role, port, primary):
        self.primary = primary
        super().__init__(
            name,
            "Agent used for natural Nacos heartbeat timeout.",
            role,
            port,
            skills=[
                {
                    "id": "run_long_task",
                    "name": "Run long task",
                    "description": "Keeps a leased task active while heartbeat failover is measured.",
                }
            ],
        )

    def execute_task(self, payload):
        # 主实例故意保持占用，备用实例则快速完成接管后的同一 work_item。
        if self.primary:
            print(
                f"[TASK_STARTED] work_item={payload.get('work_item')} port={self.port}",
                flush=True,
            )
            time.sleep(60)
        else:
            delay = float(payload.get("input", {}).get("backup_delay_seconds", 0) or 0)
            if delay > 0:
                print(
                    f"[BACKUP_TASK_STARTED] work_item={payload.get('work_item')} "
                    f"port={self.port} delay={delay}",
                    flush=True,
                )
                time.sleep(delay)
        return (
            {"heartbeat_result": f"{self.name} completed the task"},
            f"{self.name} completed",
        )


# Commander 需要 JWT，但本演练不依赖外部认证服务，因此提供最小本地端点。
class AuthHandler(BaseHTTPRequestHandler):
    def _reply(self):
        body = b'{"ok":true,"token":"mock"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._reply()

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self._reply()

    def log_message(self, *_args):
        return


def parse_args():
    # CLI 参数被三轮验收脚本复用，默认周期与验收文档保持 10 秒一致。
    load_env_file()
    parser = argparse.ArgumentParser(
        description="Run a natural Nacos heartbeat timeout and Agent failover experiment"
    )
    parser.add_argument("--nacos-addr", default=os.environ.get("NACOS_ADDR", "127.0.0.1:8848"))
    parser.add_argument("--auth-port", type=int, default=18380)
    parser.add_argument("--startup-timeout", type=float, default=45)
    parser.add_argument("--unhealthy-timeout", type=float, default=45)
    parser.add_argument(
        "--heartbeat-interval",
        type=float,
        default=10.0,
        help="Real Agent heartbeat period used by this evidence run (seconds; documented default: 10).",
    )
    parser.add_argument(
        "--max-detection-cycles",
        type=int,
        default=3,
        help="Maximum heartbeat periods allowed to detect the failed primary.",
    )
    parser.add_argument(
        "--max-recovery-cycles",
        type=int,
        default=3,
        help="Maximum heartbeat periods allowed to complete backup takeover.",
    )
    parser.add_argument(
        "--backup-delay-seconds",
        type=float,
        default=0.0,
        help="Keep Backup busy for this many seconds after reassignment for Nacos UI inspection.",
    )
    parser.add_argument("--details", action="store_true")
    parser.add_argument(
        "--show-nacos-ui",
        action="store_true",
        help="Pause at key Nacos heartbeat states so the web console can be inspected.",
    )
    parser.add_argument(
        "--ui-hold-seconds",
        type=float,
        default=8.0,
        help="Seconds to pause for each Nacos UI inspection point.",
    )
    parser.add_argument(
        "--ui-wait-enter",
        action="store_true",
        help="Wait for Enter at each Nacos UI inspection point instead of only sleeping.",
    )
    parser.add_argument("--agent", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--agent-name", help=argparse.SUPPRESS)
    parser.add_argument("--agent-port", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--priority", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--primary", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--auth-base", help=argparse.SUPPRESS)
    parser.add_argument("--agent-heartbeat-interval", type=float, help=argparse.SUPPRESS)
    return parser.parse_args()


def session():
    # 禁用系统代理，避免本地 Nacos HTTP 请求绕出实验环境。
    result = requests.Session()
    result.trust_env = False
    return result


def nacos_base_url(address):
    # Normalize the CLI value once so all readiness, discovery, and delete
    # requests address the same Nacos context.
    address = address.split(",", 1)[0].strip().rstrip("/")
    return address if address.startswith(("http://", "https://")) else f"http://{address}"


def progress(message):
    """Write selected milestones even while Commander stdout is captured."""
    # Evidence milestones go to the real console; Commander output remains
    # captured separately for trace and dispatch assertions.
    print(message, file=sys.__stdout__, flush=True)


def event_epoch(event):
    """Return a trace event timestamp as epoch seconds when it is available."""
    # Trace timestamps are ISO strings; convert them to one numeric timeline
    # before comparing detection and recovery durations.
    raw = (event or {}).get("ts")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def utc_iso(epoch):
    # Reports store human-readable UTC timestamps while duration math uses
    # epoch seconds, keeping both views derived from one value.
    if epoch is None:
        return None
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc).isoformat()


def heartbeat_cycles(start, end, interval):
    """Round a measured duration up to the number of heartbeat periods used."""
    # 向上取整，确保边界耗时不会被低估为更少周期。
    if start is None or end is None or interval <= 0:
        return None
    elapsed = max(0.0, float(end) - float(start))
    # A zero-duration event still consumes one observed cycle for evidence;
    # otherwise a same-timestamp trace would incorrectly report zero cycles.
    return max(1, int(math.ceil(elapsed / float(interval))))


def hold_nacos_ui(args, label):
    # 只有显式开启 UI 观察时才暂停，自动化验收默认保持无交互。
    if not args.show_nacos_ui:
        # Automated acceptance must not block waiting for a human observer.
        return
    progress(f"\n[NACOS UI] {label}")
    progress(f"[NACOS UI] Console: {nacos_base_url(args.nacos_addr)}/nacos/")
    progress(f"[NACOS UI] Service: DEFAULT_GROUP -> {SERVICE_NAME}")
    progress("[NACOS UI] Open service details and refresh the instance list/metadata.")
    if args.ui_wait_enter:
        input("[NACOS UI] Press Enter here after you finish inspecting the frontend...")
    else:
        progress(f"[NACOS UI] Holding {args.ui_hold_seconds:.0f}s for frontend inspection...")
        time.sleep(args.ui_hold_seconds)


def run_agent(args):
    # Agent 子进程通过自身的 NacosRegistry 发送心跳，而不是由父进程代发。
    os.environ["NACOS_ADDR"] = args.nacos_addr
    os.environ["A2A_AUTH_SERVER_BASE"] = args.auth_base
    heartbeat_interval = float(
        args.agent_heartbeat_interval
        if args.agent_heartbeat_interval is not None
        else args.heartbeat_interval
    )
    # Pass the same interval into the child environment and registry object so
    # the logged beat cadence matches the Nacos supervisor cadence.
    os.environ["A2A_HEARTBEAT_INTERVAL"] = str(heartbeat_interval)
    registry = LoggedHeartbeatRegistry(server_addresses=args.nacos_addr)
    agent = RealHeartbeatAgent(
        args.agent_name,
        "real_heartbeat",
        args.agent_port,
        args.primary,
    )
    registry.register_service(
        SERVICE_NAME,
        get_host_ip(),
        args.agent_port,
        metadata={
            "role": "real_heartbeat",
            "status": "idle",
            "skill_ids": "run_long_task",
            "skills": "run_long_task",
            "demo": "real_heartbeat",
            "demo_priority": args.priority,
        },
        heartbeat_interval=heartbeat_interval,
        ephemeral=True,
    )
    uvicorn.run(agent.app, host="0.0.0.0", port=args.agent_port, log_level="warning")


def wait_for_url(url, timeout):
    # 先确认 HTTP 服务已启动，避免把端口尚未监听误判为故障恢复失败。
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            response = session().get(url, timeout=2)
            if response.status_code < 500:
                # A 4xx still proves the server is listening; only 5xx means
                # readiness has not reached a usable state yet.
                return
            last_error = RuntimeError(f"HTTP {response.status_code}")
        except Exception as exc:
            last_error = exc
        time.sleep(0.25)
    raise RuntimeError(f"URL did not become ready: {url}: {last_error}")


def read_instance(nacos_addr, port):
    # 直接读取 Nacos 实例快照，保留 healthy、metadata 等原始证据。
    response = session().get(
        f"{nacos_base_url(nacos_addr)}/nacos/v1/ns/instance/list",
        params={"serviceName": SERVICE_NAME},
        timeout=3,
    )
    response.raise_for_status()
    # Return the raw host row so the report retains Nacos' healthy/enabled and
    # metadata fields rather than a reduced boolean summary.
    for host in response.json().get("hosts", []):
        if int(host.get("port", 0)) == port:
            return host
    return None


def wait_for_instance(nacos_addr, port, predicate, timeout):
    # Nacos 查询存在短暂传播延迟，因此使用轮询而不是单次读取。
    deadline = time.time() + timeout
    latest = None
    while time.time() < deadline:
        # Polling accommodates Nacos propagation delay after registration and
        # makes the evidence independent of a fixed sleep guess.
        latest = read_instance(nacos_addr, port)
        if latest and predicate(latest):
            return latest
        time.sleep(0.25)
    raise RuntimeError(f"Nacos instance {port} did not reach expected state; latest={latest}")


def wait_for_log(path, marker, timeout):
    # 任务开始标记来自真实 Agent stdout，证明 Commander 已经实际发起调用。
    deadline = time.time() + timeout
    while time.time() < deadline:
        # The marker is written by the child process, proving work reached the
        # real Agent before the failure is injected.
        if path.exists() and marker in path.read_text(encoding="utf-8"):
            return
        time.sleep(0.2)
    raise RuntimeError(f"Log marker not observed: {marker} in {path}")


def show_heartbeats(path, expected_count, timeout):
    # 只展示日志中的 REAL_HEARTBEAT 行，避免把普通状态输出当成心跳。
    deadline = time.time() + timeout
    shown = 0
    while time.time() < deadline:
        # Track the number already printed so repeated polls do not duplicate
        # evidence lines in the operator console.
        if path.exists():
            heartbeat_lines = [
                line
                for line in path.read_text(encoding="utf-8").splitlines()
                if "[REAL_HEARTBEAT]" in line
            ]
            for line in heartbeat_lines[shown:]:
                progress(f"[HEARTBEAT] Primary -> Nacos | {line.split('] ', 1)[-1]}")
            shown = len(heartbeat_lines)
            if shown >= expected_count:
                return
        time.sleep(0.2)
    raise RuntimeError(f"Only observed {shown}/{expected_count} real heartbeats in {path}")


def last_heartbeat_from_log(path):
    # The last logged beat is retained as a human-auditable cause timestamp;
    # missing logs are represented as None and fail the later checks.
    if not path.exists():
        return None
    latest = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if "[REAL_HEARTBEAT]" not in line or " at=" not in line:
            continue
        latest = line.rsplit(" at=", 1)[-1].strip()
    return latest


def wait_for_natural_unhealthy(nacos_addr, port, timeout):
    # 不主动删除实例，等待 Nacos 根据停止的真实 beat 自然置为 unhealthy。
    started_at = time.time()
    deadline = started_at + timeout
    next_status_at = 0.0
    latest = None
    while time.time() < deadline:
        # Do not delete the row: the test must exercise Nacos' natural timeout
        # after the Agent process stops sending beats.
        latest = read_instance(nacos_addr, port)
        elapsed = time.time() - started_at
        healthy = latest.get("healthy") if latest else None
        if healthy is False:
            progress(
                f"[NACOS] Primary healthy=false after {elapsed:.3f}s "
                "(natural heartbeat timeout)"
            )
            return latest
        if elapsed >= next_status_at:
            progress(
                f"[NACOS WATCH] elapsed={elapsed:.1f}s "
                f"Primary healthy={healthy}; waiting for natural timeout"
            )
            next_status_at += 2.0
        time.sleep(0.25)
    raise RuntimeError(
        f"Nacos instance {port} remained healthy after {timeout}s; latest={latest}"
    )


def wait_for_trace_event(commander, event_type, timeout, predicate=None):
    # Commander trace 是故障发现、重派和完成事件的统一证据源。
    deadline = time.time() + timeout
    predicate = predicate or (lambda _event: True)
    while time.time() < deadline:
        # Trace is append-only during the workflow; scanning it avoids adding a
        # second event channel solely for this acceptance demonstration.
        for event in commander.workflow_context.get("trace", []):
            if event.get("event_type") == event_type and predicate(event):
                return event
        time.sleep(0.05)
    raise RuntimeError(f"Commander event not observed: {event_type}")


def keep_backup_busy_metadata(args, stop_event: threading.Event):
    # 可选的 UI 观察线程只更新备用实例元数据，不参与任务结果生成。
    registry = NacosRegistry(server_addresses=args.nacos_addr)
    try:
        while not stop_event.is_set():
            # This metadata is display-only; task completion still comes from
            # the Commander dispatch to the backup HTTP endpoint.
            latest = read_instance(args.nacos_addr, BACKUP_PORT)
            if latest:
                registry.update_instance_metadata(
                    SERVICE_NAME,
                    latest,
                    metadata_updates={
                        "status": "busy",
                        "lease_workflow_id": "demo-real-heartbeat",
                        "lease_work_item": "demo-real-heartbeat:long-task",
                        "ui_demo_note": "Backup is handling reassigned task",
                    },
                )
            stop_event.wait(0.5)
    finally:
        registry.close()


def start_agent(args, output_dir, *, name, port, priority, primary=False):
    # 每轮启动两个独立进程，保证主/备实例拥有独立的心跳生命周期。
    log_path = output_dir / f"{name}.log"
    handle = log_path.open("w", encoding="utf-8")
    command = [
        # Start the same script in child mode so both replicas execute the
        # production registration and heartbeat code path.
        sys.executable,
        "-u",
        str(Path(__file__).resolve()),
        "--agent",
        "--agent-name",
        name,
        "--agent-port",
        str(port),
        "--priority",
        str(priority),
        "--nacos-addr",
        args.nacos_addr,
        "--auth-base",
        f"http://127.0.0.1:{args.auth_port}",
        "--agent-heartbeat-interval",
        str(args.heartbeat_interval),
    ]
    if primary:
        command.append("--primary")
    process = subprocess.Popen(
        command,
        cwd=PROJECT_ROOT,
        stdout=handle,
        stderr=subprocess.STDOUT,
    )
    return process, handle, log_path


def delete_instance(nacos_addr, port):
    # 清理仅限于演练服务和端口，避免污染其他业务 Agent 注册信息。
    with contextlib.suppress(requests.RequestException):
        # Cleanup is best effort and scoped to this demo service/port pair.
        response = session().delete(
            f"{nacos_base_url(nacos_addr)}/nacos/v1/ns/instance",
            params={
                "serviceName": SERVICE_NAME,
                "ip": get_host_ip(),
                "port": port,
                "clusterName": "DEFAULT",
                "groupName": "DEFAULT_GROUP",
                "ephemeral": "true",
            },
            timeout=3,
        )
        response.raise_for_status()


def suspend_process(process):
    # Windows 使用 NtSuspendProcess，Linux 使用 SIGSTOP，二者都会冻结 HTTP 与心跳线程。
    if hasattr(signal, "SIGSTOP"):
        # POSIX suspension freezes both the HTTP handler and heartbeat thread
        # without terminating the process, matching a node-level stall.
        os.kill(process.pid, signal.SIGSTOP)
        return "SIGSTOP"

    if platform.system().lower() == "windows":
        # Windows uses the native process API because SIGSTOP is unavailable.
        process_suspend_resume = 0x0800
        handle = ctypes.windll.kernel32.OpenProcess(
            process_suspend_resume, False, process.pid
        )
        if not handle:
            raise OSError(f"OpenProcess failed for pid={process.pid}")
        try:
            status = ctypes.windll.ntdll.NtSuspendProcess(handle)
            if status != 0:
                raise OSError(f"NtSuspendProcess failed with status={status}")
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
        return "NtSuspendProcess"

    raise RuntimeError("No supported process suspend mechanism on this platform")


def stop_process(process, *, killed=False):
    # 无论演练成功或异常，都在 finally 中回收子进程，避免残留心跳。
    if process.poll() is not None:
        return
    if killed:
        # Kill is reserved for cleanup after suspension; normal paths request
        # graceful termination so logs flush before the report is written.
        process.kill()
    else:
        process.terminate()
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=5)
    if process.poll() is None:
        process.kill()
        process.wait(timeout=5)


def run_demo(args):
    # 主流程按“注册→派发→冻结→自然失联→重派→完成”顺序记录可复核证据。
    if not math.isfinite(args.heartbeat_interval) or args.heartbeat_interval <= 0:
        raise ValueError("--heartbeat-interval must be a positive finite number")
    if args.max_detection_cycles < 1 or args.max_recovery_cycles < 1:
        raise ValueError("heartbeat cycle budgets must be at least one")

    if OUTPUT_ROOT.exists():
        shutil.rmtree(OUTPUT_ROOT)
    output_dir = OUTPUT_ROOT / "outputs"
    state_dir = OUTPUT_ROOT / "workflows"
    output_dir.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    # All evidence files are created under one run-specific directory, which
    # keeps repeated acceptance runs comparable and easy to archive.

    wait_for_url(
        f"{nacos_base_url(args.nacos_addr)}/nacos/v1/console/health/readiness",
        args.startup_timeout,
    )
    # Readiness is checked before any child starts so a registry outage cannot
    # be mistaken for an Agent registration or failover defect.
    auth_server = ThreadingHTTPServer(("127.0.0.1", args.auth_port), AuthHandler)
    auth_thread = threading.Thread(target=auth_server.serve_forever, daemon=True)
    auth_thread.start()
    # The local auth endpoint satisfies the real Commander request path without
    # introducing an unrelated external service dependency.

    processes = []
    previous_demo_env = {
        key: os.environ.get(key)
        for key in (
            "A2A_HEARTBEAT_INTERVAL",
            "A2A_HEARTBEAT_GRACE_SECONDS",
            "A2A_LEASE_HEARTBEAT_GRACE_SECONDS",
        )
    }
    # Restore these values in finally so running the demo never changes the
    # heartbeat behavior of later commands in the same shell.
    # This evidence run intentionally uses a short, explicit lease grace. The
    # production default remains unchanged; the run must measure the real
    # Agent's missed heartbeat periods rather than wait for the long-call grace.
    os.environ["A2A_HEARTBEAT_INTERVAL"] = str(args.heartbeat_interval)
    os.environ["A2A_HEARTBEAT_GRACE_SECONDS"] = "0"
    os.environ["A2A_LEASE_HEARTBEAT_GRACE_SECONDS"] = "0"
    # 将演练环境变量保存并在 finally 恢复，避免影响同一终端中的后续运行。
    commander_output = io.StringIO()
    frozen_at = None
    unhealthy_at = None
    heartbeat_lost_at = None
    reassignment_at = None
    backup_completed_at = None
    last_heartbeat_at = None
    result = {}
    try:
        # The try/finally below owns the complete lifecycle: startup, failure
        # injection, reassignment, completion, and cleanup.
        primary = start_agent(
            args,
            output_dir,
            name="heartbeat-primary",
            port=PRIMARY_PORT,
            priority=0,
            primary=True,
        )
        backup = start_agent(
            args,
            output_dir,
            name="heartbeat-backup",
            port=BACKUP_PORT,
            priority=1,
        )
        processes = [primary, backup]
        wait_for_url(f"http://127.0.0.1:{PRIMARY_PORT}/health", args.startup_timeout)
        wait_for_url(f"http://127.0.0.1:{BACKUP_PORT}/health", args.startup_timeout)
        wait_for_instance(args.nacos_addr, PRIMARY_PORT, lambda host: host.get("healthy"), 15)
        wait_for_instance(args.nacos_addr, BACKUP_PORT, lambda host: host.get("healthy"), 15)
        # 两个实例都健康后才开始派发，确保后续切换确实存在可用备用节点。
        # The initial three beats establish a real baseline before suspension;
        # without that baseline the test could pass with an unregistered child.
        progress("=== REAL NACOS HEARTBEAT FAILOVER ===")
        progress(
            f"[REGISTER] Primary={PRIMARY_PORT}, Backup={BACKUP_PORT}, "
            f"service={SERVICE_NAME}"
        )
        show_heartbeats(
            primary[2],
            expected_count=3,
            timeout=max(10.0, args.heartbeat_interval * 4.0),
        )
        hold_nacos_ui(args, "Primary and Backup are registered, healthy, and idle")

        registry = PriorityRegistry(server_addresses=args.nacos_addr)
        # Commander still uses the production registry and lease manager; only
        # candidate ordering is deterministic for this reproducible demo.
        commander = CommanderAgent(
            mode="remote",
            workflow_id="demo-real-heartbeat",
            state_dir=str(state_dir),
            registry=registry,
            max_retries=0,
            request_timeout=40,
        )
        commander.lease_manager.service_name = SERVICE_NAME
        # 演练使用独立服务名，但仍复用正式 LeaseManager 的能力筛选和心跳检查。
        commander.lease_heartbeat_check_interval = max(
            0.1, min(args.heartbeat_interval / 5.0, 1.0)
        )
        payload = {
            "schema_version": PROTOCOL_VERSION,
            "workflow_id": "demo-real-heartbeat",
            "work_item": "demo-real-heartbeat:long-task",
            "command": "run_long_task",
            "required_skill": "run_long_task",
            "required_skills": ["run_long_task"],
            "output_hint": "heartbeat_result",
            "input": {"backup_delay_seconds": args.backup_delay_seconds},
            "work_list": [],
        }
        # required_skill/schema_version 是真实协议校验要求，不能只靠 command 猜测。

        def invoke():
            result["success"] = commander.delegate_task("real_heartbeat", payload)

        redirect = (
            contextlib.nullcontext()
            if args.details
            else contextlib.redirect_stdout(commander_output)
        )
        with redirect:
            worker = threading.Thread(target=invoke, name="real-heartbeat-invoke")
            progress(
                f"[DISPATCH] Commander -> Primary:{PRIMARY_PORT} | "
                "command=run_long_task"
            )
            worker.start()
            # 先等待主任务进入 busy，再冻结进程，避免冻结发生在任务派发之前。
            wait_for_log(primary[2], "[TASK_STARTED]", 10)
            busy = wait_for_instance(
                args.nacos_addr,
                PRIMARY_PORT,
                lambda host: (host.get("metadata") or {}).get("status") == "busy",
                10,
            )
            progress(
                f"[LEASE] Primary:{PRIMARY_PORT} status=busy; long task is running"
            )
            hold_nacos_ui(args, "Primary is busy with lease metadata while long task is running")
            frozen_at = time.time()
            last_heartbeat_at = last_heartbeat_from_log(primary[2])
            fault_method = suspend_process(primary[0])
            # Suspension is the injected node fault; no registry row is deleted
            # and no synthetic heartbeat is inserted after this point.
            print(f"[FAULT] {fault_method} sent to Primary pid={primary[0].pid}")
            progress(
                f"[FAULT] {fault_method} Primary pid={primary[0].pid}; "
                "HTTP task and heartbeat thread are frozen"
            )
            unhealthy = wait_for_natural_unhealthy(
                args.nacos_addr, PRIMARY_PORT, args.unhealthy_timeout
            )
            unhealthy_at = time.time()
            hold_nacos_ui(args, "Nacos has naturally marked Primary healthy=false after heartbeat timeout")
            print(
                f"[NACOS] Primary became unhealthy after "
                f"{unhealthy_at - frozen_at:.3f}s"
            )
            lost_event = wait_for_trace_event(
                commander, "agent_heartbeat_lost", timeout=5
            )
            heartbeat_lost_at = event_epoch(lost_event)
            # 只有 Commander 发出 heartbeat_lost 后，才开始计算发现周期。
            # This event is the detection boundary used by both the report and
            # the frontend timeline.
            progress(f"[COMMANDER] heartbeat lost | target={lost_event.get('target')}")
            reassign_event = wait_for_trace_event(
                commander, "agent_failover_reassigning", timeout=5
            )
            reassignment_at = event_epoch(reassign_event)
            # Reassignment proves the failed lease was released before the
            # backup candidate was selected.
            progress(
                f"[FAILOVER] release Primary and find same-role backup | "
                f"failed_target={reassign_event.get('failed_target')}"
            )
            backup_attempt = wait_for_trace_event(
                commander,
                "agent_call_attempt",
                timeout=5,
                predicate=lambda event: str(event.get("target", "")).endswith(
                    f":{BACKUP_PORT}"
                ),
            )
            progress(
                f"[DISPATCH] Commander -> Backup | target={backup_attempt.get('target')}"
            )
            # The backup target is checked by port in the trace, preventing a
            # primary retry from being mistaken for failover.
            if args.backup_delay_seconds > 0:
                backup_busy_keeper_stop = threading.Event()
                backup_busy_keeper = threading.Thread(
                    target=keep_backup_busy_metadata,
                    args=(args, backup_busy_keeper_stop),
                    daemon=True,
                )
                backup_busy_keeper.start()
                wait_for_instance(
                    args.nacos_addr,
                    BACKUP_PORT,
                    lambda host: (host.get("metadata") or {}).get("status") == "busy",
                    10,
                )
                try:
                    hold_nacos_ui(
                        args,
                        f"Backup is busy after reassignment for {args.backup_delay_seconds:g}s",
                    )
                finally:
                    backup_busy_keeper_stop.set()
                    backup_busy_keeper.join(timeout=2)
            backup_completed = wait_for_trace_event(
                commander,
                "agent_call_completed",
                timeout=5,
                predicate=lambda event: str(event.get("target", "")).endswith(
                    f":{BACKUP_PORT}"
                ),
            )
            backup_completed_at = event_epoch(backup_completed)
            # 接管周期以 heartbeat_lost 为起点，以备用 Agent 完成事件为终点。
            progress(
                f"[COMPLETE] Backup finished task | target={backup_completed.get('target')}"
            )
            hold_nacos_ui(args, "Backup completed the reassigned task; inspect final metadata before cleanup")
            worker.join(timeout=20)
            if worker.is_alive():
                raise RuntimeError("Commander did not finish failover after Nacos marked Primary unhealthy")

            # Close the abandoned Primary request while Commander output is still
            # redirected; the failover result has already been obtained from Backup.
            stop_process(primary[0], killed=True)
            time.sleep(0.5)

        events = commander.workflow_context.get("trace", [])
        # From this point onward the child processes are no longer needed; all
        # pass/fail decisions derive from captured registry, logs, and trace.
        event_types = {event["event_type"] for event in events}
        completed_targets = [
            event.get("target")
            for event in events
            if event.get("event_type") == "agent_call_completed"
        ]
        checks = {
            "three_real_heartbeats": "[REAL_HEARTBEAT] count=3"
            in primary[2].read_text(encoding="utf-8"),
            "primary_busy_lease": (busy.get("metadata") or {}).get("status") == "busy",
            "nacos_natural_unhealthy": unhealthy.get("healthy") is False,
            "commander_detected_loss": "agent_heartbeat_lost" in event_types,
            "commander_reassigned": "agent_failover_reassigning" in event_types,
            "backup_completed": any(
                str(target).endswith(f":{BACKUP_PORT}") for target in completed_targets
            ),
            "workflow_succeeded": result.get("success") is True,
        }
        detection_latency = (
            heartbeat_lost_at - frozen_at
            if heartbeat_lost_at is not None and frozen_at is not None
            else None
        )
        recovery_latency = (
            backup_completed_at - heartbeat_lost_at
            if backup_completed_at is not None and heartbeat_lost_at is not None
            else None
        )
        # Detection starts at the injected freeze; recovery ends only after the
        # backup Agent reports completion, not merely when it receives a call.
        detection_cycle_count = heartbeat_cycles(
            frozen_at, heartbeat_lost_at, args.heartbeat_interval
        )
        recovery_cycle_count = heartbeat_cycles(
            heartbeat_lost_at, backup_completed_at, args.heartbeat_interval
        )
        checks["detection_within_cycle_budget"] = (
            detection_cycle_count is not None
            and detection_cycle_count <= args.max_detection_cycles
        )
        checks["recovery_within_cycle_budget"] = (
            recovery_cycle_count is not None
            and recovery_cycle_count <= args.max_recovery_cycles
        )
        failed = [name for name, passed in checks.items() if not passed]
        # 每个检查项都落入 summary.json，失败时保留完整中间证据而不是静默退出。

        report = {
            "service_name": SERVICE_NAME,
            "primary_pid": primary[0].pid,
            "primary_port": PRIMARY_PORT,
            "backup_port": BACKUP_PORT,
            "fault": fault_method,
            "heartbeat_interval_s": args.heartbeat_interval,
            "max_detection_cycles": args.max_detection_cycles,
            "max_recovery_cycles": args.max_recovery_cycles,
            "failure_injected_at": utc_iso(frozen_at),
            "last_heartbeat_at": last_heartbeat_at,
            "heartbeat_lost_detected_at": utc_iso(heartbeat_lost_at),
            "reassignment_started_at": utc_iso(reassignment_at),
            "backup_result_applied_at": utc_iso(backup_completed_at),
            "nacos_unhealthy_delay_seconds": round(unhealthy_at - frozen_at, 3),
            "detection_latency_s": round(detection_latency, 3) if detection_latency is not None else None,
            "recovery_latency_s": round(recovery_latency, 3) if recovery_latency is not None else None,
            "detection_cycles": detection_cycle_count,
            "recovery_cycles": recovery_cycle_count,
            "checks": checks,
            "failed_checks": failed,
            "events": [
                event
                for event in events
                if event.get("event_type")
                in {
                    "agent_call_attempt",
                    "agent_heartbeat_lost",
                    "agent_failover_reassigning",
                    "agent_call_completed",
                }
            ],
        }
        (output_dir / "summary.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (output_dir / "commander.log").write_text(
            commander_output.getvalue(), encoding="utf-8"
        )
        (output_dir / "report.md").write_text(
            build_report(report), encoding="utf-8"
        )

        if failed:
            print(f"[FAIL] Real heartbeat checks failed: {', '.join(failed)}")
            raise RuntimeError(f"Real heartbeat checks failed: {', '.join(failed)}")
        print("[PASS] All natural heartbeat checks passed")
        print(f"[REPORT] {output_dir / 'report.md'}")
    finally:
        if processes:
            stop_process(processes[0][0], killed=True)
            stop_process(processes[1][0])
            for _, handle, _ in processes:
                handle.close()
        delete_instance(args.nacos_addr, PRIMARY_PORT)
        delete_instance(args.nacos_addr, BACKUP_PORT)
        auth_server.shutdown()
        auth_server.server_close()
        for key, value in previous_demo_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def build_report(report):
    # Markdown 报告只消费结构化 summary，保证人工查看与机器验收使用同一数据。
    checks = "\n".join(
        f"| {name} | {passed} |" for name, passed in report["checks"].items()
    )
    return f"""# 真实 Nacos 心跳故障转移实验

| 项目 | 值 |
|---|---|
| Service | `{report['service_name']}` |
| Primary | `{report['primary_port']}` |
| Backup | `{report['backup_port']}` |
| 故障方式 | `{report['fault']}` |
| 真实心跳周期 | `{report['heartbeat_interval_s']}s` |
| Nacos 判定 unhealthy 耗时 | `{report['nacos_unhealthy_delay_seconds']}s` |
| Commander 发现故障周期数 | `{report['detection_cycles']}` |
| 备用 Agent 接管周期数 | `{report['recovery_cycles']}` |
| 发现预算 | `<= {report['max_detection_cycles']} 周期` |
| 恢复预算 | `<= {report['max_recovery_cycles']} 周期` |

## 检查结果

| 检查项 | 结果 |
|---|---|
{checks}
"""


def main():
    # --agent 分支只运行子进程；默认分支运行一次完整的父进程演练。
    args = parse_args()
    if args.agent:
        run_agent(args)
        return
    run_demo(args)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[ERROR] {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
