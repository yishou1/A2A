const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function payload(run='run-1') {
  return {run_id:run, status:'final', total_score:92, max_score:100, run_finished:true, note:'规则评分', rule_version:'v1',
    dimensions:[{id:'objectives',name:'目标',score:32,max_score:40,deduction:8,reason:'4/5 已完成 <目标>',formula:'40 × 4 / 5',evidence:['任务证据']}],
    agents:[{agent_id:'A1',name:'感知 Agent'},{agent_id:'A6',name:'评估 Agent'}],
    agent_selections:[{agent_id:'A1',workflow_id:'wf-1',work_item:'identify',selected_at:'now',selected_instance:'one',policy:'score_descending',candidates:[
      {instance_key:'one',score:80.4,accepted:true,selected:true,components:{resource_score:24,capacity_score:10,assumed_fields:['feedback_history'],feedback:{attempts:0,successes:0}}},
      {instance_key:'two',score:52.5,accepted:true,selected:false,components:{resource_score:18,capacity_score:5}},
    ]}]};
}
function harness(fetcher) {
  const element={innerHTML:'',handlers:{},addEventListener(type,fn){this.handlers[type]=fn;}};
  const handlers={}; let fail=false;
  const context={window:{},document:{hidden:false,getElementById(){return element;},querySelector(){return {hidden:false};},addEventListener(type,fn){handlers[type]=fn;}},
    setInterval(){},fetch:fetcher||async function(url){if(fail) throw Error('offline');return {ok:true,json:async()=>({data:payload(url.includes('run-2')?'run-2':'run-1')})};}};
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname,'../static/js/panels/run-scores.js'),'utf8'),context);
  const api=context.window.PlatformRunScores; api.init();
  return {element,api,fail(){fail=true;},click(selector,dataset){element.handlers.click({target:{closest(s){return s===selector?{dataset}:null;}}});},
    change(selector,value){element.handlers.change({target:{value,matches(s){return s===selector;}}});}};
}
const tick=()=>new Promise(setImmediate);

test('score panel separates task score from dispatch score and shows evidence and assumed inputs',async()=>{
  const h=harness(); h.api.syncRun('run-1'); await tick();
  assert.match(h.element.innerHTML,/92/);
  assert.match(h.element.innerHTML,/扣 8 分/);
  assert.match(h.element.innerHTML,/4\/5 已完成 &lt;目标&gt;/);
  assert.match(h.element.innerHTML,/80\.4/);
  assert.match(h.element.innerHTML,/查看对应证据/);
  assert.match(h.element.innerHTML,/历史反馈（尚无调用样本）：使用默认值，非本次实测/);
  assert.match(h.element.innerHTML,/上报成功率：未记录/);
  assert.match(h.element.innerHTML,/上报平均延迟：未记录/);
  assert.doesNotMatch(h.element.innerHTML,/模拟展示/);
  assert.doesNotMatch(h.element.innerHTML,/分数反映选择当时的状态/);
  assert.doesNotMatch(h.element.innerHTML,/选择理由|未选择原因|默认值与样本说明|演示规则评分；缺失证据|不按已评项目/);
  h.click('[data-score-candidate]',{scoreCandidate:'1'});
  assert.match(h.element.innerHTML,/two · 得分依据/);
  assert.match(h.element.innerHTML,/查看对应证据/);
  h.click('[data-score-agent]',{scoreAgent:'A6'});
  assert.match(h.element.innerHTML,/本轮尚无选择评分记录/);
  assert.doesNotMatch(h.element.innerHTML,/one · 得分依据/);
});

test('missing reported quality displays the recorded execution feedback values',async()=>{
  const data=payload();
  data.agent_selections[0].candidates[0].components.feedback={attempts:10,successes:9,avg_latency_ms:1250.5};
  const h=harness(async()=>({ok:true,json:async()=>({data})}));
  h.api.syncRun('run-1');await tick();
  assert.match(h.element.innerHTML,/上报成功率：90\.0%<\/li>/);
  assert.match(h.element.innerHTML,/上报平均延迟：1250\.5 毫秒<\/li>/);
  assert.doesNotMatch(h.element.innerHTML,/模拟展示/);
});

