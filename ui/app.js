(() => {
  const $ = (s) => document.querySelector(s);
  const MAX_BYTES = 52428800;
  const VALID_TABS = ["upload", "inspector", "publish", "ops"];
  const SESSION_RUN_KEY = "autoparts_active_run_id";
  const SESSION_OPERATOR_KEY = "autoparts_operator_name";
  const TERMINAL_NO_PUBLISH = new Set(["PUBLISHED", "ROLLED_BACK", "FAILED"]);

  const STAGE_META = [
    ["intake", "1. Intake"],
    ["map", "2. Map"],
    ["gate1", "3. Gate 1"],
    ["normalise", "4. Normalise"],
    ["gate2", "5. Gate 2"],
    ["publish", "6. Publish"],
  ];

  const SUPPLIER_NAMES = {
    sup_nexpart_midwest: "Midwest Nexpart",
    sup_apex_erp_national: "Apex National ERP",
    sup_velocity_custom_api: "Velocity Custom API",
    sup_heritage_flatfile: "Heritage Flat File",
    sup_independent_garage_xlsx: "Garage Spreadsheet",
  };

  const CONNECTOR_LABELS = {
    conn_class_a_nexpart: "Class A, Nexpart XML",
    conn_class_b_erp: "Class B, Major ERP",
    conn_class_c_rest_api: "Class C, Custom REST API",
    conn_class_d_legacy_flat: "Class D, Legacy Flat File",
    conn_class_e_spreadsheet: "Class E, Independent Spreadsheet",
  };

  const STATUS_LABELS = {
    RUNNING: "Running",
    AWAITING_MAPPING_CONFIRMATION: "Needs Mapping",
    COMPLETED: "Completed",
    HELD: "Held",
    PUBLISHED: "Published",
    ROLLED_BACK: "Rolled Back",
    FAILED: "Failed",
    STAGED: "Staged",
  };

  const VERDICT_LABELS = {
    PASS: "Pass",
    WARN: "Warn",
    WARN_APPROVED: "Warn (Approved)",
    BLOCK: "Blocked",
    PENDING: "Pending",
  };

  const GATE_LABELS = {
    gate1: "Gate 1",
    gate2: "Gate 2",
  };

  const CATEGORY_LABELS = {
    schema: "Schema",
    fitment: "Fitment",
    encoding: "Encoding",
    freshness: "Freshness",
    spc_anomaly: "SPC Anomaly",
    pricing: "Pricing",
    inventory: "Inventory",
  };

  const CANONICAL_FIELD_GROUPS = [
    {
      label: "Part Identity",
      fields: [
        ["part_number", "part_number — Part Number / SKU"],
        ["brand", "brand — Brand / Manufacturer"],
        ["description", "description — Product Description"],
        ["gtin", "gtin — GTIN / UPC Barcode"],
        ["supersession_part", "supersession_part — Supersession Part Number"],
        ["interchange_part", "interchange_part — Interchange Part Number"],
      ],
    },
    {
      label: "Pricing & Inventory",
      fields: [
        ["unit_price", "unit_price — Unit Price"],
        ["core_charge", "core_charge — Core Charge"],
        ["list_price", "list_price — List / MSRP Price"],
        ["currency", "currency — Currency Code"],
        ["qoh", "qoh — Quantity On Hand (QOH)"],
        ["atp", "atp — Available To Promise (ATP)"],
      ],
    },
    {
      label: "ACES Fitment & PIES",
      fields: [
        ["aces_year", "aces_year — ACES Vehicle Year"],
        ["aces_make", "aces_make — ACES Vehicle Make"],
        ["aces_model", "aces_model — ACES Vehicle Model"],
        ["aces_submodel", "aces_submodel — ACES Vehicle Submodel"],
        ["aces_engine", "aces_engine — ACES Vehicle Engine"],
        ["aces_fitment_id", "aces_fitment_id — ACES Fitment ID"],
        ["pies_category", "pies_category — PIES Product Category"],
        ["weight_lbs", "weight_lbs — Shipping Weight (lbs)"],
      ],
    },
    {
      label: "Feed Metadata & Ignore",
      fields: [
        ["feed_timestamp", "feed_timestamp — Feed Updated Timestamp"],
        ["warehouse_code", "warehouse_code — Warehouse / Location Code"],
        ["ignore", "ignore — Ignore / Unmapped Column"],
      ],
    },
  ];

  const GOODHART_LABELS = {
    forbid_generic_fitment_padding: "No Generic Fitment Padding",
    forbid_critical_gate_waivers: "No Critical Gate Waivers",
    forbid_hiding_freshness_unverifiable: "Freshness Warnings Visible",
    forbid_raw_feed_llm_leakage: "No Raw Feed LLM Leakage",
    enforce_row_sample_cap: "500-Row Sample Cap Enforced",
  };

  const CONNECTOR_EXPECTED_EXTS = {
    conn_class_a_nexpart: ["xml"],
    conn_class_b_erp: ["csv", "tsv", "txt"],
    conn_class_c_rest_api: ["json"],
    conn_class_d_legacy_flat: ["txt", "csv", "tsv", "flat"],
    conn_class_e_spreadsheet: ["xlsx", "xls", "csv"],
  };

  const VALID_OPS_SUBTABS = ["queue", "metrics", "tools"];

  const st = {
    upload: null,
    uploadSupplierId: null,
    duplicateRunMatch: null,
    quarantineManualOverride: false,
    preflightFile: null,
    runId: null,
    runData: null,
    findingsData: null,
    receiptData: null,
    snapshotId: null,
    sse: null,
    sseAlertActive: false,
    sseRetryRunId: null,
    selectSeq: 0,
    lastSeq: 0,
    unseen: [],
    allFindings: [],
    opsQueueRuns: [],
    activeOpsSubtab: "queue",
    findingsSort: { key: "severity", dir: "asc" },
    knownRuns: [],
    connectors: [],
    lastSyncedOperator: "",
    oneEmailRaw: null,
    oneEmailCopyText: "",
    oneEmailLoaded: false,
    copyTimer: null,
    lineageContext: null,
    memHitRate: null,
    llmCalls: null,
    activeBottleneckId: null,
    activeBottleneckDesc: null,
    connectorDefaults: {
      conn_class_a_nexpart: false,
      conn_class_b_erp: false,
      conn_class_c_rest_api: false,
      conn_class_d_legacy_flat: false,
      conn_class_e_spreadsheet: true,
    },
  };

  const esc = (s) =>
    String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  function humanizeSlug(raw, prefixRegex = /^(sup|conn)_/) {
    return String(raw || "")
      .replace(prefixRegex, "")
      .replace(/[_-]+/g, " ")
      .replace(/\b\w/g, (ch) => ch.toUpperCase())
      .trim();
  }

  function friendlySupplier(id) {
    if (!id) return "Unknown Supplier";
    return SUPPLIER_NAMES[id] || humanizeSlug(id, /^sup_/);
  }

  function friendlyConnector(id, supplierClass = "") {
    if (!id) return "—";
    if (CONNECTOR_LABELS[id]) return CONNECTOR_LABELS[id];
    const cls = supplierClass ? `Class ${supplierClass} · ` : "";
    return `${cls}${humanizeSlug(id, /^conn_/)}`;
  }

  function humanStatus(s) {
    const key = String(s || "").toUpperCase();
    return STATUS_LABELS[key] || humanizeSlug(key, /^$/);
  }

  function humanVerdict(v) {
    const key = String(v || "").toUpperCase();
    return VERDICT_LABELS[key] || key || "PENDING";
  }

  function humanGate(g) {
    const key = String(g || "").toLowerCase();
    return GATE_LABELS[key] || g || "—";
  }

  function humanCategory(c) {
    const key = String(c || "").toLowerCase();
    return CATEGORY_LABELS[key] || humanizeSlug(key, /^$/);
  }

  function formatShortTime(iso) {
    if (!iso || iso === "Never") return "Never";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString("en-US", {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
      timeZone: "UTC",
    }) + " UTC";
  }

  function formatSpcNumber(val) {
    const n = Number(val);
    if (!Number.isFinite(n)) return String(val ?? "—");
    return Number.isInteger(n) ? String(n) : n.toFixed(1).replace(/\.0$/, "");
  }

  function stageIconSvg(state) {
    if (state === "completed") {
      return '<svg class="stage-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3.5 8.5L6.5 11.5L12.5 4.5"/></svg>';
    }
    if (state === "failed") {
      return '<svg class="stage-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4.5 4.5L11.5 11.5M11.5 4.5L4.5 11.5"/></svg>';
    }
    if (state === "warning" || state === "awaiting_input") {
      return '<svg class="stage-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M8 3L14 13H2L8 3Z"/><path d="M8 6.8V9.5M8 11.2V11.6"/></svg>';
    }
    if (state === "held") {
      return '<svg class="stage-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M6 4V12M10 4V12"/></svg>';
    }
    if (state === "started") {
      return '<svg class="stage-icon" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><circle cx="8" cy="8" r="4"/></svg>';
    }
    return '<svg class="stage-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><circle cx="8" cy="8" r="4.5"/></svg>';
  }

  const STATE_SR_LABEL = {
    "": "Pending",
    started: "In progress",
    completed: "Completed",
    warning: "Completed with warnings",
    awaiting_input: "Awaiting action",
    failed: "Failed",
    held: "Held",
  };

  function setStagePillState(stageKey, state = "", isCurrent = false) {
    const li = document.querySelector(`#sse-stage-list li[data-stage="${stageKey}"]`);
    if (!li) return;
    const label = (STAGE_META.find(([k]) => k === stageKey) || [stageKey, stageKey])[1];
    li.className = state;
    if (isCurrent) li.setAttribute("aria-current", "step");
    else li.removeAttribute("aria-current");
    const sr = STATE_SR_LABEL[state] || state || "Pending";
    li.innerHTML = `${stageIconSvg(state)}<span>${esc(label)}</span><span class="sr-only"> (${esc(sr)})</span>`;
  }

  function resetAllStagePills() {
    STAGE_META.forEach(([k]) => setStagePillState(k, "", false));
    const mob = $("#mobile-stage-summary");
    if (mob) {
      mob.className = "mobile-stage-summary";
      mob.textContent = "No active run";
    }
  }

  function showGlobalAlert(msg, { retryRunId = null } = {}) {
    const box = $("#global-alert");
    if (!box) return;
    $("#global-alert-text").textContent = msg;
    st.sseRetryRunId = retryRunId || null;
    $("#btn-retry-alert")?.classList.toggle("hidden", !retryRunId);
    box.classList.remove("hidden");
  }

  function clearGlobalAlert() {
    st.sseAlertActive = false;
    st.sseRetryRunId = null;
    $("#btn-retry-alert")?.classList.add("hidden");
    $("#global-alert")?.classList.add("hidden");
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.message || `HTTP ${res.status}`);
    return data;
  }

  function setStatus(selector, msg, isError = false, isWarn = false) {
    const el = $(selector);
    if (!el) return;
    el.textContent = msg;
    el.classList.toggle("is-error", Boolean(isError));
    el.classList.toggle("is-warn", Boolean(isWarn) && !isError);
  }

  function setFieldError(inputSel, errSel, msg) {
    const inp = $(inputSel);
    const err = $(errSel);
    if (err) err.textContent = msg || "";
    if (inp) {
      if (msg) inp.setAttribute("aria-invalid", "true");
      else inp.removeAttribute("aria-invalid");
    }
  }

  async function withBusy(btn, busyLabel, fn) {
    if (!btn) return fn();
    const prevText = btn.textContent;
    const prevDisabled = btn.disabled;
    btn.disabled = true;
    btn.setAttribute("aria-busy", "true");
    btn.textContent = busyLabel;
    try {
      return await fn();
    } finally {
      btn.removeAttribute("aria-busy");
      btn.textContent = prevText;
      btn.disabled = prevDisabled;
      if (btn.id === "btn-start-run") updateStartRunHint();
      syncRunActionStates();
    }
  }

  const RESERVED_ACTORS = new Set(["system", "operator"]);

  function isValidOperator(name) {
    const v = String(name || "").trim();
    return Boolean(v && !RESERVED_ACTORS.has(v.toLowerCase()));
  }

  function updateStartRunHint() {
    const hint = $("#start-run-hint");
    const startBtn = $("#btn-start-run");
    const hasFile = Boolean(st.upload);
    const actorEl = $("#intake-operator-name");
    const hasActor = isValidOperator(actorEl ? actorEl.value : getSessionOperator());
    const canStart = hasFile && hasActor;
    if (startBtn && startBtn.getAttribute("aria-busy") !== "true") {
      startBtn.disabled = !canStart;
    }
    if (!hint) return;
    if (canStart) {
      hint.classList.add("hidden");
      return;
    }
    hint.classList.remove("hidden");
    if (!hasFile && !hasActor) {
      hint.textContent = "Upload a supplier file and enter your operator name above to start a run.";
    } else if (!hasFile) {
      hint.textContent = "Upload a supplier file above to enable starting a run.";
    } else {
      hint.textContent = 'Enter your operator name above (cannot be "system" or "operator") to start this run.';
    }
  }

  function rememberOperator(name, sourceSelector = null) {
    const clean = String(name || "").trim();
    if (!isValidOperator(clean)) return;
    const prev = st.lastSyncedOperator || "";
    st.lastSyncedOperator = clean;
    try {
      sessionStorage.setItem(SESSION_OPERATOR_KEY, clean);
    } catch (_) {}
    ["#intake-operator-name", "#map-approved-by", "#pub-approved-by"].forEach((sel) => {
      if (sel === sourceSelector) return;
      const inp = $(sel);
      if (!inp) return;
      const cur = inp.value.trim();
      if (!cur || cur === prev) inp.value = clean;
    });
    updateStartRunHint();
    syncRunActionStates();
  }

  function getSessionOperator() {
    try {
      const saved = sessionStorage.getItem(SESSION_OPERATOR_KEY);
      if (saved && !RESERVED_ACTORS.has(saved.toLowerCase())) return saved;
    } catch (_) {}
    return "";
  }

  function restoreSessionOperator() {
    const saved = getSessionOperator();
    if (saved) rememberOperator(saved);
    else updateStartRunHint();
  }

  function validateOperator(inputSelector, statusSelector, fieldErrSelector = null) {
    const val = ($(inputSelector)?.value || "").trim();
    if (!isValidOperator(val)) {
      const msg = 'Enter your name or handle (cannot be blank, "system", or "operator").';
      if (fieldErrSelector) setFieldError(inputSelector, fieldErrSelector, msg);
      else setStatus(statusSelector, msg, true);
      $(inputSelector)?.focus();
      return null;
    }
    if (fieldErrSelector) setFieldError(inputSelector, fieldErrSelector, "");
    rememberOperator(val, inputSelector);
    return val;
  }

  function syncQuarantineToggleDefault(force = false) {
    const chk = document.getElementById("chk-quarantine-rows");
    const preset = $("#preset-select")?.value || "";
    const connectorId = preset.split("|")[1] || "";
    if (chk && (force || !st.quarantineManualOverride) && connectorId in st.connectorDefaults) {
      chk.checked = Boolean(st.connectorDefaults[connectorId]);
    }
  }

  function handlePresetChange() {
    syncQuarantineToggleDefault(false);
    updateStagedFileBanner();
  }

  function fileExtLower(filename) {
    const m = String(filename || "").toLowerCase().match(/\.([a-z0-9]+)$/);
    return m ? m[1] : "";
  }

  function findDuplicateRunForSha(sha256, connectorId) {
    const sha12 = String(sha256 || "").slice(0, 12).toLowerCase();
    if (!sha12) return null;
    const sorted = sortRunsNewestFirst(st.knownRuns || []);
    return (
      sorted.find((r) => String(r.run_id || "").toLowerCase().includes(sha12) && r.connector_id === connectorId) ||
      sorted.find((r) => String(r.run_id || "").toLowerCase().includes(sha12)) ||
      null
    );
  }

  function updateStagedFileBanner() {
    if (!st.upload) return;
    const [selectedSup, selectedConn] = ($("#preset-select")?.value || "").split("|");
    const kb = ((st.upload.byte_size || 0) / 1024).toFixed(1);
    const bar = $("#staged-file-bar");
    const info = $("#staged-file-info");
    const dupBtn = $("#btn-resume-duplicate");
    const ext = fileExtLower(st.upload.filename);
    const expectedExts = CONNECTOR_EXPECTED_EXTS[selectedConn] || [];
    const formatMismatch = Boolean(ext && expectedExts.length && !expectedExts.includes(ext));
    const supplierChanged = Boolean(st.uploadSupplierId && selectedSup && selectedSup !== st.uploadSupplierId);
    const dupRun = findDuplicateRunForSha(st.upload.blob_sha256, selectedConn);
    st.duplicateRunMatch = dupRun;

    if (info) {
      info.textContent = `Staged: ${st.upload.filename} (${kb} KB · ${st.upload.detected_format}) · Target: ${friendlySupplier(selectedSup)}`;
    }
    if (dupBtn) {
      if (dupRun) {
        dupBtn.textContent = `Resume Existing Run (${shortRunSuffix(dupRun.run_id)})`;
        dupBtn.classList.remove("hidden");
      } else {
        dupBtn.classList.add("hidden");
      }
    }
    bar?.classList.toggle("is-warn", formatMismatch || supplierChanged || Boolean(dupRun));

    if (formatMismatch) {
      setStatus(
        "#upload-status",
        `Format mismatch: .${ext} does not match ${friendlyConnector(selectedConn)} (expects ${expectedExts.map((x) => "." + x).join(", ")}). Switch connector class or clear file before running.`,
        false,
        true
      );
    } else if (supplierChanged) {
      setStatus(
        "#upload-status",
        `Supplier changed to ${friendlySupplier(selectedSup)} (${friendlyConnector(selectedConn)}). Staged file ${st.upload.filename} will run under this new supplier, or click Clear File to upload a different feed.`,
        false,
        true
      );
    } else if (dupRun) {
      setStatus(
        "#upload-status",
        `Duplicate feed detected (SHA-256 ${st.upload.blob_sha256.slice(0, 12)} matches ${dupRun.run_id}). Click Resume Existing Run or start a fresh run.`,
        false,
        true
      );
    } else {
      setStatus(
        "#upload-status",
        `Ready to run: ${st.upload.filename} (${st.upload.detected_format}, ${st.upload.detected_encoding}) · SHA-256 ${st.upload.blob_sha256.slice(0, 12)}`
      );
    }
  }

  function persistRunId(runId) {
    try {
      if (runId) sessionStorage.setItem(SESSION_RUN_KEY, runId);
      else sessionStorage.removeItem(SESSION_RUN_KEY);
    } catch (_) {}
    try {
      const u = new URL(window.location.href);
      if (runId) u.searchParams.set("run", runId);
      else u.searchParams.delete("run");
      window.history.replaceState(null, "", `${u.pathname}${u.search}${u.hash}`);
    } catch (_) {}
  }

  function updateHeaderTelemetry() {
    const mem = st.memHitRate != null ? `${(st.memHitRate * 100).toFixed(0)}%` : "n/a";
    const llm = st.llmCalls != null ? String(st.llmCalls) : "n/a";
    const btl = st.activeBottleneckId || "None";
    const el = $("#header-telemetry");
    if (!el) return;
    el.innerHTML =
      `<span class="telemetry-seg"><span class="telemetry-seg-label">Map Cache</span> <strong class="telemetry-seg-val">${esc(mem)}</strong></span>` +
      `<span class="telemetry-seg"><span class="telemetry-seg-label">AI Calls</span> <strong class="telemetry-seg-val">${esc(llm)}</strong></span>` +
      `<span class="telemetry-seg"><span class="telemetry-seg-label">Blocker</span> <strong class="telemetry-seg-val">${esc(btl)}</strong></span>`;
    const desc = st.activeBottleneckDesc ? ` (${st.activeBottleneckDesc})` : "";
    el.title = `Cohort Mapping Memory Hit Rate: ${mem}, AI Calls per Onboarding: ${llm}, Top Cohort Bottleneck: ${btl}${desc}. Click to view Bottlenecks.`;
    el.setAttribute("aria-label", `Cohort mapping cache ${mem}, AI calls ${llm}, top blocker ${btl}${desc}. Open Ops Telemetry.`);
  }

  function setOpsSubtab(name) {
    const v = VALID_OPS_SUBTABS.includes(name) ? name : "queue";
    st.activeOpsSubtab = v;
    document.querySelectorAll(".ops-subtab-btn").forEach((b) => {
      const active = b.dataset.opsSubtab === v;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
      b.tabIndex = active ? 0 : -1;
    });
    document.querySelectorAll(".ops-subpanel").forEach((p) => {
      p.classList.toggle("active", p.dataset.opsPanel === v);
    });
  }

  function setTab(name, { updateHash = true, moveFocus = false } = {}) {
    const v = VALID_TABS.includes(name) ? name : "upload";
    document.querySelectorAll(".tab-btn").forEach((b) => {
      const active = b.dataset.tab === v;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
      b.tabIndex = active ? 0 : -1;
    });
    let activePanel = null;
    document.querySelectorAll(".tab-panel").forEach((p) => {
      const match = p.dataset.view === v;
      p.classList.toggle("active", match);
      if (match) activePanel = p;
    });
    if (updateHash && window.location.hash !== `#${v}`) {
      window.location.hash = v;
    }
    if (v === "ops") loadOps().catch(() => {});
    if (moveFocus && activePanel) {
      const target =
        activePanel.querySelector("h2:not(.hidden), .empty-run-banner:not(.hidden) strong") || $("#main-content");
      if (target) {
        if (!target.hasAttribute("tabindex")) target.setAttribute("tabindex", "-1");
        target.focus({ preventScroll: true });
      }
    }
  }

  function openConfirmDialog({ title, badge, badgeTone = "is-warn", description, details = [], confirmLabel, confirmClass = "btn-primary" }) {
    const dlg = $("#confirm-dialog");
    if (!dlg || typeof dlg.showModal !== "function") {
      return Promise.resolve(window.confirm(`${title}\n\n${description}`));
    }
    const opener = document.activeElement;
    $("#confirm-dialog-title").textContent = title;
    const badgeEl = $("#confirm-dialog-badge");
    badgeEl.textContent = badge || "CONFIRM";
    badgeEl.className = `verdict-badge ${badgeTone}`;
    $("#confirm-dialog-desc").textContent = description;
    $("#confirm-dialog-details").innerHTML = details
      .map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`)
      .join("");
    const btnOk = $("#btn-dialog-confirm");
    const btnCancel = $("#btn-dialog-cancel");
    btnOk.textContent = confirmLabel || "Confirm";
    btnOk.className = confirmClass;

    return new Promise((resolve) => {
      let settled = false;
      const finish = (accepted) => {
        if (settled) return;
        settled = true;
        btnOk.removeEventListener("click", onConfirm);
        btnCancel.removeEventListener("click", onCancel);
        dlg.removeEventListener("cancel", onCancel);
        dlg.removeEventListener("close", onClose);
        if (dlg.open) dlg.close();
        if (opener && typeof opener.focus === "function") opener.focus();
        resolve(accepted);
      };
      const onConfirm = () => finish(true);
      const onCancel = () => finish(false);
      const onClose = () => finish(false);
      btnOk.addEventListener("click", onConfirm);
      btnCancel.addEventListener("click", onCancel);
      dlg.addEventListener("cancel", onCancel);
      dlg.addEventListener("close", onClose);
      dlg.showModal();
      btnCancel.focus();
    });
  }

  function sortRunsNewestFirst(list) {
    return [...(Array.isArray(list) ? list : [])].sort((a, b) => {
      const ta = Date.parse(a?.started_at || "") || 0;
      const tb = Date.parse(b?.started_at || "") || 0;
      if (tb !== ta) return tb - ta;
      return String(b?.run_id || "").localeCompare(String(a?.run_id || ""));
    });
  }

  function shortRunSuffix(runId) {
    const id = String(runId || "");
    const numMatch = id.match(/-(\d+)$/);
    if (numMatch) return `#${numMatch[1]}`;
    const tail = id.split("-").pop() || "";
    return tail.length > 6 ? tail.slice(-4) : tail;
  }

  function formatRunSwitcherOption(r) {
    const sup = friendlySupplier(r.supplier_id);
    const fname = r.input_filename ? String(r.input_filename) : "";
    const shortFile = fname.length > 26 ? `${fname.slice(0, 23)}...` : fname;
    const suffix = shortRunSuffix(r.run_id);
    const statusTag = r.status === "ROLLED_BACK" ? "ROLLED BACK" : r.verdict || r.status || "PENDING";
    const timeTag = r.started_at ? ` · ${formatShortTime(r.started_at).replace(" UTC", "")}` : "";
    const fileTag = shortFile ? ` · ${shortFile}` : "";
    const suffixTag = suffix ? ` (${suffix})` : "";
    const label = `${sup}${fileTag}${suffixTag} · ${statusTag}${timeTag}`;
    return `<option value="${esc(r.run_id)}" title="${esc(r.run_id)}">${esc(label)}</option>`;
  }

  function populateRunSwitcher() {
    const sel = $("#run-switcher");
    if (!sel) return;
    const byId = new Map();
    if (st.runId) {
      byId.set(st.runId, {
        run_id: st.runId,
        supplier_id: st.runData?.supplier_id || "",
        input_filename: st.runData?.input_filename || "",
        status: st.runData?.status || "ACTIVE",
        verdict: st.runData?.verdict || "PENDING",
        started_at: st.runData?.started_at || "",
      });
    }
    st.knownRuns.forEach((r) => {
      if (!r?.run_id) return;
      if (!byId.has(r.run_id)) {
        byId.set(r.run_id, r);
      } else {
        const cur = byId.get(r.run_id);
        if (!cur.input_filename && r.input_filename) cur.input_filename = r.input_filename;
        if (!cur.started_at && r.started_at) cur.started_at = r.started_at;
      }
    });

    const activeGroup = [];
    const heldGroup = [];
    const otherGroup = [];
    byId.forEach((r) => {
      const s = String(r.status || "").toUpperCase();
      if (s === "RUNNING" || s === "AWAITING_MAPPING_CONFIRMATION" || s === "ACTIVE") activeGroup.push(r);
      else if (s === "HELD") heldGroup.push(r);
      else otherGroup.push(r);
    });

    const activeGroupSorted = sortRunsNewestFirst(activeGroup);
    const heldGroupSorted = sortRunsNewestFirst(heldGroup);
    const otherGroupSorted = sortRunsNewestFirst(otherGroup);

    const parts = [`<option value="">Select a run (${byId.size} available)</option>`];
    if (activeGroupSorted.length) {
      parts.push(`<optgroup label="Active (${activeGroupSorted.length})">${activeGroupSorted.map(formatRunSwitcherOption).join("")}</optgroup>`);
    }
    if (heldGroupSorted.length) {
      parts.push(`<optgroup label="Held (${heldGroupSorted.length})">${heldGroupSorted.map(formatRunSwitcherOption).join("")}</optgroup>`);
    }
    if (otherGroupSorted.length) {
      parts.push(`<optgroup label="Completed &amp; Archived (${otherGroupSorted.length})">${otherGroupSorted.map(formatRunSwitcherOption).join("")}</optgroup>`);
    }
    sel.innerHTML = parts.join("");
    sel.value = st.runId || "";
  }

  function setRunLoadingState(loading, runId = "") {
    const iLoad = $("#inspector-loading-state");
    const pLoad = $("#publish-loading-state");
    if (loading) {
      if ($("#inspector-loading-title")) {
        $("#inspector-loading-title").textContent = runId ? `Loading run ${runId}...` : "Loading onboarding run...";
      }
      if ($("#publish-loading-title")) {
        $("#publish-loading-title").textContent = runId ? `Loading verification summary for ${runId}...` : "Loading run verification summary...";
      }
      iLoad?.classList.remove("hidden");
      pLoad?.classList.remove("hidden");
      $("#inspector-empty-state")?.classList.add("hidden");
      $("#publish-empty-state")?.classList.add("hidden");
    } else {
      iLoad?.classList.add("hidden");
      pLoad?.classList.add("hidden");
    }
  }

  function clearCopyStatus() {
    if (st.copyTimer) {
      clearTimeout(st.copyTimer);
      st.copyTimer = null;
    }
    if ($("#copy-status")) $("#copy-status").textContent = "";
  }

  function setProgressMeter(meterSel, pctSel, pct, hasValue) {
    const meter = $(meterSel);
    const label = $(pctSel);
    if (!meter) return;
    meter.classList.remove("progress-pass", "progress-warn", "progress-block");
    if (!hasValue) {
      meter.value = 0;
      if (label) label.textContent = "—";
      return;
    }
    const num = Number(pct ?? 0);
    const clamped = Number.isFinite(num) ? Math.max(0, Math.min(100, num)) : 0;
    meter.value = clamped;
    if (clamped >= 90) meter.classList.add("progress-pass");
    else if (clamped >= 70) meter.classList.add("progress-warn");
    else meter.classList.add("progress-block");
    if (label) label.textContent = `${pct ?? 0}%`;
  }

  function resetActiveRunContext() {
    if (st.sse) {
      st.sse.close();
      st.sse = null;
    }
    st.runId = null;
    st.runData = null;
    st.findingsData = null;
    st.receiptData = null;
    st.snapshotId = null;
    st.lastSeq = 0;
    st.unseen = [];
    st.allFindings = [];
    st.oneEmailRaw = null;
    st.oneEmailCopyText = "";
    st.oneEmailLoaded = false;
    persistRunId(null);
    clearCopyStatus();
    setRunLoadingState(false);

    resetAllStagePills();
    $("#run-summary").textContent = "No active run";
    $("#mapping-panel")?.classList.add("hidden");
    $("#inspector-verdict-hero")?.classList.add("hidden");
    $("#publish-summary-card")?.classList.add("hidden");
    $("#publish-criticals-box")?.classList.add("hidden");
    $("#publish-warnings-box")?.classList.add("hidden");
    $("#one-email-slug-bar")?.classList.add("hidden");
    $("#one-email-header")?.classList.add("hidden");
    if ($("#one-email-subject")) $("#one-email-subject").textContent = "";
    $("#inspector-empty-state")?.classList.remove("hidden");
    $("#publish-empty-state")?.classList.remove("hidden");

    setProgressMeter("#aces-meter", "#aces-pct", 0, false);
    setProgressMeter("#pies-meter", "#pies-pct", 0, false);
    const g2c = $("#gate2-callout");
    if (g2c) {
      g2c.className = "callout";
      g2c.textContent = "Start or select a run to inspect ACES/PIES fitment coverage.";
    }
    $("#spc-badges").innerHTML = `<span class="muted">Run Gate 1 &amp; Gate 2 to evaluate statistical anomalies.</span>`;
    $("#one-email-box").textContent = "Run Gate 1 & Gate 2 to generate diagnostic...";
    $("#m7-remediation-summary")?.classList.add("hidden");
    const remDetails = $("#remediation-diff-details");
    if (remDetails) {
      remDetails.open = false;
      remDetails.classList.add("hidden");
    }
    if ($("#remediation-diff-tbody")) $("#remediation-diff-tbody").innerHTML = "";
    $("#receipt-summary")?.classList.add("hidden");
    $("#receipt-empty-note")?.classList.remove("hidden");
    $("#receipt-box").textContent = "No receipt loaded yet.";
    setStatus("#publish-status", "");
    setFieldError("#pub-approved-by", "#pub-operator-err", "");
    setFieldError("#pub-reason", "#pub-reason-err", "");
    renderFindingsTable();
    populateRunSwitcher();
    syncRunActionStates();
  }

  function syncRunActionStates() {
    const hasRun = Boolean(st.runId);
    const verdict = st.runData?.verdict || null;
    const status = String(st.runData?.status || "").toUpperCase();
    const isBlocked = verdict === "BLOCK";
    const isHeld = status === "HELD";
    const isTerminal = TERMINAL_NO_PUBLISH.has(status);
    const canPublish = hasRun && !isBlocked && !isTerminal && status !== "AWAITING_MAPPING_CONFIRMATION";
    const canHold = hasRun && !isTerminal && !isHeld;
    const rollbackOk = Boolean(st.snapshotId && st.receiptData?.rollback_available);
    const canMutate = hasRun && (canPublish || canHold || rollbackOk);
    const pubActorValid = isValidOperator($("#pub-approved-by")?.value || "");
    const mapActorValid = isValidOperator($("#map-approved-by")?.value || "");

    if ($("#btn-copy-email")) $("#btn-copy-email").disabled = !hasRun;
    if ($("#btn-download-email")) $("#btn-download-email").disabled = !hasRun;
    if ($("#btn-publish")) $("#btn-publish").disabled = !(canPublish && pubActorValid);
    const holdBtn = $("#btn-hold");
    if (holdBtn) {
      holdBtn.disabled = !(canHold && pubActorValid);
      holdBtn.textContent = isHeld ? "Already On Hold" : "Hold Run";
    }
    if ($("#btn-confirm-maps")) $("#btn-confirm-maps").disabled = !(hasRun && mapActorValid);
    if ($("#btn-download-receipt")) $("#btn-download-receipt").disabled = !hasRun;
    if ($("#btn-rollback")) $("#btn-rollback").disabled = !(rollbackOk && pubActorValid);
    $("#danger-action-strip")?.classList.toggle("is-inactive", !rollbackOk);
    if ($("#pub-approved-by")) $("#pub-approved-by").disabled = !canMutate;
    if ($("#pub-reason")) $("#pub-reason").disabled = !canMutate;
    const pubHint = $("#publish-actor-hint");
    if (pubHint) {
      if (canMutate && !pubActorValid) {
        pubHint.textContent = 'Enter your operator name above (cannot be "system" or "operator") to enable publish, hold, or rollback actions.';
        pubHint.classList.remove("hidden");
      } else {
        pubHint.classList.add("hidden");
      }
    }
  }

  async function loadTokensAndHealth() {
    const logoEl = $("#brand-logo");
    if (logoEl) {
      logoEl.onerror = () => {
        logoEl.src = "./assets/autoparts-logo.svg";
      };
    }
    try {
      const t = await fetch("./brand-tokens.json").then((r) => (r.ok ? r.json() : null));
      Object.entries(t?.tokens || {}).forEach(([k, v]) => {
        if (k.startsWith("--") && typeof v === "string") {
          document.documentElement.style.setProperty(k, v);
        }
      });
      const logoPath = t?.assets?.logo;
      if (logoEl && typeof logoPath === "string" && logoPath.trim()) {
        logoEl.src = logoPath.startsWith("./") || logoPath.startsWith("/") ? logoPath : `./${logoPath}`;
      }
    } catch (_) {}

    try {
      const h = await api("/api/health");
      const pill = $("#health-pill");
      pill.textContent = h.status === "ok" ? "API Online" : `API ${String(h.status || "OK").toUpperCase()}`;
      pill.title = `Database mode: ${h.sqlite_journal_mode || "wal"} · Schema v${h.schema_user_version ?? "?"}`;
      pill.className = "pill";
    } catch (e) {
      const pill = $("#health-pill");
      pill.textContent = "API Offline";
      pill.title = e.message;
      pill.className = "pill pill-err";
    }
    try {
      const cRes = await api("/api/connectors");
      const connectors = Array.isArray(cRes.connectors) ? cRes.connectors : [];
      st.connectors = connectors;
      connectors.forEach((c) => {
        if (c.supplier_id && !SUPPLIER_NAMES[c.supplier_id]) {
          SUPPLIER_NAMES[c.supplier_id] = humanizeSlug(c.supplier_id, /^sup_/);
        }
        if (c.connector_id && !CONNECTOR_LABELS[c.connector_id]) {
          CONNECTOR_LABELS[c.connector_id] = friendlyConnector(c.connector_id, c.supplier_class || "");
        }
        if (c.connector_id && c.auto_remediation) {
          st.connectorDefaults[c.connector_id] = Boolean(c.auto_remediation.quarantine_invalid_rows);
        }
      });
      if (connectors.length > 0) {
        const presetSel = $("#preset-select");
        if (presetSel) {
          const prevVal = presetSel.value;
          presetSel.innerHTML = connectors
            .map((c) => {
              const val = `${c.supplier_id}|${c.connector_id}`;
              const label = `${friendlyConnector(c.connector_id, c.supplier_class)} (${friendlySupplier(c.supplier_id)})`;
              return `<option value="${esc(val)}">${esc(label)}</option>`;
            })
            .join("");
          if (Array.from(presetSel.options).some((o) => o.value === prevVal)) {
            presetSel.value = prevVal;
          }
        }
        const dl = $("#explain-supplier-list");
        if (dl) {
          const seenSup = new Set();
          dl.innerHTML = connectors
            .filter((c) => c.supplier_id && !seenSup.has(c.supplier_id) && seenSup.add(c.supplier_id))
            .map(
              (c) =>
                `<option value="${esc(c.supplier_id)}">${esc(friendlySupplier(c.supplier_id))} (Class ${esc(
                  c.supplier_class || "?"
                )})</option>`
            )
            .join("");
        }
      }
      syncQuarantineToggleDefault();
    } catch (_) {}
    await loadOps().catch(() => {});
  }

  function clearStagedUpload() {
    st.upload = null;
    st.uploadSupplierId = null;
    st.duplicateRunMatch = null;
    st.quarantineManualOverride = false;
    syncQuarantineToggleDefault(true);
    if ($("#file-input")) $("#file-input").value = "";
    $("#staged-file-bar")?.classList.add("hidden");
    $("#staged-file-bar")?.classList.remove("is-warn");
    $("#btn-resume-duplicate")?.classList.add("hidden");
    $("#sheet-picker")?.classList.add("hidden");
    updateStartRunHint();
    setStatus("#upload-status", "");
  }

  async function handleUpload(file) {
    if (!file) return;
    if (file.size > MAX_BYTES) {
      setStatus("#upload-status", `Rejected: ${file.size.toLocaleString()} bytes exceeds the 50 MB upload cap.`, true);
      return;
    }
    clearGlobalAlert();
    const supplierId = $("#preset-select").value.split("|")[0];
    const fd = new FormData();
    fd.append("file", file);
    fd.append("supplier_id", supplierId);
    setStatus("#upload-status", "Uploading and hashing file...");
    try {
      const u = await api("/api/uploads", { method: "POST", body: fd });
      st.upload = u;
      st.uploadSupplierId = supplierId;
      $("#staged-file-bar")?.classList.remove("hidden");
      $("#xlsx-sheet-select").innerHTML = (u.sheets || [])
        .map((s) => `<option value="${esc(s)}">${esc(s)}</option>`)
        .join("");
      $("#sheet-picker").classList.toggle("hidden", !u.requires_sheet_selection);
      updateStagedFileBanner();
      updateStartRunHint();
    } catch (e) {
      setStatus("#upload-status", `Upload error: ${e.message}`, true);
    }
  }

  function runClientPreflight(file) {
    if (!file) return;
    st.preflightFile = file;
    const r = new FileReader();
    r.onload = () => {
      const bytes = new Uint8Array(r.result.slice(0, 4096));
      const hasBom = bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf;
      const isXlsxPk = bytes[0] === 0x50 && bytes[1] === 0x4b;
      const decoded = new TextDecoder("utf-8", { fatal: false }).decode(bytes).replace(/^\ufeff/, "");
      const trimmed = decoded.trimStart();
      const firstLine = (decoded.split(/\r?\n/)[0] || "").slice(0, 180);
      const isXml = !isXlsxPk && trimmed.startsWith("<");
      const isJson = !isXlsxPk && !isXml && (trimmed.startsWith("{") || trimmed.startsWith("["));
      let jsonPreview = null;
      if (isJson) {
        try {
          const parsed = JSON.parse(trimmed);
          if (Array.isArray(parsed)) {
            const firstKeys = parsed[0] && typeof parsed[0] === "object" ? Object.keys(parsed[0]).slice(0, 6) : [];
            jsonPreview = `Array (${parsed.length} items${firstKeys.length ? ` · keys: ${firstKeys.join(", ")}` : ""})`;
          } else if (parsed && typeof parsed === "object") {
            const keys = Object.keys(parsed).slice(0, 6);
            jsonPreview = `Object (keys: ${keys.join(", ") || "empty"})`;
          }
        } catch (_) {
          jsonPreview = trimmed.startsWith("[") ? "JSON Array (streaming preview)" : "JSON Object (streaming preview)";
        }
      }
      const formatGuess = isXlsxPk
        ? "Excel Workbook (.xlsx)"
        : isXml
        ? "XML Feed"
        : isJson
        ? `JSON Feed (${trimmed.startsWith("[") ? "Array" : "Object"})`
        : `Delimited (${[",", "\t", "|", ";"].sort((a, b) => firstLine.split(b).length - firstLine.split(a).length)[0]})`;
      const withinCap = file.size <= MAX_BYTES;
      const summaryEl = $("#preflight-summary");
      if (summaryEl) {
        summaryEl.classList.remove("hidden");
        summaryEl.innerHTML = [
          ["File", file.name],
          ["Size Check (≤ 50 MB)", `${(file.size / 1024).toFixed(1)} KB — ${withinCap ? "PASS" : "EXCEEDS CAP"}`],
          ["Detected Structure", formatGuess],
          ["UTF-8 BOM", hasBom ? "Present (auto-stripped by engine)" : "None"],
          ...(jsonPreview ? [["JSON Preview", jsonPreview]] : []),
        ]
          .map(([k, v]) => `<div><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`)
          .join("");
      }
      $("#preflight-empty-note")?.classList.add("hidden");
      $("#preflight-handoff-bar")?.classList.toggle("hidden", !withinCap);
      $("#preflight-out").textContent = JSON.stringify(
        {
          mode: "Local browser preview only — zero files uploaded",
          filename: file.name,
          bytes: file.size,
          within_50mb_cap: withinCap,
          utf8_bom: hasBom ? "Present" : "None",
          detected_structure: formatGuess,
          header_preview: isXlsxPk ? "(binary XLSX PK zip archive)" : jsonPreview || firstLine,
        },
        null,
        2
      );
    };
    r.readAsArrayBuffer(file.slice(0, 8192));
  }

  async function startRun() {
    if (!st.upload) return;
    clearGlobalAlert();
    const intakeActorInput = ($("#intake-operator-name")?.value || "").trim();
    const cachedActor =
      intakeActorInput ||
      ($("#map-approved-by")?.value || "").trim() ||
      ($("#pub-approved-by")?.value || "").trim() ||
      getSessionOperator();
    if (cachedActor && !intakeActorInput && $("#intake-operator-name")) {
      $("#intake-operator-name").value = cachedActor;
    }
    const actor = validateOperator("#intake-operator-name", "#upload-status", "#intake-operator-err");
    if (!actor) return;
    const btn = $("#btn-start-run");
    await withBusy(btn, "Starting Run...", async () => {
      const [supplier_id, connector_id] = $("#preset-select").value.split("|");
      const selected_sheet = st.upload.requires_sheet_selection
        ? $("#xlsx-sheet-select").value
        : st.upload.sheets?.[0] || null;
      st.lastSeq = 0;
      st.snapshotId = null;
      st.receiptData = null;
      st.oneEmailLoaded = false;
      resetAllStagePills();
      try {
        const fd = new FormData();
        fd.append("supplier_id", supplier_id);
        fd.append("connector_id", connector_id);
        fd.append("blob_sha256", st.upload.blob_sha256);
        fd.append("filename", st.upload.filename);
        if (selected_sheet) fd.append("selected_sheet", selected_sheet);
        fd.append("actor", actor);
        fd.append(
          "quarantine_invalid_rows",
          document.getElementById("chk-quarantine-rows").checked ? "true" : "false"
        );
        const res = await api("/api/runs", { method: "POST", body: fd });
        st.quarantineManualOverride = false;
        st.runId = res.run_id;
        persistRunId(res.run_id);
        st.unseen = res.unseen_headers || [];
        $("#run-summary").textContent = `${humanStatus(res.status)}`;
        renderMappingPanel(st.unseen, res.status === "AWAITING_MAPPING_CONFIRMATION");
        populateRunSwitcher();
        connectSSE(res.run_id);
        setTab("inspector", { moveFocus: true });
        await refreshRun(res.run_id).catch(() => {});
      } catch (e) {
        setStatus("#upload-status", `Run start failed: ${e.message}`, true);
      }
    });
  }

  function renderMappingPanel(headers, forceShow = false) {
    $("#mapping-panel").classList.toggle("hidden", !(forceShow || headers.length > 0));
    setStatus("#map-status", "");
    const knownKeys = new Set(CANONICAL_FIELD_GROUPS.flatMap((g) => g.fields.map(([k]) => k)));
    $("#mapping-tbody").innerHTML = headers
      .map((m, i) => {
        const proposed = (m.proposed_field || "").trim();
        const extraProposed =
          proposed && !knownKeys.has(proposed)
            ? `<option value="${esc(proposed)}" selected>${esc(proposed)} (proposed)</option>`
            : "";
        const groupsHtml = CANONICAL_FIELD_GROUPS.map(
          (g) =>
            `<optgroup label="${esc(g.label)}">${g.fields
              .map(
                ([val, label]) =>
                  `<option value="${esc(val)}"${proposed === val ? " selected" : ""}>${esc(label)}</option>`
              )
              .join("")}</optgroup>`
        ).join("");
        return (
          `<tr><td><code>${esc(m.raw_header)}</code></td>` +
          `<td><select data-idx="${i}" class="map-field" aria-label="Map raw header ${esc(
            m.raw_header
          )} to canonical field"><option value="">Select canonical field...</option>${extraProposed}${groupsHtml}</select></td>` +
          `<td class="num-cell">${Math.round((m.confidence || 0) * 100)}%</td>` +
          `<td>${esc(m.source)}</td>` +
          `<td>${esc((m.masked_samples || []).slice(0, 5).join(", "))}</td></tr>`
        );
      })
      .join("");
  }

  function connectSSE(runId) {
    if (st.sse) st.sse.close();
    const es = (st.sse = new EventSource(`/api/runs/${encodeURIComponent(runId)}/events`));
    const onEvt = (e) => {
      clearGlobalAlert();
      const ev = JSON.parse(e.data);
      if (ev.seq_num <= st.lastSeq) return;
      st.lastSeq = ev.seq_num;
      setStagePillState(ev.stage, ev.status, ev.status === "started" || ev.status === "awaiting_input");
      const mob = $("#mobile-stage-summary");
      if (mob) {
        const idx = STAGE_META.findIndex(([k]) => k === ev.stage);
        const stageNum = idx >= 0 ? idx + 1 : 1;
        const stageName = idx >= 0 ? STAGE_META[idx][1].replace(/^\d+\.\s*/, "") : ev.stage;
        if (e.type === "mapping_confirmation_required") {
          mob.className = "mobile-stage-summary is-warn";
          mob.textContent = "Stage 2/6 · Mapping Required";
        } else if (ev.status === "started") {
          mob.className = "mobile-stage-summary is-warn";
          mob.textContent = `Stage ${stageNum}/6 · ${stageName}...`;
        }
      }
      if (e.type === "mapping_confirmation_required") {
        st.unseen = ev.payload?.unseen_headers || st.unseen;
        renderMappingPanel(st.unseen, true);
        setTab("inspector", { moveFocus: true });
      }
      if (["run_completed", "run_failed", "gate_evaluated", "mapping_confirmation_required"].includes(e.type)) {
        refreshRun(runId).catch(() => {});
      }
      if (e.type === "run_completed" || e.type === "run_failed") es.close();
    };
    es.onerror = () => {
      if (es.readyState === EventSource.CLOSED) return;
      st.sseAlertActive = true;
      showGlobalAlert("Live pipeline stream interrupted. Refreshing run status from the server...");
      refreshRun(runId).catch(() => {
        showGlobalAlert(
          "Live pipeline stream lost and status refresh failed. Check server availability or click Retry Refresh.",
          { retryRunId: runId }
        );
      });
    };
    [
      "stage_started",
      "stage_completed",
      "mapping_confirmation_required",
      "gate_evaluated",
      "run_completed",
      "run_failed",
    ].forEach((t) => es.addEventListener(t, onEvt));
  }

  async function confirmMappings() {
    if (!st.runId) return;
    const approved_by = validateOperator("#map-approved-by", "#map-status", "#map-operator-err");
    if (!approved_by) return;
    const mappings = {};
    const missing = [];
    st.unseen.forEach((m, i) => {
      const sel = document.querySelector(`.map-field[data-idx="${i}"]`);
      const v = sel?.value.trim() || "";
      if (!v) missing.push(m.raw_header);
      else mappings[m.raw_header] = v;
    });
    if (missing.length > 0) {
      setStatus(
        "#map-status",
        `Select a canonical field (or Ignore / Unmapped) for ${missing.length} remaining header${
          missing.length === 1 ? "" : "s"
        }: ${missing.slice(0, 3).join(", ")}.`,
        true
      );
      return;
    }
    await withBusy($("#btn-confirm-maps"), "Confirming...", async () => {
      try {
        await api(`/api/runs/${encodeURIComponent(st.runId)}/mappings/confirm`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ approved_by, mappings, save_to_memory: true }),
        });
        $("#mapping-panel").classList.add("hidden");
        setStatus("#map-status", "Mappings confirmed and saved to mapping memory.");
        await refreshRun(st.runId);
      } catch (e) {
        setStatus("#map-status", `Confirm failed: ${e.message}`, true);
      }
    });
  }

  function compareFindings(a, b) {
    const sevRank = (r) => (String(r.severity || "").toUpperCase() === "CRITICAL" ? 0 : 1);
    const gateRank = (r) => (String(r.gate || "").toLowerCase() === "gate1" ? 0 : 1);
    const lineRank = (r) => {
      const n = Number(r.line_number);
      return Number.isFinite(n) && n > 0 ? n : 9999999;
    };
    const { key, dir } = st.findingsSort;
    const mult = dir === "desc" ? -1 : 1;

    let cmp = 0;
    if (key === "gate") cmp = gateRank(a) - gateRank(b);
    else if (key === "line") cmp = lineRank(a) - lineRank(b);
    else if (key === "count") cmp = Number(a.total_failure_count || 0) - Number(b.total_failure_count || 0);
    else cmp = sevRank(a) - sevRank(b);

    if (cmp !== 0) return cmp * mult;
    if (sevRank(a) !== sevRank(b)) return sevRank(a) - sevRank(b);
    if (gateRank(a) !== gateRank(b)) return gateRank(a) - gateRank(b);
    if (lineRank(a) !== lineRank(b)) return lineRank(a) - lineRank(b);
    return String(a.check_id || "").localeCompare(String(b.check_id || ""));
  }

  function updateFindingsSortHeaders() {
    document.querySelectorAll("#findings-table th").forEach((th) => {
      const btn = th.querySelector(".th-sort-btn");
      if (!btn) return;
      const isCur = btn.dataset.sortKey === st.findingsSort.key;
      th.setAttribute("aria-sort", isCur ? (st.findingsSort.dir === "asc" ? "ascending" : "descending") : "none");
    });
    const sortSel = $("#filter-sort");
    const val = `${st.findingsSort.key}:${st.findingsSort.dir}`;
    if (sortSel && Array.from(sortSel.options).some((o) => o.value === val)) {
      sortSel.value = val;
    }
  }

  function renderFindingsTable() {
    const tbody = $("#findings-tbody");
    const countLabel = $("#findings-count-label");
    if (!tbody) return;
    updateFindingsSortHeaders();
    if (!st.runId) {
      tbody.innerHTML = `<tr><td colspan="8" class="table-empty">No findings loaded. Start a run or select one from the Run Switcher.</td></tr>`;
      if (countLabel) countLabel.textContent = "0 findings";
      return;
    }
    const sev = $("#filter-severity")?.value || "ALL";
    const gate = $("#filter-gate")?.value || "ALL";
    const q = ($("#findings-search")?.value || "").trim().toLowerCase();

    const filtered = st.allFindings
      .filter((r) => {
        if (sev !== "ALL" && String(r.severity || "").toUpperCase() !== sev) return false;
        if (gate !== "ALL" && String(r.gate || "").toLowerCase() !== gate) return false;
        if (q) {
          const hay = `${r.sku || ""} ${r.check_id || ""} ${r.message || ""} ${r.category || ""} ${humanCategory(
            r.category
          )}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      })
      .sort(compareFindings);

    if (countLabel) {
      countLabel.textContent =
        filtered.length === st.allFindings.length
          ? `${filtered.length} ${filtered.length === 1 ? "finding" : "findings"}`
          : `Showing ${filtered.length} of ${st.allFindings.length} findings`;
    }

    if (!filtered.length) {
      tbody.innerHTML = st.allFindings.length
        ? `<tr><td colspan="8" class="table-empty">No findings match the current filter. Click Reset to show all ${st.allFindings.length} findings.</td></tr>`
        : `<tr><td colspan="8" class="table-empty">No Gate 1 or Gate 2 defects recorded for this run.</td></tr>`;
      return;
    }

    const supplierId = st.runData?.supplier_id || "";
    const runId = st.runData?.run_id || st.runId || "";
    tbody.innerHTML = filtered
      .map((r) => {
        const lineText = r.line_number === 0 ? "File-level" : r.line_number ?? "—";
        const skuCell = r.sku
          ? `<button type="button" class="btn-link-sku" data-explain-sku="${esc(r.sku)}" data-supplier-id="${esc(
              supplierId
            )}" data-run-id="${esc(runId)}">${esc(r.sku)}</button>`
          : "—";
        const sevCls = r.severity === "CRITICAL" ? "badge-err" : "badge-warn";
        const sevText = r.severity === "CRITICAL" ? "Critical" : "Warning";
        return (
          `<tr><td data-label="Gate">${esc(humanGate(r.gate))}</td>` +
          `<td data-label="Line" class="num-cell line-cell">${esc(lineText)}</td>` +
          `<td data-label="SKU">${skuCell}</td>` +
          `<td data-label="Check ID"><code>${esc(r.check_id)}</code></td>` +
          `<td data-label="Severity"><span class="${sevCls}">${esc(sevText)}</span></td>` +
          `<td data-label="Category">${esc(humanCategory(r.category))}</td>` +
          `<td data-label="Message">${esc(r.message)}</td>` +
          `<td data-label="Count / Cap" class="num-cell">${esc(r.total_failure_count)}${
            r.is_capped ? " (capped)" : ""
          }</td></tr>`
        );
      })
      .join("");
  }

  function renderVerdictHeroAndPublishSummary(run, f) {
    const verdict = run.verdict || "PENDING";
    const status = String(run.status || "RUNNING").toUpperCase();
    const cov = f.aces_pies_coverage || {};
    const totalCrit = Number(run.gate1_critical || 0) + Number(run.gate2_critical || 0);
    const totalWarn = Number(run.gate1_warnings || 0) + Number(run.gate2_warnings || 0);
    const acesPct = cov.aces_fitment_coverage_pct ?? run.fitment_coverage_pct ?? 0;
    const piesPct = cov.pies_completeness_pct ?? 0;
    const totalSkus = cov.total_skus ?? st.receiptData?.sku_count ?? "—";
    const quarantinedCount = Number(run.quarantined_count || 0);
    const spcBadges = f.spc_anomaly_badges || [];
    const spcCount = spcBadges.length;
    const supLabel = friendlySupplier(run.supplier_id);

    const isRolledBack = status === "ROLLED_BACK";
    const isFailed = status === "FAILED";
    const isPublished = status === "PUBLISHED";
    const isBlocked = verdict === "BLOCK";

    const badgeText = isRolledBack ? "Rolled Back" : isFailed ? "Failed" : humanVerdict(verdict);
    const badgeTone =
      isFailed || isBlocked ? "is-block" : isRolledBack ? "is-warn" : verdict === "PASS" ? "is-pass" : "is-warn";
    const heroTone =
      isFailed || isBlocked ? "verdict-block" : isRolledBack ? "verdict-warn" : verdict === "PASS" ? "verdict-pass" : "verdict-warn";

    setRunLoadingState(false);
    $("#inspector-empty-state")?.classList.add("hidden");
    $("#publish-empty-state")?.classList.add("hidden");

    const hero = $("#inspector-verdict-hero");
    if (hero) {
      hero.className = `verdict-hero ${heroTone}`;
      const badgeEl = $("#verdict-hero-badge");
      badgeEl.textContent = badgeText;
      badgeEl.className = `verdict-badge ${badgeTone}`;
      $("#verdict-hero-title").textContent = isRolledBack
        ? `Snapshot Rolled Back (${supLabel})`
        : isFailed
        ? `Pipeline Run Failed (${supLabel})`
        : isPublished
        ? `Published Live (${supLabel})`
        : isBlocked
        ? `Blocked from Publish: ${totalCrit} critical defect${totalCrit === 1 ? "" : "s"} found`
        : status === "AWAITING_MAPPING_CONFIRMATION"
        ? `Mapping Confirmation Required (${supLabel})`
        : verdict === "PASS"
        ? `Ready for Two-Key Publish (${supLabel})`
        : `Review Warnings Before Publish (${supLabel})`;
      $("#verdict-hero-meta").innerHTML =
        `<span class="verdict-meta-item">Status: ${esc(humanStatus(status))}</span>` +
        `<span class="verdict-meta-item">Critical: ${esc(totalCrit)}</span>` +
        `<span class="verdict-meta-item">Warnings: ${esc(totalWarn)}</span>` +
        `<span class="verdict-meta-item">ACES Fitment: ${esc(acesPct)}%</span>`;
      $("#btn-hero-copy-email")?.classList.toggle("hidden", !st.runId);
      $("#btn-hero-to-publish")?.classList.toggle(
        "hidden",
        isBlocked || isRolledBack || isFailed || status === "AWAITING_MAPPING_CONFIRMATION"
      );
      const holdHeroBtn = $("#btn-hero-to-hold");
      if (holdHeroBtn) {
        holdHeroBtn.classList.toggle("hidden", !isBlocked || isRolledBack || isFailed);
        holdHeroBtn.textContent = status === "HELD" ? "View Hold & Receipt" : "Review Hold Options";
      }
    }

    const pubCard = $("#publish-summary-card");
    if (pubCard) {
      pubCard.classList.remove("hidden");
      const pb = $("#pub-sum-verdict-badge");
      pb.textContent = badgeText;
      pb.className = `verdict-badge ${badgeTone}`;
      $("#pub-sum-supplier").textContent = `${supLabel} (${friendlyConnector(run.connector_id)})`;
      $("#pub-sum-run-sha").innerHTML = `${esc(humanStatus(status))}, <code class="mono-val">${esc((run.input_sha256 || "n/a").slice(0, 12))}</code>`;
      $("#pub-sum-defects").textContent = `${totalCrit} critical / ${totalWarn} warning${totalWarn === 1 ? "" : "s"}`;
      $("#pub-sum-fitment").textContent = `ACES ${acesPct}%, PIES ${piesPct}%`;
      $("#pub-sum-skus").textContent = `${totalSkus} staged / ${quarantinedCount} quarantined`;
      $("#pub-sum-spc").textContent = spcCount ? `${spcCount} anomaly badge${spcCount === 1 ? "" : "s"}` : "None";

      const noteEl = $("#publish-gate-note");
      $("#btn-pub-copy-email")?.classList.toggle("hidden", !isBlocked || isRolledBack || isFailed);
      if (noteEl) {
        if (isRolledBack) {
          noteEl.className = "callout";
          noteEl.textContent =
            "This run was rolled back and is now closed. Upload a new supplier feed on Intake to publish updated catalog data.";
        } else if (isFailed) {
          noteEl.className = "callout is-block";
          noteEl.textContent =
            "This run failed during execution and cannot be published. Review the findings and start a new run from Intake.";
        } else if (isBlocked && status === "HELD") {
          noteEl.className = "callout is-block";
          noteEl.textContent =
            "This run is already on Hold and Approve & Publish is disabled because Gate 1 or Gate 2 returned BLOCK. Copy the One-Email Supplier Diagnostic above to send line-numbered fixes to the supplier.";
        } else if (isBlocked) {
          noteEl.className = "callout is-block";
          noteEl.textContent =
            "Approve & Publish is disabled because Gate 1 or Gate 2 returned BLOCK. Copy the One-Email Supplier Diagnostic above or place the run on Hold with a reason.";
        } else if (isPublished) {
          noteEl.className = "callout is-ok";
          noteEl.textContent =
            "This run is already published. You can download the Forensic Audit Receipt or trigger an emergency Snapshot Rollback below.";
        } else if (status === "HELD") {
          noteEl.className = "callout";
          noteEl.textContent =
            "This run is currently on Hold. Review the findings below and enter your operator name when ready to Approve & Publish.";
        } else if (totalWarn > 0 || spcCount > 0) {
          noteEl.className = "callout";
          noteEl.textContent = `Review the ${totalWarn} warning${totalWarn === 1 ? "" : "s"} and ${spcCount} SPC alert${
            spcCount === 1 ? "" : "s"
          } listed below before approving live publication.`;
        } else {
          noteEl.className = "callout is-ok";
          noteEl.textContent = "All Gate 1 and Gate 2 checks passed. Enter your operator name to sign and publish.";
        }
      }

      const critBox = $("#publish-criticals-box");
      const critList = $("#publish-criticals-list");
      const criticals = st.allFindings
        .filter((r) => String(r.severity || "").toUpperCase() === "CRITICAL")
        .sort(compareFindings);
      if (critBox && critList) {
        if (!isRolledBack && !isFailed && criticals.length > 0) {
          critList.innerHTML = criticals
            .slice(0, 6)
            .map((c) => {
              const lineStr = c.line_number === 0 ? "File-level" : `L${c.line_number}`;
              return `<li><code>${esc(c.check_id)}</code> (${esc(humanGate(c.gate))} · ${esc(lineStr)}): ${esc(c.message)}${
                c.total_failure_count > 1 ? ` (${esc(c.total_failure_count)} rows)` : ""
              }</li>`;
            })
            .join("");
          critBox.classList.remove("hidden");
        } else {
          critBox.classList.add("hidden");
        }
      }

      const warnBox = $("#publish-warnings-box");
      const warnList = $("#publish-warnings-list");
      const warnings = st.allFindings.filter(
        (r) => String(r.severity || "").toUpperCase() === "WARNING" && String(r.category || "").toLowerCase() !== "spc_anomaly"
      );
      if (warnBox && warnList) {
        if (!isRolledBack && !isFailed && (warnings.length > 0 || spcBadges.length > 0)) {
          const items = [
            ...warnings.slice(0, 6).map((w) => {
              const lineStr = w.line_number === 0 || w.line_number == null ? "File-level" : `L${w.line_number}`;
              return `<li><code>${esc(w.check_id)}</code> (${esc(humanGate(w.gate))} · ${esc(lineStr)}): ${esc(w.message)}${
                w.total_failure_count > 1 ? ` (${esc(w.total_failure_count)} rows)` : ""
              }</li>`;
            }),
            ...spcBadges.slice(0, 4).map(
              (b) =>
                `<li><strong>SPC:</strong> ${esc(b.label)} (${esc(formatSpcNumber(b.metric_value))} vs ${esc(
                  formatSpcNumber(b.threshold)
                )} · ${esc(b.affected_skus)} ${b.affected_skus === 1 ? "SKU" : "SKUs"})</li>`
            ),
          ];
          warnList.innerHTML = items.join("");
          warnBox.classList.remove("hidden");
        } else {
          warnBox.classList.add("hidden");
        }
      }
    }
  }

  function renderReceiptSummary(receipt) {
    const box = $("#receipt-summary");
    if (!box || !receipt) return;
    box.classList.remove("hidden");
    const rawWho = String(receipt.who || "").trim();
    const whoLabel = !rawWho || RESERVED_ACTORS.has(rawWho.toLowerCase()) ? "Automated Gate Hold" : rawWho;
    box.innerHTML = [
      ["Action / Status", `${humanStatus(receipt.what || "—")} (${humanStatus(receipt.status || "—")})`],
      ["Signed By", whoLabel],
      ["Snapshot ID", receipt.snapshot_id || "—"],
      ["SKU Count", String(receipt.sku_count ?? 0)],
      ["Config Version", receipt.config_version || "—"],
      ["Input SHA-256", (receipt.input_sha256 || "—").slice(0, 16) + "..."],
      ["Rollback Available", receipt.rollback_available ? "Yes" : "No"],
    ]
      .map(([k, v]) => `<div><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`)
      .join("");
  }

  function syncStepperFromRun(run) {
    const status = String(run.status || "").toUpperCase();
    const g1Crit = Number(run.gate1_critical || 0);
    const g1Warn = Number(run.gate1_warnings || 0);
    const g2Crit = Number(run.gate2_critical || 0);
    const g2Warn = Number(run.gate2_warnings || 0);
    const mob = $("#mobile-stage-summary");

    if (status === "AWAITING_MAPPING_CONFIRMATION") {
      setStagePillState("intake", "completed", false);
      setStagePillState("map", "awaiting_input", true);
      setStagePillState("gate1", "", false);
      setStagePillState("normalise", "", false);
      setStagePillState("gate2", "", false);
      setStagePillState("publish", "", false);
      if (mob) {
        mob.className = "mobile-stage-summary is-warn";
        mob.textContent = "Stage 2/6 · Mapping Required";
      }
      return;
    }

    const g1State = g1Crit > 0 ? "failed" : g1Warn > 0 ? "warning" : "completed";
    const g2State = g2Crit > 0 ? "failed" : g2Warn > 0 ? "warning" : "completed";
    let pubState = "";
    let currentStage = "publish";

    if (status === "PUBLISHED") {
      pubState = "completed";
    } else if (status === "ROLLED_BACK") {
      pubState = "held";
    } else if (status === "HELD" || run.verdict === "BLOCK") {
      pubState = "held";
      currentStage = g1Crit > 0 ? "gate1" : g2Crit > 0 ? "gate2" : "publish";
    } else if (status === "COMPLETED") {
      pubState = "awaiting_input";
    } else if (status === "FAILED") {
      pubState = "failed";
      currentStage = g1Crit > 0 ? "gate1" : g2Crit > 0 ? "gate2" : "publish";
    } else {
      pubState = "started";
    }

    setStagePillState("intake", "completed", false);
    setStagePillState("map", "completed", false);
    setStagePillState("gate1", g1State, currentStage === "gate1");
    setStagePillState("normalise", status === "FAILED" && g1Crit > 0 ? "" : "completed", false);
    setStagePillState("gate2", status === "FAILED" && g1Crit > 0 ? "" : g2State, currentStage === "gate2");
    setStagePillState("publish", pubState, currentStage === "publish");

    if (mob) {
      if (status === "PUBLISHED") {
        mob.className = "mobile-stage-summary is-ok";
        mob.textContent = "Stage 6/6 · Published Live";
      } else if (status === "ROLLED_BACK") {
        mob.className = "mobile-stage-summary is-warn";
        mob.textContent = "Stage 6/6 · Rolled Back";
      } else if (run.verdict === "BLOCK" || status === "FAILED") {
        mob.className = "mobile-stage-summary is-err";
        const totalCrit = g1Crit + g2Crit;
        if (g1Crit > 0 && g2Crit > 0) {
          mob.textContent = `Gate 1 & 2 Blocked (${totalCrit} critical)`;
        } else if (g1Crit > 0) {
          mob.textContent = `Gate 1 Blocked (${g1Crit} critical)`;
        } else if (g2Crit > 0) {
          mob.textContent = `Gate 2 Blocked (${g2Crit} critical)`;
        } else {
          mob.textContent = "Run Blocked";
        }
      } else if (status === "HELD") {
        mob.className = "mobile-stage-summary is-warn";
        mob.textContent = "Stage 6/6 · On Hold";
      } else if (status === "RUNNING") {
        mob.className = "mobile-stage-summary is-warn";
        mob.textContent = "Pipeline Running...";
      } else if (status === "AWAITING_MAPPING_CONFIRMATION") {
        mob.className = "mobile-stage-summary is-warn";
        mob.textContent = "Stage 2/6 · Mapping Required";
      } else if (run.verdict === "WARN" || run.verdict === "WARN_APPROVED") {
        mob.className = "mobile-stage-summary is-warn";
        mob.textContent = "Stage 6/6 · Review Warnings";
      } else {
        mob.className = "mobile-stage-summary is-ok";
        mob.textContent = "Stage 6/6 · Ready to Publish";
      }
    }
  }

  async function extractUnseenHeadersFromSSE(runId) {
    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(runId)}/events`);
      if (!res.ok) return [];
      const text = await res.text();
      let found = [];
      text.split(/\r?\n/).forEach((line) => {
        if (!line.startsWith("data:")) return;
        try {
          const ev = JSON.parse(line.slice(5).trim());
          const headers = ev?.payload?.unseen_headers;
          if (Array.isArray(headers) && headers.length > 0) found = headers;
        } catch (_) {}
      });
      return found;
    } catch (_) {
      return [];
    }
  }

  async function refreshRun(runId, { expectedSeq = null } = {}) {
    const encId = encodeURIComponent(runId);
    const [run, f, mail, receipt] = await Promise.all([
      api(`/api/runs/${encId}`),
      api(`/api/runs/${encId}/findings`),
      api(`/api/runs/${encId}/one-email`).catch(() => null),
      api(`/api/runs/${encId}/receipt`).catch(() => null),
    ]);
    if (expectedSeq !== null && expectedSeq !== st.selectSeq) return false;
    if (st.sseAlertActive) clearGlobalAlert();

    const runStatus = String(run.status || "").toUpperCase();
    let unseenHeaders = [];
    if (runStatus === "AWAITING_MAPPING_CONFIRMATION") {
      unseenHeaders =
        Array.isArray(run.unseen_headers) && run.unseen_headers.length > 0
          ? run.unseen_headers
          : st.unseen.length > 0
          ? st.unseen
          : await extractUnseenHeadersFromSSE(run.run_id);
      if (expectedSeq !== null && expectedSeq !== st.selectSeq) return false;
    }

    st.runId = run.run_id;
    st.runData = run;
    st.findingsData = f;
    st.receiptData = receipt;
    st.snapshotId = receipt?.snapshot_id || null;
    st.allFindings = [...(f.gate1_findings || []), ...(f.gate2_findings || [])];

    if (runStatus === "AWAITING_MAPPING_CONFIRMATION") {
      st.unseen = unseenHeaders;
      renderMappingPanel(st.unseen, true);
    } else {
      st.unseen = [];
      renderMappingPanel([], false);
    }

    if (run.supplier_id && $("#explain-supplier") && document.activeElement !== $("#explain-supplier")) {
      $("#explain-supplier").value = run.supplier_id;
      updateExplainSupplierHint();
    }

    persistRunId(run.run_id);
    syncStepperFromRun(run);
    $("#run-summary").textContent = `${humanStatus(run.status)} · ${humanVerdict(run.verdict)}`;

    const cov = f.aces_pies_coverage || {};
    const g2 = cov.gate2_only_findings || [];
    setProgressMeter("#aces-meter", "#aces-pct", cov.aces_fitment_coverage_pct ?? 0, true);
    setProgressMeter("#pies-meter", "#pies-pct", cov.pies_completeness_pct ?? 0, true);

    const g2Callout = $("#gate2-callout");
    if (g2Callout) {
      g2Callout.className = g2.length ? "callout is-block" : "callout is-ok";
      if (g2.length) {
        g2Callout.innerHTML =
          `<strong>Gate 2 Fitment &amp; Spec Alerts (${g2.length})</strong>` +
          `<ul class="callout-list">${g2
            .map((x) => `<li><code>${esc(x.check_id)}</code>: ${esc(x.message)}</li>`)
            .join("")}</ul>`;
      } else {
        g2Callout.textContent = "No Gate-2-only fitment blocks.";
      }
    }

    $("#spc-badges").innerHTML = (f.spc_anomaly_badges || []).length
      ? f.spc_anomaly_badges
          .map((b) => {
            const skuWord = Number(b.affected_skus) === 1 ? "SKU" : "SKUs";
            return `<span class="badge-spc">${esc(b.label)} (${esc(formatSpcNumber(b.metric_value))} vs ${esc(
              formatSpcNumber(b.threshold)
            )} · ${esc(b.affected_skus)} ${skuWord})</span>`;
          })
          .join("")
      : `<span class="muted">No statistical anomalies detected for this run.</span>`;

    renderFindingsTable();
    renderVerdictHeroAndPublishSummary(run, f);

    if (mail) {
      st.oneEmailLoaded = true;
      st.oneEmailRaw = mail;
      renderOneEmailBox();
    } else {
      st.oneEmailLoaded = false;
      st.oneEmailRaw = null;
      st.oneEmailCopyText = "";
      $("#one-email-slug-bar")?.classList.add("hidden");
      $("#one-email-header")?.classList.add("hidden");
      if ($("#one-email-subject")) $("#one-email-subject").textContent = "";
      $("#one-email-box").textContent = "One-Email diagnostic is not yet available for this run.";
    }
    clearCopyStatus();

    if (receipt) {
      $("#receipt-empty-note")?.classList.add("hidden");
      renderReceiptSummary(receipt);
      $("#receipt-box").textContent = JSON.stringify(receipt, null, 2);
    } else {
      $("#receipt-summary")?.classList.add("hidden");
      $("#receipt-empty-note")?.classList.remove("hidden");
      $("#receipt-box").textContent = "No receipt recorded yet for this run.";
    }

    const autoMappedCount = Array.isArray(run.auto_mapped_fields)
      ? run.auto_mapped_fields.length
      : Number(run.auto_mapped_count || 0);
    const remLog = Array.isArray(run.remediation_log) ? run.remediation_log : [];
    const normFixCount = remLog.filter((item) => String(item.rule_id || "").startsWith("norm.")).length;
    const quarantinedCount = Number(run.quarantined_count || 0);
    const summaryEl = document.getElementById("m7-remediation-summary");
    const badgesEl = document.getElementById("m7-remediation-badges");
    const dlBtn = document.getElementById("btn-download-quarantine");
    const diffDetails = document.getElementById("remediation-diff-details");
    const diffSummary = document.getElementById("remediation-diff-summary");
    const diffTbody = document.getElementById("remediation-diff-tbody");
    if (badgesEl) {
      const qHtml =
        quarantinedCount > 0
          ? `<span class="m7-badge-warn">Quarantined Rows: ${quarantinedCount}</span>`
          : `Quarantined Rows: ${quarantinedCount}`;
      badgesEl.innerHTML =
        `Auto-Mapped &ge;90%: ${autoMappedCount} &middot; Normalised Auto-Fixes: ${normFixCount} &middot; ${qHtml}`;
    }
    if (summaryEl) {
      const showSummary = autoMappedCount > 0 || normFixCount > 0 || quarantinedCount > 0 || remLog.length > 0;
      summaryEl.classList.toggle("hidden", !showSummary);
    }
    if (diffDetails && diffSummary && diffTbody) {
      if (remLog.length > 0) {
        const changeWord = remLog.length === 1 ? "change" : "changes";
        diffSummary.textContent = `Inspect Auto-Remediation Diffs (${remLog.length} ${changeWord})`;
        diffTbody.innerHTML = remLog
          .map((item) => {
            const lineLabel = item.line_number != null ? `L${item.line_number}` : "—";
            return (
              `<tr>` +
              `<td data-label="Line" class="num-cell">${esc(lineLabel)}</td>` +
              `<td data-label="Field"><code>${esc(item.field || "—")}</code></td>` +
              `<td data-label="Rule"><code>${esc(item.rule_id || "—")}</code></td>` +
              `<td data-label="Before"><del class="diff-before">${esc(item.before_sample ?? "—")}</del></td>` +
              `<td data-label="After"><ins class="diff-after">${esc(item.after_sample ?? "—")}</ins></td>` +
              `</tr>`
            );
          })
          .join("");
        diffDetails.classList.remove("hidden");
      } else {
        diffDetails.open = false;
        diffDetails.classList.add("hidden");
        diffTbody.innerHTML = "";
      }
    }
    if (dlBtn) {
      if (quarantinedCount > 0) {
        dlBtn.href = `/api/runs/${encodeURIComponent(runId)}/quarantine.csv`;
        dlBtn.setAttribute("download", `${runId}_rejected_rows.csv`);
        dlBtn.classList.remove("hidden");
      } else {
        dlBtn.href = "#";
        dlBtn.classList.add("hidden");
      }
    }

    populateRunSwitcher();
    syncRunActionStates();
    return true;
  }

  async function selectRun(runId, { navigateTo = null } = {}) {
    if (!runId) {
      resetActiveRunContext();
      return;
    }
    const reqSeq = ++st.selectSeq;
    clearGlobalAlert();
    clearCopyStatus();
    if (st.sse) {
      st.sse.close();
      st.sse = null;
    }
    st.unseen = [];
    st.snapshotId = null;
    st.lastSeq = 0;
    $("#mapping-panel")?.classList.add("hidden");
    setStatus("#publish-status", "");
    setFieldError("#pub-approved-by", "#pub-operator-err", "");
    setFieldError("#pub-reason", "#pub-reason-err", "");
    if (navigateTo) setTab(navigateTo, { moveFocus: true });
    setRunLoadingState(true, runId);
    $("#inspector-content-wrap")?.setAttribute("aria-busy", "true");
    $("#publish-content-wrap")?.setAttribute("aria-busy", "true");
    const switcher = $("#run-switcher");
    if (switcher) switcher.disabled = true;
    try {
      const applied = await refreshRun(runId, { expectedSeq: reqSeq });
      if (!applied || reqSeq !== st.selectSeq) return;
      if (String(st.runData?.status || "").toUpperCase() === "RUNNING") {
        connectSSE(runId);
      }
    } catch (e) {
      if (reqSeq !== st.selectSeq) return;
      showGlobalAlert(`Could not load run ${runId}: ${e.message}`);
      resetActiveRunContext();
    } finally {
      if (reqSeq === st.selectSeq) {
        setRunLoadingState(false);
        $("#inspector-content-wrap")?.removeAttribute("aria-busy");
        $("#publish-content-wrap")?.removeAttribute("aria-busy");
        if (switcher) switcher.disabled = false;
      }
    }
  }

  function renderOneEmailBox() {
    const mail = st.oneEmailRaw;
    if (!mail) return;
    let subjectText = String(mail.subject || "");
    let bodyText = String(mail.body_text || "");
    const supId = st.runData?.supplier_id || "";
    const friendly = supId ? friendlySupplier(supId) : "";
    const combinedRaw = `${subjectText}\n${bodyText}`;
    const hasSlug = Boolean(
      (supId && friendly && friendly !== supId && combinedRaw.includes(supId)) ||
        /\b(?:gate1|gate2)\.[a-z0-9_]+\b/i.test(bodyText)
    );
    $("#one-email-slug-bar")?.classList.toggle("hidden", !hasSlug);
    const useFriendly = hasSlug && Boolean($("#chk-friendly-email")?.checked);
    if (useFriendly) {
      if (supId && friendly) {
        subjectText = subjectText.split(supId).join(friendly);
        bodyText = bodyText.split(supId).join(friendly);
      }
      bodyText = bodyText.replace(/\b(gate1|gate2)\.([a-z0-9_]+)\b/gi, (_, g, rule) => {
        const prettyRule = rule.replace(/_/g, " ").replace(/\b\w/g, (ch) => ch.toUpperCase());
        return `${humanGate(g)} — ${prettyRule}`;
      });
    }
    st.oneEmailCopyText = `Subject: ${subjectText}\n\n${bodyText}`;
    if ($("#one-email-subject")) $("#one-email-subject").textContent = subjectText;
    $("#one-email-header")?.classList.toggle("hidden", !subjectText);
    $("#one-email-box").textContent = bodyText;
  }

  async function downloadOneEmail() {
    if (!st.runId) return;
    if (!st.oneEmailLoaded) {
      try {
        const mail = await api(`/api/runs/${encodeURIComponent(st.runId)}/one-email`);
        st.oneEmailLoaded = true;
        st.oneEmailRaw = mail;
        renderOneEmailBox();
      } catch (e) {
        $("#copy-status").textContent = `Diagnostic unavailable: ${e.message}`;
        return;
      }
    }
    const text = st.oneEmailCopyText || $("#one-email-box").textContent;
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${st.runId}_supplier_diagnostic.txt`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  async function copyOneEmail() {
    if (!st.runId) {
      $("#copy-status").textContent = "No active run.";
      return;
    }
    if (!st.oneEmailLoaded) {
      try {
        const mail = await api(`/api/runs/${encodeURIComponent(st.runId)}/one-email`);
        st.oneEmailLoaded = true;
        st.oneEmailRaw = mail;
        renderOneEmailBox();
      } catch (e) {
        $("#copy-status").textContent = `Diagnostic unavailable: ${e.message}`;
        return;
      }
    }
    const text = st.oneEmailCopyText || $("#one-email-box").textContent;
    let copied = false;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        copied = true;
      } else {
        throw new Error("clipboard unavailable");
      }
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      copied = document.execCommand("copy");
      document.body.removeChild(ta);
    }
    $("#copy-status").textContent = copied ? "Copied!" : "Copy manually from the box below.";
    if (st.copyTimer) clearTimeout(st.copyTimer);
    st.copyTimer = setTimeout(() => {
      st.copyTimer = null;
      if ($("#copy-status")) $("#copy-status").textContent = "";
    }, 3000);
  }

  async function publishOrHold(action) {
    if (!st.runId) {
      setStatus("#publish-status", "No active run selected.", true);
      return;
    }
    const approved_by = validateOperator("#pub-approved-by", "#publish-status", "#pub-operator-err");
    if (!approved_by) return;
    const reason = $("#pub-reason").value.trim();

    if (action === "hold" && !reason) {
      setFieldError("#pub-reason", "#pub-reason-err", "Enter a reason explaining why this run is being placed on hold.");
      $("#pub-reason")?.focus();
      return;
    }
    setFieldError("#pub-reason", "#pub-reason-err", "");

    if (action === "publish") {
      const run = st.runData || {};
      const cov = st.findingsData?.aces_pies_coverage || {};
      const accepted = await openConfirmDialog({
        title: "Confirm Live Catalog Publish",
        badge: run.verdict || "PUBLISH",
        badgeTone: run.verdict === "PASS" ? "is-pass" : "is-warn",
        description:
          "You are about to promote this supplier snapshot into the live AutoParts.com catalog. Review the run summary below before confirming.",
        details: [
          ["Supplier", `${friendlySupplier(run.supplier_id)} (${friendlyConnector(run.connector_id)})`],
          ["Run ID", st.runId],
          ["Gate Verdict", run.verdict || "PENDING"],
          ["Staged / Quarantined SKUs", `${cov.total_skus ?? "—"} staged / ${run.quarantined_count ?? 0} quarantined`],
          ["ACES / PIES Coverage", `ACES ${cov.aces_fitment_coverage_pct ?? 0}% · PIES ${cov.pies_completeness_pct ?? 0}%`],
          ["Approved By", approved_by],
        ],
        confirmLabel: "Confirm & Publish Live",
        confirmClass: "btn-publish",
      });
      if (!accepted) return;
    }

    const btn = action === "publish" ? $("#btn-publish") : $("#btn-hold");
    const busyText = action === "publish" ? "Publishing..." : "Recording Hold...";
    await withBusy(btn, busyText, async () => {
      const body =
        action === "publish"
          ? { idempotency_key: `${st.runId}-${approved_by}`, approved_by }
          : { approved_by, reason };
      const endpoint =
        action === "publish"
          ? `/api/runs/${encodeURIComponent(st.runId)}/publish`
          : `/api/runs/${encodeURIComponent(st.runId)}/hold`;
      try {
        const res = await api(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const receipt = res.receipt || res;
        st.receiptData = receipt;
        st.snapshotId = receipt.snapshot_id || st.snapshotId;
        $("#receipt-empty-note")?.classList.add("hidden");
        renderReceiptSummary(receipt);
        $("#receipt-box").textContent = JSON.stringify(receipt, null, 2);
        setStatus("#publish-status", `${action.toUpperCase()} recorded · snapshot ${receipt.snapshot_id || "none"}`);
        await refreshRun(st.runId).catch(() => {});
        loadOps().catch(() => {});
      } catch (e) {
        setStatus(
          "#publish-status",
          `${action.toUpperCase()} failed: ${e.message}. Inspect Gate 1/2 Findings to resolve blocking defects.`,
          true
        );
      }
    });
  }

  async function downloadReceipt() {
    if (!st.runId) {
      setStatus("#publish-status", "No active run selected.", true);
      return;
    }
    try {
      const r = await api(`/api/runs/${encodeURIComponent(st.runId)}/receipt`);
      st.receiptData = r;
      st.snapshotId = r.snapshot_id;
      $("#receipt-empty-note")?.classList.add("hidden");
      renderReceiptSummary(r);
      $("#receipt-box").textContent = JSON.stringify(r, null, 2);
      syncRunActionStates();
      const url = URL.createObjectURL(new Blob([JSON.stringify(r, null, 2)], { type: "application/json" }));
      const a = Object.assign(document.createElement("a"), {
        href: url,
        download: `receipt-${st.runId}.json`,
      });
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      setStatus("#publish-status", `Receipt error: ${e.message}`, true);
    }
  }

  async function rollbackSnapshot() {
    if (!st.snapshotId) return;
    const approved_by = validateOperator("#pub-approved-by", "#publish-status", "#pub-operator-err");
    if (!approved_by) return;
    const reason = $("#pub-reason").value.trim();
    if (!reason) {
      setFieldError("#pub-reason", "#pub-reason-err", "Enter an incident reason explaining why this snapshot is being rolled back.");
      $("#pub-reason")?.focus();
      return;
    }
    setFieldError("#pub-reason", "#pub-reason-err", "");

    const accepted = await openConfirmDialog({
      title: "Confirm Emergency Snapshot Rollback",
      badge: "DESTRUCTIVE",
      badgeTone: "is-block",
      description:
        "Rolling back immediately restores the previous active supplier snapshot and appends a rollback audit record.",
      details: [
        ["Snapshot Being Reverted", st.snapshotId],
        ["Supplier", friendlySupplier(st.runData?.supplier_id || st.receiptData?.supplier_id)],
        ["Approved By", approved_by],
        ["Incident Reason", reason],
      ],
      confirmLabel: "Confirm Rollback",
      confirmClass: "btn-danger",
    });
    if (!accepted) return;

    await withBusy($("#btn-rollback"), "Rolling Back...", async () => {
      try {
        const res = await api(`/api/snapshots/${encodeURIComponent(st.snapshotId)}/rollback`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ approved_by, reason }),
        });
        setStatus("#publish-status", `Rolled back to ${res.target_snapshot_id} (${res.restored_sku_count} SKUs restored)`);
        await refreshRun(st.runId).catch(() => {});
        loadOps().catch(() => {});
      } catch (e) {
        setStatus("#publish-status", `Rollback failed: ${e.message}`, true);
      }
    });
  }

  async function downloadClassETemplate() {
    try {
      const res = await fetch("/api/templates/class-e");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = Object.assign(document.createElement("a"), {
        href: url,
        download: "autoparts-class-e-template.csv",
      });
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      setStatus("#upload-status", `Template download failed: ${e.message}`, true);
    }
  }

  async function loadOps({ showErrors = false } = {}) {
    const errBanner = $("#ops-error-banner");
    try {
      const [m, q, b, ops] = await Promise.all([
        api("/api/ops/metrics"),
        api("/api/ops/queue"),
        api("/api/ops/bottlenecks"),
        api("/api/ops").catch(() => null),
      ]);
      errBanner?.classList.add("hidden");

      st.memHitRate = m.mapping_memory_hit_rate ?? st.memHitRate;
      st.llmCalls = m.llm_calls_per_onboarding ?? st.llmCalls;
      st.activeBottleneckId = b.active_bottleneck_id ?? st.activeBottleneckId;
      const topBtl = (b.ranked_bottlenecks || []).find((x) => x.bottleneck_id === b.active_bottleneck_id);
      st.activeBottleneckDesc = topBtl?.description || null;
      updateHeaderTelemetry();

      const kv = (el, entries) => {
        if (!el) return;
        el.innerHTML = entries
          .map(([label, val]) => `<div><span>${esc(label)}</span><strong>${esc(val)}</strong></div>`)
          .join("");
      };

      const targets = m.kpi_targets || {};
      const renderKpiRow = (label, displayVal, targetText, ok) => {
        const badge =
          ok === null
            ? ""
            : `<span class="${ok ? "badge-pass" : "badge-warn"}">${ok ? "On Target" : "Below Target"}</span>`;
        const tNote = targetText ? `<span class="kpi-target-note">Target ${esc(targetText)}</span>` : "";
        return `<div><span>${esc(label)}</span><span class="kpi-val-wrap"><strong class="num-cell">${esc(displayVal)}</strong>${tNote}${badge}</span></div>`;
      };
      const metricsBox = $("#ops-metrics-box");
      if (metricsBox) {
        const memRate = Number(m.mapping_memory_hit_rate || 0);
        const llmRate = Number(m.llm_calls_per_onboarding || 0);
        const catchRate = Number(m.first_pass_defect_catch_rate || 0);
        const customRatio = Number(m.custom_code_ratio || 0);
        const acesPct = Number(m.aces_fitment_coverage_pct || 0);
        metricsBox.innerHTML = [
          renderKpiRow("Total Onboarding Runs", m.total_runs ?? 0, "", null),
          renderKpiRow(
            "Mapping Memory Hit Rate",
            `${(memRate * 100).toFixed(1)}%`,
            targets.mapping_memory_hit_rate ? "≥ 90%" : "",
            targets.mapping_memory_hit_rate != null ? memRate >= 0.9 : null
          ),
          renderKpiRow(
            "AI Calls per Onboarding",
            llmRate,
            targets.llm_calls_per_onboarding != null ? `= ${targets.llm_calls_per_onboarding}` : "",
            targets.llm_calls_per_onboarding != null ? llmRate <= Number(targets.llm_calls_per_onboarding) : null
          ),
          renderKpiRow(
            "First-Pass Defect Catch Rate",
            `${(catchRate * 100).toFixed(1)}%`,
            targets.first_pass_defect_catch_rate != null ? "100%" : "",
            targets.first_pass_defect_catch_rate != null ? catchRate >= Number(targets.first_pass_defect_catch_rate) : null
          ),
          renderKpiRow(
            "Custom Code Ratio",
            customRatio,
            targets.custom_code_ratio != null ? `= ${targets.custom_code_ratio}` : "",
            targets.custom_code_ratio != null ? customRatio <= Number(targets.custom_code_ratio) : null
          ),
          renderKpiRow(
            "ACES Fitment Coverage",
            `${acesPct}%`,
            targets.aces_fitment_coverage_pct ? `${targets.aces_fitment_coverage_pct}%` : "",
            targets.aces_fitment_coverage_pct != null ? acesPct >= 95 : null
          ),
          renderKpiRow("Published Snapshots", m.published_snapshots ?? 0, "", null),
        ].join("");
      }

      const gg = m.goodhart_guards || {};
      const ggStatus = gg.overall_status || "ENFORCED";
      const ggBadgeCls = ggStatus === "ENFORCED" ? "badge-pass" : "badge-violation";
      const guardsList = Array.isArray(gg.guards) ? gg.guards : [];
      const ggBox = $("#ops-goodhart-box");
      if (ggBox) {
        ggBox.innerHTML =
          `<div class="goodhart-header"><span>Goodhart Anti-Gaming Guards</span><span class="${ggBadgeCls}">${esc(
            ggStatus
          )}</span></div>` +
          `<div class="goodhart-list">${
            guardsList.length
              ? guardsList
                  .map((g) => {
                    const humanRule =
                      GOODHART_LABELS[g.rule] ||
                      String(g.rule || "")
                        .replace(/_/g, " ")
                        .replace(/\b\w/g, (ch) => ch.toUpperCase());
                    return (
                      `<div class="goodhart-row">` +
                      `<div class="goodhart-copy"><span class="goodhart-rule"><code>${esc(g.id)}</code> · ${esc(
                        humanRule
                      )}</span>${g.details ? `<span class="goodhart-desc">${esc(g.details)}</span>` : ""}</div>` +
                      `<span class="${g.status === "PASS" ? "badge-pass" : "badge-violation"}">${esc(g.status)}</span>` +
                      `</div>`
                    );
                  })
                  .join("")
              : '<span class="muted">No guard telemetry reported.</span>'
          }</div>`;
      }

      const opsQueue = ops?.queue || q || {};
      const activeRuns = opsQueue.active_runs || q.active_runs || [];
      const heldRuns = opsQueue.held_runs || q.held_runs || [];
      const recentRuns = opsQueue.recent_runs || q.recent_runs || [];
      const mergedKnown = [];
      const seenIds = new Set();
      [...activeRuns, ...heldRuns, ...recentRuns].forEach((r) => {
        if (r?.run_id && !seenIds.has(r.run_id)) {
          seenIds.add(r.run_id);
          mergedKnown.push(r);
        }
      });
      st.knownRuns = mergedKnown;
      populateRunSwitcher();
      renderIntakeRecentRuns(heldRuns, activeRuns, recentRuns);
      if (st.upload) updateStagedFileBanner();

      const qBox = $("#ops-queue-box");
      if (qBox) {
        const wipExceeded = Boolean(q.wip_exceeded);
        qBox.innerHTML = [
          ["WIP Limit", q.wip_limit ?? 0, false],
          ["Active Runs", q.active_count ?? activeRuns.length, false],
          ["Held Runs", q.held_count ?? heldRuns.length, false],
          ["WIP Utilization", `${q.wip_utilization_pct ?? 0}%`, false],
          ["WIP Exceeded", wipExceeded ? "Yes" : "No", wipExceeded],
        ]
          .map(
            ([k, v, isErr]) =>
              `<div class="kv-chip${isErr ? " kv-chip-err" : ""}"><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`
          )
          .join("");
      }

      st.opsQueueRuns = sortRunsNewestFirst([...activeRuns, ...heldRuns]);
      renderOpsQueueRuns();

      kv($("#ops-bottlenecks-box"), [
        ["Top Active Bottleneck", topBtl ? `${b.active_bottleneck_id} (${topBtl.clock_owner})` : b.active_bottleneck_id || "None"],
      ]);

      const btlTableEl = $("#ops-bottlenecks-table");
      if (btlTableEl) {
        const ranked = b.ranked_bottlenecks || [];
        btlTableEl.innerHTML = ranked.length
          ? `<table class="data-table mobile-stack-table"><thead><tr><th>ID</th><th>Bottleneck</th><th>Clock</th><th>Vol</th><th>Wait (h)</th><th>Score</th></tr></thead><tbody>${ranked
              .map(
                (r) =>
                  `<tr><td data-label="ID"><code>${esc(r.bottleneck_id)}</code></td><td data-label="Bottleneck">${esc(r.description || "n/a")}</td><td data-label="Clock">${esc(
                    r.clock_owner
                  )}</td><td data-label="Vol" class="num-cell">${esc(r.volume)}</td><td data-label="Wait (h)" class="num-cell">${esc(
                    r.wait_hours
                  )}</td><td data-label="Score" class="num-cell">${esc(r.score)}</td></tr>`
              )
              .join("")}</tbody></table>`
          : '<span class="muted">No cohort bottlenecks ranked.</span>';
      }

      if (ops) {
        const qFiles = Number(ops.quarantine_files_count || 0);
        const qBytes = Number(ops.quarantine_bytes_total || 0);
        const qKb = (qBytes / 1024).toFixed(1);
        const qUsageEl = $("#ops-quarantine-usage");
        if (qUsageEl) {
          qUsageEl.textContent = `${qFiles} ${qFiles === 1 ? "file" : "files"} / ${qKb} KB`;
        }
        const lastGcTs =
          ops.last_gc_sweep_at ||
          (typeof ops.last_gc_sweep === "string" ? ops.last_gc_sweep : ops.last_gc_sweep?.timestamp) ||
          "Never";
        const lastGcEl = $("#ops-last-gc-sweep");
        if (lastGcEl) lastGcEl.textContent = formatShortTime(lastGcTs);

        const watchProcEl = $("#ops-watch-processed");
        if (watchProcEl) watchProcEl.textContent = String(Number(ops.watch_processed_total || 0));

        const escCount = Number(ops.watch_escalations_total || 0);
        const watchEscEl = $("#ops-watch-escalations");
        if (watchEscEl) {
          watchEscEl.textContent = String(escCount);
          watchEscEl.classList.toggle("m8-stat-alert", escCount > 0);
        }

        const lastWatchEl = $("#ops-watch-last-sweep");
        if (lastWatchEl) {
          lastWatchEl.textContent = `Last Watch Sweep: ${formatShortTime(ops.last_watch_sweep_at || "Never")}`;
        }

        const recentEl = $("#ops-watch-recent");
        if (recentEl) {
          const evs = Array.isArray(ops.recent_watch_events) ? ops.recent_watch_events.slice(0, 5) : [];
          const hasSweep = Boolean(ops.last_watch_sweep_at && ops.last_watch_sweep_at !== "Never");
          recentEl.innerHTML = evs.length
            ? `<table class="data-table"><thead><tr><th>Connector</th><th>File</th><th>Case</th><th>Status</th><th>Verdict</th></tr></thead><tbody>${evs
                .map(
                  (ev) =>
                    `<tr><td title="${esc(ev.connector_id)}">${esc(friendlyConnector(ev.connector_id))}</td><td>${esc(ev.filename)}</td><td>${esc(
                      ev.triage_case || "—"
                    )}</td><td>${esc(humanStatus(ev.status))}</td><td>${esc(humanVerdict(ev.verdict))}</td></tr>`
                )
                .join("")}</tbody></table>`
            : hasSweep
            ? `<span class="m8-muted">Last sweep (${esc(formatShortTime(ops.last_watch_sweep_at))}) completed with 0 new files.</span>`
            : '<span class="m8-muted">No autonomous inbox sweeps recorded yet.</span>';
        }
      }
    } catch (e) {
      if (showErrors && errBanner) {
        errBanner.textContent = `Could not refresh operations telemetry: ${e.message}`;
        errBanner.classList.remove("hidden");
      }
      throw e;
    }
  }

  function renderOpsQueueRuns() {
    const queueRunsEl = $("#ops-queue-runs");
    const queueCountEl = $("#ops-queue-count");
    if (!queueRunsEl) return;
    const all = st.opsQueueRuns || [];
    const verdictFilter = ($("#ops-queue-verdict")?.value || "ALL").toUpperCase();
    const query = ($("#ops-queue-search")?.value || "").trim().toLowerCase();
    const filtered = all.filter((r) => {
      if (verdictFilter !== "ALL" && String(r.verdict || "").toUpperCase() !== verdictFilter) return false;
      if (query) {
        const hay = `${r.run_id || ""} ${r.supplier_id || ""} ${friendlySupplier(r.supplier_id)} ${r.input_filename || ""}`.toLowerCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });
    if (queueCountEl) {
      queueCountEl.textContent =
        filtered.length === all.length
          ? `${all.length} ${all.length === 1 ? "run" : "runs"}`
          : `${filtered.length} of ${all.length} runs`;
    }
    queueRunsEl.innerHTML = filtered.length
      ? `<table class="data-table mobile-stack-table"><thead><tr><th>Supplier</th><th>Input File</th><th>Started</th><th>Status</th><th>Verdict</th><th>Action</th></tr></thead><tbody>${filtered
          .map((r) => {
            const vCls = r.verdict === "PASS" ? "badge-pass" : r.verdict === "BLOCK" ? "badge-err" : "badge-warn";
            const suffix = shortRunSuffix(r.run_id);
            const suffixHtml = suffix ? `<span class="run-suffix-tag" title="${esc(r.run_id)}">${esc(suffix)}</span>` : "";
            return (
              `<tr><td data-label="Supplier"><strong>${esc(friendlySupplier(r.supplier_id))}</strong></td>` +
              `<td data-label="Input File" title="${esc(r.run_id)}"><span class="file-cell-val"><code>${esc(r.input_filename || r.run_id)}</code>${suffixHtml}</span></td>` +
              `<td data-label="Started" class="num-cell">${esc(formatShortTime(r.started_at))}</td>` +
              `<td data-label="Status">${esc(humanStatus(r.status))}</td>` +
              `<td data-label="Verdict"><span class="${vCls}">${esc(humanVerdict(r.verdict))}</span></td>` +
              `<td data-label="Action"><button type="button" class="btn-ghost-sm" data-open-run="${esc(r.run_id)}">Inspect</button></td></tr>`
            );
          })
          .join("")}</tbody></table>`
      : `<span class="muted">${all.length ? "No runs match the current queue filters." : "No active or held runs in queue."}</span>`;
  }

  function renderIntakeRecentRuns(heldRuns, activeRuns, recentRuns) {
    const card = $("#intake-recent-runs-card");
    const listEl = $("#intake-recent-runs-list");
    const badgeEl = $("#intake-held-count");
    if (!card || !listEl) return;

    const heldList = Array.isArray(heldRuns) ? heldRuns : [];
    const activeList = Array.isArray(activeRuns) ? activeRuns : [];
    const recentList = Array.isArray(recentRuns) ? recentRuns : [];
    const ordered = [];
    const seen = new Set();
    [...heldList, ...activeList, ...recentList].forEach((r) => {
      if (r?.run_id && !seen.has(r.run_id)) {
        seen.add(r.run_id);
        ordered.push(r);
      }
    });
    if (!ordered.length) {
      card.classList.add("hidden");
      listEl.innerHTML = "";
      return;
    }
    ordered.sort((a, b) => {
      const ta = Date.parse(a?.started_at || "") || 0;
      const tb = Date.parse(b?.started_at || "") || 0;
      if (tb !== ta) return tb - ta;
      return String(b?.run_id || "").localeCompare(String(a?.run_id || ""));
    });
    const topRows = ordered.slice(0, 6);
    if (badgeEl) {
      badgeEl.textContent = heldList.length
        ? `${heldList.length} held (${topRows.length} newest shown)`
        : `${topRows.length} recent`;
    }
    listEl.innerHTML =
      `<table class="data-table mobile-stack-table"><thead><tr><th>Supplier</th><th>Input File</th><th>Started</th><th>Status</th><th>Verdict</th><th>Action</th></tr></thead><tbody>` +
      topRows
        .map((r) => {
          const vCls = r.verdict === "PASS" ? "badge-pass" : r.verdict === "BLOCK" ? "badge-err" : "badge-warn";
          const suffix = shortRunSuffix(r.run_id);
          const suffixHtml = suffix ? `<span class="run-suffix-tag" title="${esc(r.run_id)}">${esc(suffix)}</span>` : "";
          const actionLabel = TERMINAL_NO_PUBLISH.has(String(r.status || "").toUpperCase()) ? "Inspect" : "Resume";
          return (
            `<tr><td data-label="Supplier"><strong>${esc(friendlySupplier(r.supplier_id))}</strong></td>` +
            `<td data-label="Input File" title="${esc(r.run_id)}"><span class="file-cell-val"><code>${esc(r.input_filename || r.run_id)}</code>${suffixHtml}</span></td>` +
            `<td data-label="Started" class="num-cell">${esc(formatShortTime(r.started_at))}</td>` +
            `<td data-label="Status">${esc(humanStatus(r.status || "—"))}</td>` +
            `<td data-label="Verdict"><span class="${vCls}">${esc(humanVerdict(r.verdict))}</span></td>` +
            `<td data-label="Action"><button type="button" class="btn-ghost-sm" data-open-run="${esc(r.run_id)}">${actionLabel}</button></td></tr>`
          );
        })
        .join("") +
      `</tbody></table>`;
    card.classList.remove("hidden");
  }

  async function runStagingGc() {
    const raw = $("#gc-keep-last")?.value ?? "5";
    const keepLast = Number.parseInt(raw, 10);
    if (!Number.isInteger(keepLast) || keepLast < 0) {
      setStatus("#ops-gc-status", "Error: Keep Last Runs must be a non-negative integer.", true);
      return;
    }

    const accepted = await openConfirmDialog({
      title: "Confirm Staging Cleanup",
      badge: keepLast === 0 ? "PRUNE ALL" : `KEEP ${keepLast}`,
      badgeTone: keepLast === 0 ? "is-block" : "is-warn",
      description:
        keepLast === 0
          ? "Keeping 0 runs will delete every staging artifact currently on disk and checkpoint database storage."
          : `Staging artifacts older than the ${keepLast} most recent runs will be pruned and database storage will be checkpointed.`,
      details: [
        ["Keep Last Runs", String(keepLast)],
        ["Action", "Prune staging folders & checkpoint database"],
      ],
      confirmLabel: "Run Staging Cleanup",
      confirmClass: keepLast === 0 ? "btn-danger" : "btn-primary",
    });
    if (!accepted) return;

    await withBusy($("#btn-run-gc"), "Running Cleanup...", async () => {
      setStatus("#ops-gc-status", `Running staging cleanup (keeping last ${keepLast})...`);
      try {
        const res = await api("/api/ops/gc", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ keep_last: keepLast }),
        });
        const walOk = res.wal_checkpoint && res.wal_checkpoint.busy === 0 ? "OK" : "Completed";
        setStatus(
          "#ops-gc-status",
          `Cleanup complete · staging kept: ${res.kept ?? 0}, removed: ${res.removed ?? 0} · ` +
            `quarantine kept: ${res.quarantine_kept_count ?? 0}, deleted: ${res.quarantine_deleted_count ?? 0} · ` +
            `Storage checkpoint: ${walOk}`
        );
        loadOps().catch(() => {});
      } catch (e) {
        setStatus("#ops-gc-status", `Cleanup failed: ${e.message}`, true);
      }
    });
  }

  function renderLineageMarkup(data) {
    const intake = data.intake || {};
    const mapping = data.mapping || {};
    const g1 = data.gate1 || {};
    const norm = data.normalise || {};
    const g2 = data.gate2 || {};
    const pub = data.publish || {};
    const snap = pub.latest_snapshot || pub.active_supplier_snapshot;
    return `<div class="lineage-grid">
      <div class="lineage-stage">
        <h3>1. Intake Blob</h3>
        <div>File: <strong>${esc(intake.input_filename || "—")}</strong></div>
        <div>SHA-256: <code>${esc((intake.input_sha256 || "—").slice(0, 16))}...</code></div>
        <div>Line: <strong>${esc(intake.source_line_number ?? "—")}</strong> (sheet: ${esc(
          intake.selected_sheet || "—"
        )})</div>
        <pre class="code-box">${esc(intake.raw_line_excerpt || "(no excerpt)")}</pre>
      </div>
      <div class="lineage-stage">
        <h3>2. Mapping</h3>
        <div>Memory hits: <strong>${esc(mapping.mapping_memory_hits ?? 0)} / ${esc(
          mapping.mapping_total_headers ?? 0
        )}</strong></div>
        <div>AI calls: <strong>${esc(mapping.llm_calls ?? 0)}</strong></div>
        <pre class="code-box">${esc(JSON.stringify(mapping.field_map || {}, null, 2))}</pre>
      </div>
      <div class="lineage-stage">
        <h3>3. Gate 1</h3>
        <div>Verdict: <strong>${esc(g1.verdict || "—")}</strong></div>
        <div>Critical: ${esc(g1.critical_count ?? 0)} · Warn: ${esc(g1.warning_count ?? 0)} · SPC: ${esc(
          g1.spc_anomaly_count ?? 0
        )}</div>
        <div>Findings: <strong>${esc((g1.findings || []).length)}</strong></div>
      </div>
      <div class="lineage-stage">
        <h3>4. Normalise</h3>
        <div>SKU: <code>${esc(norm.sku || data.query_sku)}</code></div>
        <div>Brand: ${esc(norm.brand_raw || "—")} &rarr; <strong>${esc(norm.brand_norm || "—")}</strong></div>
        <div>QOH / ATP: <strong>${esc(norm.qoh ?? "—")} / ${esc(norm.atp ?? "—")}</strong></div>
        <div>Price / Core: <strong>$${esc(norm.unit_price ?? "—")} / $${esc(norm.core_charge ?? "0")}</strong></div>
      </div>
      <div class="lineage-stage">
        <h3>5. Gate 2 (ACES/PIES)</h3>
        <div>Verdict: <strong>${esc(humanVerdict(g2.verdict))}</strong></div>
        <div>Has Fitment: <strong>${g2.has_fitment ? "Yes" : "No"}</strong> (Run ACES: ${esc(
          g2.run_aces_fitment_coverage_pct ?? 0
        )}%)</div>
        <div>ACES Fitment: ${formatAcesFitmentSummary(g2.aces_fitment)}</div>
      </div>
      <div class="lineage-stage">
        <h3>6. Publish Snapshot</h3>
        <div>Run Status: <strong>${esc(pub.run_status || "—")}</strong> (${esc(pub.run_verdict || "—")})</div>
        <div>Snapshot: <code>${esc(snap?.snapshot_id || "none")}</code></div>
        <div>Receipt SHA-256: <code>${esc((pub.receipt_sha256 || "—").slice(0, 16))}...</code></div>
      </div>
    </div>`;
  }

  async function openLineageDrawer(supplier, sku, runId) {
    const dlg = $("#lineage-dialog");
    if (!dlg || typeof dlg.showModal !== "function") {
      if ($("#explain-supplier")) $("#explain-supplier").value = supplier;
      if ($("#explain-sku")) $("#explain-sku").value = sku;
      if ($("#explain-run-id")) $("#explain-run-id").value = runId || "";
      setTab("ops");
      await explainSkuLineage();
      return;
    }
    const opener = document.activeElement;
    st.lineageContext = { supplier, sku, runId, opener };
    $("#lineage-dialog-title").textContent = `SKU Lineage · ${sku}`;
    $("#lineage-dialog-subtitle").textContent = `${friendlySupplier(supplier)} · Run ${runId || "latest"}`;
    setStatus("#lineage-dialog-status", `Tracing lineage for ${sku}...`);
    $("#lineage-dialog-body").innerHTML = "";
    dlg.showModal();
    $("#btn-lineage-close")?.focus();

    const qs = runId ? `?run_id=${encodeURIComponent(runId)}` : "";
    const url = `/api/explain/${encodeURIComponent(supplier)}/${encodeURIComponent(sku)}${qs}`;
    try {
      const data = await api(url);
      setStatus("#lineage-dialog-status", `Lineage loaded · Run ${data.run_id} · Config ${data.config_version || "—"}`);
      $("#lineage-dialog-body").innerHTML = renderLineageMarkup(data);
    } catch (e) {
      setStatus("#lineage-dialog-status", `Lineage lookup failed: ${e.message}`, true);
      $("#lineage-dialog-body").innerHTML = `<span class="muted">No lineage found for ${esc(supplier)} / ${esc(sku)}.</span>`;
    }
  }

  function closeLineageDrawer({ restoreFocus = true } = {}) {
    const dlg = $("#lineage-dialog");
    if (dlg?.open) dlg.close();
    if (restoreFocus && st.lineageContext?.opener && typeof st.lineageContext.opener.focus === "function") {
      st.lineageContext.opener.focus();
    }
  }

  function formatAcesFitmentSummary(aces) {
    if (!aces) return '<span class="muted">None — missing vehicle fitment</span>';
    if (Array.isArray(aces)) {
      if (!aces.length) return '<span class="muted">None — missing vehicle fitment</span>';
      return aces
        .slice(0, 3)
        .map((a) => esc([a.year || a.aces_year, a.make || a.aces_make, a.model || a.aces_model, a.engine || a.aces_engine].filter(Boolean).join(" ") || JSON.stringify(a)))
        .join("; ");
    }
    if (typeof aces === "object") {
      const parts = [
        aces.year || aces.aces_year,
        aces.make || aces.aces_make,
        aces.model || aces.aces_model,
        aces.submodel || aces.aces_submodel,
        aces.engine || aces.aces_engine,
      ].filter(Boolean);
      return parts.length ? `<strong>${esc(parts.join(" "))}</strong>` : '<span class="muted">None — missing vehicle fitment</span>';
    }
    return `<strong>${esc(String(aces))}</strong>`;
  }

  function resolveSupplierInput(raw) {
    const clean = String(raw || "").trim();
    if (!clean) return "";
    if (SUPPLIER_NAMES[clean]) return clean;
    const match = Object.entries(SUPPLIER_NAMES).find(([, label]) => label.toLowerCase() === clean.toLowerCase());
    return match ? match[0] : clean;
  }

  function updateExplainSupplierHint() {
    const hint = $("#explain-supplier-hint");
    if (!hint) return;
    const resolved = resolveSupplierInput($("#explain-supplier")?.value || "");
    hint.textContent = resolved ? friendlySupplier(resolved) : "Select or enter a supplier";
  }

  async function explainSkuLineage() {
    const supplier = resolveSupplierInput($("#explain-supplier")?.value || "");
    const sku = ($("#explain-sku")?.value || "").trim();
    const runId = ($("#explain-run-id")?.value || "").trim();
    if (!supplier || !sku) {
      setStatus("#explain-status", "Error: Both Supplier ID and SKU are required.", true);
      return;
    }
    const qs = runId ? `?run_id=${encodeURIComponent(runId)}` : "";
    const url = `/api/explain/${encodeURIComponent(supplier)}/${encodeURIComponent(sku)}${qs}`;
    await withBusy($("#btn-explain-sku"), "Tracing...", async () => {
      setStatus("#explain-status", `Tracing lineage for ${supplier} / ${sku}...`);
      try {
        const data = await api(url);
        setStatus("#explain-status", `Lineage loaded · Run ${data.run_id} · Config ${data.config_version || "—"}`);
        $("#explain-result").innerHTML = renderLineageMarkup(data);
      } catch (e) {
        setStatus("#explain-status", `Lineage lookup failed: ${e.message}`, true);
        $("#explain-result").innerHTML = `<span class="muted">No lineage found for ${esc(supplier)} / ${esc(sku)}.</span>`;
      }
    });
  }

  // Hash navigation (do not clobber unrecognized test hashes)
  window.addEventListener("hashchange", () => {
    const h = window.location.hash.slice(1);
    if (VALID_TABS.includes(h)) setTab(h, { updateHash: false });
  });

  // WAI-ARIA tab clicks + arrow key navigation
  const tabButtons = Array.from(document.querySelectorAll(".tab-btn"));
  tabButtons.forEach((b, idx) => {
    b.addEventListener("click", () => setTab(b.dataset.tab));
    b.addEventListener("keydown", (e) => {
      let targetIdx = null;
      if (e.key === "ArrowRight") targetIdx = (idx + 1) % tabButtons.length;
      else if (e.key === "ArrowLeft") targetIdx = (idx - 1 + tabButtons.length) % tabButtons.length;
      else if (e.key === "Home") targetIdx = 0;
      else if (e.key === "End") targetIdx = tabButtons.length - 1;
      if (targetIdx !== null) {
        e.preventDefault();
        tabButtons[targetIdx].focus();
        setTab(tabButtons[targetIdx].dataset.tab);
      }
    });
  });

  // Accessible <label id="dropzone"> drag/drop (click/keyboard handled natively by <input id="file-input">)
  const dropzone = $("#dropzone");
  if (dropzone) {
    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("drag");
    });
    dropzone.addEventListener("dragleave", () => dropzone.classList.remove("drag"));
    dropzone.addEventListener("drop", (e) => {
      e.preventDefault();
      dropzone.classList.remove("drag");
      handleUpload(e.dataTransfer.files[0]);
    });
  }

  $("#btn-dismiss-alert")?.addEventListener("click", clearGlobalAlert);
  $("#btn-retry-alert")?.addEventListener("click", async () => {
    const rid = st.sseRetryRunId || st.runId;
    if (!rid) {
      clearGlobalAlert();
      return;
    }
    await withBusy($("#btn-retry-alert"), "Retrying...", async () => {
      try {
        await refreshRun(rid);
        clearGlobalAlert();
      } catch (_) {
        showGlobalAlert("Retry failed — server still unreachable. Try again shortly.", { retryRunId: rid });
      }
    });
  });
  $("#header-telemetry")?.addEventListener("click", () => {
    setOpsSubtab("queue");
    setTab("ops", { moveFocus: true });
    setTimeout(() => {
      $("#ops-bottlenecks-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 100);
  });

  $("#btn-clear-upload")?.addEventListener("click", clearStagedUpload);
  $("#btn-resume-duplicate")?.addEventListener("click", () => {
    if (st.duplicateRunMatch?.run_id) {
      selectRun(st.duplicateRunMatch.run_id, { navigateTo: "inspector" });
    }
  });
  $("#btn-preflight-stage")?.addEventListener("click", () => {
    if (st.preflightFile) handleUpload(st.preflightFile);
  });
  $("#run-switcher")?.addEventListener("change", (e) => {
    const rid = e.target.value;
    if (rid) selectRun(rid, { navigateTo: "inspector" });
    else resetActiveRunContext();
  });

  function checkOperatorInline(inputSel, errSel, rawVal) {
    const v = String(rawVal || "").trim();
    if (v && RESERVED_ACTORS.has(v.toLowerCase())) {
      setFieldError(inputSel, errSel, 'Reserved name — enter your own name (e.g. jane.doe).');
      return false;
    }
    setFieldError(inputSel, errSel, "");
    return isValidOperator(v);
  }

  $("#intake-operator-name")?.addEventListener("input", (e) => {
    const v = e.target.value.trim();
    if (checkOperatorInline("#intake-operator-name", "#intake-operator-err", v)) {
      rememberOperator(v, "#intake-operator-name");
    } else {
      updateStartRunHint();
    }
  });
  $("#map-approved-by")?.addEventListener("input", (e) => {
    const v = e.target.value.trim();
    if (checkOperatorInline("#map-approved-by", "#map-operator-err", v)) {
      rememberOperator(v, "#map-approved-by");
    } else {
      syncRunActionStates();
    }
  });
  $("#pub-approved-by")?.addEventListener("input", (e) => {
    const v = e.target.value.trim();
    if (checkOperatorInline("#pub-approved-by", "#pub-operator-err", v)) {
      rememberOperator(v, "#pub-approved-by");
    } else {
      syncRunActionStates();
    }
  });
  $("#pub-reason")?.addEventListener("input", () => setFieldError("#pub-reason", "#pub-reason-err", ""));
  $("#chk-friendly-email")?.addEventListener("change", renderOneEmailBox);
  $("#chk-quarantine-rows")?.addEventListener("change", () => {
    st.quarantineManualOverride = true;
  });

  $("#preset-select").addEventListener("change", handlePresetChange);
  $("#file-input").addEventListener("change", (e) => handleUpload(e.target.files[0]));
  $("#preflight-input").addEventListener("change", (e) => runClientPreflight(e.target.files[0]));
  $("#btn-start-run").addEventListener("click", startRun);
  $("#btn-download-template")?.addEventListener("click", downloadClassETemplate);
  $("#btn-confirm-maps").addEventListener("click", confirmMappings);
  $("#btn-copy-email").addEventListener("click", copyOneEmail);
  $("#btn-download-email")?.addEventListener("click", downloadOneEmail);
  $("#btn-publish").addEventListener("click", () => publishOrHold("publish"));
  $("#btn-hold").addEventListener("click", () => publishOrHold("hold"));
  $("#btn-download-receipt").addEventListener("click", downloadReceipt);
  $("#btn-rollback").addEventListener("click", rollbackSnapshot);
  $("#btn-refresh-ops").addEventListener("click", () =>
    withBusy($("#btn-refresh-ops"), "Refreshing...", () => loadOps({ showErrors: true }).catch(() => {}))
  );
  $("#btn-run-gc")?.addEventListener("click", runStagingGc);
  $("#btn-explain-sku")?.addEventListener("click", explainSkuLineage);
  $("#explain-sku")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") explainSkuLineage();
  });

  // Lineage drawer actions
  $("#btn-lineage-close")?.addEventListener("click", () => closeLineageDrawer({ restoreFocus: true }));
  $("#lineage-dialog")?.addEventListener("cancel", (e) => {
    e.preventDefault();
    closeLineageDrawer({ restoreFocus: true });
  });
  $("#btn-lineage-open-ops")?.addEventListener("click", () => {
    const ctx = st.lineageContext;
    closeLineageDrawer({ restoreFocus: false });
    if (!ctx) return;
    if ($("#explain-supplier")) {
      $("#explain-supplier").value = ctx.supplier;
      updateExplainSupplierHint();
    }
    if ($("#explain-sku")) $("#explain-sku").value = ctx.sku;
    if ($("#explain-run-id")) $("#explain-run-id").value = ctx.runId || "";
    $("#btn-lineage-back")?.classList.remove("hidden");
    setOpsSubtab("tools");
    setTab("ops", { moveFocus: true });
    explainSkuLineage().then(() => {
      $("#sku-lineage-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  });

  // Navigation CTAs
  $("#btn-empty-go-intake")?.addEventListener("click", () => setTab("upload", { moveFocus: true }));
  $("#btn-empty-go-queue")?.addEventListener("click", () => {
    setOpsSubtab("queue");
    setTab("ops", { moveFocus: true });
  });
  $("#btn-pub-go-intake")?.addEventListener("click", () => setTab("upload", { moveFocus: true }));
  $("#btn-pub-go-inspector")?.addEventListener("click", () => setTab("inspector", { moveFocus: true }));
  $("#btn-pub-review-inspector")?.addEventListener("click", () => setTab("inspector", { moveFocus: true }));
  $("#btn-pub-copy-email")?.addEventListener("click", async () => {
    const btn = $("#btn-pub-copy-email");
    await copyOneEmail();
    const copyText = $("#copy-status")?.textContent || "Copied!";
    setStatus("#publish-status", copyText);
    if (btn) {
      const orig = "Copy One-Email Diagnostic";
      btn.textContent = copyText;
      setTimeout(() => {
        if (btn.textContent === copyText) btn.textContent = orig;
      }, 2500);
    }
  });
  $("#btn-hero-copy-email")?.addEventListener("click", async () => {
    const btn = $("#btn-hero-copy-email");
    await copyOneEmail();
    const copyText = $("#copy-status")?.textContent || "Copied!";
    if (btn) {
      const orig = "Copy One-Email";
      btn.textContent = copyText;
      setTimeout(() => {
        if (btn.textContent === copyText) btn.textContent = orig;
      }, 2500);
    }
  });
  $("#btn-pub-filter-criticals")?.addEventListener("click", () => {
    if ($("#filter-severity")) $("#filter-severity").value = "CRITICAL";
    if ($("#filter-gate")) $("#filter-gate").value = "ALL";
    if ($("#findings-search")) $("#findings-search").value = "";
    renderFindingsTable();
    setTab("inspector", { moveFocus: true });
    setTimeout(() => {
      $("#findings-table")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 80);
  });
  $("#btn-hero-to-publish")?.addEventListener("click", () => setTab("publish", { moveFocus: true }));
  $("#btn-hero-to-hold")?.addEventListener("click", () => setTab("publish", { moveFocus: true }));
  $("#btn-lineage-back")?.addEventListener("click", () => {
    $("#btn-lineage-back")?.classList.add("hidden");
    setTab("inspector", { moveFocus: true });
  });

  // Findings filters
  function hasActiveFindingsFilters() {
    const sev = $("#filter-severity")?.value || "ALL";
    const gate = $("#filter-gate")?.value || "ALL";
    const q = ($("#findings-search")?.value || "").trim();
    return sev !== "ALL" || gate !== "ALL" || q.length > 0;
  }

  function resetFindingsFilters() {
    if ($("#filter-severity")) $("#filter-severity").value = "ALL";
    if ($("#filter-gate")) $("#filter-gate").value = "ALL";
    if ($("#findings-search")) $("#findings-search").value = "";
    renderFindingsTable();
  }

  $("#filter-severity")?.addEventListener("change", renderFindingsTable);
  $("#filter-gate")?.addEventListener("change", renderFindingsTable);
  $("#filter-sort")?.addEventListener("change", (e) => {
    const [key, dir] = String(e.target.value || "severity:asc").split(":");
    if (key) {
      st.findingsSort = { key, dir: dir === "desc" ? "desc" : "asc" };
      renderFindingsTable();
    }
  });
  $("#findings-search")?.addEventListener("input", renderFindingsTable);
  $("#btn-reset-filters")?.addEventListener("click", resetFindingsFilters);

  // Close open inline ? help disclosures on outside click or sibling open
  document.addEventListener("click", (e) => {
    const inside = e.target.closest("details.help-disclosure");
    document.querySelectorAll("details.help-disclosure[open]").forEach((d) => {
      if (d !== inside) d.removeAttribute("open");
    });
  });

  // Ops Telemetry sub-tabs + queue filters + supplier hint
  const opsSubtabBtns = Array.from(document.querySelectorAll(".ops-subtab-btn"));
  opsSubtabBtns.forEach((b, idx) => {
    b.addEventListener("click", () => setOpsSubtab(b.dataset.opsSubtab));
    b.addEventListener("keydown", (e) => {
      let nextIdx = null;
      if (e.key === "ArrowRight") nextIdx = (idx + 1) % opsSubtabBtns.length;
      else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + opsSubtabBtns.length) % opsSubtabBtns.length;
      if (nextIdx !== null) {
        e.preventDefault();
        opsSubtabBtns[nextIdx].focus();
        setOpsSubtab(opsSubtabBtns[nextIdx].dataset.opsSubtab);
      }
    });
  });
  $("#ops-queue-verdict")?.addEventListener("change", renderOpsQueueRuns);
  $("#ops-queue-search")?.addEventListener("input", renderOpsQueueRuns);
  $("#explain-supplier")?.addEventListener("input", updateExplainSupplierHint);

  // Recent & Held Runs quick-resume on Intake
  $("#intake-recent-runs-list")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-open-run]");
    if (!btn) return;
    selectRun(btn.dataset.openRun, { navigateTo: "inspector" });
  });
  $("#btn-intake-view-queue")?.addEventListener("click", () => {
    setOpsSubtab("queue");
    setTab("ops", { moveFocus: true });
  });

  // Clickable WIP Queue rows
  $("#ops-queue-runs")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-open-run]");
    if (!btn) return;
    selectRun(btn.dataset.openRun, { navigateTo: "inspector" });
  });

  $("#findings-table thead")?.addEventListener("click", (e) => {
    const btn = e.target.closest(".th-sort-btn");
    if (!btn) return;
    const key = btn.dataset.sortKey;
    if (!key) return;
    if (st.findingsSort.key === key) {
      st.findingsSort.dir = st.findingsSort.dir === "asc" ? "desc" : "asc";
    } else {
      st.findingsSort = { key, dir: "asc" };
    }
    renderFindingsTable();
  });

  // Keyboard shortcuts centered dialog & guarded global accelerators
  let shortcutsOpener = null;

  function isShortcutsDialogOpen() {
    const dlg = $("#shortcuts-dialog");
    return Boolean(dlg && dlg.open);
  }

  function setShortcutsDialogOpen(open, { restoreFocus = true } = {}) {
    const dlg = $("#shortcuts-dialog");
    if (!dlg) return;
    if (open) {
      if (dlg.open) return;
      shortcutsOpener = document.activeElement;
      if (typeof dlg.showModal === "function") dlg.showModal();
      else dlg.setAttribute("open", "");
      $("#btn-shortcuts-close")?.focus();
    } else {
      if (dlg.open) dlg.close();
      else dlg.removeAttribute("open");
      if (restoreFocus && shortcutsOpener && typeof shortcutsOpener.focus === "function") {
        shortcutsOpener.focus();
      }
      shortcutsOpener = null;
    }
  }

  $("#btn-shortcuts-toggle")?.addEventListener("click", () => {
    setShortcutsDialogOpen(!isShortcutsDialogOpen());
  });
  $("#btn-shortcuts-close")?.addEventListener("click", () => {
    setShortcutsDialogOpen(false, { restoreFocus: true });
  });
  $("#shortcuts-dialog")?.addEventListener("close", () => {
    if (shortcutsOpener && typeof shortcutsOpener.focus === "function") {
      shortcutsOpener.focus();
    }
    shortcutsOpener = null;
  });

  function isEditableFocus(target) {
    if (!target || !(target instanceof Element)) return false;
    const tag = target.tagName;
    return tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA" || target.isContentEditable;
  }

  function getActiveTabName() {
    return document.querySelector(".tab-btn.active")?.dataset.tab || "upload";
  }

  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;

    const openDialog = document.querySelector("dialog[open]");
    if (e.key === "Escape") {
      if (openDialog) {
        if (openDialog.id === "lineage-dialog") {
          e.preventDefault();
          closeLineageDrawer({ restoreFocus: true });
        }
        return;
      }
      const openHelp = document.querySelector("details.help-disclosure[open]");
      if (openHelp) {
        e.preventDefault();
        openHelp.removeAttribute("open");
        openHelp.querySelector("summary")?.focus();
        return;
      }
      if (getActiveTabName() === "inspector" && hasActiveFindingsFilters()) {
        e.preventDefault();
        resetFindingsFilters();
      }
      return;
    }

    if (openDialog) {
      if (e.key === "?" && openDialog.id === "shortcuts-dialog") {
        e.preventDefault();
        setShortcutsDialogOpen(false, { restoreFocus: true });
      }
      return;
    }
    if (isEditableFocus(e.target)) return;

    if (e.key === "1" || e.key === "2" || e.key === "3" || e.key === "4") {
      e.preventDefault();
      const idx = Number(e.key) - 1;
      const tabName = VALID_TABS[idx];
      if (tabName) setTab(tabName);
      return;
    }

    if (e.key === "/") {
      const activeTab = getActiveTabName();
      if (activeTab === "inspector") {
        const searchEl = $("#findings-search");
        if (searchEl) {
          e.preventDefault();
          searchEl.focus();
          searchEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      } else if (activeTab === "ops") {
        if (st.activeOpsSubtab === "queue" && $("#ops-queue-search")) {
          e.preventDefault();
          $("#ops-queue-search").focus();
          $("#ops-queue-search").scrollIntoView({ behavior: "smooth", block: "nearest" });
        } else {
          setOpsSubtab("tools");
          const skuEl = $("#explain-sku");
          if (skuEl) {
            e.preventDefault();
            skuEl.focus();
            skuEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
          }
        }
      }
      return;
    }

    if (e.key === "?") {
      e.preventDefault();
      setShortcutsDialogOpen(true);
    }
  });

  // Clickable SKU lineage links in Findings -> open inline drawer without leaving Inspector
  $("#findings-tbody")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-explain-sku]");
    if (!btn) return;
    const sku = btn.dataset.explainSku || "";
    const sup = btn.dataset.supplierId || $("#preset-select").value.split("|")[0];
    const rid = btn.dataset.runId || st.runId || "";
    openLineageDrawer(sup, sku, rid);
  });

  // Initial bootstrap
  resetAllStagePills();
  restoreSessionOperator();
  syncQuarantineToggleDefault(true);
  updateExplainSupplierHint();
  updateStartRunHint();
  syncRunActionStates();

  const initialHash = window.location.hash.slice(1);
  if (VALID_TABS.includes(initialHash)) {
    setTab(initialHash, { updateHash: false });
  } else {
    setTab("upload", { updateHash: !initialHash });
  }

  const urlRun = new URLSearchParams(window.location.search).get("run");
  let savedRun = null;
  try {
    savedRun = sessionStorage.getItem(SESSION_RUN_KEY);
  } catch (_) {}
  const bootRunId = urlRun || savedRun;

  if (bootRunId) {
    setRunLoadingState(true, bootRunId);
    Promise.allSettled([loadTokensAndHealth(), selectRun(bootRunId)]);
  } else {
    loadTokensAndHealth();
  }
})();
