from copy import deepcopy
from types import SimpleNamespace

import pytest

from amos_platform.runtime.scoring import rules, score_run
from amos_platform.runtime.quality_scoring import extract_quality_observations
from amos_platform.runtime.run_manifest import RunManifestStore
from test_run_scoring import completed_run, by_id


def quality_run():
    manifest = completed_run()
    manifest['quality_evaluation'] = {'rules': deepcopy(rules())}
    view = manifest['workflow_views'][0]
    view['quality_observations_collected'] = True
    view['quality_observations'] = [
        {'role':'tactical_intelligence','activity_id':'identify','perception_confidences':[0.9,0.98]},
        {'role':'track_threat','activity_id':'track','track_qualities':[0.9,0.92]},
        {'role':'decision_planning','activity_id':'plan','plans':[
            {'plan_id':'one','final_score':76.76,'base_score':99.32,'rule_adjustment':-22.56,'features':{'coverage':1}},
            {'plan_id':'two','final_score':66.61,'features':{}},
        ]},
    ]
    view['metrics'] = {'agent_call_failed':0,'retry_count':0}
    view['agent_selections'] = [
        {'agent_id':f'A{i}', 'work_item':f'work-{i}', 'candidates':[
            {'selected':True,'accepted':True,'components':{'resource_score':24,'capacity_score':10,
                'assumed_fields':['quality_success_rate'],'inputs':{'gpu_available':False}}}
        ]} for i in range(1,7)
    ]
    return manifest


def test_quality_score_uses_actual_model_quality_and_sums_weighted_dimensions():
    result=score_run(quality_run())
    assert result['schema_version']=='amos.run-scores.v2'
    assert result['total_score']==91.2
    assert by_id(result,'intelligence')['score']==18.5
    assert by_id(result,'planning')['score']==19.2
    assert by_id(result,'dispatch')['score']==8.5
    assert all(item['status']=='passed' for item in result['checks'])


def test_slower_role_response_loses_credit_even_when_under_old_120_second_cutoff():
    manifest=quality_run()
    manifest['workflow_views'][0]['scoring_observations'][1]['duration_ms']=30000
    result=score_run(manifest)
    assert by_id(result,'execution')['score']<15
    assert result['total_score']<91.2


def test_dispatch_averages_roles_equally_and_normalizes_hardware_limits():
    manifest=quality_run()
    choices=manifest['workflow_views'][0]['agent_selections']
    choices.extend(deepcopy(choices[:1])*5)
    gpu=choices[1]['candidates'][0]['components']
    gpu['resource_score']=32.5
    gpu['inputs']['gpu_available']=True
    assert by_id(score_run(manifest),'dispatch')['score']==8.5


@pytest.mark.parametrize('missing',['quality','latency','dispatch'])
def test_missing_evidence_is_pending_instead_of_fabricated(missing):
    manifest=quality_run()
    view=manifest['workflow_views'][0]
    if missing=='quality':
        view['quality_observations']=[]
    elif missing=='latency':
        view['scoring_observations'][0]['duration_ms']=None
    else:
        view['agent_selections'][0]['candidates'][0]['components']['assumed_fields'].append('resource_cpu_percent')
    result=score_run(manifest)
    assert result['total_score'] is None
    assert result['status']=='pending'


def test_mandatory_gate_failure_is_visible_even_with_high_quality():
    manifest=quality_run()
    manifest['scoring_evidence']['protected_ids']=['T1']
    result=score_run(manifest)
    assert result['verdict']=='failed'
    assert any(row['status']=='failed' for row in result['checks'])


def detail(role, output, **call):
    return {'a':{'status':'completed','agent_call':{'role':role,**call},'output_detail':{'__all__':{'value':output}}}}


def test_extractor_reads_output_and_rejects_mock_or_truncated_quality():
    assert extract_quality_observations(detail('tactical_intelligence',{'targets':[{'confidence':0.9}]}))[0]['perception_confidences']==[0.9]
    assert extract_quality_observations(detail('tactical_intelligence',{'targets':[{'confidence':0.9}]},is_mock=True))==[]
    assert extract_quality_observations(detail('tactical_intelligence',{'targets':[{'confidence':0.9},{'_truncated_count':10}]}))==[]
    assert extract_quality_observations(detail('decision_planning',{'rag_evidence':[{'score':0.99}]}))==[]
    assert extract_quality_observations(detail('track_threat',{'tracks':[{'confidence':0.99}]}))==[], 'detection confidence cannot replace track quality'


def test_versioned_reevaluation_preserves_original_score(tmp_path):
    manifest=completed_run()
    store=RunManifestStore(tmp_path/'runs.sqlite')
    store.begin_run({'run_id':'run-1'})
    store.record_scoring_evidence('run-1',manifest['scoring_evidence'])
    store.record_director_state('run-1',{'director_status':'completed','reached_checkpoints':manifest['director']['checkpoints']})
    store.record_workflow_view('run-1',manifest['workflow_views'][0])
    assert store.get('run-1')['scores']['total_score']==100
    store.activate_quality_evaluation('run-1',rules())
    store.activate_quality_evaluation('run-1',rules())
    result=store.get('run-1')
    assert len(result['score_history'])==1
    assert result['score_history'][0]['scores']['total_score']==100
    assert result['scores']['rule_version']=='demo-quality-v2'
    assert result['scores']['total_score'] is None
    assert result['scoring_evidence']['rules']['version']=='demo-rules-v1'