test('reported quality uses real measurements when supplied and never changes dispatch scores',async()=>{
  const data=payload();
  const selected=data.agent_selections[0].candidates[0];
  selected.components.inputs={quality_success_rate:0.965,quality_avg_latency_ms:1732.5};
  const original=JSON.stringify(data);
  const h=harness(async()=>({ok:true,json:async()=>({data})}));
  h.api.syncRun('run-1');await tick();
  assert.match(h.element.innerHTML,/上报成功率：96\.5%<\/li>/);
  assert.match(h.element.innerHTML,/上报平均延迟：1732\.5 毫秒<\/li>/);
  assert.doesNotMatch(h.element.innerHTML,/模拟展示/);
  assert.match(h.element.innerHTML,/80\.4/);
  assert.equal(JSON.stringify(data),original);
});

test('the comparison ranks eligible candidates while preserving actual selection and evidence links', async()=>{
  const data = payload();
  const record = data.agent_selections[0];
  const [selected, runner] = record.candidates;
  selected.score = 52.5;
  selected.components.inputs = {cpu_percent:31,memory_percent:52,available_task_slots:1,max_concurrent_tasks:2};
  runner.score = 80.4;
  runner.components.inputs = {cpu_percent:10,memory_percent:20,available_task_slots:3,max_concurrent_tasks:4};
  runner.components.assumed_fields = ['resource_memory_percent'];
  record.candidates.unshift({instance_key:'skipped',score:99,accepted:true,skipped:true});
  record.candidates.push({instance_key:'tied',score:80.4,accepted:true},{instance_key:'rejected',score:null,accepted:false});
  const h = harness(async()=>({ok:true,json:async()=>({data})}));
  h.api.syncRun('run-1'); await tick();
  const table = h.element.innerHTML.match(/<tbody>(.*?)<\/tbody>/)[1];
  assert.deepEqual([...table.matchAll(/<tr[^>]*><td>(.*?)<\/td><td><button[^>]*>(.*?)<\/button>/g)].map(row=>row.slice(1)), [
    ['1','two'], ['1','tied'], ['3','one'], ['—','skipped'], ['—','rejected'],
  ]);
  assert.match(table,/10% \/ 20%\* \/ —<\/td><td>3 \/ 4/);
  assert.match(table,/31% \/ 52% \/ —<\/td><td>1 \/ 2<\/td><td><span class="run-score-selected">已选择/);
  assert.match(h.element.innerHTML,/可排名 3 \/ 5 个候选/);
  assert.match(h.element.innerHTML,/one · 得分依据/);
  h.click('[data-score-candidate]',{scoreCandidate:'2'});
  assert.match(h.element.innerHTML,/two · 得分依据/);
  assert.match(h.element.innerHTML,/内存占用：使用默认值/);
  assert.equal(record.candidates[0].instance_key,'skipped');
});

test('A1-A6 records render read-only same-role comparison candidates', async()=>{
  const data = payload();
  const record = data.agent_selections[0];
  record.comparison_candidates = [
    {...record.candidates[0], instance_key:'127.0.0.1:10200', comparison_label:'当前实例', comparison_only:false},
    {...record.candidates[0], instance_key:'one · 候选实例-02', score:74.4, selected:false, comparison_label:'候选实例-02', comparison_only:true},
    {...record.candidates[0], instance_key:'one · 候选实例-03', score:68.2, selected:false, comparison_label:'候选实例-03', comparison_only:true}
  ];
  const h = harness(async()=>({ok:true,json:async()=>({data})}));
  h.api.syncRun('run-1'); await tick();
  assert.match(h.element.innerHTML,/可排名 3 \/ 3 个候选/);
  assert.doesNotMatch(h.element.innerHTML,/同角色实例只读排名/);
  assert.doesNotMatch(h.element.innerHTML,/127\.0\.0\.1:10200/);
  assert.match(h.element.innerHTML,/候选实例-02/);
  assert.match(h.element.innerHTML,/当前实例/);
});

