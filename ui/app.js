(() => {
  const $ = (s) => document.querySelector(s);
  const MAX_BYTES = 52428800;
  const VALID_TABS = ["upload", "inspector", "publish", "ops"];
  const SESSION_RUN_KEY = "autoparts_active_run_id";
  const SESSION_OPERATOR_KEY = "autoparts_operator_name";

  const CANONICAL_FIELD_OPTIONS = [
    ["part_number", "part_number — Part Number / SKU"],
    ["brand", "brand — Brand / Manufacturer"],
    ["qoh", "qoh — Quantity On Hand (QOH)"],
    ["atp", "atp — Available To Promise (ATP)"],
    ["unit_price", "unit_price — Unit Price"],
    ["core_charge", "core_charge — Core Charge"],
    ["list_price", "list_price — List / MSRP Price"],
    ["currency", "currency — Currency Code"],
    ["description", "description — Product Description"],
    ["gtin", "gtin — GTIN / UPC Barcode"],
    ["aces_year", "aces_year — ACES Vehicle Year"],
    ["aces_make", "aces_make — ACES Vehicle Make"],
    ["aces_model", "aces_model — ACES Vehicle Model"],
    ["aces_submodel", "aces_submodel — ACES Vehicle Submodel"],
    ["aces_engine", "aces_engine — ACES Vehicle Engine"],
    ["aces_fitment_id", "aces_fitment_id — ACES Fitment ID"],
    ["pies_category", "pies_category — PIES Product Category"],
    ["weight_lbs", "weight_lbs — Shipping Weight (lbs)"],
    ["supersession_part", "supersession_part — Supersession Part Number"],
    ["interchange_part", "interchange_part — Interchange Part Number"],
    ["feed_timestamp", "feed_timestamp — Feed Updated Timestamp"],
    ["warehouse_code", "warehouse_code — Warehouse / Location Code"],
    ["ignore", "ignore — Ignore / Unmapped Column"],
  ];

  const GOODHART_LABELS = {
    forbid_generic_fitment_padding: "No Generic Fitment Padding",
    forbid_critical_gate_waivers: "No Critical Gate Waivers",
    forbid_hiding_freshness_unverifiable: "Freshness Warnings Visible",
    enforce_row_sample_cap: "500-Row Sample Cap Enforced",
  };

  const st = {
    upload: null,
    runId: null,
    runData: null,
    findingsData: null,
    receiptData: null,
    snapshotId: null,
    sse: null,
    lastSeq: 0,
    unseen: [],
    allFindings: [],
    knownRuns: [],
    oneEmailLoaded: false,
    copyTimer: null,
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

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.message || `HTTP ${res.status}`);
    return data;
  }

  function setStatus(selector, msg, isError = false) {
    const el = $(selector);
    if (!el) return;
    el.textContent = msg;
    el.classList.toggle("is-error", isError);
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
      syncRunActionStates();
    }
  }

  function rememberOperator(name) {
    if (!name) return;
    try {
      sessionStorage.setItem(SESSION_OPERATOR_KEY, name);
    } catch (_) {}
    ["#map-approved-by", "#pub-approved-by"].forEach((sel) => {
      const inp = $(sel);
      if (inp && !inp.value.trim()) inp.value = name;
    });
  }

  function restoreSessionOperator() {
    try {
      const saved = sessionStorage.getItem(SESSION_OPERATOR_KEY);
      if (saved && saved.toLowerCase() !== "system") {
        rememberOperator(saved);
      }
    } catch (_) {}
  }

  function validateOperator(inputSelector, statusSelector) {
    const val = ($(inputSelector)?.value || "").trim();
    if (!val || val.toLowerCase() === "system") {
      setStatus(
        statusSelector,
        'Enter your operator name or handle (non-empty, non-"system") to record sign-off.',
        true
      );
      $(inputSelector)?.focus();
      return null;
    }
    rememberOperator(val);
    return val;
  }

  function syncQuarantineToggleDefault() {
    const chk = document.getElementById("chk-quarantine-rows");
    const preset = $("#preset-select")?.value || "";
    const connectorId = preset.split("|")[1] || "";
    if (chk && connectorId in st.connectorDefaults) {
      chk.checked = Boolean(st.connectorDefaults[connectorId]);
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
    const mem = st.memHitRate != null ? `${(st.memHitRate * 100).toFixed(0)}%` : "—";
    const llm = st.llmCalls != null ? String(st.llmCalls) : "—";
    const btl = st.activeBottleneckId || "—";
    const el = $("#header-telemetry");
    if (!el) return;
    el.textContent = `Mapping Memory: ${mem} · AI Calls: ${llm} · Bottleneck: ${btl}`;
    if (st.activeBottleneckDesc) {
      el.title = `Active Cohort Bottleneck (${btl}): ${st.activeBottleneckDesc}`;
    }
  }

  function setTab(name, { updateHash = true } = {}) {
    const v = VALID_TABS.includes(name) ? name : "upload";
    document.querySelectorAll(".tab-btn").forEach((b) => {
      const active = b.dataset.tab === v;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
      b.tabIndex = active ? 0 : -1;
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.dataset.view === v);
    });
    if (updateHash && window.location.hash !== `#${v}`) {
      window.location.hash = v;
    }
    if (v === "ops") loadOps().catch(() => {});
  }

  function openConfirmDialog({ title, badge, badgeTone = "is-warn", description, details = [], confirmLabel, confirmClass = "btn-primary" }) {
    const dlg = $("#confirm-dialog");
    if (!dlg || typeof dlg.showModal !== "function") {
      return Promise.resolve(window.confirm(`${title}\n\n${description}`));
    }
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
        if (dlg.open) dlg.close();
        resolve(accepted);
      };
      const onConfirm = () => finish(true);
      const onCancel = () => finish(false);
      btnOk.addEventListener("click", onConfirm);
      btnCancel.addEventListener("click", onCancel);
      dlg.addEventListener("cancel", onCancel);
      dlg.showModal();
      btnCancel.focus();
    });
  }

  function populateRunSwitcher() {
    const sel = $("#run-switcher");
    if (!sel) return;
    const byId = new Map();
    if (st.runId) {
      byId.set(st.runId, {
        run_id: st.runId,
        supplier_id: st.runData?.supplier_id || "",
        status: st.runData?.status || "ACTIVE",
        verdict: st.runData?.verdict || "PENDING",
      });
    }
    st.knownRuns.forEach((r) => {
      if (r?.run_id && !byId.has(r.run_id)) byId.set(r.run_id, r);
    });
    const options = [`<option value="">Select a run (${byId.size} available)</option>`];
    byId.forEach((r) => {
      const label = `${r.run_id.slice(0, 26)} · ${r.verdict || r.status || "PENDING"}`;
      options.push(`<option value="${esc(r.run_id)}">${esc(label)}</option>`);
    });
    sel.innerHTML = options.join("");
    sel.value = st.runId || "";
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
    st.oneEmailLoaded = false;
    persistRunId(null);

    document.querySelectorAll("#sse-stage-list li").forEach((li) => {
      li.className = "";
    });
    $("#run-summary").textContent = "No active run";
    $("#mapping-panel")?.classList.add("hidden");
    $("#inspector-verdict-hero")?.classList.add("hidden");
    $("#publish-summary-card")?.classList.add("hidden");
    $("#inspector-empty-state")?.classList.remove("hidden");
    $("#publish-empty-state")?.classList.remove("hidden");

    $("#aces-meter").value = 0;
    $("#aces-pct").textContent = "—";
    $("#pies-meter").value = 0;
    $("#pies-pct").textContent = "—";
    const g2c = $("#gate2-callout");
    if (g2c) {
      g2c.className = "callout";
      g2c.textContent = "Start or select a run to inspect ACES/PIES fitment coverage.";
    }
    $("#spc-badges").innerHTML = `<span class="muted">Run Gate 1 &amp; Gate 2 to evaluate statistical anomalies.</span>`;
    $("#one-email-box").textContent = "Run Gate 1 & Gate 2 to generate diagnostic...";
    $("#copy-status").textContent = "";
    $("#m7-remediation-summary")?.classList.add("hidden");
    $("#receipt-summary")?.classList.add("hidden");
    $("#receipt-box").textContent = "No receipt loaded yet.";
    setStatus("#publish-status", "");
    renderFindingsTable();
    populateRunSwitcher();
    syncRunActionStates();
  }

  function syncRunActionStates() {
    const hasRun = Boolean(st.runId);
    const verdict = st.runData?.verdict || null;
    const status = st.runData?.status || null;
    const isBlocked = verdict === "BLOCK";
    const isPublished = status === "PUBLISHED";
    const canPublish = hasRun && !isBlocked && !isPublished && status !== "AWAITING_MAPPING_CONFIRMATION";

    if ($("#btn-copy-email")) $("#btn-copy-email").disabled = !hasRun;
    if ($("#btn-publish")) $("#btn-publish").disabled = !canPublish;
    if ($("#btn-hold")) $("#btn-hold").disabled = !hasRun;
    if ($("#btn-download-receipt")) $("#btn-download-receipt").disabled = !hasRun;
    if ($("#btn-rollback")) {
      const rollbackOk = Boolean(st.snapshotId && st.receiptData?.rollback_available);
      $("#btn-rollback").disabled = !rollbackOk;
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
      (cRes.connectors || []).forEach((c) => {
        if (c.connector_id && c.auto_remediation) {
          st.connectorDefaults[c.connector_id] = Boolean(c.auto_remediation.quarantine_invalid_rows);
        }
      });
      syncQuarantineToggleDefault();
    } catch (_) {}
    await loadOps().catch(() => {});
  }

  function clearStagedUpload() {
    st.upload = null;
    if ($("#file-input")) $("#file-input").value = "";
    $("#staged-file-bar")?.classList.add("hidden");
    $("#sheet-picker")?.classList.add("hidden");
    if ($("#btn-start-run")) $("#btn-start-run").disabled = true;
    setStatus("#upload-status", "");
  }

  async function handleUpload(file) {
    if (!file) return;
    if (file.size > MAX_BYTES) {
      setStatus("#upload-status", `Rejected: ${file.size.toLocaleString()} bytes exceeds the 50 MB upload cap.`, true);
      return;
    }
    if (st.runId) {
      resetActiveRunContext();
    }
    const fd = new FormData();
    fd.append("file", file);
    fd.append("supplier_id", $("#preset-select").value.split("|")[0]);
    setStatus("#upload-status", "Uploading and hashing file...");
    try {
      const u = await api("/api/uploads", { method: "POST", body: fd });
      st.upload = u;
      setStatus(
        "#upload-status",
        `Ready to run: ${u.filename} (${u.detected_format}, ${u.detected_encoding}) · SHA-256 ${u.blob_sha256.slice(0, 12)}`
      );
      if ($("#staged-file-info")) {
        const kb = ((u.byte_size || file.size) / 1024).toFixed(1);
        $("#staged-file-info").textContent = `Staged: ${u.filename} (${kb} KB · ${u.detected_format})`;
      }
      $("#staged-file-bar")?.classList.remove("hidden");
      $("#xlsx-sheet-select").innerHTML = (u.sheets || [])
        .map((s) => `<option value="${esc(s)}">${esc(s)}</option>`)
        .join("");
      $("#sheet-picker").classList.toggle("hidden", !u.requires_sheet_selection);
      $("#btn-start-run").disabled = false;
    } catch (e) {
      setStatus("#upload-status", `Upload error: ${e.message}`, true);
    }
  }

  function runClientPreflight(file) {
    if (!file) return;
    const r = new FileReader();
    r.onload = () => {
      const bytes = new Uint8Array(r.result.slice(0, 4096));
      const hasBom = bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf;
      const isXlsxPk = bytes[0] === 0x50 && bytes[1] === 0x4b;
      const decoded = new TextDecoder("utf-8", { fatal: false }).decode(bytes).replace(/^\ufeff/, "");
      const firstLine = (decoded.split(/\r?\n/)[0] || "").slice(0, 180);
      const isXml = !isXlsxPk && firstLine.trimStart().startsWith("<");
      const formatGuess = isXlsxPk
        ? "Excel Workbook (.xlsx)"
        : isXml
        ? "XML Feed"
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
        ]
          .map(([k, v]) => `<div><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`)
          .join("");
      }
      $("#preflight-out").textContent = JSON.stringify(
        {
          mode: "Local browser preview only — zero files uploaded",
          filename: file.name,
          bytes: file.size,
          within_50mb_cap: withinCap,
          utf8_bom: hasBom ? "Present" : "None",
          detected_structure: formatGuess,
          header_preview: isXlsxPk ? "(binary XLSX PK zip archive)" : firstLine,
        },
        null,
        2
      );
    };
    r.readAsArrayBuffer(file.slice(0, 8192));
  }

  async function startRun() {
    if (!st.upload) return;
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
      document.querySelectorAll("#sse-stage-list li").forEach((li) => {
        li.className = "";
      });
      try {
        const fd = new FormData();
        fd.append("supplier_id", supplier_id);
        fd.append("connector_id", connector_id);
        fd.append("blob_sha256", st.upload.blob_sha256);
        fd.append("filename", st.upload.filename);
        if (selected_sheet) fd.append("selected_sheet", selected_sheet);
        fd.append("actor", ($("#map-approved-by")?.value || "operator").trim() || "operator");
        fd.append(
          "quarantine_invalid_rows",
          document.getElementById("chk-quarantine-rows").checked ? "true" : "false"
        );
        const res = await api("/api/runs", { method: "POST", body: fd });
        st.runId = res.run_id;
        persistRunId(res.run_id);
        st.unseen = res.unseen_headers || [];
        $("#run-summary").textContent = `Run ${res.run_id} · ${res.status}`;
        renderMappingPanel(st.unseen, res.status === "AWAITING_MAPPING_CONFIRMATION");
        populateRunSwitcher();
        connectSSE(res.run_id);
        setTab("inspector");
        await refreshRun(res.run_id).catch(() => {});
      } catch (e) {
        setStatus("#upload-status", `Run start failed: ${e.message}`, true);
      }
    });
  }

  function renderMappingPanel(headers, forceShow = false) {
    $("#mapping-panel").classList.toggle("hidden", !(forceShow || headers.length > 0));
    setStatus("#map-status", "");
    $("#mapping-tbody").innerHTML = headers
      .map((m, i) => {
        const proposed = (m.proposed_field || "").trim();
        const knownKeys = new Set(CANONICAL_FIELD_OPTIONS.map(([k]) => k));
        const opts = [
          `<option value="">Select canonical field...</option>`,
          ...CANONICAL_FIELD_OPTIONS.map(
            ([val, label]) =>
              `<option value="${esc(val)}"${proposed === val ? " selected" : ""}>${esc(label)}</option>`
          ),
        ];
        if (proposed && !knownKeys.has(proposed)) {
          opts.splice(1, 0, `<option value="${esc(proposed)}" selected>${esc(proposed)} (proposed)</option>`);
        }
        return (
          `<tr><td><code>${esc(m.raw_header)}</code></td>` +
          `<td><select data-idx="${i}" class="map-field" aria-label="Map raw header ${esc(
            m.raw_header
          )} to canonical field">${opts.join("")}</select></td>` +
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
      const ev = JSON.parse(e.data);
      if (ev.seq_num <= st.lastSeq) return;
      st.lastSeq = ev.seq_num;
      const li = document.querySelector(`#sse-stage-list li[data-stage="${ev.stage}"]`);
      if (li) li.className = ev.status;
      if (e.type === "mapping_confirmation_required") {
        st.unseen = ev.payload?.unseen_headers || st.unseen;
        renderMappingPanel(st.unseen, true);
        setTab("inspector");
      }
      if (["run_completed", "run_failed", "gate_evaluated", "mapping_confirmation_required"].includes(e.type)) {
        refreshRun(runId).catch(() => {});
      }
      if (e.type === "run_completed" || e.type === "run_failed") es.close();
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
    const approved_by = validateOperator("#map-approved-by", "#map-status");
    if (!approved_by) return;
    const mappings = {};
    st.unseen.forEach((m, i) => {
      const v = document.querySelector(`.map-field[data-idx="${i}"]`)?.value.trim();
      if (v) mappings[m.raw_header] = v;
    });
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

  function renderFindingsTable() {
    const tbody = $("#findings-tbody");
    const countLabel = $("#findings-count-label");
    if (!tbody) return;
    if (!st.runId) {
      tbody.innerHTML = `<tr><td colspan="8" class="table-empty">No findings loaded. Start a run or select one from the Run Switcher.</td></tr>`;
      if (countLabel) countLabel.textContent = "0 findings";
      return;
    }
    const sev = $("#filter-severity")?.value || "ALL";
    const gate = $("#filter-gate")?.value || "ALL";
    const q = ($("#filter-search")?.value || "").trim().toLowerCase();

    const filtered = st.allFindings.filter((r) => {
      if (sev !== "ALL" && String(r.severity || "").toUpperCase() !== sev) return false;
      if (gate !== "ALL" && String(r.gate || "").toLowerCase() !== gate) return false;
      if (q) {
        const hay = `${r.sku || ""} ${r.check_id || ""} ${r.message || ""} ${r.category || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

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
        const skuCell = r.sku
          ? `<button type="button" class="btn-link-sku" data-explain-sku="${esc(r.sku)}" data-supplier-id="${esc(
              supplierId
            )}" data-run-id="${esc(runId)}">${esc(r.sku)}</button>`
          : "—";
        const sevCls = r.severity === "CRITICAL" ? "badge-err" : "badge-warn";
        return (
          `<tr><td>${esc(r.gate)}</td><td class="num-cell">${esc(r.line_number ?? "—")}</td><td>${skuCell}</td>` +
          `<td><code>${esc(r.check_id)}</code></td><td><span class="${sevCls}">${esc(r.severity)}</span></td>` +
          `<td>${esc(r.category)}</td><td>${esc(r.message)}</td><td class="num-cell">${esc(
            r.total_failure_count
          )}${r.is_capped ? " (capped)" : ""}</td></tr>`
        );
      })
      .join("");
  }

  function renderVerdictHeroAndPublishSummary(run, f) {
    const verdict = run.verdict || "PENDING";
    const status = run.status || "RUNNING";
    const cov = f.aces_pies_coverage || {};
    const totalCrit = Number(run.gate1_critical || 0) + Number(run.gate2_critical || 0);
    const totalWarn = Number(run.gate1_warnings || 0) + Number(run.gate2_warnings || 0);
    const acesPct = cov.aces_fitment_coverage_pct ?? run.fitment_coverage_pct ?? 0;
    const piesPct = cov.pies_completeness_pct ?? 0;
    const totalSkus = cov.total_skus ?? st.receiptData?.sku_count ?? "—";
    const quarantinedCount = Number(run.quarantined_count || 0);
    const spcCount = (f.spc_anomaly_badges || []).length;

    const badgeTone = verdict === "PASS" ? "is-pass" : verdict === "BLOCK" ? "is-block" : "is-warn";
    const heroTone = verdict === "PASS" ? "verdict-pass" : verdict === "BLOCK" ? "verdict-block" : "verdict-warn";

    $("#inspector-empty-state")?.classList.add("hidden");
    $("#publish-empty-state")?.classList.add("hidden");

    const hero = $("#inspector-verdict-hero");
    if (hero) {
      hero.className = `verdict-hero ${heroTone}`;
      const badgeEl = $("#verdict-hero-badge");
      badgeEl.textContent = verdict;
      badgeEl.className = `verdict-badge ${badgeTone}`;
      $("#verdict-hero-title").textContent =
        verdict === "PASS"
          ? `Ready for Two-Key Publish (${run.supplier_id})`
          : verdict === "BLOCK"
          ? `Blocked from Publish — ${totalCrit} critical defect${totalCrit === 1 ? "" : "s"} found`
          : status === "AWAITING_MAPPING_CONFIRMATION"
          ? `Mapping Confirmation Required (${run.supplier_id})`
          : `Review Warnings Before Publish (${run.supplier_id})`;
      $("#verdict-hero-meta").textContent =
        `Run ${run.run_id} · Status: ${status} · Critical: ${totalCrit} · Warnings: ${totalWarn} · ACES Fitment: ${acesPct}%`;
      $("#btn-hero-to-publish")?.classList.toggle("hidden", verdict === "BLOCK" || status === "AWAITING_MAPPING_CONFIRMATION");
      $("#btn-hero-to-hold")?.classList.toggle("hidden", verdict !== "BLOCK");
    }

    const pubCard = $("#publish-summary-card");
    if (pubCard) {
      pubCard.classList.remove("hidden");
      const pb = $("#pub-sum-verdict-badge");
      pb.textContent = verdict;
      pb.className = `verdict-badge ${badgeTone}`;
      $("#pub-sum-supplier").textContent = `${run.supplier_id} (${run.connector_id})`;
      $("#pub-sum-run-sha").textContent = `${status} · ${(run.input_sha256 || "—").slice(0, 12)}`;
      $("#pub-sum-defects").textContent = `${totalCrit} critical / ${totalWarn} warning${totalWarn === 1 ? "" : "s"}`;
      $("#pub-sum-fitment").textContent = `ACES ${acesPct}% · PIES ${piesPct}%`;
      $("#pub-sum-skus").textContent = `${totalSkus} staged / ${quarantinedCount} quarantined`;
      $("#pub-sum-spc").textContent = spcCount ? `${spcCount} anomaly badge${spcCount === 1 ? "" : "s"}` : "None";

      const noteEl = $("#publish-gate-note");
      if (noteEl) {
        if (verdict === "BLOCK") {
          noteEl.className = "callout is-block";
          noteEl.textContent =
            "Approve & Publish is disabled because Gate 1 or Gate 2 returned BLOCK. Copy the One-Email Supplier Diagnostic or place the run on Hold with a reason.";
        } else if (status === "PUBLISHED") {
          noteEl.className = "callout is-ok";
          noteEl.textContent =
            "This run is already published. You can download the Forensic Audit Receipt or trigger an emergency Snapshot Rollback below.";
        } else if (totalWarn > 0 || spcCount > 0) {
          noteEl.className = "callout";
          noteEl.textContent = `Review ${totalWarn} warning(s) and ${spcCount} SPC alert(s) before approving live publication.`;
        } else {
          noteEl.className = "callout is-ok";
          noteEl.textContent = "All Gate 1 and Gate 2 checks passed. Enter your operator name to sign and publish.";
        }
      }
    }
  }

  function renderReceiptSummary(receipt) {
    const box = $("#receipt-summary");
    if (!box || !receipt) return;
    box.classList.remove("hidden");
    box.innerHTML = [
      ["Action / Status", `${receipt.what || "—"} (${receipt.status || "—"})`],
      ["Signed By", receipt.who || "—"],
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
    const stages = ["intake", "map", "gate1", "normalise", "gate2", "publish"];
    const status = String(run.status || "").toUpperCase();
    stages.forEach((stage, idx) => {
      const li = document.querySelector(`#sse-stage-list li[data-stage="${stage}"]`);
      if (!li) return;
      if (status === "AWAITING_MAPPING_CONFIRMATION") {
        li.className = idx === 0 ? "completed" : idx === 1 ? "awaiting_input" : "";
      } else if (status === "PUBLISHED") {
        li.className = "completed";
      } else if (status === "HELD" || run.verdict === "BLOCK") {
        li.className = idx < 5 ? "completed" : "held";
      } else if (status === "COMPLETED") {
        li.className = idx < 5 ? "completed" : "awaiting_input";
      } else if (status === "FAILED") {
        li.className = idx === 0 ? "completed" : "failed";
      }
    });
  }

  async function refreshRun(runId) {
    const encId = encodeURIComponent(runId);
    const [run, f, mail, receipt] = await Promise.all([
      api(`/api/runs/${encId}`),
      api(`/api/runs/${encId}/findings`),
      api(`/api/runs/${encId}/one-email`).catch(() => null),
      api(`/api/runs/${encId}/receipt`).catch(() => null),
    ]);

    st.runId = run.run_id;
    st.runData = run;
    st.findingsData = f;
    st.receiptData = receipt;
    st.snapshotId = receipt?.snapshot_id || st.snapshotId;
    st.allFindings = [...(f.gate1_findings || []), ...(f.gate2_findings || [])];
    st.memHitRate = run.mapping_memory_hit_rate ?? st.memHitRate;
    st.llmCalls = run.llm_calls ?? st.llmCalls;

    persistRunId(run.run_id);
    updateHeaderTelemetry();
    syncStepperFromRun(run);
    $("#run-summary").textContent = `Run ${run.run_id} · ${run.status} · Verdict: ${run.verdict || "PENDING"}`;

    const cov = f.aces_pies_coverage || {};
    const g2 = cov.gate2_only_findings || [];
    $("#aces-meter").value = cov.aces_fitment_coverage_pct || 0;
    $("#aces-pct").textContent = `${cov.aces_fitment_coverage_pct ?? 0}%`;
    $("#pies-meter").value = cov.pies_completeness_pct || 0;
    $("#pies-pct").textContent = `${cov.pies_completeness_pct ?? 0}%`;

    const g2Callout = $("#gate2-callout");
    if (g2Callout) {
      g2Callout.className = g2.length ? "callout is-block" : "callout is-ok";
      g2Callout.textContent = g2.length
        ? `Gate-2-Only Findings (${g2.length}): ${g2.map((x) => `${x.check_id}: ${x.message}`).join(" | ")}`
        : "No Gate-2-only fitment blocks.";
    }

    $("#spc-badges").innerHTML = (f.spc_anomaly_badges || []).length
      ? f.spc_anomaly_badges
          .map(
            (b) =>
              `<span class="badge-spc">${esc(b.label)} (${esc(b.metric_value)} vs ${esc(b.threshold)}, ${esc(
                b.affected_skus
              )} SKUs)</span>`
          )
          .join("")
      : `<span class="muted">No statistical anomalies detected for this run.</span>`;

    renderFindingsTable();
    renderVerdictHeroAndPublishSummary(run, f);

    if (mail) {
      st.oneEmailLoaded = true;
      $("#one-email-box").textContent = `Subject: ${mail.subject}\n\n${mail.body_text}`;
    } else {
      st.oneEmailLoaded = false;
      $("#one-email-box").textContent = "One-Email diagnostic is not yet available for this run.";
    }
    $("#copy-status").textContent = "";

    if (receipt) {
      renderReceiptSummary(receipt);
      $("#receipt-box").textContent = JSON.stringify(receipt, null, 2);
    } else {
      $("#receipt-summary")?.classList.add("hidden");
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
    if (badgesEl) {
      badgesEl.textContent =
        `Auto-Mapped ≥90%: ${autoMappedCount} · Normalised Auto-Fixes: ${normFixCount} · Quarantined Rows: ${quarantinedCount}`;
    }
    if (summaryEl) {
      const showSummary = autoMappedCount > 0 || normFixCount > 0 || quarantinedCount > 0;
      summaryEl.classList.toggle("hidden", !showSummary);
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
  }

  async function selectRun(runId, { navigateTo = null } = {}) {
    if (!runId) {
      resetActiveRunContext();
      return;
    }
    if (st.sse) {
      st.sse.close();
      st.sse = null;
    }
    try {
      await refreshRun(runId);
      if (navigateTo) setTab(navigateTo);
    } catch (e) {
      setStatus("#publish-status", `Could not load run ${runId}: ${e.message}`, true);
      resetActiveRunContext();
    }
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
        $("#one-email-box").textContent = `Subject: ${mail.subject}\n\n${mail.body_text}`;
      } catch (e) {
        $("#copy-status").textContent = `Diagnostic unavailable: ${e.message}`;
        return;
      }
    }
    const text = $("#one-email-box").textContent;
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
    $("#copy-status").textContent = copied ? "Copied to clipboard." : "Copy manually from the box below.";
    if (st.copyTimer) clearTimeout(st.copyTimer);
    st.copyTimer = setTimeout(() => {
      if ($("#copy-status")) $("#copy-status").textContent = "";
    }, 3500);
  }

  async function publishOrHold(action) {
    if (!st.runId) {
      setStatus("#publish-status", "No active run selected.", true);
      return;
    }
    const approved_by = validateOperator("#pub-approved-by", "#publish-status");
    if (!approved_by) return;
    const reason = $("#pub-reason").value.trim();

    if (action === "hold" && !reason) {
      setStatus("#publish-status", "Please enter a Hold Reason before placing this run on hold.", true);
      $("#pub-reason")?.focus();
      return;
    }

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
          ["Supplier", `${run.supplier_id || "—"} (${run.connector_id || "—"})`],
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
    const approved_by = validateOperator("#pub-approved-by", "#publish-status");
    if (!approved_by) return;
    const reason = $("#pub-reason").value.trim() || "Operator rollback";

    const accepted = await openConfirmDialog({
      title: "Confirm Emergency Snapshot Rollback",
      badge: "DESTRUCTIVE",
      badgeTone: "is-block",
      description:
        "Rolling back immediately restores the previous active supplier snapshot and appends a rollback audit record.",
      details: [
        ["Target Snapshot", st.snapshotId],
        ["Supplier", st.runData?.supplier_id || st.receiptData?.supplier_id || "—"],
        ["Approved By", approved_by],
        ["Reason", reason],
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

  async function loadOps() {
    const [m, q, b, ops] = await Promise.all([
      api("/api/ops/metrics"),
      api("/api/ops/queue"),
      api("/api/ops/bottlenecks"),
      api("/api/ops").catch(() => null),
    ]);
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

    kv($("#ops-metrics-box"), [
      ["Total Onboarding Runs", m.total_runs ?? 0],
      ["Mapping Memory Hit Rate", `${((m.mapping_memory_hit_rate || 0) * 100).toFixed(1)}%`],
      ["AI Calls per Onboarding", m.llm_calls_per_onboarding ?? 0],
      ["First-Pass Defect Catch Rate", `${((m.first_pass_defect_catch_rate || 0) * 100).toFixed(1)}%`],
      ["Custom Code Ratio", m.custom_code_ratio ?? 0],
      ["ACES Fitment Coverage", `${m.aces_fitment_coverage_pct ?? 0}%`],
      ["Published Snapshots", m.published_snapshots ?? 0],
    ]);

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
                  const humanRule = GOODHART_LABELS[g.rule] || String(g.rule || "").replace(/_/g, " ");
                  return (
                    `<div class="goodhart-row" title="${esc(g.details || "")}">` +
                    `<span class="goodhart-rule"><code>${esc(g.id)}</code> · ${esc(humanRule)}</span>` +
                    `<span class="${g.status === "PASS" ? "badge-pass" : "badge-violation"}">${esc(g.status)}</span>` +
                    `</div>`
                  );
                })
                .join("")
            : '<span class="muted">No guard telemetry reported.</span>'
        }</div>`;
    }

    const activeRuns = q.active_runs || [];
    const heldRuns = q.held_runs || [];
    const recentRuns = q.recent_runs || [];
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

    const qBox = $("#ops-queue-box");
    if (qBox) {
      qBox.innerHTML = [
        ["WIP Limit", q.wip_limit ?? 0],
        ["Active Runs", q.active_count ?? activeRuns.length],
        ["Held Runs", q.held_count ?? heldRuns.length],
        ["WIP Utilization", `${q.wip_utilization_pct ?? 0}%`],
        ["WIP Exceeded", q.wip_exceeded ? "Yes" : "No"],
      ]
        .map(([k, v]) => `<div class="kv-chip"><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`)
        .join("");
    }

    const queueRunsEl = $("#ops-queue-runs");
    if (queueRunsEl) {
      const combinedRuns = [...activeRuns, ...heldRuns];
      queueRunsEl.innerHTML = combinedRuns.length
        ? `<table class="data-table"><thead><tr><th>Run ID</th><th>Supplier</th><th>Input File</th><th>Status</th><th>Verdict</th><th>Action</th></tr></thead><tbody>${combinedRuns
            .map((r) => {
              const vCls = r.verdict === "PASS" ? "badge-pass" : r.verdict === "BLOCK" ? "badge-err" : "badge-warn";
              return (
                `<tr><td><button type="button" class="btn-link-run" data-open-run="${esc(r.run_id)}">${esc(
                  r.run_id
                )}</button></td>` +
                `<td>${esc(r.supplier_id)}</td>` +
                `<td>${esc(r.input_filename || "—")}</td>` +
                `<td>${esc(r.status)}</td>` +
                `<td><span class="${vCls}">${esc(r.verdict || "PENDING")}</span></td>` +
                `<td><button type="button" class="btn-ghost-sm" data-open-run="${esc(r.run_id)}">Inspect</button></td></tr>`
              );
            })
            .join("")}</tbody></table>`
        : '<span class="muted">No active or held runs in queue.</span>';
    }

    kv($("#ops-bottlenecks-box"), [
      ["Top Active Bottleneck", topBtl ? `${b.active_bottleneck_id} — ${topBtl.clock_owner}` : b.active_bottleneck_id || "None"],
    ]);

    const btlTableEl = $("#ops-bottlenecks-table");
    if (btlTableEl) {
      const ranked = b.ranked_bottlenecks || [];
      btlTableEl.innerHTML = ranked.length
        ? `<table class="data-table"><thead><tr><th>ID</th><th>Bottleneck</th><th>Clock</th><th>Vol</th><th>Wait (h)</th><th>Score</th></tr></thead><tbody>${ranked
            .map(
              (r) =>
                `<tr><td><code>${esc(r.bottleneck_id)}</code></td><td>${esc(r.description || "—")}</td><td>${esc(
                  r.clock_owner
                )}</td><td class="num-cell">${esc(r.volume)}</td><td class="num-cell">${esc(
                  r.wait_hours
                )}</td><td class="num-cell">${esc(r.score)}</td></tr>`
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
        (typeof ops.last_gc_sweep === "string"
          ? ops.last_gc_sweep
          : ops.last_gc_sweep?.timestamp) ||
        "Never";
      const lastGcEl = $("#ops-last-gc-sweep");
      if (lastGcEl) lastGcEl.textContent = lastGcTs;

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
        lastWatchEl.textContent = `Last Watch Sweep: ${ops.last_watch_sweep_at || "Never"}`;
      }

      const recentEl = $("#ops-watch-recent");
      if (recentEl) {
        const evs = Array.isArray(ops.recent_watch_events) ? ops.recent_watch_events.slice(0, 5) : [];
        recentEl.innerHTML = evs.length
          ? `<table class="data-table"><thead><tr><th>Connector</th><th>File</th><th>Case</th><th>Status</th><th>Verdict</th></tr></thead><tbody>${evs
              .map(
                (ev) =>
                  `<tr><td><code>${esc(ev.connector_id)}</code></td><td>${esc(ev.filename)}</td><td>${esc(
                    ev.triage_case || "—"
                  )}</td><td>${esc(ev.status)}</td><td>${esc(ev.verdict || "PENDING")}</td></tr>`
              )
              .join("")}</tbody></table>`
          : '<span class="m8-muted">No autonomous inbox sweeps recorded yet.</span>';
      }
    }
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
          ? "Keeping 0 runs will delete every staging artifact currently on disk and truncate the SQLite WAL."
          : `Staging artifacts older than the ${keepLast} most recent runs will be pruned and the SQLite WAL will be truncated.`,
      details: [
        ["Keep Last Runs", String(keepLast)],
        ["Action", "Prune staging folders & WAL checkpoint"],
      ],
      confirmLabel: "Run Staging Cleanup",
      confirmClass: keepLast === 0 ? "btn-danger" : "btn-primary",
    });
    if (!accepted) return;

    await withBusy($("#btn-run-gc"), "Running Cleanup...", async () => {
      setStatus("#ops-gc-status", `Running staging cleanup (keep_last=${keepLast})...`);
      try {
        const res = await api("/api/ops/gc", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ keep_last: keepLast }),
        });
        const wal = res.wal_checkpoint ? JSON.stringify(res.wal_checkpoint) : "ok";
        setStatus(
          "#ops-gc-status",
          `Cleanup complete · staging kept: ${res.kept ?? 0}, removed: ${res.removed ?? 0} · ` +
            `quarantine kept: ${res.quarantine_kept_count ?? 0}, deleted: ${res.quarantine_deleted_count ?? 0} · ` +
            `WAL checkpoint: ${wal}`
        );
        loadOps().catch(() => {});
      } catch (e) {
        setStatus("#ops-gc-status", `Cleanup failed: ${e.message}`, true);
      }
    });
  }

  async function explainSkuLineage() {
    const supplier = ($("#explain-supplier")?.value || "").trim();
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
        setStatus(
          "#explain-status",
          `Lineage loaded · Run ${data.run_id} · Config ${data.config_version || "—"}`
        );
        const intake = data.intake || {};
        const mapping = data.mapping || {};
        const g1 = data.gate1 || {};
        const norm = data.normalise || {};
        const g2 = data.gate2 || {};
        const pub = data.publish || {};
        const snap = pub.latest_snapshot || pub.active_supplier_snapshot;
        $("#explain-result").innerHTML = `<div class="lineage-grid">
          <div class="lineage-stage">
            <h3>1. Intake Blob</h3>
            <div>File: <strong>${esc(intake.input_filename || "—")}</strong></div>
            <div>SHA-256: <code>${esc(intake.input_sha256 || "—")}</code></div>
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
            <div>Verdict: <strong>${esc(g2.verdict || "—")}</strong></div>
            <div>Has Fitment: <strong>${g2.has_fitment ? "Yes" : "No"}</strong> (Run ACES: ${esc(
              g2.run_aces_fitment_coverage_pct ?? 0
            )}%)</div>
            <div>ACES: <code>${esc(JSON.stringify(g2.aces_fitment || null))}</code></div>
          </div>
          <div class="lineage-stage">
            <h3>6. Publish Snapshot</h3>
            <div>Run Status: <strong>${esc(pub.run_status || "—")}</strong> (${esc(pub.run_verdict || "—")})</div>
            <div>Snapshot: <code>${esc(snap?.snapshot_id || "none")}</code></div>
            <div>Receipt SHA-256: <code>${esc(pub.receipt_sha256 || "—")}</code></div>
          </div>
        </div>`;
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

  // Dropzone drag/drop + click + keyboard activation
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
    dropzone.addEventListener("click", (e) => {
      if (e.target === $("#file-input")) return;
      $("#file-input")?.click();
    });
    dropzone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        $("#file-input")?.click();
      }
    });
  }

  $("#btn-clear-upload")?.addEventListener("click", clearStagedUpload);
  $("#run-switcher")?.addEventListener("change", (e) => {
    const rid = e.target.value;
    if (rid) selectRun(rid, { navigateTo: "inspector" });
    else resetActiveRunContext();
  });

  $("#preset-select").addEventListener("change", syncQuarantineToggleDefault);
  $("#file-input").addEventListener("change", (e) => handleUpload(e.target.files[0]));
  $("#preflight-input").addEventListener("change", (e) => runClientPreflight(e.target.files[0]));
  $("#btn-start-run").addEventListener("click", startRun);
  $("#btn-download-template")?.addEventListener("click", downloadClassETemplate);
  $("#btn-confirm-maps").addEventListener("click", confirmMappings);
  $("#btn-copy-email").addEventListener("click", copyOneEmail);
  $("#btn-publish").addEventListener("click", () => publishOrHold("publish"));
  $("#btn-hold").addEventListener("click", () => publishOrHold("hold"));
  $("#btn-download-receipt").addEventListener("click", downloadReceipt);
  $("#btn-rollback").addEventListener("click", rollbackSnapshot);
  $("#btn-refresh-ops").addEventListener("click", () =>
    withBusy($("#btn-refresh-ops"), "Refreshing...", () => loadOps().catch(() => {}))
  );
  $("#btn-run-gc")?.addEventListener("click", runStagingGc);
  $("#btn-explain-sku")?.addEventListener("click", explainSkuLineage);
  $("#explain-sku")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") explainSkuLineage();
  });

  // Navigation CTAs
  $("#btn-empty-go-intake")?.addEventListener("click", () => setTab("upload"));
  $("#btn-empty-go-queue")?.addEventListener("click", () => setTab("ops"));
  $("#btn-pub-go-intake")?.addEventListener("click", () => setTab("upload"));
  $("#btn-pub-go-inspector")?.addEventListener("click", () => setTab("inspector"));
  $("#btn-pub-review-inspector")?.addEventListener("click", () => setTab("inspector"));
  $("#btn-hero-to-publish")?.addEventListener("click", () => setTab("publish"));
  $("#btn-hero-to-hold")?.addEventListener("click", () => setTab("publish"));
  $("#btn-lineage-back")?.addEventListener("click", () => {
    $("#btn-lineage-back")?.classList.add("hidden");
    setTab("inspector");
  });

  // Findings filters
  $("#filter-severity")?.addEventListener("change", renderFindingsTable);
  $("#filter-gate")?.addEventListener("change", renderFindingsTable);
  $("#filter-search")?.addEventListener("input", renderFindingsTable);
  $("#btn-reset-filters")?.addEventListener("click", () => {
    if ($("#filter-severity")) $("#filter-severity").value = "ALL";
    if ($("#filter-gate")) $("#filter-gate").value = "ALL";
    if ($("#filter-search")) $("#filter-search").value = "";
    renderFindingsTable();
  });

  // Clickable WIP Queue rows
  $("#ops-queue-runs")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-open-run]");
    if (!btn) return;
    selectRun(btn.dataset.openRun, { navigateTo: "inspector" });
  });

  // Clickable SKU lineage links in Findings
  $("#findings-tbody")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-explain-sku]");
    if (!btn) return;
    const sku = btn.dataset.explainSku || "";
    const sup = btn.dataset.supplierId || $("#preset-select").value.split("|")[0];
    const rid = btn.dataset.runId || st.runId || "";
    if ($("#explain-supplier")) $("#explain-supplier").value = sup;
    if ($("#explain-sku")) $("#explain-sku").value = sku;
    if ($("#explain-run-id")) $("#explain-run-id").value = rid;
    $("#btn-lineage-back")?.classList.remove("hidden");
    setTab("ops");
    explainSkuLineage().then(() => {
      $("#sku-lineage-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  });

  // Initial bootstrap
  restoreSessionOperator();
  syncQuarantineToggleDefault();
  syncRunActionStates();

  const initialHash = window.location.hash.slice(1);
  if (VALID_TABS.includes(initialHash)) {
    setTab(initialHash, { updateHash: false });
  } else {
    setTab("upload", { updateHash: !initialHash });
  }

  loadTokensAndHealth().then(() => {
    const urlRun = new URLSearchParams(window.location.search).get("run");
    let savedRun = null;
    try {
      savedRun = sessionStorage.getItem(SESSION_RUN_KEY);
    } catch (_) {}
    const bootRunId = urlRun || savedRun;
    if (bootRunId) {
      selectRun(bootRunId);
    }
  });
})();
