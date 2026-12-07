const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const code = fs.readFileSync(path.join(__dirname, '../static/js/panels/agent-heartbeat.js'), 'utf8');

function element() {
  const children = new Map();
  return {textContent:'', innerHTML:'', hidden:false, events:{}, dataset:{}, attributes:{},
    querySelector(selector) {
      if (!children.has(selector)) children.set(selector, element());
      return children.get(selector);
    },
    addEventListener(type, handler) { this.events[type] = handler; },
    setAttribute(name,value) { this.attributes[name] = value; }};
}

function harness(discovery) {
  const root = element(), tab = element(), panel = element();
  root.closest = () => panel;
  const handlers = {}, timers = new Map();
  let interval, nextId = 0, fetches = 0;
  vm.runInNewContext(code,{AbortController,
    document:{hidden:false, getElementById:()=>root, querySelector:()=>tab,
      addEventListener(type,fn) { handlers[type] = fn; }},
    fetch:async () => {
      fetches++;
      return {ok:true,json:async()=>({data:{transport:'gateway',upstream:{dependencies:{commander:{details:{discovery}}}}}})};
    },
    setTimeout(fn,delay) { const id = ++nextId; timers.set(id,{fn,delay}); return id; },
    clearTimeout(id) { timers.delete(id); },
    setInterval(fn) { interval = fn; }});
  handlers.DOMContentLoaded();
  return {root,panel, fetches:()=>fetches, refresh:()=>interval(),
    step(delay) {
      const entry = [...timers].find(([,timer])=>timer.delay===delay);
      assert.ok(entry, `No timer for ${delay}`);
      timers.delete(entry[0]);
      return entry[1].fn();
    }};
}

test('only fresh registry snapshots show online and only advancing heartbeat times animate', async () => {
  const checkedAt = '2026-12-07T03:10:00Z';
  const recent = Date.parse(checkedAt) / 1000 - 2;
  const discovery = {status:'ok',checked_at:checkedAt,age_sec:0,instances:[
    {role:'tactical_intelligence',instance_key:'agent-a1',registry_healthy:true,heartbeat_ts:recent},
    {role:'track_threat',instance_key:'agent-a2',registry_healthy:true,heartbeat_ts:recent-150},
    {role:'closed_loop',instance_key:'agent-a6',registry_healthy:false,heartbeat_ts:recent},
  ]};
  const h = harness(discovery);
  h.panel.hidden = true;
  await h.step(0);
  assert.equal(h.fetches(),0);
  h.panel.hidden = false;
  await h.refresh();
  const peers = h.root.querySelector('[data-heartbeat-peers]');
  assert.match(peers.innerHTML,/agent-a1/);
  assert.match(peers.innerHTML,/心跳时间未同步/);
  assert.match(peers.innerHTML,/注册中心标记异常/);
  assert.equal((peers.innerHTML.match(/agent-heartbeat-pulse/g)||[]).length,1);
  await h.refresh();
  assert.doesNotMatch(peers.innerHTML,/agent-heartbeat-pulse/);
  discovery.instances = discovery.instances.slice(0,1);
  await h.refresh();
  assert.match(peers.innerHTML,/agent-a2.*本次未发现/);
  discovery.age_sec = 35;
  await h.refresh();
  assert.doesNotMatch(peers.innerHTML,/注册在线/);
  assert.match(peers.innerHTML,/状态未知/);
});

