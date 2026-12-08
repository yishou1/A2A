import time

import pytest

from amos_platform.data.scenario_repository import get_scenario
from amos_platform.simulation.engine import SimEngine
from amos_platform.simulation.onboard_recovery import OnboardPreflight, SimulatedOnboardAgent


def wait_until(predicate):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    assert predicate()


def test_follow_launch_is_interlocked_until_recovery_and_success_release(monkeypatch):
    monkeypatch.setenv("AMOS_ONBOARD_RECOVERY_DEMO", "0")
    engine = SimEngine()
    engine.load_scenario(get_scenario("maritime-convoy-air-defense"))
    engine.clock["run_id"] = "run-preflight"
    engine.onboard_preflight = OnboardPreflight(enabled=True, auto_delay=20, stage_delay=.005)
    engine._scenario_asset_follow_tasks = [{"asset_id": "UAV-CONFIRM-01", "requires_operator_authorization": True}]
    target = {"id": "public-track", "lat": 22.3, "lng": 121.5}
    engine._follow_task_candidates = lambda task, asset: [target]
    try:
        engine._update_asset_follow_tasks()
        recovery = engine.onboard_preflight.snapshot()
        assert recovery["state"] == "detected"
        assert recovery["simulation_only"] is True
        assert "error" in engine.authorize_follow_asset("UAV-CONFIRM-01", "public-track", authorized=True)
        elapsed = engine.clock["elapsed_sec"]
        engine._tick(100)
        assert engine.clock["elapsed_sec"] == elapsed
        assert engine.assets["UAV-CONFIRM-01"]["status"] == "staged"
        engine.onboard_preflight.action("recover", run_id="run-preflight", recovery_id=recovery["id"])
        wait_until(lambda: engine.onboard_preflight.snapshot()["state"] == "recovered")
        assert engine.onboard_preflight.blocked  # Keep the entire scene frozen until Continue.
        positions = {key: dict(asset["position"]) for key, asset in engine.assets.items()}
        engine._tick(100)
        assert engine.clock["elapsed_sec"] == elapsed
        assert {key: asset["position"] for key, asset in engine.assets.items()} == positions
        engine.onboard_preflight.action("continue", run_id="run-preflight", recovery_id=recovery["id"])
        wait_until(lambda: not engine.onboard_preflight.blocked)
        result = engine.authorize_follow_asset("UAV-CONFIRM-01", "public-track", authorized=True)
        assert result["status"] == "authorized"
        assert engine.assets["UAV-CONFIRM-01"]["status"] == "active"
        # The same flight and a repeated click never inject a second fault.
        assert not engine.onboard_preflight.ensure(engine.assets["UAV-CONFIRM-01"], "run-preflight")
    finally:
        engine.onboard_preflight.close()


def test_unavailable_standby_blocks_flight_and_retry_uses_same_checkpoint():
    available = False

    def standby(name):
        agent = SimulatedOnboardAgent(name)
        agent.available = available
        return agent

    recovery = OnboardPreflight(enabled=True, auto_delay=0, stage_delay=.005, standby_factory=standby)
    try:
        recovery.ensure({"id": "UAV-1"}, "run", "track")
        wait_until(lambda: recovery.snapshot()["state"] == "failed")
        assert recovery.blocked
        snapshot = recovery.snapshot()
        with pytest.raises(ValueError):
            recovery.action("continue", run_id="run", recovery_id=snapshot["id"])
        with pytest.raises(ValueError):
            recovery.action("retry", run_id="old-run", recovery_id=snapshot["id"])
        available = True
        recovery.action("retry", run_id="run", recovery_id=snapshot["id"])
        wait_until(lambda: recovery.snapshot()["state"] == "recovered")
        assert recovery.snapshot()["heartbeat_status"] == "healthy"
    finally:
        recovery.close()


def test_scheduled_launch_pauses_before_motion_and_reset_discards_old_worker(monkeypatch):
    monkeypatch.setenv("AMOS_ONBOARD_RECOVERY_DEMO", "0")
    scenario = get_scenario("maritime-convoy-air-defense")
    engine = SimEngine()
    engine.load_scenario(scenario)
    previous = OnboardPreflight(enabled=True, auto_delay=20)
    engine.onboard_preflight = previous
    uav = engine.assets["UAV-CONFIRM-01"]
    uav["status"] = "staged"
    uav["_motion_window"] = {"start_sec": 1, "launch_from_asset": "ESCORT-01"}
    original_position = dict(uav["position"])
    engine._tick(5)
    assert previous.blocked
    assert engine.clock["elapsed_sec"] == 0
    assert uav["position"] == original_position
    engine.load_scenario(scenario)
    assert not engine.onboard_preflight.blocked
    assert engine.onboard_preflight.snapshot() is None
    assert previous._stop.is_set()


