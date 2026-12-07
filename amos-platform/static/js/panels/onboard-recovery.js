/* Preflight interlock UI: server lifecycle owns recovery and flight release. */
window.PlatformOnboardRecovery = (function () {
  var current = null;
  var pending = false;
  var initialized = false;
  var signature = null;
  var timer = null;
  var inFlight = false;
  function stopPolling() { if (timer !== null) clearInterval(timer); timer = null; }
  async function poll() {
    if (!current || current.released || inFlight) return;
    var id = current.id;
    inFlight = true;
    try {
      var response = await fetch("/api/v1/sim/onboard-recovery");
      if (!response.ok) throw new Error("恢复状态读取失败，起飞保持锁定");
      var payload = await response.json();
      if (current && current.id === id) render(payload.data);
    } catch (error) { if (current && current.id === id) text("onboard-recovery-error", error.message); }
    finally { inFlight = false; }
  }
  function byId(id) { return document.getElementById(id); }
  function text(id, value) { var element = byId(id); if (element) element.textContent = value; }
  function escape(value) { return String(value == null ? "" : value).replace(/[&<>"']/g, function (c) {
    return ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[c];
  }); }
  function initialize() {
    if (initialized) return;
    var dialog = byId("onboard-recovery-dialog");
    if (!dialog) return;
    initialized = true;
    dialog.addEventListener("keydown", function (event) { event.stopPropagation(); });
    dialog.addEventListener("cancel", function (event) { event.preventDefault(); });
    byId("onboard-recovery-action").addEventListener("click", async function () {
      if (!current || pending) return;
      var requestId = current.id;
      var action = current.state === "failed" ? "retry" : (current.state === "recovered" ? "continue" : "recover");
      pending = true;
      this.disabled = true;
      text("onboard-recovery-error", "");
      try {
        var response = await fetch("/api/v1/sim/onboard-recovery", {method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({action: action, run_id: current.run_id, recovery_id: requestId})});
        var payload = await response.json();
        if (!response.ok) throw new Error(payload.error || "恢复请求未成功");
        if (current && current.id === requestId) render({onboard_recovery: payload.data});
      } catch (error) {
        if (current && current.id === requestId) text("onboard-recovery-error", error.message);
      } finally {
        pending = false;
        if (current && current.id === requestId) byId("onboard-recovery-action").disabled =
          ["detected", "failed", "recovered"].indexOf(current.state) < 0;
      }
    });
  }
  function render(state) {
    initialize();
    var dialog = byId("onboard-recovery-dialog");
    if (!dialog) return;
    var next = state && state.onboard_recovery;
    var runId = state && (state.run_id || state.clock && state.clock.run_id);
    if (next && runId && next.run_id !== runId) next = null;
    var wasBlocked = current && !current.released;
    current = next;
    var history = byId("onboard-recovery-record");
    if (history) history.hidden = !next;
    if (!next) { stopPolling(); if (dialog.open) dialog.close(); signature = null; return; }
    var recovered = next.state === "recovered";
    var failed = next.state === "failed";
    dialog.dataset.state = next.state;
    text("onboard-recovery-title", recovered ? "机载 Agent 已恢复" : (failed ? "机载 Agent 恢复未通过" : "无人机机载 Agent 故障告警"));
    text("onboard-recovery-asset", next.asset_label + " · " + next.asset_id);
    text("onboard-recovery-message", recovered ? "机载 Agent 心跳和任务状态校验通过，点击“继续”后返回原有起飞流程。" :
      (failed ? "自动恢复未通过，系统将继续锁定起飞。请检查原因后重试。" : "起飞前心跳检测发现机载 Agent 失联，起飞已暂停。系统正在执行自动故障恢复。"));
    text("onboard-recovery-countdown", next.state === "detected" ?
      Math.ceil(next.auto_recover_in_sec || 0) + " 秒后自动开始恢复，也可立即恢复" :
      (recovered ? (next.released ? "已确认继续" : "恢复完成，等待您点击继续") : "后台演示已暂停，等待恢复校验"));
    text("onboard-recovery-status", recovered ? "已恢复 · 待继续" : (failed ? "恢复失败" : "起飞暂停"));
    text("onboard-recovery-primary", next.primary_agent || "—");
    text("onboard-recovery-standby", next.replacement_agent || "等待加载备用实例");
    text("onboard-recovery-error", next.error || "");
    var steps = ["detected", "isolating", "restoring", "verifying", "recovered"];
    var labels = ["发现心跳失联", "隔离故障实例", "恢复任务检查点", "复检心跳与任务状态", "等待确认继续"];
    var index = steps.indexOf(next.state);
    var progress = byId("onboard-recovery-steps");
    if (progress) progress.innerHTML = steps.map(function (step, i) {
      var status = recovered || i < index ? "done" : (i === index ? "active" : "pending");
      return '<li class="' + status + '"><span>' + (status === "done" ? "✓" : String(i + 1)) + '</span><b>' + labels[i] + '</b></li>';
    }).join("");
    var eventsHtml = (next.events || []).map(function (event) {
      return '<li><time>' + escape(event.at) + '</time><span>' + escape(event.label) + '</span></li>';
    }).join("");
    var version = JSON.stringify([next.id, next.events]);
    if (version !== signature) {
      signature = version;
      var events = byId("onboard-recovery-events");
      if (events) events.innerHTML = eventsHtml;
      var record = byId("onboard-recovery-record-events");
      if (record) record.innerHTML = eventsHtml;
    }
    var button = byId("onboard-recovery-action");
    if (button) {
      button.textContent = recovered ? "继续" : (failed ? "重试恢复" : (next.state === "detected" ? "立即恢复" : "自动恢复中…"));
      button.disabled = pending || ["detected", "failed", "recovered"].indexOf(next.state) < 0;
    }
    if (next.released) {
      stopPolling();
      if (dialog.open) dialog.close();
      if (wasBlocked) document.dispatchEvent(new CustomEvent("amos:onboard-release"));
    } else {
      if (!dialog.open) dialog.showModal();
      if (timer === null && typeof setInterval === "function") timer = setInterval(poll, 750);
    }
  }
  return {render: render, blocked: function () { return Boolean(current && !current.released); }};
})();
