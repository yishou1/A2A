"""Run-scoped simulated onboard Agent lifecycle and preflight launch interlock.

These are simulated vehicle actors, not the remote Commander worker processes.
All recovery operations and heartbeat checks run on the server; the browser
cannot unlock flight by displaying a successful animation.
"""
from copy import deepcopy
from datetime import datetime, timezone
import os
import threading
import time
import uuid


class SimulatedOnboardAgent:
    def __init__(self, name):
        self.name = name
        self.available = True
        self.checkpoint = None
        self.last_heartbeat = None

    def heartbeat(self):
        if not self.available:
            return None
        self.last_heartbeat = time.monotonic()
        return {"agent": self.name, "at": self.last_heartbeat, "checkpoint": deepcopy(self.checkpoint)}

    def restore(self, checkpoint):
        if not self.available:
            raise RuntimeError("备用机载 Agent 不可用")
        self.checkpoint = deepcopy(checkpoint)


class OnboardPreflight:
    """One preflight fault per run. Reset cancels the previous run's worker."""

    def __init__(self, *, enabled=None, auto_delay=4.0, stage_delay=1.5,
                 standby_factory=SimulatedOnboardAgent):
        self.enabled = (os.environ.get("AMOS_ONBOARD_RECOVERY_DEMO") == "1") if enabled is None else enabled
        self.auto_delay = auto_delay
        self.stage_delay = stage_delay
        self.standby_factory = standby_factory
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._recover_now = threading.Event()
        self._continue = threading.Event()
        self._retry = threading.Event()
        self._record = None
        self._thread = None

    def close(self):
        self._stop.set()
        self._recover_now.set()
        self._continue.set()
        self._retry.set()

    @property
    def blocked(self):
        with self._lock:
            return bool(self._record and not self._record["released"])

    def _event(self, state, label):
        self._record["state"] = state
        self._record["events"].append({"state": state, "label": label,
                                      "at": datetime.now(timezone.utc).isoformat()})

    def ensure(self, asset, run_id, track_id=None):
        with self._lock:
            if not self.enabled:
                return False
            if self._record:
                return not self._record["released"]
            asset_id = str(asset.get("id") or asset.get("asset_id") or "")
            primary = SimulatedOnboardAgent(asset_id + "/mission-primary")
            primary.checkpoint = {"asset_id": asset_id, "run_id": run_id, "track_id": track_id,
                                  "mission": "preflight", "flight_released": False}
            primary.heartbeat()
            # Explicit fault in the simulated onboard actor, before flight.
            primary.available = False
            assert primary.heartbeat() is None
            self._record = {
                "id": uuid.uuid4().hex, "run_id": run_id, "asset_id": asset_id,
                "asset_label": asset.get("role") or asset_id,
                "source": "simulated_onboard_agent", "simulation_only": True,
                "state": "detected", "released": False, "blocked": True,
                "primary_agent": primary.name, "replacement_agent": None,
                "heartbeat_status": "lost", "events": [], "error": None,
                "auto_at": time.monotonic() + self.auto_delay,
            }
            self._event("detected", "起飞前心跳检查失败，已锁定起飞许可")
            self._thread = threading.Thread(target=self._run, args=(primary,), daemon=True,
                                            name="onboard-preflight-recovery")
            self._thread.start()
            return True

    def snapshot(self):
        with self._lock:
            if not self._record:
                return None
            result = deepcopy(self._record)
            result["blocked"] = not result["released"]
            result["auto_recover_in_sec"] = max(0, round(result.pop("auto_at") - time.monotonic(), 1))
            return result

    def action(self, action, *, run_id, recovery_id):
        with self._lock:
            if not self._record or self._record["run_id"] != run_id or self._record["id"] != recovery_id:
                raise ValueError("恢复请求不属于当前仿真，请刷新页面")
            state = self._record["state"]
            if action == "recover" and state == "detected":
                self._recover_now.set()
            elif action == "retry" and state == "failed":
                self._retry.set()
            elif action == "continue" and state == "recovered":
                if not self._record["released"]:
                    self._record["released"] = True
                    self._record["blocked"] = False
                    self._event("recovered", "操作员点击继续，解除暂停并返回原有派遣与起飞流程")
                self._continue.set()
            else:
                raise ValueError("当前恢复状态不允许执行该操作")
            return self.snapshot()

    def _run(self, primary):
        self._recover_now.wait(self.auto_delay)
        while not self._stop.is_set():
            try:
                with self._lock:
                    self._record["error"] = None
                    self._event("isolating", "已隔离失联机载实例，保存待起飞任务检查点")
                    checkpoint = deepcopy(primary.checkpoint)
                if self._stop.wait(self.stage_delay):
                    return
                standby = self.standby_factory(self._record["asset_id"] + "/mission-standby")
                standby.restore(checkpoint)
                with self._lock:
                    self._record["replacement_agent"] = standby.name
                    self._event("restoring", "备用机载 Agent 已载入任务状态")
                if self._stop.wait(self.stage_delay):
                    return
                first = standby.heartbeat()
                with self._lock:
                    self._event("verifying", "正在复检备用实例心跳和任务检查点")
                if self._stop.wait(self.stage_delay):
                    return
                second = standby.heartbeat()
                if (not first or not second or second["at"] <= first["at"]
                        or time.monotonic() - second["at"] > max(5.0, self.stage_delay * 2)
                        or second["checkpoint"] != checkpoint):
                    raise RuntimeError("心跳复检或任务状态校验失败，起飞许可保持锁定")
                with self._lock:
                    self._record["heartbeat_status"] = "healthy"
                    self._event("recovered", "心跳和任务状态校验通过，机载任务执行能力已恢复")
                # Success is not permission to resume: only the operator's
                # validated continue action may release the flight interlock.
                self._continue.wait()
                return
            except Exception as exc:
                with self._lock:
                    self._record["error"] = str(exc)
                    self._event("failed", "自动恢复未通过，继续保持起飞锁定")
                self._retry.wait()
                self._retry.clear()
