/* commander-workflow.js — AMOS workflow-view v2 renderer and controller */

window.PlatformWorkflow = (function () {
  var API = null;
  var options = {};
  var pollTimer = null;
  var healthTimer = null;
  var historyTimer = null;
  var pendingViewsInFlight = false;
  var workflowId = null;
  var activeWorkflowId = null;
  var workflowRunId = null;
  var simulationRunId = null;
  var viewGeneration = 0;
  var runHistoryGeneration = 0;
  var lastView = null;
  var lastViewSignature = null;
  var runManifest = null;
  var historyRunId = null;
  var historyLoadingRunId = null;
  var viewCache = {};
  var viewFetchedAt = {};
  var viewLoadInFlight = false;
  var selectedActivityId = null;
  var selectedFunctionPointId = null;
  var activityTab = "input";
  var activityDetailSelection = {input: "__all__", output: "__all__"};
  var followCurrentActivity = true;
  var activeAnalysisSignature = null;
  var submitting = false;
  var notifiedTerminalKey = null;
  var recoveryNotices = new Set();
  var faultSubmitting = false;

  function recoveryLabel(state) {
    return ({normal: "运行正常", detected: "检测到故障", reassigning: "故障接管中",
      executing: "备用实例执行中", recovered: "任务已恢复", failed: "恢复未完成，需处理"})[state] || "等待恢复事件";
  }

  function renderAgentRecovery(view) {
    var root = document.getElementById("wf-agent-recovery");
    if (!root) return;
    var recovery = view && view.agent_recovery || {};
    var demo = view && view.fault_demo || {};
    var episodes = recovery.episodes || [];
    var current = recovery.current !== false && !(view && view.run && view.run.current === false);
    root.hidden = !episodes.length && !(current && demo.enabled);
    if (root.hidden) { root.innerHTML = ""; delete root.dataset.signature; return; }
    var signature = JSON.stringify([view.workflow_id, recovery, demo, view.terminal, current, faultSubmitting]);
    if (root.dataset.signature === signature) return;
    root.dataset.signature = signature;
    root.dataset.state = recovery.state || "normal";
    var disclosure = {};
    if (root.querySelectorAll) root.querySelectorAll("details[data-recovery-episode]").forEach(function (details) {
      disclosure[details.dataset.recoveryEpisode] = details.open;
    });
    var demoOpen = root.querySelector && root.querySelector("details[data-recovery-demo][open]");
    var oldSelector = root.querySelector && root.querySelector("#wf-fault-target");
    var selectedTarget = oldSelector && oldSelector.value;
    var html = '<header><h3>Agent 故障与恢复</h3><b>' + escapeHtml(recoveryLabel(recovery.state)) + '</b></header>';
    if (!current) html += '<p>上一轮任务记录，不影响当前演示。</p>';
    episodes.forEach(function (episode, index) {
      var failed = (episode.failed_agents || []).join("、") || "故障实例未上报";
      html += '<p><b>活动 ' + escapeHtml(episode.work_item) + '</b> · ' + escapeHtml(recoveryLabel(episode.state)) +
        (episode.demo ? ' · 演练注入' : '') + '</p><div class="agent-recovery-handoff">' +
        '<span class="agent-recovery-node failed">' + escapeHtml(failed) + ' · 故障记录</span><span>→ 任务接管 →</span>' +
        '<span class="agent-recovery-node replacement">' + escapeHtml(episode.replacement_agent || "等待可用备用实例") + '</span></div>' +
        '<p>接管耗时：' + escapeHtml(formatDuration(episode.takeover_ms) || "未完成／未计时") +
        ' · 任务恢复耗时：' + escapeHtml(formatDuration(episode.recovery_ms) || "等待有效结果应用") + '</p>' +
        '<details data-recovery-episode="' + escapeHtml(episode.id) + '"' +
        ((Object.prototype.hasOwnProperty.call(disclosure, episode.id) ? disclosure[episode.id] : index === episodes.length - 1) ? ' open' : '') +
        '><summary>恢复事件与证据（' +
        (episode.events || []).length + ' 条）</summary><ol>' + (episode.events || []).map(function (event) {
          return '<li><time>' + escapeHtml(event.timestamp || "时间未上报") + '</time><b>' + escapeHtml(event.label) +
            '</b> ' + escapeHtml(event.agent || "") + (event.message ? '<br>' + escapeHtml(event.message) : '') + '</li>';
        }).join("") + '</ol></details>';
      var noticeKey = [view.workflow_id, episode.id, episode.state].join(":");
      if (current && !recoveryNotices.has(noticeKey)) {
        recoveryNotices.add(noticeKey);
        document.dispatchEvent(new CustomEvent("amos:agent-recovery", {detail: {
          workflow_id: view.workflow_id, work_item: episode.work_item,
          state: episode.state, message: recoveryLabel(episode.state),
        }}));
      }
    });
    if (episodes.length) html += '<p role="status" aria-live="polite">' + escapeHtml(recoveryLabel(recovery.state)) +
      '。接管成功不代表原故障实例已重新上线。</p>';
    if (current && demo.enabled && !view.terminal) {
      html += '<details data-recovery-demo' + (demoOpen ? ' open' : '') + '><summary>演练控制</summary><p>向选定租约注入一次心跳失效，执行现有失败释放和重指派流程。不会停止进程；请提前准备同技能备用 Agent。</p>' +
        '<label>正在执行的实例 <select id="wf-fault-target">' + (demo.targets || []).map(function (target) {
          return '<option value="' + escapeHtml(JSON.stringify({instance_key: target.instance_key, work_item: target.work_item})) + '">' +
            escapeHtml(target.instance_key + " · " + target.work_item) + '</option>';
        }).join("") + '</select></label><button type="button" class="btn btn-sm" data-agent-fault' +
        (faultSubmitting || !(demo.targets || []).length ? ' disabled' : '') + '>注入一次心跳故障</button></details>';
    }
    html += '<p id="wf-fault-message" class="agent-recovery-error" role="status"></p>';
    root.innerHTML = html;
    var newSelector = root.querySelector && root.querySelector("#wf-fault-target");
    if (newSelector && selectedTarget && Array.from(newSelector.options).some(function (option) { return option.value === selectedTarget; })) {
      newSelector.value = selectedTarget;
    }
  }

  function recoveryActivityTag(item, view) {
    var owner = viewCache[String(item._timeline_workflow_id || view.workflow_id)] || view;
    var episodes = owner.agent_recovery && owner.agent_recovery.episodes || [];
    var match = episodes.filter(function (episode) {
      return [item.activity_id, item.work_item].filter(Boolean).map(String).indexOf(episode.work_item) >= 0;
    }).pop();
    return match ? '<small class="agent-recovery-tag ' + escapeHtml(match.state) + '">' +
      escapeHtml(match.state === "recovered" ? "曾发生接管 · 有效结果已应用" : recoveryLabel(match.state)) + '</small>' : '';
  }
  var workflowTasks = [
    {phase:"OBSERVE", label:"观察与识别", subtitle:"第1阶段", checkpoints:["MAR-CP-PERCEPTION", "CJR-CP-CUE", "CJR-CP-IDENTIFY", "AMP-CP-PERCEPTION", "BOR-CP-DETECT"]},
    {phase:"ORIENT", label:"航迹评估", subtitle:"第2阶段", checkpoints:["MAR-CP-ASSESS", "CJR-CP-FUSION", "AMP-CP-ASSESS", "BOR-CP-TRACK"]},
    {phase:"DECIDE", label:"方案决策", subtitle:"第3阶段", checkpoints:["MAR-CP-PLAN", "CJR-CP-PLAN", "ASC-CP-PLAN", "AMP-CP-PLAN", "BOR-CP-LINK", "BOR-CP-PLAN"]},
    {phase:"ACT", label:"执行与复核", subtitle:"第4阶段", checkpoints:["MAR-CP-ENGAGE", "MAR-CP-CLOSE", "CJR-CP-ENGAGE", "CJR-CP-CLOSE", "ASC-CP-WAVE1", "ASC-CP-WAVE2", "ASC-CP-CLOSE", "AMP-CP-BDA", "AMP-CP-CLOSE", "BOR-CP-CLOSE"]},
  ];

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function statusLabel(state) {
    return ({queued:"等待执行",pending:"待执行",running:"执行中",executing:"执行中",completed:"已完成",verified:"已验证",declared:"待推进",conditional:"条件触发",not_applicable:"本任务不适用",failed:"失败",error:"错误",cancelled:"已取消",unknown:"未上报",unavailable:"不可用",checkpoint_only:"可恢复",connected:"在线",degraded:"依赖降级",diagnostic:"直连诊断",offline:"离线",submitting:"提交中",stale_run:"上一轮结果"})[state] || state || "尚未开始";
  }

  function errorMessage(value) {
    if (!value) return "连接失败";
    if (typeof value === "string") return value;
    return value.message || value.code || JSON.stringify(value);
  }

  function formatSimTime(value) {
    var total = Math.max(0, Math.floor(Number(value) || 0));
    return "T+" + String(Math.floor(total / 3600)).padStart(2, "0") + ":" +
      String(Math.floor((total % 3600) / 60)).padStart(2, "0") + ":" +
      String(total % 60).padStart(2, "0");
  }

  function modeLabel(mode) {
    return ({
      remote_agent: "远程 Agent",
      remote: "远程服务",
      local_agent: "本地 Agent",
      algolib_runtime: "算法库运行",
      local_agent_with_algolib_runtime: "本地 Agent + 算法库",
      python_http_service: "Python HTTP 算法服务",
      onnx_runtime: "ONNX Runtime",
      local_fallback: "本地回退算法",
      builtin: "内置执行",
      demo_adapter: "适配器",
      simulated_adapter: "模拟适配器",
      simulation_executor: "模拟执行器",
      derived_from_tracking: "后端派生",
      branch_builtin_algorithm: "内置算法",
      branch_builtin_algorithm_simulation_only: "仿真内置算法",
      branch_pipeline_mock_driven: "Mock 驱动",
      activity_evidence: "活动级证据回填",
      stub: "Stub",
      mock: "Mock",
      unspecified: "",
    })[mode] || mode || "";
  }

  function setBadge(element, state) {
    if (!element) return;
    element.textContent = statusLabel(state);
    element.className = "badge";
    if (state === "completed" || state === "connected") element.classList.add("badge-green");
    else if (state === "running" || state === "queued" || state === "submitting") element.classList.add("badge-cyan");
    else if (state === "degraded" || state === "diagnostic" || state === "checkpoint_only" || state === "stale_run") element.classList.add("badge-yellow");
    else if (state === "failed" || state === "error" || state === "unavailable" || state === "offline") element.classList.add("badge-red");
  }

  function selectTab(name, notifyWorkspace) {
    document.querySelectorAll("[data-workflow-tab]").forEach(function (button) {
      button.classList.toggle("active", button.dataset.workflowTab === name);
    });
    document.querySelectorAll("[data-workflow-panel]").forEach(function (panel) {
      panel.hidden = panel.dataset.workflowPanel !== name;
    });
    if (notifyWorkspace !== false) {
      document.dispatchEvent(new CustomEvent("amos:workflow-section", {detail: name}));
    }
  }

  function activityKey(item) {
    return String(item && (item._timeline_activity_key || item.activity_id || item.work_item || ("activity-" + item.index)) || "");
  }

  function workflowCheckpoint(submission) {
    var stage = submission && submission.stage_transfer || {};
    return stage.checkpoint_id || submission && submission.checkpoint_id || null;
  }

  function workflowPhaseKey(submission) {
    var stage = submission && submission.stage_transfer || {};
    var phase = String(stage.phase || submission && submission.phase || "").toUpperCase();
    var checkpoint = String(stage.checkpoint_id || submission && submission.checkpoint_id || "").toUpperCase();
    for (var i = 0; i < workflowTasks.length; i += 1) {
      if ((workflowTasks[i].checkpoints || []).indexOf(checkpoint) >= 0) return workflowTasks[i].phase;
    }
    if (phase === "FIND" || phase === "FIX") return "OBSERVE";
    if (phase === "TRACK") return "ORIENT";
    if (phase === "TARGET") return "DECIDE";
    if (phase === "ENGAGE" || phase === "ASSESS") return "ACT";
    if (/-(PERCEPTION|DETECT)$/.test(checkpoint)) return "OBSERVE";
    if (/-(ASSESS|TRACK)$/.test(checkpoint)) return "ORIENT";
    if (/-(PLAN|LINK)$/.test(checkpoint)) return "DECIDE";
    if (/-(BDA|CLOSE)$/.test(checkpoint)) return "ACT";
    return null;
  }

  function oodaPhaseLabel(phase) {
    return ({
      OBSERVE: "Observe · 观察",
      ORIENT: "Orient · 研判",
      DECIDE: "Decide · 决策",
      ACT: "Act · 行动",
    })[String(phase || "").toUpperCase()] || null;
  }

  function f2t2eaPhaseLabel(phase) {
    return ({
      FIND: "Find · 发现",
      FIX: "Fix · 定位",
      TRACK: "Track · 跟踪",
      TARGET: "Target · 目标选择",
      ENGAGE: "Engage · 交战",
      ASSESS: "Assess · 评估",
    })[String(phase || "").toUpperCase()] || null;
  }

  function workflowPhaseContext(view) {
    var submission = view && view.submission || {};
    var stage = submission.stage_transfer || {};
    var ooda = workflowPhaseKey(submission);
    var f2 = String(stage.phase || "").toUpperCase();
    return {
      ooda: ooda,
      f2: f2,
      label: [oodaPhaseLabel(ooda), f2t2eaPhaseLabel(f2)].filter(Boolean).join(" / "),
    };
  }

  function formatDuration(value) {
    if (value == null || value === "") return null;
    var duration = Number(value);
    if (!Number.isFinite(duration)) return null;
    if (duration <= 0) return "未计时";
    if (duration < 1) return "<1ms";
    return duration >= 1000 ? (duration / 1000).toFixed(duration >= 10000 ? 0 : 1) + "s" : Math.round(duration) + "ms";
  }

  function positiveDuration(value) {
    var duration = Number(value);
    return Number.isFinite(duration) && duration > 0 ? duration : 0;
  }

  function activityTimingLabel(item, detail) {
    var parts = [];
    var dispatchDuration = positiveDuration(item && item.dispatch_duration_ms);
    var agentDuration = positiveDuration(item && (item.agent_duration_ms || item.duration_ms));
    if (dispatchDuration > 0) parts.push("调度窗口 " + formatDuration(dispatchDuration));
    if (agentDuration > 0) parts.push("Agent调用 " + formatDuration(agentDuration));
    var algorithms = detail && Array.isArray(detail.algorithms) ? detail.algorithms : [];
    var algorithmDuration = algorithms.reduce(function (total, row) {
      return total + positiveDuration(row.duration_ms);
    }, 0);
    if (algorithmDuration > 0) parts.push("算法累计 " + formatDuration(algorithmDuration));
    return parts.join(" · ") || null;
  }

  function activityRequiredSkills(item) {
    var skills = [];
    if (item && Array.isArray(item.required_skills)) skills = skills.concat(item.required_skills);
    if (item && item.required_skill) skills.push(item.required_skill);
    if (item && item.request && item.request.required_skill) skills.push(item.request.required_skill);
    if (item && item.request && Array.isArray(item.request.required_skills)) skills = skills.concat(item.request.required_skills);
    return skills.map(function (value) { return String(value || "").toLowerCase(); }).filter(Boolean);
  }

  function activityRoleDisplayName(role, skills, phaseContext) {
    var key = String(role || "").toLowerCase();
    skills = Array.isArray(skills) ? skills : [];
    var hasSkill = function (name) { return skills.indexOf(name) >= 0; };
    if (key.indexOf("tactical_intelligence") >= 0 || key.indexOf("recon") >= 0) {
      return phaseContext && phaseContext.ooda === "OBSERVE"
        ? "感知识别融合"
        : "态势认知共享";
    }
    if (key.indexOf("track_threat") >= 0 || key.indexOf("track") >= 0) {
      if (hasSkill("threat_ranking")) return "威胁排序评估";
      if (hasSkill("trajectory_tracking")) {
        return phaseContext && phaseContext.ooda === "OBSERVE"
          ? "航迹初始化"
          : "航迹维护更新";
      }
      if (phaseContext && phaseContext.ooda === "OBSERVE") return "航迹初始化";
      if (phaseContext && phaseContext.ooda === "ORIENT") return "航迹威胁评估";
    }
    if (key.indexOf("task_scheduling") >= 0 || key.indexOf("sched") >= 0) {
      return "任务调度分配";
    }
    if (key.indexOf("resource_allocation") >= 0 || key.indexOf("resource") >= 0) {
      return "资源协同分配";
    }
    if (key.indexOf("decision_planning") >= 0 || key.indexOf("decision") >= 0 || key.indexOf("planning") >= 0 || key.indexOf("plan") >= 0) {
      return "方案规划决策";
    }
    if (key.indexOf("compliance_authorization") >= 0 || key.indexOf("compliance") >= 0 || key.indexOf("authorization") >= 0 || key.indexOf("roe") >= 0) {
      return "规则授权审查";
    }
    if (key.indexOf("simulation_execution") >= 0 || hasSkill("execution_control")) {
      return "执行仿真控制";
    }
    if (key.indexOf("closed_loop") >= 0 || hasSkill("closed_loop_optimization")) {
      return "闭环效果评估";
    }
    if (key.indexOf("commander") >= 0) return "指挥编排";
    return null;
  }

  function activityAgentDisplayName(role, skills, phaseContext) {
    var displayName = activityRoleDisplayName(role, skills, phaseContext);
    return displayName ? displayName + " Agent" : null;
  }

  function activityDisplayTitle(item, sequenceContainer, phaseContext) {
    if (sequenceContainer) return "顺序流程容器";
    var role = String(item && item.role || "");
    var key = String(role || item && item.work_item || item && item.activity_id || "").toLowerCase();
    var skills = activityRequiredSkills(item);
    var displayName = activityRoleDisplayName(key, skills, phaseContext);
    if (displayName) return displayName;
    return role || item.work_item || item.activity_id || "执行项";
  }

  function renderTaskHistory() {
    var root = document.getElementById("wf-task-history");
    if (!root) return;
    var ids = (runManifest && runManifest.workflow_ids || []).map(String);
    [activeWorkflowId, workflowId].forEach(function (id) {
      if (id && ids.indexOf(String(id)) < 0) ids.push(String(id));
    });
    var submissions = {};
    (runManifest && runManifest.submissions || []).forEach(function (row) {
      if (row && row.workflow_id) submissions[String(row.workflow_id)] = row.snapshot || {};
    });
    var archived = {};
    (runManifest && runManifest.workflow_views || []).forEach(function (row) {
      if (row && row.workflow_id) archived[String(row.workflow_id)] = row;
    });
    var slots = workflowTasks.map(function (task) { return {task:task, ids:[]}; });
    function workflowOrder(id) {
      var submission = submissions[id] || (viewCache[id] || {}).submission || {};
      var stage = submission.stage_transfer || {};
      var windowStart = stage.window && stage.window.start_sec;
      var ordinal = Number(stage.submission_ordinal);
      if (stage.submission_ordinal != null && Number.isFinite(ordinal)) return ordinal;
      var numericStart = Number(windowStart);
      if (windowStart != null && Number.isFinite(numericStart)) return numericStart / 1000000;
      return 999999;
    }
    ids.forEach(function (id) {
      var live = viewCache[id] || {};
      var slotPhase = workflowPhaseKey(submissions[id] || live.submission || {});
      var slot = slots.find(function (item) { return item.task.phase === slotPhase; });
      if (slot) {
        slot.ids.push(id);
        slot.id = id;
      }
    });
    slots.forEach(function (slot) {
      slot.ids.sort(function (left, right) {
        var orderDelta = workflowOrder(left) - workflowOrder(right);
        return orderDelta || String(left).localeCompare(String(right));
      });
    });
    function displayWorkflowId(slot) {
      if (!slot.ids.length) return null;
      var selected = slot.ids.find(function (id) { return String(id) === String(workflowId || ""); });
      if (selected) return selected;
      var active = slot.ids.find(function (id) { return String(id) === String(activeWorkflowId || ""); });
      if (active) return active;
      return slot.ids[slot.ids.length - 1];
    }
    root.innerHTML = slots.map(function (slot) {
      var id = displayWorkflowId(slot);
      if (!id) {
        return '<button type="button" disabled><small>' + escapeHtml(slot.task.subtitle) + '</small><b>' +
          escapeHtml(slot.task.label) + '</b><span>未生成任务</span></button>';
      }
      var view = viewCache[id] || {};
      var record = archived[id] || {};
      var state = view.terminal ? view.status :
        (record.terminal ? record.status : (view.status || record.status || "unknown"));
      var counts = view.orchestration && view.orchestration.counts || {};
      var activityCount = counts.total;
      if (activityCount == null && record.result && Array.isArray(record.result.cards)) activityCount = record.result.cards.length;
      var duration = formatDuration(view.metrics && view.metrics.workflow_duration_ms || record.metrics && record.metrics.workflow_duration_ms);
      var meta = [statusLabel(state)];
      var submission = view.submission || submissions[id] || {};
      var checkpoint = workflowCheckpoint(submission);
      if (activityCount != null) meta.push(activityCount + " 项活动");
      if (duration) meta.push(duration);
      if (checkpoint) meta.push(checkpoint);
      var classes = [state];
      if (String(id) === String(workflowId || "")) classes.push("selected");
      if (String(id) === String(activeWorkflowId || "")) classes.push("current");
      return '<button type="button" class="' + escapeHtml(classes.join(" ")) + '" data-workflow-history="' +
        escapeHtml(id) + '" aria-pressed="' + (String(id) === String(workflowId || "")) + '"><small>' +
        escapeHtml(slot.task.subtitle) + '</small><b>' + escapeHtml(slot.task.label) + '</b><span>' +
        escapeHtml(meta.join(" · ")) + '</span></button>';
    }).join("");
  }

  async function refreshRunHistory(force) {
    if (!API || !API.loadRun || !simulationRunId) return null;
    if (!force && historyRunId === simulationRunId && runManifest) return runManifest;
    if (!force && historyLoadingRunId === simulationRunId) return null;
    var requestedRunId = simulationRunId;
    var generation = ++runHistoryGeneration;
    historyLoadingRunId = requestedRunId;
    try {
      var manifest = await API.loadRun(requestedRunId);
      if (generation !== runHistoryGeneration || requestedRunId !== simulationRunId) return null;
      runManifest = manifest || {};
      historyRunId = requestedRunId;
      renderTaskHistory();
      var ids = (runManifest.workflow_ids || []).map(String);
      var archivedViews = await Promise.all(ids.map(function (id) {
        if (viewCache[id] && viewCache[id].terminal) return Promise.resolve(viewCache[id]);
        return API.getWorkflowView(id).catch(function () { return null; });
      }));
      if (generation !== runHistoryGeneration || requestedRunId !== simulationRunId) return null;
      archivedViews.forEach(function (view) {
        if (view && view.workflow_id) viewCache[String(view.workflow_id)] = view;
      });
      if (lastView && String(lastView.workflow_id || "") === String(workflowId || "")) {
        // The coastal strike's Engage and Assess checkpoints are separate
        // backend workflows, but belong to one user-facing execution page.
        renderActivities(lastView);
      }
      document.dispatchEvent(new CustomEvent("amos:workflow-view-history", {
        detail: {run_id: requestedRunId, views: archivedViews.filter(Boolean)},
      }));
      renderTaskHistory();
      return runManifest;
    } catch (error) {
      if (generation === runHistoryGeneration) {
        runManifest = error && error.status === 404 ? {} : null;
        historyRunId = requestedRunId;
        renderTaskHistory();
      }
      return null;
    } finally {
      if (generation === runHistoryGeneration) historyLoadingRunId = null;
    }
  }

  async function refreshPendingHistoryViews() {
    if (!API || !simulationRunId || !runManifest || pendingViewsInFlight || historyLoadingRunId || viewLoadInFlight) return;
    var requestedRunId = simulationRunId;
    var generation = runHistoryGeneration;
    var ids = (runManifest.workflow_ids || []).map(String).filter(function (id) {
      return id !== String(activeWorkflowId || "") && (!viewCache[id] || !viewCache[id].terminal);
    });
    if (!ids.length) return;
    pendingViewsInFlight = true;
    try {
      for (var i = 0; i < ids.length; i += 1) {
        var id = ids[i];
        var view;
        try { view = await API.getWorkflowView(id); }
        catch (error) { continue; }
        if (generation !== runHistoryGeneration || requestedRunId !== simulationRunId) return;
        if (!view || String(view.workflow_id || "") !== id) continue;
        viewCache[id] = view;
        renderTaskHistory();
        if (String(workflowId || "") === id) renderView(view);
      }
    } finally {
      pendingViewsInFlight = false;
    }
  }

  function renderSubmission(submission) {
    var planCard = document.getElementById("native-attack-plans-card"); // 当前方案使用独立的可见展示卡。
    var planPanel = document.getElementById("wf-native-attack-plans"); // 不依赖默认隐藏的输入快照详情。
    if (planCard) planCard.hidden = true; // 切换或重置任务时清除旧方案。
    if (planPanel) planPanel.innerHTML = ""; // 旧结果不能冒充本次方案生成成功。
    var root = document.getElementById("wf-input-snapshot");
    if (!root) return;
    if (!submission || !Object.keys(submission).length) {
      root.innerHTML = '<div class="workflow-empty">流程尚未产生后端输入快照</div>';
      return;
    }
    var counts = submission.counts || {};
    var rows = submission.attachments || [];
    var gateway = submission.transport === "gateway";
    var packageInfo = submission.package || {};
    var packageText = packageInfo.package_id
      ? " · PACKAGE " + (packageInfo.verified ? "校验通过" : "校验未确认")
      : "";
    var stage = submission.stage_transfer || {};
    var inputLabels = {
      sensor_observations:"传感器观测", sensor_geometry:"采集几何", fused_tracks:"融合航迹",
      track_history:"航迹历史", current_media:"本阶段资料", environment:"环境",
      network_state:"通信状态", asset_readiness:"平台可用性", operational_constraints:"任务约束",
      task_state:"任务状态", verified_workflow_output:"已验证工作流输出",
      execution_provenance:"执行来源", baseline_and_current_media:"基线与当前资料"
    };
    var outputLabels = {
      detections:"检测结果", source_evidence_refs:"来源引用", contact_associations:"接触关联",
      location_confidence:"定位置信度", classification_candidates:"分类候选",
      maintained_tracks:"持续航迹", risk_assessment:"风险评估", evidence_gaps:"证据缺口",
      resource_allocation:"资源分配", candidate_plans:"候选方案", constraint_review:"约束审查",
      approved_task_state:"批准任务状态", execution_monitoring_refs:"执行监测引用",
      effect_assessment:"效果评估", completion_score:"完成度", replan_recommendation:"重规划建议"
    };
    var inputRows = stage.required_inputs || [];
    var stageBlock = Object.keys(stage).length ?
      '<div class="workflow-stage-transfer">' +
        '<div class="workflow-stage-head"><b>' + escapeHtml(stage.checkpoint_id || "手动快照") + '</b>' +
          '<span>' + escapeHtml(stage.phase || "—") + ' · ' + escapeHtml(
            formatSimTime(stage.window && stage.window.start_sec)
          ) + '–' + escapeHtml(formatSimTime(stage.window && stage.window.end_sec)) + '</span></div>' +
        '<div class="workflow-stage-groups">' + inputRows.map(function (row) {
          return '<span class="' + (row.status === "available" ? "available" : "missing") + '">' +
            escapeHtml(inputLabels[row.data_group] || row.data_group) + '<b>' + escapeHtml(row.count == null ? "—" : row.count) + '</b></span>';
        }).join("") + '</div>' +
        '<dl class="workflow-stage-scope">' +
          '<div><dt>增量资料</dt><dd>' + escapeHtml((stage.incremental_media_ids || []).join(", ") || "无") + '</dd></div>' +
          '<div><dt>关联基线</dt><dd>' + escapeHtml((stage.context_media_ids || []).join(", ") || "无") + '</dd></div>' +
          '<div><dt>调用范围</dt><dd>' + escapeHtml((stage.requested_agent_ids || []).join(", ") || "未声明") +
            ' · ' + escapeHtml((stage.requested_algorithm_ids || []).join(", ") || "未声明") + '</dd></div>' +
          '<div><dt>预期输出</dt><dd>' + escapeHtml((stage.expected_outputs || []).map(function (key) { return outputLabels[key] || key; }).join("、") || "未声明") + '</dd></div>' +
        '</dl>' +
      '</div>' : '';
    root.innerHTML =
      '<div class="workflow-snapshot-head">' +
        '<span><small>仿真时刻</small><b>' + escapeHtml(formatSimTime(submission.simulation_time_sec)) + '</b></span>' +
        '<span><small>稳定航迹</small><b>' + escapeHtml(counts.contacts || 0) + '</b></span>' +
        '<span><small>' + (gateway ? "当前观测" : "原始观测") + '</small><b>' + escapeHtml(counts.observations || 0) + '</b></span>' +
        '<span><small>' + (gateway ? "连续事件" : "历史帧") + '</small><b>' + escapeHtml(gateway ? (counts.events || 0) : (counts.perception_frames || 0)) + '</b></span>' +
        '<span><small>己方平台</small><b>' + escapeHtml(counts.friendly_platforms || 0) + '</b></span>' +
        '<span><small>' + (gateway ? "媒体引用" : "媒体附件") + '</small><b>' + escapeHtml(counts.attachments || 0) + '</b></span>' +
      '</div>' +
      '<div class="workflow-contract"><span class="workflow-acceptance ' + (submission.accepted ? "accepted" : "rejected") + '">' +
        (submission.accepted ? "已接收" : "未接收") + '</span>' + escapeHtml(String(submission.transport || "backend").toUpperCase()) +
        ' · ' + escapeHtml(submission.contract || "—") + escapeHtml(packageText) + '</div>' +
      '<div class="workflow-objective">' + escapeHtml(submission.objective || "未提供分析目标") + '</div>' +
      stageBlock +
      '<div class="workflow-attachment-list">' + (rows.length ? rows.map(function (item) {
        var checksum = (item.checksum || {}).value || "";
        return '<div class="workflow-attachment">' +
          '<span class="workflow-attachment-kind">' + escapeHtml((item.modality || item.kind || "DATA").toUpperCase()) + '</span>' +
          '<span><b>' + escapeHtml(item.name || item.id) + '</b><small>' + escapeHtml(item.sensor_id || "unknown sensor") + (item.captured_at_sim_time == null ? "" : ' · ' + escapeHtml(formatSimTime(item.captured_at_sim_time))) + '</small></span>' +
          '<span class="workflow-checksum" title="' + escapeHtml(checksum) + '">SHA256 ' + escapeHtml(checksum.slice(0, 8) || "—") + '</span>' +
        '</div>';
      }).join("") : '<div class="workflow-empty">无可提交媒体</div>') + '</div>';
    var planHtml = nativeStrikePlansHtml(submission.weapon_strike_advisories); // 读取本次冻结的真实算法结果。
    if (planPanel) planPanel.innerHTML = planHtml; // 在流程执行页展示选中平台、型号与发数。
    if (planCard) planCard.hidden = !planHtml; // 仅在本次确实存在方案结果时显示。
  }


  function nativeStrikePlansHtml(bundle) { // 展示本次方案生成节点真实返回的算法结果。
    if (!bundle || !Array.isArray(bundle.plans) || !bundle.plans.length) return ""; // 其他阶段不显示旧方案。
    return '<section class="workflow-stage-transfer">' + bundle.plans.map(function (plan) { // 三个剧本共享同一展示逻辑。
      if (plan.status !== "ready") return '<div>' + escapeHtml(plan.target_id) + '：生成失败，' + escapeHtml(plan.error || "结果不可用") + '</div>'; // 不用旧成功结果掩盖当前失败。
      var out = plan.outputs || {}; // 所有指标直接读取实际算法响应。
      var weapons = (plan.allocated_weapons || []).map(function (row) { return row.asset_id + " / " + row.weapon_model + " × " + row.count; }).join("；"); // 展示映射回平台的真实选择。
      return '<div class="workflow-detail-value"><b>' + escapeHtml(plan.target_id) + '</b><br>' + escapeHtml(weapons) + '<br>' + escapeHtml(out.mode_name) + ' · ' + escapeHtml(out.weapon_count) + ' 发 · 命中概率 ' + escapeHtml((Number(out.total_hit_probability) * 100).toFixed(2)) + '% · 释放时间 ' + escapeHtml(out.total_time_s) + ' 秒 · 得分 ' + escapeHtml(Number(out.score).toFixed(6)) + '</div>'; // 不让语言模型重算或改写求解数值。
    }).join("") + '</section>'; // 生成 HTML 时全部业务文本经过转义。
  } // 结束攻击方案结果展示。

  function detailJsonBlock(details, scope) {
    if (!details || typeof details !== "object") return "";
    var key = activityDetailSelection[scope] || "__all__";
    var row = details[key] || details.__all__;
    if (!row) return "";
    var title = key === "__all__" ? "完整明细" : ((row.label || "字段明细") + " · " + key);
    var payload = row.value !== undefined ? row.value : row;
    return '<div class="workflow-detail-json"><header><b>' + escapeHtml(title) + '</b><span>' +
      escapeHtml(row.path || row.source || row.variable || "") + '</span></header><pre>' +
      escapeHtml(JSON.stringify(payload, null, 2)) + '</pre></div>';
  }

  function factList(value, details, scope) {
    if (value == null || value === "" || Array.isArray(value) && !value.length) {
      return '<div class="workflow-detail-empty">后端未上报</div>';
    }
    if (!Array.isArray(value)) {
      return '<div class="workflow-detail-value">' + escapeHtml(value) + '</div>';
    }
    return '<dl class="workflow-detail-facts">' + value.map(function (item) {
      if (!item || typeof item !== "object") return '<div><dt>值</dt><dd>' + escapeHtml(item) + '</dd></div>';
      var key = String(item.key || "指标");
      var detailRow = details && details[key];
      var clickable = detailRow && !detailRow.summary_only && scope;
      var selected = clickable && (activityDetailSelection[scope] || "__all__") === key;
      var inner = '<dt>' + escapeHtml(key) + '</dt><dd>' + escapeHtml(item.value == null ? "后端未上报" : item.value) + '</dd>';
      return clickable
        ? '<button type="button" class="workflow-detail-fact ' + (selected ? "selected" : "") + '" data-detail-scope="' + escapeHtml(scope) + '" data-detail-key="' + escapeHtml(key) + '">' + inner + '</button>'
        : '<div>' + inner + '</div>';
    }).join("") + '</dl>';
  }

  function ioValuePreview(row) {
    if (row.count != null) return row.value_type + " · " + row.count + " 项";
    if (row.value == null) return "null";
    if (typeof row.value === "boolean") return row.value ? "true" : "false";
    if (typeof row.value === "number") return String(row.value);
    var text = String(row.value);
    return text.length > 48 ? text.slice(0, 48) + "…" : text;
  }

  function semanticIoBlock(detail, scope) {
    var fields = detail && (detail[scope + "_semantics"] || detail[scope + "_fields"]) || [];
    var variable = detail && detail[scope + "_variable"];
    var source = detail && detail[scope + "_source"];
    if (!fields.length) {
      return '<div class="workflow-detail-section workflow-semantic-io"><h4>真实' +
        (scope === "output" ? "输出" : "输入") + '字段</h4>' +
        '<div class="workflow-detail-empty">后端未返回可展示的 JSON 字段</div></div>';
    }
    return '<div class="workflow-detail-section workflow-semantic-io"><header><h4>真实' +
      (scope === "output" ? "输出" : "输入") + '字段' +
      (variable ? ' · ' + escapeHtml(variable) : '') + '</h4><code>' + escapeHtml(source || "") + '</code></header>' +
      '<div class="workflow-semantic-list">' + fields.map(function (row) {
        var selected = (activityDetailSelection[scope] || "__all__") === String(row.key);
        return '<button type="button" class="workflow-semantic-field ' + (selected ? "selected" : "") +
          '" data-detail-scope="' + escapeHtml(scope) + '" data-detail-key="' + escapeHtml(row.key) + '">' +
          '<b>' + escapeHtml(row.label || row.key) + '</b><small>' + escapeHtml(row.key) + '</small>' +
          '<span>' + escapeHtml(ioValuePreview(row)) + '</span><code>' + escapeHtml(row.path || "") + '</code></button>';
      }).join("") + '</div>' +
      '</div>';
  }

  function isTacticalIntelligenceActivity(activity, detail) {
    var text = [
      activity && activity.activity_id,
      activity && activity.work_item,
      activity && activity.role,
      detail && detail.activity_id,
      detail && detail.work_item,
      detail && detail.agent_call && detail.agent_call.role,
    ].filter(Boolean).join(" ").toLowerCase();
    return text.indexOf("tactical_intelligence") >= 0 ||
      text.indexOf("tactical intelligence") >= 0 ||
      text.indexOf("战术情报") >= 0;
  }

  function currentScenarioId() {
    // Prefer the workflow submission being rendered so switching the UI
    // scenario dropdown cannot retarget another run's TIA preview.
    return (lastView && lastView.submission && lastView.submission.scenario_id) ||
      (lastView && lastView.scenario_id) ||
      (options.getScenarioId && options.getScenarioId()) ||
      "";
  }

  function absoluteMediaUri(uri) {
    var value = String(uri || "");
    if (!value) return "";
    if (/^https?:\/\//i.test(value) || value.indexOf("/") === 0) return value;
    return "/" + value.replace(/^\/+/, "");
  }

  function isImageAttachment(item) {
    var mime = String(item && item.mime_type || "").toLowerCase();
    var uri = String(item && (item.uri || item.url || item.media_uri) || "");
    return !!uri && (mime.indexOf("image/") === 0 || /\.(png|jpe?g|webp)$/i.test(uri)) &&
      mime.indexOf("svg") < 0;
  }

  function collectOutputAnnotatedAttachments(detail) {
    var bags = [];
    var outputDetail = detail && detail.output_detail || {};
    var value = outputDetail.value && typeof outputDetail.value === "object" ? outputDetail.value : outputDetail;
    bags.push(value.output_attachments, value.attachments, detail && detail.output_attachments);
    (detail && detail.algorithms || []).forEach(function (algo) {
      bags.push(algo && algo.output_attachments);
      (algo && algo.invocations || []).forEach(function (inv) {
        var out = inv && inv.output || {};
        bags.push(out.output_attachments, out.attachments);
      });
    });
    var rows = [];
    bags.forEach(function (bag) {
      if (!Array.isArray(bag)) return;
      bag.forEach(function (item) {
        if (!isImageAttachment(item)) return;
        var meta = item.meta || item.metadata || {};
        var artifact = String(meta.artifact_type || item.artifact_type || "").toLowerCase();
        var name = String(item.name || item.id || "");
        var annotated = artifact.indexOf("annotated") >= 0 ||
          name.indexOf("det") >= 0 ||
          name.indexOf("annotated") >= 0 ||
          name.indexOf("检测") >= 0;
        rows.push({
          item: item,
          annotated: annotated,
          uri: absoluteMediaUri(item.uri || item.url || item.media_uri),
          caption: name || "检测结果帧",
        });
      });
    });
    rows.sort(function (a, b) { return Number(b.annotated) - Number(a.annotated); });
    return rows.length ? rows.slice(0, 2) : null;
  }

  function collectOutputDetections(detail) {
    var bags = [];
    var outputDetail = detail && detail.output_detail || {};
    var value = outputDetail.value && typeof outputDetail.value === "object" ? outputDetail.value : outputDetail;
    bags.push(value.detections, value.perception && value.perception.detections);
    (detail && detail.algorithms || []).forEach(function (algo) {
      var id = String(algo && (algo.algorithm_id || algo.name) || "").toLowerCase();
      if (id && id.indexOf("rtdetr") < 0 && id.indexOf("detector") < 0 && id.indexOf("battlefield") < 0) {
        // still accept detections if present
      }
      bags.push(algo && algo.output && algo.output.detections);
      (algo && algo.invocations || []).forEach(function (inv) {
        bags.push(inv && inv.output && inv.output.detections);
      });
    });
    var dets = [];
    bags.forEach(function (bag) {
      if (!Array.isArray(bag)) return;
      bag.forEach(function (det) {
        if (!det || !det.bbox || det.bbox.length < 4) return;
        dets.push(det);
      });
    });
    return dets;
  }

  function drawDetectionsOnCanvas(imageUri, detections, caption) {
    if (!detections || !detections.length || !imageUri || typeof document === "undefined") return null;
    try {
      var canvas = document.createElement("canvas");
      var ctx = canvas.getContext("2d");
      if (!ctx) return null;
      var img = new Image();
      img.decoding = "async";
      // Same-origin static/preview URIs; keep sync decode via cache when available.
      img.src = imageUri;
      if (!img.complete || !img.naturalWidth) return null;
      canvas.width = img.naturalWidth;
      canvas.height = img.naturalHeight;
      ctx.drawImage(img, 0, 0);
      detections.slice(0, 12).forEach(function (det) {
        var bbox = det.bbox || [];
        var x1 = Number(bbox[0]) || 0;
        var y1 = Number(bbox[1]) || 0;
        var x2 = Number(bbox[2]) || 0;
        var y2 = Number(bbox[3]) || 0;
        var label = String(det.class_name || det.label || "object");
        var conf = Number(det.confidence);
        var text = label + (Number.isFinite(conf) ? (" " + conf.toFixed(2)) : "");
        ctx.lineWidth = Math.max(2, Math.round(canvas.width / 600));
        ctx.strokeStyle = label.indexOf("missile") >= 0 || label.indexOf("coastal") >= 0 ? "#ff4040" : "#00ffff";
        ctx.strokeRect(x1, y1, Math.max(1, x2 - x1), Math.max(1, y2 - y1));
        ctx.font = "14px sans-serif";
        var tw = ctx.measureText(text).width + 8;
        ctx.fillStyle = ctx.strokeStyle;
        ctx.fillRect(x1, Math.max(0, y1 - 18), tw, 18);
        ctx.fillStyle = "#000";
        ctx.fillText(text, x1 + 4, Math.max(12, y1 - 4));
      });
      return {
        image: canvas.toDataURL("image/jpeg", 0.9),
        caption: caption || "RT-DETR 检测锚框",
      };
    } catch (error) {
      return null;
    }
  }

  function liveTacticalAttachmentFrames(scope, detail) {
    var coastal = isCoastalJointScenario(currentScenarioId());
    if (scope === "output") {
      var annotated = collectOutputAnnotatedAttachments(detail);
      if (annotated && annotated.length) {
        var annotatedRows = coastal ? annotated.filter(function (row) {
          var cap = String(row.caption || row.id || "").toLowerCase();
          return cap.indexOf("光电") >= 0 || cap.indexOf("eo") >= 0 || cap.indexOf("cjr-media-03") >= 0;
        }) : annotated;
        if (!annotatedRows.length) annotatedRows = annotated.slice(0, 1);
        return annotatedRows.slice(0, 1).map(function (row) {
          return {
            image: row.uri,
            caption: row.caption + " · 检测锚框",
          };
        });
      }
      var dets = collectOutputDetections(detail);
      if (dets.length) {
        var submission = lastView && lastView.submission || {};
        var sources = coastal
          ? coastalEoImageAttachments(submission.attachments || [])
          : (submission.attachments || []).filter(isImageAttachment).slice(0, 2);
        var drawn = sources.map(function (item, index) {
          var sensorDets = dets.filter(function (det) {
            return !det.sensor_id || String(det.sensor_id) === String(item.id || item.sensor_id || "");
          });
          if (!sensorDets.length) sensorDets = index === 0 ? dets : [];
          return drawDetectionsOnCanvas(
            absoluteMediaUri(item.uri || item.url),
            sensorDets,
            (item.name || item.id || "传感器帧") + " · RT-DETR 锚框"
          );
        }).filter(Boolean);
        if (drawn.length) return drawn;
      }
      return null;
    }
    var submissionIn = lastView && lastView.submission || {};
    var rows = coastal
      ? coastalEoImageAttachments(submissionIn.attachments || [])
      : (submissionIn.attachments || []).filter(isImageAttachment).slice(0, 2);
    if (!rows.length) return null;
    return rows.map(function (item) {
      return {
        image: absoluteMediaUri(item.uri || item.url || item.media_uri),
        caption: (item.name || item.id || "传感器帧") + " · 输入帧",
      };
    });
  }

  function isCoastalJointScenario(scenarioId) {
    return String(scenarioId || "") === "coastal-joint-recon-strike";
  }

  function coastalEoImageAttachments(rows) {
    var list = (rows || []).filter(isImageAttachment);
    var eo = list.filter(function (item) {
      var id = String(item.id || item.sensor_id || "");
      var name = String(item.name || "").toLowerCase();
      var uri = String(item.uri || item.url || "").toLowerCase();
      if (id === "CJR-MEDIA-03" || id.indexOf("CJR-MEDIA-03") === 0) return true;
      if (name.indexOf("光电") >= 0 || name.indexOf("eo") >= 0) return true;
      if (uri.indexOf("coastal-eo") >= 0 || uri.indexOf("wz10-eo") >= 0) return true;
      return false;
    });
    return (eo.length ? eo : list).slice(0, 1);
  }

  function coastalObservePresentationView() {
    // UI-only fallback: coastal Observe shows a single WZ-10 EO frame +
    // 97-class battlefield RT-DETR boxes. Never used for maritime/other scenarios.
    // Presentation boxes from prior 97-class EO run (keep original RT-DETR profile imgsz).
    var eoDets = [
      { sensor_id: "CJR-MEDIA-03", class_name: "missile", confidence: 0.55, bbox: [829.3, 473.4, 886.2, 555.6] },
      { sensor_id: "CJR-MEDIA-03", class_name: "missile", confidence: 0.34, bbox: [759.7, 460.3, 820.7, 540.9] },
      { sensor_id: "CJR-MEDIA-03", class_name: "vehicle", confidence: 0.33, bbox: [715.7, 509.4, 765.3, 544.8] },
      { sensor_id: "CJR-MEDIA-03", class_name: "vehicle", confidence: 0.13, bbox: [767.2, 505.6, 816.5, 540.0] },
    ];
    return {
      workflow_id: "coastal-observe-presentation",
      status: "completed",
      progress_pct: 100,
      terminal: true,
      _presentation: true,
      submission: {
        scenario_id: "coastal-joint-recon-strike",
        stage_transfer: { checkpoint_id: "CJR-CP-IDENTIFY", phase: "OBSERVE" },
        attachments: [
          {
            id: "CJR-MEDIA-03",
            name: "无侦-10 光电 · 沿海导弹阵地",
            mime_type: "image/png",
            uri: "/static/ui-previews/coastal-eo-missile-site.png",
          },
        ],
      },
      orchestration: {
        counts: { completed: 1, total: 1, running: 0 },
        activities: [{
          index: 1,
          activity_id: "coastal-tia-observe",
          role: "tactical_intelligence",
          work_item: "感知识别融合",
          status: "completed",
          agent: "Tactical Intelligence Agent",
          description: "对无侦-10 光电帧运行 97 类战场 RT-DETR，识别沿海导弹阵地外形与候选阵位。",
        }],
      },
      activity_details: {
        "coastal-tia-observe": {
          role: "tactical_intelligence",
          input_detail: {
            summary: "无侦-10 光电识别输入",
            media: ["CJR-MEDIA-03"],
          },
          output_detail: {
            summary: "目标检测输出（97 类 RT-DETR）",
            output_attachments: [
              {
                id: "CJR-MEDIA-03-DET",
                name: "无侦-10 光电 · RT-DETR 锚框",
                mime_type: "image/png",
                uri: "/static/ui-previews/coastal-eo-missile-site-annotated.png",
                meta: { artifact_type: "annotated_detection", sensor_id: "CJR-MEDIA-03" },
              },
            ],
            detections: eoDets,
          },
          algorithms: [{
            algorithm_id: "battlefield_rtdetr_detector",
            name: "RT-DETR 战场目标检测（97 类）",
            status: "completed",
            output: { count: eoDets.length, detections: eoDets },
            output_attachments: [
              {
                id: "CJR-MEDIA-03-DET",
                name: "无侦-10 光电 · RT-DETR 锚框",
                mime_type: "image/png",
                uri: "/static/ui-previews/coastal-eo-missile-site-annotated.png",
                meta: { artifact_type: "annotated_detection" },
              },
            ],
          }],
        },
      },
      backend: { available: true },
    };
  }

  function viewHasTacticalIntelligence(view) {
    var rows = view && view.orchestration && view.orchestration.activities || [];
    var details = view && view.activity_details || {};
    return rows.some(function (row) {
      return isTacticalIntelligenceActivity(row, details[activityKey(row)]);
    });
  }

  function preferLiveCoastalObserveView() {
    var best = null;
    var bestRank = -1;
    Object.keys(viewCache || {}).forEach(function (id) {
      var view = viewCache[id];
      if (!view || view._presentation) return;
      if (!viewHasTacticalIntelligence(view)) return;
      var submission = view.submission || {};
      var scenarioId = submission.scenario_id || "";
      if (scenarioId && !isCoastalJointScenario(scenarioId)) return;
      var checkpoint = String(workflowCheckpoint(submission) || "");
      var rank = 0;
      if (checkpoint.indexOf("CJR-CP-IDENTIFY") >= 0) rank = 3;
      else if (checkpoint.indexOf("CJR-CP-CUE") >= 0) rank = 2;
      else if (checkpoint.indexOf("CJR-CP-") >= 0) rank = 1;
      if (view.terminal || view.status === "completed") rank += 10;
      if (rank > bestRank) {
        bestRank = rank;
        best = view;
      }
    });
    return best;
  }

  function ensurePresentationView(view) {
    var base = view && typeof view === "object" ? view : {};
    var scenarioId = (base.submission && base.submission.scenario_id) ||
      (base.scenario_id) ||
      (options.getScenarioId && options.getScenarioId()) ||
      "";
    if (!isCoastalJointScenario(scenarioId)) return base;
    // The local presentation is only a pre-workflow placeholder.  Once the
    // operator selects any real history item, preserve that workflow even if
    // it has no Tactical Intelligence activity; otherwise ORIENT/DECIDE/ACT
    // are silently replaced by the OBSERVE timeline.
    if (base.workflow_id && !base._presentation) return base;
    var live = preferLiveCoastalObserveView();
    if (live) {
      activeWorkflowId = live.workflow_id || activeWorkflowId;
      if (!workflowId || String(workflowId) === "coastal-observe-presentation") {
        workflowId = live.workflow_id || workflowId;
      }
      return live;
    }
    var presentation = coastalObservePresentationView();
    viewCache[String(presentation.workflow_id)] = presentation;
    if (!activeWorkflowId || String(activeWorkflowId) === "coastal-observe-presentation") {
      activeWorkflowId = presentation.workflow_id;
    }
    if (!workflowId || String(workflowId) === "coastal-observe-presentation") {
      workflowId = presentation.workflow_id;
    }
    return presentation;
  }

  function refreshPresentation() {
    var scenarioId = options.getScenarioId && options.getScenarioId() || "";
    if (!isCoastalJointScenario(scenarioId)) return;
    var live = preferLiveCoastalObserveView();
    if (live) {
      lastView = live;
      lastViewSignature = "";
      activeWorkflowId = live.workflow_id;
      workflowId = live.workflow_id;
      renderTaskHistory();
      renderActivities(live);
      renderActivityDetail(live);
      return;
    }
    if (lastView && viewHasTacticalIntelligence(lastView) && !lastView._presentation) return;
    var view = coastalObservePresentationView();
    lastView = view;
    lastViewSignature = "";
    viewCache[String(view.workflow_id)] = view;
    activeWorkflowId = view.workflow_id;
    workflowId = view.workflow_id;
    // Seed local manifest so 任务执行检查器 shows OBSERVE slot without Gateway.
    runManifest = {
      workflow_ids: [view.workflow_id],
      submissions: [{
        workflow_id: view.workflow_id,
        snapshot: view.submission || {},
      }],
      workflow_views: [{
        workflow_id: view.workflow_id,
        status: view.status || "completed",
        terminal: true,
        result: { cards: (view.orchestration && view.orchestration.activities) || [] },
      }],
    };
    historyRunId = simulationRunId || historyRunId || "coastal-presentation";
    selectedActivityId = "coastal-tia-observe";
    activityTab = "input";
    followCurrentActivity = false;
    setBadge(document.getElementById("wf-status-badge"), "completed");
    var stateEl = document.getElementById("wf-state");
    var idEl = document.getElementById("wf-id");
    var summary = document.getElementById("wf-summary");
    var bar = document.getElementById("wf-progress-bar");
    if (stateEl) stateEl.textContent = statusLabel("completed");
    if (idEl) idEl.textContent = view.workflow_id;
    if (summary) summary.textContent = "沿海观察与识别 · 无侦-10 光电 + 97类 RT-DETR";
    if (bar) bar.style.width = String(view.progress_pct || 100) + "%";
    selectTab("orchestration", false);
    renderTaskHistory();
    renderActivities(view);
    renderActivityDetail(view);
  }

  function tacticalDetectionPreviewBlock(activity, detail, scope) {
    if (!isTacticalIntelligenceActivity(activity, detail)) return "";
    var isOutput = scope === "output";
    var title = isOutput ? "目标检测输出" : "目标检测输入";
    var scenarioId = String(currentScenarioId() || "");
    if (scenarioId === "air-space-sea-carrier-strike") return "";
    var isCoastal = isCoastalJointScenario(scenarioId);
    // Coastal presentation uses a fixed before/after pair throughout the run.
    // Workflow requests and algorithm evidence still contain their real media.
    var frames = null;
    if (isCoastal) {
      frames = isOutput ? [
        {
          image: "/static/ui-previews/coastal-eo-missile-site-annotated.png",
          caption: "无侦-10 光电 · RT-DETR 锚框",
        },
      ] : [
        {
          image: "/static/ui-previews/coastal-eo-missile-site.png",
          caption: "无侦-10 光电 · 沿海导弹阵地",
        },
      ];
    } else {
      frames = isOutput ? [
        {
          image: "/static/ui-previews/attack_boat.png",
          caption: "T+00:36:00 · 攻击艇检测结果",
        },
        {
          image: "/static/ui-previews/fishing_boat.png",
          caption: "T+00:48:00 · 渔船检测结果",
        },
      ] : [
        {
          image: "/static/ui-previews/observe-00-36.png",
          caption: "T+00:36:00 · 高速海面目标光电帧",
        },
        {
          image: "/static/ui-previews/orient-00-48.png",
          caption: "T+00:48:00 · 低速海面目标红外帧",
        },
      ];
    }
    return '<div class="workflow-detection-preview">' +
      '<header><h4>' + escapeHtml(title) + '</h4><span>' + escapeHtml(isOutput ? "检测后" : "检测前") + '</span></header>' +
      '<div class="workflow-detection-grid">' + frames.map(function (frame) {
        return '<figure>' +
          '<img loading="eager" decoding="async" fetchpriority="high" src="' + escapeHtml(frame.image) + '" alt="' + escapeHtml(frame.caption) + '">' +
          '<figcaption>' + escapeHtml(frame.caption) + '</figcaption>' +
        '</figure>';
      }).join("") + '</div>' +
    '</div>';
  }

  function detailDefinitionList(rows) {
    return '<dl class="workflow-detail-definition">' + rows.map(function (row) {
      return '<div><dt>' + escapeHtml(row[0]) + '</dt><dd>' + escapeHtml(provided(row[1])) + '</dd></div>';
    }).join("") + '</dl>';
  }

  function compactValue(value) {
    if (value == null || value === "") return null;
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
  }

  function usageWithoutTiming(value) {
    if (!value || typeof value !== "object" || Array.isArray(value)) return value;
    var timingKeys = {
      duration_ms: true,
      latency_ms: true,
      elapsed_ms: true,
      inference_ms: true,
      runtime_ms: true,
    };
    var result = {};
    Object.keys(value).forEach(function (key) {
      if (!timingKeys[key]) result[key] = value[key];
    });
    return Object.keys(result).length ? result : null;
  }

  function algorithmDefinitionRows(row) {
    var rows = [["算法 ID", row.algorithm_id]];
    if (row.version) rows.push(["版本", row.version]);
    if (row.agent) rows.push(["执行 Agent", row.agent]);
    if (row.backend_type) rows.push(["后端类型", modeLabel(row.backend_type)]);
    if (row.execution_mode && row.execution_mode !== "unspecified") rows.push(["执行模式", modeLabel(row.execution_mode)]);
    if (row.task) rows.push(["算法任务", row.task]);
    if (row.reason) rows.push(["选择原因", row.reason]);
    rows.push([
      "算法耗时",
      positiveDuration(row.duration_ms || row.latency_ms) > 0
        ? formatDuration(row.duration_ms || row.latency_ms)
        : "算法未单独上报耗时",
    ]);
    if (row.duration_source === "activity_duration_fallback") {
      rows.push(["耗时来源", "活动耗时回填（算法服务未单独上报）"]);
    }
    if ((row.evidence_refs || []).length) rows.push(["运行证据", row.evidence_refs.join(", ")]);
    return rows;
  }

  function algorithmCoverageDefinitionRows(row) {
    var rows = algorithmDefinitionRows(row).slice();
    if ((row.assigned_agents || []).length) rows.push(["负责 Agent", compactSummary(row.assigned_agents)]);
    if (row.input_summary) rows.push(["输入摘要", compactSummary(row.input_summary)]);
    if (row.result_summary) rows.push(["结果摘要", compactSummary(row.result_summary)]);
    if (row.flops != null) rows.push(["FLOPs", compactValue(row.flops)]);
    if (row.tier) rows.push(["层级", row.tier === "engineering" ? "工程模型" : row.tier]);
    return rows;
  }

  function algorithmInvocationBlock(row) {
    var invocations = Array.isArray(row.invocations) ? row.invocations : [];
    if (!invocations.length) return "";
    return '<div class="workflow-algorithm-invocations">' + invocations.map(function (item, index) {
      var inputPayload = item.input == null ? item.inputs : item.input;
      var outputPayload = item.output == null ? item.outputs : item.output;
      if (inputPayload === undefined) inputPayload = null;
      if (outputPayload === undefined) outputPayload = null;
      var title = "#" + (index + 1) + " " + (item.task || item.request_id || item.algorithm_id || "调用");
      var meta = [
        item.request_id ? "request_id=" + item.request_id : "",
        item.trace_id ? "trace_id=" + item.trace_id : "",
        positiveDuration(item.duration_ms || item.latency_ms) > 0
          ? "耗时 " + formatDuration(item.duration_ms || item.latency_ms)
          : "耗时未上报",
      ].filter(Boolean).join(" · ");
      var invocationRows = [
        ["后端类型", item.backend_type ? modeLabel(item.backend_type) : null],
        ["执行模式", item.execution_mode ? modeLabel(item.execution_mode) : null],
        ["选择原因", item.reason],
        ["耗时", positiveDuration(item.duration_ms || item.latency_ms) > 0 ? formatDuration(item.duration_ms || item.latency_ms) : null],
        ["耗时来源", item.duration_source === "activity_duration_fallback" ? "活动耗时回填（算法服务未单独上报）" : null],
      ];
      var usageMetrics = usageWithoutTiming(item.usage);
      if (usageMetrics) invocationRows.push(["服务端指标", compactValue(usageMetrics)]);
      return '<details><summary><b>' + escapeHtml(title) + '</b><span>' + escapeHtml(meta) + '</span></summary>' +
        detailDefinitionList(invocationRows) +
        '<div class="workflow-algorithm-io-grid">' +
          '<div><h5>算法输入</h5><pre>' + escapeHtml(JSON.stringify(inputPayload, null, 2)) + '</pre></div>' +
          '<div><h5>算法输出</h5><pre>' + escapeHtml(JSON.stringify(outputPayload, null, 2)) + '</pre></div>' +
        '</div></details>';
    }).join("") + '</div>';
  }

  function renderActivityDetail(view) {
    var root = document.getElementById("wf-activity-detail");
    var title = document.getElementById("wf-detail-title");
    var badge = document.getElementById("wf-detail-status");
    if (!root || !title || !badge) return;
    view = ensurePresentationView(view);
    if (view && view._presentation) lastView = view;
    view = buildTimelineView(view);
    var rows = view && view.orchestration && view.orchestration.activities || [];
    var activity = rows.find(function (row) { return activityKey(row) === selectedActivityId; });
    var details = view && view.activity_details || {};
    var detail = activity && details[activityKey(activity)];
    document.querySelectorAll("[data-activity-tab]").forEach(function (button) {
      var selected = button.dataset.activityTab === activityTab;
      button.classList.toggle("active", selected);
      button.setAttribute("aria-selected", String(selected));
    });
    if (!activity) {
      title.textContent = "请选择活动";
      badge.textContent = "未选择";
      badge.className = "status-chip neutral";
      root.innerHTML = '<div class="workflow-detail-empty">尚无活动详情</div>';
      return;
    }
    var sequenceContainer = activity.type === "sequence" || /activatity-\d+-sequence$/i.test(activity.activity_id || "");
    title.textContent = sequenceContainer ? "顺序流程容器" : (activity.role || activity.work_item || activity.activity_id || "执行项");
    badge.textContent = statusLabel(activity.status);
    badge.className = "status-chip " + (activity.status === "completed" ? "success" : activity.status === "running" ? "info" : activity.status === "failed" ? "danger" : "neutral");
    if (!detail) {
      root.innerHTML = '<div class="workflow-detail-empty">后端未上报该活动的详情记录</div>';
      return;
    }
    if (activityTab === "input") {
      root.innerHTML = tacticalDetectionPreviewBlock(activity, detail, "input") +
        semanticIoBlock(detail, "input") +
        '<div class="workflow-detail-section">' +
        detailJsonBlock(detail.input_detail, "input") + '</div>';
      return;
    }
    if (activityTab === "output") {
      root.innerHTML = tacticalDetectionPreviewBlock(activity, detail, "output") +
        semanticIoBlock(detail, "output") +
        '<div class="workflow-detail-section">' +
        detailJsonBlock(detail.output_detail, "output") + '</div>';
      return;
    }
    if (activityTab === "call") {
      var call = detail.agent_call || {};
      var callRoleLabel = activityAgentDisplayName(call.role, activityRequiredSkills(activity), workflowPhaseContext(view)) || call.role;
      root.innerHTML = '<div class="workflow-detail-section"><h4>Agent 调用</h4>' + detailDefinitionList([
        ["Agent 类型", callRoleLabel], ["后端角色", call.role], ["Agent", call.agent],
        ["执行模式", call.execution_mode ? modeLabel(call.execution_mode) : null],
        ["Agent调用耗时", formatDuration(call.agent_duration_ms || call.duration_ms)],
        ["调度窗口耗时", formatDuration(call.dispatch_duration_ms)],
        ["兼容耗时字段", formatDuration(call.duration_ms)],
        ["开始时间", detail.started_at], ["结束时间", detail.finished_at],
      ]) + '</div>';
      return;
    }
    if (activityTab === "algorithm") {
      var algorithms = detail.algorithms || [];
      root.innerHTML = algorithms.length ? '<div class="workflow-detail-algorithms">' + algorithms.map(function (row) {
        var runtimeObserved = !!row.runtime_observed;
        return '<article class="' + (runtimeObserved ? "verified" : "declared") + '"><header><b>' + escapeHtml(row.name || row.algorithm_id) + '</b><span>' + escapeHtml(statusLabel(row.status)) + '</span></header>' +
          detailDefinitionList(algorithmDefinitionRows(row)) + algorithmInvocationBlock(row) + '</article>';
      }).join("") + '</div>' : '<div class="workflow-detail-empty">后端未上报该活动的算法调用；活动完成只表示流程节点完成</div>';
      return;
    }
    var traceEvents = detail.trace_events || [];
    root.innerHTML = '<div class="workflow-detail-section"><h4>依赖与证据</h4>' + detailDefinitionList([
      ["活动 ID", detail.activity_id], ["工作项", detail.work_item],
      ["显式依赖", (detail.depends_on || []).join(", ") || null],
      ["证据引用", (detail.evidence_refs || []).join(", ") || null],
    ]) + '</div><div class="workflow-detail-section"><h4>关联执行事件</h4>' +
      (traceEvents.length ? '<div class="workflow-detail-events">' + traceEvents.map(function (event) {
        return '<div><time>' + escapeHtml(event.timestamp || "后端未上报") + '</time><b>' + escapeHtml(event.event) +
          '</b><span>' + escapeHtml([event.agent, event.message].filter(Boolean).join(" · ") || "无附加消息") + '</span></div>';
      }).join("") + '</div>' : '<div class="workflow-detail-empty">后端未上报该活动的执行事件</div>') + '</div>';
  }

  function buildTimelineView(view) {
    if (!view || !view.workflow_id || !runManifest) return view;
    var currentCheckpoint = workflowCheckpoint(view.submission || {});
    var coastalExecutionCheckpoints = ["CJR-CP-ENGAGE", "CJR-CP-CLOSE"];
    if (coastalExecutionCheckpoints.indexOf(String(currentCheckpoint || "")) < 0) return view;

    var ids = (runManifest.workflow_ids || []).map(String);
    if (ids.indexOf(String(view.workflow_id)) < 0) ids.push(String(view.workflow_id));
    var candidates = ids.map(function (id) { return viewCache[id]; }).filter(function (candidate) {
      return candidate && coastalExecutionCheckpoints.indexOf(
        String(workflowCheckpoint(candidate.submission || {}) || "")
      ) >= 0;
    });
    if (candidates.length < 2) return view;

    var combinedActivities = [];
    var combinedTrace = [];
    var combinedDetails = {};
    candidates.forEach(function (candidate) {
      var candidateId = String(candidate.workflow_id || "");
      var phaseContext = workflowPhaseContext(candidate);
      var activities = candidate.orchestration && candidate.orchestration.activities || [];
      activities.forEach(function (activity) {
        var sourceKey = String(activity.activity_id || activity.work_item || ("activity-" + activity.index));
        var timelineKey = candidateId + "::" + sourceKey;
        combinedActivities.push(Object.assign({}, activity, {
          index: combinedActivities.length + 1,
          _timeline_activity_key: timelineKey,
          _timeline_workflow_id: candidateId,
          _timeline_phase_context: phaseContext,
        }));
        var details = candidate.activity_details || {};
        var detail = details[sourceKey] || details[String(activity.activity_id || "")] ||
          details[String(activity.work_item || "")];
        if (detail) combinedDetails[timelineKey] = detail;
      });
      (candidate.orchestration && candidate.orchestration.trace || []).forEach(function (event) {
        combinedTrace.push(Object.assign({_timeline_workflow_id: candidateId}, event));
      });
    });

    return Object.assign({}, view, {
      orchestration: Object.assign({}, view.orchestration || {}, {
        activities: combinedActivities,
        trace: combinedTrace,
        counts: {
          total: combinedActivities.length,
          completed: combinedActivities.filter(function (item) { return item.status === "completed"; }).length,
          running: combinedActivities.filter(function (item) { return item.status === "running"; }).length,
          failed: combinedActivities.filter(function (item) { return item.status === "failed" || item.status === "error"; }).length,
        },
      }),
      activity_details: combinedDetails,
    });
  }

  function renderActivities(view) {
    var root = document.getElementById("wf-activity-list");
    var traceRoot = document.getElementById("wf-trace-list");
    if (!root || !traceRoot) return;
    view = ensurePresentationView(view);
    if (view && view._presentation) {
      lastView = view;
      activeWorkflowId = view.workflow_id;
      workflowId = view.workflow_id;
      viewCache[String(view.workflow_id)] = view;
    }
    view = buildTimelineView(view);
    var orchestration = view && view.orchestration || {};
    var rows = orchestration.activities || [];
    var currentActivity = view && view.current_activity;
    var explicitCurrent = currentActivity && typeof currentActivity === "object"
      ? (currentActivity.activity_id || currentActivity.work_item) : currentActivity;
    if (followCurrentActivity && rows.length) {
      var current = rows.find(function (item) {
        return explicitCurrent && [item.activity_id, item.work_item].map(String).indexOf(String(explicitCurrent)) >= 0;
      }) || rows.find(function (item) { return item.status === "running"; }) || rows[rows.length - 1];
      selectedActivityId = activityKey(current);
    } else if (!rows.some(function (item) { return activityKey(item) === selectedActivityId; })) {
      selectedActivityId = rows.length ? activityKey(rows[0]) : null;
    }
    var count = document.getElementById("wf-activity-count");
    if (count) count.textContent = rows.length + " 项";
    var phaseContext = workflowPhaseContext(view);
    function activityDescription(item, sequenceContainer, phaseContext) {
      if (sequenceContainer) return "按 BPEL 顺序执行子活动。";
      var key = String(item.role || item.work_item || item.activity_id || "").toLowerCase();
      var skills = activityRequiredSkills(item);
      if (item.description || item.summary) return item.description || item.summary;
      if (key.indexOf("tactical_intelligence") >= 0 || key.indexOf("recon") >= 0) {
        return "汇聚传感器观测与算法输出，完成目标初始发现、识别线索整理和态势信息共享。";
      }
      if (key.indexOf("track_threat") >= 0 || key.indexOf("track") >= 0) {
        if (skills.indexOf("threat_ranking") >= 0) {
          return "读取已形成航迹，计算威胁等级、目标优先级和后续处置关注点。";
        }
        if (skills.indexOf("trajectory_tracking") >= 0 && phaseContext && phaseContext.ooda === "OBSERVE") {
          return "观察阶段调用跟踪 Agent，把感知识别结果固定成初始航迹、位置和后续研判输入。";
        }
        if (skills.indexOf("trajectory_tracking") >= 0) {
          return "持续维护目标航迹，融合当前观测并输出稳定航迹状态。";
        }
        if (phaseContext && phaseContext.ooda === "OBSERVE") {
          return "观察阶段调用跟踪 Agent，把感知识别结果固定成初始航迹、位置和后续研判输入。";
        }
        if (phaseContext && phaseContext.ooda === "ORIENT") {
          return "研判阶段调用跟踪 Agent，持续维护航迹并评估威胁等级、优先级和后续跟踪需求。";
        }
        return "生成并维护目标航迹，评估威胁等级、目标优先级和后续跟踪需求。";
      }
      if (key.indexOf("task_scheduling") >= 0 || key.indexOf("resource") >= 0 || key.indexOf("sched") >= 0) {
        return "根据当前态势分配侦察、跟踪和打击资源，必要时重排平台与算法任务。";
      }
      if (key.indexOf("decision") >= 0 || key.indexOf("planning") >= 0 || key.indexOf("plan") >= 0) {
        return "形成候选处置方案，比较行动选项、时间窗口和目标优先级。";
      }
      if (key.indexOf("compliance") >= 0 || key.indexOf("authorization") >= 0 || key.indexOf("roe") >= 0) {
        return "检查交战规则、授权条件和附带风险，确认是否允许进入执行环节。";
      }
      if (key.indexOf("closed_loop") >= 0 || key.indexOf("execute") >= 0 || key.indexOf("assess") >= 0) {
        return "下发执行指令、监控武器或平台动作，并根据效果评估决定结束或重规划。";
      }
      return "执行当前工作流活动，并把输入、输出、调用和证据回写到本轮任务记录。";
    }
    root.innerHTML = rows.length ? rows.map(function (item) {
      var state = item.status || "pending";
      var sequenceContainer = item.type === "sequence" || /activatity-\d+-sequence$/i.test(item.activity_id || "");
      var itemPhaseContext = item._timeline_phase_context || phaseContext;
      var title = activityDisplayTitle(item, sequenceContainer, itemPhaseContext);
      var executor = sequenceContainer
        ? "Commander 流程控制 · " + (item.activity_id || item.work_item || "内部节点")
        : (item.agent || "Agent 未分配");
      var dependency = (item.depends_on || []).length ? " · 依赖 " + item.depends_on.join(", ") : "";
      var description = activityDescription(item, sequenceContainer, phaseContext);
      var detail = view && view.activity_details && view.activity_details[activityKey(item)];
      var timing = activityTimingLabel(item, detail);
      var itemPhaseLabel = itemPhaseContext.label || "阶段未上报";
      return '<button type="button" class="workflow-activity ' + escapeHtml(state) + (activityKey(item) === selectedActivityId ? " selected" : "") +
        '" data-activity-id="' + escapeHtml(activityKey(item)) + '" aria-pressed="' + (activityKey(item) === selectedActivityId) + '">' +
        '<span class="workflow-step-index">' + String(item.index || 0).padStart(2, "0") + '</span>' +
        '<span class="workflow-activity-body"><b>' + escapeHtml(title) + '</b>' +
        '<small class="workflow-activity-agent">' + escapeHtml(executor) + escapeHtml(dependency) + '</small>' +
        '<small class="workflow-activity-phase">' + escapeHtml(itemPhaseLabel) + '</small>' +
        (timing ? '<small class="workflow-activity-timing">' + escapeHtml(timing) + '</small>' : '') +
        '<small class="workflow-activity-desc">' + escapeHtml(description) + '</small>' +
        recoveryActivityTag(item, view) +
        (item.error ? '<em>' + escapeHtml(item.error) + '</em>' : '') +
        '<span class="workflow-activity-meta"><span class="workflow-state-tag">' + escapeHtml(statusLabel(state)) + '</span></span></span>' +
      '</button>';
    }).join("") : '<div class="workflow-empty">未返回执行计划</div>';
    var selectedActivity = rows.find(function (item) {
      return activityKey(item) === selectedActivityId;
    });
    document.dispatchEvent(new CustomEvent("amos:workflow-activity-context", {
      detail: selectedActivity ? {
        activity_id: activityKey(selectedActivity),
        activity_title: activityDisplayTitle(
          selectedActivity,
          selectedActivity.type === "sequence" || /activatity-\d+-sequence$/i.test(selectedActivity.activity_id || ""),
          phaseContext
        ),
        status: selectedActivity.status || "pending",
        ooda: (selectedActivity._timeline_phase_context || phaseContext).ooda,
        f2: (selectedActivity._timeline_phase_context || phaseContext).f2,
        label: (selectedActivity._timeline_phase_context || phaseContext).label,
      } : null,
    }));

    var trace = (orchestration || {}).trace || [];
    traceRoot.innerHTML = trace.length ? trace.map(function (item) {
      var traceRole = activityRoleDisplayName(item.role, [], phaseContext) || item.role;
      var traceMeta = [traceRole, item.agent, item.work_item, item.message].filter(Boolean).join(" · ");
      return '<div class="workflow-trace-row"><span>' + escapeHtml(item.timestamp || "—") + '</span><b>' + escapeHtml(item.event) + '</b><small>' +
        escapeHtml(traceMeta) + '</small></div>';
    }).join("") : '<div class="workflow-empty">未返回执行事件</div>';
    if (view && view._presentation) renderTaskHistory();
    renderActivityDetail(view);
  }

  function renderResults(result) {
    var warnings = document.getElementById("wf-warning-list");
    var cards = document.getElementById("wf-result-cards");
    var associationRoot = document.getElementById("wf-association-list");
    var analysisRoot = document.getElementById("wf-analysis-summary");
    if (!warnings || !cards || !associationRoot || !analysisRoot) return;
    var warningRows = (result || {}).warnings || [];
    warnings.hidden = !warningRows.length;
    warnings.innerHTML = warningRows.map(function (item) { return '<div><b>警告</b> ' + escapeHtml(item) + '</div>'; }).join("");

    var cardRows = (result || {}).cards || [];
    cards.innerHTML = cardRows.length ? cardRows.map(function (card) {
      var facts = card.facts || [];
      return '<article class="workflow-result-card ' + escapeHtml(card.status || "pending") + '">' +
        '<header><b>' + escapeHtml(card.role || card.work_item || card.activity_id || "分项结果") + '</b><span>' + escapeHtml(modeLabel(card.execution_mode)) + '</span></header>' +
        '<small>' + escapeHtml(card.agent || "Agent 未标注") + ' · ' + escapeHtml(statusLabel(card.status)) + '</small>' +
        '<div class="workflow-facts">' + (facts.length ? facts.map(function (fact) {
          return '<span><small>' + escapeHtml(fact.key) + '</small><b>' + escapeHtml(fact.value) + '</b></span>';
        }).join("") : '<em>未返回结构化指标</em>') + '</div>' +
        (card.error ? '<div class="workflow-card-error">' + escapeHtml(card.error) + '</div>' : '') +
      '</article>';
    }).join("") : '<div class="workflow-empty">未返回分项结果</div>';

    var analysis = (result || {}).analysis || {};
    var summary = analysis.summary || {};
    var ranking = analysis.attention_ranking || [];
    analysisRoot.innerHTML = Object.keys(analysis).length ?
      '<div class="workflow-analysis-metrics">' +
        '<span><small>返回航迹</small><b>' + escapeHtml(summary.track_count != null ? summary.track_count : (analysis.tracks || []).length) + '</b></span>' +
        '<span><small>风险排序</small><b>' + escapeHtml(ranking.length) + '</b></span>' +
        '<span><small>平台影响</small><b>' + escapeHtml(summary.asset_impact_count != null ? summary.asset_impact_count : (analysis.asset_impacts || []).length) + '</b></span>' +
        '<span><small>已应用</small><b>' + escapeHtml((result || {}).applied_count || 0) + '</b></span>' +
      '</div>' +
      (ranking.length ? '<div class="workflow-ranking">' + ranking.slice(0, 8).map(function (item, index) {
        return '<div><span>' + escapeHtml(index + 1) + '</span><b>' + escapeHtml(item.track_id || item.entity_id || "未标识航迹") + '</b>' +
          '<small>' + escapeHtml(item.level || "unknown") + (item.score == null ? "" : " · " + escapeHtml(Number(item.score).toFixed(2))) + '</small></div>';
      }).join("") + '</div>' : '') :
      '<div class="workflow-empty">未返回分析结果</div>';
    var associations = analysis.associations || [];
    associationRoot.innerHTML = associations.length ? associations.map(function (item) {
      return '<div class="workflow-association ' + escapeHtml(item.status || "unmatched") + '">' +
        '<b>' + escapeHtml(item.backend_track_id || "未标识后端航迹") + '</b><span>→</span><b>' + escapeHtml(item.amos_track_id || "未关联") + '</b>' +
        '<small>' + escapeHtml(item.method || "unknown") + (item.distance_nm == null ? "" : " · " + escapeHtml(item.distance_nm) + " NM") + '</small>' +
      '</div>';
    }).join("") : '<div class="workflow-empty">未返回航迹关联</div>';
  }

  function provided(value, formatter) {
    if (value == null || value === "") return "未上报";
    return formatter ? formatter(value) : String(value);
  }

  function compactSummary(value) {
    if (value == null || value === "") return "未上报";
    if (Array.isArray(value)) {
      return value.map(function (item) {
        return item && typeof item === "object" ? String(item.key || "指标") + "=" + String(item.value == null ? "—" : item.value) : String(item);
      }).join("；") || "未上报";
    }
    if (typeof value === "object") {
      return Object.keys(value).slice(0, 5).map(function (key) { return key + "=" + String(value[key]); }).join("；") || "未上报";
    }
    return String(value);
  }

  function renderAlgorithmCoverage(algorithms) {
    var root = document.getElementById("wf-algorithm-coverage");
    if (!root) return;
    algorithms = algorithms || {};
    var rows = (algorithms.items || []).filter(function (row) {
      return row.execution_status || row.status === "executing" || row.status === "verified";
    });
    var executingCount = rows.filter(function (row) { return row.status === "executing"; }).length;
    var verifiedCount = rows.filter(function (row) { return row.status === "verified"; }).length;
    var counts = algorithms.counts || {};
    root.innerHTML =
      '<div class="workflow-v2-summary">' +
        '<span><small>场景声明</small><b>' + escapeHtml(provided(counts.planned || counts.total)) + '</b></span>' +
        '<span><small>后端已调用</small><b>' + escapeHtml(rows.length) + '</b></span>' +
        '<span><small>执行中</small><b>' + escapeHtml(executingCount) + '</b></span>' +
        '<span><small>执行成功</small><b>' + escapeHtml(verifiedCount) + '</b></span>' +
      '</div>' +
      '<div class="workflow-algorithm-list">' + (rows.length ? rows.map(function (row) {
        var subtitle = row.tier === "engineering" ? "工程模型" : "核心算法";
        if (row.agent) subtitle += " · 执行 Agent " + row.agent;
        return '<article class="workflow-algorithm ' + escapeHtml(row.status || "declared") + '">' +
          '<header><b>' + escapeHtml((row.requirement_id ? row.requirement_id + " · " : "") + (row.name || row.algorithm_id)) + '</b><span>' + escapeHtml(statusLabel(row.status)) + '</span></header>' +
          '<small>' + escapeHtml(subtitle) + '</small>' +
          detailDefinitionList(algorithmCoverageDefinitionRows(row)) +
          algorithmInvocationBlock(row) +
          (row.evidence_refs && row.evidence_refs.length ? '<footer>证据 ' + escapeHtml(row.evidence_refs.join(", ")) + '</footer>' : '') +
        '</article>';
      }).join("") : '<div class="workflow-empty">本次后端工作流未上报实际算法调用；场景声明不会被当作已执行算法显示</div>') + '</div>';
  }

  function renderFunctionPoints(functionPoints) {
    var root = document.getElementById("wf-function-points");
    if (!root) return;
    functionPoints = functionPoints || {};
    var counts = functionPoints.counts || {};
    var rows = functionPoints.items || [];
    if (!selectedFunctionPointId && rows.length) selectedFunctionPointId = rows[0].function_point_id;
    var selected = rows.filter(function (row) { return row.function_point_id === selectedFunctionPointId; })[0] || rows[0];
    function algorithmText(items) { return (items || []).map(function (item) { return item.algorithm_id + (item.onnx_model_provided ? "（ONNX 已提供）" : ""); }).join("；") || "未映射"; }
    root.innerHTML =
      '<div class="workflow-v2-summary">' +
        '<span><small>全部功能点</small><b>' + escapeHtml(provided(counts.total)) + '</b></span>' +
        '<span><small>场景计划</small><b>' + escapeHtml(provided(counts.planned)) + '</b></span>' +
        '<span><small>执行中</small><b>' + escapeHtml(provided(counts.executing)) + '</b></span>' +
        '<span><small>已验证</small><b>' + escapeHtml(provided(counts.verified)) + '</b></span>' +
        '<span><small>条件分支</small><b>' + escapeHtml(provided(counts.conditional)) + '</b></span>' +
      '</div>' +
      '<div class="workflow-function-grid">' + (rows.length ? rows.map(function (row) {
        return '<button type="button" data-function-point-id="' + escapeHtml(row.function_point_id) + '" class="workflow-function-point ' + escapeHtml(row.status || "declared") + (row.function_point_id === selectedFunctionPointId ? ' selected' : '') + '">' +
          '<span>' + escapeHtml(row.function_point_id) + '</span><b>' + escapeHtml(row.name || row.function_point_id) + '</b>' +
          '<small>' + escapeHtml(statusLabel(row.status)) + (row.category ? ' · ' + escapeHtml(row.category) : '') + '</small></button>';
      }).join("") : '<div class="workflow-empty">当前场景未声明功能点</div>') + '</div>' +
      (selected ? '<article class="workflow-algorithm declared"><header><b>' + escapeHtml(selected.function_point_id + ' · ' + selected.name) + '</b><span>' + escapeHtml(statusLabel(selected.status)) + '</span></header><dl>' +
        '<dt>阶段</dt><dd>' + escapeHtml((selected.ooda_phase || "—") + ' / ' + (selected.f2t2ea_stage || selected.category || "—")) + '</dd>' +
        '<dt>关联技能 / Agent</dt><dd>' + escapeHtml((selected.skills || []).map(function (s) { return s.name || s.skill_id; }).join("；") || "未映射") + ' / ' + escapeHtml((selected.agents || []).join("、") || "未映射") + '</dd>' +
        '<dt>候选算法</dt><dd>' + escapeHtml(algorithmText(selected.candidate_algorithms)) + '</dd>' +
        '<dt>本次实际选用</dt><dd>' + escapeHtml((selected.actual_algorithms || []).map(function (a) { return a.algorithm_id + ' · ' + statusLabel(a.status); }).join("；") || "本次尚无可关联调用") + '</dd></dl></article>' : '');
    root.onclick = function (event) {
      var button = event.target.closest("[data-function-point-id]");
      if (!button) return;
      selectedFunctionPointId = button.dataset.functionPointId;
      renderFunctionPoints(functionPoints);
    };
  }

  function renderExecutionGraph(graph) {
    var root = document.getElementById("wf-execution-graph");
    if (!root) return;
    graph = graph || {};
    var edges = graph.edges || [];
    root.hidden = !edges.length;
    root.innerHTML = edges.length ? '<div class="workflow-graph-edges">' + edges.map(function (edge) {
        return '<span>' + escapeHtml(edge.source) + ' → ' + escapeHtml(edge.target) + '</span>';
      }).join("") + '</div>' : "";
  }

  function renderProvenance(provenance) {
    var root = document.getElementById("wf-provenance");
    if (!root) return;
    provenance = provenance || {};
    var inputs = provenance.inputs || [];
    var activities = provenance.activities || [];
    root.innerHTML =
      '<div class="workflow-provenance-head">' +
        '<span><small>Run ID</small><b>' + escapeHtml(provided(provenance.run_id)) + '</b></span>' +
        '<span><small>Workflow ID</small><b>' + escapeHtml(provided(provenance.workflow_id)) + '</b></span>' +
        '<span><small>快照序号</small><b>' + escapeHtml(provided(provenance.snapshot_sequence)) + '</b></span>' +
      '</div>' +
      '<div class="workflow-provenance-list">' +
        (inputs.length ? inputs.map(function (row) {
          var checksum = row.checksum && row.checksum.value;
          return '<div><b>输入 · ' + escapeHtml(row.id || "未标识") + '</b><small>' + escapeHtml(row.kind || "data") + ' · SHA256 ' + escapeHtml(checksum ? String(checksum).slice(0, 8) : "未上报") + '</small></div>';
        }).join("") : '<div class="workflow-empty">无输入证据引用</div>') +
        (activities.length ? activities.map(function (row) {
          return '<div><b>输出 · ' + escapeHtml(row.activity_id || row.work_item || "未标识活动") + '</b><small>' +
            escapeHtml(provided(row.agent)) + ' · ' + escapeHtml(statusLabel(row.status)) +
            (row.algorithm_ids && row.algorithm_ids.length ? ' · ' + escapeHtml(row.algorithm_ids.join(", ")) : '') + '</small></div>';
        }).join("") : '') +
      '</div>';
  }

  function renderPerformanceMetrics(metrics) {
    var root = document.getElementById("wf-performance-metrics");
    if (!root) return;
    metrics = metrics || {};
    var rows = [
      ["工作流耗时", provided(metrics.workflow_duration_ms, formatDuration)],
      ["活动累计耗时", provided(metrics.activity_duration_total_ms, formatDuration)],
      ["调用尝试", provided(metrics.agent_call_attempts)],
      ["成功调用", provided(metrics.agent_call_completed)],
      ["失败调用", provided(metrics.agent_call_failed)],
      ["实际重试", provided(metrics.retry_count)],
      ["吞吐", provided(metrics.throughput)],
      ["恢复时间", provided(metrics.recovery_time_ms, formatDuration)],
    ];
    root.innerHTML = '<div class="workflow-metric-grid">' + rows.map(function (row) {
      return '<span><small>' + escapeHtml(row[0]) + '</small><b>' + escapeHtml(row[1]) + '</b></span>';
    }).join("") + '</div>';
  }

  function renderEvidenceViews(view) {
    view = view || {};
    renderAlgorithmCoverage(view.algorithms);
    renderFunctionPoints(view.function_points);
    renderExecutionGraph(view.execution_graph);
    renderProvenance(view.provenance);
    renderPerformanceMetrics(view.metrics);
  }

  function processActiveView(view) {
    if (!view || String(view.workflow_id || "") !== String(activeWorkflowId || "")) return;
    var analysis = view.result && view.result.analysis || {};
    var analysisSignature = JSON.stringify(analysis);
    if ((!view.run || view.run.current !== false) && Object.keys(analysis).length &&
        analysisSignature !== activeAnalysisSignature && options.onAnalysis) {
      activeAnalysisSignature = analysisSignature;
      options.onAnalysis(analysis);
    }
    if (!view.terminal) return;
    stopPolling();
    refreshRunHistory(true);
    var terminalKey = (view.workflow_id || "") + ":" + view.status;
    if (terminalKey !== notifiedTerminalKey) {
      notifiedTerminalKey = terminalKey;
      if (options.onTerminal) options.onTerminal(view);
    }
  }

  function renderView(view) {
    if (!view) return;
    var viewSignature = JSON.stringify(view);
    if (viewSignature === lastViewSignature) return;
    lastViewSignature = viewSignature;
    lastView = view;
    workflowId = view.workflow_id || workflowId;
    if (view.workflow_id) viewCache[String(view.workflow_id)] = view;
    workflowRunId = view.run && view.run.run_id ||
      view.submission && view.submission.run_id || workflowRunId;
    if (activeWorkflowId) sessionStorage.setItem("amos.workflow.current", activeWorkflowId);
    renderTaskHistory();
    setBadge(document.getElementById("wf-status-badge"), view.run && view.run.current === false ? "stale_run" : view.status);
    var stateEl = document.getElementById("wf-state");
    var idEl = document.getElementById("wf-id");
    var bar = document.getElementById("wf-progress-bar");
    var summary = document.getElementById("wf-summary");
    if (stateEl) stateEl.textContent = statusLabel(view.status);
    if (idEl) idEl.textContent = workflowId || "—";
    if (bar) bar.style.width = Math.max(0, Math.min(100, Number(view.progress_pct || 0))) + "%";
    var counts = (view.orchestration || {}).counts || {};
    if (summary) summary.textContent = view.backend && !view.backend.available
      ? "分析服务不可用：" + errorMessage(view.backend.error)
      : (view.run && view.run.current === false
          ? "该任务属于上一轮仿真，结果未写入当前态势"
          : "已完成 " + (counts.completed || 0) + "/" + (counts.total || 0) + " · " + statusLabel(view.status));
    renderSubmission(view.submission);
    renderActivities(view);
    renderAgentRecovery(view);
    renderResults(view.result);
    renderEvidenceViews(view);
    document.dispatchEvent(new CustomEvent("amos:workflow-view", {detail: view}));
    var resume = document.getElementById("btn-workflow-resume");
    if (resume) resume.hidden = !(view.recovery && view.recovery.can_resume);
    processActiveView(view);
  }

  async function loadView(id, generation) {
    if (!id) return null;
    // Re-entrancy guard: when the upstream gateway is slow, a new poll must
    // NOT fire while the previous request is still in flight — otherwise
    // requests pile up on the server (one waitress worker each) and every
    // other dashboard action, including operator sim commands, starves.
    if (viewLoadInFlight) return null;
    viewLoadInFlight = true;
    try {
      var previous = viewCache[String(id)];
      // Automatic polling checks lifecycle first. Refresh activity details at
      // a bounded interval and immediately fetch the verified terminal result.
      if (generation != null && previous && API.getWorkflowBrief) {
        var brief = await API.getWorkflowBrief(id);
        if (generation !== viewGeneration || String(id) !== String(activeWorkflowId || "")) return null;
        if (!brief.error && brief.agent_recovery) {
          previous = Object.assign({}, previous, {agent_recovery: brief.agent_recovery, fault_demo: brief.fault_demo});
          viewCache[String(id)] = previous;
          if (String(id) === String(workflowId || "")) {
            renderAgentRecovery(previous);
            renderActivities(previous);
          }
        }
        if (!brief.error && brief.status === previous.status &&
            (previous.terminal || Date.now() - (viewFetchedAt[String(id)] || 0) < 6000)) return previous;
      }
      var view = await API.getWorkflowView(id);
      if (generation != null && (generation !== viewGeneration || String(id) !== String(activeWorkflowId || ""))) return null;
      viewCache[String(id)] = view;
      viewFetchedAt[String(id)] = Date.now();
      renderTaskHistory();
      if (String(id) === String(workflowId || "")) renderView(view);
      else processActiveView(view);
      return view;
    } finally {
      viewLoadInFlight = false;
    }
  }

  function startPolling(id) {
    stopPolling();
    activeWorkflowId = String(id);
    workflowId = String(id);
    selectedActivityId = null;
    lastViewSignature = null;
    activeAnalysisSignature = null;
    var generation = viewGeneration;
    loadView(id, generation).catch(function () {});
    pollTimer = setInterval(function () { loadView(id, generation).catch(function () {}); }, 2000);
  }

  function stopPolling() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = null;
    viewGeneration += 1;
  }

  function resetWorkflowDisplay() {
    stopPolling();
    workflowId = null;
    activeWorkflowId = null;
    workflowRunId = null;
    lastView = null;
    lastViewSignature = null;
    runManifest = null;
    historyRunId = null;
    historyLoadingRunId = null;
    viewCache = {};
    viewFetchedAt = {};
    selectedActivityId = null;
    activityTab = "input";
    followCurrentActivity = true;
    activeAnalysisSignature = null;
    runHistoryGeneration += 1;
    notifiedTerminalKey = null;
    recoveryNotices.clear();
    renderAgentRecovery(null);
    sessionStorage.removeItem("amos.workflow.current");
    setBadge(document.getElementById("wf-status-badge"), "");
    var state = document.getElementById("wf-state");
    var id = document.getElementById("wf-id");
    var summary = document.getElementById("wf-summary");
    var bar = document.getElementById("wf-progress-bar");
    var resume = document.getElementById("btn-workflow-resume");
    if (state) state.textContent = "—";
    if (id) id.textContent = "—";
    if (summary) summary.textContent = "当前仿真尚未进入后端分析检查点";
    if (bar) bar.style.width = "0%";
    if (resume) resume.hidden = true;
    var follow = document.getElementById("wf-follow-current");
    if (follow) follow.checked = true;
    renderSubmission(null);
    renderActivities({});
    if (lastView && lastView._presentation) {
      renderActivityDetail(lastView);
      selectTab("orchestration", false);
    } else {
      renderResults({});
      renderEvidenceViews({});
      renderTaskHistory();
      document.dispatchEvent(new CustomEvent("amos:workflow-view", {detail: null}));
      selectTab("input", false);
    }
  }

  async function submit() {
    if (submitting) return null;
    if (options.hasSimulationState && !options.hasSimulationState()) {
      alert("请先启动或重置仿真，生成可提交的当前时刻快照");
      return null;
    }
    if (options.getRunId) simulationRunId = options.getRunId() || simulationRunId;
    submitting = true;
    setBadge(document.getElementById("wf-status-badge"), "submitting");
    var buttons = [];
    buttons.forEach(function (button) { button.disabled = true; });
    try {
      var response = await API.submitA2AWorkflow({
        scenario_id: options.getScenarioId ? options.getScenarioId() : null,
        sim_context: true,
        workflow: "bpel",
        workflow_file: "integrated_system/workflows/integrated_demo_workflow.bpel",
      });
      var data = response.data || {};
      renderSubmission(data.amos_submission || {});
      if (!data.workflow_id) {
        setBadge(document.getElementById("wf-status-badge"), "error");
        var summary = document.getElementById("wf-summary");
        if (summary) summary.textContent = "提交失败：" + errorMessage(data.detail || data.code || "后端未返回 workflow_id");
        selectTab("input");
        return null;
      }
      var submittedRunId = data.amos_submission && data.amos_submission.run_id || null;
      if (submittedRunId && simulationRunId && String(submittedRunId) !== String(simulationRunId)) {
        setBadge(document.getElementById("wf-status-badge"), "stale_run");
        var staleSummary = document.getElementById("wf-summary");
        if (staleSummary) staleSummary.textContent = "任务已提交，但仿真已重置；该结果不会写入当前态势";
        return data;
      }
      workflowId = data.workflow_id;
      workflowRunId = submittedRunId;
      sessionStorage.setItem("amos.workflow.current", workflowId);
      selectTab("orchestration");
      startPolling(workflowId);
      return data;
    } catch (error) {
      setBadge(document.getElementById("wf-status-badge"), "error");
      var failureData = error && error.payload && error.payload.data || {};
      if (failureData.amos_submission) renderSubmission(failureData.amos_submission);
      var failureSummary = document.getElementById("wf-summary");
      if (failureSummary) failureSummary.textContent = "提交失败：" + errorMessage(error && error.message);
      selectTab("input");
      return null;
    } finally {
      submitting = false;
      buttons.forEach(function (button) { button.disabled = false; });
    }
  }

  async function resume() {
    if (!workflowId) return;
    try {
      await API.resumeWorkflow(workflowId, {});
      selectTab("orchestration");
      startPolling(workflowId);
    } catch (error) {
      setBadge(document.getElementById("wf-status-badge"), "error");
      var summary = document.getElementById("wf-summary");
      if (summary) summary.textContent = "恢复失败：" + errorMessage(error && error.message);
    }
  }

  async function checkHealth() {
    var badge = document.getElementById("backend-health-badge");
    var transportBadge = document.getElementById("backend-transport-badge");
    var bottom = document.getElementById("backend-status");
    try {
      var health = await API.getBackendHealth();
      var transport = health && health.transport || "gateway";
      var state = health && health.status === "ok" ? "connected" :
        (health && health.status === "degraded" ? "degraded" : "offline");
      setBadge(badge, state);
      if (transportBadge) {
        transportBadge.textContent = transport === "commander" ? "Commander 直连" : "Gateway";
        transportBadge.className = "badge " + (transport === "commander" ? "badge-yellow" : "badge-cyan");
      }
      if (bottom) {
        bottom.textContent = (transport === "commander" ? "直连 / " : "Gateway / ") + statusLabel(state);
        bottom.style.color = state === "connected" ? "#00ff41" : (state === "degraded" ? "#ffaa00" : "#ff4444");
      }
    } catch (error) {
      setBadge(badge, "offline");
      if (bottom) { bottom.textContent = "离线"; bottom.style.color = "#ff4444"; }
    }
  }

  function selectHistoryWorkflow(id) {
    if (!id || String(id) === String(workflowId || "")) return;
    workflowId = String(id);
    selectedActivityId = null;
    lastViewSignature = null;
    renderTaskHistory();
    if (viewCache[workflowId]) renderView(viewCache[workflowId]);
    loadView(workflowId, null).catch(function () {
      var summary = document.getElementById("wf-summary");
      if (summary) summary.textContent = "无法读取该后端工作流记录";
    });
  }

  function locateActivity(id, detailTab, targetWorkflowId) {
    if (targetWorkflowId && String(targetWorkflowId) !== String(workflowId || "")) {
      if (!viewCache[String(targetWorkflowId)]) return false;
      selectHistoryWorkflow(String(targetWorkflowId));
    }
    if (!lastView || !id) return false;
    if (targetWorkflowId && String(lastView.workflow_id || "") !== String(targetWorkflowId)) return false;
    var timelineView = buildTimelineView(lastView);
    var rows = timelineView.orchestration && timelineView.orchestration.activities || [];
    var target = rows.find(function (item) {
      var fromWorkflow = !targetWorkflowId || !item._timeline_workflow_id ||
        String(item._timeline_workflow_id) === String(targetWorkflowId);
      return fromWorkflow && (activityKey(item) === String(id) || String(item.activity_id || "") === String(id) ||
        String(item.work_item || "") === String(id));
    });
    if (!target) return false;
    selectedActivityId = activityKey(target);
    followCurrentActivity = false;
    activityDetailSelection = {input: "__all__", output: "__all__"};
    if (["input", "output", "call", "algorithm", "evidence"].indexOf(detailTab) >= 0) activityTab = detailTab;
    var follow = document.getElementById("wf-follow-current");
    if (follow) follow.checked = false;
    renderActivities(lastView);
    var selected = Array.from(document.querySelectorAll("[data-activity-id]")).find(function (button) {
      return button.dataset.activityId === selectedActivityId;
    });
    if (selected && selected.scrollIntoView) selected.scrollIntoView({block: "nearest"});
    var inspector = document.getElementById("a2a-workflow-card");
    if (inspector && inspector.scrollIntoView) inspector.scrollIntoView({block: "start"});
    return true;
  }

  function init(api, initOptions) {
    API = api;
    options = initOptions || {};
    var recoveryRoot = document.getElementById("wf-agent-recovery");
    if (recoveryRoot) recoveryRoot.addEventListener("click", async function (event) {
      var button = event.target.closest("[data-agent-fault]");
      if (!button || faultSubmitting || !API.injectAgentFault || !lastView) return;
      var selector = document.getElementById("wf-fault-target");
      if (!selector || !selector.value) return;
      var id = workflowId;
      faultSubmitting = true;
      button.disabled = true;
      try {
        await API.injectAgentFault(id, JSON.parse(selector.value));
        var message = document.getElementById("wf-fault-message");
        if (id === workflowId && message) message.textContent = "故障注入已受理，等待租约监测与接管事件。";
      } catch (error) {
        var errorRoot = document.getElementById("wf-fault-message");
        if (id === workflowId && errorRoot) errorRoot.textContent = errorMessage(error);
      } finally {
        faultSubmitting = false;
        button.disabled = false;
      }
    });
    document.querySelectorAll("[data-workflow-tab]").forEach(function (button) {
      button.addEventListener("click", function () { selectTab(this.dataset.workflowTab); });
    });
    var resumeButton = document.getElementById("btn-workflow-resume");
    if (resumeButton) resumeButton.addEventListener("click", resume);
    var taskHistory = document.getElementById("wf-task-history");
    if (taskHistory) taskHistory.addEventListener("click", function (event) {
      var button = event.target.closest("[data-workflow-history]");
      if (button) selectHistoryWorkflow(button.dataset.workflowHistory);
    });
    var activityList = document.getElementById("wf-activity-list");
    if (activityList) activityList.addEventListener("click", function (event) {
      var button = event.target.closest("[data-activity-id]");
      if (!button || !lastView) return;
      selectedActivityId = button.dataset.activityId;
      activityDetailSelection = {input: "__all__", output: "__all__"};
      followCurrentActivity = false;
      var follow = document.getElementById("wf-follow-current");
      if (follow) follow.checked = false;
      renderActivities(lastView);
    });
    document.querySelectorAll("[data-activity-tab]").forEach(function (button) {
      button.addEventListener("click", function () {
        activityTab = this.dataset.activityTab;
        if (activityTab === "input" || activityTab === "output") {
          activityDetailSelection[activityTab] = activityDetailSelection[activityTab] || "__all__";
        }
        renderActivityDetail(lastView);
      });
    });
    var activityDetail = document.getElementById("wf-activity-detail");
    if (activityDetail) activityDetail.addEventListener("click", function (event) {
      var button = event.target.closest("[data-detail-key]");
      if (!button) return;
      var scope = button.dataset.detailScope;
      if (scope !== "input" && scope !== "output") return;
      activityDetailSelection[scope] = button.dataset.detailKey || "__all__";
      renderActivityDetail(lastView);
    });
    var follow = document.getElementById("wf-follow-current");
    if (follow) follow.addEventListener("change", function () {
      followCurrentActivity = this.checked;
      if (lastView) renderActivities(lastView);
    });
    checkHealth();
    if (healthTimer) clearInterval(healthTimer);
    healthTimer = setInterval(checkHealth, 10000);
    if (historyTimer) clearInterval(historyTimer);
    historyTimer = setInterval(function () { refreshPendingHistoryViews().catch(function () {}); }, 5000);
    renderSubmission(null);
    renderActivities({});
    renderResults({});
    renderEvidenceViews({});
    renderTaskHistory();
    selectTab("input", false);
    var restored = sessionStorage.getItem("amos.workflow.current");
    if (restored) startPolling(restored);
  }

  function syncRun(runId) {
    if (!runId) return;
    var previousRunId = simulationRunId;
    simulationRunId = String(runId);
    if (previousRunId && String(previousRunId) !== simulationRunId) {
      resetWorkflowDisplay();
      refreshRunHistory(true);
      return;
    }
    if (historyRunId !== simulationRunId) refreshRunHistory(false);
    var taskRunId = workflowRunId ||
      lastView && lastView.run && lastView.run.run_id ||
      lastView && lastView.submission && lastView.submission.run_id;
    if (!workflowId || !taskRunId || String(taskRunId) === simulationRunId) return;
    resetWorkflowDisplay();
  }

  function track(id, runId) {
    if (!id) return;
    workflowId = String(id);
    workflowRunId = runId ? String(runId) : workflowRunId;
    if (runId) simulationRunId = String(runId);
    sessionStorage.setItem("amos.workflow.current", workflowId);
    selectTab("orchestration");
    startPolling(workflowId);
    refreshRunHistory(true);
  }

  return {
    init: init,
    submit: submit,
    loadView: loadView,
    checkHealth: checkHealth,
    selectTab: selectTab,
    locateActivity: locateActivity,
    syncRun: syncRun,
    track: track,
    reset: resetWorkflowDisplay,
    refreshPresentation: refreshPresentation,
  };
})();
