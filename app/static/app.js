const healthBadge = document.getElementById("healthBadge");
const questionForm = document.getElementById("questionForm");
const questionInput = document.getElementById("questionInput");
const submitBtn = document.getElementById("submitBtn");
const requestError = document.getElementById("requestError");

const analysisSection = document.getElementById("analysisSection");
const statusBadge = document.getElementById("statusBadge");
const analysisIdValue = document.getElementById("analysisIdValue");
const metricValue = document.getElementById("metricValue");
const periodValue = document.getElementById("periodValue");
const viewTableauBtn = document.getElementById("viewTableauBtn");
const answerText = document.getElementById("answerText");

const tableContainer = document.getElementById("tableContainer");
const rowCountText = document.getElementById("rowCountText");
const resultTableHead = document.querySelector("#resultTable thead");
const resultTableBody = document.querySelector("#resultTable tbody");

const sqlDraftPre = document.getElementById("sqlDraftPre");
const executedSqlPre = document.getElementById("executedSqlPre");
const parametersPre = document.getElementById("parametersPre");
const traceList = document.getElementById("traceList");

const tableauSection = document.getElementById("tableauSection");
const tableauMeta = document.getElementById("tableauMeta");
const vizStateBadge = document.getElementById("vizStateBadge");
const retryTableauBtn = document.getElementById("retryTableauBtn");
const tableauStatusMessage = document.getElementById("tableauStatusMessage");
const tableauContainer = document.getElementById("tableauContainer");

let currentAnalysis = null;
let conversationId = null;

function redactSensitiveText(text) {
  if (!text) return "";
  return String(text)
    .replace(/(api_key|key|token|password|secret)=([^&\s]+)/gi, "$1=[REDACTED]")
    .replace(/Bearer\s+[A-Za-z0-9._-]+/gi, "Bearer [REDACTED]");
}

function setBadge(el, text, variant = "ok") {
  el.textContent = text;
  el.className = "badge";
  if (variant === "muted") el.classList.add("badge-muted");
  if (variant === "warn") el.classList.add("badge-warn");
  if (variant === "error") el.classList.add("badge-error");
}

function showRequestError(message) {
  requestError.textContent = message;
  requestError.classList.remove("hidden");
}

function clearRequestError() {
  requestError.textContent = "";
  requestError.classList.add("hidden");
}

function renderResultTable(result) {
  resultTableHead.innerHTML = "";
  resultTableBody.innerHTML = "";
  if (!result || !Array.isArray(result.columns) || result.columns.length === 0) {
    tableContainer.classList.add("hidden");
    return;
  }

  const headRow = document.createElement("tr");
  for (const col of result.columns) {
    const th = document.createElement("th");
    th.textContent = `${col.name} (${col.type})`;
    headRow.appendChild(th);
  }
  resultTableHead.appendChild(headRow);

  for (const row of result.rows || []) {
    const tr = document.createElement("tr");
    for (const col of result.columns) {
      const td = document.createElement("td");
      const val = row[col.name];
      td.textContent = val === null || val === undefined ? "-" : String(val);
      tr.appendChild(td);
    }
    resultTableBody.appendChild(tr);
  }

  const truncNote = result.truncated ? " (truncated to row limit)" : "";
  rowCountText.textContent = `${result.returned_row_count ?? 0} row(s)${truncNote}`;
  tableContainer.classList.remove("hidden");
}

function renderTrace(trace) {
  traceList.innerHTML = "";
  for (const item of trace || []) {
    const li = document.createElement("li");
    const parts = [`${item.step}: ${item.status}`];
    if (item.attempt !== null && item.attempt !== undefined) {
      parts.push(`attempt ${item.attempt}`);
    }
    if (item.error_code) {
      parts.push(`code=${item.error_code}`);
    }
    if (item.detail) {
      parts.push(redactSensitiveText(item.detail));
    }
    li.textContent = parts.join(" | ");
    traceList.appendChild(li);
  }
}