@pytest.mark.parametrize("scenario_id", ["coastal-joint-recon-strike", "air-space-sea-carrier-strike"])
def test_switching_to_other_scenarios_disables_preflight(monkeypatch, scenario_id):
    monkeypatch.setenv("AMOS_ONBOARD_RECOVERY_DEMO", "1")
    engine = SimEngine()
    engine.load_scenario(get_scenario("maritime-convoy-air-defense"))
    previous = engine.onboard_preflight
    try:
        assert previous.ensure({"id": "UAV-test"}, "run-maritime")
        engine.load_scenario(get_scenario(scenario_id))
        assert previous._stop.is_set()
        assert not engine.onboard_preflight.ensure({"id": "UAV-test"}, "run-other")
        assert engine.onboard_preflight.snapshot() is None
        assert not engine.onboard_preflight.blocked
        engine.load_scenario(get_scenario("maritime-convoy-air-defense"))
        assert engine.onboard_preflight.enabled
    finally:
        previous.close()
        engine.onboard_preflight.close()


def test_maritime_preflight_is_enabled_after_restart_without_environment_flag(monkeypatch):
    monkeypatch.setenv("AMOS_ONBOARD_RECOVERY_DEMO", "0")
    engine = SimEngine()
    try:
        engine.load_scenario(get_scenario("maritime-convoy-air-defense"))
        assert engine.onboard_preflight.enabled
        engine.load_scenario(get_scenario("coastal-joint-recon-strike"))
        assert not engine.onboard_preflight.enabled
    finally:
        engine.onboard_preflight.close()


def test_automatic_recovery_waits_for_explicit_continue():
    recovery = OnboardPreflight(enabled=True, auto_delay=.005, stage_delay=.005)
    try:
        recovery.ensure({"id": "UAV-auto"}, "run")
        wait_until(lambda: recovery.snapshot()["state"] == "recovered")
        recovery._thread.join(timeout=.06)
        assert recovery._thread.is_alive()
        assert recovery.blocked and not recovery.snapshot()["released"]
        snapshot = recovery.snapshot()
        recovery.action("continue", run_id="run", recovery_id=snapshot["id"])
        assert recovery.snapshot()["released"]
        assert [event["state"] for event in recovery.snapshot()["events"]] == [
            "detected", "isolating", "restoring", "verifying", "recovered", "recovered"]
    finally:
        recovery.close()


def test_checkpoint_mismatch_never_unlocks_flight():
    class BrokenStandby(SimulatedOnboardAgent):
        def restore(self, checkpoint):
            self.checkpoint = {"wrong": "state"}

    recovery = OnboardPreflight(enabled=True, auto_delay=0, stage_delay=.005, standby_factory=BrokenStandby)
    try:
        recovery.ensure({"id": "UAV-broken"}, "run")
        wait_until(lambda: recovery.snapshot()["state"] == "failed")
        assert recovery.blocked
        assert "校验失败" in recovery.snapshot()["error"]
    finally:
        recovery.close()


def test_recovery_api_rejects_stale_run_and_early_continue(monkeypatch):
    from flask import Flask, Blueprint
    from amos_platform.api.routes import sim_routes
    engine = SimEngine()
    engine.clock["run_id"] = "run-api"
    engine.onboard_preflight = OnboardPreflight(enabled=True, auto_delay=20)
    engine.onboard_preflight.ensure({"id": "UAV-api"}, "run-api")
    monkeypatch.setattr(sim_routes, "get_engine", lambda: engine)
    app = Flask(__name__)
    bp = Blueprint("preflight-test", __name__)
    sim_routes.register_sim_routes(bp)
    app.register_blueprint(bp)
    client = app.test_client()
    try:
        state = client.get("/api/v1/sim/onboard-recovery").get_json()["data"]
        assert state["onboard_recovery"]["blocked"]
        body = {"run_id": "old", "recovery_id": state["onboard_recovery"]["id"], "action": "recover"}
        assert client.post("/api/v1/sim/onboard-recovery", json=body).status_code == 409
        body.update(run_id="run-api", action="continue")
        assert client.post("/api/v1/sim/onboard-recovery", json=body).status_code == 409
    finally:
        engine.onboard_preflight.close()


def test_director_cannot_advance_while_preflight_is_locked():
    from types import SimpleNamespace
    from amos_platform.simulation.director import DirectorService, DirectorError
    engine = SimEngine()
    engine.onboard_preflight = OnboardPreflight(enabled=True, auto_delay=20)
    engine.onboard_preflight.ensure({"id": "UAV-director"}, "run")
    director = DirectorService(SimpleNamespace(get_engine=lambda: engine))
    try:
        with pytest.raises(DirectorError, match="机载 Agent"):
            director._ensure_checkpoint_can_advance()
    finally:
        engine.onboard_preflight.close()
