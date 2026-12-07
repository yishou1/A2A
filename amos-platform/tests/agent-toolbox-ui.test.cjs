const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function harness() {
  const element = {innerHTML: '', handlers: {}, addEventListener(type, fn) {this.handlers[type] = fn;}};
  const events = {}, timers = [];
  let failed = false;
  const payload = {execution_gateway_ready: true, agents: [
    {agent_id: 'A1', name: 'Perception Agent', backend_roles: ['tactical_intelligence'], responsibilities: [],
      algorithms: Array.from({length: 12}, (_, i) => ({algorithm_id: i ? 'a1-' + i : 'shared', name: 'A1 tool ' + i, callable: true, binding: 'shared'}))},
    {agent_id: 'A3', name: 'Scheduling Agent', backend_roles: ['task_scheduling'], responsibilities: [],
      algorithms: Array.from({length: 10}, (_, i) => ({algorithm_id: i ? 'a3-' + i : 'shared', name: 'A3 tool ' + i, callable: true, binding: 'shared'}))},
  ]};
  const context = {window: {}, document: {getElementById() {return element;}, activeElement: null, hidden: false,
    addEventListener(type, fn) {events[type] = fn;}},
    sessionStorage: {getItem() {return null;}, setItem() {}},
    setInterval(fn) {timers.push(fn);},
    fetch: async () => {if (failed) throw new Error('offline'); return {ok: true, json: async () => ({data: payload})};}};
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../static/js/panels/agent-toolbox.js'), 'utf8'), context);
  function chooseAgent(id) {
    element.handlers.click({target: {closest(selector) {return selector === '[data-toolbox-agent]' ? {dataset: {toolboxAgent: id}} : null;}}});
  }
  return {element, payload, events, timers, api: context.window.PlatformAgentToolbox, chooseAgent, fail() {failed = true;}};
}

function view({run = 'run-1', role = 'task_scheduling', current = true, observed = true, mode = 'python_http_service'} = {}) {
  return {workflow_id: 'workflow-1', run: {run_id: run, current}, activity_details: {
    step: {agent_call: {role}, algorithms: [{algorithm_id: 'shared', runtime_observed: observed,
      invocations: [{request_id: 'request-1', execution_mode: mode}]}]},
  }};
}

test('toolbox shows all bindings and availability while keeping workflow usage hidden', async () => {
  const h = harness();
  h.api.init();
  await new Promise(setImmediate);
  assert.equal((h.element.innerHTML.match(/data-toolbox-algorithm=/g) || []).length, 12);
  assert.match(h.element.innerHTML, /当前可调用<\/small><b>12/);
  h.api.syncRun('run-1');
  assert.doesNotMatch(h.element.innerHTML, /本轮|等待任务运行|toolbox-detail-note|已连接共享调用入口|不设 8 项上限/);
  h.api.observe(view());
  assert.doesNotMatch(h.element.innerHTML, /本轮|等待任务运行/);
  h.chooseAgent('A3');
  assert.equal((h.element.innerHTML.match(/data-toolbox-algorithm=/g) || []).length, 10);
  assert.match(h.element.innerHTML, /当前可调用<\/small><b>10/);
  h.api.observe(view());
  h.api.observe({...view(), activity_details: {}});
  assert.doesNotMatch(h.element.innerHTML, /本轮|等待任务运行/);
  h.api.syncRun('run-2');
  h.api.observe(view());
  h.api.observe(view({run: 'run-2', current: false}));
  h.api.observe(view({run: 'run-2', mode: 'mock'}));
  h.api.observe(view({run: 'run-2', observed: false}));
  const mockView = view({run: 'run-2'});
  mockView.activity_details.step.algorithms[0].execution_mode = 'mock';
  h.api.observe(mockView);
  assert.doesNotMatch(h.element.innerHTML, /本轮|等待任务运行|toolbox-detail-note/);
});

test('failed availability refresh never retains a healthy callable count', async () => {
  const h = harness();
  h.api.init();
  await new Promise(setImmediate);
  h.fail();
  await h.api.refresh();
  assert.match(h.element.innerHTML, /当前可调用<\/small><b>—/);
  assert.match(h.element.innerHTML, /状态未知/);
  assert.equal((h.element.innerHTML.match(/data-toolbox-algorithm=/g) || []).length, 12);
});
