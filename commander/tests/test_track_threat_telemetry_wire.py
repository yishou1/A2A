import json
import pytest
from track_threat_agent.app.nacos_register import _wire_metadata


def test_compact_registration_retains_real_telemetry_before_optional_descriptions():
    metadata = {'agent_id':'A2','role':'track_threat','status':'idle','skill_ids':'trajectory_tracking,threat_ranking',
                'active_tasks':'0','max_concurrent_tasks':'1','available_task_slots':'1',
                'lease_workflow_id':'workflow-1','lease_work_item':'tracking','circuit_state':'closed'}
    metadata.update({f'optional_endpoint_{i}':'x'*300 for i in range(10)})
    telemetry = {'resource_cpu_percent':'15.2','resource_memory_percent':'56.1','resource_gpu_available':'false',
                 'quality_success_rate':'0.98','quality_avg_latency_ms':'1200','quality_tasks_completed':'49','quality_tasks_failed':'1'}
    metadata.update(telemetry)
    wire = _wire_metadata(metadata)
    assert len(json.dumps(wire,ensure_ascii=True)) <= 1000
    assert all(wire[key]==value for key,value in telemetry.items())
    assert wire['lease_work_item']=='tracking'
    assert wire['circuit_state']=='closed'


def test_telemetry_does_not_displace_oversized_required_lease_contract():
    with pytest.raises(ValueError):
        _wire_metadata({'agent_id':'A2','role':'track_threat','lease_work_item':'x'*1200,'resource_cpu_percent':'5'})