test('network failure removes stale scores and resetting clears prior run immediately',async()=>{
  const h=harness(); h.api.syncRun('run-1');await tick();h.fail();await h.api.refresh();
  assert.match(h.element.innerHTML,/读取失败/);
  assert.doesNotMatch(h.element.innerHTML,/80\.4|run-score-number">92/);
  h.api.syncRun('run-2');
  assert.doesNotMatch(h.element.innerHTML,/80\.4|run-score-number">92/);
});

test('an independent task uses the regular ranking table and does not replace the business run', async()=>{
  const sample = payload('dispatch-sample');
  sample.kind = 'dispatch_diagnostic';
  sample.dimensions = [];
  sample.agents = [{agent_id:'D1',name:'数据处理 Agent'}];
  sample.agent_selections[0].agent_id = 'D1';
  sample.agent_selections[0].role = 'sample_data_processing';
  sample.agent_selections[0].candidates[0].execution_status = 'completed';
  const runs = [{run_id:sample.run_id,scenario_name:'多实例调度',mode:'dispatch_diagnostic',workflow_count:1,final_status:'completed'}];
  const h = harness(async url=>({ok:true,json:async()=>({data:url.includes('?limit=') ? {runs} : url.endsWith(sample.run_id) ?
    {run_id:sample.run_id,mode:'dispatch_diagnostic',scores:sample} : payload()})}));
  h.api.syncRun('run-1','ready'); await tick();
  assert.equal(h.api.getSelectedRunId(),'run-1');
  assert.doesNotMatch(h.element.innerHTML,/查看双实例验证/);
  h.change('[data-score-run]',sample.run_id); await tick();
  assert.match(h.element.innerHTML,/独立任务 · 样例数据处理/);
  assert.match(h.element.innerHTML,/可排名 2 \/ 2 个候选/);
  assert.match(h.element.innerHTML,/已选择 · 已完成/);
  assert.match(h.element.innerHTML,/one · 得分依据/);
  assert.doesNotMatch(h.element.innerHTML,/任务综合评分/);
  h.click('[data-score-candidate]',{scoreCandidate:'1'});
  assert.match(h.element.innerHTML,/two · 得分依据/);
  h.change('[data-score-run]','run-1'); await tick();
  assert.match(h.element.innerHTML,/任务综合评分/);
});

test('repeated role dispatches remain distinct and are labeled by phase and activity',async()=>{
  const data=payload();
  data.agents.push({agent_id:'A2',name:'跟踪 Agent'});
  data.agent_selections[0].role='tactical_intelligence';
  for(const [workflow,work,time] of [['wf-1','tracking','01'],['wf-2','tracking','02'],['wf-2','threatassessment','03']]){
    data.agent_selections.push({...data.agent_selections[0],agent_id:'A2',role:'track_threat',workflow_id:workflow,work_item:work,selected_at:time});
  }
  const h=harness(async()=>({ok:true,json:async()=>({data})}));
  h.api.syncRun('run-1');await tick();
  h.click('[data-score-agent]',{scoreAgent:'A2'});
  assert.equal((h.element.innerHTML.match(/<option /g)||[]).length,3);
  assert.match(h.element.innerHTML,/观察识别 · 航迹更新（任务 1）/);
  assert.match(h.element.innerHTML,/航迹研判 · 航迹更新（任务 2）/);
  assert.match(h.element.innerHTML,/航迹研判 · 威胁排序（任务 2）/);
  assert.doesNotMatch(h.element.innerHTML,/第 3 次/);
});

test('late response from a previous run is discarded and current run is fetched',async()=>{
  let resolveOld;
  const h=harness(async url=>{if(url.includes('run-1'))return await new Promise(resolve=>resolveOld=resolve);return {ok:true,json:async()=>({data:{...payload('run-2'),total_score:60,agent_selections:[]}})};});
  h.api.syncRun('run-1');h.api.syncRun('run-2');
  resolveOld({ok:true,json:async()=>({data:payload('run-1')})});await tick();await tick();
  assert.match(h.element.innerHTML,/run-score-number">60/);
  assert.doesNotMatch(h.element.innerHTML,/80\.4|run-score-number">92/);
});

test('completed historical evaluation can be reviewed without mixing a new active run',async()=>{
  const h=harness(async url=>({ok:true,json:async()=>({data:url.includes('?limit=')?{runs:[{run_id:'run-old',scenario_name:'已完成场景',workflow_count:5,final_status:'completed'}]}:payload(url.includes('run-old')?'run-old':'run-1')})}));
  h.api.syncRun('run-1','ready');await tick();await tick();
  assert.equal(h.api.getSelectedRunId(),'run-old');
  assert.match(h.element.innerHTML,/历史轮次 · run-old/);
  h.api.syncRun('run-1','ready');
  assert.equal(h.api.getSelectedRunId(),'run-old');
  h.api.syncRun('run-1','running');await tick();
  assert.equal(h.api.getSelectedRunId(),'run-1');
  assert.match(h.element.innerHTML,/当前轮次 · run-1/);
});
