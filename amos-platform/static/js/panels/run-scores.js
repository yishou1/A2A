window.PlatformRunScores = (function () {
  var runId = null, activeRunId = null, activeLifecycle = null, runs = [], userSelectedRun = false;
  var payload = null, agentId = "A1", dimensionId = "objectives", recordKey = null, candidateKey = null;
  var initialized = false, inFlight = false, error = false, signature = null;
  function root() { return document.getElementById("run-scores"); }
  function escape(value) { return String(value == null ? "" : value).replace(/[&<>"']/g, function (c) { return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]; }); }
  function numeric(value) { return typeof value === "number" && isFinite(value); }
  function number(value) { return numeric(value) ? value.toFixed(1).replace(/\.0$/, "") : "—"; }
  function key(row) { return [row.workflow_id, row.work_item, row.selected_at, row.selected_instance].join("|"); }
  function diagnostic() { return payload && payload.kind === "dispatch_diagnostic"; }
  function selectedAgentId() { return diagnostic() ? "D1" : agentId; }
  function dispatchRecords() { return (payload.agent_selections || []).filter(function (row) { return row.agent_id === selectedAgentId(); }); }
  function rankCandidates(candidates) {
    var rows = candidates.map(function (candidate, index) {
      return {candidate:candidate, index:index, eligible:candidate.accepted && !candidate.skipped && numeric(candidate.score)};
    });
    rows.sort(function (a, b) {
      if (a.eligible !== b.eligible) return a.eligible ? -1 : 1;
      if (!a.eligible) return a.index - b.index;
      return b.candidate.score - a.candidate.score || a.index - b.index;
    });
    var priorScore, rank;
    rows.forEach(function (item, index) {
      if (!item.eligible) return;
      if (item.candidate.score !== priorScore) rank = index + 1;
      priorScore = item.candidate.score;
      item.rank = rank;
    });
    return rows;
  }
  function comparisonValues(candidate) {
    var parts = candidate.components || {}, inputs = parts.inputs || {};
    var assumed = parts.assumed_fields || [];
    function value(input, field, suffix) {
      return numeric(inputs[input]) ? number(inputs[input]) + suffix + (assumed.indexOf(field) >= 0 ? "*" : "") : "—";
    }
    var resource = value("cpu_percent", "resource_cpu_percent", "%") + " / " + value("memory_percent", "resource_memory_percent", "%");
    resource += " / " + (inputs.gpu_available === true ? value("gpu_percent", "resource_gpu_percent", "%") : assumed.indexOf("resource_gpu_available") >= 0 ? "—*" : "—");
    var capacity = value("available_task_slots", "available_task_slots", "") + " / " + value("max_concurrent_tasks", "max_concurrent_tasks", "");
    return {resource:resource, capacity:capacity};
  }
  function candidateLabel(candidate) {
    if (candidate.comparison_label) return candidate.comparison_label;
    function endpoint(value) { return /^(?:[^:]+|\[[^\]]+\]):\d+$/.test(String(value || "")); }
    if (candidate.name && !endpoint(candidate.name)) return candidate.name;
    if (candidate.instance_key && !endpoint(candidate.instance_key)) return candidate.instance_key;
    if (candidate.selected) return "当前实例";
    return "候选实例";
  }
  function candidateComparison(rows, candidate, policy) {
    if (!rows.length) return '<div class="empty-state">该次调度暂无候选记录。</div>';
    var eligibleCount = rows.filter(function (item) { return item.eligible; }).length;
    var summary = eligibleCount ? '可排名 ' + eligibleCount + ' / ' + rows.length + ' 个候选' : '该次调度暂无符合排名条件的候选';
    if (eligibleCount === 1) summary += ' · 仅 1 个可选，暂无横向对比';
    if (policy === "discovery_order") summary += ' · 实际派发按发现顺序';
    var hasAssumedInputs = false;
    var body = rows.map(function (item) {
      var row = item.candidate, values = comparisonValues(row);
      hasAssumedInputs = hasAssumedInputs || values.resource.includes('*') || values.capacity.includes('*');
      var status = row.selected ? (row.execution_status === "completed" ? "已选择 · 已完成" : "已选择") : row.skipped ? "本次跳过" : !row.accepted ? "资源限制未通过" : item.eligible ? (row.comparison_only ? "比较候选" : "未选择") : "缺少分数";
      return '<tr class="run-score-comparison-row' + (row === candidate ? ' is-inspected' : '') + '"><td>' + (item.rank || "—") + '</td><td>' +
        '<button type="button" class="run-score-instance" data-score-candidate="' + item.index + '" aria-pressed="' + (row === candidate) + '">' +
        escape(candidateLabel(row)) + '</button></td>' +
        '<td class="run-score-comparison-number">' + (row.accepted && numeric(row.score) ? row.score : "—") + '</td><td>' + values.resource + '</td><td>' + values.capacity + '</td>' +
        '<td><span class="' + (row.selected ? 'run-score-selected' : '') + '">' + status + '</span></td></tr>';
    }).join("");
    return '<div class="run-score-comparison"><p class="run-score-comparison-summary">' + summary + '</p>' +
      '<div class="run-score-comparison-scroll"><table class="run-score-comparison-table" aria-label="同次调度候选排名">' +
      '<thead><tr><th scope="col">排名</th><th scope="col">实例</th><th scope="col">调度原始分 ↓</th><th scope="col">占用 CPU / 内存 / GPU</th><th scope="col">空闲 / 并发</th><th scope="col">调度结果</th></tr></thead>' +
      '<tbody>' + body + '</tbody></table></div>' +
      (hasAssumedInputs ? '<p class="run-score-comparison-summary">* 评分时使用的默认值</p>' : '') + '</div>';
  }
  function activityName(row) {
    var work = String(row.work_item || "").toLowerCase();
    if (/threatassessment/.test(work)) return "威胁排序";
    if (/tracking/.test(work)) return "航迹更新";
    var names = {tactical_intelligence:"情报融合",track_threat:"跟踪与威胁评估",task_scheduling:"任务调度",resource_allocation:"资源分配",decision_planning:"方案规划",compliance_authorization:"授权审查",simulation_execution:"执行控制",closed_loop:"闭环评估",sample_data_processing:"样例数据处理"};
    return names[row.role] || "Agent 调度";
  }
  function recordLabel(row) {
    var grouped = {}, all = payload.agent_selections || [];
    all.forEach(function (item) {
      var group = grouped[item.workflow_id] || (grouped[item.workflow_id] = {roles:[], time:item.selected_at || ""});
      group.roles.push(item.role);
      if (item.selected_at && (!group.time || item.selected_at < group.time)) group.time = item.selected_at;
    });
    var workflows = Object.keys(grouped).sort(function (a,b) { return grouped[a].time.localeCompare(grouped[b].time) || a.localeCompare(b); });
    var roles = (grouped[row.workflow_id] || {}).roles || [];
    var phase = roles.indexOf("tactical_intelligence") >= 0 ? "观察识别" : roles.indexOf("decision_planning") >= 0 || roles.indexOf("task_scheduling") >= 0 ? "方案决策" : roles.indexOf("simulation_execution") >= 0 || roles.indexOf("closed_loop") >= 0 ? "执行与复核" : roles.indexOf("track_threat") >= 0 ? "航迹研判" : "任务执行";
    return phase + " · " + activityName(row) + "（任务 " + (workflows.indexOf(row.workflow_id)+1) + "）";
  }
  function visible() { var panel = document.querySelector('[data-workspace-panel="evidence"]'); return Boolean(panel && !panel.hidden && !document.hidden); }
  function evidence(rows, title) { return rows && rows.length ? '<details class="run-score-evidence"><summary>' + escape(title || "查看对应证据") + '</summary><ul>' + rows.map(function (row) { return '<li>' + escape(row) + '</li>'; }).join("") + '</ul></details>' : ''; }
  function componentRows(candidate) {
    var parts = candidate.components || {};
    return [["资源余量", "resource_score", 1], ["可用容量", "capacity_score", 1], ["上报质量", "metadata_quality_score", 1],
      ["历史反馈", "feedback_score", 1], ["时延扣分", "latency_penalty", -1], ["失败扣分", "failure_penalty", -1], ["负载扣分", "load_penalty", -1]].map(function (row) {
        var value = parts[row[1]];
        return '<div class="run-score-component">' + row[0] + '<b>' + (numeric(value) ? (value > 0 && row[2] > 0 ? "+" : "") + number(value * row[2]) : "—") + '</b></div>';
      }).join("");
  }
  var fieldLabels = {resource_cpu_percent:"CPU 占用", resource_memory_percent:"内存占用", resource_gpu_available:"GPU 可用性", resource_gpu_percent:"GPU 占用", active_tasks:"当前任务数", max_concurrent_tasks:"最大并发数", available_task_slots:"空闲名额", quality_success_rate:"上报成功率", quality_avg_latency_ms:"上报平均延迟", feedback_history:"历史反馈（尚无调用样本）"};
  function reportedQualityEvidence(candidate) {
    if (!candidate.accepted) return [];
    var parts = candidate.components || {}, inputs = parts.inputs || {}, assumed = parts.assumed_fields || [], feedback = parts.feedback || {};
    var hasRate = assumed.indexOf("quality_success_rate") < 0 && numeric(inputs.quality_success_rate) && inputs.quality_success_rate >= 0 && inputs.quality_success_rate <= 1;
    var hasLatency = assumed.indexOf("quality_avg_latency_ms") < 0 && numeric(inputs.quality_avg_latency_ms) && inputs.quality_avg_latency_ms >= 0;
    var history = numeric(feedback.attempts) && feedback.attempts > 0 && numeric(feedback.successes) && feedback.successes >= 0 && feedback.successes <= feedback.attempts;
    var rate = hasRate ? inputs.quality_success_rate : history ? feedback.successes/feedback.attempts : null;
    var latency = hasLatency ? inputs.quality_avg_latency_ms : history && numeric(feedback.avg_latency_ms) && feedback.avg_latency_ms > 0 ? feedback.avg_latency_ms : null;
    var rows = [
      '上报成功率：' + (numeric(rate) ? (rate*100).toFixed(1) + '%' : '未记录'),
      '上报平均延迟：' + (numeric(latency) ? number(latency) + ' 毫秒' : '未记录')
    ];
    return rows;
  }
  function notifyRun() { if (typeof CustomEvent === "function" && document.dispatchEvent) document.dispatchEvent(new CustomEvent('amos:score-run', {detail:{run_id:runId}})); }
  function chooseRun(id, manual) { runId = id; userSelectedRun = Boolean(manual); payload = null; signature = null; recordKey = candidateKey = null; render(); notifyRun(); refresh(); }
  async function loadRuns() {
    var active = activeRunId;
    try {
      var response = await fetch('/api/v1/runs?limit=30'), body = await response.json();
      if (!response.ok || active !== activeRunId || !body.data || !Array.isArray(body.data.runs)) return;
      runs = body.data.runs.filter(function (row) { return row.workflow_count > 0 && (row.final_status === 'completed' || row.status === 'completed'); });
      var latest = runs.find(function (row) { return row.run_id !== activeRunId && row.mode !== 'dispatch_diagnostic'; });
      if (!userSelectedRun && activeLifecycle === 'ready' && latest && runId === activeRunId) chooseRun(latest.run_id, false);
      else { signature = null; render(); }
    } catch (err) { /* The current run remains usable when the archive list is unavailable. */ }
  }
  function render() {
    var element = root(); if (!element) return;
    if (!payload) {
      element.innerHTML = '<div class="card"><div class="card-heading"><h2>本轮任务评分</h2></div><div class="empty-state">' + (error ? "评分状态读取失败，请刷新重试" : "等待本轮任务记录") + '</div></div><div class="card"><div class="card-heading"><h2>Agent 选择评分</h2></div><div class="empty-state">等待本轮调度记录</div></div>';
      return;
    }
    var dimension = (payload.dimensions || []).find(function (row) { return row.id === dimensionId; }) || payload.dimensions[0];
    var records = dispatchRecords();
    var record = records.find(function (row) { return key(row) === recordKey; }) || records[records.length - 1];
    if (record) recordKey = key(record);
    var candidates = record && (record.comparison_candidates || record.candidates) || [];
    var ranked = rankCandidates(candidates);
    var candidate = candidates.find(function (row) { return row.instance_key === candidateKey; }) || candidates.find(function (row) { return row.selected; }) || (ranked[0] && ranked[0].candidate);
    if (candidate) candidateKey = candidate.instance_key;
    var nextSignature = JSON.stringify([payload.kind, payload.status, payload.total_score, payload.run_finished, payload.dimensions, payload.checks, payload.agent_selections, runId, activeRunId, runs, agentId, dimensionId, recordKey, candidateKey]);
    if (nextSignature === signature) return;
    signature = nextSignature;
    var deductions = (payload.dimensions || []).filter(function (row) { return numeric(row.deduction) && row.deduction > 0; });
    var metrics = (payload.dimensions || []).map(function (row) {
      return '<button type="button" class="run-score-dimension" data-score-dimension="' + escape(row.id) + '" aria-pressed="' + (dimension && row.id === dimension.id) + '"><span>' + escape(row.name) + '</span><span class="run-score-track"><span style="width:' + (numeric(row.score) ? Math.max(0,Math.min(100,row.score/row.max_score*100)) : 0) + '%"></span></span><strong>' + (numeric(row.score) ? number(row.score) + ' / ' + row.max_score : "待评 / " + row.max_score) + '</strong></button>';
    }).join("");
    var reason = dimension ? '<div class="run-score-reason" aria-live="polite"><b>' + escape(dimension.name) + ' · ' + (numeric(dimension.deduction) ? (dimension.deduction ? '扣 ' + number(dimension.deduction) + ' 分' : "未扣分") : "等待证据") + '</b><p>' + escape(dimension.reason) + '</p>' + (dimension.formula ? '<span class="run-score-formula">' + escape(dimension.formula) + ' = ' + number(dimension.score) + ' 分</span>' : '') + evidence(dimension.evidence) + '</div>' : '';
    var agent = (payload.agents || []).find(function (row) { return row.agent_id === selectedAgentId(); });
    var nav = diagnostic() ? '' : '<div class="run-score-agents">' + (payload.agents || []).map(function (row) {
      return '<button type="button" class="btn btn-sm" data-score-agent="' + escape(row.agent_id) + '" aria-pressed="' + (agentId === row.agent_id) + '">' + escape(row.agent_id) + '</button>';
    }).join("") + '</div>';
    var options = records.length > 1 ? '<label class="run-score-record-label">查看调度环节<select class="run-score-record" data-score-record aria-label="选择本轮调度记录">' + records.map(function (row, index) {
      return '<option value="' + index + '"' + (record && key(row) === key(record) ? " selected" : "") + '>' + escape(recordLabel(row)) + '</option>';
    }).join("") + '</select></label>' : '';
    var detail = '';
    if (candidate) {
      var parts = candidate.components || {}, inputs = parts.inputs || {}, feedback = parts.feedback || {};
      var eligibleCount = candidates.filter(function (row) { return row.accepted && !row.skipped; }).length;
      var refs = ['执行环节：' + recordLabel(record), '工作流：' + record.workflow_id, '活动：' + record.work_item, '选择时刻：' + (record.selected_at || "未上报"), '本次可选候选数量：' + eligibleCount];
      if (numeric(inputs.available_task_slots)) refs.push('空闲名额：' + inputs.available_task_slots + ' / ' + inputs.max_concurrent_tasks);
      if (numeric(inputs.cpu_percent)) refs.push('CPU 占用：' + inputs.cpu_percent + '%；内存占用：' + inputs.memory_percent + '%');
      if (numeric(feedback.attempts)) refs.push('历史反馈：' + feedback.successes + ' 次成功 / ' + feedback.attempts + ' 次调用');
      refs = refs.concat(reportedQualityEvidence(candidate));
      (parts.assumed_fields || []).filter(function (field) { return field !== "quality_success_rate" && field !== "quality_avg_latency_ms"; }).forEach(function (field) { refs.push((fieldLabels[field] || field) + "：使用默认值，非本次实测"); });
      if (!candidate.accepted) refs = refs.concat(candidate.reasons || []);
      detail = '<div class="run-score-agent-detail"><b>' + escape(candidateLabel(candidate)) + ' · 得分依据</b>' + (candidate.accepted ? '<div class="run-score-components">' + componentRows(candidate) + '</div>' : '') + evidence(refs) + '</div>';
    }
    var runOptions = [{run_id:activeRunId,scenario_name:'当前轮次'}].concat(runs.filter(function(row){return row.run_id!==activeRunId;}));
    var runPicker = runOptions.length > 1 ? '<div class="card run-score-selection-heading"><label class="run-score-record-label">查看评分轮次<select class="run-score-record" data-score-run aria-label="查看评分轮次">' + runOptions.map(function(row){return '<option value="'+escape(row.run_id)+'"'+(row.run_id===runId?' selected':'')+'>'+escape((row.run_id===activeRunId?'当前轮次':(row.mode==='dispatch_diagnostic'?'独立任务 · ':'已完成 · ')+row.scenario_name)+' · '+row.run_id)+'</option>';}).join('')+'</select></label></div>' : '';
    var checks = (payload.checks || []).length ? evidence(payload.checks.map(function(row){return row.name+'：'+({passed:'通过',failed:'未通过',pending:'待确认'}[row.status]||row.status)+'；'+row.reason;}),'查看必要检查结果') : '';
    var overview = diagnostic() ? '' : '<section class="card"><div class="card-heading"><div><span class="section-eyebrow">任务结果 · ' + escape(payload.rule_version) + '</span><h2>任务综合评分</h2><span class="run-score-state">' + escape((runId===activeRunId?'当前轮次':'历史轮次')+' · '+runId) + '</span></div><button type="button" class="btn btn-sm" data-score-refresh>刷新评分</button></div><div class="run-score-overview"><div class="run-score-total"><small>总分</small><div class="run-score-number">' + (numeric(payload.total_score) ? number(payload.total_score) : "待评") + '<small>/ 100</small></div><div class="run-score-caption">' + (payload.status === "final" ? "评估完成" : payload.run_finished ? '本轮已结束，部分证据缺失<br>已评 ' + number(payload.earned_score) + ' / ' + payload.evaluated_max + ' 分' : "等待本轮结束及评估证据") + '</div>' + (payload.verdict==='failed'?'<div class="run-score-caption run-score-warning">必要检查未通过</div>':'') + '<div class="run-score-caption run-score-warning">' + escape(deductions.map(function (row) { return row.name + "扣 " + number(row.deduction) + " 分"; }).join("；")) + '</div></div><div><div class="run-score-dimensions">' + metrics + '</div>' + reason + checks + '</div></div></section>';
    element.innerHTML = runPicker + overview + '<section class="card"><div class="card-heading"><div><span class="section-eyebrow">' +
      (diagnostic() ? '独立任务 · 样例数据处理' : '调度决策 · 同角色候选') + '</span><h2>Agent 选择评分</h2></div></div>' + nav +
      '<div class="run-score-selection-heading"><span>' + escape(agent ? agent.name : selectedAgentId()) + '</span>' + options + '</div>' +
      (record ? candidateComparison(ranked, candidate, record.policy) + detail : '<div class="empty-state">该 Agent 本轮尚无选择评分记录；旧任务未采集的选择分数不会补算。</div>') + '</section>';
  }
  async function refresh() {
    if (!runId || !root() || inFlight) return;
    var requestedRun = runId; inFlight = true;
    var archivedDiagnostic = runs.some(function (row) { return row.run_id === requestedRun && row.mode === 'dispatch_diagnostic'; });
    try {
      var response = await fetch('/api/v1/runs/' + encodeURIComponent(requestedRun) + (archivedDiagnostic ? '' : '/scores'));
      var body = await response.json();
      if (!response.ok || !body.data || body.data.run_id !== requestedRun) throw new Error('Scores unavailable');
      if (runId !== requestedRun) return;
      if (archivedDiagnostic) {
        if (body.data.mode !== 'dispatch_diagnostic' || !body.data.scores) throw new Error('Diagnostic scores unavailable');
        payload = {kind:'dispatch_diagnostic', status:body.data.scores.status, dimensions:[],
          agent_selections:body.data.scores.agent_selections, agents:[{agent_id:'D1',name:'数据处理 Agent'}]};
      } else { payload = body.data; }
      error = false;
    } catch (err) { if (runId === requestedRun) { error = true; payload = null; signature = null; } }
    finally { inFlight = false; render(); if (runId !== requestedRun) refresh(); }
  }
  function syncRun(id, lifecycle) {
    if (!id) return;
    activeLifecycle = lifecycle || activeLifecycle;
    if (String(id) === activeRunId) { if (!userSelectedRun && activeLifecycle === 'running' && runId !== activeRunId) chooseRun(activeRunId, false); return; }
    activeRunId = String(id); chooseRun(activeRunId, false); loadRuns();
  }
  function init() {
    var element = root(); if (!element || initialized) return; initialized = true;
    element.addEventListener('click', function (event) {
      var agent = event.target.closest('[data-score-agent]'), dimension = event.target.closest('[data-score-dimension]'), candidate = event.target.closest('[data-score-candidate]');
      if (agent) { agentId = agent.dataset.scoreAgent; recordKey = null; candidateKey = null; render(); }
      else if (dimension) { dimensionId = dimension.dataset.scoreDimension; render(); }
      else if (candidate && payload) { var record = dispatchRecords().find(function (row) { return key(row) === recordKey; }); var candidateRows = record && (record.comparison_candidates || record.candidates) || []; if (candidateRows[Number(candidate.dataset.scoreCandidate)]) { candidateKey = candidateRows[Number(candidate.dataset.scoreCandidate)].instance_key; render(); } }
      else if (event.target.closest('[data-score-refresh]')) refresh();
    });
    element.addEventListener('change', function (event) {
      if (event.target.matches('[data-score-run]')) { if (event.target.value===activeRunId || runs.some(function(row){return row.run_id===event.target.value;})) chooseRun(event.target.value,true); return; }
      if (!event.target.matches('[data-score-record]') || !payload) return; var record = dispatchRecords()[Number(event.target.value)]; if (record) { recordKey = key(record); candidateKey = null; render(); }
    });
    document.addEventListener('click', function (event) { if (event.target.closest('[data-workspace-tab="evidence"]')) refresh(); });
    document.addEventListener('amos:workflow-view', function (event) { if (visible() && event.detail && event.detail.run && String(event.detail.run.run_id) === runId) refresh(); });
    setInterval(function () { if (visible()) refresh(); }, 10000);
    render(); if (runId) refresh();
  }
  document.addEventListener('DOMContentLoaded', init);
  return {init: init, syncRun: syncRun, refresh: refresh, getSelectedRunId:function(){return runId;}};
})();