function resetTableauPanel() {
  tableauSection.classList.add("hidden");
  tableauStatusMessage.classList.add("hidden");
  tableauStatusMessage.textContent = "";
  tableauStatusMessage.className = "alert hidden";
  tableauContainer.innerHTML = "";
  tableauContainer.classList.remove("hidden");
  retryTableauBtn.classList.add("hidden");
  setBadge(vizStateBadge, "idle", "muted");
}

function setTableauState(state, message, { showRetry = false, hideMount = false } = {}) {
  tableauSection.classList.remove("hidden");
  if (state === "ready") setBadge(vizStateBadge, "ready", "ok");
  else if (state === "loading") setBadge(vizStateBadge, "loading", "muted");
  else if (state === "unavailable") setBadge(vizStateBadge, "unavailable", "warn");
  else setBadge(vizStateBadge, "failed", "error");

  if (message) {
    tableauStatusMessage.textContent = message;
    tableauStatusMessage.className = state === "failed" ? "alert alert-error" : "alert";
  } else {
    tableauStatusMessage.className = "alert hidden";
  }
  retryTableauBtn.classList.toggle("hidden", !showRetry);
  tableauContainer.classList.toggle("hidden", hideMount);
}

function parseUtcDate(isoDate) {
  const [year, month, day] = isoDate.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day));
}

function computeInclusiveEndUtc(endExclusiveIso) {
  const exclusive = parseUtcDate(endExclusiveIso);
  return new Date(exclusive.getTime() - 24 * 60 * 60 * 1000);
}

function renderAnalysis(data) {
  currentAnalysis = data;
  if (data.conversation_id) {
    conversationId = data.conversation_id;
  }

  analysisSection.classList.remove("hidden");
  resetTableauPanel();

  const statusVariant =
    data.status === "completed"
      ? "ok"
      : data.status === "blocked"
        ? "error"
        : "warn";
  setBadge(statusBadge, data.status, statusVariant);

  const resolvedId = data.analysis_id || data.request_id || "-";
  analysisIdValue.textContent = resolvedId;
  metricValue.textContent = data.plan?.metric_id || "-";
  periodValue.textContent =
    data.plan?.start_date && data.plan?.end_date_exclusive
      ? `${data.plan.start_date} to ${data.plan.end_date_exclusive} (exclusive)`
      : "-";

  answerText.textContent = data.answer || "No answer returned.";
  renderResultTable(data.execution?.result);

  sqlDraftPre.textContent = redactSensitiveText(data.sql_draft || "(none)");
  executedSqlPre.textContent = redactSensitiveText(data.executed_sql || "(not executed)");
  parametersPre.textContent = JSON.stringify(data.parameters || {}, null, 2);
  renderTrace(data.trace);

  const hasSupportedView =
    data.status === "completed" && Boolean(data.visualization?.view_key);
  viewTableauBtn.classList.toggle("hidden", !hasSupportedView);
}

