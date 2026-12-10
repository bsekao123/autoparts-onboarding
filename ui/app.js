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
      const res = await api("/api/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          supplier_id,
          connector_id,
          blob_sha256: st.upload.blob_sha256,
          filename: st.upload.filename,
          selected_sheet,
          actor: ($("#map-approved-by")?.value || "operator").trim() || "operator",
        }),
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
      .map(
        (r) =>
          `<tr><td>${esc(r.gate)}</td><td>${esc(r.line_number ?? "-")}</td><td>${esc(
            r.sku ?? "-"
          )}</td><td><code>${esc(r.check_id)}</code></td><td><span class="${
            r.severity === "CRITICAL" ? "badge-err" : "badge-warn"
          }">${esc(r.severity)}</span></td><td>${esc(r.category)}</td><td>${esc(r.message)}</td><td>${esc(
            r.total_failure_count
          )}${r.is_capped ? " (capped)" : ""}</td></tr>`
      )
      .join("");

    if (mail) {
      st.oneEmailLoaded = true;
      $("#one-email-box").textContent = `Subject: ${mail.subject}\n\n${mail.body_text}`;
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
    const [m, q, b] = await Promise.all([
      api("/api/ops/metrics"),
      api("/api/ops/queue"),
      api("/api/ops/bottlenecks"),
    ]);
    st.memHitRate = m.mapping_memory_hit_rate ?? st.memHitRate;
    st.llmCalls = m.llm_calls_per_onboarding ?? st.llmCalls;
    st.activeBottleneckId = b.active_bottleneck_id ?? st.activeBottleneckId;
    updateHeaderTelemetry();

    const kv = (el, obj) => {
      el.innerHTML = Object.entries(obj)
        .map(
          ([k, v]) =>
            `<div><span>${esc(k)}</span><strong>${esc(
              typeof v === "object" ? JSON.stringify(v) : v
            )}</strong></div>`
        )
        .join("");
    };
    kv($("#ops-metrics-box"), {
      ...m,
      mapping_memory_hit_rate: `${((m.mapping_memory_hit_rate || 0) * 100).toFixed(1)}%`,
      llm_calls_per_onboarding: m.llm_calls_per_onboarding,
    });
    kv($("#ops-queue-box"), {
      wip_limit: q.wip_limit,
      active_runs: (q.active_runs || []).length,
      held_runs: (q.held_runs || []).length,
    });
    kv($("#ops-bottlenecks-box"), {
      active_bottleneck_id: b.active_bottleneck_id || "none",
      top_ranked: (b.ranked_bottlenecks || []).slice(0, 3),
    });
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

  loadTokensAndHealth();
  setTab(window.location.hash.slice(1) || "upload");
})();
