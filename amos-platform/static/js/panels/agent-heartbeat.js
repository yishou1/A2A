/* Display current registry and heartbeat observations. */
(function () {
  var roles = {
    tactical_intelligence: "A1 · 感知与认知", track_threat: "A2 · 航迹与评估",
    task_scheduling: "A3 · 任务调度", resource_allocation: "A3 · 资源分配",
    decision_planning: "A4 · 方案规划", compliance_authorization: "A5 · 合规与授权",
    simulation_execution: "A6 · 执行控制", closed_loop: "A6 · 闭环评估"
  };
  var baseRoles = Object.keys(roles).filter(function (role) { return role !== "resource_allocation"; });
  var snapshot, seen = new Map(), lastBeats = new Map();
  var busy = false, failure = false, root;

  function escape(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (c) {
      return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c];
    });
  }
  function validNumber(value) { return typeof value === "number" && Number.isFinite(value); }
  function markup(row) {
    return '<div class="agent-heartbeat-route" data-health="' + row.health + '">' +
      '<span class="agent-heartbeat-link' + (row.pulse ? ' agent-heartbeat-pulse' : '') + '" aria-hidden="true"><i></i></span>' +
      '<div class="agent-heartbeat-node"><div class="agent-heartbeat-identity"><b>' + escape(row.label) + '</b>' +
      (row.instance ? '<small>' + escape(row.instance) + '</small>' : '') + '</div>' +
      '<span class="agent-heartbeat-status"><i aria-hidden="true"></i>' + escape(row.status) + '</span>' +
      (row.note ? '<small class="agent-heartbeat-note">' + escape(row.note) + '</small>' : '') + '</div></div>';
  }
  function discoveryFromHealth(data) {
    var upstream = data && data.upstream || {};
    if (data && data.transport === "gateway") {
      var manager = upstream.dependencies && upstream.dependencies.commander;
      return manager && manager.details && manager.details.discovery;
    }
    return upstream.discovery;
  }
  function remember(instances) {
    instances.forEach(function (row) {
      if (row && row.instance_key && row.role) seen.set(row.instance_key, row);
    });
  }
  function liveStatus(row, status, checkedAt, pulseEnabled) {
    var view = {label: roles[row.role] || row.role, instance:row.instance_key, health:"unknown", status:"状态未知"};
    if (status === "unknown") return view;
    if (status === "missing") { view.status = "本次未发现"; return view; }
    if (!row.registry_healthy) { view.health = "down"; view.status = "注册中心标记异常"; return view; }
    view.health = "ok"; view.status = "注册在线";
    var age = checkedAt / 1000 - row.heartbeat_ts;
    if (!validNumber(row.heartbeat_ts) || !Number.isFinite(age) || age < -5 || age > 20) {
      view.note = "心跳时间未同步";
      return view;
    }
    view.note = (row.heartbeat_source === "agent_health" ? "最近成功心跳 " : "最近心跳 ") +
      new Date(row.heartbeat_ts * 1000).toLocaleTimeString("zh-CN", {hour12:false});
    if (pulseEnabled && row.heartbeat_ts > (lastBeats.get(row.instance_key) || 0)) {
      view.pulse = true;
      lastBeats.set(row.instance_key, row.heartbeat_ts);
    }
    return view;
  }
  function renderLive(pulseEnabled) {
    var usable = !failure && snapshot && snapshot.status === "ok" && validNumber(snapshot.age_sec) &&
      snapshot.age_sec <= 20 && Array.isArray(snapshot.instances);
    var current = new Map((usable ? snapshot.instances : []).filter(function (row) {
      return row && row.instance_key && row.role;
    }).map(function (row) { return [row.instance_key, row]; }));
    var checkedAt = usable ? Date.parse(snapshot.checked_at) : NaN;
    var all = Array.from(seen.values());
    var displayRoles = baseRoles.concat(Object.keys(roles).filter(function (role) {
      return !baseRoles.includes(role) && all.some(function (row) { return row.role === role; });
    }));
    var unknownRoles = all.map(function (row) { return row.role; }).filter(function (role) { return !roles[role]; });
    var rows = Array.from(new Set(displayRoles.concat(unknownRoles))).reduce(function (result, role) {
      var matches = all.filter(function (row) { return row.role === role; });
      if (!matches.length) matches = [{role:role}];
      return result.concat(matches.map(function (row) {
        var active = current.get(row.instance_key);
        return liveStatus(active || row, usable ? (active ? "current" : "missing") : "unknown", checkedAt, pulseEnabled);
      }));
    }, []);
    root.querySelector('[data-heartbeat-peers]').innerHTML = rows.map(markup).join("");
    root.querySelector('[data-heartbeat-source]').textContent = usable ?
      '实时监测 · 发现 ' + current.size + ' 个实例' : '实时监测 · 等待有效注册快照';
    root.querySelector('[data-heartbeat-message]').textContent = failure ? '读取注册状态失败，当前状态未知。' :
      usable ? '绿灯表示注册中心确认在线。收到新的心跳时间时，链路会亮一次。' : '注册快照暂不可用，链路状态待确认。';
  }
  function visible() {
    var panel = root.closest('[data-workspace-panel="agents"]');
    return !document.hidden && panel && !panel.hidden;
  }
  async function refresh() {
    if (busy || !visible()) return;
    busy = true;
    var abort = new AbortController();
    var deadline = setTimeout(function () { abort.abort(); }, 4500);
    try {
      var response = await fetch('/api/v1/a2a/backend/health', {cache:"no-store", signal:abort.signal});
      if (!response.ok) throw Error("Health unavailable");
      var body = await response.json();
      snapshot = discoveryFromHealth(body.data);
      if (snapshot && snapshot.status === "ok" && Array.isArray(snapshot.instances) &&
          validNumber(snapshot.age_sec) && snapshot.age_sec <= 20) remember(snapshot.instances);
      failure = false;
    } catch (error) { failure = true; }
    finally { clearTimeout(deadline); busy = false; renderLive(true); }
  }

  document.addEventListener('DOMContentLoaded', function () {
    root = document.getElementById('agent-heartbeat');
    if (!root) return;
    var tab = document.querySelector('[data-workspace-tab="agents"]');
    if (tab) tab.addEventListener('click', function () { setTimeout(refresh, 0); });
    document.addEventListener('visibilitychange', refresh);
    renderLive(false); setTimeout(refresh, 0); setInterval(refresh, 3000);
  });
})();
