const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

test('preflight modal follows server state, escapes evidence, and cannot dismiss a locked flight', async () => {
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, {textContent: '', innerHTML: '', dataset: {}, open: false,
      handlers: {}, addEventListener(type, handler) {this.handlers[type] = handler;},
      showModal() {this.open = true;}, close() {this.open = false;}});
    return elements.get(id);
  };
  const calls = [], timers = [], notifications = [];
  let pollResult = null;
  const context = {window: {}, document: {getElementById: element, dispatchEvent(event) {notifications.push(event.type);}},
    CustomEvent: function (type) {this.type = type;}, setInterval(fn) {timers.push(fn); return timers.length;}, clearInterval() {},
    fetch: async (url, options) => {
      if (!options) return {ok: true, json: async () => ({data: pollResult})};
      const body = JSON.parse(options.body);
      calls.push(body);
      return {ok: true, json: async () => ({data: {...record,
        state: body.action === 'continue' ? 'recovered' : 'isolating', released: body.action === 'continue'}})};
    }};
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../static/js/panels/onboard-recovery.js'), 'utf8'), context);
  const ui = context.window.PlatformOnboardRecovery;
  const record = {id: 'recovery', run_id: 'run', asset_id: 'UAV-1', asset_label: '补充侦察无人机',
    primary_agent: 'primary', state: 'detected', blocked: true, released: false, auto_recover_in_sec: 4,
    events: [{at: 'now', label: '<script>bad</script>'}]};
  ui.render({clock: {run_id: 'run'}, onboard_recovery: record});
  assert.equal(element('onboard-recovery-dialog').open, true);
  assert.match(element('onboard-recovery-countdown').textContent, /4 秒后/);
  assert.doesNotMatch(element('onboard-recovery-events').innerHTML, /<script>/);
  let prevented = false;
  element('onboard-recovery-dialog').handlers.cancel({preventDefault() {prevented = true;}});
  assert.equal(prevented, true);
  await element('onboard-recovery-action').handlers.click.call(element('onboard-recovery-action'));
  assert.equal(calls[0].action, 'recover');
  assert.equal(calls[0].recovery_id, 'recovery');
  ui.render({onboard_recovery: {...record, state: 'recovered'}});
  assert.equal(element('onboard-recovery-dialog').open, true, 'success animation must not unlock flight');
  assert.equal(element('onboard-recovery-action').textContent, '继续');
  assert.doesNotMatch(element('onboard-recovery-message').textContent, /演示保持暂停/);
  assert.doesNotMatch(element('onboard-recovery-countdown').textContent, /后台演示保持暂停/);
  assert.match(element('onboard-recovery-countdown').textContent, /等待您点击继续/);
  pollResult = {run_id: 'run', onboard_recovery: {...record, state: 'recovered', released: false}};
  await timers[0](); // Polling continues even when the main simulation clock is paused.
  assert.equal(element('onboard-recovery-dialog').open, true, 'polls cannot automatically dismiss success');
  await element('onboard-recovery-action').handlers.click.call(element('onboard-recovery-action'));
  assert.equal(calls[1].action, 'continue');
  assert.equal(element('onboard-recovery-dialog').open, false);
  assert.deepEqual(notifications, ['amos:onboard-release']);
  assert.equal(element('onboard-recovery-record').hidden, false);
  ui.render({clock: {run_id: 'other'}, onboard_recovery: record});
  assert.equal(element('onboard-recovery-record').hidden, true);
});

test('legacy inspector recovery panel is removed and preflight uses shared dialog classes', () => {
  const template = fs.readFileSync(path.resolve(__dirname, '../templates/dashboard.html'), 'utf8');
  assert.doesNotMatch(template, /id="wf-agent-recovery"/);
  assert.doesNotMatch(template, /href="\/static\/css\/agent-recovery.css/);
  assert.match(template, /class="onboard-recovery-dialog authorization-panel"/);
  assert.match(template, /id="onboard-recovery-action" class="btn btn-primary"/);
});
