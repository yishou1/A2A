/* Shared algorithm capabilities and independently observed per-run usage. */
window.PlatformAgentToolbox = (function () {
  var payload = null;
  var selectedAgent = "A1";
  var selectedAlgorithms = {};
  var runId = null;
  var workflowUsage = {};
  var pendingViews = {};
  var initialized = false;
  var inFlight = false;
  var networkError = false;
  var renderSignature = null;
  function root() { return document.getElementById("agent-algorithm-toolbox"); }
  function escape(value) { return String(value == null ? "" : value).replace(/[&<>"']/g, function (char) {
    return ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[char];
  }); }
  function agents() { return payload && payload.agents || []; }
  function agentForRole(role) {
    return agents().find(function (agent) { return (agent.backend_roles || []).indexOf(String(role || "")) >= 0; });
  }
  function usedIds(agentId) {
    var ids = new Set();
    Object.keys(workflowUsage).forEach(function (workflow) {
      (workflowUsage[workflow][agentId] || []).forEach(function (id) { ids.add(id); });
    });
    return ids;
  }
  function availability(algorithm) {
    if (networkError) return "状态未知";
    if (algorithm.callable) return "可调用";
    if (algorithm.runtime_status === "unregistered") return "未注册";
    return algorithm.unavailable_reason || "服务未就绪";
  }
  function render() {
    var element = root();
    if (!element) return;
    if (!payload) {
      element.innerHTML = '<div class="empty-state">' + (networkError ? "工具箱状态读取失败，请刷新重试" : "正在读取 Agent 算法工具箱…") + '</div>';
      return;
    }
    var selected = agents().find(function (agent) { return agent.agent_id === selectedAgent; }) || agents()[0];
    if (!selected) { element.innerHTML = '<div class="empty-state">未配置 Agent 工具箱</div>'; return; }
    selectedAgent = selected.agent_id;
    var algorithms = selected.algorithms || [];
    var algorithm = algorithms.find(function (row) { return row.algorithm_id === selectedAlgorithms[selectedAgent]; }) || algorithms[0];
    if (algorithm) selectedAlgorithms[selectedAgent] = algorithm.algorithm_id;
    var callableCount = algorithms.filter(function (row) { return row.callable; }).length;
    var signature = JSON.stringify([payload, selectedAgent, selectedAlgorithms[selectedAgent], networkError]);
    if (signature === renderSignature) return;
    renderSignature = signature;
    var focus = document.activeElement;
    var focusAgent = focus && focus.dataset && focus.dataset.toolboxAgent;
    var focusAlgorithm = focus && focus.dataset && focus.dataset.toolboxAlgorithm;
    var sidebar = agents().map(function (agent) {
      var count = (agent.algorithms || []).length;
      var available = (agent.algorithms || []).filter(function (row) { return row.callable; }).length;
      return '<button class="toolbox-agent" type="button" data-toolbox-agent="' + escape(agent.agent_id) +
        '" aria-pressed="' + (agent.agent_id === selectedAgent) + '"><span class="toolbox-agent-id">' + escape(agent.agent_id) +
        '</span><span><b>' + escape(agent.name.replace(/ Agent$/, "")) + '</b><small>' + count + ' 项已绑定 · 可调用 ' +
        (networkError ? "—" : available) + ' 项</small></span></button>';
    }).join("");
    var cards = algorithms.map(function (row) {
      return '<button type="button" class="toolbox-algorithm" data-toolbox-algorithm="' + escape(row.algorithm_id) +
        '" aria-pressed="' + (algorithm && row.algorithm_id === algorithm.algorithm_id) + '"><span class="toolbox-card-head"><b>' +
        escape(row.name) + '</b><small>' + (row.primary ? "主用" : (row.binding === "workflow" ? "流程辅助" : "共享辅助")) +
        '</small></span><span class="toolbox-purpose">' + escape(row.purpose) + '</span><span class="toolbox-card-status"><span class="' +
        (row.callable && !networkError ? "toolbox-ready" : "toolbox-unavailable") + '">' + escape(availability(row)) +
        '</span></span></button>';
    }).join("");
    var detail = algorithm ? '<section class="toolbox-detail" aria-live="polite"><b>' + escape(algorithm.name) +
      '</b><code>' + escape(algorithm.algorithm_id) + '</code><p>' + escape(algorithm.purpose) + '</p><div><span>调用状态：' +
      escape(availability(algorithm)) + '</span><span>版本：' + escape(algorithm.version || "未注册") + '</span></div></section>' : '';
    var statusNote = networkError ? "实时状态读取失败，可调用数量暂不可确认。" :
      (payload.execution_gateway_ready ? "" : "共享调用入口未就绪，当前仅展示已绑定目录");
    element.innerHTML = '<div class="toolbox-layout"><nav class="toolbox-agents" aria-label="选择 Agent">' + sidebar +
      '</nav><div class="toolbox-main"><header class="toolbox-heading"><div><h3>' + escape(selected.agent_id + " · " + selected.name) +
      '</h3><p>' + escape((selected.responsibilities || []).join("、")) + '</p></div><button class="btn btn-sm" type="button" data-toolbox-refresh>刷新状态</button></header>' +
      '<div class="toolbox-metrics"><span><small>已绑定算法</small><b>' + algorithms.length + '</b></span><span><small>当前可调用</small><b>' +
      (networkError ? "—" : callableCount) + '</b></span></div>' +
      (statusNote ? '<p class="toolbox-state-note" role="status">' + statusNote + '</p>' : '') +
      '<div class="toolbox-algorithms">' + cards + '</div>' + detail + '</div></div>';
    if (element.querySelector) {
      var replacement = focusAgent ? element.querySelector('[data-toolbox-agent="' + focusAgent + '"]') :
        (focusAlgorithm ? element.querySelector('[data-toolbox-algorithm="' + focusAlgorithm + '"]') : null);
      if (replacement && replacement.focus) replacement.focus({preventScroll: true});
    }
  }
  function syncRun(id) {
    if (!id || id === runId) return;
    runId = String(id);
    workflowUsage = {};
    pendingViews = {};
    render();
  }
  function observe(view) {
    var viewRun = view && view.run && view.run.run_id;
    if (!runId || !view || !view.workflow_id || !viewRun || String(viewRun) !== runId || view.run.current === false) return;
    if (!payload) { pendingViews[String(view.workflow_id)] = view; return; }
    var usage = {};
    Object.keys(view.activity_details || {}).forEach(function (key) {
      var detail = view.activity_details[key] || {};
      var agent = agentForRole(detail.role || detail.agent_call && detail.agent_call.role);
      if (!agent) return;
      (detail.algorithms || []).forEach(function (row) {
        if (!row.runtime_observed || row.planned_for_activity || !row.algorithm_id) return;
        if (row.is_stub || row.is_mock || /stub|mock|simulated|simulation_only|demo_adapter/i.test(row.execution_mode || "")) return;
        var realCalls = (row.invocations || []).filter(function (invocation) {
          return !invocation.is_stub && !invocation.is_mock && !/stub|mock|simulated|simulation_only|demo_adapter/i.test(invocation.execution_mode || "");
        });
        if (!realCalls.length) return;
        var ids = usage[agent.agent_id] || (usage[agent.agent_id] = []);
        if (ids.indexOf(row.algorithm_id) < 0) ids.push(row.algorithm_id);
      });
    });
    var previous = workflowUsage[String(view.workflow_id)] || {};
    Object.keys(previous).forEach(function (agent) {
      var ids = usage[agent] || (usage[agent] = []);
      previous[agent].forEach(function (id) { if (ids.indexOf(id) < 0) ids.push(id); });
    });
    workflowUsage[String(view.workflow_id)] = usage;
    render();
  }
  async function refresh() {
    if (inFlight || !root()) return;
    inFlight = true;
    try {
      var response = await fetch("/api/v1/a2a/agent-toolboxes");
      var body = await response.json();
      if (!response.ok || !body.data || !Array.isArray(body.data.agents)) throw new Error("Toolbox unavailable");
      payload = body.data;
      networkError = false;
      var queued = pendingViews;
      pendingViews = {};
      Object.keys(queued).forEach(function (id) { observe(queued[id]); });
    } catch (error) { networkError = true; }
    finally { inFlight = false; render(); }
  }
  function init() {
    var element = root();
    if (!element || initialized) return;
    initialized = true;
    try { selectedAgent = sessionStorage.getItem("amos.toolbox.agent") || "A1"; } catch (error) {}
    element.addEventListener("click", function (event) {
      var agent = event.target.closest("[data-toolbox-agent]");
      var algorithm = event.target.closest("[data-toolbox-algorithm]");
      if (agent) {
        selectedAgent = agent.dataset.toolboxAgent;
        try { sessionStorage.setItem("amos.toolbox.agent", selectedAgent); } catch (error) {}
        render();
      } else if (algorithm) { selectedAlgorithms[selectedAgent] = algorithm.dataset.toolboxAlgorithm; render(); }
      else if (event.target.closest("[data-toolbox-refresh]")) refresh();
    });
    document.addEventListener("amos:workflow-view", function (event) { observe(event.detail); });
    render();
    refresh();
    setInterval(function () { if (!document.hidden) refresh(); }, 30000);
  }
  document.addEventListener("DOMContentLoaded", init);
  return {init: init, syncRun: syncRun, observe: observe, refresh: refresh};
})();