async function openTableauVisualization() {
  if (!currentAnalysis) return;
  const analysisId = currentAnalysis.analysis_id || currentAnalysis.request_id;
  if (!analysisId) return;

  viewTableauBtn.disabled = true;
  retryTableauBtn.disabled = true;
  tableauContainer.innerHTML = "";
  tableauMeta.textContent = `View: ${currentAnalysis.visualization?.view_key || "-"}`;
  setTableauState("loading", "Requesting server-signed Tableau embed session...", {
    showRetry: false,
    hideMount: false,
  });

  try {
    const resp = await fetch(
      `/api/v1/analyses/${encodeURIComponent(analysisId)}/visualization-session`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      }
    );

    const payload = await resp.json();
    if (!resp.ok) {
      const state = resp.status === 503 || resp.status === 409 ? "unavailable" : "failed";
      setTableauState(
        state,
        payload.message || "Tableau visualization is unavailable right now. Result table remains visible above.",
        { showRetry: true, hideMount: true }
      );
      return;
    }

    const filterRange = payload.filters?.business_date;
    tableauMeta.textContent =
      `View: ${payload.view_key} | Filter: ${payload.filter_field} ` +
      `(${filterRange?.start || "-"} to ${filterRange?.end_exclusive || "-"} exclusive)`;

    let embeddingApi;
    try {
      embeddingApi = await import(payload.embed_script_url);
    } catch (_err) {
      setTableauState(
        "failed",
        "Could not load Tableau Embedding API v3 script from the configured Tableau server. Answer and table remain visible above.",
        { showRetry: true, hideMount: true }
      );
      return;
    }

    const { TableauEventType } = embeddingApi;
    const viz = document.createElement("tableau-viz");
    viz.id = "tableauViz";
    viz.setAttribute("src", payload.view_url);
    viz.setAttribute("token", payload.token);
    viz.setAttribute("toolbar", "bottom");
    viz.setAttribute("hide-tabs", "");

    viz.addEventListener(TableauEventType.FirstInteractive, async () => {
      try {
        if (filterRange?.start && filterRange?.end_exclusive) {
          const activeSheet = viz.workbook?.activeSheet;
          if (activeSheet && typeof activeSheet.applyRangeFilterAsync === "function") {
            await activeSheet.applyRangeFilterAsync(payload.filter_field, {
              min: parseUtcDate(filterRange.start),
              max: computeInclusiveEndUtc(filterRange.end_exclusive),
            });
          }
        }
        setTableauState("ready", "", { showRetry: false, hideMount: false });
      } catch (_filterErr) {
        setTableauState(
          "failed",
          "Tableau view loaded, but applying the backend date filter failed.",
          { showRetry: true, hideMount: false }
        );
      }
    });

    viz.addEventListener("vizloaderror", () => {
      setTableauState(
        "failed",
        "Tableau authentication or view rendering failed. Answer and result table remain visible above.",
        { showRetry: true, hideMount: true }
      );
    });

    tableauContainer.innerHTML = "";
    tableauContainer.appendChild(viz);
  } catch (_err) {
    setTableauState(
      "failed",
      "Failed to contact visualization-session endpoint. Answer and result table remain visible above.",
      { showRetry: true, hideMount: true }
    );
  } finally {
    viewTableauBtn.disabled = false;
    retryTableauBtn.disabled = false;
  }
}

async function checkHealth() {
  try {
    const resp = await fetch("/health");
    if (!resp.ok) throw new Error("Health check failed");
    const body = await resp.json();
    const parts = [`Phase ${body.phase}`];
    parts.push(body.gemini_configured ? "Gemini OK" : "Gemini unconfigured");
    parts.push(body.database_configured ? "DB OK" : "DB unconfigured");
    parts.push(body.tableau_configured ? "Tableau OK" : "Tableau unconfigured");
    setBadge(
      healthBadge,
      parts.join(" | "),
      body.gemini_configured && body.database_configured ? "ok" : "warn"
    );
  } catch (_err) {
    setBadge(healthBadge, "API unreachable", "error");
  }
}

questionForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  clearRequestError();

  const question = questionInput.value.trim();
  if (!question) {
    showRequestError("Please enter a non-empty sales question.");
    return;
  }

  submitBtn.disabled = true;
  submitBtn.textContent = "Analyzing...";
  try {
    const resp = await fetch("/api/v1/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, conversation_id: conversationId }),
    });
    const body = await resp.json();
    if (!resp.ok) {
      showRequestError(body.message || "Request failed.");
      return;
    }
    renderAnalysis(body);
  } catch (_err) {
    showRequestError("Unable to reach /api/v1/analyze.");
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = "Analyze";
  }
});

viewTableauBtn.addEventListener("click", openTableauVisualization);
retryTableauBtn.addEventListener("click", openTableauVisualization);

checkHealth();
