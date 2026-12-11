(() => {
  const $ = (s) => document.querySelector(s);
  const MAX_BYTES = 52428800;
  const st = {
    upload: null,
    runId: null,
    snapshotId: null,
    sse: null,
    lastSeq: 0,
    unseen: [],
    oneEmailLoaded: false,
    memHitRate: null,
    llmCalls: null,
    activeBottleneckId: null,
    connectorDefaults: {
      conn_class_a_nexpart: false,
      conn_class_b_erp: false,
      conn_class_c_rest_api: false,
      conn_class_d_legacy_flat: false,
      conn_class_e_spreadsheet: true,
    },
  };

  function syncQuarantineToggleDefault() {
    const chk = document.getElementById("chk-quarantine-rows");
    const preset = $("#preset-select")?.value || "";
    const connectorId = preset.split("|")[1] || "";
    if (chk && connectorId in st.connectorDefaults) {
      chk.checked = Boolean(st.connectorDefaults[connectorId]);
    }
  }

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

  function validateOperator(inputSelector, statusSelector) {
    const val = ($(inputSelector)?.value || "").trim();
    if (!val || val.toLowerCase() === "system") {
      setStatus(
        statusSelector,
        'Error: A non-empty, non-"system" human operator (approved_by) is required.',
        true
      );
      return null;
    }
    return val;
  }

  function updateHeaderTelemetry() {
    const mem = st.memHitRate != null ? `${(st.memHitRate * 100).toFixed(0)}%` : "—";
    const llm = st.llmCalls != null ? String(st.llmCalls) : "—";
    const btl = st.activeBottleneckId || "—";
    $("#header-telemetry").textContent = `Mem Hit: ${mem} · LLM: ${llm} · Bottleneck: ${btl}`;
  }

  function setTab(name) {
    const v = ["upload", "inspector", "publish", "ops"].includes(name) ? name : "upload";
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === v));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.dataset.view === v));
    if (window.location.hash !== `#${v}`) window.location.hash = v;
    if (v === "ops") loadOps().catch(() => {});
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
      $("#health-pill").textContent = `API ${h.status.toUpperCase()} · WAL:${h.sqlite_journal_mode} · v${h.schema_user_version}`;
      $("#health-pill").className = "pill";
    } catch (e) {
      $("#health-pill").textContent = `API Offline (${e.message})`;
      $("#health-pill").className = "pill pill-err";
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
    loadOps().catch(() => {});
  }

  async function handleUpload(file) {
    if (!file) return;
    if (file.size > MAX_BYTES) {
      setStatus("#upload-status", `Rejected: ${file.size} bytes exceeds 50 MB cap.`, true);
      return;
    }
    const fd = new FormData();
    fd.append("file", file);
    fd.append("supplier_id", $("#preset-select").value.split("|")[0]);
    setStatus("#upload-status", "Uploading & hashing (64 KB chunks)...");
    try {
      const u = await api("/api/uploads", { method: "POST", body: fd });
      st.upload = u;
      setStatus(
        "#upload-status",
        `Uploaded ${u.filename} (${u.detected_format}, ${u.detected_encoding}) · SHA256 ${u.blob_sha256.slice(0, 12)}...`
      );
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
        ? "XLSX (PK zip signature)"
        : isXml
        ? "XML"
        : `Delimited (${[",", "\t", "|", ";"].sort((a, b) => firstLine.split(b).length - firstLine.split(a).length)[0]})`;
      $("#preflight-out").textContent = JSON.stringify(
        {
          mode: "Local browser preview only — zero files uploaded",
          filename: file.name,
          bytes: file.size,
          within_50mb_cap: file.size <= MAX_BYTES,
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
    const [supplier_id, connector_id] = $("#preset-select").value.split("|");
    const selected_sheet = st.upload.requires_sheet_selection
      ? $("#xlsx-sheet-select").value
      : st.upload.sheets?.[0] || null;
    st.lastSeq = 0;
    st.snapshotId = null;
    st.oneEmailLoaded = false;
    $("#btn-rollback").disabled = true;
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
      const res = await api("/api/runs", {
        method: "POST",
        body: fd,
      });
      st.runId = res.run_id;
      st.unseen = res.unseen_headers || [];
      $("#run-summary").textContent = `Run ${res.run_id} · ${res.status}`;
      renderMappingPanel(st.unseen, res.status === "AWAITING_MAPPING_CONFIRMATION");
      connectSSE(res.run_id);
      if (res.status === "AWAITING_MAPPING_CONFIRMATION") setTab("inspector");
    } catch (e) {
      setStatus("#upload-status", `Run start failed: ${e.message}`, true);
    }
  }

  function renderMappingPanel(headers, forceShow = false) {
    $("#mapping-panel").classList.toggle("hidden", !(forceShow || headers.length > 0));
    setStatus("#map-status", "");
    $("#mapping-tbody").innerHTML = headers
      .map(
        (m, i) =>
          `<tr><td><code>${esc(m.raw_header)}</code></td>` +
          `<td><input data-idx="${i}" class="map-field" type="text" value="${esc(m.proposed_field || "")}"></td>` +
          `<td>${Math.round((m.confidence || 0) * 100)}%</td>` +
          `<td>${esc(m.source)}</td>` +
          `<td>${esc((m.masked_samples || []).slice(0, 5).join(", "))}</td></tr>`
      )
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
    try {
      await api(`/api/runs/${encodeURIComponent(st.runId)}/mappings/confirm`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ approved_by, mappings, save_to_memory: true }),
      });
      $("#mapping-panel").classList.add("hidden");
      setStatus("#map-status", "Mappings confirmed.");
      await refreshRun(st.runId);
    } catch (e) {
      setStatus("#map-status", `Confirm failed: ${e.message}`, true);
    }
  }

  async function refreshRun(runId) {
    const encId = encodeURIComponent(runId);
    const [run, f, mail] = await Promise.all([
      api(`/api/runs/${encId}`),
      api(`/api/runs/${encId}/findings`),
      api(`/api/runs/${encId}/one-email`).catch(() => null),
    ]);
    st.memHitRate = run.mapping_memory_hit_rate ?? st.memHitRate;
    st.llmCalls = run.llm_calls ?? st.llmCalls;
    updateHeaderTelemetry();
    $("#run-summary").textContent = `Run ${run.run_id} · ${run.status} · Verdict: ${run.verdict || "PENDING"}`;

    const cov = f.aces_pies_coverage || {};
    const g2 = cov.gate2_only_findings || [];
    $("#aces-meter").value = cov.aces_fitment_coverage_pct || 0;
    $("#aces-pct").textContent = `${cov.aces_fitment_coverage_pct ?? 0}%`;
    $("#pies-meter").value = cov.pies_completeness_pct || 0;
    $("#pies-pct").textContent = `${cov.pies_completeness_pct ?? 0}%`;
    $("#gate2-callout").textContent = g2.length
      ? `Gate-2-Only Findings (${g2.length}): ${g2.map((x) => `${x.check_id}: ${x.message}`).join(" | ")}`
      : "No Gate-2-only fitment blocks.";

    $("#spc-badges").innerHTML = (f.spc_anomaly_badges || []).length
      ? f.spc_anomaly_badges
          .map(
            (b) =>
              `<span class="badge-spc">${esc(b.label)} (${esc(b.metric_value)} vs ${esc(b.threshold)}, ${esc(
                b.affected_skus
              )} SKUs)</span>`
          )
          .join("")
      : `<span class="muted">No SPC anomalies detected.</span>`;

    $("#findings-tbody").innerHTML = [...(f.gate1_findings || []), ...(f.gate2_findings || [])]
      .map((r) => {
        const skuCell = r.sku
          ? `<button type="button" class="btn-link-sku" data-explain-sku="${esc(r.sku)}" data-supplier-id="${esc(
              run.supplier_id || ""
            )}" data-run-id="${esc(run.run_id || "")}">${esc(r.sku)}</button>`
          : "-";
        return (
          `<tr><td>${esc(r.gate)}</td><td>${esc(r.line_number ?? "-")}</td><td>${skuCell}</td>` +
          `<td><code>${esc(r.check_id)}</code></td><td><span class="${
            r.severity === "CRITICAL" ? "badge-err" : "badge-warn"
          }">${esc(r.severity)}</span></td><td>${esc(r.category)}</td><td>${esc(r.message)}</td><td>${esc(
            r.total_failure_count
          )}${r.is_capped ? " (capped)" : ""}</td></tr>`
        );
      })
      .join("");

    if (mail) {
      st.oneEmailLoaded = true;
      $("#one-email-box").textContent = `Subject: ${mail.subject}\n\n${mail.body_text}`;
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
        `Auto-Mapped >=90%: ${autoMappedCount} · Normalised Auto-Fixes: ${normFixCount} · Quarantined Rows: ${quarantinedCount}`;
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
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        throw new Error("clipboard unavailable");
      }
      $("#copy-status").textContent = "Copied!";
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      $("#copy-status").textContent = ok ? "Copied!" : "Copy manually from box.";
    }
  }

  async function publishOrHold(action) {
    if (!st.runId) {
      setStatus("#publish-status", "No active run selected.", true);
      return;
    }
    const approved_by = validateOperator("#pub-approved-by", "#publish-status");
    if (!approved_by) return;
    const reason = $("#pub-reason").value.trim();
    const body =
      action === "publish"
        ? { idempotency_key: `${st.runId}-${approved_by}`, approved_by }
        : { approved_by, reason: reason || "Operator hold" };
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
      st.snapshotId = receipt.snapshot_id || st.snapshotId;
      $("#btn-rollback").disabled = !receipt.rollback_available;
      $("#receipt-box").textContent = JSON.stringify(receipt, null, 2);
      setStatus("#publish-status", `${action.toUpperCase()} recorded · snapshot ${receipt.snapshot_id || "none"}`);
      loadOps().catch(() => {});
    } catch (e) {
      setStatus("#publish-status", `${action.toUpperCase()} failed: ${e.message}`, true);
    }
  }

  async function downloadReceipt() {
    if (!st.runId) {
      setStatus("#publish-status", "No active run selected.", true);
      return;
    }
    try {
      const r = await api(`/api/runs/${encodeURIComponent(st.runId)}/receipt`);
      st.snapshotId = r.snapshot_id;
      $("#btn-rollback").disabled = !r.rollback_available;
      $("#receipt-box").textContent = JSON.stringify(r, null, 2);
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
    try {
      const res = await api(`/api/snapshots/${encodeURIComponent(st.snapshotId)}/rollback`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          approved_by,
          reason: $("#pub-reason").value.trim() || "Operator rollback",
        }),
      });
      setStatus("#publish-status", `Rolled back to ${res.target_snapshot_id} (${res.restored_sku_count} SKUs)`);
      loadOps().catch(() => {});
    } catch (e) {
      setStatus("#publish-status", `Rollback failed: ${e.message}`, true);
    }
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
    updateHeaderTelemetry();

    const kv = (el, obj) => {
      if (!el) return;
      el.innerHTML = Object.entries(obj)
        .map(
          ([k, v]) =>
            `<div><span>${esc(k)}</span><strong>${esc(
              typeof v === "object" && v !== null ? JSON.stringify(v) : v
            )}</strong></div>`
        )
        .join("");
    };
    kv($("#ops-metrics-box"), {
      total_runs: m.total_runs ?? 0,
      mapping_memory_hit_rate: `${((m.mapping_memory_hit_rate || 0) * 100).toFixed(1)}%`,
      llm_calls_per_onboarding: m.llm_calls_per_onboarding ?? 0,
      first_pass_defect_catch_rate: `${((m.first_pass_defect_catch_rate || 0) * 100).toFixed(1)}%`,
      custom_code_ratio: m.custom_code_ratio ?? 0,
      aces_fitment_coverage_pct: `${m.aces_fitment_coverage_pct ?? 0}%`,
      published_snapshots: m.published_snapshots ?? 0,
    });

    const gg = m.goodhart_guards || {};
    const ggStatus = gg.overall_status || "ENFORCED";
    const ggBadgeCls = ggStatus === "ENFORCED" ? "badge-pass" : "badge-violation";
    const guardsList = Array.isArray(gg.guards) ? gg.guards : [];
    const ggBox = $("#ops-goodhart-box");
    if (ggBox) {
      ggBox.innerHTML =
        `<div class="goodhart-header"><span>Goodhart Guards</span><span class="${ggBadgeCls}">${esc(
          ggStatus
        )}</span></div>` +
        `<div class="goodhart-list">${
          guardsList.length
            ? guardsList
                .map(
                  (g) =>
                    `<span class="${g.status === "PASS" ? "badge-pass" : "badge-violation"}" title="${esc(
                      g.details || g.rule || ""
                    )}">${esc(g.id)}: ${esc(g.status)}</span>`
                )
                .join("")
            : '<span class="muted">No guard telemetry reported.</span>'
        }</div>`;
    }

    const activeRuns = q.active_runs || [];
    const heldRuns = q.held_runs || [];
    kv($("#ops-queue-box"), {
      wip_limit: q.wip_limit ?? 0,
      active_runs: q.active_count ?? activeRuns.length,
      held_runs: q.held_count ?? heldRuns.length,
      wip_utilization_pct: `${q.wip_utilization_pct ?? 0}%`,
      wip_exceeded: q.wip_exceeded ? "YES" : "NO",
    });

    const queueRunsEl = $("#ops-queue-runs");
    if (queueRunsEl) {
      const combinedRuns = [...activeRuns, ...heldRuns];
      queueRunsEl.innerHTML = combinedRuns.length
        ? `<table class="data-table"><thead><tr><th>Run ID</th><th>Supplier</th><th>Status</th><th>Verdict</th></tr></thead><tbody>${combinedRuns
            .map(
              (r) =>
                `<tr><td><code>${esc(r.run_id)}</code></td><td>${esc(r.supplier_id)}</td><td>${esc(
                  r.status
                )}</td><td>${esc(r.verdict || "PENDING")}</td></tr>`
            )
            .join("")}</tbody></table>`
        : '<span class="muted">No active or held runs in queue.</span>';
    }

    kv($("#ops-bottlenecks-box"), {
      active_bottleneck_id: b.active_bottleneck_id || "none",
    });

    const btlTableEl = $("#ops-bottlenecks-table");
    if (btlTableEl) {
      const ranked = b.ranked_bottlenecks || [];
      btlTableEl.innerHTML = ranked.length
        ? `<table class="data-table"><thead><tr><th>ID</th><th>Clock</th><th>Vol</th><th>Wait (h)</th><th>Score</th></tr></thead><tbody>${ranked
            .map(
              (r) =>
                `<tr><td><code>${esc(r.bottleneck_id)}</code></td><td>${esc(r.clock_owner)}</td><td>${esc(
                  r.volume
                )}</td><td>${esc(r.wait_hours)}</td><td>${esc(r.score)}</td></tr>`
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
                    ev.triage_case || "-"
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
      setStatus("#ops-gc-status", "Error: keep_last must be a non-negative integer.", true);
      return;
    }
    setStatus("#ops-gc-status", `Running staging GC (keep_last=${keepLast})...`);
    try {
      const res = await api("/api/ops/gc", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ keep_last: keepLast }),
      });
      const wal = res.wal_checkpoint ? JSON.stringify(res.wal_checkpoint) : "ok";
      setStatus(
        "#ops-gc-status",
        `GC complete · staging kept: ${res.kept ?? 0}, removed: ${res.removed ?? 0} · ` +
          `quarantine kept: ${res.quarantine_kept_count ?? 0}, deleted: ${res.quarantine_deleted_count ?? 0} · ` +
          `WAL checkpoint: ${wal}`
      );
      loadOps().catch(() => {});
    } catch (e) {
      setStatus("#ops-gc-status", `GC failed: ${e.message}`, true);
    }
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
          <div>LLM calls: <strong>${esc(mapping.llm_calls ?? 0)}</strong></div>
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
          <div>Has Fitment: <strong>${g2.has_fitment ? "YES" : "NO"}</strong> (Run ACES: ${esc(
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
  }

  window.addEventListener("hashchange", () => setTab(window.location.hash.slice(1)));
  document.querySelectorAll(".tab-btn").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));
  $("#dropzone").addEventListener("dragover", (e) => {
    e.preventDefault();
    $("#dropzone").classList.add("drag");
  });
  $("#dropzone").addEventListener("dragleave", () => $("#dropzone").classList.remove("drag"));
  $("#dropzone").addEventListener("drop", (e) => {
    e.preventDefault();
    $("#dropzone").classList.remove("drag");
    handleUpload(e.dataTransfer.files[0]);
  });
  $("#preset-select").addEventListener("change", syncQuarantineToggleDefault);
  $("#file-input").addEventListener("change", (e) => handleUpload(e.target.files[0]));
  $("#preflight-input").addEventListener("change", (e) => runClientPreflight(e.target.files[0]));
  $("#btn-start-run").addEventListener("click", startRun);
  $("#btn-download-template").addEventListener("click", downloadClassETemplate);
  $("#btn-confirm-maps").addEventListener("click", confirmMappings);
  $("#btn-copy-email").addEventListener("click", copyOneEmail);
  $("#btn-publish").addEventListener("click", () => publishOrHold("publish"));
  $("#btn-hold").addEventListener("click", () => publishOrHold("hold"));
  $("#btn-download-receipt").addEventListener("click", downloadReceipt);
  $("#btn-rollback").addEventListener("click", rollbackSnapshot);
  $("#btn-refresh-ops").addEventListener("click", () => loadOps().catch(() => {}));
  $("#btn-run-gc")?.addEventListener("click", runStagingGc);
  $("#btn-explain-sku")?.addEventListener("click", explainSkuLineage);
  $("#explain-sku")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") explainSkuLineage();
  });
  $("#findings-tbody")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-explain-sku]");
    if (!btn) return;
    const sku = btn.dataset.explainSku || "";
    const sup = btn.dataset.supplierId || $("#preset-select").value.split("|")[0];
    const rid = btn.dataset.runId || st.runId || "";
    if ($("#explain-supplier")) $("#explain-supplier").value = sup;
    if ($("#explain-sku")) $("#explain-sku").value = sku;
    if ($("#explain-run-id")) $("#explain-run-id").value = rid;
    setTab("ops");
    explainSkuLineage();
  });

  syncQuarantineToggleDefault();
  loadTokensAndHealth();
  setTab(window.location.hash.slice(1) || "upload");
})();
