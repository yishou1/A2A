/* AMOS dashboard controller: multi-scenario simulation, director and backend evidence. */

window.Platform = (function () {
  var API = window.PlatformAPI;
  var Map = window.PlatformMap;
  var Panels = window.PlatformPanels;
  var Workflow = window.PlatformWorkflow;
  var FunctionShowcase = window.PlatformFunctionShowcase;
  var currentScenarioId = null;
  var currentScenario = null;
  var scenarioCatalog = [];
  var latestStory = null;
  var latestState = null;
  var currentMediaId = null;
  var evidenceProducts = {};
  var evidenceManifestKey = null;
  var evidenceManifestGeneration = 0;
  var evidenceRunId = null;
  var supportData = null;
  var currentDirectorState = null;
  var directorWorkflowId = null;
  var handledDirectorCheckpoint = null;
  var SIM_POLL_INTERVAL_MS = 3000;
  // Authorization is a local, lightweight state read. Poll it frequently so
  // the dialog follows the paused engagement boundary without a visible gap.
  var DIRECTOR_REFRESH_INTERVAL_MS = 1000;
  var ALGORITHM_REFRESH_INTERVAL_MS = 60000;
  var running = false;
  var paused = false;
  var switchingScenario = false;
  var scenarioGeneration = 0;
  var sseReader = null;
  var sseAbortController = null;
  var pollTimer = null;
  var directorTimer = null;
  var algorithmTimer = null;
  var algorithmRefreshInFlight = null;
  var authorizationPromptKey = null;
  var authorizationTrackId = null;
  var authorizationMode = "fire";
  var authorizationAssetId = null;
  var authorizationWeaponName = null;
  var authorizationSubmitting = false;
  var authorizationPreviousFocus = null;
  var authorizationDeferredKey = null;
  var authorizationDeferredUntil = 0;
  var AUTHORIZATION_REMINDER_MS = 15000;
  var storyHeroGeneration = 0;
  var storyHeroTarget = null;
  var activeStoryCueId = null;
  var activeWorkflowStoryContext = null;
  var speedRequestQueue = Promise.resolve();
  var speedRequestGeneration = 0;
  var pendingSpeedRequests = 0;
  var speedControlLocked = false;
  var speedResumeValue = 1;
  var mediaPreviousFocus = null;
  var activeDetectionMediaId = null;
  var detectionRequestGeneration = 0;
  var detectionResults = {};

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function setHtmlIfChanged(element, html) {
    if (element && element.innerHTML !== html) element.innerHTML = html;
  }

  function prefersReducedMotion() {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function updateStoryHero(hero, media) {
    var source = media && mediaUri(media);
    if (!source) {
      storyHeroGeneration += 1;
      storyHeroTarget = null;
      hero.hidden = true;
      hero.classList.remove("story-image-changing");
      hero.removeAttribute("src");
      return;
    }
    hero.hidden = false;
    hero.alt = media.title || "当前观测资料";
    if (storyHeroTarget === source) return;
    storyHeroTarget = source;
    var generation = ++storyHeroGeneration;
    if (!hero.getAttribute("src") || prefersReducedMotion()) {
      hero.setAttribute("src", source);
      return;
    }
    var preload = new Image();
    preload.onload = function () {
      if (generation !== storyHeroGeneration) return;
      hero.classList.add("story-image-changing");
      window.setTimeout(function () {
        if (generation !== storyHeroGeneration) return;
        hero.setAttribute("src", source);
        window.requestAnimationFrame(function () {
          window.requestAnimationFrame(function () {
            if (generation === storyHeroGeneration) hero.classList.remove("story-image-changing");
          });
        });
      }, 140);
    };
    preload.onerror = function () {
      if (generation === storyHeroGeneration) hero.setAttribute("src", source);
    };
    preload.src = source;
  }

  function syncStoryMedia(items, activeMediaId) {
    var root = document.getElementById("story-media-strip");
    if (!root) return;
    var existing = {};
    root.querySelectorAll("[data-story-media-id]").forEach(function (element) {
      existing[element.dataset.storyMediaId] = element;
    });
    if (items.length) {
      var empty = root.querySelector(".empty-state");
      if (empty) empty.remove();
    }
    var retained = {};
    items.forEach(function (item) {
      var mediaId = String(item.media_id || "");
      if (!mediaId) return;
      retained[mediaId] = true;
      var button = existing[mediaId];
      if (!button) {
        button = document.createElement("button");
        button.type = "button";
        button.className = "story-media-item available story-item-enter";
        button.dataset.storyMediaId = mediaId;
        button.innerHTML = '<img alt=""><b class="story-media-title"></b><span></span>';
        button.addEventListener("animationend", function () {
          button.classList.remove("story-item-enter");
        }, {once: true});
        root.appendChild(button);
      }
      var image = button.querySelector("img");
      var source = sourceMetadata(item);
      var uri = mediaUri(item);
      if (image.getAttribute("src") !== uri) image.setAttribute("src", uri);
      image.alt = item.title || mediaId;
      button.querySelector(".story-media-title").textContent = item.title || mediaId;
      button.title = item.title || mediaId;
      var labels = {sar: "SAR", eo_ir: "EO / IR", ir: "IR", telemetry: "数据产品", radar: "RADAR"};
      button.querySelector("span").textContent =
        (labels[item.modality] || String(item.modality || "INPUT").toUpperCase()) +
        " · " + formatSimTime(source.capturedAt);
      button.classList.toggle("current", mediaId === String(activeMediaId || ""));
      button.setAttribute("aria-pressed", mediaId === String(activeMediaId || "") ? "true" : "false");
    });
    Object.keys(existing).forEach(function (mediaId) {
      if (!retained[mediaId]) existing[mediaId].remove();
    });
    if (!items.length) setHtmlIfChanged(root, '<div class="empty-state">暂无可用观测资料</div>');
  }

  function syncStoryTimeline(items, activeCue) {
    var root = document.getElementById("story-timeline");
    if (!root) return;
    var nextActiveId = activeCue && String(activeCue.cue_id || "");
    var existing = {};
    root.querySelectorAll("[data-story-cue-id]").forEach(function (element) {
      existing[element.dataset.storyCueId] = element;
    });
    if (items.length) {
      var empty = root.querySelector(".empty-state");
      if (empty) empty.remove();
    }
    var retained = {};
    items.forEach(function (item) {
      var cueId = String(item.cue_id || "");
      if (!cueId) return;
      retained[cueId] = true;
      var cue = existing[cueId];
      if (!cue) {
        cue = document.createElement("div");
        cue.className = "story-cue story-item-enter";
        cue.dataset.storyCueId = cueId;
        cue.innerHTML = '<span class="story-cue-time"></span><span class="story-cue-phase"></span>' +
          '<span class="story-cue-body"><b></b></span>';
        cue.addEventListener("animationend", function () {
          cue.classList.remove("story-item-enter");
        }, {once: true});
        root.appendChild(cue);
      }
      cue.querySelector(".story-cue-time").textContent = formatSimTime(item.at_sec);
      cue.querySelector(".story-cue-phase").textContent = item.phase || "—";
      cue.querySelector(".story-cue-body b").textContent = item.title || "阶段";
      cue.classList.toggle("active", cueId === nextActiveId);
      cue.classList.toggle("reached", cueId !== nextActiveId);
    });
    Object.keys(existing).forEach(function (cueId) {
      if (!retained[cueId]) existing[cueId].remove();
    });
    if (!items.length) setHtmlIfChanged(root, '<div class="empty-state">暂无已发生事件</div>');
    if (nextActiveId && nextActiveId !== activeStoryCueId) {
      var activeElement = existing[nextActiveId] || Array.from(
        root.querySelectorAll("[data-story-cue-id]")
      ).find(function (element) { return element.dataset.storyCueId === nextActiveId; });
      if (activeElement) root.scrollTo({
        top: root.scrollTop + activeElement.getBoundingClientRect().top - root.getBoundingClientRect().top,
        behavior: prefersReducedMotion() ? "auto" : "smooth"
      });
    }
    activeStoryCueId = nextActiveId;
  }

  function resetStoryAnimation() {
    storyHeroGeneration += 1;
    storyHeroTarget = null;
    activeStoryCueId = null;
    ["story-media-strip", "story-timeline"].forEach(function (id) {
      var element = document.getElementById(id);
      if (element) element.replaceChildren();
    });
    var hero = document.getElementById("story-hero-image");
    if (hero) {
      hero.classList.remove("story-image-changing");
      hero.removeAttribute("src");
    }
  }

  function errorMessage(error) {
    if (!error) return "操作失败";
    return error.message || error.detail || String(error);
  }

  function directorAnalysisFailure(state) {
    if (state && (state.director_status || state.status) === "error" && state.last_error) {
      return state.last_error;
    }
    var checkpoint = state && state.current_checkpoint;
    var analysisStatus = checkpoint && String(checkpoint.analysis_status || "").toLowerCase();
    if ([
      "submission_failed", "submission_unavailable", "submission_unverified", "failed"
    ].indexOf(analysisStatus) < 0) return null;
    var submission = checkpoint && checkpoint.submission;
    return checkpoint.analysis_error || (submission && submission.error) || state.last_error || "当前检查点分析失败";
  }

  function renderDirectorFeedback(state) {
    var failure = directorAnalysisFailure(state);
    if (!failure) return;
    document.getElementById("status-text").textContent = "分析失败：" + failure + "；请重置场景后重试";
    document.getElementById("mode-tag").textContent = "分析失败";
    var storyStatus = document.getElementById("story-agent-status");
    if (storyStatus) storyStatus.textContent = "分析失败";
  }

  function directorOwnsLiveUpdates(state) {
    if (!state) return false;
    var status = state.director_status || state.status;
    return Boolean(state.auto_running) || [
      "auto_running", "awaiting_analysis", "awaiting_authorization"
    ].indexOf(status) >= 0;
  }

  function ensureLiveUpdates() {
    if (!pollTimer && !sseAbortController) connectSSE();
  }

  function refreshRuntimeAlgorithms() {
    if (algorithmRefreshInFlight) return algorithmRefreshInFlight;
    algorithmRefreshInFlight = API.loadRuntimeAlgorithms().then(function (catalog) {
      Panels.updateRuntimeAlgorithms(catalog);
      return catalog;
    }).catch(function () {
      Panels.updateRuntimeAlgorithms({status: "offline", algorithms: []});
      return null;
    }).finally(function () {
      algorithmRefreshInFlight = null;
    });
    return algorithmRefreshInFlight;
  }

  function formatSimTime(value) {
    var total = Math.max(0, Math.floor(Number(value) || 0));
    var hours = Math.floor(total / 3600);
    var minutes = Math.floor((total % 3600) / 60);
    var seconds = total % 60;
    return "T+" + String(hours).padStart(2, "0") + ":" +
      String(minutes).padStart(2, "0") + ":" + String(seconds).padStart(2, "0");
  }

  function mediaUri(item) {
    var dynamicProduct = item && evidenceProducts[item.media_id];
    return dynamicProduct && dynamicProduct.uri || item && (item.uri || item.media_uri) || "";
  }

  function sourceMetadata(item) {
    var product = item && evidenceProducts[item.media_id] || {};
    var sensorId = product.sensor_instance_id || item && item.sensor_instance_id;
    var platformId = product.platform_id || item && item.platform_id;
    if ((!platformId || !sensorId) && item && item.sensor_id) {
      var parts = String(item.sensor_id).split("/");
      platformId = platformId || parts.shift();
      sensorId = sensorId || parts.join("/");
    }
    var productData = item && item.product_data || {};
    var observations = Array.isArray(productData.observations) ? productData.observations : [];
    function measurementSummary(key) {
      var values = observations.map(function (observation) { return Number(observation[key]); })
        .filter(function (value) { return Number.isFinite(value); });
      if (!values.length) return null;
      if (values.length === 1) return Math.round(values[0] * 100) / 100;
      return [Math.round(Math.min.apply(null, values) * 100) / 100,
        Math.round(Math.max.apply(null, values) * 100) / 100];
    }
    var provenance = item && item.capture_provenance || {};
    var consumer = item && item.consumer_context || {};
    return {
      platformId: platformId || "未提供",
      sensorId: sensorId || "未提供",
      capturedAt: product.captured_at_sec != null ? product.captured_at_sec :
        item && (item.captured_at_sim_time != null ? item.captured_at_sim_time : item.at_sec),
      bearing: product.bearing_summary_deg != null ? product.bearing_summary_deg : measurementSummary("bearing_deg"),
      range: product.range_summary_nm != null ? product.range_summary_nm : measurementSummary("range_nm"),
      slantRange: measurementSummary("slant_range_nm"),
      elevation: measurementSummary("elevation_deg"),
      rendererType: product.renderer_type,
      captureId: product.capture_id || item && item.capture_id,
      snapshotAt: product.snapshot_at_sec,
      sourceKind: provenance.capability_source_kind || provenance.source_kind || "未提供",
      platformPose: item && item.platform_pose || {},
      sensorPose: item && item.sensor_pose || {},
      sensorConfig: item && item.sensor_config || {},
      observationCount: observations.length || item && (item.observation_ids || []).length || 0,
      plannedRoles: Array.isArray(consumer.functional_role_ids) ? consumer.functional_role_ids : [],
      plannedModels: Array.isArray(consumer.model_requirement_ids) ? consumer.model_requirement_ids : [],
      executionEvidence: consumer.execution_evidence,
    };
  }

  function formatSummary(value, suffix) {
    if (value == null || value === "") return "未提供";
    if (Array.isArray(value)) {
      return value.length ? value.map(function (entry) { return formatSummary(entry, ""); }).join("–") + suffix : "未提供";
    }
    if (typeof value === "number") return Number.isFinite(value) ? String(Math.round(value * 100) / 100) + suffix : "未提供";
    return String(value) + suffix;
  }

  function formatResolution(value) {
    if (Array.isArray(value) && value.length === 2) {
      return String(value[0]) + "×" + String(value[1]) + " px";
    }
    return value == null || value === "" ? "未提供" : String(value);
  }

  function resetEvidenceProducts() {
    evidenceProducts = {};
    evidenceManifestKey = null;
    evidenceRunId = null;
    evidenceManifestGeneration += 1;
  }

  function refreshEvidenceProducts(state) {
    var clock = state && state.clock || {};
    var runId = clock.run_id;
    var story = state && state.scenario_story || {};
    var mediaIds = (story.media_cues || []).map(function (item) { return String(item.media_id || ""); })
      .filter(Boolean).sort();
    if (!runId) {
      resetEvidenceProducts();
      return;
    }
    if (evidenceRunId && String(evidenceRunId) !== String(runId)) resetEvidenceProducts();
    evidenceRunId = String(runId);
    var key = String(runId) + ":" + mediaIds.join(",");
    if (key === evidenceManifestKey) return;
    evidenceManifestKey = key;
    var generation = ++evidenceManifestGeneration;
    API.loadEvidenceProducts().then(function (manifest) {
      if (generation !== evidenceManifestGeneration || !manifest || String(manifest.run_id) !== String(runId)) return;
      evidenceProducts = (manifest.products || []).reduce(function (result, product) {
        if (product && product.media_id && product.uri) result[product.media_id] = product;
        return result;
      }, {});
      if (latestState && latestState.clock && String(latestState.clock.run_id) === String(runId)) {
        renderStory(latestState.scenario_story, latestState);
      }
    }).catch(function () {
      // Static media remains available; absence of the endpoint never creates
      // substitute evidence or changes verification state.
      evidenceProducts = {};
    });
  }

  function scenarioSummary(id) {
    return scenarioCatalog.find(function (item) { return String(item.id) === String(id); }) || {};
  }

  function setScenarioHeader() {
    var summary = scenarioSummary(currentScenarioId);
    var name = currentScenario && currentScenario.name || summary.name || "未选择场景";
    var heading = document.getElementById("scenario-context");
    if (heading) {
      heading.textContent = name;
      heading.title = name;
    }
    document.title = name === "未选择场景" ? "Simulation 场景仿真平台" : name + " · Simulation";
  }

  function syncFunctionShowcaseContext(runId) {
    if (!FunctionShowcase || !FunctionShowcase.setContext) return;
    var summary = scenarioSummary(currentScenarioId);
    FunctionShowcase.setContext({
      scenarioId: currentScenarioId,
      scenarioName: currentScenario && currentScenario.name || summary.name || null,
      runId: runId || null,
    });
  }

  function renderStoryAnalysis(analysis) {
    var status = document.getElementById("story-agent-status");
    if (!status) return;
    var labels = {
      completed: "已完成", running: "分析中", submitted: "已提交",
      failed: "失败", stale_run: "上一轮结果", integrity_error: "校验失败",
    };
    var state = analysis && String(analysis.status || "").toLowerCase();
    status.textContent = labels[state] || state || "尚未开始";
  }

  function renderStory(story, state) {
    var card = document.getElementById("scenario-story-card");
    var definition = story && story.timeline && story.timeline.length ? story : currentScenario;
    if (!card || !definition || !(definition.timeline || []).length) {
      if (card && !card.hidden) {
        card.hidden = true;
        resetStoryAnimation();
      }
      return;
    }
    var revealCard = card.hidden;
    card.hidden = false;
    if (revealCard && !prefersReducedMotion()) {
      card.classList.remove("story-card-enter");
      window.requestAnimationFrame(function () {
        card.classList.add("story-card-enter");
        card.addEventListener("animationend", function () {
          card.classList.remove("story-card-enter");
        }, {once: true});
      });
    }
    latestStory = definition;
    if (state) latestState = state;
    var physicalElapsed = Number(state && state.clock && state.clock.elapsed_sec || 0);
    var elapsed = Number(state && state.clock &&
      (state.clock.scenario_elapsed_sec != null ? state.clock.scenario_elapsed_sec : state.clock.elapsed_sec) || 0);
    var reached = (definition.timeline || []).filter(function (cue) {
      return Number(cue.at_sec || 0) <= elapsed;
    });
    var availableMedia = (definition.media_cues || []).filter(function (item) {
      return Number(item.at_sec || 0) <= elapsed;
    });
    var cue = reached[reached.length - 1] || null;
    var cueMedia = cue ? availableMedia.filter(function (item) {
      return (cue.media_ids || []).indexOf(item.media_id) >= 0;
    }) : [];
    var activeMedia = cueMedia[cueMedia.length - 1] || availableMedia[availableMedia.length - 1] || null;
    currentMediaId = activeMedia && activeMedia.media_id;

    document.getElementById("story-title").textContent = "当前资料";
    document.getElementById("story-phase-badge").textContent = cue && cue.phase || "READY";
    document.getElementById("story-current-title").textContent = cue && cue.title ||
      (activeMedia && activeMedia.title || "等待观测数据");
    var activeSource = activeMedia ? sourceMetadata(activeMedia) : null;
    document.getElementById("story-current-prompt").textContent = activeMedia
      ? (activeMedia.title || "观测资料") + " · " + activeSource.platformId + " / " + activeSource.sensorId + " · " + formatSimTime(activeSource.capturedAt)
      : "尚无可用传感器资料";
    document.getElementById("story-elapsed").textContent = formatSimTime(physicalElapsed);
    document.getElementById("story-media-count").textContent = availableMedia.length;
    document.getElementById("story-track-count").textContent = state && (state.fused_tracks || []).length || 0;


    updateStoryHero(document.getElementById("story-hero-image"), activeMedia);
    syncStoryMedia(availableMedia, currentMediaId);
    syncStoryTimeline(reached, cue);
    renderStoryAnalysis(definition.agent_analysis || null);
  }

  function showMedia(mediaId) {
    var item = latestStory && (latestStory.media_cues || []).find(function (entry) {
      return entry.media_id === mediaId;
    });
    var elapsed = Number(latestState && latestState.clock &&
      (latestState.clock.scenario_elapsed_sec != null ? latestState.clock.scenario_elapsed_sec : latestState.clock.elapsed_sec) || 0);
    if (!item || Number(item.at_sec || 0) > elapsed) return;
    var source = sourceMetadata(item);
    var sourceLabels = {
      asset: "仿真平台资料", external_source: "外部预采集资料",
      simulation_processor: "Simulation 当前状态派生", command_system: "Commander 工作流",
      sensor_observation: "仿真观测资料", derived_current_state: "仿真状态派生资料",
      external_precollected: "外部预采集资料", commander_workflow: "Commander 工作流"
    };
    var pose = source.platformPose || {};
    var sensorPose = source.sensorPose || {};
    var sensorConfig = source.sensorConfig || {};
    var location = Number.isFinite(Number(pose.lat)) && Number.isFinite(Number(pose.lon))
      ? Number(pose.lat).toFixed(5) + ", " + Number(pose.lon).toFixed(5) : "未提供";
    document.getElementById("media-lightbox-title").textContent = item.title || "观测资料";
    activeDetectionMediaId = mediaId;
    resetDetectionView(item);
    document.getElementById("media-lightbox-image").src = mediaUri(item);
    document.getElementById("media-lightbox-meta").innerHTML =
      "<b>来源平台：</b>" + escapeHtml(source.platformId) + "　" +
      "<b>传感器：</b>" + escapeHtml(source.sensorId) + "　" +
      "<b>采集时刻：</b>" + escapeHtml(formatSimTime(source.capturedAt)) + "<br>" +
      "<b>产品来源：</b>" + escapeHtml(sourceLabels[source.sourceKind] || source.sourceKind) + "　" +
      "<b>观测记录：</b>" + escapeHtml(source.observationCount) + "　" +
      "<b>Capture ID：</b>" + escapeHtml(source.captureId || "未提供") + "<br>" +
      '<details class="presentation-details"><summary>采集参数与消费关系</summary>' +
      "<b>平台位置：</b>" + escapeHtml(location) + "　" +
      "<b>高度：</b>" + escapeHtml(formatSummary(pose.alt_ft, " ft")) + "　" +
      "<b>航向：</b>" + escapeHtml(formatSummary(pose.heading_deg, "°")) + "　" +
      "<b>传感器方位：</b>" + escapeHtml(formatSummary(sensorPose.azimuth_deg, "°")) + "　" +
      "<b>俯角：</b>" + escapeHtml(formatSummary(sensorPose.depression_angle_deg, "°")) + "<br>" +
      "<b>方位摘要：</b>" + escapeHtml(formatSummary(source.bearing, "°")) + "　" +
      "<b>地面距离：</b>" + escapeHtml(formatSummary(source.range, " NM")) + "　" +
      "<b>斜距：</b>" + escapeHtml(formatSummary(source.slantRange, " NM")) + "<br>" +
      "<b>水平 / 垂直视场：</b>" + escapeHtml(formatSummary(sensorConfig.fov_deg, "°")) + " / " +
      escapeHtml(formatSummary(sensorConfig.vertical_fov_deg, "°")) + "　" +
      "<b>量程：</b>" + escapeHtml(formatSummary(sensorConfig.range_nm, " NM")) + "　" +
      "<b>产品分辨率：</b>" + escapeHtml(formatResolution(sensorConfig.resolution)) + "<br>" +
      "<b>计划消费角色：</b>" + escapeHtml(source.plannedRoles.join(" / ") || "未配置") + "　" +
      "<b>计划模型需求：</b>" + escapeHtml(source.plannedModels.join(" / ") || "未配置") + "　" +
      "<b>执行状态：</b>" + escapeHtml(source.executionEvidence === "backend_trace_required" ? "等待后端 trace 验证" : "未提供") + "<br>" +
      '</details>';
    var lightbox = document.getElementById("media-lightbox");
    mediaPreviousFocus = document.activeElement;
    lightbox.classList.add("open");
    lightbox.setAttribute("aria-hidden", "false");
    document.getElementById("media-lightbox-close").focus();
  }

  function resetDetectionView(item) {
    detectionRequestGeneration += 1;
    var mimeType = String(item && (item.mime_type || item.media_type) || "").toLowerCase();
    var supported = ["image/png", "image/jpeg", "image/jpg", "image/webp"].indexOf(mimeType) >= 0;
    var button = document.getElementById("media-detect-button");
    button.hidden = !supported;
    button.disabled = false;
    button.textContent = detectionResults[item.media_id] ? "重新检测" : "运行目标检测";
    document.getElementById("media-detection-status").textContent = supported
      ? (detectionResults[item.media_id] ? detectionSummary(detectionResults[item.media_id]) : "")
      : "该资料不支持图像检测";
    renderDetectionOverlay(detectionResults[item.media_id] || null);
  }

  function detectionSummary(result) {
    var runtime = result.runtime || {};
    var usage = result.usage || {};
    var model = runtime.detector_model || "RT-DETR";
    var latency = Number(usage.latency_ms);
    return "检测到 " + Number(result.count || 0) + " 个目标 · " + model +
      (Number.isFinite(latency) ? " · " + Math.round(latency) + " ms" : "");
  }

  function renderDetectionOverlay(result) {
    var overlay = document.getElementById("media-detection-overlay");
    var image = document.getElementById("media-lightbox-image");
    overlay.replaceChildren();
    if (!result || !image.naturalWidth || !image.naturalHeight) return;
    var width = image.clientWidth;
    var height = image.clientHeight;
    var scale = Math.min(width / image.naturalWidth, height / image.naturalHeight);
    var renderedWidth = image.naturalWidth * scale;
    var renderedHeight = image.naturalHeight * scale;
    var offsetX = (width - renderedWidth) / 2;
    var offsetY = (height - renderedHeight) / 2;
    (result.detections || []).forEach(function (detection, index) {
      var bbox = detection && detection.bbox;
      if (!Array.isArray(bbox) || bbox.length !== 4) return;
      var values = bbox.map(Number);
      if (!values.every(Number.isFinite)) return;
      var left = Math.max(0, Math.min(image.naturalWidth, values[0]));
      var top = Math.max(0, Math.min(image.naturalHeight, values[1]));
      var right = Math.max(left, Math.min(image.naturalWidth, values[2]));
      var bottom = Math.max(top, Math.min(image.naturalHeight, values[3]));
      var box = document.createElement("div");
      box.className = "media-detection-box";
      box.style.left = (offsetX + left * scale) + "px";
      box.style.top = (offsetY + top * scale) + "px";
      box.style.width = Math.max(1, (right - left) * scale) + "px";
      box.style.height = Math.max(1, (bottom - top) * scale) + "px";
      var label = document.createElement("span");
      var confidence = Number(detection.confidence);
      label.textContent = String(detection.class_name || "target-" + (index + 1)) +
        (Number.isFinite(confidence) ? " " + Math.round(confidence * 100) + "%" : "");
      box.appendChild(label);
      overlay.appendChild(box);
    });
  }

  async function detectActiveMedia() {
    var mediaId = activeDetectionMediaId;
    if (!mediaId) return;
    var generation = ++detectionRequestGeneration;
    var button = document.getElementById("media-detect-button");
    var status = document.getElementById("media-detection-status");
    button.disabled = true;
    button.textContent = "检测中…";
    status.textContent = "正在调用 RT-DETR";
    try {
      var result = await API.detectMedia(mediaId);
      if (generation !== detectionRequestGeneration || mediaId !== activeDetectionMediaId) return;
      detectionResults[mediaId] = result;
      renderDetectionOverlay(result);
      status.textContent = detectionSummary(result);
      button.textContent = "重新检测";
    } catch (error) {
      if (generation !== detectionRequestGeneration || mediaId !== activeDetectionMediaId) return;
      status.textContent = "检测失败：" + (error.message || "未知错误");
      button.textContent = "重试检测";
    } finally {
      if (generation === detectionRequestGeneration && mediaId === activeDetectionMediaId) {
        button.disabled = false;
      }
    }
  }

  function closeMedia() {
    detectionRequestGeneration += 1;
    activeDetectionMediaId = null;
    var lightbox = document.getElementById("media-lightbox");
    lightbox.classList.remove("open");
    lightbox.setAttribute("aria-hidden", "true");
    if (mediaPreviousFocus && mediaPreviousFocus.isConnected) mediaPreviousFocus.focus();
    mediaPreviousFocus = null;
  }

  function openKnowledgeGraph() {
    var dialog = document.getElementById("knowledge-graph-dialog");
    var frame = document.getElementById("knowledge-graph-frame");
    if (!frame.getAttribute("src")) frame.setAttribute("src", frame.dataset.src);
    dialog.classList.add("open");
    dialog.setAttribute("aria-hidden", "false");
    if (window.SynapseTraceView) window.SynapseTraceView.open();
  }

  function closeKnowledgeGraph() {
    var dialog = document.getElementById("knowledge-graph-dialog");
    dialog.classList.remove("open");
    dialog.setAttribute("aria-hidden", "true");
    if (window.SynapseTraceView) window.SynapseTraceView.close();
  }

  async function switchScenario(scenarioId, options) {
    options = options || {};
    if (!scenarioId || switchingScenario) return;
    switchingScenario = true;
    var generation = ++scenarioGeneration;
    var select = document.getElementById("scenario-select");
    select.disabled = true;
    try {
      if (options.reset && latestState && latestState.clock && latestState.clock.run_id) {
        disconnectSSE();
        if (running) await API.post("/api/v1/sim/stop", {});
      }
      var scenario = await API.loadScenario(scenarioId);
      if (generation !== scenarioGeneration) return;
      currentScenarioId = scenarioId;
      currentScenario = scenario;
      latestState = null;
      latestStory = null;
      currentMediaId = null;
      activeWorkflowStoryContext = null;
      authorizationPromptKey = null;
      authorizationDeferredKey = null;
      authorizationDeferredUntil = 0;
      authorizationSubmitting = false;
      closeAuthorizationDialog();
      resetEvidenceProducts();
      localStorage.setItem("amos.scenario.selected", scenarioId);
      select.value = scenarioId;
      setScenarioHeader();
      syncFunctionShowcaseContext(null);
      Map.loadScenario({
        assets: currentScenario.assets || [],
        theater: currentScenario.theater,
        map_display: currentScenario.map_display || {},
      });
      if (supportData && supportData.sensor_models) {
        Map.renderAllSensorFootprints(currentScenario.assets || [], supportData.sensor_models);
      }
      renderStory(currentScenario, null);
      Panels.updateWorkspace({}, currentScenario);
      if (options.reset) {
        var response = await API.configureDirector(directorConfiguration());
        running = false;
        paused = false;
        if (Workflow.reset) Workflow.reset();
        directorWorkflowId = null;
        handledDirectorCheckpoint = null;
        renderDirectorState(response.data || response);
        onState(await API.loadSimState());
      } else if (options.state && options.state.clock && options.state.clock.scenario_id === scenarioId) {
        onState(options.state);
      }
      document.getElementById("status-text").textContent = "场景就绪";
      var layerState = Map.getLayerState();
      ["terrain", "hillshade", "contours", "sensors", "coordination", "ao"].forEach(function (name) {
        document.getElementById("btn-toggle-" + name).classList.toggle("layer-active", Boolean(layerState[name]));
      });
      var workflowApi = window.Workflow || window.PlatformWorkflow;
      if (workflowApi && typeof workflowApi.refreshPresentation === "function") {
        workflowApi.refreshPresentation();
      }
      refreshDirectorState();
    } catch (error) {
      document.getElementById("status-text").textContent = "场景加载失败：" + errorMessage(error);
      throw error;
    } finally {
      if (generation === scenarioGeneration) {
        switchingScenario = false;
        select.disabled = false;
      }
    }
  }

  function renderScenarioCatalog(items) {
    scenarioCatalog = Array.isArray(items) ? items : [];
    var select = document.getElementById("scenario-select");
    select.innerHTML = scenarioCatalog.length ? scenarioCatalog.map(function (item) {
      return '<option value="' + escapeHtml(item.id) + '">' + escapeHtml(item.name || item.id) + '</option>';
    }).join("") : '<option value="">未配置场景</option>';
    select.disabled = !scenarioCatalog.length;
  }

  function updateButtons() {
    var startButton = document.getElementById("btn-start");
    var directorStatus = currentDirectorState && currentDirectorState.director_status;
    var directorBusy = ["auto_running", "awaiting_analysis", "awaiting_authorization"].indexOf(directorStatus) >= 0;
    var analysisFailed = Boolean(directorAnalysisFailure(currentDirectorState));
    var clock = latestState && latestState.clock || {};
    var speedLocked = speedControlLocked || Boolean(clock.speed_locked_reason) ||
      directorStatus === "awaiting_authorization";
    startButton.disabled = running || directorBusy || analysisFailed || !currentScenarioId;
    startButton.textContent = analysisFailed ? "分析失败" :
      (directorStatus === "awaiting_analysis" ? "等待分析" :
        (directorStatus === "awaiting_authorization" ? "等待授权" :
          (directorStatus === "awaiting_review" ? "确认复核" : (paused ? "继续" : "启动"))));
    document.getElementById("btn-pause").disabled = !running;
    document.getElementById("btn-stop").disabled = !running && !directorBusy && !analysisFailed;
    document.querySelectorAll(".speed-btn").forEach(function (button) {
      button.disabled = !running || speedLocked;
    });
    var speedGroup = document.querySelector(".speed-group");
    if (speedGroup) {
      speedGroup.classList.toggle("speed-locked", speedLocked);
      speedGroup.setAttribute("aria-busy", pendingSpeedRequests > 0 ? "true" : "false");
      speedGroup.title = speedLocked
        ? "等待武器授权：仿真暂停在阶段边界，授权后恢复 " +
          Number(clock.speed_resume_value || speedResumeValue || 1) + "×"
        : "仿真倍率";
    }
  }

  async function startSim() {
    if (running || !currentScenarioId) return;
    if (currentDirectorState && currentDirectorState.director_status === "awaiting_review") {
      var reviewed = await runDirectorAction("review_checkpoint", document.getElementById("btn-start"));
      if (!reviewed) throw new Error("人工复核未记录");
      onState(await API.loadSimState());
      return;
    }
    var directorState = await runDirectorAction("start_auto", document.getElementById("btn-start"));
    if (!directorState) throw new Error("导演未能启动自动流程");
    var speed = Number(currentScenario && currentScenario.demo_controls && currentScenario.demo_controls.recommended_speed || 1);
    await setSpeed(speed);
    onState(await API.loadSimState());
    connectSSE();
    var mapDisplay = currentScenario && currentScenario.map_display || {};
    if (mapDisplay.expand_on_start) setMapExpanded(true);
    window.requestAnimationFrame(function () {
      Map.invalidateSize();
      if (Map.focusMissionView) Map.focusMissionView();
      else Map.focusScenarioView();
    });
  }

  async function pauseSim() {
    var directorState = await runDirectorAction("stop_auto", document.getElementById("btn-pause"));
    if (!directorState) throw new Error("导演未能暂停自动流程");
    running = false;
    paused = true;
    disconnectSSE();
    onState(await API.loadSimState());
  }

  async function stopSim() {
    if (currentDirectorState && ["completed", "unconfigured"].indexOf(currentDirectorState.director_status) < 0) {
      await API.runDirectorAction("stop_auto", {scenario_id: currentScenarioId});
    }
    await API.post("/api/v1/sim/stop", {});
    running = false;
    paused = false;
    disconnectSSE();
    onState(await API.loadSimState());
    document.getElementById("status-text").textContent = "已停止";
    document.getElementById("mode-tag").textContent = "停止";
    updateButtons();
  }

  async function resetSim() {
    if (!currentScenarioId) return;
    if (!(await configureDirector())) throw new Error("导演未能重置当前场景");
    running = false;
    paused = false;
    disconnectSSE();
    if (Workflow.reset) Workflow.reset();
    onState(await API.loadSimState());
    document.getElementById("status-text").textContent = "就绪";
    document.getElementById("mode-tag").textContent = "就绪";
    updateButtons();
  }

  function renderSpeedControls(multiplier, locked, resumeValue) {
    var applied = Number(multiplier || 1);
    speedControlLocked = Boolean(locked);
    speedResumeValue = Number(resumeValue || 1);
    document.querySelectorAll(".speed-btn").forEach(function (button) {
      button.classList.toggle("speed-active", Number(button.dataset.speed) === applied);
      button.setAttribute("aria-pressed", Number(button.dataset.speed) === applied ? "true" : "false");
    });
    var speedGroup = document.querySelector(".speed-group");
    if (speedGroup) {
      speedGroup.classList.toggle("speed-locked", Boolean(locked));
      speedGroup.dataset.currentSpeed = String(applied);
      if (locked) speedGroup.dataset.resumeSpeed = String(Number(resumeValue || 1));
      else delete speedGroup.dataset.resumeSpeed;
    }
  }

  function syncSpeedFromClock(clock) {
    if (!clock) return;
    var locked = Boolean(clock.speed_locked_reason);
    if (!pendingSpeedRequests || locked) {
      renderSpeedControls(clock.speed, locked, clock.speed_resume_value);
    }
  }

  function setSpeed(multiplier) {
    var requested = Number(multiplier);
    if (!Number.isFinite(requested) || requested <= 0) {
      return Promise.reject(new Error("无效的仿真倍率"));
    }
    var generation = ++speedRequestGeneration;
    pendingSpeedRequests += 1;
    updateButtons();
    var request = speedRequestQueue.catch(function () {}).then(function () {
      return API.post("/api/v1/sim/speed", {speed: requested});
    }).then(function (response) {
      var data = response.data || {};
      if (generation === speedRequestGeneration || data.speed_locked) {
        renderSpeedControls(
          Number(data.speed == null ? requested : data.speed),
          Boolean(data.speed_locked),
          data.speed_resume_value
        );
      }
      return data;
    }).finally(function () {
      pendingSpeedRequests = Math.max(0, pendingSpeedRequests - 1);
      updateButtons();
    });
    // Serialize requests so rapid clicks always leave the backend at the last
    // selected multiplier, regardless of network response ordering.
    speedRequestQueue = request.catch(function () {});
    return request;
  }

  function trackById(trackId) {
    return (latestState && latestState.fused_tracks || []).find(function (track) {
      return String(track.id || track.track_id || "") === String(trackId || "");
    }) || null;
  }

  function authorizationTarget(directorState) {
    var checkpoint = directorState && directorState.current_checkpoint;
    var expectedWave = checkpoint && typeof checkpoint === "object" &&
      checkpoint.engagement_wave != null ? Number(checkpoint.engagement_wave) : null;
    var candidates = (latestState && latestState.fused_tracks || []).filter(function (track) {
      var assessment = track.agent_assessment || {};
      var classification = String(track.classification || "").toUpperCase();
      return track.engagement_eligible === true && assessment.status === "confirmed" &&
        !/FISHING|CIVILIAN|MERCHANT/.test(classification);
    });
    if (Number.isFinite(expectedWave)) {
      var waveTarget = candidates.find(function (track) {
        return Number((track.engagement_action || {}).wave) === expectedWave;
      });
      if (waveTarget) return waveTarget;
    }
    return candidates[0] || null;
  }

  function warningDelaySeconds() {
    var warning = latestState && latestState.engagement_warning || {};
    var policy = currentScenario && currentScenario.engagement_policy || {};
    var delay = Number(warning.delay_sec || policy.warning_delay_sec || 300);
    return Number.isFinite(delay) && delay > 0 ? Math.round(delay) : 300;
  }

  function engagementAction(track) {
    var fallback = latestState && latestState.engagement_action || {};
    var action = track && track.engagement_action || fallback;
    var policy = currentScenario && currentScenario.engagement_policy || {};
    var actionParticipants = Array.isArray(action.participants) ? action.participants : [];
    var fallbackParticipants = Array.isArray(fallback.participants) ? fallback.participants : [];
    var participants = actionParticipants.length || action.wave != null
      ? actionParticipants : fallbackParticipants;
    return {
      assetId: action.asset_id || (policy.authorized_asset_ids || [])[0] || "ESCORT-01",
      weaponName: action.weapon_name || (policy.authorized_weapons || [])[0] || "舰载反舰导弹",
      actionLabel: action.action_label || policy.action_label || action.weapon_name ||
        (policy.authorized_weapons || [])[0] || "舰载反舰导弹",
      authorizationMessage: action.authorization_message || policy.authorization_message || "",
      coordinated: Boolean(action.coordinated || (action.wave == null && fallback.coordinated)),
      participants: participants,
      wave: action.wave == null ? null : Number(action.wave),
      coordinationChainId: action.coordination_chain_id || fallback.coordination_chain_id || null,
    };
  }

  function closeAuthorizationDialog() {
    var dialog = document.getElementById("authorization-dialog");
    if (!dialog || authorizationSubmitting) return;
    dialog.hidden = true;
    dialog.classList.remove("open");
    dialog.setAttribute("aria-hidden", "true");
    authorizationTrackId = null;
    authorizationAssetId = null;
    authorizationWeaponName = null;
    authorizationMode = "fire";
    if (authorizationPreviousFocus && document.contains(authorizationPreviousFocus)) {
      authorizationPreviousFocus.focus();
    }
    authorizationPreviousFocus = null;
  }

  function deferAuthorizationDialog() {
    if (authorizationSubmitting) return;
    if (authorizationMode === "fire" || authorizationMode === "warn") {
      authorizationDeferredKey = authorizationPromptKey;
      authorizationDeferredUntil = Date.now() + AUTHORIZATION_REMINDER_MS;
      authorizationPromptKey = null;
      var status = document.getElementById("status-text");
      if (status) {
        status.textContent = "已选择稍后决定；仿真仍暂停在授权点，15 秒后再次提示";
      }
    }
    closeAuthorizationDialog();
  }

  function showAuthorizationDialog(trackId, options) {
    options = options || {};
    var track = trackById(trackId);
    if (!track) return false;
    var dialog = document.getElementById("authorization-dialog");
    var confirmButton = document.getElementById("authorization-confirm");
    if (!dialog || !confirmButton) return false;
    authorizationMode = options.mode || "fire";
    authorizationTrackId = String(track.id || track.track_id);
    authorizationAssetId = options.assetId || null;
    authorizationWeaponName = options.weaponName || null;
    authorizationPreviousFocus = document.activeElement;
    document.getElementById("authorization-title").textContent =
      options.title || "武器攻击授权";
    document.getElementById("authorization-phase").textContent =
      options.phase || "ENGAGE";
    document.getElementById("authorization-target-name").textContent = Panels.contactLabel
      ? Panels.contactLabel(track) : authorizationTrackId;
    document.getElementById("authorization-track-id").textContent = authorizationTrackId;
    document.getElementById("authorization-assessment").textContent =
      (track.agent_assessment && track.agent_assessment.label) || "后端已确认";
    document.getElementById("authorization-message").textContent =
      options.message || "是否授权对该目标实施打击？";
    document.getElementById("authorization-action-label").textContent =
      options.actionLabel || "拟用武器";
    document.getElementById("authorization-action-value").textContent =
      options.actionValue || "舰载反舰导弹";
    document.getElementById("authorization-error").hidden = true;
    confirmButton.disabled = false;
    confirmButton.textContent = options.confirmText || "确认打击";
    var cancelButton = document.getElementById("authorization-cancel");
    if (cancelButton) {
      cancelButton.disabled = false;
      cancelButton.textContent = options.cancelText || "稍后决定（15秒后提醒）";
    }
    dialog.hidden = false;
    dialog.classList.add("open");
    dialog.setAttribute("aria-hidden", "false");
    window.requestAnimationFrame(function () { confirmButton.focus(); });
    return true;
  }

  function syncAuthorizationDialog(directorState) {
    var status = directorState && (directorState.director_status || directorState.status);
    var awaiting = status === "awaiting_authorization" || Boolean(directorState && directorState.awaiting_authorization);
    if (!awaiting) {
      authorizationDeferredKey = null;
      authorizationDeferredUntil = 0;
      var dialog = document.getElementById("authorization-dialog");
      if (
        dialog && !dialog.hidden && !authorizationSubmitting &&
        authorizationMode !== "launch_follow_uav"
      ) closeAuthorizationDialog();
      return;
    }
    var stage = directorState && directorState.authorization_stage;
    // Never infer FIRE from a generic awaiting_authorization status. The live
    // clock can arrive before the director poll and that race previously opened
    // the wrong dialog (or replaced WARN before the operator could see it).
    if (stage !== "warning" && stage !== "fire") return;
    var target = authorizationTarget(directorState);
    if (!target) return;
    var checkpoint = directorState.current_checkpoint || directorState.checkpoint_id || "ENGAGE";
    var checkpointId = typeof checkpoint === "object" ? checkpoint.checkpoint_id : checkpoint;
    var runId = directorState.run_id || latestState && latestState.clock && latestState.clock.run_id || "run";
    var key = [runId, checkpointId || "ENGAGE", stage, target.id || target.track_id].join(":");
    if (key === authorizationDeferredKey) {
      if (Date.now() < authorizationDeferredUntil) return;
      authorizationDeferredKey = null;
      authorizationDeferredUntil = 0;
    }
    if (key === authorizationPromptKey) return;
    if (stage === "warning") {
      if (showAuthorizationDialog(target.id || target.track_id, {
        mode: "warn",
        title: "无线电警告确认",
        phase: "警告",
        message: "武装船已进入警戒海域，是否立即发出一次无线电警告？",
        actionLabel: "警告内容",
        actionValue: "立即停止航行并驶离警戒海域",
        confirmText: "发出警告",
        cancelText: "稍后处置（15秒后提醒）"
      })) authorizationPromptKey = key;
      return;
    }
    var followsWarning = directorState.authorization_not_before_sec != null;
    var action = engagementAction(target);
    var authorizationMessage = action.authorizationMessage || (action.coordinated
      ? "是否授权多平台组成武器链，对目标实施协同打击？"
      : "是否授权对该目标实施武器打击？");
    var waveNames = {1: "第一波", 2: "第二波", 3: "第三波"};
    var waveLabel = Number.isFinite(action.wave) && action.wave > 0
      ? (waveNames[action.wave] || ("第" + action.wave + "波")) : "";
    var dialogTitle = waveLabel
      ? waveLabel + "攻击授权"
      : (action.coordinated ? "协同武器链授权" : "武器打击确认");
    var phaseLabel = waveLabel || (action.coordinated ? "协同打击" : "打击");
    if (showAuthorizationDialog(target.id || target.track_id, followsWarning ? {
      mode: "fire",
      assetId: action.assetId,
      weaponName: action.weaponName,
      title: dialogTitle,
      phase: phaseLabel,
      message: action.coordinated ? authorizationMessage : "目标未回应警告，是否授权实施武器打击？",
      actionLabel: action.coordinated ? "协同武器链" : "拟用武器",
      actionValue: action.actionLabel,
      confirmText: waveLabel ? ("授权" + waveLabel + "打击") : "确认打击",
      cancelText: "稍后决定（15秒后提醒）"
    } : {
      mode: "fire",
      assetId: action.assetId,
      weaponName: action.weaponName,
      title: dialogTitle,
      phase: phaseLabel,
      message: authorizationMessage,
      actionLabel: action.coordinated ? "协同武器链" : "拟用武器",
      actionValue: action.actionLabel,
      confirmText: waveLabel ? ("授权" + waveLabel + "打击") : "确认打击",
      cancelText: "稍后决定（15秒后提醒）",
    })) authorizationPromptKey = key;
  }

  function followLaunchPrompt() {
    if (!latestState) return null;
    if (latestState.follow_launch_prompt) return latestState.follow_launch_prompt;
    var prompts = latestState.follow_launch_prompts || [];
    return prompts.length ? prompts[0] : null;
  }

  function syncFollowLaunchDialog() {
    var prompt = followLaunchPrompt();
    var dialog = document.getElementById("authorization-dialog");
    if (!prompt) {
      if (
        dialog && !dialog.hidden && !authorizationSubmitting &&
        authorizationMode === "launch_follow_uav"
      ) closeAuthorizationDialog();
      return;
    }
    if (dialog && !dialog.hidden && authorizationMode !== "launch_follow_uav") return;
    var runId = latestState && latestState.clock && latestState.clock.run_id || "run";
    var key = [runId, prompt.task_id || "follow", prompt.asset_id, prompt.track_id].join(":");
    if (key === authorizationPromptKey) return;
    if (showAuthorizationDialog(prompt.track_id, {
      mode: "launch_follow_uav",
      assetId: prompt.asset_id || "UAV-CONFIRM-01",
      title: "补充侦察无人机派出确认",
      phase: "TRACK",
      message: prompt.message || "是否派出补充侦察无人机跟踪该目标？",
      actionLabel: "拟派平台",
      actionValue: prompt.asset_label || "补充侦察无人机",
      confirmText: "派出无人机",
      cancelText: "暂不派出"
    })) authorizationPromptKey = key;
  }

  async function issueWeaponAttack(trackId) {
    if (!trackId || authorizationSubmitting) return;
    authorizationSubmitting = true;
    var confirmButton = document.getElementById("authorization-confirm");
    var cancelButton = document.getElementById("authorization-cancel");
    if (confirmButton) {
      confirmButton.disabled = true;
      confirmButton.textContent = "命令下达中";
    }
    if (cancelButton) cancelButton.disabled = true;
    try {
      var response = await API.issueSimCommand({
        command_type: "fire",
        params: {
          track_id: trackId,
          asset_id: authorizationAssetId || engagementAction().assetId,
          weapon_name: authorizationWeaponName || engagementAction().weaponName,
        },
        authorization: {approved: true, authority: "operator"},
      });
      document.getElementById("status-text").textContent = "攻击命令已执行：" +
        (response.data && response.data.result && response.data.result.weapon_id || trackId);
      authorizationSubmitting = false;
      if (cancelButton) cancelButton.disabled = false;
      closeAuthorizationDialog();
      onState(await API.loadSimState());
    } catch (error) {
      document.getElementById("status-text").textContent = "攻击命令被拒绝：" + errorMessage(error);
      var errorElement = document.getElementById("authorization-error");
      if (errorElement) {
        errorElement.textContent = "后端拒绝命令：" + errorMessage(error);
        errorElement.hidden = false;
      }
    } finally {
      authorizationSubmitting = false;
      if (confirmButton) {
        confirmButton.disabled = false;
        confirmButton.textContent = "确认打击";
      }
      if (cancelButton) cancelButton.disabled = false;
    }
  }

  async function issueTargetWarning(trackId) {
    if (!trackId || authorizationSubmitting) return;
    authorizationSubmitting = true;
    var confirmButton = document.getElementById("authorization-confirm");
    var cancelButton = document.getElementById("authorization-cancel");
    if (confirmButton) {
      confirmButton.disabled = true;
      confirmButton.textContent = "警告下达中";
    }
    if (cancelButton) cancelButton.disabled = true;
    try {
      var response = await API.issueSimCommand({
        command_type: "warn",
        params: {track_id: trackId},
        authorization: {approved: true, authority: "operator"},
      });
      var result = response.data && response.data.result || {};
      var delay = Math.round(Number(result.delay_sec || warningDelaySeconds()));
      document.getElementById("status-text").textContent =
        "无线电警告已发出；继续观察 " + delay +
        " 个仿真秒，届时将弹出武器打击确认";
      authorizationSubmitting = false;
      if (cancelButton) cancelButton.disabled = false;
      closeAuthorizationDialog();
      onState(await API.loadSimState());
    } catch (error) {
      document.getElementById("status-text").textContent = "警告命令被拒绝：" + errorMessage(error);
      var errorElement = document.getElementById("authorization-error");
      if (errorElement) {
        errorElement.textContent = "后端拒绝命令：" + errorMessage(error);
        errorElement.hidden = false;
      }
    } finally {
      authorizationSubmitting = false;
      if (confirmButton) {
        confirmButton.disabled = false;
        confirmButton.textContent = "确认警告";
      }
      if (cancelButton) cancelButton.disabled = false;
    }
  }

  function onState(state) {
    if (
      !state || !state.clock ||
      !Array.isArray(state.assets) ||
      !Array.isArray(state.weapons) ||
      !Array.isArray(state.fused_tracks)
    ) return;
    var incomingClock = state.clock || {};
    var currentClock = latestState && latestState.clock || {};
    var runChanged = Boolean(
      incomingClock.run_id && currentClock.run_id &&
      String(incomingClock.run_id) !== String(currentClock.run_id)
    );
    if (
      incomingClock.run_id && currentClock.run_id &&
      String(incomingClock.run_id) === String(currentClock.run_id) &&
      Number(incomingClock.elapsed_sec || 0) + 0.001 < Number(currentClock.elapsed_sec || 0)
    ) return;
    var sameRun = incomingClock.run_id && currentClock.run_id &&
      String(incomingClock.run_id) === String(currentClock.run_id);
    var finalLifecycle = String(incomingClock.lifecycle || "").toLowerCase() === "completed" ||
      String(currentDirectorState && currentDirectorState.director_status || "").toLowerCase() === "completed";
    if (sameRun && finalLifecycle && latestState) {
      state = Object.assign({}, state);
      if (!state.assets.length && Array.isArray(latestState.assets) && latestState.assets.length) {
        state.assets = latestState.assets;
      }
      if (!state.weapons.length && Array.isArray(latestState.weapons) && latestState.weapons.length) {
        state.weapons = latestState.weapons;
      }
      if (!state.fused_tracks.length && Array.isArray(latestState.fused_tracks) && latestState.fused_tracks.length) {
        state.fused_tracks = latestState.fused_tracks;
      }
    }
    latestState = state;
    if (window.PlatformRunScores) window.PlatformRunScores.syncRun(state.clock.run_id, state.clock.lifecycle);
    if (window.PlatformOnboardRecovery) window.PlatformOnboardRecovery.render(state);
    if (window.PlatformAgentToolbox) window.PlatformAgentToolbox.syncRun(state.clock && state.clock.run_id);
    var clock = state.clock || {};
    if (currentDirectorState && clock.director_status) {
      currentDirectorState = Object.assign({}, currentDirectorState, {
        director_status: clock.director_status,
        status: clock.director_status,
        awaiting_authorization: clock.director_status === "awaiting_authorization",
        authorization_stage: Object.prototype.hasOwnProperty.call(clock, "authorization_stage")
          ? clock.authorization_stage : currentDirectorState.authorization_stage,
        authorization_not_before_sec: Object.prototype.hasOwnProperty.call(clock, "authorization_not_before_sec")
          ? clock.authorization_not_before_sec : currentDirectorState.authorization_not_before_sec,
      });
    }
    Panels.updateAll(state);
    Panels.updateWorkspace(state, currentScenario);
    Map.updateLiveState(
      state.assets || [], state.weapons || [], state.fused_tracks || [],
      Number(clock.elapsed_sec || 0), state.kill_chain_events || [],
      state.coordination_links || []
    );
    // A backend restart or reset creates a new run while an already-open
    // browser keeps Leaflet's old pan/zoom. Reframe once for the new run; do
    // not keep auto-fitting afterward, so operator pan/zoom remains usable.
    if (
      runChanged &&
      (!clock.scenario_id || String(clock.scenario_id) === String(currentScenarioId))
    ) {
      window.requestAnimationFrame(function () {
        Map.invalidateSize();
        Map.focusScenarioView();
      });
    }
    renderStory(state.scenario_story, state);
    refreshEvidenceProducts(state);
    syncSpeedFromClock(clock);
    updateReportControls(clock.run_id);
    running = Boolean(clock.running);
    var lifecycle = clock.lifecycle || (running ? "running" : "ready");
    paused = lifecycle === "paused";
    var statusLabels = {
      running: "仿真运行中", completed: "仿真完成", paused: "仿真已暂停",
      stopped: "仿真已停止", error: "仿真异常停止", ready: "场景就绪", empty: "就绪"
    };
    var directorStatus = currentDirectorState && currentDirectorState.director_status;
    var statusText = statusLabels[lifecycle] || "就绪";
    var modeText = ({
      running: "运行中", completed: "完成", paused: "暂停", stopped: "停止",
      error: "异常", ready: "就绪", empty: "就绪",
    })[lifecycle] || "就绪";
    if (latestState.onboard_recovery && latestState.onboard_recovery.blocked) {
      statusText = latestState.onboard_recovery.state === "recovered"
        ? "机载 Agent 已恢复，等待点击继续；后台演示保持暂停"
        : "机载 Agent 故障恢复中，后台演示保持暂停";
      modeText = latestState.onboard_recovery.state === "recovered" ? "待继续" : "机载恢复";
    } else if (directorStatus === "awaiting_authorization") {
      statusText = "等待操作员授权，仿真已暂停在阶段边界；稍后决定将再次提示";
      modeText = "待授权";
    } else if (directorStatus === "awaiting_review") {
      statusText = "后端分析已完成，等待操作员复核收尾结果";
      modeText = "待复核";
    } else if (followLaunchPrompt()) {
      statusText = "等待无人机派遣确认，仿真按当前倍率继续";
      modeText = "待确认";
    } else if (directorStatus === "awaiting_analysis") {
      statusText = running
        ? "后端分析中，本阶段仿真继续"
        : "后端分析中，仿真保持在阶段边界";
      modeText = "分析中";
    } else if (directorAnalysisFailure(currentDirectorState)) {
      statusText = "分析失败：" + directorAnalysisFailure(currentDirectorState) + "；请重置场景后重试";
      modeText = "分析失败";
    }
    document.getElementById("status-text").textContent = statusText;
    document.getElementById("mode-tag").textContent = modeText;
    syncFunctionShowcaseContext(clock.run_id);
    Workflow.syncRun(clock.run_id);
    updateButtons();
    if (!(latestState.onboard_recovery && latestState.onboard_recovery.blocked)) syncAuthorizationDialog(currentDirectorState);
    syncFollowLaunchDialog();
    if (!running && !directorOwnsLiveUpdates(currentDirectorState)) disconnectSSE();
  }

  function updateReportControls(runId) {
    if (runId && window.PlatformRunScores && window.PlatformRunScores.getSelectedRunId()) runId = window.PlatformRunScores.getSelectedRunId();
    var available = Boolean(runId);
    document.querySelectorAll("[data-report-format]").forEach(function (button) {
      button.disabled = !available;
    });
    var status = document.getElementById("run-report-status");
    if (!status) return;
    status.textContent = available ? "RUN " + runId : "尚无运行记录";
    status.title = available ? String(runId) : "";
    status.className = "status-chip " + (available ? "info" : "neutral");
  }

  function downloadRunReport(format) {
    var runId = window.PlatformRunScores && window.PlatformRunScores.getSelectedRunId() || latestState && latestState.clock && latestState.clock.run_id;
    if (!runId) {
      updateReportControls(null);
      return;
    }
    var link = document.createElement("a");
    link.href = API.runReportUrl(runId, format);
    link.hidden = true;
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  function connectSSE() {
    if (pollTimer || sseAbortController) return;
    sseAbortController = new AbortController();
    pollTimer = setInterval(function () { API.loadSimState().then(onState).catch(function () {}); }, SIM_POLL_INTERVAL_MS);
    fetch("/api/v1/sim/stream", {
      signal: sseAbortController.signal,
      headers: {Accept: "text/event-stream"},
    }).then(function (response) {
      if (!response.ok) throw new Error("SSE unavailable");
      sseReader = response.body.getReader();
      readSSE();
    }).catch(function () {});
  }

  async function readSSE() {
    var decoder = new TextDecoder();
    var buffer = "";
    try {
      while (sseReader) {
        var result = await sseReader.read();
        if (result.done) break;
        buffer += decoder.decode(result.value, {stream: true});
        var blocks = buffer.split("\n\n");
        buffer = blocks.pop() || "";
        blocks.forEach(function (block) {
          var eventLine = block.split("\n").find(function (line) { return line.indexOf("event: ") === 0; });
          var eventName = eventLine ? eventLine.slice(7).trim() : "message";
          if (eventName !== "sim_state") return;
          var dataLine = block.split("\n").find(function (line) { return line.indexOf("data: ") === 0; });
          if (dataLine) {
            try { onState(JSON.parse(dataLine.slice(6))); } catch (error) {}
          }
        });
      }
    } catch (error) {}
  }

  function disconnectSSE() {
    if (sseAbortController) sseAbortController.abort();
    sseAbortController = null;
    sseReader = null;
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = null;
  }

  function toggleLayer(name) {
    var visible = Map.toggleLayer(name);
    document.getElementById("btn-toggle-" + name).classList.toggle("layer-active", visible);
  }

  function updateMapStyleButton(visible) {
    var button = document.getElementById("btn-toggle-map-style");
    if (!button) return;
    button.classList.toggle("layer-active", visible);
    button.setAttribute("aria-pressed", visible ? "true" : "false");
    button.textContent = "地名";
    button.title = visible ? "隐藏地名标注" : "显示地名标注";
  }

  function toggleMapStyle() {
    updateMapStyleButton(Map.toggleMapLabels());
  }

  function setMapExpanded(expanded) {
    var layout = document.getElementById("main-layout");
    var button = document.getElementById("btn-toggle-map-expanded");
    layout.classList.toggle("map-expanded", Boolean(expanded));
    button.classList.toggle("layer-active", Boolean(expanded));
    button.setAttribute("aria-pressed", expanded ? "true" : "false");
    button.textContent = expanded ? "恢复工作区" : "大地图";
    sessionStorage.setItem("amos.map.expanded", expanded ? "1" : "0");
    window.setTimeout(function () { Map.invalidateSize(); }, 0);
  }

  function selectWorkspace(name) {
    if (!document.querySelector('[data-workspace-tab="' + name + '"]')) return;
    document.querySelectorAll("[data-workspace-tab]").forEach(function (button) {
      var selected = button.dataset.workspaceTab === name;
      button.classList.toggle("active", selected);
      button.setAttribute("aria-selected", selected ? "true" : "false");
    });
    document.querySelectorAll("[data-workspace-panel]").forEach(function (panel) {
      var selected = panel.dataset.workspacePanel === name;
      panel.hidden = !selected;
      panel.classList.toggle("active", selected);
    });
    sessionStorage.setItem("amos.workspace.tab", name);
  }

  function reflectWorkflowEvidence(view) {
    var algorithmEvidence = document.getElementById("workflow-algorithm-evidence");
    if (algorithmEvidence) algorithmEvidence.hidden = true;
    if (!view) {
      activeWorkflowStoryContext = null;
      if (latestStory) renderStory(latestStory, latestState);
    }
  }

  function initWorkspaceResize() {
    var root = document.documentElement;
    var resizer = document.getElementById("workspace-resizer");
    var stored = Number(localStorage.getItem("amos.workspace.width"));
    function bounds() {
      return {min: Math.min(420, window.innerWidth * 0.42), max: window.innerWidth * 0.58};
    }
    function apply(width, persist) {
      var limit = bounds();
      var value = Math.max(limit.min, Math.min(limit.max, width));
      root.style.setProperty("--workspace-width", Math.round(value) + "px");
      if (persist) localStorage.setItem("amos.workspace.width", Math.round(value));
      if (Map.invalidateSize) Map.invalidateSize();
    }
    if (stored > 0) apply(stored, false);
    resizer.addEventListener("pointerdown", function (event) {
      event.preventDefault();
      resizer.setPointerCapture(event.pointerId);
      resizer.classList.add("dragging");
    });
    resizer.addEventListener("pointermove", function (event) {
      if (!resizer.hasPointerCapture(event.pointerId)) return;
      apply(window.innerWidth - event.clientX, false);
    });
    resizer.addEventListener("pointerup", function (event) {
      if (!resizer.hasPointerCapture(event.pointerId)) return;
      resizer.releasePointerCapture(event.pointerId);
      resizer.classList.remove("dragging");
      var width = document.getElementById("dash-panel").getBoundingClientRect().width;
      apply(width, true);
    });
    resizer.addEventListener("keydown", function (event) {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      var current = document.getElementById("dash-panel").getBoundingClientRect().width;
      apply(current + (event.key === "ArrowLeft" ? 24 : -24), true);
    });
    window.addEventListener("resize", function () {
      if (window.innerWidth > 800) apply(document.getElementById("dash-panel").getBoundingClientRect().width, false);
    });
  }

  function renderDirectorState(state) {
    currentDirectorState = state && Object.keys(state).length ? state : null;
    updateButtons();
    renderDirectorFeedback(currentDirectorState);
  }

  function handleDirectorSubmission(state) {
    var checkpoint = state && state.current_checkpoint;
    var submission = checkpoint && typeof checkpoint === "object" && checkpoint.submission || null;
    var workflowId = submission && submission.workflow_id;
    var analysisStatus = checkpoint && typeof checkpoint === "object" && checkpoint.analysis_status;
    var checkpointKey = checkpoint && typeof checkpoint === "object"
      ? [checkpoint.checkpoint_id, analysisStatus, workflowId].join(":") : null;
    if (!checkpointKey || checkpointKey === handledDirectorCheckpoint) return;
    handledDirectorCheckpoint = checkpointKey;
    if (workflowId) {
      if (String(workflowId) !== String(directorWorkflowId || "")) {
        directorWorkflowId = String(workflowId);
        if (Workflow.track) Workflow.track(directorWorkflowId, state.run_id);
      }
    }
  }

  async function refreshDirectorState() {
    try {
      var state = await API.getDirectorState();
      if (state && state.scenario_id && currentScenarioId && String(state.scenario_id) !== String(currentScenarioId)) {
        renderDirectorState(null);
        return;
      }
      var simulationRunId = latestState && latestState.clock && latestState.clock.run_id;
      if (state && state.run_id && simulationRunId && String(state.run_id) !== String(simulationRunId)) {
        renderDirectorState(null);
        return;
      }
      renderDirectorState(state);
      handleDirectorSubmission(state);
      syncAuthorizationDialog(state);
      if (directorOwnsLiveUpdates(state)) ensureLiveUpdates();
    } catch (error) {
      renderDirectorState(null);
    }
  }

  function directorConfiguration() {
    var sameScenario = currentDirectorState &&
      String(currentDirectorState.scenario_id) === String(currentScenarioId);
    var branches = currentScenario && currentScenario.expected_branches || [];
    var firstBranch = branches.length && (branches[0].branch_id || branches[0].id);
    return {
      scenario_id: currentScenarioId,
      mode: sameScenario && currentDirectorState.mode || "integration",
      branch: sameScenario && currentDirectorState.branch || currentScenario && currentScenario.default_branch || firstBranch || "standard",
      seed: sameScenario && currentDirectorState.seed != null
        ? currentDirectorState.seed : currentScenario && currentScenario.default_seed,
    };
  }

  async function configureDirector() {
    try {
      var response = await API.configureDirector(directorConfiguration());
      var state = response.data || response;
      directorWorkflowId = null;
      handledDirectorCheckpoint = null;
      authorizationPromptKey = null;
      authorizationDeferredKey = null;
      authorizationDeferredUntil = 0;
      authorizationSubmitting = false;
      closeAuthorizationDialog();
      renderDirectorState(state);
      onState(await API.loadSimState());
      return true;
    } catch (error) {
      renderDirectorState(null);
      return false;
    }
  }

  async function runDirectorAction(action, button) {
    if (!currentScenarioId) return;
    button.disabled = true;
    try {
      var desired = directorConfiguration();
      var configuredForSelection = currentDirectorState &&
        String(currentDirectorState.scenario_id) === String(desired.scenario_id) &&
        String(currentDirectorState.mode) === String(desired.mode) &&
        String(currentDirectorState.branch) === String(desired.branch) &&
        Number(currentDirectorState.seed) === Number(desired.seed);
      if (!configuredForSelection && !(await configureDirector())) return;
      var response = await API.runDirectorAction(action, {scenario_id: currentScenarioId});
      var state = response.data || response;
      renderDirectorState(state);
      handleDirectorSubmission(state);
      onState(await API.loadSimState());
      if (action === "start_auto") connectSSE();
      return state;
    } catch (error) {
      return null;
    } finally {
      button.disabled = false;
      updateButtons();
    }
  }

  function bindControls() {
    document.getElementById("btn-start").addEventListener("click", function () { startSim().catch(showControlError); });
    document.getElementById("btn-pause").addEventListener("click", function () { pauseSim().catch(showControlError); });
    document.getElementById("btn-stop").addEventListener("click", function () { stopSim().catch(showControlError); });
    document.getElementById("btn-reset").addEventListener("click", function () { resetSim().catch(showControlError); });
    document.getElementById("scenario-select").addEventListener("change", function () {
      switchScenario(this.value, {reset: true}).catch(function () {});
    });
    document.getElementById("btn-focus-map").addEventListener("click", Map.focusScenarioView);
    document.getElementById("btn-toggle-map-style").addEventListener("click", toggleMapStyle);
    document.getElementById("btn-expand-workspace").addEventListener("click", function () {
      var expanded = document.getElementById("main-layout").classList.toggle("workspace-expanded");
      this.setAttribute("aria-pressed", expanded ? "true" : "false");
      this.textContent = expanded ? "恢复双栏" : "展开工作区";
      window.setTimeout(function () { Map.invalidateSize(); }, 0);
    });
    document.getElementById("btn-toggle-map-expanded").addEventListener("click", function () {
      setMapExpanded(!document.getElementById("main-layout").classList.contains("map-expanded"));
    });
    ["terrain", "hillshade", "contours", "sensors", "coordination", "ao"].forEach(function (name) {
      document.getElementById("btn-toggle-" + name).addEventListener("click", function () { toggleLayer(name); });
    });
    document.getElementById("media-lightbox-close").addEventListener("click", closeMedia);
    document.getElementById("media-detect-button").addEventListener("click", function () {
      detectActiveMedia().catch(function () {});
    });
    document.getElementById("media-lightbox-image").addEventListener("load", function () {
      if (activeDetectionMediaId) renderDetectionOverlay(detectionResults[activeDetectionMediaId] || null);
    });
    window.addEventListener("resize", function () {
      if (activeDetectionMediaId) renderDetectionOverlay(detectionResults[activeDetectionMediaId] || null);
    });
    document.getElementById("media-lightbox").addEventListener("click", function (event) { if (event.target === this) closeMedia(); });
    document.getElementById("btn-open-knowledge-graph").addEventListener("click", openKnowledgeGraph);
    document.getElementById("knowledge-graph-close").addEventListener("click", closeKnowledgeGraph);
    document.getElementById("knowledge-graph-dialog").addEventListener("click", function (event) {
      if (event.target === this) closeKnowledgeGraph();
    });
    document.getElementById("story-hero-image").addEventListener("click", function () { if (currentMediaId) showMedia(currentMediaId); });
    document.getElementById("story-media-strip").addEventListener("click", function (event) {
      var button = event.target.closest("[data-story-media-id]");
      if (button) showMedia(button.dataset.storyMediaId);
    });
    document.getElementById("authorization-cancel").addEventListener("click", deferAuthorizationDialog);
    document.getElementById("authorization-confirm").addEventListener("click", function () {
      if (authorizationMode === "launch_follow_uav") {
        issueFollowUavLaunch(authorizationTrackId, authorizationAssetId);
      } else if (authorizationMode === "warn") {
        issueTargetWarning(authorizationTrackId);
      } else {
        issueWeaponAttack(authorizationTrackId);
      }
    });
    document.addEventListener("keydown", function (event) {
      var mediaDialog = document.getElementById("media-lightbox");
      if (mediaDialog.classList.contains("open")) {
        if (event.key === "Escape") { event.preventDefault(); closeMedia(); return; }
        if (event.key === "Tab") {
          var controls = Array.from(mediaDialog.querySelectorAll("button, summary"));
          var first = controls[0], last = controls[controls.length - 1];
          if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
          else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        }
      }
      if (event.key === "Escape" && document.getElementById("knowledge-graph-dialog").classList.contains("open")) {
        closeKnowledgeGraph();
      }
      if (event.key === "Escape" && !document.getElementById("authorization-dialog").hidden) {
        deferAuthorizationDialog();
      }
    });
    document.querySelectorAll(".speed-btn").forEach(function (button) {
      button.addEventListener("click", function () { setSpeed(Number(this.dataset.speed)).catch(showControlError); });
    });
    document.querySelectorAll("[data-workspace-tab]").forEach(function (button) {
      button.addEventListener("click", function () { selectWorkspace(this.dataset.workspaceTab); });
    });
    document.querySelectorAll("[data-report-format]").forEach(function (button) {
      button.addEventListener("click", function () { downloadRunReport(this.dataset.reportFormat); });
    });
    document.addEventListener("amos:workflow-view", function (event) { reflectWorkflowEvidence(event.detail || null); });
    document.addEventListener("amos:score-run", function (event) { updateReportControls(event.detail && event.detail.run_id); });
    document.addEventListener("amos:onboard-release", function () { API.loadSimState().then(onState).catch(function () {}); });
    document.addEventListener("amos:workflow-activity-context", function (event) {
      activeWorkflowStoryContext = event.detail || null;
      if (latestStory) renderStory(latestStory, latestState);
    });
    document.addEventListener("amos:function-showcase-locate", function (event) {
      var activityId = event.detail && event.detail.activity_id;
      if (!activityId) return;
      selectWorkspace(event.detail.workspace || "execution");
      if (Workflow.locateActivity) Workflow.locateActivity(
        activityId,
        event.detail.activity_tab || "algorithm",
        event.detail.workflow_id || null
      );
    });
  }

  function showControlError(error) {
    document.getElementById("status-text").textContent = "操作失败：" + errorMessage(error);
  }

  async function init() {
    var query = new URLSearchParams(window.location.search);
    Map.init();
    if (FunctionShowcase && FunctionShowcase.init) FunctionShowcase.init();
    updateMapStyleButton(Map.getMapLabelsVisible());
    Panels.updateAll({});
    initWorkspaceResize();
    selectWorkspace(query.get("tab") || sessionStorage.getItem("amos.workspace.tab") || "situation");
    setMapExpanded(sessionStorage.getItem("amos.map.expanded") === "1");
    var initial = await Promise.all([
      API.loadScenarioSupport().catch(function () { return {}; }),
      API.loadScenarios(),
      API.loadSimState().catch(function () { return {}; }),
      API.loadRuntimeAlgorithms().catch(function () { return {status: "offline", algorithms: []}; }),
    ]);
    supportData = initial[0] || {};
    Panels.updateRuntimeAlgorithms(initial[3]);
    var catalogPayload = initial[1] || {};
    renderScenarioCatalog(catalogPayload.scenarios || catalogPayload);
    Workflow.init(API, {
      getScenarioId: function () { return currentScenarioId; },
      hasSimulationState: function () { return Boolean(latestState && latestState.clock && latestState.clock.run_id); },
      getRunId: function () { return latestState && latestState.clock && latestState.clock.run_id || null; },
      onAnalysis: renderStoryAnalysis,
      onTerminal: function () { API.loadSimState().then(onState).catch(function () {}); },
    });
    if (!scenarioCatalog.length) throw new Error("服务端未配置可用场景");
    var restoredState = initial[2] || {};
    var restoredId = restoredState.clock && restoredState.clock.scenario_id;
    var savedId = localStorage.getItem("amos.scenario.selected");
    var selectedId = [query.get("scenario"), restoredId, savedId, scenarioCatalog[0].id].find(function (id) {
      return id && scenarioCatalog.some(function (item) { return String(item.id) === String(id); });
    });
    var stateMatchesSelection = restoredId && String(restoredId) === String(selectedId);
    await switchScenario(selectedId, {
      reset: !stateMatchesSelection,
      state: stateMatchesSelection ? restoredState : null,
    });
    updateButtons();
    if (running) connectSSE();
    refreshDirectorState();
    directorTimer = setInterval(refreshDirectorState, DIRECTOR_REFRESH_INTERVAL_MS);
    algorithmTimer = setInterval(refreshRuntimeAlgorithms, ALGORITHM_REFRESH_INTERVAL_MS);
  }

  async function issueFollowUavLaunch(trackId, assetId) {
    if (!trackId || authorizationSubmitting) return;
    authorizationSubmitting = true;
    var confirmButton = document.getElementById("authorization-confirm");
    var cancelButton = document.getElementById("authorization-cancel");
    if (confirmButton) {
      confirmButton.disabled = true;
      confirmButton.textContent = "命令下达中";
    }
    if (cancelButton) cancelButton.disabled = true;
    try {
      var response = await API.issueSimCommand({
        command_type: "launch_follow_uav",
        params: {
          track_id: trackId,
          asset_id: assetId || "UAV-CONFIRM-01",
        },
        authorization: {approved: true, authority: "operator"},
      });
      document.getElementById("status-text").textContent = "补充侦察无人机已派出：" +
        (response.data && response.data.result && response.data.result.asset_id || assetId || "UAV-CONFIRM-01");
      authorizationSubmitting = false;
      if (cancelButton) cancelButton.disabled = false;
      closeAuthorizationDialog();
      onState(await API.loadSimState());
    } catch (error) {
      document.getElementById("status-text").textContent = "无人机派出命令被拒绝：" + errorMessage(error);
      var errorElement = document.getElementById("authorization-error");
      if (errorElement) {
        errorElement.textContent = "后端拒绝命令：" + errorMessage(error);
        errorElement.hidden = false;
      }
    } finally {
      authorizationSubmitting = false;
      if (confirmButton) {
        confirmButton.disabled = false;
        confirmButton.textContent = "派出无人机";
      }
      if (cancelButton) cancelButton.disabled = false;
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    bindControls();
    init().catch(function (error) {
      document.getElementById("status-text").textContent = "初始化失败：" + errorMessage(error);
    });
  });

  return {
    startSim: startSim,
    pauseSim: pauseSim,
    stopSim: stopSim,
    resetSim: resetSim,
    switchScenario: switchScenario,
    toggleLayer: toggleLayer,
    setSpeed: setSpeed,
    selectWorkspace: selectWorkspace,
    showStoryMedia: showMedia,
  };
})();
