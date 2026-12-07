const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {resolve} = require('node:path');
const vm = require('node:vm');

test('brief polls update recovery and activity tags without fetching full snapshots', async () => {
  const elements = new Map(), timers = new Map(), notices = [];
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      innerHTML: '', textContent: '', className: '', checked: true, hidden: true,
      style: {}, dataset: {}, classList: {add() {}, toggle() {}},
      addEventListener() {}, setAttribute() {},
    });
    return elements.get(id);
  }
  const context = {
    window: {}, document: {getElementById: element, querySelectorAll() {return [];},
      dispatchEvent(event) {if (event.type === 'amos:agent-recovery') notices.push(event.detail);}},
    sessionStorage: {getItem() {return null;}, setItem() {}, removeItem() {}},
    CustomEvent: function(type, options) {this.type = type; this.detail = options.detail;},
    setInterval(fn, delay) {timers.set(delay, fn); return delay;}, clearInterval() {},
  };
  vm.runInNewContext(readFileSync(resolve(__dirname, '../static/js/workflow/commander-workflow.js'), 'utf8'), context);
  let fullCount = 0;
  let recovery = {state: 'normal', current: true, episodes: []};
  const api = {
    getBackendHealth: async () => ({status: 'ok'}),
    getWorkflowBrief: async () => ({status: 'running', agent_recovery: recovery}),
    getWorkflowView: async () => {
      fullCount++;
      return {workflow_id: 'wf', status: 'running', terminal: false, agent_recovery: recovery,
        orchestration: {activities: [{activity_id: 'a', work_item: 'a', role: 'recon', status: 'running'}]}};
    },
  };
  context.window.PlatformWorkflow.init(api);
  context.window.PlatformWorkflow.track('wf');
  await new Promise(setImmediate);
  assert.equal(element('wf-agent-recovery').hidden, true);
  recovery = {state: 'executing', current: true, episodes: [{
    id: 'fault-1', work_item: 'a', state: 'executing', failed_agents: ['<script>bad</script>'],
    replacement_agent: 'backup', events: [{timestamp: 'now', label: '接管实例开始调用', agent: 'backup'}],
  }]};
  timers.get(2000)();
  await new Promise(setImmediate);
  assert.equal(fullCount, 1);
  assert.match(element('wf-agent-recovery').innerHTML, /备用实例执行中/);
  assert.doesNotMatch(element('wf-agent-recovery').innerHTML, /<script>/);
  assert.match(element('wf-activity-list').innerHTML, /agent-recovery-tag/);
  timers.get(2000)();
  await new Promise(setImmediate);
  assert.equal(notices.length, 1, 'repeat polls must not repeat notifications');
  recovery = {...recovery, state: 'recovered', episodes: [{...recovery.episodes[0], state: 'recovered', recovery_ms: 6000}]};
  timers.get(2000)();
  await new Promise(setImmediate);
  assert.match(element('wf-agent-recovery').innerHTML, /任务已恢复/);
  assert.match(element('wf-activity-list').innerHTML, /曾发生接管/);
  assert.equal(notices.length, 2);
  recovery = {...recovery, current: false};
  timers.get(2000)();
  await new Promise(setImmediate);
  assert.match(element('wf-agent-recovery').innerHTML, /上一轮任务记录/);
  assert.equal(notices.length, 2);
  context.window.PlatformWorkflow.reset();
  assert.equal(element('wf-agent-recovery').hidden, true);
});
